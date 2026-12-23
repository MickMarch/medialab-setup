"""Phase Collect: build the answers from existing files, the answers file, then prompts.

Precedence: an existing `.env` value wins over the answers file, which wins
over a prompt default. Express asks only required values that are still
unset; custom walks every asked field and every unbound template key.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from enum import Enum
from pathlib import Path

from pydantic import SecretStr

from medialab_setup.answers import Answers
from medialab_setup.answers_file import read_answers
from medialab_setup.bindings import (
    ASKED_FIELDS,
    BINDINGS,
    NEVER_BLOCKING,
    Binding,
    owner_of,
    required_fields,
)
from medialab_setup.checks import CredentialChecker
from medialab_setup.envfile import EnvTemplate, parse_env_values
from medialab_setup.generate import collect_existing
from medialab_setup.guides import guide_for
from medialab_setup.home_network import WEB_ADDRESS_FIELD, HomeNetwork, web_address_problem
from medialab_setup.prompts import Prompter, UrlOpener, open_in_browser, render_guide
from medialab_setup.vpn_config import validation_error, with_inferred_kind, with_vpn_kind
from medialab_setup.vpn_kind import CONFIG_PATH_FIELD, KIND_FIELD, applies, parse_kind
from medialab_setup.workspace import Workspace

# Offline checks on a typed value; each returns the problem, or None when usable.
LOCAL_VALIDATORS: dict[str, Callable[[str], str | None]] = {
    CONFIG_PATH_FIELD: validation_error,
    WEB_ADDRESS_FIELD: web_address_problem,
}


class Mode(str, Enum):
    EXPRESS = "express"
    CUSTOM = "custom"


class Source(str, Enum):
    EXISTING = "existing .env"
    ANSWERS_FILE = "answers file"
    PROMPT = "prompt"
    FOUND = "found on this PC"
    GENERATED = "generated"
    DEFAULT = "default"


class CollectError(RuntimeError):
    """A value could not be collected without a terminal, or failed validation."""


@dataclass
class Collected:
    answers: Answers
    sources: dict[str, Source] = field(default_factory=dict)
    warnings: list[str] = field(default_factory=list)


def _secret_set(value: object) -> bool:
    return isinstance(value, SecretStr) and bool(value.get_secret_value())


def _is_set(answers: Answers, name: str) -> bool:
    value = getattr(answers, name)
    return _secret_set(value) if isinstance(value, SecretStr) else value not in (None, "")


def collect(
    workspace: Workspace,
    *,
    mode: Mode,
    prompter: Prompter,
    checker: CredentialChecker,
    answers_file: Path | None = None,
    interactive: bool = True,
    opener: UrlOpener = open_in_browser,
    bindings: tuple[Binding, ...] = BINDINGS,
    find_home: Callable[[], HomeNetwork | None] = lambda: None,
    saved_address: Callable[[Answers], str] = lambda _: "",
) -> Collected:
    existing = collect_existing(workspace, bindings)
    answers = existing
    if answers_file is not None and answers_file.exists():
        answers = existing.merged_under(read_answers(answers_file))
    answers = with_inferred_kind(answers, workspace.wireguard_config_path)
    answers, unusable = _without_unusable_address(answers)
    sources: dict[str, Source] = {}
    for name in ASKED_FIELDS:
        if _is_set(existing, name):
            sources[name] = Source.EXISTING
        elif _is_set(answers, name):
            sources[name] = Source.ANSWERS_FILE
    collected = Collected(answers=answers, sources=sources, warnings=unusable)

    def wanted(name: str) -> bool:
        kind = collected.answers.vpn_credential_kind
        if not applies(name, kind):
            return False
        if mode is Mode.CUSTOM:
            return True
        return name in required_fields(kind) and not _is_set(collected.answers, name)

    if not interactive:
        pending = [n for n in ASKED_FIELDS if wanted(n) and n not in NEVER_BLOCKING]
        if pending:
            raise CollectError(f"missing values with no terminal to ask: {', '.join(pending)}")
    # Asked in order and re-checked each time: the VPN kind decides the fields after it.
    for name in ASKED_FIELDS:
        if not wanted(name):
            continue
        default = _template_default(workspace, name, bindings)
        if name == WEB_ADDRESS_FIELD:
            saved = saved_address(collected.answers)
            if saved and web_address_problem(saved) is None:
                collected.answers = collected.answers.model_copy(update={name: saved})
                collected.sources[name] = Source.EXISTING
            home = find_home()
            default = home.web_address if home else default
            if not interactive:
                _take_found(collected, name, default)
                continue
            if home is not None:
                prompter.note(home.hint)
        _ask_field(
            collected,
            name,
            prompter,
            checker,
            opener,
            default,
            required=name in required_fields(collected.answers.vpn_credential_kind),
        )

    if mode is Mode.CUSTOM:
        _ask_unbound_keys(workspace, collected, prompter, bindings)

    for name in ASKED_FIELDS:
        if name not in collected.sources:
            collected.sources[name] = Source.DEFAULT
    collected.answers = with_vpn_kind(collected.answers).with_generated()
    return collected


def _without_unusable_address(answers: Answers) -> tuple[Answers, list[str]]:
    """One from a file that the gateway would throw away is asked again."""
    problem = web_address_problem(answers.web_address) if answers.web_address else None
    if problem is None:
        return answers, []
    warning = f"{guide_for(WEB_ADDRESS_FIELD).title}: {answers.web_address} not used, {problem}"
    return answers.model_copy(update={WEB_ADDRESS_FIELD: None}), [warning]


def _take_found(collected: Collected, name: str, value: str) -> None:
    if value and not _is_set(collected.answers, name):
        collected.answers = collected.answers.model_copy(update={name: value})
        collected.sources[name] = Source.FOUND


def _template_default(workspace: Workspace, name: str, bindings: tuple[Binding, ...]) -> str:
    """The owning template's default for an asked field, so Enter can accept it."""
    owner = owner_of(name, bindings)
    if owner is None:
        return ""
    target = next((t for t in workspace.env_targets() if t.name == owner.target), None)
    if target is None or not target.example_path.exists():
        return ""
    template = EnvTemplate.from_path(target.example_path)
    return template.default_of(owner.key) if owner.key in template.keys else ""


def _ask_field(
    collected: Collected,
    name: str,
    prompter: Prompter,
    checker: CredentialChecker,
    opener: UrlOpener,
    template_default: str = "",
    *,
    required: bool,
) -> None:
    guide = guide_for(name)
    prompter.note(render_guide(guide))
    if guide.url and prompter.confirm(f"Open {guide.url} in your browser?", default=False):
        opener(guide.url)
    current = collected.answers.plain_value(name) or ""
    if not current and not guide.secret:
        current = template_default
    while True:
        if guide.choices:
            value = prompter.choose(
                guide.title, guide.choices, default=current or guide.choices[0].value
            )
        elif guide.secret:
            raw = prompter.secret(
                guide.title, has_current=bool(current), help_text=guide.looks_like
            )
            value = raw or current
        else:
            value = prompter.text(guide.title, default=current, help_text=guide.looks_like)
        if not value:
            if required:
                prompter.note("A value is required.")
                continue
            break
        problem = LOCAL_VALIDATORS[name](value) if name in LOCAL_VALIDATORS else None
        if problem is not None:
            prompter.note(f"{guide.title}: {problem}")
            continue
        if guide.check is None:
            break
        result = checker.run(guide.check, value)
        if result.unverified:
            collected.warnings.append(f"{guide.title}: {result.detail}")
            break
        if result.ok:
            prompter.note(result.detail)
            break
        prompter.note(result.detail)
    if value:
        typed: object = value
        if guide.secret:
            typed = SecretStr(value)
        elif name == KIND_FIELD:
            typed = parse_kind(value)
        collected.answers = collected.answers.model_copy(update={name: typed})
        collected.sources[name] = Source.PROMPT


def _ask_unbound_keys(
    workspace: Workspace,
    collected: Collected,
    prompter: Prompter,
    bindings: tuple[Binding, ...],
) -> None:
    bound = {(binding.target, binding.key) for binding in bindings}
    extra = {target: dict(keys) for target, keys in collected.answers.extra.items()}
    for target in workspace.env_targets():
        if not target.example_path.exists():
            continue
        template = EnvTemplate.from_path(target.example_path)
        existing = (
            parse_env_values(target.env_path.read_text(encoding="utf-8"))
            if target.env_path.exists()
            else {}
        )
        for entry in template.entries:
            if (target.name, entry.key) in bound:
                continue
            current = extra.get(target.name, {}).get(
                entry.key, existing.get(entry.key, entry.default)
            )
            value = prompter.text(
                f"{target.name}: {entry.key}", default=current, help_text="\n".join(entry.comments)
            )
            if value != entry.default:
                extra.setdefault(target.name, {})[entry.key] = value
            else:
                extra.get(target.name, {}).pop(entry.key, None)
    extra = {target: keys for target, keys in extra.items() if keys}
    collected.answers = collected.answers.model_copy(update={"extra": extra})
