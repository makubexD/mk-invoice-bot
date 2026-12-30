"""R-G45: asking one unknown bank line at a time and remembering the answers."""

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

from integration.catalog_db import COMPANY_RUC, catalog_fake_sunat
from integration.expenses_db import clear_expenses
from integration.expenses_fakes import SETTINGS, FakeFolders, FakeMedia, FakeSheet
from integration.task_context import CFG, task_context
from invoicebot.channels.base import OutboundMessage
from invoicebot.kernel.access import Roles
from invoicebot.kernel.config import ErpConfig
from invoicebot.kernel.registry import TaskContext, TaskDegraded
from invoicebot.kernel.storage import StorageRefused
from invoicebot.kernel.wiring import ModuleDeps
from invoicebot.modules.bank import api as bank_api
from invoicebot.modules.bank import store as bank_store
from invoicebot.modules.bank.lines import Line, Read
from invoicebot.modules.expenses import capture_store, module, reconcile, sync, unknown
from invoicebot.modules.expenses.records import ExpensesEnv
from invoicebot.modules.expenses.settings import ExpenseSettings

pytestmark = pytest.mark.asyncio(loop_scope="session")

NOW = datetime(2026, 11, 14, 15, 0, tzinfo=UTC)
OWNER = CFG.owner.profile
BANK_PEN = {"code": "BA-PEN", "name": "Banco A", "currency": "PEN", "sheet_code": "BA"}
DAY = date(2026, 11, 14)


@pytest_asyncio.fixture(autouse=True, loop_scope="session")
async def _no_expenses(db_pool: Any) -> AsyncIterator[None]:
    async with db_pool.connection() as conn:
        await clear_expenses(conn)
        await conn.execute("DELETE FROM k_grants")
        await conn.execute(
            "INSERT INTO k_people (profile_id, display_name, source, active, created_at) "
            "VALUES (%s, %s, 'config', true, %s) "
            "ON CONFLICT (profile_id) DO UPDATE SET active = true",
            (OWNER, "Dueño", NOW),
        )
        await conn.commit()
    yield
    async with db_pool.connection() as conn:
        await clear_expenses(conn)


def _settings(**changes: Any) -> ExpenseSettings:
    return ExpenseSettings.model_validate(
        {**SETTINGS, "accounts": [BANK_PEN], "itf_start": "01/11/2026", **changes}
    )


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
def task(db_pool: Any, tmp_path: Path) -> TaskContext:
    deps = ModuleDeps(
        sunat=catalog_fake_sunat(),
        company_ruc=COMPANY_RUC,
        folders=FakeFolders("root"),
        sheets=FakeSheet(),
        media=FakeMedia(),
        data_dir=tmp_path,
    )
    erp = ErpConfig(enabled=("expenses",), modules={"expenses": SETTINGS})
    expenses = module.build(erp, Roles(OWNER, frozenset()), deps)
    return task_context(db_pool, expenses, NOW)


async def _statement(db_pool: Any, code: str, year: int, month: int, lines: Sequence[Line]) -> None:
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
        await conn.commit()


async def _matched(
    db_pool: Any,
    code: str,
    year: int,
    month: int,
    lines: Sequence[Line],
    *,
    asks: dict[int, int] | None = None,
) -> None:
    await _statement(db_pool, code, year, month, lines)
    async with db_pool.connection() as conn:
        assert await bank_store.save_matches(conn, code, year, month, {}, asks=asks)
        await conn.commit()


async def _book_row(
    db_pool: Any,
    *,
    day: date = DAY,
    out_pen: Decimal = Decimal("100.00"),
    concept: str = "Pago",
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


async def _max_outbox(db_pool: Any) -> int:
    async with db_pool.connection() as conn:
        cur = await conn.execute("SELECT coalesce(max(id), 0) FROM outbox")
        found = await cur.fetchone()
        assert found is not None
        return int(found[0])


async def _sent(db_pool: Any, after_id: int) -> list[OutboundMessage]:
    async with db_pool.connection() as conn:
        cur = await conn.execute("SELECT payload_json FROM outbox WHERE id > %s ORDER BY id", (after_id,))
        return [OutboundMessage.model_validate(found[0]) for found in await cur.fetchall()]


async def _stored(db_pool: Any, key: bank_api.LineKey) -> tuple[Any, ...]:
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


async def _link(db_pool: Any, key: bank_api.LineKey, row_id: int) -> None:
    async with db_pool.connection() as conn:
        assert await bank_api.link_line(conn, key, row_id)
        await conn.commit()


async def test_first_open_line_is_asked_once_and_a_second_call_sends_nothing(
    db_pool: Any, env: ExpensesEnv, task: TaskContext
) -> None:
    """R-G45, E-D737: the first open line is asked with seven buttons; a second pass waits."""
    await _matched(
        db_pool,
        "BA-PEN",
        2026,
        11,
        (
            Line(DAY, "TRANSFERENCIA EJEMPLO", "out", Decimal("100.00")),
            Line(DAY, "DEPOSITO EJEMPLO", "in", Decimal("50.00")),
        ),
    )
    before = await _max_outbox(db_pool)

    await unknown.ask_next(env, task)

    [question] = await _sent(db_pool, before)
    assert question.profile_id == OWNER
    assert question.text == (
        'Gastos · Banco A · PEN · 14/11/2026 · salida S/ 100.00\n"TRANSFERENCIA EJEMPLO"\n¿Qué es?'
    )
    assert [(button.id, button.title) for button in question.buttons] == [
        ("gas_lin_x:BA-PEN:2026-11:1", "Cambio de moneda"),
        ("gas_lin_loan:BA-PEN:2026-11:1", "Préstamo de socio"),
        ("gas_lin_exp:BA-PEN:2026-11:1", "Es un gasto"),
        ("gas_lin_sale:BA-PEN:2026-11:1", "Cobro de cliente"),
        ("gas_lin_oth:BA-PEN:2026-11:1", "Otro"),
        ("gas_lin_later:BA-PEN:2026-11:1", "Después"),
        ("gas_lin_skip:BA-PEN:2026-11:1", "Saltar"),
    ]
    assert await _stored(db_pool, ("BA-PEN", 2026, 11, 1)) == (None, True, None, None)
    assert await _stored(db_pool, ("BA-PEN", 2026, 11, 2)) == (None, False, None, None)

    before = await _max_outbox(db_pool)
    await unknown.ask_next(env, task)
    assert await _sent(db_pool, before) == []


async def test_itf_and_fee_lines_become_skip_and_the_next_line_is_asked(
    db_pool: Any, env: ExpensesEnv, task: TaskContext
) -> None:
    """R-G45, E-D736: ITF and fee lines are marked skip before the first other line is asked."""
    await _matched(
        db_pool,
        "BA-PEN",
        2026,
        11,
        (
            Line(DAY, "IMPUESTO ITF", "out", Decimal("0.10")),
            Line(DAY, "COMISION MANTENIMIENTO", "out", Decimal("12.50")),
            Line(DAY, "TRANSFERENCIA EJEMPLO", "out", Decimal("100.00")),
        ),
    )
    before = await _max_outbox(db_pool)

    await unknown.ask_next(env, task)

    [question] = await _sent(db_pool, before)
    assert question.buttons[0].id == "gas_lin_x:BA-PEN:2026-11:3"
    assert await _stored(db_pool, ("BA-PEN", 2026, 11, 1)) == ("skip", False, None, None)
    assert await _stored(db_pool, ("BA-PEN", 2026, 11, 2)) == ("skip", False, None, None)
    assert await _stored(db_pool, ("BA-PEN", 2026, 11, 3)) == (None, True, None, None)


async def test_difference_lines_are_left_alone(db_pool: Any, env: ExpensesEnv, task: TaskContext) -> None:
    """R-G45, E-D736: a line with a difference question is neither asked nor marked skip."""
    first, second = await _book_row(db_pool), await _book_row(db_pool)
    await _matched(
        db_pool,
        "BA-PEN",
        2026,
        11,
        (
            Line(DAY, "TRANSFERENCIA EJEMPLO", "out", Decimal("100.00")),
            Line(DAY, "IMPUESTO ITF", "out", Decimal("0.10")),
        ),
        asks={1: first, 2: second},
    )
    before = await _max_outbox(db_pool)

    await unknown.ask_next(env, task)

    assert await _sent(db_pool, before) == []
    assert await _stored(db_pool, ("BA-PEN", 2026, 11, 1)) == (None, False, None, first)
    assert await _stored(db_pool, ("BA-PEN", 2026, 11, 2)) == (None, False, None, second)


async def test_with_nobody_holding_both_areas_nothing_is_sent_or_marked(
    db_pool: Any,
    env: ExpensesEnv,
    task: TaskContext,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """R-G45, E-D736: with nobody holding admin and gastos no question is sent and nothing is marked."""

    async def nobody(*_args: Any) -> list[str]:
        return []

    monkeypatch.setattr(reconcile, "question_holders", nobody)
    await _matched(
        db_pool,
        "BA-PEN",
        2026,
        11,
        (Line(DAY, "TRANSFERENCIA EJEMPLO", "out", Decimal("100.00")),),
    )
    before = await _max_outbox(db_pool)

    await unknown.ask_next(env, task)

    assert await _sent(db_pool, before) == []
    assert await _stored(db_pool, ("BA-PEN", 2026, 11, 1)) == (None, False, None, None)


async def test_a_second_statement_waits_while_one_question_is_open(
    db_pool: Any, env: ExpensesEnv, task: TaskContext
) -> None:
    """R-G45, E-D737: over all statements only one unanswered line is asked at a time."""
    await _matched(
        db_pool,
        "BA-PEN",
        2026,
        11,
        (Line(DAY, "TRANSFERENCIA UNO", "out", Decimal("100.00")),),
    )
    await _matched(
        db_pool,
        "BA-PEN",
        2026,
        12,
        (Line(date(2026, 12, 2), "TRANSFERENCIA DOS", "out", Decimal("200.00")),),
    )
    before = await _max_outbox(db_pool)

    await unknown.ask_next(env, task)

    [question] = await _sent(db_pool, before)
    assert question.buttons[0].id == "gas_lin_x:BA-PEN:2026-11:1"
    assert await _stored(db_pool, ("BA-PEN", 2026, 12, 1)) == (None, False, None, None)

    before = await _max_outbox(db_pool)
    await unknown.ask_next(env, task)
    assert await _sent(db_pool, before) == []
    assert await _stored(db_pool, ("BA-PEN", 2026, 12, 1)) == (None, False, None, None)


async def test_a_linked_asked_line_frees_the_queue(db_pool: Any, env: ExpensesEnv, task: TaskContext) -> None:
    """R-G45, E-D737: linking an asked line lets the next line be asked."""
    await _matched(
        db_pool,
        "BA-PEN",
        2026,
        11,
        (
            Line(DAY, "TRANSFERENCIA UNO", "out", Decimal("100.00")),
            Line(DAY, "TRANSFERENCIA DOS", "out", Decimal("200.00")),
        ),
    )
    await unknown.ask_next(env, task)
    await _link(db_pool, ("BA-PEN", 2026, 11, 1), 501)
    before = await _max_outbox(db_pool)

    await unknown.ask_next(env, task)

    [question] = await _sent(db_pool, before)
    assert question.buttons[0].id == "gas_lin_x:BA-PEN:2026-11:2"
    assert await _stored(db_pool, ("BA-PEN", 2026, 11, 1)) == (None, True, 501, None)
    assert await _stored(db_pool, ("BA-PEN", 2026, 11, 2)) == (None, True, None, None)


async def test_an_open_question_on_a_removed_account_does_not_stop_the_next_line(
    db_pool: Any, env: ExpensesEnv, task: TaskContext
) -> None:
    """R-G45, E-D737: an asked line of an account outside the settings does not block the queue."""
    await _matched(
        db_pool,
        "BA-OLD",
        2026,
        11,
        (Line(DAY, "TRANSFERENCIA VIEJA", "out", Decimal("50.00")),),
    )
    await _matched(
        db_pool,
        "BA-PEN",
        2026,
        11,
        (Line(DAY, "TRANSFERENCIA NUEVA", "out", Decimal("100.00")),),
    )
    async with db_pool.connection() as conn:
        await bank_api.mark_asked(conn, ("BA-OLD", 2026, 11, 1))
        await conn.commit()
    before = await _max_outbox(db_pool)

    await unknown.ask_next(env, task)

    [question] = await _sent(db_pool, before)
    assert "TRANSFERENCIA NUEVA" in question.text
    assert question.buttons[0].id == "gas_lin_x:BA-PEN:2026-11:1"


async def test_a_gone_line_is_asked(db_pool: Any, env: ExpensesEnv, task: TaskContext) -> None:
    """R-G45, E-D737: a line whose difference answer was gone is asked as an unknown line."""
    await _matched(
        db_pool,
        "BA-PEN",
        2026,
        11,
        (Line(DAY, "TRANSFERENCIA EJEMPLO", "out", Decimal("100.00")),),
        asks={1: 501},
    )
    async with db_pool.connection() as conn:
        assert await bank_api.answer_difference(conn, "BA-PEN", 2026, 11, 1, "gone")
        await conn.commit()
    before = await _max_outbox(db_pool)

    await unknown.ask_next(env, task)

    [question] = await _sent(db_pool, before)
    assert question.buttons[0].id == "gas_lin_x:BA-PEN:2026-11:1"
    assert await _stored(db_pool, ("BA-PEN", 2026, 11, 1)) == ("gone", True, None, 501)


async def test_a_remembered_description_offers_ga_581_and_other_direction_does_not(
    db_pool: Any, env: ExpensesEnv, task: TaskContext
) -> None:
    """R-G45, E-D741: digits do not break the remembered key, the direction does."""
    await _matched(
        db_pool,
        "BA-PEN",
        2026,
        10,
        (Line(date(2026, 10, 14), "TRANSFERENCIA 123", "out", Decimal("100.00")),),
    )
    async with db_pool.connection() as conn:
        assert await bank_api.answer_line(
            conn, ("BA-PEN", 2026, 10, 1), "loan", counterpart="Ana", row_id=901
        )
        await conn.commit()
    day = date(2026, 11, 20)
    await _matched(
        db_pool,
        "BA-PEN",
        2026,
        11,
        (
            Line(day, "TRANSFERENCIA 456", "out", Decimal("100.00")),
            Line(day, "TRANSFERENCIA 456", "in", Decimal("100.00")),
        ),
    )
    before = await _max_outbox(db_pool)

    await unknown.ask_next(env, task)

    [question] = await _sent(db_pool, before)
    assert question.text == (
        "Gastos · Banco A · PEN · 20/11/2026 · salida S/ 100.00\n"
        '"TRANSFERENCIA 456"\nLa vez pasada: préstamo de socio -- Ana.'
    )
    assert [(button.id, button.title) for button in question.buttons] == [
        ("gas_lin_again:BA-PEN:2026-11:1", "Préstamo de socio"),
        ("gas_lin_ask:BA-PEN:2026-11:1", "Otra cosa"),
        ("gas_lin_later:BA-PEN:2026-11:1", "Después"),
    ]

    await _link(db_pool, ("BA-PEN", 2026, 11, 1), 902)
    before = await _max_outbox(db_pool)
    await unknown.ask_next(env, task)

    [other] = await _sent(db_pool, before)
    assert other.text == (
        'Gastos · Banco A · PEN · 20/11/2026 · entrada S/ 100.00\n"TRANSFERENCIA 456"\n¿Qué es?'
    )
    assert [button.id for button in other.buttons] == [
        "gas_lin_x:BA-PEN:2026-11:2",
        "gas_lin_loan:BA-PEN:2026-11:2",
        "gas_lin_exp:BA-PEN:2026-11:2",
        "gas_lin_sale:BA-PEN:2026-11:2",
        "gas_lin_oth:BA-PEN:2026-11:2",
        "gas_lin_later:BA-PEN:2026-11:2",
        "gas_lin_skip:BA-PEN:2026-11:2",
    ]


PHONE_OLD = "TELE000123456789 BPI 111-023 654321 10:15 BMO123 4701"
PHONE_NEW = "TELE000123456789 BPI 111-023 987654 09:40 BMOB45 4701"


async def _answered_other(db_pool: Any, description: str, name: str, direction: str = "out") -> None:
    await _matched(
        db_pool, "BA-PEN", 2026, 10, (Line(date(2026, 10, 14), description, direction, Decimal("45.00")),)
    )
    async with db_pool.connection() as conn:
        assert await bank_api.answer_line(
            conn, ("BA-PEN", 2026, 10, 1), "other", counterpart=name, row_id=901
        )
        await conn.commit()


async def test_a_line_with_a_known_payee_code_is_proposed_with_its_name(
    db_pool: Any, env: ExpensesEnv, task: TaskContext
) -> None:
    """E-D883: the same payee code with other terminal codes is proposed as the typed name."""
    await _answered_other(db_pool, PHONE_OLD, "Pago celular")
    await _matched(
        db_pool, "BA-PEN", 2026, 12, (Line(date(2026, 12, 3), PHONE_NEW, "out", Decimal("47.50")),)
    )
    before = await _max_outbox(db_pool)

    await unknown.ask_next(env, task)

    [question] = await _sent(db_pool, before)
    assert question.text.endswith(f'"{PHONE_NEW}"\nEs Pago celular (S/ 47.50). ¿Lo anoto?')
    assert [(button.id, button.title) for button in question.buttons] == [
        ("gas_lin_again:BA-PEN:2026-12:1", "Sí"),
        ("gas_lin_ask:BA-PEN:2026-12:1", "No es eso"),
        ("gas_lin_later:BA-PEN:2026-12:1", "Después"),
    ]


async def test_a_newer_answer_with_the_same_payee_code_stops_the_proposal(db_pool: Any) -> None:
    """E-D883: the latest answer with the code decides; a newer loan beats an older name."""
    await _answered_other(db_pool, PHONE_OLD, "Pago celular")
    await _matched(
        db_pool, "BA-PEN", 2026, 11, (Line(date(2026, 11, 5), PHONE_OLD, "out", Decimal("45.00")),)
    )
    async with db_pool.connection() as conn:
        assert await bank_api.answer_line(
            conn, ("BA-PEN", 2026, 11, 1), "loan", counterpart="Ana", row_id=902
        )
        await conn.commit()
        assert await unknown.payee_name(conn, "out", PHONE_NEW) is None


@pytest.mark.parametrize(
    ("old", "new", "direction"),
    [
        ("TRAN.CTAS.TERC.BM BPI 111", "TRAN.CTAS.TERC.BM BPI 222", "out"),
        ("BCO.NACI00000000000000 BPI 111", "BCO.NACI00000000000000 BPI 222", "out"),
        ("SUNA123456789012 PAGO", "SUNA210987654321 PAGO", "out"),
        (PHONE_OLD, PHONE_NEW, "in"),
    ],
)
async def test_payee_name_is_none_without_an_exact_code_of_the_same_direction(
    db_pool: Any, old: str, new: str, direction: str
) -> None:
    """E-D883: a generic transfer text, an all-zero code, other digits or the other direction never match."""
    await _answered_other(db_pool, old, "Cliente")
    async with db_pool.connection() as conn:
        assert await unknown.payee_name(conn, direction, new) is None


@pytest.mark.parametrize(
    ("answer", "expected"),
    [
        ("exchange", (None, "cambio de moneda", "Cambio de moneda")),
        ("exchange_own", (None, "cambio de moneda entre tus cuentas", "Cambio de moneda")),
        ("loan", ("Ana", "préstamo de socio -- Ana", "Préstamo de socio")),
        ("other", ("Taller", "Taller", "Otro")),
    ],
)
async def test_a_remembered_answer_shows_its_piece_and_wording(
    db_pool: Any, env: ExpensesEnv, task: TaskContext, answer: str, expected: tuple[str | None, str, str]
) -> None:
    """R-G45, E-D741: GA-581 names the remembered answer and the button title is its piece."""
    counterpart, said, title = expected
    await _matched(
        db_pool,
        "BA-PEN",
        2026,
        10,
        (Line(date(2026, 10, 14), "TRANSFERENCIA 123", "out", Decimal("100.00")),),
    )
    async with db_pool.connection() as conn:
        assert await bank_api.answer_line(
            conn,
            ("BA-PEN", 2026, 10, 1),
            answer,
            counterpart=counterpart,
            row_id=901,
        )
        await conn.commit()
    await _matched(
        db_pool,
        "BA-PEN",
        2026,
        11,
        (Line(DAY, "TRANSFERENCIA 456", "out", Decimal("100.00")),),
    )
    before = await _max_outbox(db_pool)

    await unknown.ask_next(env, task)

    [question] = await _sent(db_pool, before)
    assert question.text == (
        f'Gastos · Banco A · PEN · 14/11/2026 · salida S/ 100.00\n"TRANSFERENCIA 456"\nLa vez pasada: {said}.'
    )
    assert [(button.id, button.title) for button in question.buttons] == [
        ("gas_lin_again:BA-PEN:2026-11:1", title),
        ("gas_lin_ask:BA-PEN:2026-11:1", "Otra cosa"),
        ("gas_lin_later:BA-PEN:2026-11:1", "Después"),
    ]


async def test_the_button_id_builder_and_parser_are_strict() -> None:
    """R-G45: the button ids round-trip and malformed choices or keys are refused."""
    key = ("BA-PEN", 2026, 11, 7)
    assert unknown.button_id("x", key) == "gas_lin_x:BA-PEN:2026-11:7"
    assert unknown.button_id("again", key) == "gas_lin_again:BA-PEN:2026-11:7"
    assert unknown.parse_choice("xo:BA-PEN:2026-11:7") == ("xo", key)
    assert unknown.parse_choice("ask:BA-PEN:2026-11:7") == ("ask", key)
    assert unknown.parse_choice("bad:BA-PEN:2026-11:7") is None
    assert unknown.parse_choice("x:ba-pen:2026-11:7") is None
    assert unknown.parse_choice("x:BA-PEN:2026-11") is None
    assert unknown.parse_choice("x:BA-PEN:2026-11:7extra") is None


async def test_memory_key_keeps_only_letters_casefolded_with_single_spaces() -> None:
    """E-D741: the remembered key is the direction and the description's letters, casefolded."""
    assert unknown.memory_key("out", "  Transferencia  124 – PÉREZ ") == ("out", "transferencia pérez")
    assert unknown.memory_key("out", "123 / --") == ("out", "")


async def test_a_book_row_added_after_matching_links_the_line_and_asks_nothing(
    db_pool: Any, env: ExpensesEnv, task: TaskContext
) -> None:
    """R-G45, E-D740: a book row added after matching takes its open line without a question."""
    await _matched(
        db_pool,
        "BA-PEN",
        2026,
        11,
        (Line(DAY, "TRANSFERENCIA EJEMPLO", "out", Decimal("100.00")),),
    )
    row_id = await _book_row(db_pool)
    before = await _max_outbox(db_pool)

    await unknown.run(env, task)

    assert await _sent(db_pool, before) == []
    assert await _stored(db_pool, ("BA-PEN", 2026, 11, 1)) == (None, False, row_id, None)


async def test_a_line_answered_expense_is_linked_by_a_later_row(
    db_pool: Any, env: ExpensesEnv, task: TaskContext
) -> None:
    """R-G45, E-D738, E-D740: a line answered expense is still linked when its row arrives later."""
    await _matched(
        db_pool,
        "BA-PEN",
        2026,
        11,
        (Line(DAY, "TRANSFERENCIA EJEMPLO", "out", Decimal("100.00")),),
    )
    async with db_pool.connection() as conn:
        assert await bank_api.answer_line(conn, ("BA-PEN", 2026, 11, 1), "expense")
        await conn.commit()
    row_id = await _book_row(db_pool)
    before = await _max_outbox(db_pool)

    await unknown.run(env, task)

    assert await _sent(db_pool, before) == []
    assert await _stored(db_pool, ("BA-PEN", 2026, 11, 1)) == ("expense", False, row_id, None)


async def test_an_itf_or_fee_row_is_never_taken(db_pool: Any, env: ExpensesEnv, task: TaskContext) -> None:
    """R-G45, E-D740: ITF and fee book rows do not take an open line."""
    await _matched(
        db_pool,
        "BA-PEN",
        2026,
        11,
        (
            Line(DAY, "IMPUESTO ITF", "out", Decimal("0.10")),
            Line(DAY, "COMISION MANTENIMIENTO", "out", Decimal("12.50")),
        ),
    )
    await _book_row(db_pool, out_pen=Decimal("0.10"), concept="Impuesto ITF", kind="itf")
    await _book_row(db_pool, out_pen=Decimal("12.50"), concept="Comisión bancaria", kind="fee")
    before = await _max_outbox(db_pool)

    await unknown.run(env, task)

    assert await _sent(db_pool, before) == []
    assert await _stored(db_pool, ("BA-PEN", 2026, 11, 1)) == ("skip", False, None, None)
    assert await _stored(db_pool, ("BA-PEN", 2026, 11, 2)) == ("skip", False, None, None)


@pytest.mark.parametrize(
    ("description", "amount"),
    [
        ("IMPUESTO ITF", Decimal("0.10")),
        ("COMISION MANTENIMIENTO", Decimal("12.50")),
    ],
)
async def test_an_itf_or_fee_line_never_takes_a_plain_row(
    db_pool: Any, env: ExpensesEnv, task: TaskContext, description: str, amount: Decimal
) -> None:
    """R-G45, E-D740: an ITF or fee line is skipped and never linked to a plain book row."""
    await _matched(db_pool, "BA-PEN", 2026, 11, (Line(DAY, description, "out", amount),))
    await _book_row(db_pool, out_pen=amount)
    before = await _max_outbox(db_pool)

    await unknown.run(env, task)

    assert await _sent(db_pool, before) == []
    assert await _stored(db_pool, ("BA-PEN", 2026, 11, 1)) == ("skip", False, None, None)


async def test_a_refused_statement_does_not_stop_the_question(
    db_pool: Any, env: ExpensesEnv, task: TaskContext
) -> None:
    """R-G45: a statement whose append stays refused still lets the unknown question go out."""
    await _statement(
        db_pool,
        "BA-PEN",
        2026,
        11,
        (
            Line(DAY, "TRANSFERENCIA EJEMPLO", "out", Decimal("100.00")),
            Line(DAY, "COMISION MANTENIMIENTO", "out", Decimal("12.50")),
        ),
    )

    def _refuse() -> None:
        raise StorageRefused("sheet refused")

    env.sheets.after_write = _refuse
    before = await _max_outbox(db_pool)

    with pytest.raises(TaskDegraded):
        await sync.run(env, task, itf_on=True)

    [question] = [message for message in await _sent(db_pool, before) if message.buttons]
    assert question.buttons[0].id == "gas_lin_x:BA-PEN:2026-11:1"
    assert await _stored(db_pool, ("BA-PEN", 2026, 11, 1)) == (None, True, None, None)


async def test_the_pass_asks_a_line_whose_difference_row_left_the_book(
    db_pool: Any, env: ExpensesEnv, task: TaskContext
) -> None:
    """R-G45, E-D737: with no press, a difference whose row is gone is stored gone and its line asked."""
    row_id = await _book_row(db_pool)
    async with db_pool.connection() as conn:
        await conn.execute("UPDATE expenses_book_rows SET state = 'gone' WHERE id = %s", (row_id,))
        await conn.commit()
    await _matched(
        db_pool, "BA-PEN", 2026, 11, (Line(DAY, "TAXI EJEMPLO", "out", Decimal("125.00")),), asks={1: row_id}
    )
    before = await _max_outbox(db_pool)

    await unknown.run(env, task)

    [question] = await _sent(db_pool, before)
    assert question.buttons[0].id == "gas_lin_x:BA-PEN:2026-11:1"
    assert await _stored(db_pool, ("BA-PEN", 2026, 11, 1)) == ("gone", True, None, row_id)


async def test_the_pass_links_a_new_row_to_a_line_whose_difference_row_left_the_book(
    db_pool: Any, env: ExpensesEnv, task: TaskContext
) -> None:
    """R-G45, E-D737, E-D740: a gone difference whose row was re-added is linked and not asked."""
    old_row = await _book_row(db_pool)
    async with db_pool.connection() as conn:
        await conn.execute("UPDATE expenses_book_rows SET state = 'gone' WHERE id = %s", (old_row,))
        await conn.commit()
    await _matched(
        db_pool, "BA-PEN", 2026, 11, (Line(DAY, "TAXI EJEMPLO", "out", Decimal("125.00")),), asks={1: old_row}
    )
    new_row = await _book_row(db_pool, out_pen=Decimal("125.00"))
    before = await _max_outbox(db_pool)

    await unknown.run(env, task)

    assert await _sent(db_pool, before) == []
    assert await _stored(db_pool, ("BA-PEN", 2026, 11, 1)) == ("gone", False, new_row, old_row)


async def _capture_row(db_pool: Any, key: bank_api.LineKey, state: str) -> None:
    """Store a captured receipt in ``state`` whose proposed payment is the line ``key``."""
    row = capture_store.Captured(
        invoice_id=1,
        state=state,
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


_TWO_LINES = (
    Line(DAY, "TRANSFERENCIA UNO", "out", Decimal("100.00")),
    Line(DAY, "TRANSFERENCIA DOS", "out", Decimal("200.00")),
)


@pytest.mark.parametrize("state", ["asked", "ready"])
async def test_a_line_held_by_a_receipt_is_not_asked_and_the_next_one_is(
    db_pool: Any, env: ExpensesEnv, task: TaskContext, state: str
) -> None:
    """R-G58, R-G45: a line an asked or ready receipt holds is left to it; the next line is asked."""
    await _matched(db_pool, "BA-PEN", 2026, 11, _TWO_LINES)
    await _capture_row(db_pool, ("BA-PEN", 2026, 11, 1), state)
    before = await _max_outbox(db_pool)

    await unknown.ask_next(env, task)

    [question] = await _sent(db_pool, before)
    assert question.buttons[0].id == "gas_lin_x:BA-PEN:2026-11:2"
    assert await _stored(db_pool, ("BA-PEN", 2026, 11, 1)) == (None, False, None, None)
    assert await _stored(db_pool, ("BA-PEN", 2026, 11, 2)) == (None, True, None, None)


async def test_a_line_asked_then_held_by_a_receipt_still_counts_as_the_open_question(
    db_pool: Any, env: ExpensesEnv, task: TaskContext
) -> None:
    """R-G45, E-D736, E-D877: a receipt took a line while its question stood; no second question is sent."""
    await _matched(db_pool, "BA-PEN", 2026, 11, _TWO_LINES)
    async with db_pool.connection() as conn:
        await bank_api.mark_asked(conn, ("BA-PEN", 2026, 11, 1))
    await _capture_row(db_pool, ("BA-PEN", 2026, 11, 1), "asked")
    before = await _max_outbox(db_pool)

    await unknown.ask_next(env, task)

    assert await _sent(db_pool, before) == []
    assert await _stored(db_pool, ("BA-PEN", 2026, 11, 2)) == (None, False, None, None)


@pytest.mark.parametrize("state", ["waiting", "done"])
async def test_a_waiting_or_done_receipt_holds_no_line(
    db_pool: Any, env: ExpensesEnv, task: TaskContext, state: str
) -> None:
    """R-G58, R-G45: only an asked or ready receipt holds its line; any other state leaves it asked."""
    await _matched(db_pool, "BA-PEN", 2026, 11, _TWO_LINES)
    await _capture_row(db_pool, ("BA-PEN", 2026, 11, 1), state)
    before = await _max_outbox(db_pool)

    await unknown.ask_next(env, task)

    [question] = await _sent(db_pool, before)
    assert question.buttons[0].id == "gas_lin_x:BA-PEN:2026-11:1"


async def test_a_held_line_is_still_linked_to_a_new_row_of_its_amount(
    db_pool: Any, env: ExpensesEnv, task: TaskContext
) -> None:
    """R-G58, E-D740: holding a line stops its question, not the link to a plain book row added later."""
    await _matched(db_pool, "BA-PEN", 2026, 11, _TWO_LINES[:1])
    await _capture_row(db_pool, ("BA-PEN", 2026, 11, 1), "asked")
    row_id = await _book_row(db_pool)
    before = await _max_outbox(db_pool)

    await unknown.run(env, task)

    assert await _sent(db_pool, before) == []
    assert await _stored(db_pool, ("BA-PEN", 2026, 11, 1)) == (None, False, row_id, None)


_THREE_LINES = (*_TWO_LINES, Line(DAY, "TRANSFERENCIA TRES", "out", Decimal("300.00")))
_LISTED = ("BA-PEN:2026-11:1", "BA-PEN:2026-11:2")


async def _list_row(db_pool: Any, *, state: str = "waiting", told: str = "GA-636") -> None:
    """Store a captured receipt in ``state``, told ``told``, that was offered the lines ``_LISTED``."""
    row = capture_store.Captured(
        invoice_id=1,
        state=state,
        sender=OWNER,
        ruc="20000000001",
        issuer_name="Restaurante Ejemplo S.A.C.",
        kind="factura",
        doc="F001-45",
        total=Decimal("100.00"),
        currency="PEN",
        issued_on=DAY,
        person=OWNER,
        told=told,
        offered=_LISTED,
    )
    async with db_pool.connection() as conn:
        await capture_store.save(conn, row)
        await conn.commit()


async def test_lines_on_a_standing_list_are_passed_over_for_the_next_one(
    db_pool: Any, env: ExpensesEnv, task: TaskContext
) -> None:
    """R-G64, R-G45: two lines a receipt's list shows are left to it; the third line is asked."""
    await _matched(db_pool, "BA-PEN", 2026, 11, _THREE_LINES)
    await _list_row(db_pool)
    before = await _max_outbox(db_pool)

    await unknown.ask_next(env, task)

    [question] = await _sent(db_pool, before)
    assert question.buttons[0].id == "gas_lin_x:BA-PEN:2026-11:3"
    assert await _stored(db_pool, ("BA-PEN", 2026, 11, 1)) == (None, False, None, None)
    assert await _stored(db_pool, ("BA-PEN", 2026, 11, 2)) == (None, False, None, None)
    assert await _stored(db_pool, ("BA-PEN", 2026, 11, 3)) == (None, True, None, None)


async def test_with_only_listed_lines_nothing_is_asked(
    db_pool: Any, env: ExpensesEnv, task: TaskContext
) -> None:
    """R-G64, R-G45: when every unknown line is on a standing list, no question is sent."""
    await _matched(db_pool, "BA-PEN", 2026, 11, _TWO_LINES)
    await _list_row(db_pool)
    before = await _max_outbox(db_pool)

    await unknown.ask_next(env, task)

    assert await _sent(db_pool, before) == []
    assert await _stored(db_pool, ("BA-PEN", 2026, 11, 1)) == (None, False, None, None)
    assert await _stored(db_pool, ("BA-PEN", 2026, 11, 2)) == (None, False, None, None)


async def test_a_listed_line_is_still_unheld(db_pool: Any) -> None:
    """R-G64, R-G58: a standing list holds no line, so the bank screens still reach a listed one."""
    await _matched(db_pool, "BA-PEN", 2026, 11, _TWO_LINES)
    await _list_row(db_pool)

    async with db_pool.connection() as conn:
        lines = await unknown.unheld(conn, await bank_api.open_lines(conn))

    assert [line.line.nn for line in lines] == [1, 2]


async def test_a_listed_line_asked_from_the_bank_screens_is_the_open_question(
    db_pool: Any, env: ExpensesEnv, task: TaskContext
) -> None:
    """R-G64, R-G45: a listed line a person asked about is the one open question; no other is sent."""
    await _matched(db_pool, "BA-PEN", 2026, 11, _THREE_LINES)
    await _list_row(db_pool)
    async with db_pool.connection() as conn:
        await bank_api.mark_asked(conn, ("BA-PEN", 2026, 11, 1))
        await conn.commit()
    before = await _max_outbox(db_pool)

    await unknown.ask_next(env, task)

    assert await _sent(db_pool, before) == []
    assert await _stored(db_pool, ("BA-PEN", 2026, 11, 3)) == (None, False, None, None)


@pytest.mark.parametrize(("state", "told"), [("waiting", "GA-646"), ("done", "GA-636")])
async def test_a_list_that_no_longer_stands_frees_its_lines(
    db_pool: Any, env: ExpensesEnv, task: TaskContext, state: str, told: str
) -> None:
    """R-G64, R-G45: once the receipt is told GA-646, or is done, the first of its lines is asked."""
    await _matched(db_pool, "BA-PEN", 2026, 11, _TWO_LINES)
    await _list_row(db_pool, state=state, told=told)
    before = await _max_outbox(db_pool)

    await unknown.ask_next(env, task)

    [question] = await _sent(db_pool, before)
    assert question.buttons[0].id == "gas_lin_x:BA-PEN:2026-11:1"
    assert await _stored(db_pool, ("BA-PEN", 2026, 11, 1)) == (None, True, None, None)


async def _set_gone(db_pool: Any, row_id: int) -> None:
    async with db_pool.connection() as conn:
        await conn.execute("UPDATE expenses_book_rows SET state = 'gone' WHERE id = %s", (row_id,))
        await conn.commit()


_LINE = (Line(DAY, "TRANSFERENCIA EJEMPLO", "out", Decimal("100.00")),)
_KEY = ("BA-PEN", 2026, 11, 1)


async def test_a_line_whose_row_went_gone_is_linked_to_an_equal_present_row(
    db_pool: Any, env: ExpensesEnv, task: TaskContext
) -> None:
    """E-D865, R-G43: a linked line whose row is gone ends linked to the equal present row."""
    await _matched(db_pool, "BA-PEN", 2026, 11, _LINE)
    old = await _book_row(db_pool)
    await _link(db_pool, _KEY, old)
    await _set_gone(db_pool, old)
    new = await _book_row(db_pool, concept="Factura")
    before = await _max_outbox(db_pool)

    await unknown.run(env, task)

    assert await _sent(db_pool, before) == []
    assert await _stored(db_pool, _KEY) == (None, False, new, None)


async def test_a_line_whose_row_went_gone_with_no_equal_row_is_asked(
    db_pool: Any, env: ExpensesEnv, task: TaskContext
) -> None:
    """E-D865, R-G45: with no equal present row the freed line is open and asked as unknown."""
    await _matched(db_pool, "BA-PEN", 2026, 11, _LINE)
    old = await _book_row(db_pool)
    await _link(db_pool, _KEY, old)
    await _set_gone(db_pool, old)
    before = await _max_outbox(db_pool)

    await unknown.run(env, task)

    [question] = await _sent(db_pool, before)
    assert question.buttons[0].id == "gas_lin_x:BA-PEN:2026-11:1"
    assert await _stored(db_pool, _KEY) == (None, True, None, None)


async def test_a_line_whose_row_is_present_keeps_its_link_and_a_second_run_changes_nothing(
    db_pool: Any, env: ExpensesEnv, task: TaskContext
) -> None:
    """E-D865: a present row's link is untouched; a second run after a relink changes nothing."""
    await _matched(db_pool, "BA-PEN", 2026, 11, _LINE)
    row = await _book_row(db_pool)
    await _link(db_pool, _KEY, row)
    await unknown.run(env, task)
    assert await _stored(db_pool, _KEY) == (None, False, row, None)

    await _set_gone(db_pool, row)
    new = await _book_row(db_pool, concept="Factura")
    await unknown.run(env, task)
    await unknown.run(env, task)

    assert await _stored(db_pool, _KEY) == (None, False, new, None)


async def test_a_line_answered_sale_keeps_its_answer_when_its_row_goes_gone(
    db_pool: Any, env: ExpensesEnv, task: TaskContext
) -> None:
    """E-D865, E-D824: the answer of a freed line keeps its meaning."""
    await _matched(db_pool, "BA-PEN", 2026, 11, _LINE)
    async with db_pool.connection() as conn:
        assert await bank_api.answer_line(conn, _KEY, "sale")
        await conn.commit()
    old = await _book_row(db_pool)
    await _link(db_pool, _KEY, old)
    await _set_gone(db_pool, old)

    await unknown.run(env, task)

    assert await _stored(db_pool, _KEY) == ("sale", False, None, None)


async def test_a_line_answered_exchange_keeps_its_link_when_its_row_goes_gone(
    db_pool: Any, env: ExpensesEnv, task: TaskContext
) -> None:
    """E-D865: a line whose answer is not an open one keeps its link and is not asked."""
    await _matched(db_pool, "BA-PEN", 2026, 11, _LINE)
    old = await _book_row(db_pool)
    async with db_pool.connection() as conn:
        assert await bank_api.answer_line(conn, _KEY, "exchange")
        await conn.execute(
            "UPDATE bank_lines SET book_row_id = %s WHERE account_code = 'BA-PEN' AND nn = 1", (old,)
        )
        await conn.commit()
    await _set_gone(db_pool, old)
    before = await _max_outbox(db_pool)

    await unknown.run(env, task)

    assert await _sent(db_pool, before) == []
    assert await _stored(db_pool, _KEY) == ("exchange", False, old, None)


@pytest.mark.parametrize(
    "line",
    [
        Line(DAY, "IMPUESTO ITF", "out", Decimal("0.10")),
        Line(DAY, "COMISION MANTENIMIENTO", "out", Decimal("12.50")),
    ],
)
async def test_an_itf_or_fee_line_whose_row_went_gone_keeps_its_link(
    db_pool: Any, env: ExpensesEnv, task: TaskContext, line: Line
) -> None:
    """E-D865: an ITF or fee line is not freed, as nothing relinks it; it is not skipped for good."""
    key = ("BA-PEN", 2026, 11, 1)
    await _matched(db_pool, "BA-PEN", 2026, 11, (line,))
    old = await _book_row(db_pool)
    await _link(db_pool, key, old)
    await _set_gone(db_pool, old)

    await unknown.run(env, task)

    assert await _stored(db_pool, key) == (None, False, old, None)


async def test_a_freed_line_that_was_asked_before_is_asked_again(
    db_pool: Any, env: ExpensesEnv, task: TaskContext
) -> None:
    """E-D865, R-G45: a freed line loses its old question stamp, is asked, and a second run adds nothing."""
    await _matched(db_pool, "BA-PEN", 2026, 11, _LINE)
    old = await _book_row(db_pool)
    async with db_pool.connection() as conn:
        await bank_api.mark_asked(conn, _KEY)
        await conn.commit()
    await _link(db_pool, _KEY, old)
    await _set_gone(db_pool, old)
    before = await _max_outbox(db_pool)

    await unknown.run(env, task)
    [_question] = await _sent(db_pool, before)
    mid = await _max_outbox(db_pool)
    await unknown.run(env, task)

    assert await _sent(db_pool, mid) == []
    assert await _stored(db_pool, _KEY) == (None, True, None, None)


async def test_ask_next_alone_does_not_free_a_gone_link(
    db_pool: Any, env: ExpensesEnv, task: TaskContext
) -> None:
    """E-D865: only the run that relinks frees a line; the button path leaves the link and sends nothing."""
    await _matched(db_pool, "BA-PEN", 2026, 11, _LINE)
    old = await _book_row(db_pool)
    await _link(db_pool, _KEY, old)
    await _set_gone(db_pool, old)
    await _book_row(db_pool, concept="Factura")
    before = await _max_outbox(db_pool)

    await unknown.ask_next(env, task)

    assert await _sent(db_pool, before) == []
    assert await _stored(db_pool, _KEY) == (None, False, old, None)
