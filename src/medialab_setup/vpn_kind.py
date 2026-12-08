"""How the VPN provider issues credentials, and which answers each way needs.

Spec: `docs/specs/byo-vpn.md` in the workspace. The kind is a setup-owned
answer: it decides which VPN fields are asked and which are written empty,
and it is never written to a service `.env`.
"""

from __future__ import annotations

from enum import StrEnum


class VpnKind(StrEnum):
    WIREGUARD_KEY = "wireguard_key"
    WIREGUARD_FILE = "wireguard_file"
    OPENVPN = "openvpn"


KIND_FIELD = "vpn_credential_kind"
PROVIDER_FIELD = "vpn_service_provider"
VPN_TYPE_FIELD = "vpn_type"
PRIVATE_KEY_FIELD = "wireguard_private_key"
ADDRESSES_FIELD = "wireguard_addresses"
CONFIG_PATH_FIELD = "wireguard_config_path"
OPENVPN_USER_FIELD = "openvpn_user"
OPENVPN_PASSWORD_FIELD = "openvpn_password"
COUNTRIES_FIELD = "server_countries"

# gluetun's names for the custom provider and the two protocols.
CUSTOM_PROVIDER = "custom"
WIREGUARD_TYPE = "wireguard"
OPENVPN_TYPE = "openvpn"

FIELDS_BY_KIND: dict[VpnKind, tuple[str, ...]] = {
    VpnKind.WIREGUARD_KEY: (PROVIDER_FIELD, PRIVATE_KEY_FIELD, ADDRESSES_FIELD, COUNTRIES_FIELD),
    VpnKind.WIREGUARD_FILE: (CONFIG_PATH_FIELD,),
    VpnKind.OPENVPN: (
        PROVIDER_FIELD,
        OPENVPN_USER_FIELD,
        OPENVPN_PASSWORD_FIELD,
        COUNTRIES_FIELD,
    ),
}
REQUIRED_BY_KIND: dict[VpnKind, tuple[str, ...]] = {
    VpnKind.WIREGUARD_KEY: (PROVIDER_FIELD, PRIVATE_KEY_FIELD),
    VpnKind.WIREGUARD_FILE: (CONFIG_PATH_FIELD,),
    VpnKind.OPENVPN: (PROVIDER_FIELD, OPENVPN_USER_FIELD, OPENVPN_PASSWORD_FIELD),
}
TYPE_BY_KIND: dict[VpnKind, str] = {
    VpnKind.WIREGUARD_KEY: WIREGUARD_TYPE,
    VpnKind.WIREGUARD_FILE: WIREGUARD_TYPE,
    VpnKind.OPENVPN: OPENVPN_TYPE,
}
KIND_SPECIFIC_FIELDS: frozenset[str] = frozenset(
    name for fields in FIELDS_BY_KIND.values() for name in fields
)


def parse_kind(value: object) -> VpnKind | None:
    """The kind named by an answer or form value; None when unset or unknown."""
    if isinstance(value, VpnKind):
        return value
    try:
        return VpnKind(str(value)) if value else None
    except ValueError:
        return None


def applies(field: str, kind: VpnKind | None) -> bool:
    """Whether a field is asked under this kind. Kind-specific fields wait for a kind."""
    if field not in KIND_SPECIFIC_FIELDS:
        return True
    return kind is not None and field in FIELDS_BY_KIND[kind]


def kinds_for(field: str) -> tuple[VpnKind, ...]:
    """The kinds that ask a field; empty for fields every kind shares."""
    return tuple(kind for kind, fields in FIELDS_BY_KIND.items() if field in fields)


def required_for(kind: VpnKind | None) -> tuple[str, ...]:
    return REQUIRED_BY_KIND[kind] if kind is not None else ()


def infer_kind(
    *, provider: str | None, vpn_type: str | None, openvpn_user: str | None
) -> VpnKind | None:
    """The kind an install made before kinds existed is using, from its live vpn.env."""
    if not provider:
        return None
    if provider == CUSTOM_PROVIDER:
        return VpnKind.WIREGUARD_FILE
    if openvpn_user or vpn_type == OPENVPN_TYPE:
        return VpnKind.OPENVPN
    return VpnKind.WIREGUARD_KEY
