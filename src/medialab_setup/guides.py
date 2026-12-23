"""Where each asked credential comes from: the console URL, the click path, the shape.

Text follows the credential table in the workspace's `docs/secrets.md`.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum

from medialab_setup.home_network import WEB_ADDRESS_FIELD
from medialab_setup.vpn_kind import (
    ADDRESSES_FIELD,
    CONFIG_PATH_FIELD,
    COUNTRIES_FIELD,
    KIND_FIELD,
    OPENVPN_PASSWORD_FIELD,
    OPENVPN_USER_FIELD,
    PRIVATE_KEY_FIELD,
    PROVIDER_FIELD,
    VpnKind,
)

GLUETUN_PROVIDERS_URL = "https://github.com/qdm12/gluetun-wiki/tree/main/setup/providers"
PROVIDER_NOTES_URL = "https://github.com/MickMarch/medialab/blob/main/docs/vpn-providers.md"


class Check(str, Enum):
    """Which live, read-only validation applies to a credential."""

    TMDB = "tmdb"
    JELLYFIN = "jellyfin"
    DISCORD = "discord"


@dataclass(frozen=True)
class Choice:
    value: str
    label: str


@dataclass(frozen=True)
class Guide:
    field: str
    title: str
    url: str | None
    steps: tuple[str, ...]
    looks_like: str
    check: Check | None = None
    secret: bool = True
    # A fixed set of answers, shown as a select instead of a text field.
    choices: tuple[Choice, ...] = ()
    # The wizard takes a file upload for this field instead of a typed path.
    upload: bool = False


GUIDES: tuple[Guide, ...] = (
    Guide(
        field="media_host_dir",
        title="Media root folder",
        url=None,
        steps=(
            "A folder on a drive with room for your library, for example F:/Media.",
            "Movies, Shows and the _incoming staging folders are created inside it.",
            "Never add _incoming as a Jellyfin library.",
        ),
        looks_like="F:/Media",
        secret=False,
    ),
    Guide(
        field="timezone",
        title="Timezone for container logs",
        url="https://en.wikipedia.org/wiki/List_of_tz_database_time_zones",
        steps=("An IANA zone name such as America/Toronto.",),
        looks_like="America/Toronto",
        secret=False,
    ),
    Guide(
        field="tmdb_api_key",
        title="TMDB API key (v3)",
        url="https://www.themoviedb.org/settings/api",
        steps=(
            "Sign in to themoviedb.org, open Settings, then API.",
            "Request a v3 developer key; the application can be described as personal use.",
            "Copy the value labelled API Key (v3 auth), not the Read Access Token.",
        ),
        looks_like="32 hexadecimal characters",
        check=Check.TMDB,
    ),
    Guide(
        field="jellyfin_api_key",
        title="Jellyfin API key",
        url="http://127.0.0.1:8096/web/#/dashboard/keys",
        steps=(
            "Open the Jellyfin dashboard on this machine, Administration, then API Keys.",
            "Add a key named medialab and copy it.",
        ),
        looks_like="32 hexadecimal characters",
        check=Check.JELLYFIN,
    ),
    Guide(
        field="discord_token",
        title="Discord bot token",
        url="https://discord.com/developers/applications",
        steps=(
            "Create an application, open its Bot page, and reset the token to reveal it.",
            "On the same page turn Public Bot off. Privileged Gateway Intents can stay off.",
            "Invite the bot to your server with the bot scope.",
            "Once medialab runs, write anything to the bot in a private message, then approve "
            "yourself in the web UI under Settings, Discord people.",
        ),
        looks_like="three dot-separated base64 groups",
        check=Check.DISCORD,
    ),
    Guide(
        field="discord_guild_id",
        title="Discord server id",
        url="https://support.discord.com/hc/en-us/articles/206346498",
        steps=(
            "Enable Developer Mode in Discord's Advanced settings.",
            "Right-click your server name and choose Copy Server ID.",
        ),
        looks_like="17 to 20 digits",
        secret=False,
    ),
    Guide(
        field="discord_notify_webhook_url",
        title="Discord notification webhook (optional)",
        url="https://support.discord.com/hc/en-us/articles/228383668",
        steps=(
            "In the target channel: Edit Channel, Integrations, Webhooks, New Webhook.",
            "Copy the webhook URL. Anyone holding it can post to the channel.",
            "Leave empty to skip completion notifications.",
        ),
        looks_like="https://discord.com/api/webhooks/...",
    ),
    Guide(
        field="web_password",
        title="Web UI password",
        url=None,
        steps=("Choose a strong password for the browser UI; the cookie secret is generated.",),
        looks_like="any strong passphrase",
    ),
    Guide(
        field=WEB_ADDRESS_FIELD,
        title="Web UI address at home",
        url=None,
        steps=(
            "The address your phone or TV uses to open the web UI on your home network. Setup "
            "fills in this PC's address; the Discord bot gives it to the people you approve.",
            "Your router can give this PC another address later, and the link would stop "
            "working. Reserve it once: open your router's page, sign in, and find DHCP "
            "reservation (also called address reservation or static lease), often under LAN.",
            "Pick this PC from the list of devices, or type its device (MAC) address, give it "
            "the address it has now, and save.",
            "To look the address up yourself: run ipconfig and take the IPv4 Address of your "
            "Ethernet or Wi-Fi adapter, not the one of a VPN.",
            "Change it later in the web UI under Settings, web_address, or by writing "
            "'change the link' to the bot. Never forward the port on your router.",
        ),
        looks_like="http://192.168.1.20:8081",
        secret=False,
    ),
    Guide(
        field=KIND_FIELD,
        title="How your VPN provider gives you credentials",
        url=PROVIDER_NOTES_URL,
        steps=(
            "WireGuard key: your provider shows a WireGuard private key on its manual-setup page "
            "(NordVPN, Surfshark, Proton, Windscribe and others).",
            "WireGuard config file: your provider lets you download a .conf file "
            "(Mullvad, Proton, AirVPN, IVPN and most others).",
            "OpenVPN: your provider only supports OpenVPN here (PIA, ExpressVPN, IPVanish, "
            "PureVPN and others).",
            "Pick WireGuard whenever your provider offers it: it is faster and never needs "
            "your account password.",
        ),
        looks_like="WireGuard key",
        secret=False,
        choices=(
            Choice(VpnKind.WIREGUARD_KEY.value, "WireGuard key"),
            Choice(VpnKind.WIREGUARD_FILE.value, "WireGuard config file (.conf)"),
            Choice(VpnKind.OPENVPN.value, "OpenVPN username and password"),
        ),
    ),
    Guide(
        field=PROVIDER_FIELD,
        title="VPN provider (gluetun name)",
        url=GLUETUN_PROVIDERS_URL,
        steps=(
            "Your provider's name as gluetun spells it; the linked list has one page per provider.",
            "Lower case; a few names contain spaces, such as private internet access.",
        ),
        looks_like="mullvad",
        secret=False,
    ),
    Guide(
        field=PRIVATE_KEY_FIELD,
        title="WireGuard private key",
        url=PROVIDER_NOTES_URL,
        steps=(
            "Open your provider's manual or router setup page and choose WireGuard.",
            "Generate or reveal the private key for a new device and copy it.",
            "The linked notes give the exact steps for common providers.",
            "This key is not your account password and can be revoked from the provider's site.",
        ),
        looks_like="44 base64 characters ending in =",
    ),
    Guide(
        field=ADDRESSES_FIELD,
        title="WireGuard address (if your provider lists one)",
        url=GLUETUN_PROVIDERS_URL,
        steps=(
            "Some providers assign the tunnel an address along with the key; it is on the same "
            "setup page, or in the Address line of a downloaded config.",
            "Leave empty when your provider's gluetun page does not ask for it.",
        ),
        looks_like="10.64.222.21/32",
        secret=False,
    ),
    Guide(
        field=CONFIG_PATH_FIELD,
        title="WireGuard config file",
        url=PROVIDER_NOTES_URL,
        steps=(
            "Download a WireGuard configuration for one server from your provider's site.",
            "Give the full path to the downloaded .conf file; setup checks it and copies it "
            "into the workspace.",
            "A server name in the Endpoint line is resolved to its IP address, which gluetun "
            "requires.",
        ),
        looks_like="C:/Users/you/Downloads/wg0.conf",
        secret=False,
        upload=True,
    ),
    Guide(
        field=OPENVPN_USER_FIELD,
        title="OpenVPN username",
        url=PROVIDER_NOTES_URL,
        steps=(
            "Many providers issue separate OpenVPN credentials on their manual-setup page; "
            "use those when offered.",
            "Some providers (PrivateVPN, for one) use your account login here.",
        ),
        looks_like="the service username from your provider",
        secret=False,
    ),
    Guide(
        field=OPENVPN_PASSWORD_FIELD,
        title="OpenVPN password",
        url=PROVIDER_NOTES_URL,
        steps=(
            "Use the OpenVPN service password when your provider issues one.",
            "If your provider has no separate OpenVPN credentials, this is your account "
            "password. It is stored only in gluetun/vpn.env on this machine. WireGuard avoids "
            "this; prefer it when your provider offers it.",
        ),
        looks_like="the service password from your provider",
    ),
    Guide(
        field=COUNTRIES_FIELD,
        title="VPN exit country",
        url=None,
        steps=(
            "A country your provider has servers in, for example Canada.",
            "Leave empty to let gluetun pick.",
        ),
        looks_like="Canada",
        secret=False,
    ),
)


def guide_for(field: str) -> Guide:
    for guide in GUIDES:
        if guide.field == field:
            return guide
    raise KeyError(field)
