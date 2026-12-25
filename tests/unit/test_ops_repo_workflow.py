"""The ops repo's workflow runs the learned link script only for the bot's own issue (D255, R-5.11).

The workflow merges by itself, so what starts it, what it may write and how
the issue's untrusted body reaches the script are pinned here.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

import yaml

from invoicebot.github.learned_link_file import LEARNED_LINK_LABEL

WORKFLOW = (
    Path(__file__).resolve().parents[2] / "deploy" / "ops-repo" / ".github" / "workflows" / "learned-link.yml"
)
COMMAND = "python3 -E -s scripts/learned_link_run.py"
EXPRESSION = "${{"
PINNED = re.compile(r"[^@]+@[0-9a-f]{40}")


def _text() -> str:
    return WORKFLOW.read_text(encoding="utf-8")


def _workflow() -> dict[Any, Any]:
    loaded: dict[Any, Any] = yaml.safe_load(_text())
    return loaded


def _job() -> dict[str, Any]:
    (job,) = _workflow()["jobs"].values()
    return dict(job)


def test_only_an_opened_issue_starts_the_workflow() -> None:
    """R-5.11: the one trigger is an opened issue, so an edit or a pull request starts nothing."""
    # YAML 1.1 reads the bare key ``on`` as the boolean true.
    assert _workflow()[True] == {"issues": {"types": ["opened"]}}
    assert "pull_request_target" not in _text()


def test_the_token_writes_contents_pull_requests_and_issues_only() -> None:
    """R-5.11: the workflow's token has the three write scopes the script uses and no other."""
    assert _workflow()["permissions"] == {"contents": "write", "pull-requests": "write", "issues": "write"}


def test_the_job_runs_only_for_the_bots_labelled_issue() -> None:
    """R-5.11: the job needs the bot's label and the bot's login, the login from a repo variable."""
    expected = (
        f"contains(github.event.issue.labels.*.name, '{LEARNED_LINK_LABEL}')"
        " && github.event.issue.user.login == vars.LEARNED_LINK_BOT"
    )

    assert _job()["if"] == expected


def test_every_action_is_pinned_to_a_commit() -> None:
    """R-5.11: an action is named by its full commit, never by a tag that can move."""
    used = [step["uses"] for step in _job()["steps"] if "uses" in step]

    assert used
    assert all(PINNED.fullmatch(action) is not None for action in used)


def test_the_issue_body_reaches_the_script_only_as_an_environment_variable() -> None:
    """R-5.11: the one command is fixed text, and the untrusted body is passed in ``env``."""
    (step,) = [step for step in _job()["steps"] if "run" in step]

    assert step["run"] == COMMAND
    assert EXPRESSION not in step["run"]
    assert step["env"]["ISSUE_BODY"] == "${{ github.event.issue.body }}"
