# medialab-setup

Install and update CLI for the [medialab](https://github.com/MickMarch/medialab)
stack. Runs on the host from a clone of the workspace, before any container
exists. Design: `docs/specs/setup-and-update-cli.md` in the workspace repo.

## Commands

| Command | Purpose |
|---|---|
| `setup` | fresh clone to a verified running stack: preflight, collect, render every `.env`, build, provision, host autostart, doctor |
| `update` | move a running stack to the current pins: check, snapshot, fetch, migrate `.env`, build, recreate, doctor, roll back on failure; once green, remove the retired Discover libraries and clean up Docker |
| `wizard` | the same install in a browser page on loopback; `setup.cmd` at the workspace root launches it |
| `wizard --fix <name>` | replace one credential the stack reports invalid: one field, check, write, recreate its container, verify |
| `check-credentials` | toast each invalid credential once a day; registered as a scheduled task by the host step |
| `plan` | collect and show what `setup` would write, writing nothing |

## Running

From the workspace root:

```bash
bin/medialab-setup.sh --help
```

Or directly:

```bash
uv run --project medialab-setup medialab-setup --help
```

## Configuration

The tool reads no `.env` of its own. It reads each service's `.env.example`
as the schema and writes that service's `.env`; secrets live only in the
`.env` that owns them. Non-secret answers are replayed from
`.medialab-setup/answers.toml` at the workspace root (gitignored).

## Retired Discover libraries

`setup` (after library registration) and `update` (after a green doctor,
and on every up-to-date run so a failed teardown is retried) delete the Jellyfin libraries "Discover Movies" and "Discover Shows" when
every path they hold is under the old Discover folder: `DISCOVER_HOST_DIR`
from the root `.env` if still present, otherwise `F:/MedialabDiscover`. A
library with that name and any other path is kept and reported. A drive-only
folder skips the teardown. A Jellyfin error is a warning naming each library
left behind, to delete in the Jellyfin dashboard, never a failed run.

`update` also drops service `.env` keys retired with the Discover libraries
(`REMOVED_KEYS` in `update_flow.py`), since the services reject unknown keys. The folder itself is never deleted;
remove it by hand (see `docs/host-setup.md` in the workspace).

## Docker cleanup

While the doctor is green, also when there was nothing to update, `update`
removes old images of the services built here. It keeps the running version and
the previous one: the version that ran before the update, and the next older
one if that is different. It then trims Docker's build cache to
5 GB; that cache is shared with other projects on the computer, whose next build
may be slower. Images of other projects, tags that are not versions, containers
and volumes are never touched. A failure is a warning. `update --dry-run` lists
what would go.

On Windows, Docker keeps the freed space for itself; its disk file shrinks only
when it is compacted by hand with Docker stopped.

A service counts as up to date when its version matches. After rebuilding the same
version by hand, run `docker compose up -d` yourself to start the new build.

## Development

```bash
uv sync --dev
uv run pytest
```
