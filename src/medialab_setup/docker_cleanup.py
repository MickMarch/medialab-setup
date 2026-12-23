"""Remove what earlier updates left in Docker: old images and old build cache.

Only images of the services built here whose tag is a version, never by force:
Docker itself then refuses an image that a container uses. Nothing here can fail
an update.
"""

from __future__ import annotations

import re
import subprocess
from collections.abc import Callable, Mapping

from rich.markup import escape

from medialab_setup.shell import Shell
from medialab_setup.workspace import Workspace

# Enough to rebuild every service without starting over.
BUILD_CACHE_LIMIT = "5GB"
# As bin/medialab-versions.sh writes them: `.postN` is N commits after the tag and
# `.dev0` has local edits on top, so both come after the plain version.
_VERSION = re.compile(
    r"(?P<major>\d+)\.(?P<minor>\d+)\.(?P<patch>\d+)(?:\.post(?P<post>\d+))?(?P<edited>\.dev0)?"
)
_CACHE_TOTAL = re.compile(r"^Total:\s*(?P<size>\S+)", re.MULTILINE)
_NOTHING = re.compile(r"0(?:\.0+)?B")

type Versions = Mapping[str, str]
type Note = Callable[[str], object]
type _Order = tuple[int, int, int, int, int]


def _order(tag: str) -> _Order | None:
    """None for a tag that is not a version, such as `dev` or `latest`."""
    found = _VERSION.fullmatch(tag)
    if found is None:
        return None
    return (
        int(found["major"]),
        int(found["minor"]),
        int(found["patch"]),
        int(found["post"] or 0),
        int(found["edited"] is not None),
    )


def outdated(tags: list[str], running: str, before: str | None) -> list[str]:
    """The versions to remove. Kept are the running one, the one that ran before the
    update, and the next older one, which after a normal update is that same one.
    Nothing when the running one is not a version."""
    current = _order(running)
    if current is None:
        return []
    versions = {tag: order for tag in tags if (order := _order(tag)) is not None}
    older = [tag for tag, order in versions.items() if order < current]
    kept = {running, before, max(older, key=versions.__getitem__, default=None)}
    return sorted((tag for tag in versions if tag not in kept), key=versions.__getitem__)


def old_images(
    shell: Shell, workspace: Workspace, running: Versions, before: Versions
) -> list[str]:
    listed = shell.run(["docker", "images", "--format", "{{.Repository}}:{{.Tag}}"])
    if listed.returncode != 0:
        raise OSError(listed.stderr.strip() or "docker images failed")
    tags: dict[str, list[str]] = {}
    for line in listed.stdout.splitlines():
        name, _, tag = line.strip().rpartition(":")
        tags.setdefault(name, []).append(tag)
    return [
        f"{image}:{tag}"
        for service, image in workspace.built_images().items()
        if service in running
        for tag in outdated(tags.get(image, []), running[service], before.get(service))
    ]


def clean_up(
    shell: Shell,
    workspace: Workspace,
    find_running: Callable[[], Versions],
    before: Versions,
    note: Note,
    *,
    dry_run: bool = False,
) -> None:
    try:
        running = find_running()
        images = old_images(shell, workspace, running, before)
        if dry_run:
            note(f"Would remove {len(images)} old images and trim the build cache:")
            for image in images:
                note(f"  {image}")
            return
        if images:
            shell.run(["docker", "image", "rm", *images])
            left = set(old_images(shell, workspace, running, before)) & set(images)
            note(f"Removed {len(images) - len(left)} old images.")
            if left:
                note(f"[yellow]warning:[/yellow] could not remove {', '.join(sorted(left))}")
        else:
            note("No old images.")
        _trim_build_cache(shell, note)
    except (OSError, subprocess.SubprocessError) as error:
        note(f"[yellow]warning:[/yellow] Docker cleanup did not finish: {escape(str(error))}")


def _trim_build_cache(shell: Shell, note: Note) -> None:
    trimmed = shell.run(
        ["docker", "builder", "prune", "--force", "--max-used-space", BUILD_CACHE_LIMIT]
    )
    if trimmed.returncode != 0:
        raise OSError(trimmed.stderr.strip() or "docker builder prune failed")
    total = _CACHE_TOTAL.search(trimmed.stdout)
    if total and not _NOTHING.fullmatch(total["size"]):
        note(f"Trimmed {total['size']} of build cache.")
