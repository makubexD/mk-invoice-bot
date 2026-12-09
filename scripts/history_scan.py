"""Scan a repository's whole history for secrets before it goes private (E9).

Prints, for each hit, the commit, the path and the *name* of the pattern, never the matched text. Exit 1 when
anything matched, 0 when clean. A reviewed false positive is passed as ``--allow <sha-prefix>:<path>``.
"""

from __future__ import annotations

import argparse
import re
import subprocess
import sys
from collections.abc import Iterator, Sequence
from dataclasses import dataclass
from pathlib import Path

PATTERNS: dict[str, re.Pattern[str]] = {
    "age secret key": re.compile(r"AGE-SECRET-KEY-1[0-9A-Z]{20,}"),
    "private key block": re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----"),
    "github token": re.compile(r"\b(?:gh[pousr]_[A-Za-z0-9]{20,}|github_pat_[A-Za-z0-9_]{20,})"),
    "telegram bot token": re.compile(r"\b\d{8,10}:[A-Za-z0-9_-]{35}\b"),
    "slack token": re.compile(r"\bxox[abprs]-[A-Za-z0-9-]{10,}"),
    "aws access key id": re.compile(r"\b(?:AKIA|ASIA)[0-9A-Z]{16}\b"),
    "google api key": re.compile(r"\bAIza[0-9A-Za-z_-]{35}\b"),
    "bearer value": re.compile(r"Authorization:\s*Bearer\s+[A-Za-z0-9._~+/=-]{30,}", re.IGNORECASE),
}
_COMMIT = re.compile(r"^commit ([0-9a-f]{40})$")
_FILE = re.compile(r"^\+\+\+ b/(.+)$")


@dataclass(frozen=True)
class Hit:
    """One pattern matched in one file of one commit."""

    commit: str
    path: str
    pattern: str


def scan_lines(lines: Iterator[str]) -> Iterator[Hit]:
    """Yield each distinct (commit, path, pattern) found on the added lines of a ``git log -p`` stream."""
    commit = path = ""
    seen: set[Hit] = set()
    for line in lines:
        line = line.rstrip("\n")
        if match := _COMMIT.match(line):
            commit, path = match.group(1), ""
        elif match := _FILE.match(line):
            path = match.group(1)
        elif line.startswith("+") and not line.startswith("+++") and path:
            for name, pattern in PATTERNS.items():
                hit = Hit(commit, path, name)
                if hit not in seen and pattern.search(line):
                    seen.add(hit)
                    yield hit


def scan_repository(repo: Path) -> Iterator[Hit]:
    """Stream ``git log -p --all`` of ``repo`` through :func:`scan_lines`."""
    with subprocess.Popen(  # noqa: S603  # nosec B603  # argument list, never a shell
        ["git", "-C", str(repo), "log", "-p", "--all", "--no-color", "--no-ext-diff", "--format=commit %H"],  # noqa: S607  # git from PATH
        stdout=subprocess.PIPE,
        text=True,
        errors="replace",
    ) as process:
        if process.stdout is None:
            raise RuntimeError("git log gave no output pipe")
        yield from scan_lines(iter(process.stdout))


def _allowed(hit: Hit, allow: Sequence[str]) -> bool:
    return any(
        hit.commit.startswith(sha) and hit.path == path for sha, _, path in (a.partition(":") for a in allow)
    )


def main(argv: Sequence[str] | None = None) -> int:
    """Run the scan; the exit code is 1 when a hit is not allowed."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repo", type=Path, default=Path())
    parser.add_argument("--allow", action="append", default=[], metavar="SHA:PATH")
    args = parser.parse_args(argv)
    hits = [hit for hit in scan_repository(args.repo) if not _allowed(hit, args.allow)]
    for hit in hits:
        print(f"{hit.commit[:12]} {hit.path} {hit.pattern}")
    print(f"{len(hits)} hit(s)", file=sys.stderr)
    return 1 if hits else 0


if __name__ == "__main__":
    raise SystemExit(main())
