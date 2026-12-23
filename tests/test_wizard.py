from __future__ import annotations

from pathlib import Path

import pytest
from fakes import FakeShell
from fastapi.testclient import TestClient
from markupsafe import escape
from pydantic import SecretStr

from medialab_setup.answers import Answers
from medialab_setup.bindings import ASKED_FIELDS, REQUIRED_FIELDS, required_fields
from medialab_setup.checks import CheckResult, CredentialChecker
from medialab_setup.collect import CollectError
from medialab_setup.envfile import parse_env_values
from medialab_setup.guides import Check, guide_for
from medialab_setup.jellyfin_client import JellyfinClient, Library
from medialab_setup.preflight import JELLYFIN_HEALTH_URL
from medialab_setup.saved_address import saved_web_address
from medialab_setup.vpn_config import upload_path
from medialab_setup.vpn_kind import KIND_FIELD, VpnKind
from medialab_setup.wizard.app import (
    IDLE_TIMEOUT_SECONDS,
    TOKEN_COOKIE,
    WizardState,
    create_app,
    should_stop,
)
from medialab_setup.wizard.log import LineLog
from medialab_setup.wizard.prompter import WebPrompter, extra_field_name
from medialab_setup.wizard.runner import RunState, start_run
from medialab_setup.workspace import Workspace

REAL_SERVICES = ("torrent-downloader", "medialab-jellyfin", "medialab-bot", "medialab-web")
EXAMPLES = {
    "torrent-downloader": (
        "API_KEY=\nQB_API_KEY=\nTMDB_API_KEY=\n# Minimum seeders.\nMINIMUM_SEEDERS=10\n"
    ),
    "medialab-jellyfin": "JELLYFIN_HOST=127.0.0.1\nJELLYFIN_API_KEY=\nAPI_KEY=\n",
    "medialab-bot": "DISCORD_TOKEN=\nDISCORD_GUILD_ID=\nORCHESTRATOR_API_KEY=\n",
    "medialab-web": "ORCHESTRATOR_API_KEY=\nWEB_PASSWORD=\nWEB_SECRET_KEY=\n",
}


class ScriptedChecker(CredentialChecker):
    def __init__(self, bad: set[str] | None = None, offline: bool = False) -> None:
        super().__init__()
        self.bad = bad or set()
        self.offline = offline

    def run(self, check: Check, value: str) -> CheckResult:
        if self.offline:
            return CheckResult.offline(OSError("down"))
        if value in self.bad:
            return CheckResult(ok=False, detail="rejected (HTTP 401)")
        return CheckResult(ok=True, detail="accepted")


class FakeJellyfin(JellyfinClient):
    def list_libraries(self) -> list[Library]:
        return [Library("Movies", "movies", ("F:/Media/Movies",))]

    def create_library(self, name: str, collection_type: str, path: str) -> None:
        return None


def _workspace(root: Path) -> Workspace:
    compose = "services:\n" + "".join(
        f"  {svc}:\n    build:\n      context: ./{svc}\n" for svc in REAL_SERVICES
    )
    (root / "docker-compose.yml").write_text(compose)
    for svc, text in EXAMPLES.items():
        (root / svc).mkdir()
        (root / svc / ".env.example").write_text(text)
    return Workspace(root)


def _shell() -> FakeShell:
    shell = FakeShell(http={JELLYFIN_HEALTH_URL: "Healthy"})
    shell.expect("git -C", stdout=" abc x (v1)\n")
    shell.expect("docker info", stdout="28.0.0\n")
    return shell


def _client(root: Path, checker: CredentialChecker | None = None) -> tuple[TestClient, WizardState]:
    root.mkdir(exist_ok=True)
    state = WizardState(
        workspace=_workspace(root),
        shell=_shell(),
        checker=checker or ScriptedChecker(),
        make_jellyfin_client=FakeJellyfin,
    )
    client = TestClient(create_app(state), follow_redirects=False)
    return client, state


def _enter(client: TestClient, state: WizardState) -> None:
    response = client.get(f"/?t={state.token}")
    assert response.status_code == 303
    assert client.cookies.get(TOKEN_COOKIE) == state.token


def _full_form(media: Path) -> dict[str, str]:
    form = {name: f"value-{name}" for name in required_fields(VpnKind.WIREGUARD_KEY)}
    form[KIND_FIELD] = VpnKind.WIREGUARD_KEY.value
    form["media_host_dir"] = media.as_posix()
    form["web_address"] = "http://192.168.1.20:8081"
    return form


def test_entry_requires_the_token(workspace_root: Path) -> None:
    client, state = _client(workspace_root)
    assert client.get("/").status_code == 403
    assert client.get("/?t=wrong").status_code == 403
    assert client.get("/prereqs").status_code == 403
    _enter(client, state)
    assert client.get("/prereqs").status_code == 200


def test_prereqs_page_lists_preflight_rows(workspace_root: Path) -> None:
    client, state = _client(workspace_root)
    _enter(client, state)
    html = client.get("/prereqs").text
    for name in ("Git", "uv", "Docker Desktop", "Jellyfin Server", "compose project"):
        assert name in html
    assert "Continue" in html


def test_missing_prereq_shows_install_button_and_installs(workspace_root: Path) -> None:
    client, state = _client(workspace_root)
    state.shell.commands.discard("uv")  # type: ignore[attr-defined]
    state.shell.install_adds["astral-sh.uv"] = "uv"  # type: ignore[attr-defined]
    _enter(client, state)
    html = client.get("/prereqs").text
    assert "Install" in html and "Fix the failing rows" in html
    row = client.post("/prereqs/install/uv").text
    assert "installed via winget" in row


def test_credentials_page_has_a_field_and_help_per_asked_value(workspace_root: Path) -> None:
    client, state = _client(workspace_root)
    _enter(client, state)
    html = client.get("/credentials").text
    for name in ASKED_FIELDS:
        guide = guide_for(name)
        assert f'name="{name}"' in html
        assert guide.title in html
        assert str(escape(guide.steps[0])) in html
        if guide.url:
            assert guide.url in html
    for name in REQUIRED_FIELDS:
        assert f'id="field-{name}"' in html
    assert 'type="password"' in html
    assert "value-" not in html


def test_advanced_section_lists_unbound_template_keys_with_help(workspace_root: Path) -> None:
    client, state = _client(workspace_root)
    _enter(client, state)
    html = client.get("/credentials").text
    assert extra_field_name("torrent-downloader", "MINIMUM_SEEDERS") in html
    assert "Minimum seeders." in html
    assert extra_field_name("torrent-downloader", "TMDB_API_KEY") not in html


def test_blur_check_states(workspace_root: Path) -> None:
    client, state = _client(workspace_root, ScriptedChecker(bad={"bad"}))
    _enter(client, state)
    assert "accepted" in client.post("/check/tmdb_api_key", data={"value": "good"}).text
    assert "rejected" in client.post("/check/tmdb_api_key", data={"value": "bad"}).text
    assert client.post("/check/tmdb_api_key", data={"value": ""}).text.strip() == ""
    assert client.post("/check/nope", data={"value": "x"}).status_code == 404
    offline, offline_state = _client(workspace_root / "o", ScriptedChecker(offline=True))
    _enter(offline, offline_state)
    assert "unverified" in offline.post("/check/tmdb_api_key", data={"value": "k"}).text


def test_submit_rejects_missing_required_and_rejected_keys(
    workspace_root: Path, tmp_path: Path
) -> None:
    client, state = _client(workspace_root, ScriptedChecker(bad={"value-tmdb_api_key"}))
    _enter(client, state)
    partial = _full_form(tmp_path / "media")
    partial.pop("web_password")
    html = client.post("/credentials", data=partial).text
    assert "Web UI password is required" in html
    assert "TMDB API key (v3) was rejected" in html
    assert state.run is None


def test_submit_starts_run_and_streams_to_result(workspace_root: Path, tmp_path: Path) -> None:
    client, state = _client(workspace_root)
    _enter(client, state)
    form = _full_form(tmp_path / "media")
    form[extra_field_name("torrent-downloader", "MINIMUM_SEEDERS")] = "42"
    response = client.post("/credentials", data=form)
    assert response.status_code == 303 and response.headers["location"] == "/run"
    assert state.run is not None
    assert state.run.thread is not None
    state.run.thread.join(timeout=10)
    assert state.run.state is RunState.SUCCEEDED, state.run.log.lines
    events = client.get("/events?after=0").text
    assert "medialab-build.sh" in events and "See result" in events
    result = client.get("/result").text
    assert "The stack is up" in result
    written = parse_env_values((workspace_root / "torrent-downloader" / ".env").read_text())
    assert written["TMDB_API_KEY"] == "value-tmdb_api_key"
    assert written["MINIMUM_SEEDERS"] == "42"
    assert (tmp_path / "media" / "_incoming" / "Shows").is_dir()
    for page in (events, result, client.get("/credentials").text):
        assert "value-tmdb_api_key" not in page
        assert "value-web_password" not in page


def test_failed_doctor_shows_stopped_result(workspace_root: Path, tmp_path: Path) -> None:
    client, state = _client(workspace_root)
    state.shell.expect_stream("medialab-doctor.sh", 1)  # type: ignore[attr-defined]
    _enter(client, state)
    client.post("/credentials", data=_full_form(tmp_path / "media"))
    assert state.run is not None and state.run.thread is not None
    state.run.thread.join(timeout=10)
    assert state.run.state is RunState.FAILED
    assert "Install stopped" in client.get("/result").text


def test_prefilled_secret_is_marked_set_and_kept_on_blank(
    workspace_root: Path, tmp_path: Path
) -> None:
    client, state = _client(workspace_root)
    (workspace_root / "torrent-downloader" / ".env").write_text("TMDB_API_KEY=keep-me\n")
    _enter(client, state)
    html = client.get("/credentials").text
    assert "already set" in html and "keep-me" not in html
    form = _full_form(tmp_path / "media")
    form["tmdb_api_key"] = ""
    client.post("/credentials", data=form)
    assert state.run is not None and state.run.thread is not None
    state.run.thread.join(timeout=10)
    written = parse_env_values((workspace_root / "torrent-downloader" / ".env").read_text())
    assert written["TMDB_API_KEY"] == "keep-me"


def test_done_stops_and_idle_stops_only_when_not_running(workspace_root: Path) -> None:
    client, state = _client(workspace_root)
    _enter(client, state)
    assert not should_stop(state)
    assert should_stop(state, now=state.last_activity + IDLE_TIMEOUT_SECONDS)
    state.run = start_run(state.workspace, state.shell, state.checker, {}, in_thread=False)
    state.run.state = RunState.RUNNING
    assert not should_stop(state, now=state.last_activity + IDLE_TIMEOUT_SECONDS)
    state.run.state = RunState.FAILED
    client.post("/done")
    assert should_stop(state)


def test_web_prompter_answers_from_form_and_never_confirms() -> None:
    log = LineLog()
    prompter = WebPrompter({"tmdb_api_key": " k ", extra_field_name("svc", "X"): "7"}, log)
    assert prompter.secret(guide_for("tmdb_api_key").title, has_current=False, help_text="") == "k"
    assert prompter.text("svc: X", default="1", help_text="") == "7"
    assert prompter.text("svc: Y", default="1", help_text="") == "1"
    assert prompter.confirm("Open url?", default=True) is False
    with pytest.raises(CollectError):
        prompter.text("svc: X", default="1", help_text="")
    prompter.note("[bold]Title[/bold] body")
    assert log.lines == ["Title body"]


def test_line_log_buffers_partial_writes() -> None:
    log = LineLog()
    log.write("abc")
    log.write("def\nghi\n")
    assert log.lines == ["abcdef", "ghi"]
    log.flush()
    lines, index = log.since(1)
    assert lines == ["ghi"] and index == 2


@pytest.mark.parametrize("name", REQUIRED_FIELDS)
def test_every_required_field_has_a_guide(name: str) -> None:
    assert guide_for(name).title


HOST_OK_FRAGMENTS = (
    "JellyfinTray",
    "AutoAdminLogon",
    "AutoStart",
    "medialab-doctor-after-logon",
    "medialab-credential-check",
)


def _host_ready(shell: object, ok: tuple[str, ...]) -> None:
    assert isinstance(shell, FakeShell)
    for fragment in (
        "medialab-jellyfin-server",
        "JellyfinTray",
        "medialab-lock-at-logon",
        "AutoAdminLogon",
        "AutoStart",
        "medialab-doctor-after-logon",
        "medialab-credential-check",
        "medialab-web LAN",
    ):
        shell.expect(fragment, stdout="ok\n" if fragment in ok else "")


def _finish_run(client: TestClient, state: WizardState, media: Path) -> None:
    client.post("/credentials", data=_full_form(media))
    assert state.run is not None and state.run.thread is not None
    state.run.thread.join(timeout=10)


def test_result_lists_host_steps_with_state_and_apply(workspace_root: Path, tmp_path: Path) -> None:
    client, state = _client(workspace_root)
    _host_ready(state.shell, HOST_OK_FRAGMENTS)
    _enter(client, state)
    _finish_run(client, state, tmp_path / "media")
    html = client.get("/result").text
    assert "Next steps" in html
    assert "Jellyfin at boot (SYSTEM task)" in html and "pending" in html
    assert "Apply 3 steps" in html
    assert "Automatic logon" in html and "in place" in html


def test_host_apply_runs_elevated_batch_and_rechecks(workspace_root: Path, tmp_path: Path) -> None:
    client, state = _client(workspace_root)
    shell = state.shell
    assert isinstance(shell, FakeShell)
    _host_ready(shell, HOST_OK_FRAGMENTS)
    original = shell.run_elevated

    def elevate(script_path: Path) -> int:
        code = original(script_path)
        _host_ready(
            shell,
            HOST_OK_FRAGMENTS
            + ("medialab-jellyfin-server", "medialab-lock-at-logon", "medialab-web LAN"),
        )
        return code

    shell.run_elevated = elevate  # type: ignore[method-assign]
    _enter(client, state)
    _finish_run(client, state, tmp_path / "media")
    html = client.post("/host/apply").text
    assert len(shell.elevated_scripts) == 1
    assert "Every host step is in place" in html
    assert "pending" not in html


def test_manual_host_steps_show_instructions_and_link(workspace_root: Path, tmp_path: Path) -> None:
    client, state = _client(workspace_root)
    _host_ready(state.shell, ("JellyfinTray", "medialab-doctor-after-logon"))
    _enter(client, state)
    _finish_run(client, state, tmp_path / "media")
    html = client.get("/result").text
    assert "Sysinternals Autologon" in html
    assert "sysinternals/downloads/autologon" in html
    assert "Start Docker Desktop when you sign in" in html
    assert "need you" in html


def _fix_client(
    root: Path, name: str, checker: CredentialChecker | None = None
) -> tuple[TestClient, WizardState]:
    root.mkdir(exist_ok=True)
    state = WizardState(
        workspace=_workspace(root),
        shell=_shell(),
        checker=checker or ScriptedChecker(),
        make_jellyfin_client=FakeJellyfin,
        fix=name,
    )
    return TestClient(create_app(state), follow_redirects=False), state


def test_fix_mode_enters_on_the_credentials_page_with_one_field(workspace_root: Path) -> None:
    client, state = _fix_client(workspace_root, "tmdb_api_key")
    response = client.get(f"/?t={state.token}")
    assert response.headers["location"] == "/credentials"
    html = client.get("/credentials").text
    assert "Replace a credential" in html
    assert 'name="tmdb_api_key"' in html
    assert 'name="jellyfin_api_key"' not in html
    assert "Replace and restart" in html
    assert "torrent-downloader" in html
    assert 'class="help" open' in html


def test_fix_submit_rewrites_the_key_recreates_the_owner_and_verifies(
    workspace_root: Path,
) -> None:
    from medialab_setup.credential_check import GATEWAY_HEALTH_URL

    client, state = _fix_client(workspace_root, "tmdb_api_key")
    (workspace_root / "torrent-downloader" / ".env").write_text("TMDB_API_KEY=old\n")
    shell = state.shell
    assert isinstance(shell, FakeShell)
    shell.http[GATEWAY_HEALTH_URL] = '{"credentials": {"tmdb_api_key": {"status": "ok"}}}'
    client.get(f"/?t={state.token}")
    response = client.post("/credentials", data={"tmdb_api_key": "new-key"})
    assert response.status_code == 303 and response.headers["location"] == "/run"
    assert state.run is not None and state.run.thread is not None
    state.run.thread.join(timeout=10)
    assert state.run.state is RunState.SUCCEEDED, state.run.log.lines
    written = parse_env_values((workspace_root / "torrent-downloader" / ".env").read_text())
    assert written["TMDB_API_KEY"] == "new-key"
    streamed = [" ".join(c) for c in shell.streams]
    assert any(c.endswith("up -d torrent-downloader") for c in streamed)
    assert not any("medialab-build.sh" in c for c in streamed)
    result = client.get("/result").text
    assert "Credential replaced" in result
    assert "Next steps" not in result
    assert "new-key" not in result


def test_fix_submit_rejects_an_empty_or_refused_value(workspace_root: Path) -> None:
    client, state = _fix_client(workspace_root, "tmdb_api_key", ScriptedChecker(bad={"bad"}))
    client.get(f"/?t={state.token}")
    assert "is required" in client.post("/credentials", data={"tmdb_api_key": ""}).text
    assert "was rejected" in client.post("/credentials", data={"tmdb_api_key": "bad"}).text
    assert state.run is None


def test_fix_fails_when_the_service_still_rejects_the_key(workspace_root: Path) -> None:
    from medialab_setup.credential_check import GATEWAY_HEALTH_URL

    client, state = _fix_client(workspace_root, "tmdb_api_key")
    shell = state.shell
    assert isinstance(shell, FakeShell)
    shell.http[GATEWAY_HEALTH_URL] = (
        '{"credentials": {"tmdb_api_key": {"status": "invalid", "detail": "HTTP 401"}}}'
    )
    client.get(f"/?t={state.token}")
    client.post("/credentials", data={"tmdb_api_key": "still-bad"})
    assert state.run is not None and state.run.thread is not None
    state.run.thread.join(timeout=10)
    assert state.run.state is RunState.FAILED
    assert "still rejected" in (state.run.error or "")


WIREGUARD_CONFIG = (
    "[Interface]\nPrivateKey = cHJpdmF0ZQ==\nAddress = 10.64.0.2/32\n\n"
    "[Peer]\nPublicKey = cHVibGlj\nEndpoint = 198.51.100.7:51820\n"
)


def _file_kind_form(media: Path) -> dict[str, str]:
    form = {name: f"value-{name}" for name in REQUIRED_FIELDS if name != KIND_FIELD}
    form["web_address"] = "http://192.168.1.20:8081"
    form[KIND_FIELD] = VpnKind.WIREGUARD_FILE.value
    form["media_host_dir"] = media.as_posix()
    form["web_address"] = "http://192.168.1.20:8081"
    return form


def test_credentials_page_offers_the_vpn_kinds_and_tags_each_kinds_fields(
    workspace_root: Path,
) -> None:
    client, state = _client(workspace_root)
    _enter(client, state)
    html = client.get("/credentials").text
    assert 'enctype="multipart/form-data"' in html
    assert f'<select id="{KIND_FIELD}"' in html
    for kind in VpnKind:
        assert f'value="{kind.value}"' in html
    assert 'id="field-wireguard_private_key" data-kinds="wireguard_key"' in html
    assert 'id="field-server_countries" data-kinds="wireguard_key openvpn"' in html
    assert 'id="field-wireguard_config_path" data-kinds="wireguard_file"' in html
    assert 'name="wireguard_config_path" type="file"' in html
    assert 'id="field-tmdb_api_key">' in html


def test_submit_requires_only_the_chosen_kinds_fields(workspace_root: Path, tmp_path: Path) -> None:
    client, state = _client(workspace_root)
    _enter(client, state)
    form = {name: f"value-{name}" for name in REQUIRED_FIELDS}
    form["web_address"] = "http://192.168.1.20:8081"
    form[KIND_FIELD] = VpnKind.OPENVPN.value
    form["media_host_dir"] = (tmp_path / "media").as_posix()
    html = client.post("/credentials", data=form).text
    assert f"{guide_for('openvpn_user').title} is required" in html
    assert f"{guide_for('wireguard_private_key').title} is required" not in html
    assert state.run is None


def test_an_invalid_uploaded_config_is_refused(workspace_root: Path, tmp_path: Path) -> None:
    client, state = _client(workspace_root)
    _enter(client, state)
    response = client.post(
        "/credentials",
        data=_file_kind_form(tmp_path / "media"),
        files={"wireguard_config_path": ("wg0.conf", b"[Interface]\n", "text/plain")},
    )
    assert "has no PrivateKey" in response.text
    assert state.run is None


def test_an_uploaded_config_is_installed_by_the_run(workspace_root: Path, tmp_path: Path) -> None:
    client, state = _client(workspace_root)
    _enter(client, state)
    response = client.post(
        "/credentials",
        data=_file_kind_form(tmp_path / "media"),
        files={"wireguard_config_path": ("wg0.conf", WIREGUARD_CONFIG.encode(), "text/plain")},
    )
    assert response.status_code == 303
    assert state.run is not None and state.run.thread is not None
    state.run.thread.join(timeout=10)
    assert state.run.state is RunState.SUCCEEDED, state.run.log.lines
    assert state.workspace.wireguard_config_path.read_text() == WIREGUARD_CONFIG
    assert not upload_path(state.workspace).exists()
    assert "cHJpdmF0ZQ==" not in client.get("/events?after=0").text


def test_web_prompter_chooses_from_the_form() -> None:
    prompter = WebPrompter({KIND_FIELD: VpnKind.OPENVPN.value}, LineLog())
    guide = guide_for(KIND_FIELD)
    assert prompter.choose(guide.title, guide.choices, default="x") == VpnKind.OPENVPN.value
    unknown = WebPrompter({KIND_FIELD: "nope"}, LineLog())
    assert unknown.choose(guide.title, guide.choices, default="x") == "x"


def test_backup_is_offered_off_and_turns_on_and_off(workspace_root: Path, tmp_path: Path) -> None:
    client, state = _client(workspace_root)
    _host_ready(state.shell, HOST_OK_FRAGMENTS)
    _enter(client, state)
    _finish_run(client, state, tmp_path / "media")
    assert "Daily job database backup" in client.get("/result").text
    assert "Turn on" in client.get("/result").text

    folder = tmp_path / "drive"
    folder.mkdir()
    html = client.post("/host/backup/on", data={"folder": str(folder)}).text
    assert "Turn off" in html
    assert any("medialab-backup.sh enable" in args[-1] for args in state.shell.runs)

    html = client.post("/host/backup/off").text
    assert "Turn on" in html
    assert any("medialab-backup.sh disable" in args[-1] for args in state.shell.runs)


def test_backup_refuses_a_missing_folder(workspace_root: Path, tmp_path: Path) -> None:
    client, state = _client(workspace_root)
    _enter(client, state)
    html = client.post("/host/backup/on", data={"folder": str(tmp_path / "nope")}).text
    assert "does not exist" in html
    assert not any("medialab-backup.sh" in args[-1] for args in state.shell.runs)


def test_the_web_address_is_filled_in_with_how_to_reserve_it(workspace_root: Path) -> None:
    client, state = _client(workspace_root)
    found = '{"address":"192.168.1.20","router":"192.168.1.1","device":"AA-BB"}'
    state.shell.expect("HardwareInterface", stdout=found)  # type: ignore[attr-defined]
    _enter(client, state)
    page = client.get("/credentials").text
    assert 'value="http://192.168.1.20:8081"' in page
    assert "AA-BB" in page and "DHCP reservation" in page


def test_an_unusable_web_address_is_refused(workspace_root: Path, tmp_path: Path) -> None:
    client, state = _client(workspace_root)
    _enter(client, state)
    form = {**_full_form(tmp_path / "media"), "web_address": "localhost:8081"}
    page = client.post("/credentials", data=form)
    assert "only works on this PC" in page.text
    assert state.run is None


def test_the_saved_web_address_is_shown_and_a_typed_one_is_kept(
    workspace_root: Path, tmp_path: Path
) -> None:
    client, state = _client(workspace_root)
    key = "gateway-key"
    (workspace_root / "medialab-orchestrator").mkdir(exist_ok=True)
    saved = Answers(orchestrator_api_key=SecretStr(key))
    rows = [{"key": "web_address", "value": "http://192.168.1.77:8081"}]
    state.shell.json_answers["GET"] = {  # type: ignore[attr-defined]
        "services": {"medialab-orchestrator": rows}
    }
    assert saved_web_address(state.shell, saved) == "http://192.168.1.77:8081"
    assert saved_web_address(state.shell, Answers()) == ""
    _enter(client, state)
    form = {**_full_form(tmp_path / "media"), "web_address": "http://gamingpc.local:8081"}
    form["web_password"] = ""
    page = client.post("/credentials", data=form).text
    assert 'value="http://gamingpc.local:8081"' in page
