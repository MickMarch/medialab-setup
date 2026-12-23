from __future__ import annotations

import subprocess
from pathlib import Path

import pytest
from fakes import FakeShell
from rich.text import Text

from medialab_setup.docker_cleanup import BUILD_CACHE_LIMIT, clean_up, outdated
from medialab_setup.workspace import Workspace

LISTED = """medialab/svc-a:1.10.0
medialab/svc-a:1.9.0
medialab/svc-a:1.8.0
medialab/svc-a:1.8.0.post1
medialab/svc-a:dev
medialab/svc-a:<none>
medialab/svc-b:0.1.0
medialab/svc-b:0.2.0
medialab/svc-b:0.3.0
medialab/other:0.0.1
someone/medialab/svc-a:0.0.1
qmcgaw/gluetun:v3
"""


class DockerShell(FakeShell):
    """Keeps the list of images as `docker image rm` changes it."""

    def __init__(self, in_use: str = "") -> None:
        super().__init__()
        self.images = LISTED.splitlines()
        self.in_use = in_use
        self.expect("builder prune", stdout="ID  RECLAIMABLE\nTotal:\t12.5GB\n")

    def run(self, args: list[str], *, timeout: float = 0) -> subprocess.CompletedProcess[str]:
        done = super().run(args, timeout=timeout)
        if args[:2] == ["docker", "images"] and done.stdout == "" and done.returncode == 0:
            return subprocess.CompletedProcess(args, 0, "\n".join(self.images), "")
        if args[:3] == ["docker", "image", "rm"]:
            self.images = [i for i in self.images if i not in args[3:] or i == self.in_use]
            return subprocess.CompletedProcess(args, 1 if self.in_use else 0, "", "")
        return done


def _clean(root: Path, shell: FakeShell, **options: bool) -> str:
    notes: list[str] = []
    running = {"svc-a": "1.10.0", "svc-b": "0.3.0"}
    before = {"svc-a": "1.9.0", "svc-b": "0.3.0"}
    clean_up(shell, Workspace(root), lambda: running, before, notes.append, **options)
    return "\n".join(notes)


def test_only_old_versions_of_our_services_go(workspace_root: Path) -> None:
    shell = DockerShell()
    said = _clean(workspace_root, shell)
    gone = set(LISTED.splitlines()) - set(shell.images)
    assert gone == {"medialab/svc-a:1.8.0", "medialab/svc-a:1.8.0.post1", "medialab/svc-b:0.1.0"}
    assert "Removed 3 old images." in said and "Trimmed 12.5GB" in said
    prune = next(run for run in shell.runs if run[1] == "builder")
    assert prune[-2:] == ["--max-used-space", BUILD_CACHE_LIMIT]
    removal = next(run for run in shell.runs if run[1:3] == ["image", "rm"])
    assert not {"-f", "--force"} & set(removal)


def test_an_image_in_use_stays_and_is_named(workspace_root: Path) -> None:
    said = _clean(workspace_root, DockerShell(in_use="medialab/svc-a:1.8.0"))
    assert "Removed 2 old images." in said
    assert "could not remove medialab/svc-a:1.8.0" in said


def test_a_dry_run_only_lists(workspace_root: Path) -> None:
    shell = DockerShell()
    said = _clean(workspace_root, shell, dry_run=True)
    assert "Would remove 3 old images" in said and "medialab/svc-b:0.1.0" in said
    assert [run[:2] for run in shell.runs] == [["docker", "images"]]


@pytest.mark.parametrize("broken", ["docker images", "builder prune"])
def test_a_failure_is_only_a_warning(workspace_root: Path, broken: str) -> None:
    shell = DockerShell()
    shell.results[broken] = subprocess.CompletedProcess([broken], 1, "", "no [/such] thing")
    said = _clean(workspace_root, shell)
    assert "did not finish: no [/such] thing" in Text.from_markup(said).plain


def test_a_timeout_is_only_a_warning(workspace_root: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    def run(*_: object, **__: object) -> None:
        raise subprocess.TimeoutExpired("docker", 1)

    shell = DockerShell()
    monkeypatch.setattr(shell, "run", run)
    assert "Docker cleanup did not finish" in _clean(workspace_root, shell)


TAGS = [
    "1.0.0",
    "1.1.0",
    "1.2.0",
    "1.2.0.dev0",
    "1.2.0.post1",
    "1.2.0.post1.dev0",
    "1.3.0",
    "latest",
]


@pytest.mark.parametrize(
    ("running", "before", "kept"),
    [
        ("1.3.0", "1.2.0.post1.dev0", {"1.3.0", "1.2.0.post1.dev0"}),
        ("1.3.0", "1.0.0", {"1.3.0", "1.2.0.post1.dev0", "1.0.0"}),
        ("1.3.0", None, {"1.3.0", "1.2.0.post1.dev0"}),
        ("1.2.0.dev0", "1.1.0", {"1.2.0.dev0", "1.2.0", "1.1.0"}),
        ("1.1.0", "1.3.0", {"1.1.0", "1.0.0", "1.3.0"}),
        ("1.0.0", "-", {"1.0.0"}),
        ("dev", "1.0.0", set(TAGS)),
        ("0d4b1247af3a", "1.0.0", set(TAGS)),
    ],
)
def test_what_is_kept(running: str, before: str | None, kept: set[str]) -> None:
    assert set(TAGS) - set(outdated(TAGS, running, before)) == kept | {"latest"}
