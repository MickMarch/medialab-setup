"""Drive the workspace's bin/ scripts and compose through Git's bash and docker."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path

from medialab_setup.shell import Shell
from medialab_setup.workspace import ENV_FILE, Workspace

GIT_BASH = Path(r"C:\Program Files\Git\bin\bash.exe")
BASH = "bash"
BUILD_SCRIPT = "bin/medialab-build.sh"
PROVISION_SCRIPT = "bin/medialab-qbt-provision.sh"
DOCTOR_SCRIPT = "bin/medialab-doctor.sh"
VERSIONS_FILE = ".versions.env"
VERIFY_WINDOW_SECONDS = 300
VERIFY_INTERVAL_SECONDS = 15
GLUETUN_SERVICE = "gluetun"
GLUETUN_LOG_TAIL_LINES = 200
GLUETUN_ERROR_MARKER = " ERROR "
GLUETUN_ERROR_LIMIT = 10


class ScriptError(RuntimeError):
    """A bin/ script or compose exited non-zero."""


def bash_executable(shell: Shell) -> str:
    """Git's bash, never WSL's: the scripts assume Git Bash path handling."""
    if shell.path_exists(GIT_BASH):
        return str(GIT_BASH)
    found = shell.which(BASH)
    if found is None:
        raise ScriptError("Git Bash not found; install Git for Windows")
    return found


def script_command(shell: Shell, workspace: Workspace, script: str, *args: str) -> list[str]:
    return [bash_executable(shell), str(workspace.root / script), *args]


def compose_up_command(workspace: Workspace) -> list[str]:
    return [
        "docker",
        "compose",
        "--project-directory",
        str(workspace.root),
        "--env-file",
        str(workspace.root / ENV_FILE),
        "--env-file",
        str(workspace.root / VERSIONS_FILE),
        "up",
        "-d",
    ]


def run_or_raise(shell: Shell, command: list[str], what: str) -> None:
    code = shell.stream(command)
    if code != 0:
        raise ScriptError(f"{what} exited {code}")


def compose_logs_command(workspace: Workspace, service: str, tail: int) -> list[str]:
    return [
        "docker",
        "compose",
        "--project-directory",
        str(workspace.root),
        "--env-file",
        str(workspace.root / ENV_FILE),
        "logs",
        "--no-color",
        "--tail",
        str(tail),
        service,
    ]


def gluetun_errors(shell: Shell, workspace: Workspace) -> list[str]:
    """gluetun's own ERROR lines, newest last: an unknown provider name or a rejected
    key surfaces here in gluetun's words."""
    result = shell.run(compose_logs_command(workspace, GLUETUN_SERVICE, GLUETUN_LOG_TAIL_LINES))
    if result.returncode != 0:
        return []
    errors = [line.strip() for line in result.stdout.splitlines() if GLUETUN_ERROR_MARKER in line]
    return errors[-GLUETUN_ERROR_LIMIT:]


def wait_for_doctor(shell: Shell, workspace: Workspace, note: Callable[[str], object]) -> bool:
    """Run the doctor until green or the verify window closes. gluetun must pass its
    health check before the downloader starts, so the first runs may fail."""
    command = script_command(shell, workspace, DOCTOR_SCRIPT)
    note(f"$ {' '.join(command)}")
    waited = 0
    while True:
        if shell.stream(command) == 0:
            note("Doctor green.")
            return True
        if waited >= VERIFY_WINDOW_SECONDS:
            note(f"Doctor still failing after {VERIFY_WINDOW_SECONDS} s.")
            errors = gluetun_errors(shell, workspace)
            if errors:
                note("gluetun reported:")
                for line in errors:
                    note(f"  {line}")
            return False
        note(f"Doctor not green yet; retrying in {VERIFY_INTERVAL_SECONDS} s.")
        shell.sleep(VERIFY_INTERVAL_SECONDS)
        waited += VERIFY_INTERVAL_SECONDS
