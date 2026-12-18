"""Optional daily job database backup: offered by setup, off unless chosen.

The work is done by ``bin/medialab-backup.sh`` in the workspace; this module
only asks, validates the folder and runs ``enable`` or ``disable``. Spec:
docs/specs/job-db-backup.md in the workspace.
"""

from __future__ import annotations

import shlex
import subprocess
from pathlib import Path, PureWindowsPath

from medialab_setup.guides import Choice
from medialab_setup.host import (
    POWERSHELL,
    POWERSHELL_FLAGS,
    HostRow,
    Outcome,
    git_bash_path,
    task_exists_check,
)
from medialab_setup.prompts import Prompter
from medialab_setup.scripts import ScriptError, bash_executable
from medialab_setup.shell import Shell
from medialab_setup.workspace import Workspace

BACKUP_TASK = "medialab-job-db-backup"
BACKUP_SCRIPT = "bin/medialab-backup.sh"
BACKUP_STEP_NAME = "Daily job database backup"
BACKUP_PROMPT = "Daily job database backup"
BACKUP_FOLDER_PROMPT = "Backup folder"
BACKUP_CHOICE_OFF = "off"
BACKUP_CHOICE_ON = "on"
BACKUP_CHOICES = (
    Choice(BACKUP_CHOICE_OFF, "Off (turn on any time with bin/medialab-backup.sh enable <folder>)"),
    Choice(BACKUP_CHOICE_ON, "On: a copy every day at 04:00 to a folder you pick"),
)
BACKUP_FOLDER_HELP = (
    "An existing folder, ideally one Google Drive or another sync client uploads. "
    "Jobs, follows and the watchlist are copied there daily; the newest 14 are kept."
)
GOOGLE_DRIVE_ROOT = Path(str(PureWindowsPath(r"G:\My Drive")))
BACKUP_FOLDER_NAME = "medialab-backups"
EXIT_OK = 0
EXIT_TARGET_FAILED = 2
OFF_DETAIL = "off; turn on any time with bin/medialab-backup.sh enable <folder>"
CHECK_OK = "ok"
SCRIPT_ENABLE = "enable"
SCRIPT_DISABLE = "disable"
UNC_PREFIX = "\\\\"
# Enable runs the first backup; a hung copy to an offline drive must not hang setup.
SCRIPT_TIMEOUT_SECONDS = 300
SCRIPT_UNFINISHED = -1


def suggested_folder(drive_root: Path = GOOGLE_DRIVE_ROOT) -> str:
    """Google Drive's ``My Drive`` when it exists; nothing otherwise."""
    if drive_root.is_dir():
        return str(drive_root / BACKUP_FOLDER_NAME)
    return ""


class BackupPhase:
    def __init__(
        self,
        workspace: Workspace,
        shell: Shell,
        prompter: Prompter,
        *,
        dry_run: bool = False,
        interactive: bool = True,
    ) -> None:
        self.workspace = workspace
        self.shell = shell
        self.prompter = prompter
        self.dry_run = dry_run
        self.interactive = interactive

    def is_enabled(self) -> bool:
        completed = self.shell.run(
            [POWERSHELL, *POWERSHELL_FLAGS, "-Command", task_exists_check(BACKUP_TASK)]
        )
        return completed.returncode == 0 and completed.stdout.strip() == CHECK_OK

    def status(self) -> HostRow:
        if self.is_enabled():
            return HostRow(Outcome.OK, BACKUP_STEP_NAME, "on; bin/medialab-backup.sh status")
        return HostRow(Outcome.SKIPPED, BACKUP_STEP_NAME, OFF_DETAIL)

    def offer(self) -> HostRow:
        """Ask once; the default is off. Never asks when it is already on."""
        if self.is_enabled():
            return HostRow(Outcome.OK, BACKUP_STEP_NAME, "already on")
        if self.dry_run or not self.interactive:
            return HostRow(Outcome.SKIPPED, BACKUP_STEP_NAME, OFF_DETAIL)
        choice = self.prompter.choose(BACKUP_PROMPT, BACKUP_CHOICES, BACKUP_CHOICE_OFF)
        if choice != BACKUP_CHOICE_ON:
            return HostRow(Outcome.SKIPPED, BACKUP_STEP_NAME, OFF_DETAIL)
        folder = self.prompter.text(
            BACKUP_FOLDER_PROMPT, suggested_folder(), BACKUP_FOLDER_HELP
        ).strip()
        return self.enable(folder)

    def enable(self, folder: str) -> HostRow:
        refusal = _folder_refusal(folder)
        if refusal:
            return HostRow(Outcome.FAILED, BACKUP_STEP_NAME, refusal)
        completed = self._script(SCRIPT_ENABLE, folder)
        if completed.returncode == EXIT_OK:
            return HostRow(Outcome.APPLIED, BACKUP_STEP_NAME, f"on; daily copy to {folder}")
        if completed.returncode == EXIT_TARGET_FAILED:
            return HostRow(
                Outcome.APPLIED,
                BACKUP_STEP_NAME,
                f"on, but the first copy to {folder} failed; kept locally, retried daily",
            )
        reason = _last_line(completed, "enable failed")
        if completed.returncode != SCRIPT_UNFINISHED and self.is_enabled():
            return HostRow(
                Outcome.APPLIED,
                BACKUP_STEP_NAME,
                f"on, but the first snapshot failed: {reason}; retried daily",
            )
        return HostRow(Outcome.FAILED, BACKUP_STEP_NAME, reason)

    def disable(self) -> HostRow:
        completed = self._script(SCRIPT_DISABLE)
        if completed.returncode != EXIT_OK:
            return HostRow(
                Outcome.FAILED, BACKUP_STEP_NAME, _last_line(completed, "disable failed")
            )
        return HostRow(Outcome.SKIPPED, BACKUP_STEP_NAME, OFF_DETAIL)

    def _script(self, *args: str) -> subprocess.CompletedProcess[str]:
        repo = git_bash_path(self.workspace.root)
        command = " ".join(shlex.quote(part) for part in (BACKUP_SCRIPT, *args))
        try:
            return self.shell.run(
                [bash_executable(self.shell), "-lc", f"cd {shlex.quote(repo)} && {command}"],
                timeout=SCRIPT_TIMEOUT_SECONDS,
            )
        except subprocess.TimeoutExpired:
            detail = f"{BACKUP_SCRIPT} did not finish in {SCRIPT_TIMEOUT_SECONDS} s"
        except ScriptError as exc:
            detail = str(exc)
        return subprocess.CompletedProcess([BACKUP_SCRIPT], SCRIPT_UNFINISHED, "", detail)


def _folder_refusal(folder: str) -> str | None:
    """Why a folder cannot be the target, or None. The script runs from the repo
    under Git Bash, so only a full drive-letter path means the same thing there."""
    if folder.startswith(UNC_PREFIX):
        return "a network folder is not supported; pick a folder on a drive letter"
    if not (PureWindowsPath(folder).is_absolute() or Path(folder).is_absolute()):
        return f"{folder or '(none)'} is not a full path, like G:\\My Drive\\medialab-backups"
    if not Path(folder).is_dir():
        return f"folder {folder} does not exist; create it, then try again"
    return None


def _last_line(completed: subprocess.CompletedProcess[str], fallback: str) -> str:
    lines = (completed.stderr or completed.stdout).strip().splitlines()
    return lines[-1] if lines else fallback
