"""The web address the gateway uses now.

One saved in the web UI or in Discord wins over the `.env`. Setup therefore starts
from that one, and drops it once the operator has answered.
"""

from __future__ import annotations

from medialab_setup.answers import Answers
from medialab_setup.bindings import ORCHESTRATOR
from medialab_setup.home_network import WEB_ADDRESS_FIELD
from medialab_setup.shell import Shell

SETTINGS_URL = "http://127.0.0.1:8000/api/v1/settings"
PERSON_HEADER = "X-Medialab-Person"
EMERGENCY_CALLER = "emergency"
"""Whoever runs setup is an admin."""
_SETTING_URL = f"{SETTINGS_URL}/{ORCHESTRATOR}/{WEB_ADDRESS_FIELD}"


def _headers(answers: Answers) -> dict[str, str]:
    return {
        "X-API-Key": answers.plain_value("orchestrator_api_key") or "",
        PERSON_HEADER: EMERGENCY_CALLER,
    }


def saved_web_address(shell: Shell, answers: Answers) -> str:
    """Empty when none is set, or when the stack does not run yet."""
    if answers.orchestrator_api_key is None:
        return ""
    body = shell.http_json("GET", SETTINGS_URL, _headers(answers))
    try:
        rows = body["services"][ORCHESTRATOR]  # type: ignore[index]
        return next(str(row["value"]) for row in rows if row["key"] == WEB_ADDRESS_FIELD)
    except (KeyError, TypeError, StopIteration):
        return ""


def use_env_web_address(shell: Shell, answers: Answers) -> bool:
    """Drop the saved one, so that the `.env` counts again."""
    return shell.http_json("DELETE", _SETTING_URL, _headers(answers)) is not None
