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
from medialab_setup.scripts import bash_executable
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
        return completed.returncode == 0 and completed.stdout.strip() == "ok"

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
        if not folder or not Path(folder).is_dir():
            return HostRow(
                Outcome.FAILED,
                BACKUP_STEP_NAME,
                f"folder {folder or '(none)'} does not exist; create it, then run setup again",
            )
        completed = self._script("enable", folder)
        if completed.returncode == EXIT_OK:
            return HostRow(Outcome.APPLIED, BACKUP_STEP_NAME, f"on; daily copy to {folder}")
        if completed.returncode == EXIT_TARGET_FAILED:
            return HostRow(
                Outcome.APPLIED,
                BACKUP_STEP_NAME,
                f"on, but the first copy to {folder} failed; kept locally, retried daily",
            )
        reason = (completed.stderr or completed.stdout).strip().splitlines()
        return HostRow(Outcome.FAILED, BACKUP_STEP_NAME, reason[-1] if reason else "enable failed")

    def disable(self) -> HostRow:
        self._script("disable")
        return HostRow(Outcome.SKIPPED, BACKUP_STEP_NAME, OFF_DETAIL)

    def _script(self, *args: str) -> subprocess.CompletedProcess[str]:
        repo = git_bash_path(self.workspace.root)
        command = " ".join(shlex.quote(part) for part in (BACKUP_SCRIPT, *args))
        return self.shell.run(
            [bash_executable(self.shell), "-lc", f"cd {shlex.quote(repo)} && {command}"]
        )
