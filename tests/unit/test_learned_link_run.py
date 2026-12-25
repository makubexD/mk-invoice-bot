"""Unit tests for the ops repo's runner, ``learned_link_run.py`` (D255, R-5.11).

A fake ``run`` records every command and answers from a script, so each test
sees exactly what the runner would do to the ops repo. Two tests at the end
run real ``git`` against a bare repo in a temporary folder.
"""

from __future__ import annotations

import importlib.util
import json
import subprocess
import sys
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest

ROOT = Path(__file__).resolve().parents[2]
SCRIPTS = ROOT / "deploy" / "ops-repo" / "scripts"


def _load_script(name: str) -> ModuleType:
    spec = importlib.util.spec_from_file_location(name, SCRIPTS / f"{name}.py")
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    # A dataclass in a module loaded by path looks its module up by name,
    # and the runner imports the rules script by that name.
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


learned_link_pr = _load_script("learned_link_pr")
learned_link_run = _load_script("learned_link_run")

#: From tests/synthetic_rucs.txt; no real RUC may appear here.
RUC = "20000000001"
OTHER_RUC = "20000000010"
T0 = "2026-12-24T10:00:00.000000Z"
T1 = "2026-12-24T11:00:00.000000Z"
T2 = "2026-12-24T12:00:00.000000Z"
ISSUE = 7
#: The number of the pull request that ``gh pr create`` opens.
PULL = "9"
AUTHOR = "github-actions[bot]"
EMAIL = "41898282+github-actions[bot]@users.noreply.github.com"
MAIN_COMMIT = "a" * 40
HEAD_COMMIT = "b" * 40
FILE = f"learned_links/{RUC}.json"
#: The issuer's listing, and the listing of one branch's own pull request.
LISTING = ["gh", "pr", "list", "--state", "open", "--limit", "200", "--json", "number,headRefName,title"]
OWN_LISTING = ("gh", "pr", "list", "--state", "open", "--head")
CREATED = "https://github.com/example/ops/pull/9\n"
SUPERSEDED = f"superseded by #{ISSUE}"
RETRY_WAIT_S = 10


def _digits(changed_at: str) -> str:
    return "".join(char for char in changed_at if char.isdigit())


#: Every issue of these tests is number 7 and changed at T1.
BRANCH = f"learned-link/{RUC}/{_digits(T1)}-{ISSUE}"
MERGE = ["gh", "pr", "merge", PULL, "--squash", "--delete-branch", "--match-head-commit", HEAD_COMMIT]
CLOSE_OWN = ["gh", "pr", "close", BRANCH, "--delete-branch"]


def _template(kept: str = "abc") -> dict[str, Any]:
    """Return a learnable template that keeps ``kept`` as read."""
    params = [
        {"name": "s", "literal": None, "fmt": "serie"},
        {"name": "n", "literal": None, "fmt": "numero"},
        {"name": "k", "literal": kept, "fmt": None},
    ]
    return {"base": "https://portal.example.pe/doc", "params": params}


def _approved(changed_at: str = T1, **changes: Any) -> dict[str, Any]:
    """Return an approved link's file with 2 proofs, changed by ``changes``."""
    link = {
        "format": 1,
        "ruc": RUC,
        "state": "approved",
        "proofs": 2,
        "last_receipt": "01-F001-119",
        "changed_at": changed_at,
        "template": _template(),
    }
    return {**link, **changes}


def _veto(changed_at: str = T1) -> dict[str, Any]:
    """Return the file of the owner's veto."""
    return _approved(changed_at, state="rejected", template=None)


def _issue(link: dict[str, Any]) -> str:
    """Return the issue body the bot writes for ``link``."""
    return f"<!-- learned-link:{RUC} -->\n\n```json\n{learned_link_pr.canonical(link)}```\n"


def _open(
    number: int, changed_at: str, issue: int, *, ruc: str = RUC, state: str = "approved"
) -> dict[str, Any]:
    """Return an open pull request of a learned link, as ``gh pr list`` shows it."""
    return {
        "number": number,
        "headRefName": f"learned-link/{ruc}/{_digits(changed_at)}-{issue}",
        "title": f"learned link {ruc}: {state}",
    }


LINK = _approved()
FILED = learned_link_pr.canonical(LINK)
#: A later change of the file's own issuer with another value kept as read: ``in_doubt`` over ``OLDER``.
OTHER_LINK = _approved(template=_template(kept="xyz"))
OLDER = learned_link_pr.canonical(_approved(T0))
NEWER = learned_link_pr.canonical(_approved(T2))
EARLIER = _open(3, T0, 5)
LATER = _open(4, T2, 6)
CLOSE_EARLIER = [
    ["gh", "pr", "close", "3", "--delete-branch", "--comment", SUPERSEDED],
    ["gh", "issue", "close", "5", "--comment", SUPERSEDED],
]
CLOSE_LATER = [
    ["gh", "pr", "close", "4", "--delete-branch", "--comment", SUPERSEDED],
    ["gh", "issue", "close", "6", "--comment", SUPERSEDED],
]


@dataclass
class Recorder:
    """A ``run`` that records every argument list and answers from a script.

    ``mains`` is the issuer's file on ``main`` at each ``git checkout`` (a text,
    bytes as they are, or None for no file) and ``listings`` the issuer's open pull requests at
    each listing; the last one repeats. ``failing`` gives, for a command's
    first words, the exit codes of its calls in order, 0 after them. The own
    pull request is open from ``gh pr create`` until it is merged or closed.
    ``git``, when given, runs the ``git`` commands for real.
    """

    repo: Path
    mains: Sequence[str | bytes | None] = (None,)
    listings: Sequence[list[dict[str, Any]]] = ([],)
    failing: dict[tuple[str, ...], list[int]] = field(default_factory=dict)
    own_open: bool = False
    created: str = CREATED
    git: Callable[[list[str]], subprocess.CompletedProcess[str]] | None = None
    calls: list[list[str]] = field(default_factory=list, init=False)
    slept: list[float] = field(default_factory=list, init=False)

    def __post_init__(self) -> None:
        # The scripts are used up as the run goes: each recorder has its own.
        self._mains = list(self.mains)
        self._listings = list(self.listings)
        self._failing = {words: list(codes) for words, codes in self.failing.items()}

    def __call__(self, args: list[str]) -> subprocess.CompletedProcess[str]:
        self.calls.append(args)
        code = self._exit_code(args)
        if code != 0:
            return subprocess.CompletedProcess(args, code, "", "scripted failure")
        if args[0] == "git" and self.git is not None:
            return self.git(args)
        return subprocess.CompletedProcess(args, 0, self._printed(args), "")

    def _exit_code(self, args: list[str]) -> int:
        for words, codes in self._failing.items():
            if tuple(args[: len(words)]) == words and codes:
                return codes.pop(0)
        return 0

    def _printed(self, args: list[str]) -> str:
        answers: dict[tuple[str, ...], Callable[[], str]] = {
            ("git", "rev-parse", "origin/main"): lambda: MAIN_COMMIT,
            ("git", "rev-parse", "HEAD"): lambda: HEAD_COMMIT,
            ("git", "checkout"): self._check_out,
            tuple(LISTING): lambda: json.dumps(self._next(self._listings)),
            OWN_LISTING: lambda: json.dumps([{"number": int(PULL)}] if self.own_open else []),
            ("gh", "pr", "create"): self._create,
            ("gh", "pr", "merge"): self._close_own,
            tuple(CLOSE_OWN): self._close_own,
        }
        for words, answer in answers.items():
            if tuple(args[: len(words)]) == words:
                return answer()
        return ""

    @staticmethod
    def _next(script: list[Any]) -> Any:
        return script.pop(0) if len(script) > 1 else script[0]

    def _check_out(self) -> str:
        """Put the issuer's file in the folder as this try's ``main`` has it."""
        text = self._next(self._mains)
        path = self.repo / FILE
        if text is None:
            path.unlink(missing_ok=True)
        else:
            path.parent.mkdir(exist_ok=True)
            path.write_bytes(text if isinstance(text, bytes) else text.encode("utf-8"))
        return ""

    def _create(self) -> str:
        self.own_open = True
        return self.created

    def _close_own(self) -> str:
        self.own_open = False
        return ""


def _handle(recorder: Recorder, link: dict[str, Any]) -> int:
    """Run the issue that carries ``link`` against ``recorder``."""
    return learned_link_run.handle(_issue(link), ISSUE, recorder.repo, recorder, recorder.slept.append)


def _starting(calls: list[list[str]], *words: str) -> list[list[str]]:
    """Return the commands that start with ``words``."""
    return [call for call in calls if call[: len(words)] == list(words)]


def _tries(recorder: Recorder) -> list[list[list[str]]]:
    """Return the commands of each try: those from one ``git checkout`` to the next."""
    tries: list[list[list[str]]] = []
    for call in recorder.calls:
        if call[:2] == ["git", "checkout"]:
            tries.append([])
        if tries:
            tries[-1].append(call)
    return tries


def _issue_comments(recorder: Recorder) -> list[str]:
    """Return the texts commented on the issue, in order."""
    return [call[-1] for call in _starting(recorder.calls, "gh", "issue", "comment", str(ISSUE), "--body")]


def _is_closed(recorder: Recorder) -> bool:
    return ["gh", "issue", "close", str(ISSUE)] in recorder.calls


def _is_labelled(recorder: Recorder) -> bool:
    return ["gh", "pr", "edit", PULL, "--add-label", "needs-owner"] in recorder.calls


def _files_nothing(calls: list[list[str]]) -> bool:
    """Whether ``calls`` hold no push, no new pull request and no merge."""
    return not any(
        _starting(calls, *words) for words in (("git", "push"), ("gh", "pr", "create"), ("gh", "pr", "merge"))
    )


def test_invalid_body_gets_a_comment_and_the_label_and_no_git(tmp_path: Path) -> None:
    """R-5.11, D255: a body that does not validate is known before any git, and nothing of it is copied."""
    recorder = Recorder(tmp_path)

    code = learned_link_run.handle("rm -rf /", ISSUE, tmp_path, recorder, recorder.slept.append)

    assert code == 0
    assert recorder.calls == [
        ["gh", "issue", "comment", "7", "--body", learned_link_pr.COMMENT_INVALID],
        ["gh", "issue", "edit", "7", "--add-label", "invalid"],
    ]


def test_invalid_body_whose_comment_fails_is_a_failed_run(tmp_path: Path) -> None:
    """R-5.11, D255: an invalid issue nobody was told about does not pass as a run that worked."""
    recorder = Recorder(tmp_path, failing={("gh", "issue", "comment"): [1]})

    code = learned_link_run.handle("rm -rf /", ISSUE, tmp_path, recorder, recorder.slept.append)

    assert code == 1
    assert ["gh", "issue", "edit", "7", "--add-label", "invalid"] in recorder.calls


def test_first_file_is_pushed_merged_and_the_issue_closed(tmp_path: Path) -> None:
    """R-5.11, D255: an issuer's first file merges by itself, by exactly these commands."""
    recorder = Recorder(tmp_path)
    title = f"learned link {RUC}: approved"

    code = _handle(recorder, LINK)

    assert code == 0
    assert recorder.calls == [
        ["git", "fetch", "origin", "main"],
        ["git", "rev-parse", "origin/main"],
        ["git", "checkout", "--force", "--no-track", "-B", BRANCH, "origin/main"],
        ["git", "clean", "-fdq", "--", "learned_links"],
        LISTING,
        ["git", "add", FILE],
        ["git", "-c", f"user.name={AUTHOR}", "-c", f"user.email={EMAIL}", "commit", "-m", title],
        ["git", "push", "--force", "origin", f"HEAD:refs/heads/{BRANCH}"],
        ["git", "rev-parse", "HEAD"],
        ["gh", "pr", "list", "--state", "open", "--head", BRANCH, "--json", "number"],
        ["gh", "pr", "create", "--base", "main", "--head", BRANCH, "--title", title, "--body", "Closes #7"],
        LISTING,
        MERGE,
        ["gh", "issue", "comment", "7", "--body", learned_link_pr.COMMENT_NEW],
        ["gh", "issue", "close", "7"],
        LISTING,
    ]
    assert (tmp_path / FILE).read_text(encoding="utf-8") == FILED
    assert recorder.slept == []


def test_pull_request_whose_number_is_not_printed_is_not_merged_in_that_try(tmp_path: Path) -> None:
    """R-5.11, D255: no merge without the pull request's number; the next try reads it from the listing."""
    recorder = Recorder(tmp_path, created="Created\n")

    code = _handle(recorder, LINK)

    first, second = _tries(recorder)
    assert not _starting(first, "gh", "pr", "merge")
    assert MERGE in second
    assert len(_starting(recorder.calls, "gh", "pr", "create")) == 1
    assert code == 0


@pytest.mark.parametrize(
    ("filed", "comment"),
    [
        pytest.param(FILED, learned_link_pr.COMMENT_UNCHANGED, id="unchanged"),
        pytest.param(NEWER, learned_link_pr.COMMENT_NOT_LATER, id="stale"),
    ],
)
def test_issue_with_nothing_to_write_is_commented_and_closed(
    tmp_path: Path, filed: str, comment: str
) -> None:
    """R-5.11, D255: ``unchanged`` and ``stale`` write nothing and close the issue."""
    recorder = Recorder(tmp_path, mains=(filed,))

    code = _handle(recorder, LINK)

    assert code == 0
    assert _files_nothing(recorder.calls)
    assert _issue_comments(recorder) == [comment]
    assert _is_closed(recorder)


def test_unchanged_approved_link_closes_the_earlier_pull_request_only(tmp_path: Path) -> None:
    """R-5.11, D255: a try that merged and stopped is finished by the next one; a later change stays."""
    recorder = Recorder(tmp_path, mains=(FILED,), listings=([EARLIER, LATER],))

    code = _handle(recorder, LINK)

    assert code == 0
    assert all(call in recorder.calls for call in CLOSE_EARLIER)
    assert not any(call in recorder.calls for call in CLOSE_LATER)


def test_unchanged_veto_closes_every_pull_request_of_the_issuer(tmp_path: Path) -> None:
    """R-5.11, D255: a veto that is already filed closes whatever still waits, earlier or later."""
    recorder = Recorder(tmp_path, mains=(learned_link_pr.canonical(_veto()),), listings=([EARLIER, LATER],))

    code = _handle(recorder, _veto())

    assert code == 0
    assert all(call in recorder.calls for call in CLOSE_EARLIER + CLOSE_LATER)


def test_another_link_is_left_open_for_the_owner(tmp_path: Path) -> None:
    """R-5.11, D255: ``in_doubt`` opens the pull request, labels it and comments on both, and never merges."""
    recorder = Recorder(tmp_path, mains=(OLDER,))
    comment = learned_link_pr.decide(_issue(OTHER_LINK), OLDER).comment

    code = _handle(recorder, OTHER_LINK)

    assert code == 0
    assert len(_starting(recorder.calls, "git", "push")) == 1
    assert len(_starting(recorder.calls, "gh", "pr", "create")) == 1
    assert ["git", "diff", "--quiet", MAIN_COMMIT, "origin/main", "--", FILE] in recorder.calls
    assert _is_labelled(recorder)
    assert ["gh", "pr", "comment", PULL, "--body", comment] in recorder.calls
    assert _issue_comments(recorder) == [comment]
    assert not _starting(recorder.calls, "gh", "pr", "merge")
    assert not _is_closed(recorder)


def test_another_link_over_its_open_pull_request_is_labelled_again(tmp_path: Path) -> None:
    """R-5.11, D255: a re-run of ``in_doubt`` opens no second pull request and still adds the label."""
    recorder = Recorder(tmp_path, mains=(OLDER,), own_open=True)

    code = _handle(recorder, OTHER_LINK)

    assert code == 0
    assert not _starting(recorder.calls, "gh", "pr", "create")
    assert _is_labelled(recorder)


def test_later_pull_request_of_the_issuer_closes_the_issue(tmp_path: Path) -> None:
    """R-5.11, D255: one open pull request per issuer, the latest change: an earlier issue files nothing."""
    recorder = Recorder(tmp_path, listings=([LATER],))

    code = _handle(recorder, LINK)

    assert code == 0
    assert _files_nothing(recorder.calls)
    assert _issue_comments(recorder) == [learned_link_run.COMMENT_LATER_WAITS]
    assert "a later change of this issuer waits in a pull request" in learned_link_run.COMMENT_LATER_WAITS
    assert _is_closed(recorder)


def test_pull_requests_of_another_issuer_or_another_shape_are_ignored(tmp_path: Path) -> None:
    """R-5.11, D255: only a branch of this issuer in the runner's own form counts as waiting."""
    odd = {"number": 5, "headRefName": f"learned-link/{RUC}/x", "title": f"learned link {RUC}: rejected"}
    recorder = Recorder(tmp_path, listings=([_open(4, T2, 6, ruc=OTHER_RUC), odd],))

    code = _handle(recorder, LINK)

    assert code == 0
    assert MERGE in recorder.calls
    assert not _starting(recorder.calls, "gh", "pr", "close")


def test_merge_closes_the_issuers_earlier_pull_request_and_its_issue(tmp_path: Path) -> None:
    """R-5.11, D255: a change that merges closes the issuer's earlier one, after the merge."""
    recorder = Recorder(tmp_path, listings=([EARLIER],))

    code = _handle(recorder, LINK)

    assert code == 0
    after = recorder.calls[recorder.calls.index(MERGE) :]
    assert all(call in after for call in CLOSE_EARLIER)


@pytest.mark.parametrize("vetoed_at", [T0, T2])
def test_approved_link_waits_while_a_vetos_pull_request_is_open(tmp_path: Path, vetoed_at: str) -> None:
    """R-5.11, D255: no approved link is filed over a veto that waits, whatever the veto's time."""
    recorder = Recorder(tmp_path, listings=([_open(3, vetoed_at, 5, state="rejected")],))

    code = _handle(recorder, LINK)

    assert code == 0
    assert _files_nothing(recorder.calls)
    assert not _starting(recorder.calls, "gh", "pr", "close", "3")
    assert _issue_comments(recorder) == [learned_link_run.COMMENT_VETO_WAITS]
    assert "a veto of this issuer waits in a pull request" in learned_link_run.COMMENT_VETO_WAITS
    assert _is_closed(recorder)


def test_merged_link_does_not_close_a_vetos_earlier_pull_request(tmp_path: Path) -> None:
    """R-5.11, D255: a run that is not a veto never closes the owner's veto, even an earlier one."""
    recorder = Recorder(tmp_path, listings=([], [], [_open(3, T0, 5, state="rejected")]))

    code = _handle(recorder, LINK)

    assert code == 0
    assert MERGE in recorder.calls
    assert not _starting(recorder.calls, "gh", "pr", "close")


def test_same_time_and_a_later_issue_number_counts_as_later(tmp_path: Path) -> None:
    """R-5.11, D255: changes are ordered by ``changed_at``, then by issue number."""
    recorder = Recorder(tmp_path, listings=([_open(4, T1, ISSUE + 1)],))

    code = _handle(recorder, LINK)

    assert code == 0
    assert _files_nothing(recorder.calls)
    assert _issue_comments(recorder) == [learned_link_run.COMMENT_LATER_WAITS]


@pytest.mark.parametrize(
    ("filed", "link"),
    [pytest.param(OLDER, OTHER_LINK, id="in_doubt"), pytest.param(None, LINK, id="merge")],
)
def test_later_pull_request_seen_after_the_push_closes_the_own_one(
    tmp_path: Path, filed: str | None, link: dict[str, Any]
) -> None:
    """R-5.11, D255: two runs at once both pass the first look; the second look settles the earlier issue."""
    recorder = Recorder(tmp_path, mains=(filed,), listings=([], [LATER]))

    code = _handle(recorder, link)

    assert code == 0
    assert len(_starting(recorder.calls, "git", "push")) == 1
    assert CLOSE_OWN in recorder.calls
    assert _issue_comments(recorder) == [learned_link_run.COMMENT_LATER_WAITS]
    assert _is_closed(recorder)
    assert not _is_labelled(recorder)
    assert not _starting(recorder.calls, "gh", "pr", "merge")


def test_earlier_pull_request_seen_after_the_push_is_closed_by_an_open_one(tmp_path: Path) -> None:
    """R-5.11, D255: a pull request that opens closes the issuer's earlier one and stays for the owner."""
    recorder = Recorder(tmp_path, mains=(OLDER,), listings=([], [EARLIER]))

    code = _handle(recorder, OTHER_LINK)

    assert code == 0
    assert all(call in recorder.calls for call in CLOSE_EARLIER)
    assert CLOSE_OWN not in recorder.calls
    assert _is_labelled(recorder)


def test_file_that_changed_after_the_push_is_decided_again(tmp_path: Path) -> None:
    """R-5.11, D255: ``in_doubt`` is not left to the owner over a file that moved; the new file decides."""
    recorder = Recorder(tmp_path, mains=(OLDER, NEWER), failing={("git", "diff"): [1]})

    code = _handle(recorder, OTHER_LINK)

    first, second = _tries(recorder)
    assert not _starting(first, "gh", "pr", "edit")
    assert CLOSE_OWN in second
    assert _issue_comments(recorder) == [learned_link_pr.COMMENT_NOT_LATER]
    assert _is_closed(recorder)
    assert code == 0


def test_veto_merges_without_looking_and_then_closes_every_pull_request(tmp_path: Path) -> None:
    """R-5.11, D255: the owner's veto merges whatever waits, and closes all of it after the merge."""
    recorder = Recorder(tmp_path, mains=(OLDER,), listings=([EARLIER, LATER],))

    code = _handle(recorder, _veto())

    merged = recorder.calls.index(MERGE)
    assert code == 0
    assert LISTING not in recorder.calls[:merged]
    assert all(call in recorder.calls[merged:] for call in CLOSE_EARLIER + CLOSE_LATER)
    assert f"learned link {RUC}: rejected" in _starting(recorder.calls, "gh", "pr", "create")[0]


def test_veto_whose_merge_fails_once_merges_on_the_second_try(tmp_path: Path) -> None:
    """R-5.11, D255: a veto refused because ``main`` moved is built again on the new ``main``."""
    recorder = Recorder(tmp_path, mains=(OLDER,), failing={("gh", "pr", "merge"): [1]})

    code = _handle(recorder, _veto())

    assert code == 0
    assert len(_starting(recorder.calls, "gh", "pr", "merge")) == 2
    assert _is_closed(recorder)


def test_merge_that_fails_once_is_tried_again_from_a_fresh_main(tmp_path: Path) -> None:
    """R-5.11, D255: the second try fetches and decides again, pushes over the open pull request and waits."""
    recorder = Recorder(tmp_path, failing={("gh", "pr", "merge"): [1]})

    code = _handle(recorder, LINK)

    assert code == 0
    assert len(_starting(recorder.calls, "git", "fetch")) == 2
    assert len(_tries(recorder)) == 2
    assert len(_starting(recorder.calls, "gh", "pr", "create")) == 1
    assert len(_starting(recorder.calls, "gh", "pr", "merge")) == 2
    # After the failed try, and before the merge of a push over an open pull request.
    assert recorder.slept == [RETRY_WAIT_S, RETRY_WAIT_S]


def test_rerun_over_its_open_pull_request_waits_and_merges_it(tmp_path: Path) -> None:
    """R-5.11, D255: a re-run of the job merges the pull request it finds, once GitHub had time to move it."""
    recorder = Recorder(tmp_path, own_open=True)

    code = _handle(recorder, LINK)

    assert code == 0
    assert not _starting(recorder.calls, "gh", "pr", "create")
    assert recorder.slept == [RETRY_WAIT_S]
    assert _starting(recorder.calls, "gh", "pr", "merge") == [MERGE]


def test_merge_that_answers_non_zero_but_merged_is_settled_by_the_next_try(tmp_path: Path) -> None:
    """R-5.11, D255: the next try finds the file on ``main`` and closes what the merge left open."""
    recorder = Recorder(
        tmp_path, mains=(None, FILED), listings=([EARLIER],), failing={("gh", "pr", "merge"): [1]}
    )

    code = _handle(recorder, LINK)

    assert code == 0
    assert CLOSE_OWN in recorder.calls
    assert all(call in recorder.calls for call in CLOSE_EARLIER)
    assert _issue_comments(recorder) == [learned_link_pr.COMMENT_UNCHANGED]
    assert _is_closed(recorder)
    assert len(_starting(recorder.calls, "gh", "pr", "merge")) == 1


def test_merge_that_fails_three_times_is_left_to_the_owner(tmp_path: Path) -> None:
    """R-5.11, D255: after the last try the pull request is labelled and says that nothing is in doubt."""
    recorder = Recorder(tmp_path, failing={("gh", "pr", "merge"): [1, 1, 1]})

    code = _handle(recorder, LINK)

    assert code == 1
    assert len(_starting(recorder.calls, "gh", "pr", "merge")) == learned_link_run.MERGE_TRIES == 3
    assert _is_labelled(recorder)
    assert ["gh", "pr", "comment", PULL, "--body", learned_link_run.COMMENT_MERGE_FAILED] in recorder.calls
    assert _issue_comments(recorder) == [learned_link_run.COMMENT_MERGE_FAILED]
    assert "Nothing is in doubt" in learned_link_run.COMMENT_MERGE_FAILED
    assert "Do not close it" in learned_link_run.COMMENT_MERGE_FAILED
    assert not _is_closed(recorder)


def test_third_merge_that_answers_non_zero_but_merged_is_settled(tmp_path: Path) -> None:
    """R-5.11, D255: the look after the last try finds the file on ``main``: no label, no failure comment."""
    recorder = Recorder(tmp_path, mains=(None, None, None, FILED), failing={("gh", "pr", "merge"): [1, 1, 1]})

    code = _handle(recorder, LINK)

    assert code == 0
    assert not _is_labelled(recorder)
    assert _issue_comments(recorder) == [learned_link_pr.COMMENT_UNCHANGED]
    assert _is_closed(recorder)


def test_listing_that_fails_after_a_merge_ends_the_run_without_a_new_try(tmp_path: Path) -> None:
    """R-5.11, D255: after a merge no new try starts; a re-run of the job settles the rest."""
    recorder = Recorder(tmp_path, failing={tuple(LISTING): [0, 0, 1]})

    code = _handle(recorder, LINK)

    assert code == 1
    assert _starting(recorder.calls, "gh", "pr", "merge") == [MERGE]
    assert not _is_labelled(recorder)
    assert _issue_comments(recorder) == [learned_link_pr.COMMENT_NEW]
    assert recorder.slept == []


def test_comment_that_fails_after_a_merge_still_closes_the_rest(tmp_path: Path) -> None:
    """R-5.11, D255: each step after a merge is attempted once, whatever the one before it did."""
    recorder = Recorder(tmp_path, listings=([EARLIER],), failing={("gh", "issue", "comment"): [1]})

    code = _handle(recorder, LINK)

    assert code == 1
    assert _is_closed(recorder)
    assert all(call in recorder.calls for call in CLOSE_EARLIER)
    assert _starting(recorder.calls, "gh", "pr", "merge") == [MERGE]


def test_issue_that_does_not_close_after_a_merge_is_a_failed_run(tmp_path: Path) -> None:
    """R-5.11, D255: an issue left open after its merge fails the run, so that a re-run closes it."""
    recorder = Recorder(tmp_path, listings=([EARLIER],), failing={("gh", "issue", "close", str(ISSUE)): [1]})

    code = _handle(recorder, LINK)

    assert code == 1
    assert _starting(recorder.calls, "gh", "pr", "merge") == [MERGE]
    assert all(call in recorder.calls for call in CLOSE_EARLIER)


def test_third_merge_that_merged_closes_the_earlier_pull_request(tmp_path: Path) -> None:
    """R-5.11, D255: the look after the last try also closes what the merged file supersedes."""
    recorder = Recorder(
        tmp_path,
        mains=(None, None, None, FILED),
        listings=([EARLIER],),
        failing={("gh", "pr", "merge"): [1, 1, 1]},
    )

    code = _handle(recorder, LINK)

    assert code == 0
    assert all(call in recorder.calls for call in CLOSE_EARLIER)


def test_stale_issue_leaves_the_issuers_other_pull_requests_open(tmp_path: Path) -> None:
    """R-5.11, D255: an issue that is not later than the file closes itself and nothing else."""
    recorder = Recorder(tmp_path, mains=(NEWER,), listings=([EARLIER],))

    code = _handle(recorder, LINK)

    assert code == 0
    assert _issue_comments(recorder) == [learned_link_pr.COMMENT_NOT_LATER]
    assert _is_closed(recorder)
    assert not any(call in recorder.calls for call in CLOSE_EARLIER)


def test_file_on_main_that_is_not_utf8_is_left_to_the_owner(tmp_path: Path) -> None:
    """R-5.11, D255: a file that is not text does not validate: ``in_doubt``, and the run does not crash."""
    recorder = Recorder(tmp_path, mains=(b"\xff\xfe{",))

    code = _handle(recorder, LINK)

    assert code == 0
    assert _is_labelled(recorder)
    assert _issue_comments(recorder) == [learned_link_pr.COMMENT_FILE_INVALID.format(ruc=RUC)]
    assert not _starting(recorder.calls, "gh", "pr", "merge")


def test_file_on_main_with_other_line_ends_is_not_read_as_unchanged(tmp_path: Path) -> None:
    """R-5.11, D255: the file is compared as it is written, so the same link with CRLF line ends is not it."""
    recorder = Recorder(tmp_path, mains=(FILED.replace("\n", "\r\n"),))

    code = _handle(recorder, LINK)

    assert code == 0
    assert _issue_comments(recorder) == [learned_link_pr.COMMENT_NOT_LATER]
    assert not _starting(recorder.calls, "git", "push")


def test_fetch_that_always_fails_says_the_change_was_not_filed(tmp_path: Path) -> None:
    """R-5.11, D255: three tries, nothing pushed, and the issue is told to re-run the job."""
    recorder = Recorder(tmp_path, failing={("git", "fetch"): [1, 1, 1, 1]})

    code = _handle(recorder, LINK)

    assert code == 1
    assert _files_nothing(recorder.calls)
    assert recorder.slept == [RETRY_WAIT_S] * 3
    assert _issue_comments(recorder) == [learned_link_run.COMMENT_RUN_FAILED]
    assert "The run failed before this change was filed" in learned_link_run.COMMENT_RUN_FAILED


def test_label_that_fails_three_times_does_not_say_the_merge_failed(tmp_path: Path) -> None:
    """R-5.11, D255: an ``in_doubt`` pull request is never told that nothing is in doubt."""
    recorder = Recorder(tmp_path, mains=(OLDER,), failing={("gh", "pr", "edit"): [1, 1, 1]})

    code = _handle(recorder, OTHER_LINK)

    assert code == 1
    assert ["gh", "pr", "comment", PULL, "--body", learned_link_run.COMMENT_RUN_FAILED] in recorder.calls
    assert _issue_comments(recorder) == [learned_link_run.COMMENT_RUN_FAILED]
    assert not _starting(recorder.calls, "gh", "pr", "merge")


def test_first_listing_that_fails_ends_the_try_before_the_push(tmp_path: Path) -> None:
    """R-5.11, D255: nothing is pushed when the runner cannot see what waits."""
    recorder = Recorder(tmp_path, failing={tuple(LISTING): [1]})

    code = _handle(recorder, LINK)

    first, second = _tries(recorder)
    assert _files_nothing(first)
    assert MERGE in second
    assert code == 0


@pytest.mark.parametrize(
    ("filed", "link"),
    [pytest.param(OLDER, OTHER_LINK, id="in_doubt"), pytest.param(None, LINK, id="merge")],
)
def test_second_listing_that_fails_ends_the_try_before_the_merge_and_the_label(
    tmp_path: Path, filed: str | None, link: dict[str, Any]
) -> None:
    """R-5.11, D255: nothing merges and nothing is left to the owner without the second look."""
    recorder = Recorder(tmp_path, mains=(filed,), failing={tuple(LISTING): [0, 1]})

    code = _handle(recorder, link)

    first = _tries(recorder)[0]
    assert not _starting(first, "gh", "pr", "merge")
    assert not _starting(first, "gh", "pr", "edit")
    assert code == 0


@pytest.mark.parametrize("failed", [("git", "push"), ("gh", "pr", "create"), ("git", "-c")])
def test_command_that_fails_before_the_merge_ends_the_try(tmp_path: Path, failed: tuple[str, ...]) -> None:
    """R-5.11, D255: a failed commit, push or pull request means no merge in that try."""
    recorder = Recorder(tmp_path, failing={failed: [1]})

    code = _handle(recorder, LINK)

    first, second = _tries(recorder)
    assert not _starting(first, "gh", "pr", "merge")
    assert MERGE in second
    assert code == 0


def test_push_that_fails_opens_no_pull_request_in_that_try(tmp_path: Path) -> None:
    """R-5.11, D255: no pull request for a branch that was not pushed."""
    recorder = Recorder(tmp_path, failing={("git", "push"): [1]})

    _handle(recorder, LINK)

    assert not _starting(_tries(recorder)[0], "gh", "pr", "create")


@pytest.mark.parametrize(
    ("body", "filed", "merges"),
    [
        pytest.param(_issue(LINK), None, True, id="merge"),
        pytest.param(_issue(LINK), FILED, False, id="unchanged"),
        pytest.param(_issue(LINK), NEWER, False, id="stale"),
        pytest.param(_issue(OTHER_LINK), OLDER, False, id="in_doubt"),
        pytest.param("no file here", None, False, id="invalid"),
    ],
)
def test_only_the_merge_verdict_merges(tmp_path: Path, body: str, filed: str | None, merges: bool) -> None:
    """R-5.11, D255: ``gh pr merge`` is among the commands for ``merge`` and for no other verdict."""
    recorder = Recorder(tmp_path, mains=(filed,))

    code = learned_link_run.handle(body, ISSUE, tmp_path, recorder, recorder.slept.append)

    assert code == 0
    assert bool(_starting(recorder.calls, "gh", "pr", "merge")) is merges


def test_issuer_pulls_reads_the_order_and_the_veto_and_leaves_the_own_one_out(tmp_path: Path) -> None:
    """R-5.11, D255: a pull request is ordered by its branch's digits and issue; the title tells a veto."""
    veto = _open(5, T2, 12, state="rejected")
    recorder = Recorder(tmp_path, listings=([EARLIER, veto, _open(9, T1, ISSUE), {"number": "x"}],))

    pulls = learned_link_run.issuer_pulls(recorder, RUC, BRANCH)

    assert pulls == [
        learned_link_run.Pull(3, EARLIER["headRefName"], 5, (_digits(T0), 5), False),
        learned_link_run.Pull(5, veto["headRefName"], 12, (_digits(T2), 12), True),
    ]


@pytest.mark.parametrize("printed", ["not json", '{"number": 3}', "[3]"])
def test_issuer_pulls_of_a_listing_that_is_not_a_list_of_entries_is_none(
    tmp_path: Path, printed: str
) -> None:
    """R-5.11, D255: an answer the runner cannot read counts as a listing that failed."""

    def run(args: list[str]) -> subprocess.CompletedProcess[str]:
        return subprocess.CompletedProcess(args, 0, printed, "")

    assert learned_link_run.issuer_pulls(run, RUC, BRANCH) is None


def test_main_with_an_issue_number_that_is_not_digits_runs_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """R-5.11, D255: the issue number reaches the commands only as 1 to 12 digits."""
    recorder = Recorder(tmp_path)
    monkeypatch.setattr(learned_link_run, "run_command", recorder)
    monkeypatch.setenv("ISSUE_NUMBER", "7; rm")
    monkeypatch.setenv("ISSUE_BODY", _issue(LINK))

    assert learned_link_run.main() == 2
    assert recorder.calls == []


def test_main_runs_the_issue_of_the_environment(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """R-5.11, D255: the body and the number come from the workflow's environment."""
    recorder = Recorder(tmp_path)
    monkeypatch.setattr(learned_link_run, "run_command", recorder)
    monkeypatch.setenv("ISSUE_NUMBER", "7")
    monkeypatch.setenv("ISSUE_BODY", "no file here")

    assert learned_link_run.main() == 0
    assert ["gh", "issue", "edit", "7", "--add-label", "invalid"] in recorder.calls


@pytest.fixture
def git_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Keep real ``git`` away from this machine's own configuration."""
    config = tmp_path / "gitconfig"
    config.write_text("", encoding="utf-8")
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(config))
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")


def _git(*args: str) -> str:
    """Run real ``git`` and return what it printed."""
    done = learned_link_run.run_command(["git", *args])
    assert done.returncode == 0, done.stderr
    return str(done.stdout).strip()


@pytest.fixture
def clone(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, git_env: None) -> Path:
    """Return a clone of the bare ``origin.git`` beside it, whose ``main`` has one commit, and enter it."""
    origin, seed, clone = tmp_path / "origin.git", tmp_path / "seed", tmp_path / "clone"
    _git("init", "--quiet", "--bare", "--initial-branch", "main", str(origin))
    _git("init", "--quiet", "--initial-branch", "main", str(seed))
    (seed / "README.md").write_text("ops\n", encoding="utf-8")
    _git("-C", str(seed), "add", "README.md")
    _git(
        "-C",
        str(seed),
        "-c",
        "user.name=seed",
        "-c",
        "user.email=seed@example.invalid",
        "commit",
        "-qm",
        "seed",
    )
    _git("-C", str(seed), "push", "--quiet", str(origin), "main")
    _git("clone", "--quiet", str(origin), str(clone))
    monkeypatch.chdir(clone)
    return clone


def test_run_command_says_a_failed_command_on_stderr(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, git_env: None, capsys: pytest.CaptureFixture[str]
) -> None:
    """R-5.11, D255: the log holds a failed command's first three words, its exit code and its own message."""
    _git("init", "--quiet", str(tmp_path))
    monkeypatch.chdir(tmp_path)

    done = learned_link_run.run_command(["git", "rev-parse", "--verify", "no-such-ref"])

    logged = capsys.readouterr().err
    assert done.returncode != 0
    assert logged.startswith(f"git rev-parse --verify: exit {done.returncode}: fatal:")
    assert "no-such-ref" not in logged
    assert logged.count("\n") == 1


def test_run_command_says_nothing_of_a_command_that_works(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, git_env: None, capsys: pytest.CaptureFixture[str]
) -> None:
    """R-5.11, D255: the run's log holds only the commands that failed."""
    _git("init", "--quiet", str(tmp_path))
    monkeypatch.chdir(tmp_path)

    done = learned_link_run.run_command(["git", "rev-parse", "--git-dir"])

    assert (done.returncode, done.stdout.strip()) == (0, ".git")
    assert capsys.readouterr().err == ""


def test_real_git_pushes_one_commit_with_only_the_issuers_file(clone: Path) -> None:
    """R-5.11, D255: the branch holds one commit over ``main``, by the Actions bot, adding only the file."""
    origin = str(clone.parent / "origin.git")
    recorder = Recorder(clone, git=learned_link_run.run_command)

    code = _handle(recorder, LINK)

    assert code == 0
    assert _git("-C", origin, "ls-tree", "--name-only", "main") == "README.md"
    assert _git("-C", origin, "rev-list", "--count", f"main..{BRANCH}") == "1"
    assert _git("-C", origin, "log", "-1", "--format=%an <%ae>", BRANCH) == f"{AUTHOR} <{EMAIL}>"
    assert _git("-C", origin, "diff", "--name-only", "main", BRANCH) == FILE
    assert _git("-C", origin, "show", f"{BRANCH}:{FILE}") == FILED.strip()
    pushed = _git("-C", origin, "rev-parse", BRANCH)
    assert _starting(recorder.calls, "gh", "pr", "merge")[0][-1] == pushed


@pytest.mark.parametrize("failed", [("git", "add"), ("git", "-c")])
def test_real_git_try_that_fails_after_the_write_leaves_nothing_behind(
    clone: Path, failed: tuple[str, ...]
) -> None:
    """R-5.11, D255: the file a failed try wrote, staged or not, is not read as filed by the next try."""
    origin = str(clone.parent / "origin.git")
    recorder = Recorder(clone, git=learned_link_run.run_command, failing={failed: [1]})

    code = _handle(recorder, LINK)

    assert code == 0
    assert _issue_comments(recorder) == [learned_link_pr.COMMENT_NEW]
    assert len(_starting(recorder.calls, "git", "push")) == 1
    assert len(_starting(recorder.calls, "gh", "pr", "merge")) == 1
    assert _git("-C", origin, "rev-list", "--count", f"main..{BRANCH}") == "1"
