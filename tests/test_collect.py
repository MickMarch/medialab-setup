from __future__ import annotations

from pathlib import Path

import pytest
from fakes import ScriptedPrompter
from pydantic import SecretStr

from medialab_setup.answers import Answers
from medialab_setup.answers_file import write_answers
from medialab_setup.bindings import ASKED_FIELDS, Binding, required_fields
from medialab_setup.checks import CheckResult, CredentialChecker
from medialab_setup.collect import Collected, CollectError, Mode, Source, collect
from medialab_setup.guides import Check, guide_for
from medialab_setup.home_network import WEB_ADDRESS_FIELD, HomeNetwork
from medialab_setup.vpn_kind import KIND_FIELD, VpnKind, applies
from medialab_setup.workspace import GLUETUN_TARGET, ROOT_TARGET, Workspace

# The fixture install answers with a WireGuard key, the kind most tests walk through.
KEY_KIND_REQUIRED = required_fields(VpnKind.WIREGUARD_KEY)

FIXTURE_BINDINGS = (
    Binding(ROOT_TARGET, "MEDIA_HOST_DIR", "media_host_dir"),
    Binding("svc-a", "SHARED_KEY", "tmdb_api_key"),
    Binding("svc-b", "API_KEY", "orchestrator_api_key"),
    Binding(GLUETUN_TARGET, "WIREGUARD_PRIVATE_KEY", "wireguard_private_key"),
)


class FakeChecker(CredentialChecker):
    def __init__(self, results: dict[str, CheckResult] | None = None) -> None:
        super().__init__()
        self.results = results or {}
        self.calls: list[tuple[Check, str]] = []

    def run(self, check: Check, value: str) -> CheckResult:
        self.calls.append((check, value))
        return self.results.get(value, CheckResult(ok=True, detail="ok"))


def _title(field: str) -> str:
    return guide_for(field).title


def _full_script() -> dict[str, list[str]]:
    script = {_title(name): [f"value-{name}"] for name in KEY_KIND_REQUIRED}
    script[_title(KIND_FIELD)] = [VpnKind.WIREGUARD_KEY.value]
    script[_title(WEB_ADDRESS_FIELD)] = ["http://192.168.1.20:8081"]
    return script


def test_express_asks_only_required_missing_fields(workspace_root: Path) -> None:
    (workspace_root / ".env").write_text("MEDIA_HOST_DIR=E:/Media\n")
    prompter = ScriptedPrompter(_full_script())
    collected = collect(
        Workspace(workspace_root),
        mode=Mode.EXPRESS,
        prompter=prompter,
        checker=FakeChecker(),
        bindings=FIXTURE_BINDINGS,
    )
    assert _title("media_host_dir") not in prompter.asked
    assert set(prompter.asked) == {_title(n) for n in KEY_KIND_REQUIRED if n != "media_host_dir"}
    assert collected.sources["media_host_dir"] is Source.EXISTING
    assert collected.sources["tmdb_api_key"] is Source.PROMPT
    assert collected.sources["timezone"] is Source.DEFAULT
    assert collected.answers.orchestrator_api_key is not None


def test_guide_is_shown_and_url_opened_on_confirm(workspace_root: Path) -> None:
    prompter = ScriptedPrompter(_full_script(), confirms=True)
    opened: list[str] = []
    collect(
        Workspace(workspace_root),
        mode=Mode.EXPRESS,
        prompter=prompter,
        checker=FakeChecker(),
        opener=opened.append,
        bindings=FIXTURE_BINDINGS,
    )
    assert any(_title("tmdb_api_key") in note for note in prompter.notes)
    assert guide_for("tmdb_api_key").url in opened
    assert guide_for("media_host_dir").url is None


def test_failed_check_reprompts_until_accepted(workspace_root: Path) -> None:
    script = _full_script()
    script[_title("tmdb_api_key")] = ["bad", "good"]
    checker = FakeChecker({"bad": CheckResult(ok=False, detail="TMDB rejected the key")})
    prompter = ScriptedPrompter(script)
    collected = collect(
        Workspace(workspace_root),
        mode=Mode.EXPRESS,
        prompter=prompter,
        checker=checker,
        bindings=FIXTURE_BINDINGS,
    )
    assert [value for _, value in checker.calls if _ is Check.TMDB] == ["bad", "good"]
    assert collected.answers.tmdb_api_key is not None
    assert collected.answers.tmdb_api_key.get_secret_value() == "good"
    assert "TMDB rejected the key" in prompter.notes


def test_offline_check_is_a_warning_not_a_block(workspace_root: Path) -> None:
    script = _full_script()
    checker = FakeChecker(
        {f"value-{n}": CheckResult.offline(OSError("down")) for n in KEY_KIND_REQUIRED}
    )
    collected = collect(
        Workspace(workspace_root),
        mode=Mode.EXPRESS,
        prompter=ScriptedPrompter(script),
        checker=checker,
        bindings=FIXTURE_BINDINGS,
    )
    assert collected.warnings
    assert all("unverified" in warning for warning in collected.warnings)


def test_answers_file_fills_gaps_but_existing_env_wins(workspace_root: Path) -> None:
    (workspace_root / ".env").write_text("MEDIA_HOST_DIR=E:/Media\n")
    answers_path = workspace_root / "answers.toml"
    write_answers(
        answers_path,
        Answers(media_host_dir="Z:/Other", timezone="Europe/Paris", discord_guild_id="1234"),
        backup_dir=workspace_root / "bk",
    )
    collected = collect(
        Workspace(workspace_root),
        mode=Mode.EXPRESS,
        prompter=ScriptedPrompter(_full_script()),
        checker=FakeChecker(),
        answers_file=answers_path,
        bindings=FIXTURE_BINDINGS,
    )
    assert collected.answers.media_host_dir == "E:/Media"
    assert collected.sources["media_host_dir"] is Source.EXISTING
    assert collected.answers.timezone == "Europe/Paris"
    assert collected.sources["timezone"] is Source.ANSWERS_FILE
    assert collected.sources["discord_guild_id"] is Source.ANSWERS_FILE


def test_non_interactive_with_missing_values_fails(workspace_root: Path) -> None:
    with pytest.raises(CollectError, match="tmdb_api_key"):
        collect(
            Workspace(workspace_root),
            mode=Mode.EXPRESS,
            prompter=ScriptedPrompter({}),
            checker=FakeChecker(),
            interactive=False,
            bindings=FIXTURE_BINDINGS,
        )


def test_required_field_rejects_empty_answer(workspace_root: Path) -> None:
    script = _full_script()
    script[_title("web_password")] = ["", "finally"]
    prompter = ScriptedPrompter(script)
    collected = collect(
        Workspace(workspace_root),
        mode=Mode.EXPRESS,
        prompter=prompter,
        checker=FakeChecker(),
        bindings=FIXTURE_BINDINGS,
    )
    assert collected.answers.web_password is not None
    assert collected.answers.web_password.get_secret_value() == "finally"
    assert "A value is required." in prompter.notes


def test_custom_asks_every_field_and_unbound_template_keys(workspace_root: Path) -> None:
    script = _full_script()
    script["svc-a: TUNABLE"] = ["42"]
    prompter = ScriptedPrompter(script)
    collected = collect(
        Workspace(workspace_root),
        mode=Mode.CUSTOM,
        prompter=prompter,
        checker=FakeChecker(),
        bindings=FIXTURE_BINDINGS,
    )
    for name in ASKED_FIELDS:
        assert (_title(name) in prompter.asked) == applies(name, VpnKind.WIREGUARD_KEY)
    assert "svc-a: TUNABLE" in prompter.asked
    assert "svc-a: API_KEY" in prompter.asked
    assert "root: TZ" in prompter.asked
    assert collected.answers.extra == {"svc-a": {"TUNABLE": "42"}}


def test_custom_keeps_current_secret_on_empty_answer(workspace_root: Path) -> None:
    (workspace_root / "svc-a" / ".env").write_text("SHARED_KEY=keep\n")
    script = _full_script()
    script[_title("tmdb_api_key")] = [""]
    collected = collect(
        Workspace(workspace_root),
        mode=Mode.CUSTOM,
        prompter=ScriptedPrompter(script),
        checker=FakeChecker(),
        bindings=FIXTURE_BINDINGS,
    )
    assert collected.answers.tmdb_api_key is not None
    assert collected.answers.tmdb_api_key.get_secret_value() == "keep"


def test_secret_values_never_appear_in_notes(workspace_root: Path) -> None:
    prompter = ScriptedPrompter(_full_script())
    collect(
        Workspace(workspace_root),
        mode=Mode.EXPRESS,
        prompter=prompter,
        checker=FakeChecker(),
        bindings=FIXTURE_BINDINGS,
    )
    joined = "\n".join(prompter.notes)
    for name in KEY_KIND_REQUIRED:
        if guide_for(name).secret:
            assert f"value-{name}" not in joined


def test_fake_secret_type_roundtrip() -> None:
    assert SecretStr("x").get_secret_value() == "x"


def test_non_secret_prompt_is_prefilled_with_the_template_default(workspace_root: Path) -> None:
    script = _full_script()
    script[_title("media_host_dir")] = [""]
    prompter = ScriptedPrompter(script)
    collected = collect(
        Workspace(workspace_root),
        mode=Mode.EXPRESS,
        prompter=prompter,
        checker=FakeChecker(),
        bindings=FIXTURE_BINDINGS,
    )
    assert collected.answers.media_host_dir == "F:/Media"
    assert "A value is required." not in prompter.notes


def test_secret_prompt_is_never_prefilled(workspace_root: Path) -> None:
    (workspace_root / "svc-a" / ".env.example").write_text("API_KEY=\nSHARED_KEY=leaked-default\n")
    script = _full_script()
    script[_title("tmdb_api_key")] = ["", "real"]
    prompter = ScriptedPrompter(script)
    collected = collect(
        Workspace(workspace_root),
        mode=Mode.EXPRESS,
        prompter=prompter,
        checker=FakeChecker(),
        bindings=FIXTURE_BINDINGS,
    )
    assert collected.answers.tmdb_api_key is not None
    assert collected.answers.tmdb_api_key.get_secret_value() == "real"


HOME = HomeNetwork(address="192.168.1.20", router="192.168.1.1", device="AA-BB-CC-DD-EE-FF")


def _collect(root: Path, prompter: ScriptedPrompter, **options: object) -> Collected:
    arguments: dict[str, object] = {"find_home": lambda: HOME, **options}
    return collect(
        Workspace(root),
        mode=Mode.EXPRESS,
        prompter=prompter,
        checker=FakeChecker(),
        bindings=FIXTURE_BINDINGS,
        **arguments,  # type: ignore[arg-type]
    )


def test_the_found_web_address_is_offered_with_how_to_reserve_it(workspace_root: Path) -> None:
    script = _full_script()
    del script[_title(WEB_ADDRESS_FIELD)]
    prompter = ScriptedPrompter(script)
    collected = _collect(workspace_root, prompter)
    assert collected.answers.web_address == "http://192.168.1.20:8081"
    notes = "\n".join(prompter.notes)
    assert "DHCP reservation" in notes
    assert "AA-BB-CC-DD-EE-FF" in notes and "http://192.168.1.1" in notes


@pytest.mark.parametrize("unusable", ["localhost:8081", "http://127.0.0.1:8081", "on the fridge"])
def test_an_unusable_web_address_is_asked_again(workspace_root: Path, unusable: str) -> None:
    script = _full_script()
    script[_title(WEB_ADDRESS_FIELD)] = [unusable, "192.168.1.30"]
    collected = _collect(workspace_root, ScriptedPrompter(script))
    assert collected.answers.web_address == "192.168.1.30"


def test_the_web_address_never_stops_a_run_without_a_terminal(workspace_root: Path) -> None:
    path = workspace_root / "answers.toml"
    write_answers(path, Answers(discord_guild_id="1"), backup_dir=workspace_root / "bk")
    with pytest.raises(CollectError) as refused:
        _collect(workspace_root, ScriptedPrompter(), answers_file=path, interactive=False)
    assert WEB_ADDRESS_FIELD not in str(refused.value)


@pytest.mark.parametrize(("home", "address"), [(HOME, HOME.web_address), (None, None)])
def test_without_a_terminal_the_found_web_address_is_used(
    workspace_root: Path, monkeypatch: pytest.MonkeyPatch, home: HomeNetwork | None, address: str
) -> None:
    monkeypatch.setattr("medialab_setup.collect.required_fields", lambda _: (WEB_ADDRESS_FIELD,))
    collected = _collect(
        workspace_root, ScriptedPrompter(), interactive=False, find_home=lambda: home
    )
    assert collected.answers.web_address == address
    assert (collected.sources[WEB_ADDRESS_FIELD] is Source.FOUND) is (home is not None)


def test_the_address_saved_in_the_gateway_is_offered_first(workspace_root: Path) -> None:
    script = _full_script()
    del script[_title(WEB_ADDRESS_FIELD)]
    saved = "http://192.168.1.77:8081"
    collected = _collect(workspace_root, ScriptedPrompter(script), saved_address=lambda _: saved)
    assert collected.answers.web_address == saved


def test_an_unusable_address_in_the_answers_file_is_asked_again(workspace_root: Path) -> None:
    path = workspace_root / "answers.toml"
    write_answers(path, Answers(web_address="localhost:8081"), backup_dir=workspace_root / "bk")
    collected = _collect(workspace_root, ScriptedPrompter(_full_script()), answers_file=path)
    assert collected.answers.web_address == "http://192.168.1.20:8081"
    assert any("localhost:8081 not used" in warning for warning in collected.warnings)
