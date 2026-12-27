"""The ops repo's Stores check runs the bot's own check over the ops repo's cards (D258, R-11.6).

The workflow runs code of this repository at a pinned commit over files a pull request
changes, so what starts it, what its token may do and how it is built are pinned here.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

import yaml

WORKFLOW = (
    Path(__file__).resolve().parents[2] / "deploy" / "ops-repo" / ".github" / "workflows" / "stores-check.yml"
)
PATHS = ["stores/**", "portals/**", ".github/workflows/stores-check.yml"]
PINNED = re.compile(r"[^@]+@[0-9a-f]{40}")
COMMIT = re.compile(r"[0-9a-f]{40}")
PULL_REQUEST_COMMAND = (
    """xargs -a "$RUNNER_TEMP/changed.txt" -d '\\n' uv run python scripts/check_config.py --pr"""
)


CHANGED_PORTALS_COMMAND = (
    """git -C ops -c core.quotePath=false diff --name-only "origin/${BASE_REF}...HEAD" -- portals"""
    ''' > "$RUNNER_TEMP/changed.txt"'''
)


def _text() -> str:
    return WORKFLOW.read_text(encoding="utf-8")


def _workflow() -> dict[Any, Any]:
    loaded: dict[Any, Any] = yaml.safe_load(_text())
    return loaded


def _job() -> dict[str, Any]:
    (job,) = _workflow()["jobs"].values()
    return dict(job)


def _steps(key: str) -> list[dict[str, Any]]:
    return [step for step in _job()["steps"] if key in step]


def test_only_a_pull_request_and_a_push_to_main_start_the_workflow() -> None:
    """D258, R-11.6: two triggers, the push only for main, both on the same three paths."""
    # YAML 1.1 reads the bare key ``on`` as the boolean true.
    assert _workflow()[True] == {
        "pull_request": {"paths": PATHS},
        "push": {"branches": ["main"], "paths": PATHS},
    }


def test_the_token_reads_contents_and_nothing_else() -> None:
    """D258, R-11.6: the workflow's permissions are read-only and the job sets none of its own."""
    assert _workflow()["permissions"] == {"contents": "read"}
    assert "permissions" not in _job()


def test_every_action_is_pinned_to_a_commit() -> None:
    """D258, R-11.6: an action is named by its full commit, never by a tag that can move."""
    used = [step["uses"] for step in _steps("uses")]

    assert used
    assert all(PINNED.fullmatch(action) is not None for action in used)


def test_every_checkout_keeps_no_credentials() -> None:
    """D258, R-11.6: a checkout does not leave the token in the clone."""
    checkouts = [step for step in _steps("uses") if step["uses"].startswith("actions/checkout@")]

    assert len(checkouts) == 2
    assert all(step["with"]["persist-credentials"] is False for step in checkouts)


def test_the_bot_is_checked_out_at_a_full_commit() -> None:
    """D258, R-11.6: the second checkout names the bot's repository and one pinned commit."""
    (bot,) = [step for step in _steps("uses") if step.get("with", {}).get("path") == "bot"]

    assert bot["with"]["repository"] == "makubexD/mk-invoice-bot"
    assert COMMIT.fullmatch(bot["with"]["ref"]) is not None


def test_no_command_holds_an_expression() -> None:
    """D258, R-11.6: no ``${{`` inside a command; the base branch reaches it through ``env``."""
    assert all("${{" not in step["run"] for step in _steps("run"))


def test_the_pull_request_command_gets_the_changed_portal_files_from_a_file() -> None:
    """D258, R-11.6: the changed portal names reach the check through a file and ``xargs -d``."""
    (step,) = [step for step in _steps("run") if step.get("if") == "github.event_name == 'pull_request'"]

    assert PULL_REQUEST_COMMAND in step["run"]
    assert CHANGED_PORTALS_COMMAND in step["run"]
    assert step["env"] == {"BASE_REF": "${{ github.base_ref }}"}


def test_the_ops_checkout_has_its_history_and_its_place() -> None:
    """D258, R-11.6: the base diff needs the ops repo's whole history, in ``ops``."""
    (ops,) = [step for step in _steps("uses") if step.get("with", {}).get("path") == "ops"]

    assert ops["with"]["fetch-depth"] == 0


def test_a_symlink_in_the_cards_fails_the_job() -> None:
    """D258, R-11.6: a card or portal file that is a link could read a file of the runner."""
    (step,) = [step for step in _steps("run") if "cp -r" in step["run"]]

    assert 'test -z "$(find ops/stores ops/portals -type l)"' in step["run"]


def test_the_workflow_uses_no_secret() -> None:
    """D258, R-11.6: it needs no secret and no token."""
    text = _text()

    assert "secrets." not in text
    assert "github.token" not in text
