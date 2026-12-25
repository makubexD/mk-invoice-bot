"""Carry out what an issue that carries a learned link decides, with ``git`` and ``gh`` (D255, R-5.11).

It runs in the ops repo, from that repo's folder, with the standard library
only. ``learned_link_pr`` decides; this module's one job is to run the verdict:
one branch and one pull request per issue, merged by itself only for ``merge``.
Every command is an argument list, never a shell. What happened is in the
comments it leaves; the run's log holds only the commands that failed and what
they printed, which can name a branch and with it the issuer's RUC.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import learned_link_pr
from learned_link_pr import Decision

MERGE_TRIES = 3
RETRY_WAIT_S = 10
OWNER_LABEL = "needs-owner"
INVALID_LABEL = "invalid"
#: A runner has no git identity, so every commit passes both.
GIT_AUTHOR = ("github-actions[bot]", "41898282+github-actions[bot]@users.noreply.github.com")
FILES_DIR = "learned_links"

COMMENT_VETO_WAITS = "Nothing was written: a veto of this issuer waits in a pull request."
COMMENT_LATER_WAITS = "Nothing was written: a later change of this issuer waits in a pull request."
COMMENT_MERGE_FAILED = (
    "Nothing is in doubt: the merge failed. Re-run the job, or merge this pull request. Do not close it."
)
COMMENT_RUN_FAILED = "The run failed before this change was filed. Re-run the job."

#: Runs one command: never a shell, output captured, no exception on a non-zero exit.
Run = Callable[[list[str]], subprocess.CompletedProcess[str]]

_, _REJECTED = learned_link_pr.STATES
#: The number of an issue or of a pull request.
_NUMBER_DIGITS = "[0-9]{1,12}"
_NUMBER = re.compile(_NUMBER_DIGITS)
_COMMIT = re.compile(r"[0-9a-f]{40}([0-9a-f]{24})?")


class CommandFailed(Exception):
    """A command the try needs exited non-zero, or answered what it cannot: the try is over."""


@dataclass(frozen=True)
class Pull:
    """An open pull request of one issuer's learned link.

    ``order`` is the change it carries: the digits of its ``changed_at``, then
    its issue. ``veto`` is whether it files the owner's veto.
    """

    number: int
    branch: str
    issue: int
    order: tuple[str, int]
    veto: bool


@dataclass(frozen=True)
class Job:
    """One issue's run.

    ``carried`` is the decision with no file: its RUC, state, time and text
    are the body's own, so they hold whatever the issuer's file says.
    """

    body: str
    carried: Decision
    issue: int
    repo: Path
    run: Run
    sleep: Callable[[float], None]

    @property
    def veto(self) -> bool:
        """Whether the issue files the owner's veto."""
        return self.carried.state == _REJECTED

    @property
    def branch(self) -> str:
        """The branch of this issue's pull request."""
        return branch_of(self.carried, self.issue)

    @property
    def order(self) -> tuple[str, int]:
        """The change this issue carries, as a ``Pull`` orders its own."""
        return _digits(str(self.carried.changed_at)), self.issue

    @property
    def title(self) -> str:
        """The title of the commit and of the pull request."""
        return f"learned link {self.carried.ruc}: {self.carried.state}"

    @property
    def file(self) -> str:
        """The issuer's file, from the repo folder."""
        return f"{FILES_DIR}/{self.carried.ruc}.json"


@dataclass(frozen=True)
class Filed:
    """This issue's pull request once its file is pushed.

    ``commit`` is the pushed commit, the only one a merge accepts.
    ``over_open`` is whether the push went over a pull request already open.
    """

    number: int
    commit: str
    over_open: bool


def run_command(args: list[str]) -> subprocess.CompletedProcess[str]:
    """Run ``args`` in the current folder and say on stderr, in one line, when it exits non-zero.

    The line holds the command's first three words, never a later argument:
    those can be text of the issue.
    """
    done = subprocess.run(  # noqa: S603 - argument lists of fixed words and checked digits, never a shell
        args, capture_output=True, encoding="utf-8", errors="replace", check=False
    )
    if done.returncode != 0:
        said = " ".join(done.stderr.split())
        sys.stderr.write(f"{' '.join(args[:3])}: exit {done.returncode}: {said}\n")
    return done


def branch_of(decision: Decision, issue: int) -> str:
    """Return the branch of the pull request that files ``decision`` for ``issue``."""
    return f"learned-link/{decision.ruc}/{_digits(str(decision.changed_at))}-{issue}"


def issuer_pulls(run: Run, ruc: str, own: str) -> list[Pull] | None:
    """Return the issuer's open pull requests but the one of branch ``own``, None when the listing fails."""
    done = run(
        ["gh", "pr", "list", "--state", "open", "--limit", "200", "--json", "number,headRefName,title"]
    )
    if done.returncode != 0:
        return None
    try:
        entries = _listed(done.stdout)
    except CommandFailed:
        return None
    branch = re.compile(rf"learned-link/{re.escape(ruc)}/([0-9]{{20}})-({_NUMBER_DIGITS})")
    pulls = []
    for entry in entries:
        number, name = entry.get("number"), entry.get("headRefName")
        found = branch.fullmatch(name) if type(name) is str else None
        if found is None or name == own or type(number) is not int:
            continue
        veto = entry.get("title") == f"learned link {ruc}: {_REJECTED}"
        pulls.append(Pull(number, name, int(found[2]), (found[1], int(found[2])), veto))
    return pulls


def handle(body: str, issue: int, repo: Path, run: Run, sleep: Callable[[float], None]) -> int:
    """Carry out the issue ``body`` in the clone ``repo`` and return the run's exit code.

    A try that a failed command ends is made again from a fresh ``main``, up
    to ``MERGE_TRIES`` times. 0 means the issue is settled or waits for the
    owner in a labelled pull request; 1 means the job is to be run again.
    """
    carried = learned_link_pr.decide(body, None)
    if carried.verdict == learned_link_pr.INVALID:
        # Known before any git: an invalid body names no issuer and no branch.
        commented = _attempted(run, "gh", "issue", "comment", str(issue), "--body", carried.comment)
        labelled = _attempted(run, "gh", "issue", "edit", str(issue), "--add-label", INVALID_LABEL)
        return 0 if commented and labelled else 1
    job = Job(body, carried, issue, repo, run, sleep)
    for _ in range(MERGE_TRIES):
        code = attempt(job)
        if code is not None:
            return code
        sleep(RETRY_WAIT_S)
    return give_up(job)


def attempt(job: Job) -> int | None:
    """Make one try and return the run's exit code, None when a command ended the try before a merge."""
    try:
        return _carry_out(job)
    except CommandFailed:
        return None


def settle(job: Job, comment: str, *, close_others: bool = False) -> int:
    """Close the issue with ``comment`` and file nothing.

    ``close_others`` is for a file that is already on ``main``: an earlier
    try may have merged it and stopped before closing what it supersedes.
    """
    # There may be no pull request of this issue.
    _attempted(job.run, "gh", "pr", "close", job.branch, "--delete-branch")
    if close_others:
        _close_superseded(job, _other_pulls(job))
    _must(job, "gh", "issue", "comment", str(job.issue), "--body", comment)
    _must(job, "gh", "issue", "close", str(job.issue))
    return 0


def close_pull(job: Job, pull: Pull) -> None:
    """Close a pull request this issue supersedes, and its issue; another run may have closed them."""
    note = f"superseded by #{job.issue}"
    _attempted(job.run, "gh", "pr", "close", str(pull.number), "--delete-branch", "--comment", note)
    _attempted(job.run, "gh", "issue", "close", str(pull.issue), "--comment", note)


def give_up(job: Job) -> int:
    """Leave word after the last failed try and return the run's exit code.

    The last merge can exit non-zero although it merged, so ``main`` is read
    once more: a file that is there settles the issue.
    """
    try:
        decision = _decide_on_main(job)[0]
    except CommandFailed:
        decision = None
    if decision is not None and decision.verdict == learned_link_pr.UNCHANGED:
        try:
            return settle(job, decision.comment, close_others=True)
        except CommandFailed:
            # The file is on main and only the closing failed: a re-run does it.
            return 1
    try:
        number = _own_pull(job)
    except CommandFailed:
        number = None
    merge_failed = number is not None and decision is not None and decision.verdict == learned_link_pr.MERGE
    comment = COMMENT_MERGE_FAILED if merge_failed else COMMENT_RUN_FAILED
    if number is not None:
        _attempted(job.run, "gh", "pr", "edit", str(number), "--add-label", OWNER_LABEL)
        _attempted(job.run, "gh", "pr", "comment", str(number), "--body", comment)
    _attempted(job.run, "gh", "issue", "comment", str(job.issue), "--body", comment)
    return 1


def main() -> int:
    """Run the issue of ``ISSUE_BODY`` and ``ISSUE_NUMBER`` in the current folder."""
    number = os.environ.get("ISSUE_NUMBER", "")
    if _NUMBER.fullmatch(number) is None:
        sys.stderr.write("ISSUE_NUMBER is not an issue number\n")
        return 2
    return handle(os.environ.get("ISSUE_BODY", ""), int(number), Path.cwd(), run_command, time.sleep)


def _carry_out(job: Job) -> int:
    """Make one try; a command that fails before a merge raises ``CommandFailed``."""
    decision, main_commit = _decide_on_main(job)
    if decision.verdict in (learned_link_pr.UNCHANGED, learned_link_pr.STALE):
        return settle(job, decision.comment, close_others=decision.verdict == learned_link_pr.UNCHANGED)
    if job.veto:
        # The owner's veto merges whatever waits, and closes it afterwards.
        return _merge(job, decision, _file(job))
    waits = _waits_comment(job, _other_pulls(job))
    if waits is not None:
        return settle(job, waits)
    filed = _file(job)
    # Two runs at once can both find nothing waiting, so look again once the pull request exists.
    others = _other_pulls(job)
    waits = _waits_comment(job, others)
    if waits is not None:
        return settle(job, waits)
    if decision.verdict == learned_link_pr.IN_DOUBT:
        return _leave_open(job, decision, filed, main_commit, others)
    return _merge(job, decision, filed)


def _decide_on_main(job: Job) -> tuple[Decision, str]:
    """Put this issue's branch on a fresh ``main``; return the decision over its file, and that commit."""
    _must(job, "git", "fetch", "origin", "main")
    main_commit = _commit(job, "origin/main")
    _must(job, "git", "checkout", "--force", "--no-track", "-B", job.branch, "origin/main")
    # A try that failed between the write and the commit leaves its file, which would read as unchanged.
    _must(job, "git", "clean", "-fdq", "--", FILES_DIR)
    return learned_link_pr.decide(job.body, _filed_text(job)), main_commit


def _filed_text(job: Job) -> str | None:
    """Return the issuer's file as ``main`` has it, None when there is none."""
    path = job.repo / job.file
    if not path.is_file():
        return None
    # As it is written (no newline translation), and no more than tells a file over the limit:
    # that one, like one that is not UTF-8, is a file that does not validate.
    with path.open(encoding="utf-8", errors="replace", newline="") as file:
        return file.read(learned_link_pr.MAX_FILE_CHARS + 1)


def _file(job: Job) -> Filed:
    """Write, commit and push the file, and return this issue's pull request, opened when there is none."""
    path = job.repo / job.file
    try:
        path.parent.mkdir(exist_ok=True)
        path.write_text(str(job.carried.text), encoding="utf-8", newline="\n")
    except OSError as err:
        raise CommandFailed from err
    name, email = GIT_AUTHOR
    _must(job, "git", "add", job.file)
    _must(job, "git", "-c", f"user.name={name}", "-c", f"user.email={email}", "commit", "-m", job.title)
    _must(job, "git", "push", "--force", "origin", f"HEAD:refs/heads/{job.branch}")
    commit = _commit(job, "HEAD")
    number = _own_pull(job)
    if number is not None:
        return Filed(number, commit, over_open=True)
    # ``--head`` keeps gh from reading the head off the local branch, which was cut from main.
    closes = f"Closes #{job.issue}"
    created = [
        "gh",
        "pr",
        "create",
        "--base",
        "main",
        "--head",
        job.branch,
        "--title",
        job.title,
        "--body",
        closes,
    ]
    printed = _must(job, *created)
    last = printed.rsplit("/", 1)[-1]
    if _NUMBER.fullmatch(last) is None:
        raise CommandFailed
    return Filed(int(last), commit, over_open=False)


def _leave_open(job: Job, decision: Decision, filed: Filed, main_commit: str, others: list[Pull]) -> int:
    """Leave the pull request to the owner, unless the issuer's file changed since the decision."""
    _must(job, "git", "fetch", "origin", "main")
    _must(job, "git", "diff", "--quiet", main_commit, "origin/main", "--", job.file)
    # Every later command names the pull request by number, never by branch.
    number = str(filed.number)
    _must(job, "gh", "pr", "edit", number, "--add-label", OWNER_LABEL)
    _must(job, "gh", "pr", "comment", number, "--body", decision.comment)
    _must(job, "gh", "issue", "comment", str(job.issue), "--body", decision.comment)
    _close_superseded(job, others)
    return 0


def _merge(job: Job, decision: Decision, filed: Filed) -> int:
    """Merge the pull request of exactly the pushed commit, then close what the merge settles."""
    if filed.over_open:
        # GitHub may not have moved the pull request's head yet, and the merge would refuse the new commit.
        job.sleep(RETRY_WAIT_S)
    merged = ["gh", "pr", "merge", str(filed.number), "--squash", "--delete-branch"]
    _must(job, *merged, "--match-head-commit", filed.commit)
    # After a merge no new try starts: each of these is attempted once, and a re-run
    # of the job decides unchanged and settles whatever failed.
    commented = _attempted(job.run, "gh", "issue", "comment", str(job.issue), "--body", decision.comment)
    closed = _attempted(job.run, "gh", "issue", "close", str(job.issue))
    others = issuer_pulls(job.run, str(job.carried.ruc), job.branch)
    if others is not None:
        _close_superseded(job, others)
    return 0 if commented and closed and others is not None else 1


def _other_pulls(job: Job) -> list[Pull]:
    """Return the issuer's other open pull requests; a listing that fails ends the try."""
    pulls = issuer_pulls(job.run, str(job.carried.ruc), job.branch)
    if pulls is None:
        raise CommandFailed
    return pulls


def _waits_comment(job: Job, others: list[Pull]) -> str | None:
    """Return why a link that is not a veto files nothing while ``others`` wait, None when it can."""
    if any(pull.veto for pull in others):
        return COMMENT_VETO_WAITS
    if any(pull.order > job.order for pull in others):
        return COMMENT_LATER_WAITS
    return None


def _close_superseded(job: Job, others: list[Pull]) -> None:
    """Close the issuer's earlier pull requests, for a veto every one.

    A run that is not a veto never closes a veto's: the veto is the owner's
    own answer, and its time can be the earlier one.
    """
    for pull in others:
        if job.veto or (not pull.veto and pull.order < job.order):
            close_pull(job, pull)


def _own_pull(job: Job) -> int | None:
    """Return the number of this issue's open pull request, None when there is none."""
    printed = _must(job, "gh", "pr", "list", "--state", "open", "--head", job.branch, "--json", "number")
    numbers = [entry.get("number") for entry in _listed(printed)]
    if not numbers:
        return None
    if type(numbers[0]) is not int:
        raise CommandFailed
    return numbers[0]


def _listed(printed: str) -> list[dict[str, Any]]:
    """Return the entries a ``gh`` listing printed as JSON."""
    try:
        entries = json.loads(printed)
    except ValueError as err:
        raise CommandFailed from err
    if type(entries) is not list or any(type(entry) is not dict for entry in entries):
        raise CommandFailed
    return entries


def _commit(job: Job, ref: str) -> str:
    """Return the commit ``ref`` names."""
    printed = _must(job, "git", "rev-parse", ref)
    if _COMMIT.fullmatch(printed) is None:
        raise CommandFailed
    return printed


def _must(job: Job, *args: str) -> str:
    """Run a command the try needs and return what it printed."""
    done = job.run(list(args))
    if done.returncode != 0:
        raise CommandFailed
    return done.stdout.strip()


def _attempted(run: Run, *args: str) -> bool:
    """Run a command whose failure does not end the try, and say whether it worked."""
    return run(list(args)).returncode == 0


def _digits(changed_at: str) -> str:
    """Return the 20 digits of a time in the file's one UTC form, which order as the times do."""
    return re.sub(r"[^0-9]", "", changed_at)


if __name__ == "__main__":
    sys.exit(main())
