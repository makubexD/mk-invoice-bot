"""R-TX20: an open soles inflow equal to one open refund request is proposed as its credit."""

from __future__ import annotations

from collections.abc import AsyncIterator, Sequence
from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest
import pytest_asyncio
from psycopg import AsyncConnection
from psycopg_pool import AsyncConnectionPool

from integration.catalog_chat import (  # noqa: F401  clean_catalog_chat is autouse once imported
    OWNER,
    CatalogChat,
    clean_catalog_chat,
)
from integration.catalog_db import COMPANY_RUC, catalog_fake_sunat
from integration.expenses_db import clear_expenses
from integration.expenses_fakes import SETTINGS, FakeFolders, FakeMedia, FakeSheet
from integration.task_context import task_context
from invoicebot.channels.base import OutboundMessage
from invoicebot.kernel import line_holds
from invoicebot.kernel.wiring import ModuleDeps
from invoicebot.modules import AVAILABLE
from invoicebot.modules.bank import store as bank_store
from invoicebot.modules.bank.lines import Line, Read

pytestmark = pytest.mark.asyncio(loop_scope="session")

Pool = AsyncConnectionPool[AsyncConnection[Any]]

NOW = datetime(2026, 11, 24, 15, tzinfo=UTC)
LINE_DAY = date(2026, 11, 20)
KEY = ("BA-PEN", 2026, 11, 1)
YES = "imp_rprop_y_BA-PEN:2026-11:1"
NO = "imp_rprop_n_BA-PEN:2026-11:1"
AMOUNT = Decimal("78526.00")
FACTORIES = {name: AVAILABLE[name] for name in ("admin", "expenses", "bank", "tax")}
BANK_PEN = {"code": "BA-PEN", "name": "Banco A", "currency": "PEN", "sheet_code": "BA"}


@pytest_asyncio.fixture(autouse=True, loop_scope="session")
async def _no_data(db_pool: Pool) -> AsyncIterator[None]:
    async def clear(conn: AsyncConnection[Any]) -> None:
        await clear_expenses(conn)
        for table in (
            "tax_refund_proposals",
            "tax_proposals",
            "tax_searched",
            "k_line_holds",
            "tax_links",
            "tax_files",
            "tax_refunds",
            "tax_months",
            "tax_mail_files",
        ):
            await conn.execute(f"DELETE FROM {table}")  # noqa: S608  # fixed names

    async with db_pool.connection() as conn:
        await clear(conn)
    yield
    async with db_pool.connection() as conn:
        await clear(conn)


def _chat(db_pool: Pool, tmp_path: Path) -> CatalogChat:
    deps = ModuleDeps(
        sunat=catalog_fake_sunat(),
        company_ruc=COMPANY_RUC,
        folders=FakeFolders("root"),
        sheets=FakeSheet(),
        media=FakeMedia(),
        data_dir=tmp_path,
    )
    chat = CatalogChat(db_pool, tmp_path, "telegram", factories=FACTORIES, deps=deps, sender=OWNER)
    chat.erp_modules = {
        "expenses": {**SETTINGS, "itf_start": "01/11/2026"},
        "bank": {"accounts": [BANK_PEN]},
        "tax": {"folder_id": "root"},
    }
    return chat


async def _statement(db_pool: Pool, lines: Sequence[Line]) -> None:
    total_out = sum((line.amount for line in lines if line.direction == "out"), Decimal("0.00"))
    read = Read(lines=tuple(lines), total_in=Decimal("0.00"), total_out=total_out, closing=-total_out)
    async with db_pool.connection() as conn:
        await bank_store.record_statement(
            conn,
            account_code="BA-PEN",
            year=2026,
            month=11,
            file_id="f1",
            file_name="2026-11.pdf",
            total_in=Decimal("0.00"),
            total_out=total_out,
            closing_balance=-total_out,
            filed_by="yo",
        )
        assert await bank_store.save_lines(conn, "BA-PEN", 2026, 11, read)
        assert await bank_store.save_matches(conn, "BA-PEN", 2026, 11, {})
        await conn.commit()


async def _refund(db_pool: Pool, month: int, amount: Decimal, state: str = "filed") -> int:
    """A refund request of 2026 in ``state``."""
    async with db_pool.connection() as conn:
        cur = await conn.execute(
            "INSERT INTO tax_refunds (year, month, amount, filed_on, state) "
            "VALUES (2026, %s, %s, DATE '2026-10-21', %s) RETURNING id",
            (month, amount, state),
        )
        row = await cur.fetchone()
        assert row is not None
        await conn.commit()
        return int(row[0])


async def _offer(chat: CatalogChat, db_pool: Pool) -> list[OutboundMessage]:
    """Run the tax module's proposal pass and return what it queued."""
    module = await chat.module("tax")
    [found] = [each for each in module.periodic if each.key == "tax_proposals"]
    async with db_pool.connection() as conn:
        row = await (await conn.execute("SELECT coalesce(max(id), 0) FROM outbox")).fetchone()
        assert row is not None
    await found.run(task_context(db_pool, module, NOW))
    async with db_pool.connection() as conn:
        cur = await conn.execute("SELECT payload_json FROM outbox WHERE id > %s ORDER BY id", (row[0],))
        return [OutboundMessage.model_validate(each[0]) for each in await cur.fetchall()]


async def _scalars(db_pool: Pool, sql: str) -> list[Any]:
    async with db_pool.connection() as conn:
        return [each[0] for each in await (await conn.execute(sql)).fetchall()]


async def _book(db_pool: Pool) -> list[tuple[str, Decimal]]:
    async with db_pool.connection() as conn:
        cur = await conn.execute("SELECT concept, out_pen FROM expenses_book_rows ORDER BY id")
        return [(each[0], each[1]) for each in await cur.fetchall()]


def _inflow(amount: Decimal = AMOUNT, direction: str = "in", day: date = LINE_DAY) -> Line:
    return Line(day, "BCO.NACI VEN SUC LIMA", direction, amount)  # type: ignore[arg-type]


async def test_an_inflow_equal_to_one_open_request_is_proposed_and_held(
    db_pool: Pool, tmp_path: Path
) -> None:
    """R-TX20: IM-145 with two buttons; the line is held."""
    chat = _chat(db_pool, tmp_path)
    await _statement(db_pool, (_inflow(),))
    await _refund(db_pool, 9, AMOUNT, "approved")

    sent = await _offer(chat, db_pool)

    assert len(sent) == 1
    assert "setiembre 2026" in sent[0].text or "septiembre 2026" in sent[0].text
    assert "78,526.00" in sent[0].text
    assert [button.id for button in sent[0].buttons] == [YES, NO]
    async with db_pool.connection() as conn:
        assert await line_holds.held(conn) == {KEY}


@pytest.mark.parametrize(
    ("line", "refunds"),
    [
        (_inflow(Decimal("78526.01")), [(9, AMOUNT, "filed")]),
        (_inflow(direction="out"), [(9, AMOUNT, "filed")]),
        (_inflow(), [(9, AMOUNT, "paid")]),
        (_inflow(), [(9, AMOUNT, "rejected")]),
        (_inflow(), [(9, AMOUNT, "filed"), (8, AMOUNT, "approved")]),
        (_inflow(day=date(2026, 8, 30)), [(9, AMOUNT, "filed")]),
    ],
    ids=[
        "a cent off",
        "outflow",
        "already paid",
        "rejected",
        "two requests of that amount",
        "before the request month",
    ],
)
async def test_a_line_that_does_not_fit_is_not_proposed(
    db_pool: Pool, tmp_path: Path, line: Line, refunds: list[tuple[int, Decimal, str]]
) -> None:
    """R-TX20: nothing is proposed, held or sent unless exactly one open request has the amount."""
    chat = _chat(db_pool, tmp_path)
    await _statement(db_pool, (line,))
    for month, amount, state in refunds:
        await _refund(db_pool, month, amount, state)

    assert await _offer(chat, db_pool) == []
    async with db_pool.connection() as conn:
        assert await line_holds.held(conn) == frozenset()


async def test_the_proposal_is_made_once(db_pool: Pool, tmp_path: Path) -> None:
    """R-TX20: a second pass over the same open line says nothing more."""
    chat = _chat(db_pool, tmp_path)
    await _statement(db_pool, (_inflow(),))
    await _refund(db_pool, 9, AMOUNT)
    await _offer(chat, db_pool)

    assert await _offer(chat, db_pool) == []


async def test_yes_writes_the_row_links_it_and_pays_the_request_on_the_line_day(
    db_pool: Pool, tmp_path: Path
) -> None:
    """R-TX20: Sí writes the named book row, links it, pays the request on the line day."""
    chat = _chat(db_pool, tmp_path)
    await _statement(db_pool, (_inflow(),))
    refund_id = await _refund(db_pool, 9, AMOUNT, "approved")
    await _offer(chat, db_pool)
    chat.at(NOW)

    await chat.press(YES)

    assert await _scalars(db_pool, "SELECT concept FROM expenses_book_rows") == ["Devolución SUNAT"]
    assert await _scalars(db_pool, "SELECT in_pen FROM expenses_book_rows") == [AMOUNT]
    assert await _scalars(db_pool, "SELECT out_pen FROM expenses_book_rows") == [None]
    assert await _scalars(db_pool, "SELECT refund_id FROM tax_links") == [refund_id]
    assert await _scalars(db_pool, "SELECT state FROM tax_refunds") == ["paid"]
    assert await _scalars(db_pool, "SELECT paid_on FROM tax_refunds") == [LINE_DAY]
    assert await _scalars(db_pool, "SELECT answer FROM bank_lines") == ["other"]
    assert await _scalars(db_pool, "SELECT state FROM tax_refund_proposals") == ["done"]


async def test_a_second_tap_writes_nothing_more(db_pool: Pool, tmp_path: Path) -> None:
    """R-TX20: pressing Sí twice writes one row."""
    chat = _chat(db_pool, tmp_path)
    await _statement(db_pool, (_inflow(),))
    await _refund(db_pool, 9, AMOUNT)
    await _offer(chat, db_pool)
    chat.at(NOW)
    await chat.press(YES)
    chat.at(NOW)
    await chat.press(YES)

    assert await _scalars(db_pool, "SELECT count(*) FROM expenses_book_rows") == [1]


async def test_no_asks_the_plain_question_and_never_proposes_again(db_pool: Pool, tmp_path: Path) -> None:
    """R-TX20: "No es eso" gives the line the plain question; the line is not proposed again."""
    chat = _chat(db_pool, tmp_path)
    await _statement(db_pool, (_inflow(),))
    await _refund(db_pool, 9, AMOUNT)
    await _offer(chat, db_pool)
    chat.at(NOW)

    replies = await chat.press(NO)

    assert any(button.id.startswith("gas_lin_") for sent in replies for button in sent.buttons)
    assert await _scalars(db_pool, "SELECT state FROM tax_refund_proposals") == ["refused"]
    assert await _scalars(db_pool, "SELECT count(*) FROM expenses_book_rows") == [0]
    assert await _offer(chat, db_pool) == []
    async with db_pool.connection() as conn:
        assert await line_holds.held(conn) == frozenset()


async def test_a_request_rejected_before_the_tap_falls_back_to_the_plain_question(
    db_pool: Pool, tmp_path: Path
) -> None:
    """R-TX20: the request was rejected meanwhile; Sí answers stale and the line is asked plainly."""
    chat = _chat(db_pool, tmp_path)
    await _statement(db_pool, (_inflow(),))
    await _refund(db_pool, 9, AMOUNT)
    await _offer(chat, db_pool)
    async with db_pool.connection() as conn:
        await conn.execute("UPDATE tax_refunds SET state = 'rejected'")
        await conn.commit()
    chat.at(NOW)

    replies = await chat.press(YES)

    assert replies.texts_with("IM-030")
    assert await _scalars(db_pool, "SELECT count(*) FROM expenses_book_rows") == [0]
    assert await _scalars(db_pool, "SELECT state FROM tax_refund_proposals") == ["refused"]


async def test_a_stale_button_changes_nothing(db_pool: Pool, tmp_path: Path) -> None:
    """R-TX20: a button of a proposal that does not exist answers as stale."""
    chat = _chat(db_pool, tmp_path)
    await _statement(db_pool, (_inflow(),))
    chat.at(NOW)

    replies = await chat.press(YES)

    assert replies.texts_with("IM-030")
    assert await _scalars(db_pool, "SELECT count(*) FROM expenses_book_rows") == [0]
