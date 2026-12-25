"""``invoicebot learned-links-load <dir>``: restore learned links from the ops repo's files (D255, R-5.11).

The database is the home of a learned link. After the nightly dump is restored,
each file fills the row the dump lacks and a file's veto is applied over any
row. Every other row that exists stays as it is, and is named when its file
says something else.
"""

from __future__ import annotations

import asyncio
import logging
from collections import Counter
from collections.abc import Callable, Mapping, Sequence
from enum import Enum
from pathlib import Path
from typing import Any

from psycopg import AsyncConnection

from invoicebot.fetchers.link_template import LinkTemplate
from invoicebot.github.learned_link_file import MAX_FILE_CHARS, changed_at_moment, parse_file
from invoicebot.store import learned_links
from invoicebot.store.db import create_pool
from invoicebot.store.learned_links import REJECTED, LearnedLinkRow

logger = logging.getLogger(__name__)

NO_FILES = "no learned link files in the folder"
#: The exit code of a folder with no file, and of one with an invalid file.
FAILED_EXIT = 1


class _Outcome(Enum):
    """What a file did to its issuer's row; the value is its line in the report."""

    LOADED = "loaded"
    ALREADY = "already there"
    VETOED = "vetoed from its file"
    #: The row was kept and its file says another state or another link.
    DIFFERS = "kept, not as in its file"


def read_link_files(folder: Path) -> tuple[list[LearnedLinkRow], list[str]]:
    """Return the row of every ``*.json`` in ``folder``, in name order, and the names of the invalid files.

    A file is invalid when it is a symlink or not a file, is over the size
    limit, is not UTF-8, breaks the file's rules, or is not named for its RUC.
    """
    rows: list[LearnedLinkRow] = []
    invalid: list[str] = []
    for path in sorted(folder.glob("*.json")):
        row = _row(path)
        if row is None:
            invalid.append(path.name)
        else:
            rows.append(row)
    return rows, invalid


def _row(path: Path) -> LearnedLinkRow | None:
    """Return the row that the file at ``path`` restores, None for an invalid file."""
    if path.is_symlink() or not path.is_file():
        return None
    # The size is checked before reading: a file here is untrusted.
    if path.stat().st_size > MAX_FILE_CHARS:
        return None
    try:
        text = path.read_bytes().decode("utf-8")
    except UnicodeDecodeError:
        return None
    link = parse_file(text)
    # The name is the issuer, so one issuer's file cannot stand for another's.
    if link is None or path.stem != link.ruc:
        return None
    return LearnedLinkRow(
        ruc_emisor=int(link.ruc),
        template=None if link.template is None else link.template.model_dump_json(),
        state=link.state,
        proofs=link.proofs,
        last_receipt=link.last_receipt,
        updated_at=changed_at_moment(link.changed_at),
    )


async def run_load(database_url: str, folder: Path, show: Callable[[str], None]) -> int:
    """Restore the rows of ``folder``'s files and report; return the exit code (D255).

    A missing row is inserted, a file's veto is applied over any row, and any
    other row is kept, named when its file differs. One transaction. Returns 1
    for a folder with no ``*.json`` and for any invalid file, else 0.

    Args:
        database_url: the database to restore into.
        folder: the ops repo's ``learned_links`` folder.
        show: where the lines for the person at the terminal go.
    """
    rows, invalid = await asyncio.to_thread(read_link_files, folder)
    if not rows and not invalid:
        show(NO_FILES)
        logger.warning("learned links load: no files in the folder")
        return FAILED_EXIT
    pool = create_pool(database_url)
    await pool.open(wait=True)
    try:
        async with pool.connection() as conn, conn.transaction():
            outcomes = {row.ruc_emisor: await _load(conn, row) for row in rows}
    finally:
        await pool.close()
    _report(outcomes, invalid, show)
    _log_outcome(outcomes, len(invalid))
    return FAILED_EXIT if invalid else 0


async def _load(conn: AsyncConnection[Any], row: LearnedLinkRow) -> _Outcome:
    """Restore one file's row and return what it did. The caller owns the transaction."""
    if await learned_links.restore(conn, row):
        return _Outcome.LOADED
    if row.state == REJECTED:
        # A veto is the owner's own answer: it is applied over any row. A vetoed
        # row's leftover template is not compared, the file of a veto has none.
        vetoed = await learned_links.reject(conn, row.ruc_emisor)
        return _Outcome.VETOED if vetoed else _Outcome.ALREADY
    kept = await learned_links.get(conn, row.ruc_emisor)
    if kept is not None and kept.state == row.state and _parsed(kept.template) == _parsed(row.template):
        return _Outcome.ALREADY
    return _Outcome.DIFFERS


def _parsed(template: str | None) -> LinkTemplate | None:
    """Return a template from its JSON text; the database rewrites that text, so two are compared parsed."""
    return None if template is None else LinkTemplate.model_validate_json(template)


def _log_outcome(outcomes: Mapping[int, _Outcome], invalid: int) -> None:
    """Log the run's counts for the journal: no issuer and no file name, only numbers."""
    counts = Counter(outcomes.values())
    level = logging.WARNING if invalid or counts[_Outcome.DIFFERS] else logging.INFO
    logger.log(
        level,
        "learned links load: loaded=%d already=%d vetoed=%d differs=%d invalid=%d",
        counts[_Outcome.LOADED],
        counts[_Outcome.ALREADY],
        counts[_Outcome.VETOED],
        counts[_Outcome.DIFFERS],
        invalid,
    )


def _report(outcomes: Mapping[int, _Outcome], invalid: Sequence[str], show: Callable[[str], None]) -> None:
    """Show the counts, the invalid files' names and the issuers whose row is not as in its file."""
    counts = Counter(outcomes.values())
    for outcome in (_Outcome.LOADED, _Outcome.ALREADY, _Outcome.VETOED):
        show(f"{outcome.value}: {counts[outcome]}")
    show(f"invalid: {len(invalid)}")
    for name in invalid:
        # A file's name is untrusted text: ``!a`` keeps a control character off the terminal.
        show(f"  {name!a}")
    differing = [ruc for ruc, outcome in outcomes.items() if outcome is _Outcome.DIFFERS]
    if differing:
        show(f"{_Outcome.DIFFERS.value}:")
        for ruc in differing:
            show(f"  {ruc}")
