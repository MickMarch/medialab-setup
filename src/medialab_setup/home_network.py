"""This PC's address at home, for the link to the web UI.

Asked of the network card itself: with a VPN on, the usual way (which address
would reach the internet) answers with the VPN's address.
"""

from __future__ import annotations

import json
import re
import subprocess
from dataclasses import dataclass
from ipaddress import AddressValueError, IPv4Address

from medialab_setup.shell import Shell

WEB_ADDRESS_FIELD = "web_address"
# The port docker-compose.yml publishes the web UI on.
WEB_UI_PORT = 8081
LOOKUP_TIMEOUT_SECONDS = 30
_LOOKUP = (
    "Get-NetIPConfiguration"
    " | Where-Object { $_.IPv4DefaultGateway -and $_.NetAdapter.HardwareInterface }"
    " | Select-Object -First 1"
    " | ForEach-Object { @{"
    " address = @($_.IPv4Address)[0].IPAddress;"
    " router = @($_.IPv4DefaultGateway)[0].NextHop;"
    " device = $_.NetAdapter.MacAddress } }"
    " | ConvertTo-Json -Compress"
)
_ADDRESS = re.compile(
    r"(?:https?://)?(?P<host>[a-z0-9](?:[a-z0-9.-]*[a-z0-9])?)(?::(?P<port>\d{1,5}))?/?",
    re.IGNORECASE,
)
_ONLY_NUMBERS = re.compile(r"[\d.]+")
_MAX_PORT = 65535
_THIS_PC = re.compile(r"localhost|127\..*|0\.0\.0\.0", re.IGNORECASE)


@dataclass(frozen=True)
class HomeNetwork:
    address: str
    router: str
    device: str

    @property
    def web_address(self) -> str:
        return f"http://{self.address}:{WEB_UI_PORT}"

    @property
    def hint(self) -> str:
        return (
            f"Found on this PC: address {self.address}, device (MAC) address {self.device}. "
            f"Your router's page is usually http://{self.router}."
        )


def find_home_network(shell: Shell) -> HomeNetwork | None:
    """None when there is nothing to find or no way to ask; the operator types it then."""
    try:
        result = shell.run(
            ["powershell", "-NoProfile", "-NonInteractive", "-Command", _LOOKUP],
            timeout=LOOKUP_TIMEOUT_SECONDS,
        )
        found = json.loads(result.stdout)
        return HomeNetwork(str(found["address"]), str(found["router"]), str(found["device"]))
    except (OSError, subprocess.SubprocessError, ValueError, KeyError, TypeError):
        return None


def web_address_problem(value: str) -> str | None:
    """What the gateway would refuse too. It completes a bare address by itself."""
    found = _ADDRESS.fullmatch(value.strip())
    if found is None:
        return f"write it like http://192.168.1.20:{WEB_UI_PORT}"
    if _THIS_PC.fullmatch(found["host"]):
        return "this only works on this PC; use its address on your home network"
    if _ONLY_NUMBERS.fullmatch(found["host"]):
        try:
            IPv4Address(found["host"])
        except AddressValueError:
            return f"{found['host']} is not a full address, like 192.168.1.20"
    if found["port"] is not None and not 0 < int(found["port"]) <= _MAX_PORT:
        return f"{found['port']} is not a port"
    return None
