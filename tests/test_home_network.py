import subprocess

import pytest
from fakes import FakeShell

from medialab_setup.home_network import HomeNetwork, find_home_network, web_address_problem

FOUND = '{"address":"192.168.1.20","router":"192.168.1.1","device":"AA-BB"}'


def test_the_address_comes_from_the_network_card() -> None:
    shell = FakeShell()
    shell.expect("HardwareInterface", stdout=FOUND)
    home = find_home_network(shell)
    assert home == HomeNetwork(address="192.168.1.20", router="192.168.1.1", device="AA-BB")
    assert home.web_address == "http://192.168.1.20:8081"


@pytest.mark.parametrize("answer", ["", "oops", "[]", "{}", "null"])
def test_nothing_found_is_not_an_error(answer: str) -> None:
    shell = FakeShell()
    shell.expect("HardwareInterface", stdout=answer)
    assert find_home_network(shell) is None


@pytest.mark.parametrize(
    "error", [FileNotFoundError("powershell"), subprocess.TimeoutExpired("powershell", 1)]
)
def test_no_way_to_ask_is_not_an_error(monkeypatch: pytest.MonkeyPatch, error: Exception) -> None:
    def run(*_: object, **__: object) -> None:
        raise error

    shell = FakeShell()
    monkeypatch.setattr(shell, "run", run)
    assert find_home_network(shell) is None


@pytest.mark.parametrize("value", ["192.168.1.20", "http://192.168.1.20:8081/", "gamingpc.local"])
def test_usable(value: str) -> None:
    assert web_address_problem(value) is None


@pytest.mark.parametrize(
    "value",
    [
        "localhost",
        "127.0.0.1:8081",
        "ftp://x",
        "http://a/b",
        "a b",
        "192.168.1",
        "192.168.1.999",
        "192.168.1.20:0",
        "10.0.0.1:99999",
    ],
)
def test_unusable(value: str) -> None:
    assert web_address_problem(value)
