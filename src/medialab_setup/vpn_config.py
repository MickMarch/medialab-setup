"""Apply the VPN credential kind to the answers, and own `gluetun/wireguard/wg0.conf`.

gluetun reads `wg0.conf` from its read-only mount for every provider, and a
native provider refuses to start when the file is present, so the file exists
only under the `wireguard_file` kind (spec `docs/specs/byo-vpn.md`, decision 9).
The file holds a private key: its contents are never printed or logged.
"""

from __future__ import annotations

import configparser
import ipaddress
import os
import shutil
from dataclasses import dataclass, field
from pathlib import Path
from typing import get_args

from pydantic import SecretStr

from medialab_setup.answers import Answers
from medialab_setup.files import atomic_write
from medialab_setup.shell import Shell
from medialab_setup.vpn_kind import (
    CONFIG_PATH_FIELD,
    CUSTOM_PROVIDER,
    KIND_SPECIFIC_FIELDS,
    PROVIDER_FIELD,
    TYPE_BY_KIND,
    VPN_TYPE_FIELD,
    VpnKind,
    applies,
    infer_kind,
)
from medialab_setup.workspace import Workspace

INTERFACE_SECTION = "Interface"
PEER_SECTION = "Peer"
PRIVATE_KEY_OPTION = "PrivateKey"
ADDRESS_OPTION = "Address"
PUBLIC_KEY_OPTION = "PublicKey"
ENDPOINT_OPTION = "Endpoint"
PORT_SEPARATOR = ":"
CONFIG_ENCODING = "utf-8"
# The config holds a private key; on POSIX hosts only the owner may read it.
OWNER_ONLY_MODE = 0o600
POSIX_OS_NAME = "posix"
UPLOAD_FILE = "wireguard-upload.conf"


class WireguardConfigError(ValueError):
    """The supplied WireGuard config cannot be used; the message names what is wrong."""


@dataclass
class SyncResult:
    notes: list[str] = field(default_factory=list)


def upload_path(workspace: Workspace) -> Path:
    """Where the wizard keeps an uploaded config until setup copies it into place."""
    return workspace.state_dir / UPLOAD_FILE


def _parse(text: str) -> configparser.ConfigParser:
    # WireGuard files may repeat [Peer]; strict=False keeps the first and tolerates the rest.
    parser = configparser.ConfigParser(strict=False, interpolation=None)
    parser.optionxform = str  # type: ignore[assignment,method-assign]
    try:
        parser.read_string(text)
    except configparser.Error as exc:
        raise WireguardConfigError(f"not a WireGuard config file: {exc.message}") from exc
    return parser


def _require(parser: configparser.ConfigParser, section: str, option: str) -> str:
    if not parser.has_section(section):
        raise WireguardConfigError(f"the file has no [{section}] section")
    value = parser.get(section, option, fallback="").strip()
    if not value:
        raise WireguardConfigError(f"[{section}] has no {option}")
    return value


def _endpoint_host(endpoint: str) -> tuple[str, str]:
    host, separator, port = endpoint.rpartition(PORT_SEPARATOR)
    if not separator or not host or not port.isdigit():
        raise WireguardConfigError(f"[{PEER_SECTION}] {ENDPOINT_OPTION} must be host:port")
    return host.strip("[]"), port


def _is_ip(host: str) -> bool:
    try:
        ipaddress.ip_address(host)
    except ValueError:
        return False
    return True


def validate(text: str) -> None:
    """Raise WireguardConfigError naming the first missing or malformed field."""
    parser = _parse(text)
    _require(parser, INTERFACE_SECTION, PRIVATE_KEY_OPTION)
    _require(parser, INTERFACE_SECTION, ADDRESS_OPTION)
    _require(parser, PEER_SECTION, PUBLIC_KEY_OPTION)
    _endpoint_host(_require(parser, PEER_SECTION, ENDPOINT_OPTION))


def validation_error(path: str) -> str | None:
    """The problem with the config at `path`, or None when it is usable."""
    config = Path(path)
    if not config.is_file():
        return f"no file at {path}"
    try:
        validate(config.read_text(encoding=CONFIG_ENCODING))
    except (WireguardConfigError, UnicodeDecodeError) as exc:
        return str(exc)
    return None


def with_ip_endpoint(text: str, shell: Shell) -> tuple[str, str | None]:
    """gluetun needs an IP endpoint: resolve a host name once and rewrite that line.

    Returns the text and the host name that was replaced, if any.
    """
    validate(text)
    endpoint = _require(_parse(text), PEER_SECTION, ENDPOINT_OPTION)
    host, port = _endpoint_host(endpoint)
    if _is_ip(host):
        return text, None
    address = shell.resolve_host(host)
    if address is None:
        raise WireguardConfigError(f"the endpoint host {host} does not resolve")
    lines = []
    for line in text.splitlines(keepends=True):
        key, separator, value = line.partition("=")
        if separator and key.strip() == ENDPOINT_OPTION and value.strip() == endpoint:
            line = f"{key}={' ' if value.startswith(' ') else ''}{address}{PORT_SEPARATOR}{port}\n"
        lines.append(line)
    return "".join(lines), host


SECRET_FIELDS: frozenset[str] = frozenset(
    name for name, info in Answers.model_fields.items() if SecretStr in get_args(info.annotation)
)


def _cleared(name: str) -> object:
    return SecretStr("") if name in SECRET_FIELDS else ""


def with_inferred_kind(answers: Answers, installed_config: Path | None = None) -> Answers:
    """Fill the kind for an install made before kinds existed, and point a file
    install at its installed config when no other path is known."""
    kind = answers.vpn_credential_kind or infer_kind(
        provider=answers.vpn_service_provider,
        vpn_type=answers.vpn_type,
        openvpn_user=answers.openvpn_user,
    )
    update: dict[str, object] = {}
    if kind is not None and answers.vpn_credential_kind is None:
        update["vpn_credential_kind"] = kind
    if (
        kind is VpnKind.WIREGUARD_FILE
        and not answers.wireguard_config_path
        and installed_config is not None
        and installed_config.is_file()
    ):
        update[CONFIG_PATH_FIELD] = str(installed_config)
    return answers.model_copy(update=update) if update else answers


def with_vpn_kind(answers: Answers) -> Answers:
    """Derive the protocol, force `custom` for a config file, and write the fields
    another kind would use as empty so gluetun treats them as unset."""
    kind = answers.vpn_credential_kind
    if kind is None:
        return answers
    update: dict[str, object] = {VPN_TYPE_FIELD: TYPE_BY_KIND[kind]}
    if kind is VpnKind.WIREGUARD_FILE:
        update[PROVIDER_FIELD] = CUSTOM_PROVIDER
    for name in KIND_SPECIFIC_FIELDS:
        if name != CONFIG_PATH_FIELD and name not in update and not applies(name, kind):
            update[name] = _cleared(name)
    return answers.model_copy(update=update)


def _restrict(path: Path) -> None:
    if os.name == POSIX_OS_NAME:
        path.chmod(OWNER_ONLY_MODE)


def sync_wireguard_config(
    workspace: Workspace, answers: Answers, shell: Shell, *, dry_run: bool = False
) -> SyncResult:
    """Install the chosen config for the file kind; remove the file for any other kind."""
    result = SyncResult()
    target = workspace.wireguard_config_path
    kind = answers.vpn_credential_kind
    if kind is None:
        return result
    if kind is not VpnKind.WIREGUARD_FILE:
        if target.exists():
            result.notes.append(
                f"Removed {target}: gluetun reads it for every provider and a "
                f"{answers.vpn_service_provider or 'native'} setup fails while it is present."
            )
            if not dry_run:
                backup = workspace.backup_dir / target.parent.name / target.name
                backup.parent.mkdir(parents=True, exist_ok=True)
                shutil.move(target, backup)
        return result
    source = Path(answers.wireguard_config_path or "")
    if not answers.wireguard_config_path or not source.is_file():
        if target.is_file():
            return result
        raise WireguardConfigError(f"no WireGuard config to install at {source}")
    text, replaced_host = with_ip_endpoint(source.read_text(encoding=CONFIG_ENCODING), shell)
    if replaced_host is not None:
        result.notes.append(
            f"The config's endpoint {replaced_host} was rewritten to its IP address; "
            "gluetun requires an IP."
        )
    if dry_run:
        return result
    if source.resolve() != target.resolve() or replaced_host is not None:
        atomic_write(target, text, backup_dir=workspace.backup_dir)
        _restrict(target)
        result.notes.append(f"Installed the WireGuard config at {target}.")
    if source.resolve() == upload_path(workspace).resolve():
        source.unlink()
    return result


def move_legacy_config(workspace: Workspace, answers: Answers) -> SyncResult:
    """Move a config the retired overlay used into the always-mounted directory."""
    result = SyncResult()
    legacy = workspace.legacy_wireguard_config_path
    target = workspace.wireguard_config_path
    if answers.vpn_service_provider != CUSTOM_PROVIDER or not legacy.is_file() or target.exists():
        return result
    target.parent.mkdir(parents=True, exist_ok=True)
    shutil.move(legacy, target)
    _restrict(target)
    result.notes.append(f"Moved {legacy} to {target}; compose.wgfile.yml is no longer used.")
    return result
