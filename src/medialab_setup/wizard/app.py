"""The wizard's FastAPI app: four pages over the CLI's phases, loopback only, token-guarded."""

from __future__ import annotations

import secrets
import time
from dataclasses import dataclass, field
from functools import cached_property
from http import HTTPStatus
from pathlib import Path

from fastapi import Depends, FastAPI, Form, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from fastapi.templating import Jinja2Templates
from starlette.datastructures import UploadFile as StarletteUploadFile

from medialab_setup.answers import Answers
from medialab_setup.backup import BackupPhase, suggested_folder
from medialab_setup.bindings import ASKED_FIELDS, BINDINGS, REQUIRED_FIELDS, required_fields
from medialab_setup.checks import CredentialChecker
from medialab_setup.collect import LOCAL_VALIDATORS
from medialab_setup.envfile import EnvTemplate
from medialab_setup.generate import collect_existing
from medialab_setup.guides import GUIDES, Guide, guide_for
from medialab_setup.home_network import WEB_ADDRESS_FIELD, HomeNetwork, find_home_network
from medialab_setup.host import HostPhase, HostRow
from medialab_setup.jellyfin_client import JellyfinClient
from medialab_setup.preflight import PREREQUISITES, Preflight, Row
from medialab_setup.saved_address import saved_web_address
from medialab_setup.shell import Shell
from medialab_setup.vpn_config import (
    CONFIG_ENCODING,
    WireguardConfigError,
    upload_path,
    validate,
    with_inferred_kind,
)
from medialab_setup.vpn_kind import (
    CONFIG_PATH_FIELD,
    KIND_FIELD,
    VpnKind,
    kinds_for,
    parse_kind,
    required_for,
)
from medialab_setup.wizard.log import LineLog
from medialab_setup.wizard.prompter import WebPrompter, extra_field_name
from medialab_setup.wizard.repair import owning_service, start_repair
from medialab_setup.wizard.runner import Run, RunState, start_run
from medialab_setup.workspace import Workspace

TOKEN_COOKIE = "medialab_setup_token"
TOKEN_QUERY = "t"
TOKEN_BYTES = 32
TEMPLATES_DIR = Path(__file__).parent / "templates"
IDLE_TIMEOUT_SECONDS = 600
HOST_SETUP_DOC = "docs/host-setup.md"
WEB_UI_URL = "http://127.0.0.1:8081"
STATE_SET = "set"
STATE_ACCEPTED = "accepted"
STATE_REJECTED = "rejected"
STATE_UNVERIFIED = "unverified"
STATE_EMPTY = "empty"


@dataclass
class WizardState:
    workspace: Workspace
    shell: Shell
    checker: CredentialChecker
    token: str = field(default_factory=lambda: secrets.token_urlsafe(TOKEN_BYTES))
    make_jellyfin_client: type[JellyfinClient] = JellyfinClient
    run: Run | None = None
    fix: str | None = None
    last_activity: float = field(default_factory=time.monotonic)
    done: bool = False

    @cached_property
    def home(self) -> HomeNetwork | None:
        """Looked up once: asking Windows takes a few seconds."""
        return find_home_network(self.shell)

    def touch(self) -> None:
        self.last_activity = time.monotonic()

    def idle_for(self, now: float | None = None) -> float:
        return (time.monotonic() if now is None else now) - self.last_activity


def should_stop(state: WizardState, now: float | None = None) -> bool:
    """Exit once the operator is done, or after the idle window with no run in progress."""
    if state.done:
        return True
    running = state.run is not None and not state.run.finished
    return not running and state.idle_for(now) >= IDLE_TIMEOUT_SECONDS


@dataclass(frozen=True)
class FieldView:
    field: str
    guide: Guide
    required: bool
    current_state: str
    current_value: str
    # The credential kinds that show this field; empty means every kind.
    kinds: tuple[str, ...] = ()
    # What setup found out by itself, shown under the field.
    hint: str = ""


@dataclass(frozen=True)
class ExtraView:
    name: str
    target: str
    key: str
    default: str
    help_text: str


def _existing_answers(workspace: Workspace) -> Answers:
    return with_inferred_kind(
        collect_existing(workspace, BINDINGS), workspace.wireguard_config_path
    )


def field_views(
    workspace: Workspace, home: HomeNetwork | None = None, web_address: str = ""
) -> list[FieldView]:
    existing = _existing_answers(workspace)
    views: list[FieldView] = []
    for name in ASKED_FIELDS:
        guide = guide_for(name)
        value = existing.plain_value(name) or ""
        if name == CONFIG_PATH_FIELD:
            value = str(workspace.wireguard_config_path) if value else ""
        if not value:
            state, shown = STATE_EMPTY, ""
        elif guide.secret or guide.upload:
            state, shown = STATE_SET, ""
        else:
            state, shown = STATE_SET, value
        hint = ""
        if name == WEB_ADDRESS_FIELD:
            hint = home.hint if home else ""
            shown = web_address or shown or (home.web_address if home else "")
        kinds = tuple(kind.value for kind in kinds_for(name))
        required = name in REQUIRED_FIELDS or any(
            name in required_for(kind) for kind in kinds_for(name)
        )
        views.append(FieldView(name, guide, required, state, shown, kinds, hint))
    return views


def extra_views(workspace: Workspace) -> list[ExtraView]:
    bound = {(binding.target, binding.key) for binding in BINDINGS}
    views: list[ExtraView] = []
    for target in workspace.env_targets():
        if not target.example_path.exists():
            continue
        template = EnvTemplate.from_path(target.example_path)
        for entry in template.entries:
            if (target.name, entry.key) in bound:
                continue
            views.append(
                ExtraView(
                    extra_field_name(target.name, entry.key),
                    target.name,
                    entry.key,
                    entry.default,
                    " ".join(c.lstrip("# ") for c in entry.comments),
                )
            )
    return views


def missing_required(form: dict[str, str], workspace: Workspace) -> list[str]:
    existing = _existing_answers(workspace)
    kind = parse_kind(form.get(KIND_FIELD)) or existing.vpn_credential_kind
    return [
        guide_for(name).title
        for name in required_fields(kind)
        if not form.get(name, "").strip() and not (existing.plain_value(name) or "")
    ]


async def read_form(request: Request, workspace: Workspace) -> tuple[dict[str, str], list[str]]:
    """The submitted fields as text. An uploaded WireGuard config is checked and kept
    under the state directory; its field then carries that path."""
    form: dict[str, str] = {}
    errors: list[str] = []
    for name, value in (await request.form()).multi_items():
        if not isinstance(value, StarletteUploadFile):
            form[name] = str(value)
            continue
        content = await value.read()
        if not content:
            continue
        try:
            text = content.decode(CONFIG_ENCODING)
            validate(text)
        except (UnicodeDecodeError, WireguardConfigError) as exc:
            errors.append(f"{guide_for(name).title}: {exc}")
            continue
        saved = upload_path(workspace)
        saved.parent.mkdir(parents=True, exist_ok=True)
        saved.write_text(text, encoding=CONFIG_ENCODING)
        form[name] = str(saved)
    return form, errors


def create_app(state: WizardState) -> FastAPI:
    app = FastAPI(title="medialab setup", docs_url=None, redoc_url=None, openapi_url=None)
    templates = Jinja2Templates(directory=str(TEMPLATES_DIR))

    def require_token(request: Request) -> None:
        if request.cookies.get(TOKEN_COOKIE) != state.token:
            raise HTTPException(HTTPStatus.FORBIDDEN, "missing or wrong wizard token")
        state.touch()

    def render(request: Request, template: str, **context: object) -> HTMLResponse:
        return templates.TemplateResponse(
            request, template, {"request": request, "token": state.token, **context}
        )

    @app.get("/", response_class=HTMLResponse, response_model=None)
    def enter(request: Request) -> Response:
        if request.query_params.get(TOKEN_QUERY) != state.token:
            raise HTTPException(HTTPStatus.FORBIDDEN, "open the URL printed by medialab-setup")
        first_page = "/credentials" if state.fix else "/prereqs"
        response = RedirectResponse(first_page, status_code=HTTPStatus.SEE_OTHER)
        response.set_cookie(TOKEN_COOKIE, state.token, httponly=True, samesite="strict")
        state.touch()
        return response

    @app.get(
        "/prereqs",
        response_class=HTMLResponse,
        response_model=None,
        dependencies=[Depends(require_token)],
    )
    def prereqs(request: Request) -> HTMLResponse:
        result = Preflight(
            state.workspace, state.shell, WebPrompter({}, _scratch_log()), interactive=False
        ).run()
        return render(
            request,
            "prereqs.html",
            rows=result.rows,
            failed=result.failed,
            installable={p.name for p in PREREQUISITES},
        )

    @app.post(
        "/prereqs/install/{name}",
        response_class=HTMLResponse,
        response_model=None,
        dependencies=[Depends(require_token)],
    )
    def install(request: Request, name: str) -> HTMLResponse:
        preflight = Preflight(
            state.workspace, state.shell, WebPrompter({}, _scratch_log()), assume_yes=True
        )
        row = preflight.install(name)
        return render(request, "partials/row.html", row=row)

    @app.get(
        "/credentials",
        response_class=HTMLResponse,
        response_model=None,
        dependencies=[Depends(require_token)],
    )
    def credentials(request: Request) -> HTMLResponse:
        return render(
            request,
            "credentials.html",
            fields=_fields_for(state),
            extras=[] if state.fix else extra_views(state.workspace),
            errors=[],
            fix=state.fix,
            fix_service=owning_service(state.fix) if state.fix else None,
        )

    @app.post(
        "/check/{name}",
        response_class=HTMLResponse,
        response_model=None,
        dependencies=[Depends(require_token)],
    )
    def check(request: Request, name: str, value: str = Form("")) -> HTMLResponse:
        try:
            guide = guide_for(name)
        except KeyError as error:
            raise HTTPException(HTTPStatus.NOT_FOUND, name) from error
        if not value.strip():
            outcome, detail = STATE_EMPTY, ""
        elif guide.check is None:
            outcome, detail = STATE_SET, ""
        else:
            result = state.checker.run(guide.check, value.strip())
            if result.unverified:
                outcome = STATE_UNVERIFIED
            elif result.ok:
                outcome = STATE_ACCEPTED
            else:
                outcome = STATE_REJECTED
            detail = result.detail
        return render(request, "partials/check.html", name=name, outcome=outcome, detail=detail)

    @app.post(
        "/credentials",
        response_class=HTMLResponse,
        response_model=None,
        dependencies=[Depends(require_token)],
    )
    async def submit(request: Request) -> Response:
        form, upload_errors = await read_form(request, state.workspace)
        if state.fix:
            return _submit_fix(request, form)
        if parse_kind(form.get(KIND_FIELD)) is not VpnKind.WIREGUARD_FILE:
            form.pop(CONFIG_PATH_FIELD, None)
        missing = missing_required(form, state.workspace)
        rejected = [
            guide_for(name).title
            for name in ASKED_FIELDS
            if form.get(name, "").strip()
            and guide_for(name).check is not None
            and _rejected(state.checker, name, form[name].strip())
        ]
        errors = (
            upload_errors
            + [f"{title} is required" for title in missing]
            + [f"{title} was rejected by the service" for title in rejected]
            + _local_problems(form)
        )
        if errors:
            return render(
                request,
                "credentials.html",
                fields=field_views(
                    state.workspace, state.home, form.get(WEB_ADDRESS_FIELD, "").strip()
                ),
                extras=extra_views(state.workspace),
                errors=errors,
            )
        if state.run is None or state.run.finished:
            state.run = start_run(
                state.workspace,
                state.shell,
                state.checker,
                form,
                make_jellyfin_client=state.make_jellyfin_client,
                find_home=lambda: state.home,
            )
        return RedirectResponse("/run", status_code=HTTPStatus.SEE_OTHER)

    def _submit_fix(request: Request, form: dict[str, str]) -> Response:
        name = state.fix or ""
        value = form.get(name, "").strip()
        errors: list[str] = []
        if not value:
            errors.append(f"{guide_for(name).title} is required")
        elif guide_for(name).check is not None and _rejected(state.checker, name, value):
            errors.append(f"{guide_for(name).title} was rejected by the service")
        if errors:
            return render(
                request,
                "credentials.html",
                fields=_fields_for(state),
                extras=[],
                errors=errors,
                fix=name,
                fix_service=owning_service(name),
            )
        if state.run is None or state.run.finished:
            state.run = start_repair(state.workspace, state.shell, name, value)
        return RedirectResponse("/run", status_code=HTTPStatus.SEE_OTHER)

    @app.get(
        "/run",
        response_class=HTMLResponse,
        response_model=None,
        dependencies=[Depends(require_token)],
    )
    def run_page(request: Request) -> Response:
        if state.run is None:
            return RedirectResponse("/credentials", status_code=HTTPStatus.SEE_OTHER)
        return render(request, "run.html", run=state.run)

    @app.get(
        "/events",
        response_class=HTMLResponse,
        response_model=None,
        dependencies=[Depends(require_token)],
    )
    def events(request: Request, after: int = 0) -> HTMLResponse:
        if state.run is None:
            raise HTTPException(HTTPStatus.NOT_FOUND, "no run")
        lines, index = state.run.log.since(after)
        return render(
            request,
            "partials/events.html",
            lines=lines,
            index=index,
            run=state.run,
            finished=state.run.finished,
        )

    @app.get(
        "/result",
        response_class=HTMLResponse,
        response_model=None,
        dependencies=[Depends(require_token)],
    )
    def result(request: Request) -> Response:
        if state.run is None or not state.run.finished:
            return RedirectResponse("/run", status_code=HTTPStatus.SEE_OTHER)
        return render(
            request,
            "result.html",
            run=state.run,
            succeeded=state.run.state is RunState.SUCCEEDED,
            web_ui_url=WEB_UI_URL,
            host_setup_doc=HOST_SETUP_DOC,
            host_rows=[] if state.fix else _host_status(state),
            backup_row=None if state.fix else _backup(state).status(),
            backup_folder=suggested_folder(),
            fix=state.fix,
        )

    @app.post(
        "/host/apply",
        response_class=HTMLResponse,
        response_model=None,
        dependencies=[Depends(require_token)],
    )
    def host_apply(request: Request) -> HTMLResponse:
        """Apply every automatable host step (one UAC prompt); manual ones stay listed."""
        HostPhase(
            state.workspace,
            state.shell,
            WebPrompter({}, _scratch_log()),
            assume_yes=True,
            interactive=True,
        ).run()
        return render(request, "partials/host_rows.html", host_rows=_host_status(state))

    @app.post(
        "/host/backup/on",
        response_class=HTMLResponse,
        response_model=None,
        dependencies=[Depends(require_token)],
    )
    def backup_on(request: Request, folder: str = Form("")) -> HTMLResponse:
        row = _backup(state).enable(folder.strip())
        return render(request, "partials/backup.html", backup_row=row, backup_folder=folder.strip())

    @app.post(
        "/host/backup/off",
        response_class=HTMLResponse,
        response_model=None,
        dependencies=[Depends(require_token)],
    )
    def backup_off(request: Request) -> HTMLResponse:
        row = _backup(state).disable()
        return render(
            request, "partials/backup.html", backup_row=row, backup_folder=suggested_folder()
        )

    @app.post(
        "/done",
        response_class=HTMLResponse,
        response_model=None,
        dependencies=[Depends(require_token)],
    )
    def done(request: Request) -> HTMLResponse:
        state.done = True
        return render(request, "done.html")

    return app


def _fields_for(state: WizardState) -> list[FieldView]:
    if not state.fix:
        saved = saved_web_address(state.shell, _existing_answers(state.workspace))
        return field_views(state.workspace, state.home, saved)
    views = field_views(state.workspace)
    return [
        FieldView(v.field, v.guide, True, STATE_EMPTY, "") for v in views if v.field == state.fix
    ]


def _host_status(state: WizardState) -> list[HostRow]:
    return HostPhase(
        state.workspace, state.shell, WebPrompter({}, _scratch_log()), interactive=False
    ).status()


def _backup(state: WizardState) -> BackupPhase:
    return BackupPhase(
        state.workspace, state.shell, WebPrompter({}, _scratch_log()), interactive=False
    )


def _local_problems(form: dict[str, str]) -> list[str]:
    typed = ((name, form.get(name, "").strip()) for name in LOCAL_VALIDATORS)
    return [
        f"{guide_for(name).title}: {problem}"
        for name, value in typed
        if value and (problem := LOCAL_VALIDATORS[name](value)) is not None
    ]


def _rejected(checker: CredentialChecker, name: str, value: str) -> bool:
    guide = guide_for(name)
    assert guide.check is not None
    result = checker.run(guide.check, value)
    return not result.ok and not result.unverified


def _scratch_log() -> LineLog:
    return LineLog()


__all__ = ["GUIDES", "Row", "WizardState", "create_app", "should_stop"]
