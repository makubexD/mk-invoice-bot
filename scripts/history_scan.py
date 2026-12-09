"""Scan a repository's whole history for secrets before it goes private (E9).

Prints, for each hit, the commit, the path and the *name* of the pattern, never the matched text. Exit 1 when
anything matched, 0 when clean. A reviewed false positive is passed as ``--allow <sha-prefix>:<path>``.
"""

from __future__ import annotations

import argparse
import os
import re
import subprocess
import sys
from collections.abc import Iterator, Sequence
from dataclasses import dataclass
from pathlib import Path

PATTERNS: dict[str, re.Pattern[str]] = {
    "age secret key": re.compile(r"AGE-SECRET-KEY-1[0-9A-Z]{20,}"),
    "private key block": re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY(?: BLOCK)?-----"),
    "github token": re.compile(r"(?:gh[pousr]_[A-Za-z0-9]{20,}|github_pat_[A-Za-z0-9_]{20,})"),
    "telegram bot token": re.compile(r"(?<![0-9])\d{8,10}:[A-Za-z0-9_-]{35}(?![A-Za-z0-9_-])"),
    "slack token": re.compile(r"xox[abprs]-[A-Za-z0-9-]{10,}"),
    "aws access key id": re.compile(r"(?<![A-Z0-9])(?:AKIA|ASIA)[0-9A-Z]{16}(?![A-Z0-9])"),
    "google api key": re.compile(r"AIza[0-9A-Za-z_-]{35}(?![A-Za-z0-9_-])"),
    "google oauth secret": re.compile(r"GOCSPX-[A-Za-z0-9_-]{20,}"),
    "google refresh token": re.compile(r"(?<![A-Za-z0-9])1//0[A-Za-z0-9_-]{40,}"),
    "meta access token": re.compile(r"(?<![A-Za-z0-9])EAA[A-Za-z0-9]{40,}"),
    "llm api key": re.compile(r"sk-(?:ant-|proj-)?[A-Za-z0-9_-]{32,}"),
    "microsoft refresh token": re.compile(
        r"(?<![A-Za-z0-9])M\.[A-Z]\d{3}_[A-Z0-9]{2,5}\.[0-9.]*U\.[A-Za-z0-9!*$_-]{40,}"
    ),
    "bearer value": re.compile(
        r"Authorization[\"']?\s*[:=]\s*[\"']?Bearer\s+[A-Za-z0-9._~+/=-]{30,}", re.IGNORECASE
    ),
}
MIN_ALLOW_SHA = 7
#: A hook's own repository must not decide which history is scanned.
_GIT_LOCATION_VARIABLES = frozenset({"GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE"})
_COMMIT = re.compile(r"^commit ([0-9a-f]{40})$")
_FILE = re.compile(r'^\+\+\+ "?b/(.+?)"?\t?$')
_DIFF = re.compile(r"^diff --git ")
_UNKNOWN_PATH = "?"


@dataclass(frozen=True)
class Hit:
    """One pattern matched in one file of one commit."""

    commit: str
    path: str
    pattern: str


def scan_lines(lines: Iterator[str]) -> Iterator[Hit]:
    """Yield each distinct (commit, path, pattern) found on the added lines of ``git log -p`` output.

    A diff's header ends at its first ``@@`` line, so an added line that itself starts with ``++`` is content,
    and a path git could not give plainly is reported as ``?`` rather than skipped.
    """
    commit, path, in_header = "", _UNKNOWN_PATH, False
    seen: set[Hit] = set()
    for line in lines:
        line = line.rstrip("\n")
        if match := _COMMIT.match(line):
            commit, path, in_header = match.group(1), _UNKNOWN_PATH, False
        elif _DIFF.match(line):
            path, in_header = _UNKNOWN_PATH, True
        elif in_header:
            if match := _FILE.match(line):
                path = match.group(1)
            elif line.startswith("@@"):
                in_header = False
        elif line.startswith("+"):
            for name, pattern in PATTERNS.items():
                hit = Hit(commit, path, name)
                if hit not in seen and pattern.search(line):
                    seen.add(hit)
                    yield hit


class ScanError(RuntimeError):
    """The history could not be read in full, so "no hits" would mean nothing."""


_GIT_LOG = (
    "-c", "core.quotePath=false",
    "log", "-p", "--all", "--no-color", "--no-ext-diff", "--no-textconv", "--text", "--root",
    "--diff-merges=first-parent",
    "--src-prefix=a/", "--dst-prefix=b/", "--format=commit %H",
)  # fmt: skip


def _git(repo: Path, *args: str) -> subprocess.Popen[str]:
    return subprocess.Popen(  # noqa: S603  # nosec B603  # argument list, never a shell
        ["git", "-C", str(repo), *args],  # noqa: S607  # git from PATH
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        text=True,
        errors="replace",
        env={key: value for key, value in os.environ.items() if key not in _GIT_LOCATION_VARIABLES},
    )


def scan_repository(repo: Path) -> Iterator[Hit]:
    """Stream the whole history of ``repo`` through :func:`scan_lines`; :class:`ScanError` if git fails."""
    with _git(repo, "rev-parse", "--is-shallow-repository") as probe:
        shallow = (probe.communicate()[0] or "").strip()
        if probe.returncode != 0:
            raise ScanError(f"{repo} is not a git repository")
    if shallow == "true":
        raise ScanError(f"{repo} is a shallow clone: fetch the full history first")
    with _git(repo, *_GIT_LOG) as process:
        if process.stdout is None:
            raise ScanError("git log gave no output pipe")
        yield from scan_lines(iter(process.stdout))
        process.wait()
        if process.returncode != 0:
            raise ScanError(f"git log failed with exit status {process.returncode}")


def _allowed(hit: Hit, allow: Sequence[str]) -> bool:
    return any(
        hit.commit.startswith(sha) and hit.path == path for sha, _, path in (a.partition(":") for a in allow)
    )


def _check_allow(allow: Sequence[str]) -> None:
    for entry in allow:
        sha, sep, path = entry.partition(":")
        if not sep or not path or len(sha) < MIN_ALLOW_SHA or not re.fullmatch(r"[0-9a-f]+", sha):
            raise SystemExit(
                f"--allow {entry!r}: expected <at least {MIN_ALLOW_SHA} hex sha characters>:<path>"
            )


def main(argv: Sequence[str] | None = None) -> int:
    """Run the scan: exit 1 on a hit that is not allowed, 2 when the history could not be read in full."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repo", type=Path, default=Path())
    parser.add_argument("--allow", action="append", default=[], metavar="SHA:PATH")
    args = parser.parse_args(argv)
    _check_allow(args.allow)
    try:
        found = list(scan_repository(args.repo))
    except ScanError as err:
        print(f"scan failed: {err}", file=sys.stderr)
        return 2
    hits = [hit for hit in found if not _allowed(hit, args.allow)]
    for hit in hits:
        print(f"{hit.commit[:12]} {hit.path} {hit.pattern}")
    print(f"{len(hits)} hit(s)", file=sys.stderr)
    return 1 if hits else 0


if __name__ == "__main__":
    raise SystemExit(main())
