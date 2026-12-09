"""S12.5 drift tests for the operator manual in ``docs/manual/``: index, links, anchors, named commands."""

from __future__ import annotations

import argparse
import re
import shutil
import subprocess
from pathlib import Path

import pytest

from invoicebot.cli import _parser
from invoicebot.kernel.guides import GUIDES, Guide

ROOT = Path(__file__).resolve().parents[2]
MANUAL = ROOT / "docs" / "manual"
PAGES = sorted(MANUAL.glob("*.md"))
_LINK = re.compile(r"\]\(([^)\s]+)\)")
_SCHEME = re.compile(r"^[a-zA-Z][a-zA-Z0-9+.-]*:")
_FENCE = re.compile(r"^```(\w*)\n(.*?)^```", re.MULTILINE | re.DOTALL)
_PATH = re.compile(r"(?<![\w/.-])((?:scripts|deploy|config|specs)/[\w./-]*[\w-])")
_PLACEHOLDER = re.compile(r"<[^<>\n]+>")
_COMMAND = re.compile(r"(?<!-U )\binvoicebot ([a-z][a-z0-9-]*)")


def _slug(heading: str) -> str:
    """Return GitHub's anchor for a heading line."""
    text = re.sub(r"[^\w\- ]", "", heading.lstrip("#").strip().lower())
    return text.replace(" ", "-")


def _anchors(path: Path) -> set[str]:
    """Return the anchors of every heading in ``path`` outside code fences."""
    text = _FENCE.sub("", path.read_text(encoding="utf-8"))
    return {_slug(line) for line in text.splitlines() if line.startswith("#")}


def _subcommands() -> set[str]:
    """Return the subcommand names of the ``invoicebot`` parser."""
    for action in _parser()._actions:
        if isinstance(action, argparse._SubParsersAction):
            return set(action.choices)
    raise AssertionError("invoicebot has no subcommands")


def _ids(paths: list[Path]) -> list[str]:
    return [path.name for path in paths]


def test_the_manual_has_pages() -> None:
    """S12.5 the manual folder holds the index and its topic pages."""
    assert MANUAL / "README.md" in PAGES
    assert len(PAGES) > 5


def test_index_lists_every_page_and_nothing_else() -> None:
    """S12.5 the index links each page, and each link points at a page."""
    index = (MANUAL / "README.md").read_text(encoding="utf-8")
    linked = {t for t in _LINK.findall(index) if t.endswith(".md") and "/" not in t}
    pages = {path.name for path in PAGES} - {"README.md"}

    assert pages - linked == set(), "pages missing from the index"
    assert linked - pages == set(), "index links to pages that do not exist"


@pytest.mark.parametrize("path", PAGES, ids=_ids(PAGES))
def test_links_and_anchors_resolve(path: Path) -> None:
    """S12.5 every relative link and anchor in a manual page points at something that exists."""
    broken = []
    for target in _LINK.findall(path.read_text(encoding="utf-8")):
        if _SCHEME.match(target):
            continue
        file_part, _, anchor = target.partition("#")
        dest = (path.parent / file_part).resolve() if file_part else path
        gone = not dest.exists()
        if gone or (anchor and dest.suffix == ".md" and anchor not in _anchors(dest)):
            broken.append(target)
    assert not broken, f"{path.name}: broken links {broken}"


@pytest.mark.parametrize("path", PAGES, ids=_ids(PAGES))
def test_named_scripts_and_commands_exist(path: Path) -> None:
    """S12.5 a page names only scripts, deploy files and ``invoicebot`` commands that exist."""
    text = path.read_text(encoding="utf-8")
    code = "\n".join(
        [body for _, body in _FENCE.findall(text)] + re.findall(r"`([^`\n]+)`", _FENCE.sub("", text))
    )
    missing = sorted({p for p in _PATH.findall(code) if not (ROOT / p).exists()})
    commands = _subcommands()
    unknown = sorted({c for c in _COMMAND.findall(code) if c not in commands})

    assert not missing, f"{path.name}: scripts or files that do not exist: {missing}"
    assert not unknown, f"{path.name}: invoicebot commands that do not exist: {unknown}"


BASH = shutil.which("bash") or "bash"


@pytest.mark.skipif(shutil.which("bash") is None, reason="needs bash")
@pytest.mark.parametrize("path", PAGES, ids=_ids(PAGES))
def test_shell_blocks_parse(path: Path) -> None:
    """S12.5 each ``sh`` block is valid shell, so it can be pasted as written."""
    bad = []
    for lang, body in _FENCE.findall(path.read_text(encoding="utf-8")):
        if lang not in {"sh", "bash"}:
            continue
        script = _PLACEHOLDER.sub("X", body)
        done = subprocess.run([BASH, "-n"], input=script, capture_output=True, text=True, check=False)  # noqa: S603 - fixed argv, docs text on stdin
        if done.returncode:
            bad.append(f"{body.splitlines()[0]!r}: {done.stderr.strip()}")
    assert not bad, f"{path.name}: shell blocks that do not parse: {bad}"


def test_every_runbook_section_appears_once() -> None:
    """S12.5 sections 1 to 24 of the old runbook each live on exactly one page."""
    numbers = []
    for path in (p for p in PAGES if p.name not in {"turn-on.md", "live-run.md", "handover.md"}):
        text = _FENCE.sub("", path.read_text(encoding="utf-8"))
        numbers += [m.group(1) for line in text.splitlines() if (m := re.match(r"## (\d+)\. ", line))]

    assert sorted(numbers, key=int) == [str(n) for n in range(1, 25)]


@pytest.mark.parametrize("path", PAGES, ids=_ids(PAGES))
def test_section_links_point_at_their_own_number(path: Path) -> None:
    """S12.5 a ``[§N](page#anchor)`` link opens section N, and a turn-on link opens turn-on."""
    bad = []
    for before, number, target in re.findall(
        r"(turn-on(?:\.md)? ?)?\[§(\d+)[a-z]?\]\(([^)]+)\)", path.read_text("utf-8")
    ):
        anchor = target.partition("#")[2]
        wrong_page = before and not (target.startswith("turn-on.md") or path.name == "turn-on.md")
        if wrong_page or not anchor.startswith(number):
            bad.append(target)
    assert not bad, f"{path.name}: section links that open the wrong place: {bad}"


@pytest.mark.parametrize("guide", GUIDES, ids=[guide.command for guide in GUIDES])
def test_every_how_to_card_is_in_the_manual(guide: Guide) -> None:
    """R-K41 the index and the module page name each card's command; the module page lists its text ids."""
    command = f"/{guide.command}"
    modules = (MANUAL / "erp-modules.md").read_text(encoding="utf-8")
    index = (MANUAL / "README.md").read_text(encoding="utf-8")

    assert command in index
    assert command in modules
    assert guide.card in modules
    assert guide.menu in modules
