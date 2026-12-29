"""R-TX16: an open SUNAT bank line that fits one unpaid tax month is proposed, and one tap writes it down."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Sequence
from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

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
from integration.task_context import CFG, task_context
from invoicebot.channels.base import OutboundMessage
from invoicebot.kernel import line_holds
from invoicebot.kernel.access import Roles
from invoicebot.kernel.config import ErpConfig
from invoicebot.kernel.wiring import ModuleDeps
from invoicebot.modules import AVAILABLE
from invoicebot.modules.bank import api as bank_api
from invoicebot.modules.bank import store as bank_store
from invoicebot.modules.bank.lines import Line, Read
from invoicebot.modules.expenses import module as expenses_module
from invoicebot.modules.expenses import unknown
from invoicebot.modules.expenses.records import ExpensesEnv
from invoicebot.modules.expenses.settings import ExpenseSettings
from invoicebot.modules.tax import proposal

pytestmark = pytest.mark.asyncio(loop_scope="session")

Pool = AsyncConnectionPool[AsyncConnection[Any]]

NOW = datetime(2026, 11, 24, 15, tzinfo=UTC)
LINE_DAY = date(2026, 11, 20)
KEY = ("BA-PEN", 2026, 11, 1)
YES = "imp_prop_y_BA-PEN:2026-11:1"
NO = "imp_prop_n_BA-PEN:2026-11:1"
AMOUNT = Decimal("1723.00")
FACTORIES = {name: AVAILABLE[name] for name in ("admin", "expenses", "bank", "tax")}
BANK_PEN = {"code": "BA-PEN", "name": "Banco A", "currency": "PEN", "sheet_code": "BA"}


@pytest_asyncio.fixture(autouse=True, loop_scope="session")
async def _no_data(db_pool: Pool) -> AsyncIterator[None]:
    async def clear(conn: AsyncConnection[Any]) -> None:
        await clear_expenses(conn)
        for table in (
            "tax_proposals",
            "tax_searched",
            "k_line_holds",
            "tax_links",
            "tax_files",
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


async def _month(db_pool: Pool, month: int, amount: Decimal, *, mailed: datetime | None = None) -> None:
    """A tax month of 2026 with its guide mail filed, received at ``mailed``."""
    mailed = mailed or datetime(2026, 11, 19, 14, tzinfo=UTC)
    async with db_pool.connection() as conn:
        await conn.execute(
            "INSERT INTO tax_months (year, month, amount) VALUES (2026, %s, %s)", (month, amount)
        )
        await conn.execute(
            "INSERT INTO tax_mail_files "
            "(message_id, thread_id, received_at, kind, done_at, filed_year, filed_month) "
            "VALUES (%s, %s, %s, 'guide', now(), 2026, %s)",
            (f"m-{month}", f"t-{month}", mailed, month),
        )
        await conn.commit()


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


def _sunat(
    amount: Decimal = AMOUNT, direction: str = "out", day: date = LINE_DAY, what: str = "SUNAT"
) -> Line:
    return Line(day, what, direction, amount)  # type: ignore[arg-type]  # the direction is a literal in the reader


async def test_a_sunat_line_that_fits_one_unpaid_month_is_proposed_and_held(
    db_pool: Pool, tmp_path: Path
) -> None:
    """R-TX16: one unpaid month of that amount, guide mailed before the line: IM-123, two buttons, held."""
    chat = _chat(db_pool, tmp_path)
    await _statement(db_pool, (_sunat(),))
    await _month(db_pool, 10, AMOUNT)

    sent = await _offer(chat, db_pool)

    assert len(sent) == 1
    assert "octubre 2026" in sent[0].text
    assert "1,723.00" in sent[0].text
    assert [button.id for button in sent[0].buttons] == [YES, NO]
    async with db_pool.connection() as conn:
        assert await line_holds.held(conn) == {KEY}


@pytest.mark.parametrize(
    ("line", "months"),
    [
        (_sunat(Decimal("1723.01")), [(10, AMOUNT)]),
        (_sunat(what="PAGO TIENDA"), [(10, AMOUNT)]),
        (_sunat(direction="in"), [(10, AMOUNT)]),
        (_sunat(), [(10, AMOUNT), (9, AMOUNT)]),
        (_sunat(day=date(2026, 11, 18)), [(10, AMOUNT)]),
    ],
    ids=["a cent off", "not SUNAT", "inflow", "two months fit", "the line is before the guide mail"],
)
async def test_a_line_that_does_not_fit_is_not_proposed(
    db_pool: Pool, tmp_path: Path, line: Line, months: list[tuple[int, Decimal]]
) -> None:
    """R-TX16: nothing is proposed, held or sent when the line does not fit exactly one month."""
    chat = _chat(db_pool, tmp_path)
    await _statement(db_pool, (line,))
    for month, amount in months:
        await _month(db_pool, month, amount)

    assert await _offer(chat, db_pool) == []
    async with db_pool.connection() as conn:
        assert await line_holds.held(conn) == frozenset()


async def test_a_paid_month_does_not_fit(db_pool: Pool, tmp_path: Path) -> None:
    """R-TX16: a month that already has a payment linked is not proposed again."""
    chat = _chat(db_pool, tmp_path)
    await _statement(db_pool, (_sunat(),))
    await _month(db_pool, 10, AMOUNT)
    async with db_pool.connection() as conn:
        await conn.execute("INSERT INTO tax_links (book_row_id, month_id) SELECT 1, id FROM tax_months")
        await conn.commit()

    assert await _offer(chat, db_pool) == []


async def test_the_proposal_is_made_once(db_pool: Pool, tmp_path: Path) -> None:
    """R-TX16: a second pass over the same open line says nothing more."""
    chat = _chat(db_pool, tmp_path)
    await _statement(db_pool, (_sunat(),))
    await _month(db_pool, 10, AMOUNT)
    await _offer(chat, db_pool)

    assert await _offer(chat, db_pool) == []


async def test_nothing_is_written_before_the_tap(db_pool: Pool, tmp_path: Path) -> None:
    """R-TX16: the proposal writes no book row and links nothing."""
    chat = _chat(db_pool, tmp_path)
    await _statement(db_pool, (_sunat(),))
    await _month(db_pool, 10, AMOUNT)
    await _offer(chat, db_pool)

    assert await _book(db_pool) == []
    assert await _scalars(db_pool, "SELECT book_row_id FROM tax_links") == []


async def test_yes_writes_the_row_the_link_and_the_answer(db_pool: Pool, tmp_path: Path) -> None:
    """R-TX16: "Sí, registrar" writes the named book row, links it to the month and answers the line."""
    chat = _chat(db_pool, tmp_path)
    await _statement(db_pool, (_sunat(),))
    await _month(db_pool, 10, AMOUNT)
    await _offer(chat, db_pool)
    chat.at(NOW)

    await chat.press(YES)

    assert await _book(db_pool) == [("Pago impuestos SUNAT", AMOUNT)]
    assert await _scalars(db_pool, "SELECT count(*) FROM tax_links") == [1]
    assert await _scalars(db_pool, "SELECT answer FROM bank_lines") == ["other"]
    assert await _scalars(db_pool, "SELECT state FROM tax_proposals") == ["done"]
    async with db_pool.connection() as conn:
        assert await line_holds.held(conn) == frozenset()


async def test_a_second_tap_writes_nothing_more(db_pool: Pool, tmp_path: Path) -> None:
    """R-TX16: pressing "Sí, registrar" twice writes one row."""
    chat = _chat(db_pool, tmp_path)
    await _statement(db_pool, (_sunat(),))
    await _month(db_pool, 10, AMOUNT)
    await _offer(chat, db_pool)
    chat.at(NOW)
    await chat.press(YES)
    chat.at(NOW)
    await chat.press(YES)

    assert len(await _book(db_pool)) == 1


async def test_no_asks_the_plain_question_and_never_proposes_again(db_pool: Pool, tmp_path: Path) -> None:
    """R-TX16: "No es eso" gives the line the plain question; the line is not proposed again."""
    chat = _chat(db_pool, tmp_path)
    await _statement(db_pool, (_sunat(),))
    await _month(db_pool, 10, AMOUNT)
    await _offer(chat, db_pool)
    chat.at(NOW)

    replies = await chat.press(NO)

    assert any(button.id.startswith("gas_lin_") for sent in replies for button in sent.buttons)
    assert await _scalars(db_pool, "SELECT state FROM tax_proposals") == ["refused"]
    assert await _book(db_pool) == []
    assert await _offer(chat, db_pool) == []
    async with db_pool.connection() as conn:
        assert await line_holds.held(conn) == frozenset()


async def test_a_stale_button_changes_nothing(db_pool: Pool, tmp_path: Path) -> None:
    """R-TX16: a button of a proposal that does not exist answers as stale."""
    chat = _chat(db_pool, tmp_path)
    await _statement(db_pool, (_sunat(),))
    chat.at(NOW)

    replies = await chat.press(YES)

    assert replies.texts_with("IM-030")
    assert await _book(db_pool) == []


async def _ask_next(db_pool: Pool, tmp_path: Path) -> None:
    """Run expenses' ask of the next unknown line on its own, as its sync does."""
    deps = ModuleDeps(
        sunat=catalog_fake_sunat(),
        company_ruc=COMPANY_RUC,
        folders=FakeFolders("root"),
        sheets=FakeSheet(),
        media=FakeMedia(),
        data_dir=tmp_path,
    )
    settings = ExpenseSettings.model_validate({**SETTINGS, "accounts": [BANK_PEN], "itf_start": "01/11/2026"})
    erp = ErpConfig(enabled=("expenses",), modules={"expenses": SETTINGS})
    task = task_context(db_pool, expenses_module.build(erp, Roles(CFG.owner.profile, frozenset()), deps), NOW)
    env = ExpensesEnv(
        FakeFolders("root"),
        FakeSheet(),
        settings,
        tmp_path,
        ZoneInfo("America/Lima"),
        asyncio.Lock(),
        asyncio.Lock(),
    )
    async with db_pool.connection() as conn:
        await conn.execute(
            "INSERT INTO k_people (profile_id, display_name, source, active, created_at) "
            "VALUES (%s, 'Dueño', 'config', true, %s) ON CONFLICT (profile_id) DO UPDATE SET active = true",
            (CFG.owner.profile, NOW),
        )
    await unknown.ask_next(env, task)


async def _asked(db_pool: Pool) -> list[bool]:
    async with db_pool.connection() as conn:
        return [line.asked for line in await bank_api.open_lines(conn)]


async def test_a_proposal_takes_the_one_question_slot(db_pool: Pool, tmp_path: Path) -> None:
    """E-D876: while a proposal is open no other line is asked, and its own line is not."""
    chat = _chat(db_pool, tmp_path)
    await _statement(db_pool, (_sunat(), Line(LINE_DAY, "TRANSFERENCIA EJEMPLO", "out", Decimal("100.00"))))
    await _month(db_pool, 10, AMOUNT)
    await _offer(chat, db_pool)

    await _ask_next(db_pool, tmp_path)

    assert await _asked(db_pool) == [False, False]


async def test_a_proposal_replaces_the_question_already_asked(db_pool: Pool, tmp_path: Path) -> None:
    """E-D876: a line asked and unanswered is proposed; the old question's buttons answer as stale."""
    chat = _chat(db_pool, tmp_path)
    await _statement(db_pool, (_sunat(),))
    await _ask_next(db_pool, tmp_path)
    assert await _asked(db_pool) == [True]
    await _month(db_pool, 10, AMOUNT)
    assert len(await _offer(chat, db_pool)) == 1
    chat.at(NOW)

    replies = await chat.press("gas_lin_exp:BA-PEN:2026-11:1")

    assert replies.texts_with("GA-571")
    assert await _scalars(db_pool, "SELECT answer FROM bank_lines") == [None]


async def test_yes_after_the_month_was_paid_writes_nothing(db_pool: Pool, tmp_path: Path) -> None:
    """R-TX16: a month paid since the proposal makes "Sí" stale: no row, and the plain question follows."""
    chat = _chat(db_pool, tmp_path)
    await _statement(db_pool, (_sunat(),))
    await _month(db_pool, 10, AMOUNT)
    await _offer(chat, db_pool)
    async with db_pool.connection() as conn:
        await conn.execute("UPDATE tax_months SET amount = amount + 1")
    chat.at(NOW)

    replies = await chat.press(YES)

    assert await _book(db_pool) == []
    assert await _scalars(db_pool, "SELECT state FROM tax_proposals") == ["refused"]
    assert any(button.id.startswith("gas_lin_") for sent in replies for button in sent.buttons)


async def test_two_lines_of_one_amount_propose_the_month_once(db_pool: Pool, tmp_path: Path) -> None:
    """R-TX16: a month with an open proposal fits no second line."""
    chat = _chat(db_pool, tmp_path)
    await _statement(db_pool, (_sunat(), _sunat()))
    await _month(db_pool, 10, AMOUNT)

    assert len(await _offer(chat, db_pool)) == 1


async def test_a_hold_older_than_a_day_lapses(db_pool: Pool, tmp_path: Path) -> None:
    """E-D875: a hold left behind frees its line after a day."""
    async with db_pool.connection() as conn:
        assert await line_holds.hold(conn, ("BA-PEN", 2026, 11, 1), "tax")
        assert len(await line_holds.held(conn)) == 1
        await conn.execute("UPDATE k_line_holds SET held_at = now() - interval '2 days'")
        assert await line_holds.held(conn) == frozenset()
        await conn.execute("DELETE FROM k_line_holds")


async def test_a_lapsed_hold_is_taken_again_and_a_fresh_one_is_not(db_pool: Pool) -> None:
    """E-D875: a hold left behind for over a day does not block its line for good."""
    key = ("BA-PEN", 2026, 11, 1)
    async with db_pool.connection() as conn:
        assert await line_holds.hold(conn, key, "tax")
        assert not await line_holds.hold(conn, key, "other")
        await conn.execute("UPDATE k_line_holds SET held_at = now() - interval '2 days'")
        assert await line_holds.hold(conn, key, "other")
        assert await line_holds.held(conn) == {key}
        await conn.execute("DELETE FROM k_line_holds")


class _Searcher:
    """A recording stand-in for the mailbox search (R-TX18)."""

    def __init__(self, *, ready: bool = True, fail: bool = False) -> None:
        self.ready = ready
        self.fail = fail
        self.targets: list[tuple[int, int] | None] = []

    async def run(self, task: Any, target: tuple[int, int] | None) -> None:
        if self.fail:
            raise RuntimeError("the mailbox is down")
        self.targets.append(target)

    async def file_now(self, task: Any) -> None:
        return None


async def _offer_with(chat: CatalogChat, db_pool: Pool, searcher: _Searcher) -> None:
    module = await chat.module("tax")
    await proposal.offer(task_context(db_pool, module, NOW), chat.deps.expenses_seams, searcher)


async def test_a_sunat_line_that_fits_no_month_searches_the_mail_once(db_pool: Pool, tmp_path: Path) -> None:
    """R-TX18: a SUNAT line fitting no month runs one mailbox search, and only one for that line."""
    chat = _chat(db_pool, tmp_path)
    await _statement(db_pool, (_sunat(),))
    searcher = _Searcher()

    await _offer_with(chat, db_pool, searcher)
    await _offer_with(chat, db_pool, searcher)

    assert searcher.targets == [None]


async def test_a_line_that_fits_a_month_does_not_search(db_pool: Pool, tmp_path: Path) -> None:
    """R-TX18: a proposed line needs no search."""
    chat = _chat(db_pool, tmp_path)
    await _statement(db_pool, (_sunat(),))
    await _month(db_pool, 10, AMOUNT)
    searcher = _Searcher()

    await _offer_with(chat, db_pool, searcher)

    assert searcher.targets == []


async def test_no_sender_set_leaves_the_search_for_later(db_pool: Pool, tmp_path: Path) -> None:
    """R-TX19: while the search is not ready the line is not marked, so it runs once a sender is set."""
    chat = _chat(db_pool, tmp_path)
    await _statement(db_pool, (_sunat(),))
    idle, ready = _Searcher(ready=False), _Searcher()

    await _offer_with(chat, db_pool, idle)
    await _offer_with(chat, db_pool, ready)

    assert idle.targets == []
    assert ready.targets == [None]


async def test_a_failed_search_is_tried_again_by_the_next_pass(db_pool: Pool, tmp_path: Path) -> None:
    """R-TX18: a search that raises leaves the line unmarked, so the next pass searches it."""
    chat = _chat(db_pool, tmp_path)
    await _statement(db_pool, (_sunat(),))

    with pytest.raises(RuntimeError):
        await _offer_with(chat, db_pool, _Searcher(fail=True))
    assert await _scalars(db_pool, "SELECT count(*) FROM tax_searched") == [0]

    again = _Searcher()
    await _offer_with(chat, db_pool, again)
    assert again.targets == [None]


async def test_the_month_card_button_is_stale_without_a_mailbox(db_pool: Pool, tmp_path: Path) -> None:
    """R-TX18, R-TX19: with no company mailbox the card has no search button and a pressed one is stale."""
    chat = _chat(db_pool, tmp_path)
    chat.at(NOW)

    card = await chat.press("imp_month_202610")
    assert not any(button.id.startswith("imp_find_") for sent in card for button in sent.buttons)

    replies = await chat.press("imp_find_202610")
    assert any("IM-030" in str(sent) or sent.text for sent in replies)
    assert not any("Busco la guía" in sent.text for sent in replies)
