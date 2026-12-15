"""Daily housekeeping: stale jobs and the folders of finished invoices (R-9.7, S12.4, D195, D206).

A download lives in ``<data_dir>/tmp/<invoice_id>/`` until its invoice is done
with it. Once the invoice is terminal, or no longer exists, the folder can go.
A channel's media folder, ``tmp/<media ref>-<hex>/``, is not an invoice's and is left alone (D234).
Review files live in ``<data_dir>/mail/<invoice_id>/`` and follow the same rule,
except while a review document row still waits in the outbox (D195); the
``mail/<id>.eml`` dry-run drafts are files and are never touched.
The kept chat documents in ``<data_dir>/docs/<invoice_id>/`` go too, but a terminal
invoice's folder stays until its last update (``updated_at``) is older than
the chat-documents retention, so the user can still ask for them (D206).
A ``FAILED`` invoice started from a typed key keeps all its folders, since they hold
the PDF that was paid for (E-D075). A ``CANCELLED`` invoice's tmp folder with paid files
keeps only those files for 30 days (E-D077, E-D110).
A ``DONE`` invoice of a flow with a OneDrive folder keeps its PDF and XML, which a
resend attaches, while it keeps its natural key (R-7.8, R-9.7).
Jobs left behind by an invoice that can no longer move are deleted too. The
daily loop schedules this; the module never runs on its own.
"""

import asyncio
import logging
import shutil
import time
from pathlib import Path
from typing import Any

from psycopg import AsyncConnection

from invoicebot.channels.base import SAMPLES_DIRECTORY
from invoicebot.fetchers.perunio import PAID_DIRECTORY
from invoicebot.logging import error_where
from invoicebot.pipeline.captcha import CAPTCHA_DIRECTORY
from invoicebot.pipeline.chat_docs import DOCS_DIRECTORY
from invoicebot.pipeline.chat_docs_post import RULE_SENT
from invoicebot.pipeline.handlers import TMP_DIRECTORY
from invoicebot.pipeline.key_data import KEY_DATA
from invoicebot.pipeline.review import RULE_REVIEW
from invoicebot.queue.outbox import has_pending_document
from invoicebot.sinks.mailer import MAIL_DIRECTORY
from invoicebot.states import CANCELLED, DONE, FAILED, TERMINAL
from invoicebot.store import google_signin
from invoicebot.store.db import Pool
from invoicebot.store.retention import delete_stale_jobs

logger = logging.getLogger(__name__)


async def housekeep(
    pool: Pool, data_dir: Path, docs_retention_days: int, resend_flows: frozenset[str]
) -> None:
    """Delete stale jobs and the tmp, captcha, mail and docs folders of finished invoices (R-9.7, D195, D206).

    The jobs are deleted in one transaction. A folder is removed only when its
    name is an invoice id in a terminal state or one no invoice has; any other
    name is left alone, and a mail folder stays while a review document row is
    pending. A ``FAILED`` key invoice's folders stay (E-D075). A ``CANCELLED`` or other ``FAILED``
    invoice's tmp folder with paid files loses everything else, and goes once it is 30 days old
    (E-D110, E-D111). A docs folder stays while a BR-D24 document row is pending, and one of a terminal
    invoice also waits until the invoice's last update is ``docs_retention_days`` old by the
    database clock (D206). A cancelled invoice's captcha images go with its folder (D228). Logs one INFO
    line with the counts.

    A ``DONE`` invoice of a flow in ``resend_flows`` also keeps its PDF and XML (R-7.8, R-9.7).
    """
    async with pool.connection() as conn, conn.transaction():
        jobs = await delete_stale_jobs(conn)
        await google_signin.purge(conn)
    tmp_dirs = await _remove_stale(pool, data_dir / TMP_DIRECTORY, "tmp", tmp_flows=resend_flows)
    captcha_dirs = await _remove_stale(pool, data_dir / CAPTCHA_DIRECTORY, "captchas")
    mail_dirs = await _remove_stale(pool, data_dir / MAIL_DIRECTORY, "mail", RULE_REVIEW)
    docs_dirs = await _remove_stale(
        pool, data_dir / DOCS_DIRECTORY, "docs", RULE_SENT, min_age_days=docs_retention_days
    )
    sample_files = await asyncio.to_thread(_remove_old_samples, data_dir / SAMPLES_DIRECTORY)
    logger.info(
        "housekeeping done",
        extra={
            "jobs": jobs,
            "tmp_dirs": tmp_dirs,
            "captcha_dirs": captcha_dirs,
            "mail_dirs": mail_dirs,
            "docs_dirs": docs_dirs,
            "sample_files": sample_files,
        },
    )


#: A sample is sent at once; this leaves room for the outbox to retry it.
_SAMPLE_SECONDS = 2 * 24 * 3600


def _why(err: OSError) -> dict[str, str]:
    """The class and place of the first error, never its text: it holds a path."""
    return {"error_type": type(err).__name__, "where": error_where(err)}


def _remove_old_samples(root: Path) -> int:
    """Delete the samples "Ver PDF" wrote more than two days ago (R-E49) and return how many."""
    if not root.is_dir() or root.is_symlink():
        return 0
    limit = time.time() - _SAMPLE_SECONDS
    removed = failed = 0
    first: OSError | None = None
    try:
        entries = list(root.iterdir())
    except OSError as err:
        logger.warning("folders not removed", extra={"root": "samples", "dirs": 1, **_why(err)})
        return 0
    for path in entries:
        try:
            if path.lstat().st_mtime < limit:
                path.unlink(missing_ok=True)
                removed += 1
        except OSError as err:
            failed += 1
            first = first or err
    if first is not None:
        logger.warning("folders not removed", extra={"root": "samples", "dirs": failed, **_why(first)})
    return removed


#: The largest invoice id Postgres can hold (``bigint``); a longer name is not an invoice's folder.
_MAX_INVOICE_ID = 2**63 - 1
#: How long an ended invoice's paid files are kept after its last update (E-D077, E-D111).
_ENDED_PAID_DAYS = 30


async def _remove_stale(
    pool: Pool,
    root: Path,
    kind: str,
    pending_rule: str | None = None,
    min_age_days: int | None = None,
    tmp_flows: frozenset[str] | None = None,
) -> int:
    """Remove the folders under ``root`` of terminal or unknown invoices (D195, D206), returning the count.

    ``kind`` names the root in the warning. A folder whose invoice still has a
    pending document of ``pending_rule`` is kept, checked in the same transaction.
    With ``min_age_days``, a terminal invoice's folder is kept until its last state
    change is that many days old; a folder with no invoice always goes.
    ``tmp_flows`` (the flows that can resend) is given for ``tmp`` only: there a recently cancelled or
    failed invoice's folder keeps its paid files and nothing else (E-D110, E-D111), and a
    ``DONE`` invoice of one of those flows keeps the PDF and XML a resend reads (R-7.8, R-9.7).

    Only the terminal invoices' rows are locked, in id order, while their folders
    are removed, so a concurrent retry cannot move one of them into a download
    that is about to lose its folder, and invoices still running never wait. A
    folder that cannot be removed is skipped and counted in one warning, so one
    bad entry never stops the rest.
    """
    folders = await asyncio.to_thread(_invoice_folders, root)
    if not folders:
        return 0
    # shortcut: the disk is read before the rows are locked, so a purchase still running for a
    # just-ended invoice can write after this check and lose its folder.
    paid = await asyncio.to_thread(_with_paid_files, folders) if tmp_flows is not None else []
    removed = failed = 0
    first: OSError | None = None
    async with pool.connection() as conn, conn.transaction():
        states = await _invoice_states(conn, list(folders))
        unknown = [invoice_id for invoice_id in folders if invoice_id not in states]
        terminal = [invoice_id for invoice_id, state in states.items() if state in TERMINAL]
        locked = await _lock_terminal(conn, terminal, min_age_days, paid)
        resent = await _resend_files(conn, list(locked), tmp_flows or frozenset())
        for invoice_id, paid_only in (dict.fromkeys(unknown, False) | locked).items():
            if pending_rule is not None and await has_pending_document(conn, invoice_id, pending_rule):
                continue
            folder = folders[invoice_id]
            # A path outside the folder keeps nothing here, so the folder itself goes.
            keep = {path for path in resent.get(invoice_id, set()) if path.is_relative_to(folder)}
            if paid_only:
                keep = {folder / PAID_DIRECTORY}
            try:
                if keep:
                    await asyncio.to_thread(_remove_all_but, folder, keep)
                else:
                    await asyncio.to_thread(shutil.rmtree, folder)
            except OSError as err:
                failed += 1
                first = first or err
            else:
                removed += not keep
    if first is not None:
        logger.warning("folders not removed", extra={"root": kind, "dirs": failed, **_why(first)})
    return removed


def _invoice_folders(root: Path) -> dict[int, Path]:
    """Map invoice id to its real folder among the entries of ``root``; empty when ``root`` is missing."""
    if not root.is_dir():
        return {}
    return {
        int(entry.name): entry
        for entry in root.iterdir()
        if _is_invoice_id(entry.name) and entry.is_dir() and not entry.is_symlink()
    }


def _with_paid_files(folders: dict[int, Path]) -> list[int]:
    """Return the ids whose folder holds a paid-files folder."""
    return [invoice_id for invoice_id, folder in folders.items() if (folder / PAID_DIRECTORY).is_dir()]


def _remove_all_but(folder: Path, keep: set[Path]) -> None:
    """Remove every entry under ``folder`` except ``keep`` and what leads to it (E-D110, R-7.8).

    A link is removed, never followed.

    Raises:
        OSError: an entry could not be removed; the others are removed first.
    """
    failure: OSError | None = None
    for entry in folder.iterdir():
        if entry in keep:
            continue
        try:
            if not entry.is_dir() or entry.is_symlink():
                entry.unlink()
            elif any(path.is_relative_to(entry) for path in keep):
                _remove_all_but(entry, keep)
            else:
                shutil.rmtree(entry)
        except OSError as err:
            failure = err
    if failure is not None:
        raise failure


def _is_invoice_id(name: str) -> bool:
    """True when ``name`` is ASCII digits that fit an invoice id."""
    return name.isascii() and name.isdecimal() and int(name) <= _MAX_INVOICE_ID


async def _invoice_states(conn: AsyncConnection[Any], invoice_ids: list[int]) -> dict[int, str]:
    """Return the state of each invoice among ``invoice_ids`` that still exists."""
    cur = await conn.execute("SELECT id, state FROM invoices WHERE id = ANY(%s)", (invoice_ids,))
    return {int(row[0]): str(row[1]) for row in await cur.fetchall()}


async def _resend_files(
    conn: AsyncConnection[Any], invoice_ids: list[int], flows: frozenset[str]
) -> dict[int, set[Path]]:
    """Return the PDF and XML paths of each ``DONE`` invoice among ``invoice_ids`` routed to ``flows``.

    An invoice whose key was released (``invoice forget``) can no longer be resent, so it has none.
    """
    if not invoice_ids or not flows:
        return {}
    cur = await conn.execute(
        """
        SELECT f.invoice_id, f.local_path
        FROM files f JOIN invoices i ON i.id = f.invoice_id
        WHERE i.id = ANY(%s) AND i.state = %s AND i.flow_id = ANY(%s)
          AND i.natural_key IS NOT NULL
          AND f.kind IN ('pdf', 'xml') AND f.local_path IS NOT NULL
        """,
        (invoice_ids, DONE, list(flows)),
    )
    paths: dict[int, set[Path]] = {}
    for invoice_id, local_path in await cur.fetchall():
        paths.setdefault(int(invoice_id), set()).add(Path(str(local_path)))
    return paths


async def _lock_terminal(
    conn: AsyncConnection[Any], invoice_ids: list[int], min_age_days: int | None, paid_ids: list[int]
) -> dict[int, bool]:
    """Lock the invoices among ``invoice_ids`` that are still terminal (R-9.7, D206).

    Returns each one's id and whether only its paid files stay.

    The rows are locked ``FOR SHARE`` in id order until the caller's transaction
    ends, so a state change on one of them waits for that transaction; an invoice
    that left its terminal state since it was read is not returned. With
    ``min_age_days``, one whose ``updated_at`` is newer than that many days by the
    database clock is not returned either. A ``FAILED`` key invoice is never returned (E-D075).
    The flag is True for a ``CANCELLED`` or ``FAILED`` one among ``paid_ids`` updated within 30 days
    (E-D110, E-D111).
    """
    if not invoice_ids:
        return {}
    # shortcut: a FAILED key invoice's folders stay until it is cancelled or forgotten, with no age limit.
    cur = await conn.execute(
        """
        SELECT id, state = ANY(%s) AND id = ANY(%s) AND updated_at >= now() - make_interval(days => %s)
        FROM invoices
        WHERE id = ANY(%s) AND state = ANY(%s)
          AND (%s::int IS NULL OR updated_at < now() - make_interval(days => %s::int))
          AND NOT (state = %s AND flow_data_json->%s::text IS NOT NULL)
        ORDER BY id FOR SHARE
        """,
        (
            [CANCELLED, FAILED],
            paid_ids,
            _ENDED_PAID_DAYS,
            invoice_ids,
            sorted(TERMINAL),
            min_age_days,
            min_age_days,
            FAILED,
            KEY_DATA,
        ),
    )
    return {int(row[0]): bool(row[1]) for row in await cur.fetchall()}
