"""R-G45: the pending list of bank lines and the questions it sends again."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Sequence
from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any
from uuid import uuid4
from zoneinfo import ZoneInfo

import pytest
import pytest_asyncio
from psycopg import AsyncConnection
from psycopg_pool import AsyncConnectionPool

from integration.catalog_chat import (  # noqa: F401  clean_catalog_chat is autouse once imported
    OWNER,
    SENDER,
    CatalogChat,
    Replies,
    clean_catalog_chat,
)
from integration.catalog_db import COMPANY_RUC, catalog_fake_sunat
from integration.expenses_db import clear_expenses
from integration.expenses_fakes import SETTINGS, FakeFolders, FakeMedia, FakeSheet
from integration.task_context import CFG, task_context
from invoicebot.channels.base import OutboundMessage
from invoicebot.kernel import store
from invoicebot.kernel.access import Roles
from invoicebot.kernel.after import AfterCommit
from invoicebot.kernel.config import ErpConfig
from invoicebot.kernel.registry import TaskContext
from invoicebot.kernel.wiring import ModuleDeps
from invoicebot.modules import AVAILABLE
from invoicebot.modules.bank import api as bank_api
from invoicebot.modules.bank import store as bank_store
from invoicebot.modules.bank.lines import Line, Read
from invoicebot.modules.expenses import capture_store, module, unknown
from invoicebot.modules.expenses.records import ExpensesEnv
from invoicebot.modules.expenses.settings import ExpenseSettings

pytestmark = pytest.mark.asyncio(loop_scope="session")

Pool = AsyncConnectionPool[AsyncConnection[Any]]

NOW = datetime(2026, 11, 14, 15, 0, tzinfo=UTC)
DAY = date(2026, 11, 14)
BANK_PEN = {"code": "BA-PEN", "name": "Banco A", "currency": "PEN", "sheet_code": "BA"}
FACTORIES = {name: AVAILABLE[name] for name in ("admin", "catalog", "expenses")}


@pytest_asyncio.fixture(autouse=True, loop_scope="session")
async def _no_expenses(db_pool: Pool) -> AsyncIterator[None]:
    async with db_pool.connection() as conn:
        await clear_expenses(conn)
    yield
    async with db_pool.connection() as conn:
        await clear_expenses(conn)
        await conn.execute("DELETE FROM k_grants")  # the chat's grants would add question holders
        await conn.commit()


def _settings() -> ExpenseSettings:
    return ExpenseSettings.model_validate({**SETTINGS, "accounts": [BANK_PEN], "itf_start": "01/11/2026"})


@pytest.fixture
def env(tmp_path: Path) -> ExpensesEnv:
    return ExpensesEnv(
        FakeFolders("root"),
        FakeSheet(),
        _settings(),
        tmp_path,
        ZoneInfo("America/Lima"),
        asyncio.Lock(),
        asyncio.Lock(),
    )


@pytest.fixture
def task(db_pool: Pool, tmp_path: Path) -> TaskContext:
    deps = ModuleDeps(
        sunat=catalog_fake_sunat(),
        company_ruc=COMPANY_RUC,
        folders=FakeFolders("root"),
        sheets=FakeSheet(),
        media=FakeMedia(),
        data_dir=tmp_path,
    )
    erp = ErpConfig(enabled=("expenses",), modules={"expenses": SETTINGS})
    expenses = module.build(erp, Roles(CFG.owner.profile, frozenset()), deps)
    return task_context(db_pool, expenses, NOW)


def _chat(
    db_pool: Pool,
    tmp_path: Path,
    *,
    sheet: FakeSheet,
    folders: FakeFolders,
    sender: str = OWNER,
    accounts: Sequence[dict[str, str]] = (BANK_PEN,),
) -> CatalogChat:
    deps = ModuleDeps(
        sunat=catalog_fake_sunat(),
        company_ruc=COMPANY_RUC,
        folders=folders,
        sheets=sheet,
        media=FakeMedia(),
        data_dir=tmp_path,
    )
    chat = CatalogChat(db_pool, tmp_path, "telegram", factories=FACTORIES, deps=deps, sender=sender)
    chat.erp_modules = {
        "expenses": {**SETTINGS, "itf_start": "01/11/2026"},
        "bank": {"accounts": list(accounts)},
    }
    return chat


async def _matched(
    db_pool: Pool,
    lines: Sequence[Line],
    *,
    code: str = "BA-PEN",
    year: int = 2026,
    month: int = 11,
    asks: dict[int, int] | None = None,
) -> None:
    total_in = sum((line.amount for line in lines if line.direction == "in"), Decimal("0.00"))
    total_out = sum((line.amount for line in lines if line.direction == "out"), Decimal("0.00"))
    read = Read(lines=tuple(lines), total_in=total_in, total_out=total_out, closing=-total_out)
    async with db_pool.connection() as conn:
        await bank_store.record_statement(
            conn,
            account_code=code,
            year=year,
            month=month,
            file_id="f1",
            file_name="2026-11.pdf",
            total_in=total_in,
            total_out=total_out,
            closing_balance=-total_out,
            filed_by="yo",
        )
        assert await bank_store.save_lines(conn, code, year, month, read)
        assert await bank_store.save_matches(conn, code, year, month, {}, asks=asks)
        await conn.commit()


async def _book_row(
    db_pool: Pool,
    *,
    day: date = DAY,
    out_pen: Decimal = Decimal("120.00"),
    concept: str = "Taxi centro",
    kind: str = "expense",
) -> int:
    async with db_pool.connection() as conn:
        cur = await conn.execute(
            "INSERT INTO expenses_book_rows (origin, idem_key, sheet_code, row_date, date_text, concept, "
            "out_pen, state, kind) VALUES ('owner', %s, 'BA', %s, 'x', %s, %s, 'present', %s) RETURNING id",
            (uuid4().hex, day, concept, out_pen, kind),
        )
        found = await cur.fetchone()
        assert found is not None
        await conn.commit()
        return int(found[0])


async def _stored(db_pool: Pool, key: bank_api.LineKey) -> tuple[Any, ...]:
    code, year, month, nn = key
    async with db_pool.connection() as conn:
        cur = await conn.execute(
            "SELECT answer, asked_at IS NOT NULL, book_row_id, asked_row_id FROM bank_lines "
            "WHERE account_code = %s AND year = %s AND month = %s AND nn = %s",
            (code, year, month, nn),
        )
        found = await cur.fetchone()
    assert found is not None
    return tuple(found)


async def _max_outbox(db_pool: Pool) -> int:
    async with db_pool.connection() as conn:
        cur = await conn.execute("SELECT coalesce(max(id), 0) FROM outbox")
        found = await cur.fetchone()
        assert found is not None
        return int(found[0])


async def _sent(db_pool: Pool, after_id: int) -> list[OutboundMessage]:
    async with db_pool.connection() as conn:
        cur = await conn.execute("SELECT payload_json FROM outbox WHERE id > %s ORDER BY id", (after_id,))
        return [OutboundMessage.model_validate(found[0]) for found in await cur.fetchall()]


def _texts(replies: Replies) -> list[tuple[str | None, str]]:
    return [(sent.rule_id, sent.text) for sent in replies]


async def test_pending_list_shows_ten_lines_and_the_more_line_at_eleven(
    db_pool: Pool, tmp_path: Path
) -> None:
    """R-G45, E-D742: the pending list counts every open line, shows ten and says how many remain."""
    chat = _chat(db_pool, tmp_path, sheet=FakeSheet(), folders=FakeFolders("root"))
    lines = tuple(
        Line(DAY, f"TRANSFERENCIA {index}", "out", Decimal(f"{index}.00")) for index in range(1, 12)
    )
    await _matched(db_pool, lines)

    replies = await chat.press("gas_pend")

    listed = "\n".join(
        f'· Banco A · 14/11/2026 · salida S/ {index}.00 · "TRANSFERENCIA {index}"' for index in range(1, 11)
    )
    assert _texts(replies)[0] == (
        "GA-037",
        f"Gastos · Movimientos pendientes (11):\n{listed}\n… y 1 más.",
    )
    assert replies[0].buttons == ()
    assert _texts(replies)[1] == ("GA-602", "Gastos\nElige el mes a responder:")
    assert [(button.id, button.title) for button in replies[1].buttons] == [
        ("gas_pend_2026-11", "Noviembre (11)"),
    ]
    assert replies[2].buttons[0].id == "gas_lin_x:BA-PEN:2026-11:1"


async def test_a_line_of_a_removed_account_is_counted_but_not_listed(db_pool: Pool, tmp_path: Path) -> None:
    """R-G45, E-D742: the count covers the bank module's lines, but only settings accounts are listed."""
    chat = _chat(db_pool, tmp_path, sheet=FakeSheet(), folders=FakeFolders("root"))
    await _matched(db_pool, (Line(DAY, "TRANSFERENCIA VIEJA", "out", Decimal("50.00")),), code="BA-OLD")
    await _matched(db_pool, (Line(DAY, "TRANSFERENCIA NUEVA", "out", Decimal("100.00")),))

    replies = await chat.press("gas_pend")

    assert _texts(replies)[0] == (
        "GA-037",
        "Gastos · Movimientos pendientes (2):\n"
        '· Banco A · 14/11/2026 · salida S/ 100.00 · "TRANSFERENCIA NUEVA"',
    )
    assert _texts(replies)[1] == ("GA-602", "Gastos\nElige el mes a responder:")
    assert [(button.id, button.title) for button in replies[1].buttons] == [
        ("gas_pend_2026-11", "Noviembre (1)"),
    ]
    assert replies[2].buttons[0].id == "gas_lin_x:BA-PEN:2026-11:1"


async def test_a_difference_without_its_row_is_stored_gone_and_the_line_asked(
    db_pool: Pool, tmp_path: Path
) -> None:
    """R-G45, E-D742: a difference whose book row is gone is stored gone and its line asked."""
    chat = _chat(db_pool, tmp_path, sheet=FakeSheet(), folders=FakeFolders("root"))
    row_id = await _book_row(db_pool)
    async with db_pool.connection() as conn:
        await conn.execute("UPDATE expenses_book_rows SET state = 'gone' WHERE id = %s", (row_id,))
        await conn.commit()
    await _matched(
        db_pool,
        (Line(DAY, "TAXI EJEMPLO", "out", Decimal("125.00")),),
        asks={1: row_id},
    )

    replies = await chat.press("gas_pend")

    assert replies[1].buttons[0].id == "gas_lin_x:BA-PEN:2026-11:1"
    assert await _stored(db_pool, ("BA-PEN", 2026, 11, 1)) == ("gone", True, None, row_id)


async def test_with_only_removed_account_lines_the_list_replies_ga_571(db_pool: Pool, tmp_path: Path) -> None:
    """R-G45, E-D742: with open lines only for removed accounts the pending list replies GA-571."""
    chat = _chat(db_pool, tmp_path, sheet=FakeSheet(), folders=FakeFolders("root"))
    await _matched(db_pool, (Line(DAY, "TRANSFERENCIA VIEJA", "out", Decimal("50.00")),), code="BA-OLD")

    replies = await chat.press("gas_pend")

    assert _texts(replies) == [("GA-571", "Gastos\nEsa pregunta ya no está abierta.")]


async def test_with_nothing_pending_the_list_replies_ga_571(db_pool: Pool, tmp_path: Path) -> None:
    """R-G45, E-D742: with nothing pending the screen replies GA-571 and sends nothing else."""
    chat = _chat(db_pool, tmp_path, sheet=FakeSheet(), folders=FakeFolders("root"))

    replies = await chat.press("gas_pend")

    assert _texts(replies) == [("GA-571", "Gastos\nEsa pregunta ya no está abierta.")]


async def test_a_difference_question_is_sent_again(db_pool: Pool, tmp_path: Path) -> None:
    """R-G45, E-D742: pressing the pending list sends each unanswered difference question again."""
    chat = _chat(db_pool, tmp_path, sheet=FakeSheet(), folders=FakeFolders("root"))
    row_id = await _book_row(db_pool)
    await _matched(
        db_pool,
        (Line(DAY, "TAXI EJEMPLO", "out", Decimal("125.00")),),
        asks={1: row_id},
    )

    replies = await chat.press("gas_pend")

    assert _texts(replies) == [
        (
            "GA-037",
            "Gastos · Movimientos pendientes (1):\n"
            '· Banco A · 14/11/2026 · salida S/ 125.00 · "TAXI EJEMPLO"',
        ),
        (
            "GA-037",
            "Gastos · Banco A · PEN · 14/11/2026\n"
            "Libro: Taxi centro, S/ 120.00. Banco: TAXI EJEMPLO, S/ 125.00.",
        ),
    ]
    assert [(button.id, button.title) for button in replies[1].buttons] == [
        ("gas_dfk_BA-PEN:2026-11:1", "Está bien"),
        ("gas_dfx_BA-PEN:2026-11:1", "Corregir"),
        ("gas_later", "Después"),
    ]


async def test_the_open_unknown_question_is_sent_again_and_the_periodic_pass_waits(
    db_pool: Pool, tmp_path: Path, env: ExpensesEnv, task: TaskContext
) -> None:
    """R-G45, E-D737, E-D742: the same asked line is sent again and the periodic pass sends nothing."""
    chat = _chat(db_pool, tmp_path, sheet=FakeSheet(), folders=FakeFolders("root"))
    await _matched(
        db_pool,
        (
            Line(DAY, "TRANSFERENCIA UNO", "out", Decimal("100.00")),
            Line(DAY, "TRANSFERENCIA DOS", "out", Decimal("200.00")),
        ),
    )
    async with db_pool.connection() as conn:
        await bank_api.mark_asked(conn, ("BA-PEN", 2026, 11, 1))
        await conn.commit()

    replies = await chat.press("gas_pend")

    assert len(replies) == 3
    assert replies[2].buttons[0].id == "gas_lin_x:BA-PEN:2026-11:1"
    assert await _stored(db_pool, ("BA-PEN", 2026, 11, 2)) == (None, False, None, None)
    before = await _max_outbox(db_pool)

    await unknown.ask_next(env, task)

    assert await _sent(db_pool, before) == []


async def test_pending_asks_the_first_never_asked_line_and_marks_it(
    db_pool: Pool, tmp_path: Path, env: ExpensesEnv, task: TaskContext
) -> None:
    """R-G45, E-D737, E-D742: the first never-asked line is asked and marked; the periodic pass waits."""
    chat = _chat(db_pool, tmp_path, sheet=FakeSheet(), folders=FakeFolders("root"))
    await _matched(
        db_pool,
        (
            Line(DAY, "TRANSFERENCIA UNO", "out", Decimal("100.00")),
            Line(DAY, "TRANSFERENCIA DOS", "out", Decimal("200.00")),
        ),
    )

    replies = await chat.press("gas_pend")

    assert len(replies) == 3
    assert replies[2].buttons[0].id == "gas_lin_x:BA-PEN:2026-11:1"
    assert await _stored(db_pool, ("BA-PEN", 2026, 11, 1)) == (None, True, None, None)
    assert await _stored(db_pool, ("BA-PEN", 2026, 11, 2)) == (None, False, None, None)
    before = await _max_outbox(db_pool)

    await unknown.ask_next(env, task)

    assert await _sent(db_pool, before) == []


async def test_the_unknown_question_goes_to_the_presser_only(db_pool: Pool, tmp_path: Path) -> None:
    """R-G45, E-D742: the pending list sends its unknown question only to the person who pressed it."""
    chat = _chat(db_pool, tmp_path, sheet=FakeSheet(), folders=FakeFolders("root"))
    await chat.ready()
    async with db_pool.connection() as conn:
        now = await store.db_now(conn)
        await store.grant(conn, SENDER, "admin", OWNER, now)
        await store.grant(conn, SENDER, "gastos", OWNER, now)
        await conn.commit()
    await _matched(db_pool, (Line(DAY, "TRANSFERENCIA EJEMPLO", "out", Decimal("100.00")),))
    before = await _max_outbox(db_pool)

    await chat.press("gas_pend")

    sent = await _sent(db_pool, before)
    assert [message.profile_id for message in sent] == [OWNER, OWNER, OWNER]
    assert sent[2].buttons[0].id == "gas_lin_x:BA-PEN:2026-11:1"


async def test_the_pending_list_offers_one_button_per_month_oldest_first(
    db_pool: Pool, tmp_path: Path
) -> None:
    """R-G45, E-D742: the pending list ends with the month prompt and its buttons, oldest month first."""
    chat = _chat(db_pool, tmp_path, sheet=FakeSheet(), folders=FakeFolders("root"))
    await _matched(
        db_pool,
        (Line(date(2026, 10, 3), "TRANSFERENCIA OCT", "out", Decimal("50.00")),),
        month=10,
    )
    await _matched(db_pool, (Line(DAY, "TRANSFERENCIA NOV", "out", Decimal("100.00")),))

    replies = await chat.press("gas_pend")

    assert _texts(replies)[0] == (
        "GA-037",
        "Gastos · Movimientos pendientes (2):\n"
        '· Banco A · 03/10/2026 · salida S/ 50.00 · "TRANSFERENCIA OCT"\n'
        '· Banco A · 14/11/2026 · salida S/ 100.00 · "TRANSFERENCIA NOV"',
    )
    assert replies[0].buttons == ()
    assert _texts(replies)[1] == ("GA-602", "Gastos\nElige el mes a responder:")
    assert [(button.id, button.title) for button in replies[1].buttons] == [
        ("gas_pend_2026-10", "Octubre (1)"),
        ("gas_pend_2026-11", "Noviembre (1)"),
    ]


async def test_pressing_a_month_asks_its_first_line_without_stamping_it(
    db_pool: Pool, tmp_path: Path
) -> None:
    """R-G45: a month button asks the first line of that month without stamping it or touching others."""
    chat = _chat(db_pool, tmp_path, sheet=FakeSheet(), folders=FakeFolders("root"))
    await _matched(
        db_pool,
        (
            Line(date(2026, 10, 3), "TRANSFERENCIA OCT UNO", "out", Decimal("50.00")),
            Line(date(2026, 10, 4), "TRANSFERENCIA OCT DOS", "out", Decimal("60.00")),
        ),
        month=10,
    )
    await _matched(
        db_pool,
        (
            Line(DAY, "TRANSFERENCIA NOV UNO", "out", Decimal("100.00")),
            Line(DAY, "TRANSFERENCIA NOV DOS", "out", Decimal("200.00")),
        ),
    )
    await chat.press("gas_pend")

    replies = await chat.press("gas_pend_2026-11")

    assert _texts(replies) == [
        (
            "GA-037",
            'Gastos · Banco A · PEN · 14/11/2026 · salida S/ 100.00\n"TRANSFERENCIA NOV UNO"\n¿Qué es?',
        )
    ]
    assert [button.id for button in replies[0].buttons] == [
        "gas_lin_x:BA-PEN:2026-11:1",
        "gas_lin_loan:BA-PEN:2026-11:1",
        "gas_lin_exp:BA-PEN:2026-11:1",
        "gas_lin_sale:BA-PEN:2026-11:1",
        "gas_lin_oth:BA-PEN:2026-11:1",
        "gas_lin_later:BA-PEN:2026-11:1",
        "gas_lin_skip:BA-PEN:2026-11:1",
    ]
    assert await _stored(db_pool, ("BA-PEN", 2026, 11, 1)) == (None, False, None, None)
    assert await _stored(db_pool, ("BA-PEN", 2026, 10, 1)) == (None, True, None, None)


async def test_a_month_with_no_open_line_replies_ga_571(db_pool: Pool, tmp_path: Path) -> None:
    """R-G45: a month with no unanswered unknown line replies GA-571."""
    chat = _chat(db_pool, tmp_path, sheet=FakeSheet(), folders=FakeFolders("root"))
    await _matched(db_pool, (Line(DAY, "TRANSFERENCIA NOV", "out", Decimal("100.00")),))

    replies = await chat.press("gas_pend_2026-10")

    assert _texts(replies) == [("GA-571", "Gastos\nEsa pregunta ya no está abierta.")]


async def test_answering_the_line_opened_by_a_month_stores_it_and_sends_no_new_question(
    db_pool: Pool, tmp_path: Path
) -> None:
    """R-G45, E-D797: answering a month's opened line stores it, keeps the stamp and sends no new question."""
    chat = _chat(db_pool, tmp_path, sheet=FakeSheet(), folders=FakeFolders("root"))
    await _matched(
        db_pool,
        (Line(date(2026, 10, 3), "TRANSFERENCIA OCT", "out", Decimal("50.00")),),
        month=10,
    )
    await _matched(db_pool, (Line(DAY, "TRANSFERENCIA NOV", "out", Decimal("100.00")),))
    await chat.press("gas_pend")
    await chat.press("gas_pend_2026-11")

    replies = await chat.press("gas_lin_exp:BA-PEN:2026-11:1")

    assert _texts(replies) == [("GA-595", "Gastos\nRegístralo en /gastos; después lo reconozco.")]
    assert await _stored(db_pool, ("BA-PEN", 2026, 11, 1)) == ("expense", False, None, None)
    assert await _stored(db_pool, ("BA-PEN", 2026, 10, 1)) == (None, True, None, None)


async def test_a_month_button_job_for_a_line_parked_meanwhile_replies_ga_571(
    db_pool: Pool, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """R-G45, E-D797: a month-button job whose line was parked between press and job replies GA-571."""
    chat = _chat(db_pool, tmp_path, sheet=FakeSheet(), folders=FakeFolders("root"))
    await _matched(db_pool, (Line(DAY, "TRANSFERENCIA NOV", "out", Decimal("100.00")),))
    await chat.ready()
    deferred: list[tuple[AfterCommit, Any, Sequence[Any], str | None]] = []
    original = AfterCommit.start

    def defer(self: AfterCommit, module: Any, jobs: Sequence[Any], marker: str | None = None) -> None:
        deferred.append((self, module, jobs, marker))

    monkeypatch.setattr(AfterCommit, "start", defer)
    await chat.press("gas_pend_2026-11")
    async with db_pool.connection() as conn:
        assert await bank_api.answer_line(conn, ("BA-PEN", 2026, 11, 1), "later")
        await conn.commit()
    before = await _max_outbox(db_pool)

    assert len(deferred) == 1
    for after, owner, jobs, marker in deferred:
        original(after, owner, jobs, marker)
        await after.settle()

    sent = await _sent(db_pool, before)
    assert [(message.rule_id, message.text) for message in sent] == [
        ("GA-571", "Gastos\nEsa pregunta ya no está abierta.")
    ]


async def test_skip_asks_the_next_line_of_the_month_and_stores_nothing(db_pool: Pool, tmp_path: Path) -> None:
    """R-G45: Saltar asks the next line of the same month and leaves the skipped line unstored."""
    chat = _chat(db_pool, tmp_path, sheet=FakeSheet(), folders=FakeFolders("root"))
    await _matched(
        db_pool,
        (
            Line(DAY, "TRANSFERENCIA NOV UNO", "out", Decimal("100.00")),
            Line(DAY, "TRANSFERENCIA NOV DOS", "out", Decimal("200.00")),
        ),
    )
    before = await _stored(db_pool, ("BA-PEN", 2026, 11, 1))

    replies = await chat.press("gas_lin_skip:BA-PEN:2026-11:1")

    assert _texts(replies) == [
        (
            "GA-037",
            'Gastos · Banco A · PEN · 14/11/2026 · salida S/ 200.00\n"TRANSFERENCIA NOV DOS"\n¿Qué es?',
        )
    ]
    assert replies[0].buttons[0].id == "gas_lin_x:BA-PEN:2026-11:2"
    assert await _stored(db_pool, ("BA-PEN", 2026, 11, 1)) == before
    assert await _stored(db_pool, ("BA-PEN", 2026, 11, 2)) == (None, False, None, None)


async def test_skip_on_the_last_line_of_the_month_wraps_to_the_first(db_pool: Pool, tmp_path: Path) -> None:
    """R-G45: Saltar on the last line of its month wraps to the first line of that month."""
    chat = _chat(db_pool, tmp_path, sheet=FakeSheet(), folders=FakeFolders("root"))
    await _matched(
        db_pool,
        (
            Line(DAY, "TRANSFERENCIA NOV UNO", "out", Decimal("100.00")),
            Line(DAY, "TRANSFERENCIA NOV DOS", "out", Decimal("200.00")),
        ),
    )

    replies = await chat.press("gas_lin_skip:BA-PEN:2026-11:2")

    assert _texts(replies) == [
        (
            "GA-037",
            'Gastos · Banco A · PEN · 14/11/2026 · salida S/ 100.00\n"TRANSFERENCIA NOV UNO"\n¿Qué es?',
        )
    ]
    assert replies[0].buttons[0].id == "gas_lin_x:BA-PEN:2026-11:1"


async def test_skip_on_the_only_line_of_its_month_replies_ga_603(db_pool: Pool, tmp_path: Path) -> None:
    """R-G45: Saltar on the only line of its month replies GA-603 and stores nothing."""
    chat = _chat(db_pool, tmp_path, sheet=FakeSheet(), folders=FakeFolders("root"))
    await _matched(
        db_pool,
        (Line(date(2026, 10, 3), "TRANSFERENCIA OCT", "out", Decimal("50.00")),),
        month=10,
    )
    await _matched(db_pool, (Line(DAY, "TRANSFERENCIA NOV", "out", Decimal("100.00")),))
    before = await _stored(db_pool, ("BA-PEN", 2026, 11, 1))

    replies = await chat.press("gas_lin_skip:BA-PEN:2026-11:1")

    assert _texts(replies) == [("GA-603", "Gastos\nNo hay más movimientos de ese mes.")]
    assert await _stored(db_pool, ("BA-PEN", 2026, 11, 1)) == before


@pytest.mark.parametrize("arg", ["gas_pend_2026-13", "gas_pend_x"])
async def test_bad_month_arg_replies_nothing(db_pool: Pool, tmp_path: Path, arg: str) -> None:
    """R-G45: a pending month argument with an impossible month or a bad shape replies nothing."""
    chat = _chat(db_pool, tmp_path, sheet=FakeSheet(), folders=FakeFolders("root"))
    await _matched(db_pool, (Line(DAY, "TRANSFERENCIA NOV", "out", Decimal("100.00")),))

    replies = await chat.press(arg)

    assert list(replies) == []


async def test_seven_months_offer_only_the_six_oldest_month_buttons(db_pool: Pool, tmp_path: Path) -> None:
    """R-G45: seven pending months give exactly six month buttons, the oldest six."""
    chat = _chat(db_pool, tmp_path, sheet=FakeSheet(), folders=FakeFolders("root"))
    for month in range(1, 8):
        await _matched(
            db_pool,
            (Line(date(2026, month, 3), f"TRANSFERENCIA MES {month}", "out", Decimal("10.00")),),
            month=month,
        )

    replies = await chat.press("gas_pend")

    assert _texts(replies)[1] == ("GA-602", "Gastos\nElige el mes a responder:")
    assert [(button.id, button.title) for button in replies[1].buttons] == [
        ("gas_pend_2026-01", "Enero (1)"),
        ("gas_pend_2026-02", "Febrero (1)"),
        ("gas_pend_2026-03", "Marzo (1)"),
        ("gas_pend_2026-04", "Abril (1)"),
        ("gas_pend_2026-05", "Mayo (1)"),
        ("gas_pend_2026-06", "Junio (1)"),
    ]


async def test_a_list_with_only_a_difference_question_has_no_month_prompt(
    db_pool: Pool, tmp_path: Path
) -> None:
    """R-G45: a list with only a difference question sends no month prompt."""
    chat = _chat(db_pool, tmp_path, sheet=FakeSheet(), folders=FakeFolders("root"))
    row_id = await _book_row(db_pool)
    await _matched(
        db_pool,
        (Line(DAY, "TAXI EJEMPLO", "out", Decimal("125.00")),),
        asks={1: row_id},
    )

    replies = await chat.press("gas_pend")

    assert len(replies) == 2
    assert [reply.rule_id for reply in replies] == ["GA-037", "GA-037"]
    assert not any(button.id.startswith("gas_pend_") for reply in replies for button in reply.buttons)


async def test_skip_on_a_line_answered_meanwhile_replies_ga_571(db_pool: Pool, tmp_path: Path) -> None:
    """R-G45: Saltar on a line answered meanwhile replies GA-571 and stores nothing."""
    chat = _chat(db_pool, tmp_path, sheet=FakeSheet(), folders=FakeFolders("root"))
    await _matched(
        db_pool,
        (
            Line(DAY, "TRANSFERENCIA UNO", "out", Decimal("100.00")),
            Line(DAY, "TRANSFERENCIA DOS", "out", Decimal("200.00")),
        ),
    )
    async with db_pool.connection() as conn:
        assert await bank_api.answer_line(conn, ("BA-PEN", 2026, 11, 1), "other", counterpart="Ana")
        await conn.commit()

    replies = await chat.press("gas_lin_skip:BA-PEN:2026-11:1")

    assert _texts(replies) == [("GA-571", "Gastos\nEsa pregunta ya no está abierta.")]
    assert await _stored(db_pool, ("BA-PEN", 2026, 11, 1)) == ("other", False, None, None)
    assert await _stored(db_pool, ("BA-PEN", 2026, 11, 2)) == (None, False, None, None)


async def _capture_row(db_pool: Pool, key: bank_api.LineKey) -> None:
    """Store an asked captured receipt whose proposed payment is the line ``key``."""
    row = capture_store.Captured(
        invoice_id=1,
        state="asked",
        sender=OWNER,
        ruc="20000000001",
        issuer_name="Restaurante Ejemplo S.A.C.",
        kind="factura",
        doc="F001-45",
        total=Decimal("100.00"),
        currency="PEN",
        issued_on=DAY,
        person=OWNER,
        line=key,
    )
    async with db_pool.connection() as conn:
        await capture_store.save(conn, row)
        await conn.commit()


_NOV_LINES = (
    Line(DAY, "TRANSFERENCIA NOV UNO", "out", Decimal("100.00")),
    Line(DAY, "TRANSFERENCIA NOV DOS", "out", Decimal("200.00")),
    Line(DAY, "TRANSFERENCIA NOV TRES", "out", Decimal("300.00")),
)


async def test_the_pending_list_asks_the_line_after_one_a_receipt_holds(
    db_pool: Pool, tmp_path: Path
) -> None:
    """R-G58, R-G45: the pending list still shows a held line, counts the rest and asks the next one."""
    chat = _chat(db_pool, tmp_path, sheet=FakeSheet(), folders=FakeFolders("root"))
    await _matched(db_pool, _NOV_LINES[:2])
    await _capture_row(db_pool, ("BA-PEN", 2026, 11, 1))

    replies = await chat.press("gas_pend")

    assert _texts(replies)[0][1].startswith("Gastos · Movimientos pendientes (2):")
    assert [(button.id, button.title) for button in replies[1].buttons] == [
        ("gas_pend_2026-11", "Noviembre (1)"),
    ]
    assert replies[2].buttons[0].id == "gas_lin_x:BA-PEN:2026-11:2"
    assert await _stored(db_pool, ("BA-PEN", 2026, 11, 1)) == (None, False, None, None)


async def test_the_pending_list_asks_nothing_when_a_receipt_holds_the_only_line(
    db_pool: Pool, tmp_path: Path
) -> None:
    """R-G58, R-G45: a held line answered expense is listed, with no month button and no question."""
    chat = _chat(db_pool, tmp_path, sheet=FakeSheet(), folders=FakeFolders("root"))
    await _matched(db_pool, _NOV_LINES[:1])
    async with db_pool.connection() as conn:
        assert await bank_api.answer_line(conn, ("BA-PEN", 2026, 11, 1), "expense")
        await conn.commit()
    await _capture_row(db_pool, ("BA-PEN", 2026, 11, 1))

    replies = await chat.press("gas_pend")

    assert [rule_id for rule_id, _ in _texts(replies)] == ["GA-037"]
    assert replies[0].buttons == ()


async def test_a_month_button_asks_the_line_after_one_a_receipt_holds(db_pool: Pool, tmp_path: Path) -> None:
    """R-G58, R-G45: a month button skips the line a receipt holds and asks the next of that month."""
    chat = _chat(db_pool, tmp_path, sheet=FakeSheet(), folders=FakeFolders("root"))
    await _matched(db_pool, _NOV_LINES[:2])
    await _capture_row(db_pool, ("BA-PEN", 2026, 11, 1))

    replies = await chat.press("gas_pend_2026-11")

    assert [rule_id for rule_id, _ in _texts(replies)] == ["GA-037"]
    assert replies[0].buttons[0].id == "gas_lin_x:BA-PEN:2026-11:2"


async def test_skip_passes_over_a_line_a_receipt_holds(db_pool: Pool, tmp_path: Path) -> None:
    """R-G58, R-G45: Saltar never lands on a held line; it asks the one after it."""
    chat = _chat(db_pool, tmp_path, sheet=FakeSheet(), folders=FakeFolders("root"))
    await _matched(db_pool, _NOV_LINES)
    await _capture_row(db_pool, ("BA-PEN", 2026, 11, 2))

    replies = await chat.press("gas_lin_skip:BA-PEN:2026-11:1")

    assert [rule_id for rule_id, _ in _texts(replies)] == ["GA-037"]
    assert replies[0].buttons[0].id == "gas_lin_x:BA-PEN:2026-11:3"
