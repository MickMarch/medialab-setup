"""Optional daily job database backup in setup (MickMarch/medialab#185)."""

from pathlib import Path

from fakes import FakeShell, ScriptedPrompter

from medialab_setup.backup import (
    BACKUP_CHOICE_ON,
    BACKUP_FOLDER_PROMPT,
    BACKUP_PROMPT,
    BACKUP_TASK,
    BackupPhase,
    suggested_folder,
)
from medialab_setup.host import Outcome
from medialab_setup.scripts import GIT_BASH
from medialab_setup.workspace import Workspace

EXIT_TARGET_FAILED = 2
EXIT_NO_SNAPSHOT = 1


def _shell(enabled: bool = False) -> FakeShell:
    shell = FakeShell(existing_paths={GIT_BASH})
    shell.expect(BACKUP_TASK, stdout="ok\n" if enabled else "")
    return shell


def _enable_runs(shell: FakeShell) -> list[str]:
    return [args[-1] for args in shell.runs if "medialab-backup.sh enable" in args[-1]]


def _phase(root: Path, shell: FakeShell, prompter: ScriptedPrompter, **kw) -> BackupPhase:
    return BackupPhase(Workspace(root), shell, prompter, **kw)


def test_off_by_default(workspace_root: Path) -> None:
    shell = _shell()
    row = _phase(workspace_root, shell, ScriptedPrompter(confirms=True)).offer()
    assert row.outcome is Outcome.SKIPPED
    assert _enable_runs(shell) == []


def test_choosing_on_enables_with_the_folder(workspace_root: Path, tmp_path: Path) -> None:
    folder = tmp_path / "My Drive" / "medialab-backups"
    folder.mkdir(parents=True)
    shell = _shell()
    prompter = ScriptedPrompter(
        {BACKUP_PROMPT: [BACKUP_CHOICE_ON], BACKUP_FOLDER_PROMPT: [str(folder)]}
    )
    row = _phase(workspace_root, shell, prompter).offer()
    assert row.outcome is Outcome.APPLIED
    (command,) = _enable_runs(shell)
    assert str(folder) in command


def test_a_missing_folder_is_refused(workspace_root: Path, tmp_path: Path) -> None:
    shell = _shell()
    prompter = ScriptedPrompter(
        {BACKUP_PROMPT: [BACKUP_CHOICE_ON], BACKUP_FOLDER_PROMPT: [str(tmp_path / "nope")]}
    )
    row = _phase(workspace_root, shell, prompter).offer()
    assert row.outcome is Outcome.FAILED
    assert _enable_runs(shell) == []


def test_enabled_but_first_copy_failed_is_reported(workspace_root: Path, tmp_path: Path) -> None:
    shell = _shell()
    shell.expect("medialab-backup.sh enable", returncode=EXIT_TARGET_FAILED)
    row = _phase(workspace_root, shell, ScriptedPrompter()).enable(str(tmp_path))
    assert row.outcome is Outcome.APPLIED
    assert "first copy" in row.detail


def test_enable_failure_is_failed(workspace_root: Path, tmp_path: Path) -> None:
    shell = _shell()
    shell.expect("medialab-backup.sh enable", returncode=EXIT_NO_SNAPSHOT)
    row = _phase(workspace_root, shell, ScriptedPrompter()).enable(str(tmp_path))
    assert row.outcome is Outcome.FAILED


def test_already_on_is_left_alone(workspace_root: Path) -> None:
    shell = _shell(enabled=True)
    prompter = ScriptedPrompter()
    row = _phase(workspace_root, shell, prompter).offer()
    assert row.outcome is Outcome.OK
    assert BACKUP_PROMPT not in prompter.asked


def test_non_interactive_and_dry_run_never_enable(workspace_root: Path) -> None:
    for kw in ({"interactive": False}, {"dry_run": True}):
        shell = _shell()
        prompter = ScriptedPrompter({BACKUP_PROMPT: [BACKUP_CHOICE_ON]})
        row = _phase(workspace_root, shell, prompter, **kw).offer()
        assert row.outcome is Outcome.SKIPPED
        assert _enable_runs(shell) == []


def test_disable_runs_the_script(workspace_root: Path) -> None:
    shell = _shell(enabled=True)
    _phase(workspace_root, shell, ScriptedPrompter()).disable()
    assert any("medialab-backup.sh disable" in args[-1] for args in shell.runs)


def test_suggests_google_drive_only_when_present(tmp_path: Path) -> None:
    assert suggested_folder(tmp_path / "missing") == ""
    assert suggested_folder(tmp_path).endswith("medialab-backups")
