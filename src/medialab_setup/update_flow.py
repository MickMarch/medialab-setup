"""The update command: check, snapshot, fetch, migrate, apply, verify, roll back on failure."""

from __future__ import annotations

import json
import re
import shutil
from dataclasses import dataclass, field
from pathlib import Path
from typing import NoReturn

from rich.console import Console
from rich.table import Table

from medialab_setup.bindings import (
    BINDINGS,
    JELLYFIN_WORKER,
    ORCHESTRATOR,
    REQUIRED_FIELDS,
    Binding,
)
from medialab_setup.collect import CollectError
from medialab_setup.compose_project import ProjectConflict, ensure_project_is_ours
from medialab_setup.docker_cleanup import clean_up
from medialab_setup.envfile import EnvTemplate, parse_env_values
from medialab_setup.generate import collect_existing, render_all, write_all
from medialab_setup.gitops import DEFAULT_TARGET, MAIN, Git
from medialab_setup.jellyfin_client import (
    JellyfinClient,
    legacy_discover_host_dir,
    report_discover_teardown,
)
from medialab_setup.prompts import Prompter
from medialab_setup.scripts import (
    BUILD_SCRIPT,
    DOCTOR_SCRIPT,
    VERSIONS_FILE,
    ScriptError,
    compose_up_command,
    run_or_raise,
    script_command,
    wait_for_doctor,
)
from medialab_setup.shell import Shell
from medialab_setup.vpn_config import (
    move_legacy_config,
    sync_wireguard_config,
    with_inferred_kind,
    with_vpn_kind,
)
from medialab_setup.workspace import Workspace

SNAPSHOT_FILE = "snapshot.json"
SNAPSHOT_ROOT_KEY = "root_commit"
UP_TO_DATE = "up to date"
IMAGE_TAG_SEPARATOR = ":"
COMPOSE_RUNNING_STATE = "running"
# "1.2.0-3-gabc1234" from git is the image tag "1.2.0.post3".
COMMITS_AFTER_TAG = re.compile(r"-(\d+)-g[0-9a-f]+$")
VERSION_LABEL = re.compile(r"(?:^|,)org\.opencontainers\.image\.version=(?P<version>[^,]+)")

# Keys retired from a service template (MickMarch/medialab#168). render_env keeps
# keys a template dropped and pydantic-settings rejects unknown dotenv keys, so
# migration deletes these from the owning service `.env`. The root
# DISCOVER_HOST_DIR stays: the Discover teardown reads it.
REMOVED_KEYS: dict[str, frozenset[str]] = {
    JELLYFIN_WORKER: frozenset({"DISCOVER_MOUNT_PATH"}),
    ORCHESTRATOR: frozenset(
        {
            "DISCOVER_REFRESH_SECONDS",
            "DISCOVER_POLL_SECONDS",
            "DISCOVER_RECOMMENDATIONS_PER_TITLE",
            "JELLYFIN_REQUEST_USERS",
            "JELLYFIN_REQUEST_RETRY_HOURS",
            "JELLYFIN_REQUEST_RESOLUTION",
            "JELLYFIN_WEBHOOK_SECRET",
        }
    ),
}


class UpdateError(RuntimeError):
    """A precondition failed; nothing was changed."""


class RolledBack(RuntimeError):
    """Apply or verify failed and the previous state was restored."""


@dataclass(frozen=True)
class UpdateOptions:
    to: str | None = None
    dry_run: bool = False
    rollback: bool = True
    interactive: bool = True


@dataclass(frozen=True)
class ServiceRow:
    service: str
    running: str
    pinned: str
    target: str

    @property
    def moves(self) -> bool:
        """The pin will change."""
        return self.pinned != self.target

    @property
    def stale(self) -> bool:
        """The running image is not the pinned version (or nothing is running)."""
        return self.running != self.pinned

    @property
    def needs_work(self) -> bool:
        return self.moves or self.stale


@dataclass
class UpdateContext:
    workspace: Workspace
    options: UpdateOptions
    shell: Shell
    prompter: Prompter
    console: Console
    bindings: tuple[Binding, ...] = BINDINGS
    removed_keys: dict[str, frozenset[str]] = field(default_factory=lambda: dict(REMOVED_KEYS))
    make_jellyfin_client: type[JellyfinClient] = JellyfinClient
    git: Git = field(init=False)
    snapshot_commit: str | None = None

    def __post_init__(self) -> None:
        self.git = Git(self.shell, self.workspace.root)

    @property
    def target(self) -> str:
        return self.options.to or DEFAULT_TARGET


# Check


def running_versions(ctx: UpdateContext) -> dict[str, str]:
    """From the container's label: its image is a bare id once the tag was rebuilt."""
    completed = ctx.shell.run(
        [
            "docker",
            "compose",
            "--project-directory",
            str(ctx.workspace.root),
            "ps",
            "--format",
            "json",
        ]
    )
    versions: dict[str, str] = {}
    if completed.returncode != 0:
        return versions
    for line in completed.stdout.splitlines():
        if not line.strip():
            continue
        try:
            record = json.loads(line)
        except json.JSONDecodeError:
            continue
        image = str(record.get("Image", ""))
        label = VERSION_LABEL.search(str(record.get("Labels", "")))
        version = label["version"] if label else image.rpartition(IMAGE_TAG_SEPARATOR)[2]
        versions[str(record.get("Service", ""))] = version
    return versions


def check(ctx: UpdateContext) -> list[ServiceRow]:
    ctx.git.fetch()
    running = running_versions(ctx)
    rows: list[ServiceRow] = []
    for service in ctx.workspace.built_services():
        pinned = ctx.git.describe(service)
        target_sha = ctx.git.submodule_sha_at(ctx.target, service)
        if target_sha is None:
            target = pinned
        else:
            ctx.git.fetch_submodule(service)
            target = ctx.git.describe(service, target_sha)
        rows.append(ServiceRow(service, running.get(service, "-"), pinned, target))
    return rows


def check_table(rows: list[ServiceRow]) -> Table:
    table = Table(title="Services")
    for column in ("Service", "Running", "Pinned", "Target"):
        table.add_column(column)
    for row in rows:
        table.add_row(row.service, row.running, row.pinned, row.target)
    return table


# Snapshot and rollback


def snapshot(ctx: UpdateContext) -> None:
    backup = ctx.workspace.backup_dir
    backup.mkdir(parents=True, exist_ok=True)
    ctx.snapshot_commit = ctx.git.head()
    (backup / SNAPSHOT_FILE).write_text(
        json.dumps({SNAPSHOT_ROOT_KEY: ctx.snapshot_commit}), encoding="utf-8"
    )
    for target in ctx.workspace.env_targets():
        if target.env_path.exists():
            dest = backup / target.env_path.relative_to(ctx.workspace.root)
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(target.env_path, dest)
    versions = ctx.workspace.root / VERSIONS_FILE
    if versions.exists():
        shutil.copy2(versions, backup / VERSIONS_FILE)
    for config in _wireguard_configs(ctx.workspace):
        if config.exists():
            dest = backup / config.relative_to(ctx.workspace.root)
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(config, dest)


def _wireguard_configs(workspace: Workspace) -> tuple[Path, ...]:
    """Migration may move or remove these, so a rollback puts them back as they were."""
    return (workspace.legacy_wireguard_config_path, workspace.wireguard_config_path)


def rollback(ctx: UpdateContext) -> None:
    if ctx.snapshot_commit is None:
        raise UpdateError("no snapshot to roll back to")
    ctx.console.rule("rollback")
    ctx.git.checkout_detached(ctx.snapshot_commit)
    ctx.git.submodule_update()
    backup = ctx.workspace.backup_dir
    for target in ctx.workspace.env_targets():
        saved = backup / target.env_path.relative_to(ctx.workspace.root)
        if saved.exists():
            shutil.copy2(saved, target.env_path)
    for config in _wireguard_configs(ctx.workspace):
        saved = backup / config.relative_to(ctx.workspace.root)
        if saved.exists():
            config.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(saved, config)
        else:
            config.unlink(missing_ok=True)
    apply(ctx)
    green = wait_for_doctor(ctx.shell, ctx.workspace, ctx.console.print)
    state = "green" if green else "still failing"
    ctx.console.print(
        f"Rolled back to {ctx.snapshot_commit[:12]} (detached); doctor {state}. "
        f"Return to the branch with: git switch {MAIN}"
    )


# Fetch, migrate, apply, verify


def fetch(ctx: UpdateContext) -> None:
    if ctx.git.branch() != MAIN:
        raise UpdateError(f"root checkout is not on {MAIN}; update only moves {MAIN}")
    if not ctx.git.is_clean():
        raise UpdateError("root checkout has uncommitted changes; commit or stash them first")
    ctx.git.merge_ff(ctx.target)
    ctx.git.submodule_update()


def migrate_config(ctx: UpdateContext) -> Table:
    """Append template keys the live .env files lack; flag keys the template dropped."""
    answers = with_vpn_kind(
        with_inferred_kind(
            collect_existing(ctx.workspace, ctx.bindings),
            ctx.workspace.wireguard_config_path,
        )
    ).with_generated()
    rendered = render_all(ctx.workspace, answers, ctx.bindings, removed_keys=ctx.removed_keys)
    table = Table(title="Config migration")
    table.add_column("File")
    table.add_column("Added")
    table.add_column("Removed from template")
    unresolved: list[str] = []
    for target in ctx.workspace.env_targets():
        if target.name not in rendered:
            continue
        template = EnvTemplate.from_path(target.example_path)
        existing = (
            parse_env_values(target.env_path.read_text(encoding="utf-8"))
            if target.env_path.exists()
            else {}
        )
        new_values = parse_env_values(rendered[target.name])
        added = [key for key in template.keys if key not in existing]
        known = {*template.keys, *template.optional_keys}
        removed = [key for key in existing if key not in known]
        unresolved.extend(
            f"{target.name}:{key}"
            for key in added
            if new_values.get(key, "") == "" and _needs_value(ctx, target.name, key)
        )
        if added or removed:
            table.add_row(target.name, ", ".join(added), ", ".join(removed))
    if unresolved:
        raise CollectError(
            "new settings with no default need a value; run setup --custom first: "
            + ", ".join(unresolved)
        )
    if not ctx.options.dry_run:
        write_all(ctx.workspace, rendered)
        notes = move_legacy_config(ctx.workspace, answers).notes
        notes += sync_wireguard_config(ctx.workspace, answers, ctx.shell).notes
        for note in notes:
            ctx.console.print(note)
    return table


def _needs_value(ctx: UpdateContext, target: str, key: str) -> bool:
    """An empty new key blocks only when nothing can supply it: unbound, or a required answer."""
    for binding in ctx.bindings:
        if binding.target == target and binding.key == key:
            return binding.field in REQUIRED_FIELDS
    return True


def apply(ctx: UpdateContext) -> None:
    build = script_command(ctx.shell, ctx.workspace, BUILD_SCRIPT)
    up = compose_up_command(ctx.workspace)
    ctx.console.print(f"$ {' '.join(build)}")
    ctx.console.print(f"$ {' '.join(up)}")
    if ctx.options.dry_run:
        return
    run_or_raise(ctx.shell, build, BUILD_SCRIPT)
    run_or_raise(ctx.shell, up, "docker compose up")


def teardown_discover(ctx: UpdateContext, discover_host_dir: str) -> None:
    """Remove the retired Discover libraries from Jellyfin on the host."""
    api_key = collect_existing(ctx.workspace, ctx.bindings).jellyfin_api_key
    if api_key is None:
        ctx.console.print(
            "[yellow]warning:[/yellow] Discover libraries not checked: no Jellyfin key"
        )
        return
    client = ctx.make_jellyfin_client(api_key.get_secret_value())
    report_discover_teardown(client, discover_host_dir, ctx.console.print)


def cleanup(ctx: UpdateContext, rows: list[ServiceRow]) -> None:
    """Only while the doctor is green: a rollback needs the images from before."""
    ctx.console.rule("cleanup")
    # A dry run lists what goes once the update has run.
    planned = {row.service: COMMITS_AFTER_TAG.sub(r".post\1", row.target) for row in rows}
    before = {row.service: row.running for row in rows}
    clean_up(
        ctx.shell,
        ctx.workspace,
        (lambda: planned) if ctx.options.dry_run else (lambda: running_versions(ctx)),
        before,
        ctx.console.print,
        dry_run=ctx.options.dry_run,
    )


def _doctor_is_green(ctx: UpdateContext) -> bool:
    return ctx.shell.stream(script_command(ctx.shell, ctx.workspace, DOCTOR_SCRIPT)) == 0


def run_update(ctx: UpdateContext) -> bool:
    """Returns True when something was updated, False when already up to date."""
    ctx.console.rule("check")
    try:
        ensure_project_is_ours(ctx.shell, ctx.workspace)
    except ProjectConflict as conflict:
        raise UpdateError(str(conflict)) from conflict
    rows = check(ctx)
    ctx.console.print(check_table(rows))
    commits = ctx.git.commits_between("HEAD", ctx.target)
    for commit in commits:
        ctx.console.print(f"  {commit.sha} {commit.subject}")
    if not commits and not any(row.needs_work for row in rows):
        ctx.console.print(UP_TO_DATE)
        if not ctx.options.dry_run:
            ctx.console.rule("teardown")
            teardown_discover(ctx, legacy_discover_host_dir(ctx.workspace.root_env_values()))
        if ctx.options.dry_run or _doctor_is_green(ctx):
            cleanup(ctx, rows)
        else:
            ctx.console.print("Doctor not green; old Docker images are kept.")
        return False
    stale = [row.service for row in rows if row.stale and not row.moves]
    if stale:
        ctx.console.print(f"Running behind the pin, will rebuild: {', '.join(stale)}")
    if ctx.options.dry_run:
        ctx.console.print(
            "Dry run: would snapshot, fetch, migrate, build, recreate, verify and remove "
            "the retired Discover libraries."
        )
        cleanup(ctx, rows)
        return True
    ctx.console.rule("snapshot")
    snapshot(ctx)
    ctx.console.print(f"Snapshot at {ctx.workspace.backup_dir}")
    discover_host_dir = legacy_discover_host_dir(ctx.workspace.root_env_values())
    ctx.console.rule("fetch")
    fetch(ctx)
    ctx.console.rule("migrate")
    ctx.console.print(migrate_config(ctx))
    ctx.console.rule("apply")
    try:
        apply(ctx)
    except ScriptError as failure:
        _restore_or_raise(ctx, str(failure))
    ctx.console.rule("verify")
    if wait_for_doctor(ctx.shell, ctx.workspace, ctx.console.print):
        ctx.console.rule("teardown")
        teardown_discover(ctx, discover_host_dir)
        cleanup(ctx, rows)
        return True
    _restore_or_raise(ctx, "doctor failed after update")


def _restore_or_raise(ctx: UpdateContext, reason: str) -> NoReturn:
    if not ctx.options.rollback:
        raise UpdateError(f"{reason}; --no-rollback left the new state in place")
    rollback(ctx)
    raise RolledBack(f"{reason}; previous state restored")
