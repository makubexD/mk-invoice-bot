"""The month's check as it is saved, sent as GA-023 and listed by "Ver los {n}" (R-G19, D7)."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Mapping, Sequence
from datetime import date, timedelta
from typing import Any

from psycopg import AsyncConnection
from psycopg.types.json import Jsonb

from invoicebot.channels.base import Button
from invoicebot.kernel.config import ErpConfig
from invoicebot.kernel.context import heading
from invoicebot.kernel.log import error_where
from invoicebot.kernel.registry import ModuleContext, TaskContext
from invoicebot.kernel.screens import page_turns
from invoicebot.kernel.storage import StorageRefused, StorageUnavailable
from invoicebot.modules.bank import api as bank_api
from invoicebot.modules.expenses import books_check, month_check, rights, screens
from invoicebot.modules.expenses.format import cut
from invoicebot.modules.expenses.records import ExpensesEnv
from invoicebot.modules.expenses.texts_es import PIECES

logger = logging.getLogger(__name__)

#: What one message may hold (R-K16).
_MESSAGE_MAX = 1024
#: Entries a list inside GA-023 shows, and the length of each other finding (spec §4).
_ENTRIES = 9
_OTHER_MAX = 60
#: A page of "Ver los {n}"; a line is cut so that eight, the heading and "Más" or "Volver" fit one message.
_PAGE = 8
_ITEM_MAX = 105


def _month_before(today: date) -> date:
    """Return the last day of the month before ``today``."""
    return today.replace(day=1) - timedelta(days=1)


async def _unread(conn: AsyncConnection[Any], erp: ErpConfig, month: date) -> bool:
    """Say so and return whether a statement of ``month`` still waits for its lines (E-D751)."""
    if not await bank_api.statements_unread(conn, erp, month.year, month.month):
        return False
    logger.info("expenses month check: a statement still has its lines unread; waiting")
    return True


async def _waiting(conn: AsyncConnection[Any], erp: ErpConfig, month: date, held: asyncio.Event) -> bool:
    """Whether the check must wait: done, or a statement's lines unread (sets ``held``; E-D751)."""
    if await _is_checked(conn, month):
        return True
    if await _unread(conn, erp, month):
        held.set()
        return True
    return False


async def still_unread(env: ExpensesEnv, erp: ErpConfig, task: TaskContext) -> bool:
    """Whether a statement of the month before today still has its lines unread (E-D751)."""
    today = task.now().astimezone(env.tz).date()
    async with task.transaction() as conn:
        return await _unread(conn, erp, _month_before(today))


async def run(env: ExpensesEnv, erp: ErpConfig, task: TaskContext, held: asyncio.Event) -> bool:
    """Check the month before, once, on the first run on or after ``month_check_day`` (D7).

    An unreachable Drive saves nothing, so the next day's run tries again. While a statement of the
    month still has its lines unread, it saves and sends nothing and sets ``held`` (E-D751). Returns
    False when Drive or a book left the check undone or short.
    """
    today = task.now().astimezone(env.tz).date()
    if today.day < env.settings.month_check_day:
        return True
    last = _month_before(today)
    try:
        async with task.transaction() as conn:
            if await _waiting(conn, erp, last, held):
                return True
        # Outside a transaction: it waits for the book's lock.
        complete = True
        try:
            books = await books_check.compare(task.transaction, env, last.year, last.month)
        except StorageRefused:
            books, complete = None, False
        async with task.transaction() as conn:
            await conn.execute("SELECT pg_advisory_xact_lock(hashtext('expenses_checks'))")
            if await _waiting(conn, erp, last, held):
                return True
            found = await month_check.run(
                conn, erp, env.settings.facturas_folder_id, env.folders.children, last.year, last.month
            )
            items = item_lines(found, task.texts)
            result: dict[str, object] = {"items": items}
            if books is not None:
                result["books"] = {"match": books.match}
            saved = await conn.execute(
                "INSERT INTO expenses_checks (year, month, ran_at, result) "
                "VALUES (%s, %s, now(), %s) RETURNING id",
                (last.year, last.month, Jsonb(result)),
            )
            [(check_id,)] = await saved.fetchall()
            buttons: tuple[Button, ...] = ()
            if items:
                title = task.texts[PIECES["see_all"]].format(n=len(items))
                buttons = (screens.button(f"check_{check_id}_0", title),)
            record = _record(last.month, task.texts)
            books_line = "" if books is None else books.render(task.texts)
            values = text_values(found, record, task.texts, books_line)
            for person in await task.holders(conn, rights.AREA):
                await task.notify(conn, person, "GA-023", record=record, buttons=buttons, **values)
    except StorageUnavailable as err:
        logger.warning(
            "expenses month check: Drive or the book could not be read (%s at %s)",
            type(err).__name__,
            error_where(err),
        )
        return False
    return complete


async def _is_checked(conn: AsyncConnection[Any], month: date) -> bool:
    cur = await conn.execute(
        "SELECT 1 FROM expenses_checks WHERE year = %s AND month = %s", (month.year, month.month)
    )
    return await cur.fetchone() is not None


async def show(ctx: ModuleContext, check_id: int, offset: int) -> None:
    """Send the items of a saved check from ``offset``, with "Más" and "Volver" (R-K45)."""
    cur = await ctx.conn.execute("SELECT month, result FROM expenses_checks WHERE id = %s", (check_id,))
    row = await cur.fetchone()
    if row is None:
        return
    month, items = row[0], row[1]["items"]
    page = items[offset : offset + _PAGE]
    if not page:
        return
    buttons = page_turns(
        offset,
        len(items) > offset + _PAGE,
        screens.button(f"check_{check_id}_{offset + _PAGE}", ctx.texts[PIECES["more"]]),
        screens.button(f"check_{check_id}_0", ctx.texts[PIECES["back"]]),
    )
    await ctx.reply("GA-037", record=_record(month, ctx.texts), buttons=buttons, lines="\n".join(page))


def _record(month: int, texts: Mapping[str, str]) -> str:
    return texts[PIECES["closing"]].format(month=bank_api.month_name(month))


def item_lines(found: month_check.Findings, texts: Mapping[str, str]) -> list[str]:
    """Return one line per thing that does not agree, the bank's included."""
    items = [texts[PIECES["item_unpaid"]].format(name=name) for name in found.unpaid]
    items += [texts[PIECES["item_no_folder"]].format(concept=c) for c in found.rows_without_folder]
    items += [
        texts[PIECES["item_invoice_photo" if n in found.photo_numbers else "item_invoice"]].format(
            number=n, vendor=v
        )
        for n, v in found.missing_invoices
    ]
    items += _other_findings(found, texts)
    items += [line.render(texts).strip().removeprefix("✗ ") for line in found.bank if not line.ok]
    return [cut(f"✗ {item}", _ITEM_MAX) for item in items]


def _other_findings(found: month_check.Findings, texts: Mapping[str, str]) -> list[str]:
    shared = [
        texts[PIECES["shared_number"]].format(nn=f"{number:02d}", names=", ".join(names))
        for number, names in found.shared_numbers
    ]
    pending = [texts[PIECES["pending_with_pdf"]].format(folder=name) for name in found.pending_with_pdf]
    return shared + pending + [texts[PIECES["overpaid"]].format(number=number) for number in found.overpaid]


def text_values(
    found: month_check.Findings, record: str, texts: Mapping[str, str], books_line: str = ""
) -> dict[str, str]:
    """Return what fills the GA-023 of ``texts``; other findings give way to its length.

    ``books_line`` is GA-030, which closes the bank lines (E-D265).
    """
    values = {
        "ok": texts[PIECES["ok_one" if found.ok == 1 else "ok_many"]].format(n=found.ok),
        "count_lines": _counted(texts, "unpaid", len(found.unpaid))
        + _counted(texts, "no_folder", len(found.rows_without_folder))
        + _counted(texts, "invoices", len(found.missing_invoices), vendors=_vendors(found, texts)),
        "bank_lines": "".join(line.render(texts) for line in found.bank) + books_line,
    }
    bare = texts["GA-023"].format(other_lines="", **values)
    room = _MESSAGE_MAX - len(f"{heading(rights.AREA, record)}\n{bare}")
    return {**values, "other_lines": _fitted(_other_findings(found, texts), room, texts)}


def _counted(texts: Mapping[str, str], name: str, n: int, **values: str) -> str:
    if n == 0:
        return ""
    line = texts[PIECES[f"{name}_{'one' if n == 1 else 'many'}"]]
    return "\n" + line.format(n=n, **values)


def _vendors(found: month_check.Findings, texts: Mapping[str, str]) -> str:
    vendors = list(dict.fromkeys(cut(vendor) for _, vendor in found.missing_invoices))
    shown = ", ".join(vendors[:_ENTRIES])
    if len(vendors) <= _ENTRIES:
        return shown
    return f"{shown} {texts[PIECES['and_more']].format(n=len(vendors) - _ENTRIES)}"


def _fitted(findings: Sequence[str], room: int, texts: Mapping[str, str]) -> str:
    """Return as many ``✗`` lines as fit ``room``, at most nine, then ``y {n} más`` for the rest."""
    shown = min(len(findings), _ENTRIES)
    while True:
        text = "".join(f"\n✗ {cut(finding, _OTHER_MAX)}" for finding in findings[:shown])
        if len(findings) > shown:
            text += "\n" + texts[PIECES["and_more"]].format(n=len(findings) - shown)
        if len(text) <= room or shown == 0:
            return text
        shown -= 1
