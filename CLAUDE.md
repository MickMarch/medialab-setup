# CLAUDE.md - medialab-setup

Workspace rules, conventions, standards and workflow live in the root
[`medialab/CLAUDE.md`](../CLAUDE.md); it is the authority when anything here
disagrees. This file holds only what is specific to this code.

## Purpose

The install and update CLI. Spec: `docs/specs/setup-and-update-cli.md` in
the workspace. Not a service: no container, no compose entry, no `.env` of
its own. It drives the existing `bin/` scripts and writes the service `.env`
files; it never imports a service package.

## Rules specific to this repo

- Each service's `.env.example` is the schema. Render from it; never keep a
  parallel list of variables here.
- Shared values are generated or derived once and written everywhere; the
  key-pair table in `docs/secrets.md` is encoded as a test fixture.
- No secret is ever printed, logged, or written to `answers.toml`.
- Every write is atomic with a backup under `.medialab-setup/backup/`.
- Shell, git, Docker and HTTP are reached through `Shell` and `CredentialChecker`
  and faked at that boundary in tests (`tests/fakes.py`).
- Media folder names come from `medialab-contracts`, never literals here.
- Library roots are registered against Jellyfin directly on the host: the
  medialab-jellyfin worker publishes no port and only appends paths to
  libraries that already exist.
- Host steps print the PowerShell they will run and ask once per step;
  automatic logon and Docker Desktop's autostart switch are guided manual
  steps with a recheck. Checks must work without elevation: a SYSTEM task
  is probed through its task file (access denied means it exists), a
  firewall rule through `netsh`'s exit code.

- The wizard binds loopback only and requires its per-run token on every
  request; it never echoes a secret back to the page.

## Module layout

- `cli.py`: Typer command tree only.
- `workspace.py`: `.env` targets from `docker-compose.yml` build services plus root and gluetun; state and backup dirs.
- `envfile.py`: parse `.env.example` (order, comments, defaults) and `.env`; render one from the other.
- `files.py`: atomic write with pre-write backup.
- `answers.py`: the `Answers` model (asked, generated), secret-safe dumps.
- `bindings.py`: (target, key) to answers-field table; owners first; `KEY_PAIRS` from `docs/secrets.md`.
- `generate.py`: collect existing values, render every target, write all.
- `guides.py`: per asked credential, the console URL, click path, shape and which live check applies.
- `home_network.py`: this PC's address, router and device address, asked of the physical network card (a VPN would hide it); the web address field and what cannot work as one.
- `saved_address.py`: the web address saved in the gateway, which wins over the `.env`: setup starts from it, and drops it after `verify` once the operator answered.
- `vpn_kind.py`: `VpnKind` (WireGuard key, WireGuard file, OpenVPN), the fields and required fields per kind, inference for installs made before kinds.
- `vpn_config.py`: apply the kind to the answers (protocol, `custom` for a file, unused fields empty) and own `gluetun/wireguard/wg0.conf`: validate, resolve a host-name endpoint, install, remove for other kinds, move the legacy overlay path. Never prints the file.
- `checks.py`: `CredentialChecker`, read-only TMDB/Jellyfin/Discord calls; offline is a warning.
- `prompts.py`: `Prompter` protocol, questionary implementation, guide rendering, browser opener.
- `answers_file.py`: `.medialab-setup/answers.toml` read/write, non-secret only.
- `collect.py`: phase Collect; precedence existing > answers file > prompt; express/custom.
- `report.py`: Rich tables for answers and files; values shown only for non-secrets.
- `shell.py`: `Shell`, the host boundary (processes, ports, disk, local HTTP, host-name lookup); `FakeShell` in tests.
- `preflight.py`: phase Preflight; prerequisite table with winget ids and download URLs; engine, submodule, port and host-qBittorrent rows.
- `setup_flow.py`: phase order, `SetupOptions`, `SetupContext`, one runner per phase; `--skip-host`, `--stop-after`.
- `scripts.py`: Git Bash resolution (never WSL bash), the bin/ script and compose commands, `run_or_raise`.
- `host.py`: phase Host; `HostStep` table mirroring `docs/host-setup.md` (check script, apply script or manual text); elevated applies batched into one UAC prompt via `Shell.run_elevated`.
- `backup.py`: optional daily job database backup step; asks once (default off), validates the folder, runs `bin/medialab-backup.sh enable|disable`; used by setup's host phase and the wizard's Turn on / Turn off.
- `compose_project.py`: project name resolution (`COMPOSE_PROJECT_NAME` over the file's `name:`) and the ownership guard against another directory's running stack.
- `gitops.py`: `Git` over `Shell`; only the calls update needs.
- `update_flow.py`: check table (running / pinned / target), snapshot, ff-only fetch, `.env` migration (drops per-service `REMOVED_KEYS`), apply, verify, Discover teardown, rollback to the snapshot commit and backed-up `.env` files when apply or verify fails.
- `docker_cleanup.py`: after a green update, remove old version-tagged images of built services (never forced) and trim the build cache; never fails an update.
- `wizard/`: FastAPI + Jinja + htmx front end over the same phases. `app.py` routes and token guard, `runner.py` background run into a `LineLog`, `prompter.py` the `WebPrompter` answering from the form. Owns no rules: fields, help, checks and phases come from the CLI modules.
- `credential_check.py`: gateway credential map, daily toast ledger, WinRT toast script with a button opening a generated fix .cmd.
- `wizard/repair.py`: the `--fix` flow; writes one key, recreates the owning container, polls the gateway until ok.
- `jellyfin_client.py`: list, create and delete Jellyfin libraries on the host; `ensure_library_roots` registers Movies and Shows once, never `_incoming`; `remove_discover_libraries` deletes the retired "Discover Movies" and "Discover Shows" only when every path is under the old `DISCOVER_HOST_DIR` (default `F:/MedialabDiscover`), run by setup's provision phase and by update after verify or when up to date; failures are warnings naming what is left. `list_libraries` raises `JellyfinResponseError` on a bad body. The old names, key and default live here as `LEGACY_*` constants, not in contracts.
