"""Bring-your-own VPN: credential kinds, the WireGuard config file, and their wiring."""

from __future__ import annotations

from pathlib import Path

import pytest
from fakes import FakeShell, ScriptedPrompter
from pydantic import SecretStr

from medialab_setup.answers import Answers
from medialab_setup.answers_file import read_answers, write_answers
from medialab_setup.bindings import BINDINGS, REQUIRED_FIELDS, Binding
from medialab_setup.checks import CheckResult, CredentialChecker
from medialab_setup.collect import Mode, collect
from medialab_setup.envfile import parse_env_values
from medialab_setup.generate import render_all
from medialab_setup.guides import GUIDES, Check, guide_for
from medialab_setup.scripts import VERIFY_WINDOW_SECONDS, wait_for_doctor
from medialab_setup.vpn_config import (
    WireguardConfigError,
    move_legacy_config,
    sync_wireguard_config,
    upload_path,
    validate,
    validation_error,
    with_inferred_kind,
    with_ip_endpoint,
    with_vpn_kind,
)
from medialab_setup.vpn_kind import (
    CONFIG_PATH_FIELD,
    CUSTOM_PROVIDER,
    FIELDS_BY_KIND,
    KIND_FIELD,
    KIND_SPECIFIC_FIELDS,
    VpnKind,
    infer_kind,
)
from medialab_setup.workspace import GLUETUN_TARGET, ROOT_TARGET, Workspace

PRIVATE_KEY = "cHJpdmF0ZS1rZXktcHJpdmF0ZS1rZXktcHJpdmF0ZTE="
VALID_CONFIG = (
    "[Interface]\n"
    f"PrivateKey = {PRIVATE_KEY}\n"
    "Address = 10.64.0.2/32\n"
    "\n"
    "[Peer]\n"
    "PublicKey = cHVibGljLWtleS1wdWJsaWMta2V5LXB1YmxpYy1rZXk=\n"
    "AllowedIPs = 0.0.0.0/0\n"
    "Endpoint = 198.51.100.7:51820\n"
)
HOSTNAME_ENDPOINT = "se-got-wg-001.example.net"
VPN_TEMPLATE_KEYS = (
    "VPN_SERVICE_PROVIDER",
    "VPN_TYPE",
    "WIREGUARD_PRIVATE_KEY",
    "WIREGUARD_ADDRESSES",
    "OPENVPN_USER",
    "OPENVPN_PASSWORD",
    "SERVER_COUNTRIES",
)
VPN_BINDINGS = (
    Binding(ROOT_TARGET, "MEDIA_HOST_DIR", "media_host_dir"),
    *(binding for binding in BINDINGS if binding.target == GLUETUN_TARGET),
)


class AcceptingChecker(CredentialChecker):
    def run(self, check: Check, value: str) -> CheckResult:
        return CheckResult(ok=True, detail="ok")


def _title(field: str) -> str:
    return guide_for(field).title


def _vpn_workspace(root: Path) -> Workspace:
    template = "".join(
        f"{key}={'wireguard' if key == 'VPN_TYPE' else ''}\n" for key in VPN_TEMPLATE_KEYS
    )
    (root / "gluetun" / "vpn.env.example").write_text(template)
    (root / ".env").write_text("MEDIA_HOST_DIR=E:/Media\n")
    return Workspace(root)


def _config_file(tmp_path: Path, text: str = VALID_CONFIG) -> Path:
    path = tmp_path / "downloaded.conf"
    path.write_text(text)
    return path


def _collect(workspace: Workspace, script: dict[str, list[str]], mode: Mode = Mode.EXPRESS):
    base = {_title(name): [f"value-{name}"] for name in REQUIRED_FIELDS if name != KIND_FIELD}
    base[_title("web_address")] = ["http://192.168.1.20:8081"]
    prompter = ScriptedPrompter({**base, **script})
    collected = collect(
        workspace,
        mode=mode,
        prompter=prompter,
        checker=AcceptingChecker(),
        bindings=VPN_BINDINGS,
    )
    return collected, prompter


def _scripts(tmp_path: Path) -> dict[VpnKind, dict[str, list[str]]]:
    return {
        VpnKind.WIREGUARD_KEY: {
            _title(KIND_FIELD): [VpnKind.WIREGUARD_KEY.value],
            _title("vpn_service_provider"): ["mullvad"],
            _title("wireguard_private_key"): [PRIVATE_KEY],
        },
        VpnKind.WIREGUARD_FILE: {
            _title(KIND_FIELD): [VpnKind.WIREGUARD_FILE.value],
            _title(CONFIG_PATH_FIELD): [str(_config_file(tmp_path))],
        },
        VpnKind.OPENVPN: {
            _title(KIND_FIELD): [VpnKind.OPENVPN.value],
            _title("vpn_service_provider"): ["private internet access"],
            _title("openvpn_user"): ["p1234567"],
            _title("openvpn_password"): ["service-password"],
        },
    }


# Kinds


@pytest.mark.parametrize("kind", list(VpnKind))
def test_each_kind_asks_only_its_own_vpn_fields(
    workspace_root: Path, tmp_path: Path, kind: VpnKind
) -> None:
    workspace = _vpn_workspace(workspace_root)
    _, prompter = _collect(workspace, _scripts(tmp_path)[kind])
    asked_vpn = {field for field in KIND_SPECIFIC_FIELDS if _title(field) in set(prompter.asked)}
    required_own = {
        field for field in FIELDS_BY_KIND[kind] if _title(field) in _scripts(tmp_path)[kind]
    }
    assert required_own <= asked_vpn <= set(FIELDS_BY_KIND[kind])


@pytest.mark.parametrize("kind", list(VpnKind))
def test_custom_mode_asks_every_field_of_the_kind_and_no_other(
    workspace_root: Path, tmp_path: Path, kind: VpnKind
) -> None:
    workspace = _vpn_workspace(workspace_root)
    _, prompter = _collect(workspace, _scripts(tmp_path)[kind], mode=Mode.CUSTOM)
    asked = set(prompter.asked)
    for field in KIND_SPECIFIC_FIELDS:
        assert (_title(field) in asked) == (field in FIELDS_BY_KIND[kind])


@pytest.mark.parametrize("kind", list(VpnKind))
def test_rendered_vpn_env_has_every_key_and_empties_the_unused_ones(
    workspace_root: Path, tmp_path: Path, kind: VpnKind
) -> None:
    workspace = _vpn_workspace(workspace_root)
    collected, _ = _collect(workspace, _scripts(tmp_path)[kind])
    values = parse_env_values(render_all(workspace, collected.answers, VPN_BINDINGS)["gluetun"])
    assert set(values) == set(VPN_TEMPLATE_KEYS)
    expected = {
        VpnKind.WIREGUARD_KEY: {
            "VPN_SERVICE_PROVIDER": "mullvad",
            "VPN_TYPE": "wireguard",
            "WIREGUARD_PRIVATE_KEY": PRIVATE_KEY,
            "WIREGUARD_ADDRESSES": "",
            "OPENVPN_USER": "",
            "OPENVPN_PASSWORD": "",
        },
        VpnKind.WIREGUARD_FILE: {
            "VPN_SERVICE_PROVIDER": CUSTOM_PROVIDER,
            "VPN_TYPE": "wireguard",
            "WIREGUARD_PRIVATE_KEY": "",
            "OPENVPN_USER": "",
            "OPENVPN_PASSWORD": "",
            "SERVER_COUNTRIES": "",
        },
        VpnKind.OPENVPN: {
            "VPN_SERVICE_PROVIDER": "private internet access",
            "VPN_TYPE": "openvpn",
            "WIREGUARD_PRIVATE_KEY": "",
            "WIREGUARD_ADDRESSES": "",
            "OPENVPN_USER": "p1234567",
            "OPENVPN_PASSWORD": "service-password",
        },
    }[kind]
    assert {key: values[key] for key in expected} == expected


def test_switching_kind_clears_the_previous_kinds_values(workspace_root: Path) -> None:
    workspace = _vpn_workspace(workspace_root)
    (workspace_root / "gluetun" / "vpn.env").write_text(
        "VPN_SERVICE_PROVIDER=nordvpn\nVPN_TYPE=wireguard\nWIREGUARD_PRIVATE_KEY=old\n"
    )
    script = {
        _title(KIND_FIELD): [VpnKind.OPENVPN.value],
        _title("openvpn_user"): ["u"],
        _title("openvpn_password"): ["p"],
    }
    collected, _ = _collect(workspace, script, mode=Mode.CUSTOM)
    values = parse_env_values(render_all(workspace, collected.answers, VPN_BINDINGS)["gluetun"])
    assert values["WIREGUARD_PRIVATE_KEY"] == ""
    assert values["VPN_TYPE"] == "openvpn"
    assert values["VPN_SERVICE_PROVIDER"] == "nordvpn"


def test_an_existing_key_install_is_not_asked_its_kind(workspace_root: Path) -> None:
    workspace = _vpn_workspace(workspace_root)
    (workspace_root / "gluetun" / "vpn.env").write_text(
        f"VPN_SERVICE_PROVIDER=nordvpn\nVPN_TYPE=wireguard\nWIREGUARD_PRIVATE_KEY={PRIVATE_KEY}\n"
    )
    collected, prompter = _collect(workspace, {})
    assert not set(prompter.asked) & {_title(f) for f in (KIND_FIELD, *KIND_SPECIFIC_FIELDS)}
    assert collected.answers.vpn_credential_kind is VpnKind.WIREGUARD_KEY


def test_an_invalid_config_path_is_reasked(workspace_root: Path, tmp_path: Path) -> None:
    workspace = _vpn_workspace(workspace_root)
    script = {
        _title(KIND_FIELD): [VpnKind.WIREGUARD_FILE.value],
        _title(CONFIG_PATH_FIELD): [str(tmp_path / "missing.conf"), str(_config_file(tmp_path))],
    }
    collected, prompter = _collect(workspace, script)
    assert prompter.asked.count(_title(CONFIG_PATH_FIELD)) == 2
    assert any("no file at" in note for note in prompter.notes)
    assert collected.answers.wireguard_config_path == str(tmp_path / "downloaded.conf")


@pytest.mark.parametrize(
    ("provider", "vpn_type", "openvpn_user", "kind"),
    [
        (CUSTOM_PROVIDER, "wireguard", None, VpnKind.WIREGUARD_FILE),
        ("privatevpn", "openvpn", "u", VpnKind.OPENVPN),
        ("surfshark", "openvpn", None, VpnKind.OPENVPN),
        ("nordvpn", "wireguard", None, VpnKind.WIREGUARD_KEY),
        (None, None, None, None),
    ],
)
def test_infer_kind_for_installs_made_before_kinds(
    provider: str | None, vpn_type: str | None, openvpn_user: str | None, kind: VpnKind | None
) -> None:
    assert infer_kind(provider=provider, vpn_type=vpn_type, openvpn_user=openvpn_user) is kind


def test_inferred_file_kind_points_at_the_installed_config(tmp_path: Path) -> None:
    installed = _config_file(tmp_path)
    answers = with_inferred_kind(Answers(vpn_service_provider=CUSTOM_PROVIDER), installed)
    assert answers.vpn_credential_kind is VpnKind.WIREGUARD_FILE
    assert answers.wireguard_config_path == str(installed)


def test_with_vpn_kind_derives_type_and_forces_custom_for_a_file() -> None:
    answers = with_vpn_kind(
        Answers(
            vpn_credential_kind=VpnKind.WIREGUARD_FILE,
            vpn_service_provider="mullvad",
            wireguard_private_key=SecretStr("old"),
        )
    )
    assert answers.vpn_service_provider == CUSTOM_PROVIDER
    assert answers.vpn_type == "wireguard"
    assert answers.plain_value("wireguard_private_key") == ""
    assert isinstance(answers.wireguard_private_key, SecretStr)


def test_answers_file_keeps_the_kind_and_never_the_openvpn_password(tmp_path: Path) -> None:
    path = tmp_path / "answers.toml"
    answers = Answers(
        vpn_credential_kind=VpnKind.OPENVPN,
        openvpn_user="u",
        openvpn_password=SecretStr("hunter2"),
    )
    write_answers(path, answers, backup_dir=tmp_path / "bk")
    assert "hunter2" not in path.read_text()
    assert read_answers(path).vpn_credential_kind is VpnKind.OPENVPN


# The config file


@pytest.mark.parametrize(
    ("text", "named"),
    [
        (VALID_CONFIG.replace(f"PrivateKey = {PRIVATE_KEY}\n", ""), "PrivateKey"),
        (VALID_CONFIG.replace("Address = 10.64.0.2/32\n", ""), "Address"),
        (VALID_CONFIG.split("[Peer]")[0], "[Peer]"),
        (VALID_CONFIG.replace("Endpoint = 198.51.100.7:51820\n", ""), "Endpoint"),
        (VALID_CONFIG.replace("198.51.100.7:51820", "198.51.100.7"), "host:port"),
        ("not a config", "WireGuard config"),
    ],
)
def test_validation_names_the_missing_field(text: str, named: str) -> None:
    with pytest.raises(WireguardConfigError, match=None) as raised:
        validate(text)
    assert named in str(raised.value)


def test_a_valid_config_passes(tmp_path: Path) -> None:
    validate(VALID_CONFIG)
    assert validation_error(str(_config_file(tmp_path))) is None


def test_a_hostname_endpoint_is_rewritten_to_its_ip() -> None:
    text = VALID_CONFIG.replace("198.51.100.7", HOSTNAME_ENDPOINT)
    rewritten, host = with_ip_endpoint(text, FakeShell(hosts={HOSTNAME_ENDPOINT: "203.0.113.9"}))
    assert host == HOSTNAME_ENDPOINT
    assert "Endpoint = 203.0.113.9:51820" in rewritten
    assert HOSTNAME_ENDPOINT not in rewritten


def test_an_unresolvable_endpoint_fails() -> None:
    text = VALID_CONFIG.replace("198.51.100.7", HOSTNAME_ENDPOINT)
    with pytest.raises(WireguardConfigError, match="does not resolve"):
        with_ip_endpoint(text, FakeShell())


def test_file_kind_installs_the_config(workspace_root: Path, tmp_path: Path) -> None:
    workspace = Workspace(workspace_root)
    answers = Answers(
        vpn_credential_kind=VpnKind.WIREGUARD_FILE,
        wireguard_config_path=str(_config_file(tmp_path)),
    )
    result = sync_wireguard_config(workspace, answers, FakeShell())
    assert workspace.wireguard_config_path.read_text() == VALID_CONFIG
    assert not any(PRIVATE_KEY in note for note in result.notes)


def test_file_kind_rewrites_a_hostname_and_says_so(workspace_root: Path, tmp_path: Path) -> None:
    workspace = Workspace(workspace_root)
    source = _config_file(tmp_path, VALID_CONFIG.replace("198.51.100.7", HOSTNAME_ENDPOINT))
    answers = Answers(vpn_credential_kind=VpnKind.WIREGUARD_FILE, wireguard_config_path=str(source))
    result = sync_wireguard_config(
        workspace, answers, FakeShell(hosts={HOSTNAME_ENDPOINT: "203.0.113.9"})
    )
    assert "203.0.113.9:51820" in workspace.wireguard_config_path.read_text()
    assert any(HOSTNAME_ENDPOINT in note for note in result.notes)


def test_file_kind_removes_a_wizard_upload_once_installed(workspace_root: Path) -> None:
    workspace = Workspace(workspace_root)
    upload = upload_path(workspace)
    upload.parent.mkdir(parents=True)
    upload.write_text(VALID_CONFIG)
    answers = Answers(vpn_credential_kind=VpnKind.WIREGUARD_FILE, wireguard_config_path=str(upload))
    sync_wireguard_config(workspace, answers, FakeShell())
    assert workspace.wireguard_config_path.exists()
    assert not upload.exists()


def test_file_kind_keeps_an_installed_config_when_no_new_one_is_given(
    workspace_root: Path,
) -> None:
    workspace = Workspace(workspace_root)
    workspace.wireguard_config_path.parent.mkdir(parents=True)
    workspace.wireguard_config_path.write_text(VALID_CONFIG)
    answers = Answers(vpn_credential_kind=VpnKind.WIREGUARD_FILE)
    assert sync_wireguard_config(workspace, answers, FakeShell()).notes == []
    assert workspace.wireguard_config_path.read_text() == VALID_CONFIG


def test_file_kind_without_any_config_fails(workspace_root: Path) -> None:
    answers = Answers(vpn_credential_kind=VpnKind.WIREGUARD_FILE)
    with pytest.raises(WireguardConfigError):
        sync_wireguard_config(Workspace(workspace_root), answers, FakeShell())


@pytest.mark.parametrize("kind", [VpnKind.WIREGUARD_KEY, VpnKind.OPENVPN])
def test_other_kinds_remove_a_config_gluetun_would_trip_on(
    workspace_root: Path, kind: VpnKind
) -> None:
    workspace = Workspace(workspace_root)
    workspace.wireguard_config_path.parent.mkdir(parents=True)
    workspace.wireguard_config_path.write_text(VALID_CONFIG)
    answers = Answers(vpn_credential_kind=kind, vpn_service_provider="nordvpn")
    result = sync_wireguard_config(workspace, answers, FakeShell())
    assert not workspace.wireguard_config_path.exists()
    assert any("Removed" in note for note in result.notes)
    backups = list(workspace.state_dir.rglob("wg0.conf"))
    assert len(backups) == 1


def test_dry_run_changes_no_file(workspace_root: Path) -> None:
    workspace = Workspace(workspace_root)
    workspace.wireguard_config_path.parent.mkdir(parents=True)
    workspace.wireguard_config_path.write_text(VALID_CONFIG)
    answers = Answers(vpn_credential_kind=VpnKind.WIREGUARD_KEY)
    sync_wireguard_config(workspace, answers, FakeShell(), dry_run=True)
    assert workspace.wireguard_config_path.exists()


def test_legacy_config_moves_for_a_custom_install(workspace_root: Path) -> None:
    workspace = Workspace(workspace_root)
    workspace.legacy_wireguard_config_path.write_text(VALID_CONFIG)
    result = move_legacy_config(workspace, Answers(vpn_service_provider=CUSTOM_PROVIDER))
    assert workspace.wireguard_config_path.read_text() == VALID_CONFIG
    assert not workspace.legacy_wireguard_config_path.exists()
    assert result.notes


def test_legacy_config_stays_for_a_native_provider(workspace_root: Path) -> None:
    workspace = Workspace(workspace_root)
    workspace.legacy_wireguard_config_path.write_text(VALID_CONFIG)
    move_legacy_config(workspace, Answers(vpn_service_provider="nordvpn"))
    assert workspace.legacy_wireguard_config_path.exists()
    assert not workspace.wireguard_config_path.exists()


# Guides, bindings, verify


def test_no_guide_carries_a_provider_specific_url_or_command() -> None:
    for guide in GUIDES:
        text = " ".join((guide.url or "", *guide.steps)).lower()
        assert "nordvpn.com" not in text
        assert "nordaccount" not in text
        assert "curl" not in text


def test_every_kind_specific_env_field_has_a_gluetun_binding() -> None:
    bound = {binding.field for binding in BINDINGS if binding.target == GLUETUN_TARGET}
    assert KIND_SPECIFIC_FIELDS - {CONFIG_PATH_FIELD} <= bound
    assert KIND_FIELD not in {binding.field for binding in BINDINGS}


def test_failed_verify_reports_gluetun_errors(workspace_root: Path) -> None:
    shell = FakeShell()
    shell.expect_stream("medialab-doctor", 1)
    shell.expect(
        "logs --no-color",
        stdout=(
            "2026-12-08T20:48:19Z INFO [wireguard] Connecting to 198.51.100.7:51820\n"
            "2026-12-08T20:48:19Z ERROR VPN settings: provider settings: endpoint port is set\n"
        ),
    )
    notes: list[str] = []
    assert not wait_for_doctor(shell, Workspace(workspace_root), notes.append)
    assert sum(shell.slept) >= VERIFY_WINDOW_SECONDS
    assert any("endpoint port is set" in note for note in notes)
    assert not any("Connecting to" in note for note in notes)
