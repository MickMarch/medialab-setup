"""Test doubles for the host boundary and the operator."""

from __future__ import annotations

import subprocess
from collections import deque
from collections.abc import Mapping
from pathlib import Path

from medialab_setup.guides import Choice
from medialab_setup.shell import Shell

GIB = 1024**3
# A required question re-asked this often with nothing scripted would loop forever.
MAX_UNSCRIPTED_ASKS = 5
DEFAULT_COMMANDS = frozenset({"git", "uv", "docker", "winget", "bash"})


class FakeShell(Shell):
    def __init__(
        self,
        *,
        commands: set[str] | None = None,
        open_ports: set[int] | None = None,
        existing_paths: set[Path] | None = None,
        http: Mapping[str, str | None] | None = None,
        free_bytes: int = 500 * GIB,
        hosts: Mapping[str, str] | None = None,
    ) -> None:
        self.hosts = dict(hosts or {})
        self.commands = set(DEFAULT_COMMANDS if commands is None else commands)
        self.open_ports = set(open_ports or set())
        self.existing_paths = set(existing_paths or set())
        self.http = dict(http or {})
        self.free_bytes = free_bytes
        self.runs: list[list[str]] = []
        self.results: dict[str, subprocess.CompletedProcess[str]] = {}
        self.install_adds: dict[str, str] = {}
        self.streams: list[list[str]] = []
        self.stream_codes: dict[str, deque[int]] = {}
        self.slept: list[float] = []
        self.elevated_scripts: list[str] = []
        self.compose_ls_json = "[]"
        self.json_calls: list[tuple[str, str]] = []
        self.json_answers: dict[str, object] = {}

    def which(self, name: str) -> str | None:
        return f"C:/bin/{name}.exe" if name in self.commands else None

    def expect(self, prefix: str, returncode: int = 0, stdout: str = "") -> None:
        self.results[prefix] = subprocess.CompletedProcess([prefix], returncode, stdout, "")

    def run(self, args: list[str], *, timeout: float = 0) -> subprocess.CompletedProcess[str]:
        self.runs.append(args)
        joined = " ".join(args)
        if args[:2] == ["winget", "install"]:
            command = self.install_adds.get(args[-1])
            if command:
                self.commands.add(command)
        if args[:3] == ["docker", "compose", "ls"] and "compose ls" not in self.results:
            return subprocess.CompletedProcess(args, 0, self.compose_ls_json, "")
        for fragment, result in self.results.items():
            if fragment in joined:
                return result
        return subprocess.CompletedProcess(args, 0, "", "")

    def expect_stream(self, fragment: str, *codes: int) -> None:
        self.stream_codes[fragment] = deque(codes)

    def stream(self, args: list[str], *, timeout: float = 0) -> int:
        self.streams.append(args)
        joined = " ".join(args)
        if self.output_sink is not None:
            self.output_sink(f"[fake] {Path(args[-1]).name}")
        for fragment, codes in self.stream_codes.items():
            if fragment in joined:
                return codes.popleft() if len(codes) > 1 else codes[0]
        return 0

    def sleep(self, seconds: float) -> None:
        self.slept.append(seconds)

    def run_elevated(self, script_path: Path) -> int:
        self.elevated_scripts.append(script_path.read_text())
        return 0

    def port_open(self, port: int, host: str = "") -> bool:
        return port in self.open_ports

    def disk_free_bytes(self, path: Path) -> int:
        return self.free_bytes

    def http_get_text(self, url: str) -> str | None:
        return self.http.get(url)

    def http_json(self, method: str, url: str, headers: dict[str, str]) -> object | None:
        self.json_calls.append((method, url))
        return self.json_answers.get(method)

    def resolve_host(self, name: str) -> str | None:
        return self.hosts.get(name)

    def path_exists(self, path: Path) -> bool:
        return path in self.existing_paths


class ScriptedPrompter:
    """Answers prompts from a queue per message; records notes and questions."""

    def __init__(self, script: dict[str, list[str]] | None = None, confirms: bool = False) -> None:
        self.script = {title: deque(values) for title, values in (script or {}).items()}
        self.confirms = confirms
        self.notes: list[str] = []
        self.asked: list[str] = []
        self.confirmed: list[str] = []

    def _pop(self, message: str) -> str:
        self.asked.append(message)
        queue = self.script.get(message)
        if queue:
            return queue.popleft()
        if self.asked.count(message) > MAX_UNSCRIPTED_ASKS:
            raise AssertionError(f"asked {message!r} repeatedly with no scripted answer")
        return ""

    def text(self, message: str, default: str, help_text: str) -> str:
        return self._pop(message) or default

    def secret(self, message: str, has_current: bool, help_text: str) -> str:
        return self._pop(message)

    def choose(self, message: str, choices: tuple[Choice, ...], default: str) -> str:
        value = self._pop(message)
        return value if value in {choice.value for choice in choices} else default

    def confirm(self, message: str, default: bool) -> bool:
        self.confirmed.append(message)
        return self.confirms

    def note(self, text: str) -> None:
        self.notes.append(text)
