"""R-G45: the answers to an unknown bank line, their rows and the next question."""

from __future__ import annotations

from collections.abc import AsyncIterator, Sequence
from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest
import pytest_asyncio
from psycopg import AsyncConnection
from psycopg.rows import class_row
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
from invoicebot.kernel import store
from invoicebot.kernel.wiring import ModuleDeps
from invoicebot.modules import AVAILABLE
from invoicebot.modules.bank import api as bank_api
from invoicebot.modules.bank import store as bank_store
from invoicebot.modules.bank.lines import Line, Read
from invoicebot.modules.expenses import capture_store, unknown
from invoicebot.modules.expenses.records import BookRow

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
        assert await bank_store.save_matches(conn, code, year, month, {})
        await conn.commit()


async def _rows(db_pool: Pool) -> list[BookRow]:
    async with db_pool.connection() as conn, conn.cursor(row_factory=class_row(BookRow)) as cur:
        await cur.execute("SELECT * FROM expenses_book_rows ORDER BY id")
        return await cur.fetchall()


async def _book_row(
    db_pool: Pool,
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


async def _line(
    db_pool: Pool, key: bank_api.LineKey = ("BA-PEN", 2026, 11, 1)
) -> tuple[str | None, str | None, int | None, bool]:
    code, year, month, nn = key
    async with db_pool.connection() as conn:
        cur = await conn.execute(
            "SELECT answer, counterpart, book_row_id, asked_at IS NOT NULL FROM bank_lines "
            "WHERE account_code = %s AND year = %s AND month = %s AND nn = %s",
            (code, year, month, nn),
        )
        found = await cur.fetchone()
    assert found is not None
    return tuple(found)


async def _focus(db_pool: Pool, person: str = OWNER) -> tuple[str, str, dict[str, Any]] | None:
    async with db_pool.connection() as conn:
        cur = await conn.execute("SELECT module, step, state FROM k_focus WHERE profile_id = %s", (person,))
        found = await cur.fetchone()
    return None if found is None else tuple(found)


def _id(choice: str, nn: int = 1) -> str:
    return unknown.button_id(choice, ("BA-PEN", 2026, 11, nn))


def _texts(replies: Replies) -> list[tuple[str | None, str]]:
    return [(sent.rule_id, sent.text) for sent in replies]


async def test_x_asks_between_own_accounts_and_stores_nothing(db_pool: Pool, tmp_path: Path) -> None:
    """R-G45: pressing x asks whether it is between own accounts with xo and xn and stores nothing."""
    sheet, folders = FakeSheet(), FakeFolders("root")
    chat = _chat(db_pool, tmp_path, sheet=sheet, folders=folders)
    await _matched(db_pool, (Line(DAY, "TRANSFERENCIA EJEMPLO", "out", Decimal("100.00")),))

    replies = await chat.press(_id("x"))

    assert _texts(replies) == [("GA-589", "Gastos\n¿Entre tus cuentas?")]
    assert [(button.id, button.title) for button in replies[0].buttons] == [
        ("gas_lin_xo:BA-PEN:2026-11:1", "Sí"),
        ("gas_lin_xn:BA-PEN:2026-11:1", "No, con un tercero"),
        ("gas_lin_later:BA-PEN:2026-11:1", "Después"),
    ]
    assert await _line(db_pool) == (None, None, None, False)
    assert await _rows(db_pool) == []


async def test_later_on_the_own_accounts_question_stores_later(db_pool: Pool, tmp_path: Path) -> None:
    """R-K46: "Después" on GA-589 stores later and replies GA-597 without a row."""
    sheet, folders = FakeSheet(), FakeFolders("root")
    chat = _chat(db_pool, tmp_path, sheet=sheet, folders=folders)
    await _matched(db_pool, (Line(DAY, "TRANSFERENCIA EJEMPLO", "out", Decimal("100.00")),))
    await chat.press(_id("x"))

    replies = await chat.press(_id("later"))

    assert _texts(replies) == [("GA-597", "Gastos\nQueda pendiente. Lo encuentras en «Estados de cuenta».")]
    assert await _line(db_pool) == ("later", None, None, False)
    assert await _rows(db_pool) == []


async def test_later_on_the_remembered_question_stores_later(db_pool: Pool, tmp_path: Path) -> None:
    """R-K46: "Después" on GA-581 stores later and replies GA-597 without a row."""
    sheet, folders = FakeSheet(), FakeFolders("root")
    chat = _chat(db_pool, tmp_path, sheet=sheet, folders=folders)
    await _matched(
        db_pool,
        (Line(date(2026, 10, 14), "TRANSFERENCIA 123", "out", Decimal("100.00")),),
        month=10,
    )
    async with db_pool.connection() as conn:
        assert await bank_api.answer_line(
            conn, ("BA-PEN", 2026, 10, 1), "loan", counterpart="Ana", row_id=901
        )
        await conn.commit()
    await _matched(db_pool, (Line(DAY, "TRANSFERENCIA 456", "out", Decimal("100.00")),))

    asked = await chat.press("gas_pend")

    assert [(button.id, button.title) for button in asked[-1].buttons] == [
        ("gas_lin_again:BA-PEN:2026-11:1", "Préstamo de socio"),
        ("gas_lin_ask:BA-PEN:2026-11:1", "Otra cosa"),
        ("gas_lin_later:BA-PEN:2026-11:1", "Después"),
    ]
    replies = await chat.press(_id("later"))

    assert _texts(replies) == [("GA-597", "Gastos\nQueda pendiente. Lo encuentras en «Estados de cuenta».")]
    assert await _line(db_pool) == ("later", None, None, True)
    assert await _rows(db_pool) == []


@pytest.mark.parametrize(
    ("choice", "answer", "kind"),
    [("xo", "exchange_own", "transfer"), ("xn", "exchange", "movement")],
)
async def test_exchange_writes_a_cambio_de_moneda_row(
    db_pool: Pool, tmp_path: Path, choice: str, answer: str, kind: str
) -> None:
    """R-G45: xo and xn write Cambio de moneda, a transfer for xo and a movement for xn."""
    sheet, folders = FakeSheet(), FakeFolders("root")
    chat = _chat(db_pool, tmp_path, sheet=sheet, folders=folders)
    await _matched(db_pool, (Line(DAY, "TRANSFERENCIA EJEMPLO", "out", Decimal("100.00")),))

    replies = await chat.press(_id(choice))

    assert _texts(replies) == [("GA-594", "Gastos\nAnotado en el libro: Cambio de moneda.")]
    (row,) = await _rows(db_pool)
    assert (row.kind, row.concept, row.out_pen, row.in_pen, row.in_usd, row.out_usd) == (
        kind,
        "Cambio de moneda",
        Decimal("100.00"),
        None,
        None,
        None,
    )
    assert await _line(db_pool) == (answer, None, row.id, False)


async def test_loan_asks_the_partner_and_writes_the_named_row(db_pool: Pool, tmp_path: Path) -> None:
    """R-G45: loan asks the partner's name, then writes ``Préstamo de socio -- {name}``."""
    sheet, folders = FakeSheet(), FakeFolders("root")
    chat = _chat(db_pool, tmp_path, sheet=sheet, folders=folders)
    await _matched(db_pool, (Line(DAY, "TRANSFERENCIA EJEMPLO", "out", Decimal("100.00")),))

    asked = await chat.press(_id("loan"))
    assert _texts(asked) == [("GA-592", "Gastos\n¿De qué socio?")]
    assert [(button.id, button.title) for button in asked[0].buttons] == [
        ("gas_lin_ask:BA-PEN:2026-11:1", "Volver"),
    ]
    assert await _focus(db_pool) == (
        "expenses",
        "linloan",
        {"line": "BA-PEN:2026-11:1"},
    )

    replies = await chat.send("Ana")

    assert _texts(replies) == [("GA-594", "Gastos\nAnotado en el libro: Préstamo de socio -- Ana.")]
    (row,) = await _rows(db_pool)
    assert (row.kind, row.concept, row.out_pen, row.in_pen, row.in_usd, row.out_usd) == (
        "movement",
        "Préstamo de socio -- Ana",
        Decimal("100.00"),
        None,
        None,
        None,
    )
    assert await _line(db_pool) == ("loan", "Ana", row.id, False)
    assert await _focus(db_pool) == ("expenses", "home", {})


async def test_ask_on_the_loan_question_shows_the_plain_question_and_drops_the_name_step(
    db_pool: Pool, tmp_path: Path
) -> None:
    """R-K46: "Volver" on GA-592 shows the plain question; a later text is no longer taken as a name."""
    sheet, folders = FakeSheet(), FakeFolders("root")
    chat = _chat(db_pool, tmp_path, sheet=sheet, folders=folders)
    await _matched(db_pool, (Line(DAY, "TRANSFERENCIA EJEMPLO", "out", Decimal("100.00")),))
    await chat.press(_id("loan"))

    replies = await chat.press(_id("ask"))

    assert _texts(replies) == [
        (
            "GA-037",
            'Gastos · Banco A · PEN · 14/11/2026 · salida S/ 100.00\n"TRANSFERENCIA EJEMPLO"\n¿Qué es?',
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
    typed = await chat.send("Ana")

    assert [sent.rule_id for sent in typed] == ["GA-001"]
    assert await _line(db_pool) == (None, None, None, False)
    assert await _rows(db_pool) == []


async def test_other_uses_the_typed_text_as_the_concept(db_pool: Pool, tmp_path: Path) -> None:
    """R-G45: oth asks for the name and writes the typed text as the row's concept."""
    sheet, folders = FakeSheet(), FakeFolders("root")
    chat = _chat(db_pool, tmp_path, sheet=sheet, folders=folders)
    await _matched(db_pool, (Line(DAY, "TRANSFERENCIA EJEMPLO", "out", Decimal("100.00")),))

    asked = await chat.press(_id("oth"))
    assert _texts(asked) == [("GA-593", "Gastos\nEscribe un nombre corto.")]
    assert [(button.id, button.title) for button in asked[0].buttons] == [
        ("gas_lin_ask:BA-PEN:2026-11:1", "Volver"),
    ]
    assert await _focus(db_pool) == (
        "expenses",
        "linother",
        {"line": "BA-PEN:2026-11:1"},
    )

    replies = await chat.send("  Taller   Centro ")

    assert _texts(replies) == [("GA-594", "Gastos\nAnotado en el libro: Taller Centro.")]
    (row,) = await _rows(db_pool)
    assert (row.kind, row.concept, row.out_pen, row.in_pen, row.in_usd, row.out_usd) == (
        "movement",
        "Taller Centro",
        Decimal("100.00"),
        None,
        None,
        None,
    )
    assert await _line(db_pool) == ("other", "Taller Centro", row.id, False)
    assert await _focus(db_pool) == ("expenses", "home", {})


@pytest.mark.parametrize(
    ("choice", "answer", "rule_id", "said"),
    [
        ("exp", "expense", "GA-595", "Regístralo en /gastos; después lo reconozco."),
        ("sale", "sale", "GA-596", "Regístralo como cobro en la venta; después lo reconozco."),
    ],
)
async def test_expense_and_sale_store_the_answer_without_a_row(
    db_pool: Pool, tmp_path: Path, choice: str, answer: str, rule_id: str, said: str
) -> None:
    """R-G45: exp and sale store the answer, reply their text and write no book row."""
    sheet, folders = FakeSheet(), FakeFolders("root")
    chat = _chat(db_pool, tmp_path, sheet=sheet, folders=folders)
    await _matched(db_pool, (Line(DAY, "TRANSFERENCIA EJEMPLO", "out", Decimal("100.00")),))

    replies = await chat.press(_id(choice))

    assert _texts(replies) == [(rule_id, f"Gastos\n{said}")]
    assert await _line(db_pool) == (answer, None, None, False)
    assert await _rows(db_pool) == []
    assert sheet.writes == []


async def _hold(db_pool: Pool, nn: int) -> None:
    """Store an asked receipt that holds line ``nn`` of the matched statement."""
    held = capture_store.Captured(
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
        line=("BA-PEN", 2026, 11, nn),
    )
    async with db_pool.connection() as conn:
        await capture_store.save(conn, held)
        await conn.commit()


@pytest.mark.parametrize("choice", ["exp", "loan", "xo"])
async def test_an_old_button_of_a_line_a_receipt_took_replies_ga_571(
    db_pool: Pool, tmp_path: Path, choice: str
) -> None:
    """R-G45, E-D877: a receipt that holds the line while its question stands wins: every old button
    answers GA-571 at once and stores nothing."""
    chat = _chat(db_pool, tmp_path, sheet=FakeSheet(), folders=FakeFolders("root"))
    await _matched(db_pool, (Line(DAY, "TRANSFERENCIA EJEMPLO", "out", Decimal("100.00")),))
    await _hold(db_pool, 1)

    replies = await chat.press(_id(choice))

    assert _texts(replies) == [("GA-571", "Gastos\nEsa pregunta ya no está abierta.")]
    assert await _line(db_pool) == (None, None, None, False)


async def test_the_pending_list_sends_no_second_question_while_a_receipt_holds_the_asked_line(
    db_pool: Pool, tmp_path: Path
) -> None:
    """R-G45, E-D736, E-D877: line 1 was asked and a receipt took it; a never-asked line 2 is not asked."""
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
    await _hold(db_pool, 1)

    replies = await chat.press("gas_pend")

    assert [button.id for sent in replies for button in sent.buttons if "gas_lin_" in button.id] == []
    assert await _line(db_pool, ("BA-PEN", 2026, 11, 2)) == (None, None, None, False)


async def test_later_stores_the_answer_without_a_row(db_pool: Pool, tmp_path: Path) -> None:
    """R-G45: later stores the answer and replies GA-597 without writing a row."""
    sheet, folders = FakeSheet(), FakeFolders("root")
    chat = _chat(db_pool, tmp_path, sheet=sheet, folders=folders)
    await _matched(db_pool, (Line(DAY, "TRANSFERENCIA EJEMPLO", "out", Decimal("100.00")),))

    replies = await chat.press(_id("later"))

    assert _texts(replies) == [("GA-597", "Gastos\nQueda pendiente. Lo encuentras en «Estados de cuenta».")]
    assert await _line(db_pool) == ("later", None, None, False)
    assert await _rows(db_pool) == []


async def test_again_applies_the_remembered_answer_and_name(db_pool: Pool, tmp_path: Path) -> None:
    """R-G45, E-D741: again applies the remembered loan and its name to the open line."""
    sheet, folders = FakeSheet(), FakeFolders("root")
    chat = _chat(db_pool, tmp_path, sheet=sheet, folders=folders)
    await _matched(
        db_pool,
        (Line(date(2026, 10, 14), "TRANSFERENCIA 123", "out", Decimal("100.00")),),
        month=10,
    )
    async with db_pool.connection() as conn:
        assert await bank_api.answer_line(
            conn, ("BA-PEN", 2026, 10, 1), "loan", counterpart="Ana", row_id=901
        )
        await conn.commit()
    await _matched(db_pool, (Line(DAY, "TRANSFERENCIA 456", "out", Decimal("100.00")),))

    replies = await chat.press(_id("again"))

    assert _texts(replies) == [("GA-594", "Gastos\nAnotado en el libro: Préstamo de socio -- Ana.")]
    (row,) = await _rows(db_pool)
    assert (row.kind, row.concept, row.out_pen) == (
        "movement",
        "Préstamo de socio -- Ana",
        Decimal("100.00"),
    )
    assert await _line(db_pool) == ("loan", "Ana", row.id, False)


async def test_yes_on_a_proposal_writes_the_typed_name_of_the_same_payee_code(
    db_pool: Pool, tmp_path: Path
) -> None:
    """E-D883: Sí (again) on a line with a known payee code writes the plain row with the typed name."""
    sheet, folders = FakeSheet(), FakeFolders("root")
    chat = _chat(db_pool, tmp_path, sheet=sheet, folders=folders)
    await _matched(
        db_pool,
        (Line(date(2026, 10, 14), "TELE000123456789 BPI 654321 BMO123", "out", Decimal("45.00")),),
        month=10,
    )
    async with db_pool.connection() as conn:
        assert await bank_api.answer_line(
            conn, ("BA-PEN", 2026, 10, 1), "other", counterpart="Pago celular", row_id=901
        )
        await conn.commit()
    await _matched(db_pool, (Line(DAY, "TELE000123456789 BPI 987654 BMOB45", "out", Decimal("47.50")),))

    replies = await chat.press(_id("again"))

    assert _texts(replies) == [("GA-594", "Gastos\nAnotado en el libro: Pago celular.")]
    (row,) = await _rows(db_pool)
    assert (row.kind, row.concept, row.out_pen) == ("movement", "Pago celular", Decimal("47.50"))
    assert await _line(db_pool) == ("other", "Pago celular", row.id, False)


async def test_again_uses_a_newer_answer_when_one_arrived(db_pool: Pool, tmp_path: Path) -> None:
    """R-G45, E-D741: a newer remembered answer wins at the time of the tap."""
    sheet, folders = FakeSheet(), FakeFolders("root")
    chat = _chat(db_pool, tmp_path, sheet=sheet, folders=folders)
    await _matched(
        db_pool,
        (
            Line(date(2026, 10, 14), "TRANSFERENCIA 123", "out", Decimal("100.00")),
            Line(date(2026, 10, 15), "TRANSFERENCIA 124", "out", Decimal("100.00")),
        ),
        month=10,
    )
    async with db_pool.connection() as conn:
        assert await bank_api.answer_line(
            conn, ("BA-PEN", 2026, 10, 1), "loan", counterpart="Ana", row_id=901
        )
        assert await bank_api.answer_line(
            conn, ("BA-PEN", 2026, 10, 2), "other", counterpart="Taller", row_id=902
        )
        await conn.commit()
    await _matched(
        db_pool,
        (
            Line(DAY, "TRANSFERENCIA 456", "out", Decimal("100.00")),
            Line(DAY, "TRANSFERENCIA 789", "out", Decimal("100.00")),
        ),
    )

    replies = await chat.press(_id("again"))

    assert _texts(replies) == [
        ("GA-594", "Gastos\nAnotado en el libro: Taller."),
        (
            "GA-037",
            "Gastos · Banco A · PEN · 14/11/2026 · salida S/ 100.00\n"
            '"TRANSFERENCIA 789"\nLa vez pasada: Taller.',
        ),
    ]
    rows = await _rows(db_pool)
    assert [(row.concept, row.out_pen) for row in rows] == [
        ("Taller", Decimal("100.00")),
    ]
    assert await _line(db_pool) == ("other", "Taller", rows[0].id, False)


async def test_again_with_nothing_remembered_replies_ga_571(db_pool: Pool, tmp_path: Path) -> None:
    """R-G45, E-D741: again with nothing remembered replies GA-571 and stores nothing."""
    sheet, folders = FakeSheet(), FakeFolders("root")
    chat = _chat(db_pool, tmp_path, sheet=sheet, folders=folders)
    await _matched(
        db_pool,
        (Line(DAY, "TRANSFERENCIA EJEMPLO", "out", Decimal("100.00")),),
    )

    replies = await chat.press(_id("again"))

    assert _texts(replies) == [("GA-571", "Gastos\nEsa pregunta ya no está abierta.")]
    assert await _line(db_pool) == (None, None, None, False)
    assert await _rows(db_pool) == []


async def test_ask_sends_the_same_line_question_with_seven_buttons(db_pool: Pool, tmp_path: Path) -> None:
    """R-G45: ask replies the plain GA-580 question of the same line with its seven buttons."""
    sheet, folders = FakeSheet(), FakeFolders("root")
    chat = _chat(db_pool, tmp_path, sheet=sheet, folders=folders)
    await _matched(
        db_pool,
        (Line(DAY, "TRANSFERENCIA EJEMPLO", "out", Decimal("100.00")),),
    )

    replies = await chat.press(_id("ask"))

    assert _texts(replies) == [
        (
            "GA-037",
            'Gastos · Banco A · PEN · 14/11/2026 · salida S/ 100.00\n"TRANSFERENCIA EJEMPLO"\n¿Qué es?',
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
    assert await _line(db_pool) == (None, None, None, False)
    assert await _rows(db_pool) == []


async def test_the_next_line_is_asked_after_an_answer(db_pool: Pool, tmp_path: Path) -> None:
    """R-G45, E-D737: after an answer is stored the next open line is asked."""
    sheet, folders = FakeSheet(), FakeFolders("root")
    chat = _chat(db_pool, tmp_path, sheet=sheet, folders=folders)
    await _matched(
        db_pool,
        (
            Line(DAY, "TRANSFERENCIA UNO", "out", Decimal("100.00")),
            Line(DAY, "TRANSFERENCIA DOS", "out", Decimal("200.00")),
        ),
    )

    replies = await chat.press(_id("xo"))
    assert _texts(replies) == [
        ("GA-594", "Gastos\nAnotado en el libro: Cambio de moneda."),
        (
            "GA-037",
            'Gastos · Banco A · PEN · 14/11/2026 · salida S/ 200.00\n"TRANSFERENCIA DOS"\n¿Qué es?',
        ),
    ]
    assert replies[1].buttons[0].id == "gas_lin_x:BA-PEN:2026-11:2"
    assert await _line(db_pool, ("BA-PEN", 2026, 11, 2)) == (None, None, None, True)


async def test_a_second_press_on_an_answered_line_replies_ga_571_and_adds_no_row(
    db_pool: Pool, tmp_path: Path
) -> None:
    """R-G45: a second press of a row answer on the same line replies GA-571 and adds no row."""
    sheet, folders = FakeSheet(), FakeFolders("root")
    chat = _chat(db_pool, tmp_path, sheet=sheet, folders=folders)
    await _matched(
        db_pool,
        (Line(DAY, "TRANSFERENCIA EJEMPLO", "out", Decimal("100.00")),),
    )
    assert [sent.rule_id for sent in await chat.press(_id("xo"))] == ["GA-594"]
    before = await _rows(db_pool)
    writes = len(sheet.writes)

    replies = await chat.press(_id("xo"))

    assert _texts(replies) == [("GA-571", "Gastos\nEsa pregunta ya no está abierta.")]
    assert await _rows(db_pool) == before
    assert len(sheet.writes) == writes


async def test_later_then_loan_answers_the_same_line(db_pool: Pool, tmp_path: Path) -> None:
    """R-G45, E-D738: a line answered later can be answered again with loan and its row."""
    sheet, folders = FakeSheet(), FakeFolders("root")
    chat = _chat(db_pool, tmp_path, sheet=sheet, folders=folders)
    await _matched(
        db_pool,
        (Line(DAY, "TRANSFERENCIA EJEMPLO", "out", Decimal("100.00")),),
    )
    assert [sent.rule_id for sent in await chat.press(_id("later"))] == ["GA-597"]

    assert [sent.rule_id for sent in await chat.press(_id("loan"))] == ["GA-592"]
    replies = await chat.send("Ana")

    assert _texts(replies) == [("GA-594", "Gastos\nAnotado en el libro: Préstamo de socio -- Ana.")]
    (row,) = await _rows(db_pool)
    assert (row.kind, row.concept) == ("movement", "Préstamo de socio -- Ana")
    assert await _line(db_pool) == ("loan", "Ana", row.id, False)


async def test_a_person_without_admin_gets_k_002(db_pool: Pool, tmp_path: Path) -> None:
    """R-G45: a person holding gastos but not admin is refused with K-002 and nothing is stored."""
    sheet, folders = FakeSheet(), FakeFolders("root")
    chat = _chat(db_pool, tmp_path, sheet=sheet, folders=folders, sender=SENDER)
    await chat.ready()
    async with db_pool.connection() as conn:
        await store.grant(conn, SENDER, "gastos", OWNER, await store.db_now(conn))
        await conn.commit()
    await _matched(
        db_pool,
        (Line(DAY, "TRANSFERENCIA EJEMPLO", "out", Decimal("100.00")),),
    )

    replies = await chat.press(_id("xo"))

    assert _texts(replies) == [("K-002", "Gastos\nNo tienes acceso a Admin.")]
    assert await _line(db_pool) == (None, None, None, False)
    assert await _rows(db_pool) == []


async def test_a_removed_account_replies_ga_571(db_pool: Pool, tmp_path: Path) -> None:
    """R-G45: a line of an account no longer in the settings replies GA-571 and stores nothing."""
    sheet, folders = FakeSheet(), FakeFolders("root")
    chat = _chat(db_pool, tmp_path, sheet=sheet, folders=folders, accounts=())
    await _matched(
        db_pool,
        (Line(DAY, "TRANSFERENCIA EJEMPLO", "out", Decimal("100.00")),),
    )

    replies = await chat.press(_id("xo"))

    assert _texts(replies) == [("GA-571", "Gastos\nEsa pregunta ya no está abierta.")]
    assert await _line(db_pool) == (None, None, None, False)
    assert await _rows(db_pool) == []


async def test_a_100_character_name_is_cut(db_pool: Pool, tmp_path: Path) -> None:
    """R-G45, E-D738: a typed counterpart is cut to 60 characters."""
    sheet, folders = FakeSheet(), FakeFolders("root")
    chat = _chat(db_pool, tmp_path, sheet=sheet, folders=folders)
    await _matched(
        db_pool,
        (Line(DAY, "TRANSFERENCIA EJEMPLO", "out", Decimal("100.00")),),
    )
    await chat.press(_id("loan"))
    name = "a" * 100

    replies = await chat.send(name)

    cut = "a" * 60
    assert _texts(replies) == [("GA-594", f"Gastos\nAnotado en el libro: Préstamo de socio -- {cut}.")]
    (row,) = await _rows(db_pool)
    assert row.concept == f"Préstamo de socio -- {cut}"
    assert await _line(db_pool) == ("loan", cut, row.id, False)


async def test_a_name_typed_after_the_line_was_answered_replies_ga_571_and_goes_home(
    db_pool: Pool, tmp_path: Path
) -> None:
    """R-G45: a name typed after the line was answered replies GA-571 once and leaves the focus home."""
    sheet, folders = FakeSheet(), FakeFolders("root")
    chat = _chat(db_pool, tmp_path, sheet=sheet, folders=folders)
    await _matched(db_pool, (Line(DAY, "TRANSFERENCIA EJEMPLO", "out", Decimal("100.00")),))
    await chat.press(_id("loan"))
    async with db_pool.connection() as conn:
        assert await bank_api.answer_line(conn, ("BA-PEN", 2026, 11, 1), "exchange", row_id=901)
        await conn.commit()

    replies = await chat.send("Ana")

    assert _texts(replies) == [("GA-571", "Gastos\nEsa pregunta ya no está abierta.")]
    assert await _focus(db_pool) == ("expenses", "home", {})
    again = await chat.send("Ana")
    assert [sent.rule_id for sent in again] == ["GA-001"]
    assert await _rows(db_pool) == []


async def test_a_stale_button_while_a_name_is_asked_drops_the_name_focus(
    db_pool: Pool, tmp_path: Path
) -> None:
    """R-G45: a button for a stale line drops the name focus before refusing it."""
    sheet, folders = FakeSheet(), FakeFolders("root")
    chat = _chat(db_pool, tmp_path, sheet=sheet, folders=folders)
    await _matched(db_pool, (Line(DAY, "TRANSFERENCIA EJEMPLO", "out", Decimal("100.00")),))
    await chat.press(_id("loan"))
    async with db_pool.connection() as conn:
        assert await bank_api.answer_line(conn, ("BA-PEN", 2026, 11, 1), "exchange", row_id=901)
        await conn.commit()

    replies = await chat.press(_id("xo"))

    assert _texts(replies) == [("GA-571", "Gastos\nEsa pregunta ya no está abierta.")]
    assert await _focus(db_pool) == ("expenses", "home", {})


async def test_an_empty_name_asks_again(db_pool: Pool, tmp_path: Path) -> None:
    """R-G45: an empty or blank typed name asks for it again and stores nothing."""
    sheet, folders = FakeSheet(), FakeFolders("root")
    chat = _chat(db_pool, tmp_path, sheet=sheet, folders=folders)
    await _matched(
        db_pool,
        (Line(DAY, "TRANSFERENCIA EJEMPLO", "out", Decimal("100.00")),),
    )
    await chat.press(_id("oth"))

    replies = await chat.send("   ")

    assert _texts(replies) == [("GA-593", "Gastos\nEscribe un nombre corto.")]
    assert await _line(db_pool) == (None, None, None, False)
    assert await _rows(db_pool) == []
    assert await _focus(db_pool) == ("expenses", "linother", {"line": "BA-PEN:2026-11:1"})


async def test_with_the_sheet_unavailable_the_answer_is_stored_and_the_next_line_asked(
    db_pool: Pool, tmp_path: Path
) -> None:
    """R-G45: a sheet failure leaves the answer and its row stored and still asks the next line."""
    sheet, folders = FakeSheet(), FakeFolders("root")
    chat = _chat(db_pool, tmp_path, sheet=sheet, folders=folders)
    await _matched(
        db_pool,
        (
            Line(DAY, "TRANSFERENCIA UNO", "out", Decimal("100.00")),
            Line(DAY, "TRANSFERENCIA DOS", "out", Decimal("200.00")),
        ),
    )
    sheet.fail("read", 1)

    replies = await chat.press(_id("xo"))

    assert _texts(replies) == [
        ("GA-594", "Gastos\nAnotado en el libro: Cambio de moneda."),
        (
            "GA-037",
            'Gastos · Banco A · PEN · 14/11/2026 · salida S/ 200.00\n"TRANSFERENCIA DOS"\n¿Qué es?',
        ),
    ]
    (row,) = await _rows(db_pool)
    assert (row.kind, row.state, row.out_pen) == ("transfer", "pending", Decimal("100.00"))
    assert sheet.writes == []
    assert await _line(db_pool) == ("exchange_own", None, row.id, False)
    assert await _line(db_pool, ("BA-PEN", 2026, 11, 2)) == (None, None, None, True)


async def test_another_button_drops_the_name_being_asked(db_pool: Pool, tmp_path: Path) -> None:
    """R-G45: after loan, another button closes the name step, so later text writes no row."""
    chat = _chat(db_pool, tmp_path, sheet=FakeSheet(), folders=FakeFolders("root"))
    await _matched(db_pool, (Line(DAY, "TRANSFERENCIA EJEMPLO", "out", Decimal("100.00")),))

    await chat.press(_id("loan"))
    await chat.press(_id("exp"))
    await chat.send("Ana")

    assert await _rows(db_pool) == []
    assert (await _line(db_pool))[0] == "expense"


async def test_sale_offers_the_matching_row_within_the_window(db_pool: Pool, tmp_path: Path) -> None:
    """E-D824: a sale answer offers the matching book row within 7 days, right after GA-596."""
    sheet, folders = FakeSheet(), FakeFolders("root")
    chat = _chat(db_pool, tmp_path, sheet=sheet, folders=folders)
    await _matched(db_pool, (Line(DAY, "COBRO EJEMPLO", "out", Decimal("100.00")),))
    row_id = await _book_row(db_pool, day=date(2026, 11, 18), concept="Factura A")

    replies = await chat.press(_id("sale"))

    assert _texts(replies) == [
        ("GA-596", "Gastos\nRegístralo como cobro en la venta; después lo reconozco."),
        ("GA-605", "Gastos\nEncontré filas del libro con el mismo monto:"),
    ]
    assert [(button.id, button.title) for button in replies[1].buttons] == [
        (f"gas_lin_pick:BA-PEN:2026-11:1:{row_id}", "18/11/2026 Factura A"),
        ("gas_lin_none:BA-PEN:2026-11:1", "Ninguna"),
    ]
    assert await _line(db_pool) == ("sale", None, None, False)
    assert sheet.writes == []


async def test_sale_offer_skips_rows_outside_window_other_amount_and_linked(
    db_pool: Pool, tmp_path: Path
) -> None:
    """E-D824: a row 8 days away, another amount and an already linked row are not offered."""
    sheet, folders = FakeSheet(), FakeFolders("root")
    chat = _chat(db_pool, tmp_path, sheet=sheet, folders=folders)
    await _matched(
        db_pool,
        (
            Line(DAY, "COBRO EJEMPLO", "out", Decimal("100.00")),
            Line(DAY, "OTRO EJEMPLO", "out", Decimal("100.00")),
        ),
    )
    near = await _book_row(db_pool, day=date(2026, 11, 18), concept="Cerca")
    await _book_row(db_pool, day=date(2026, 11, 22), concept="Lejos")
    await _book_row(db_pool, day=date(2026, 11, 18), out_pen=Decimal("200.00"), concept="Otro monto")
    linked = await _book_row(db_pool, day=date(2026, 11, 18), concept="Ya unida")
    async with db_pool.connection() as conn:
        assert await bank_api.link_line(conn, ("BA-PEN", 2026, 11, 2), linked)
        await conn.commit()

    replies = await chat.press(_id("sale"))

    assert [button.id for button in replies[1].buttons] == [
        f"gas_lin_pick:BA-PEN:2026-11:1:{near}",
        "gas_lin_none:BA-PEN:2026-11:1",
    ]


async def test_pick_links_the_line_and_replies_ga_607_with_undo(db_pool: Pool, tmp_path: Path) -> None:
    """E-D824: a pick links the sale line and replies GA-607 with a Deshacer button."""
    sheet, folders = FakeSheet(), FakeFolders("root")
    chat = _chat(db_pool, tmp_path, sheet=sheet, folders=folders)
    await _matched(db_pool, (Line(DAY, "COBRO EJEMPLO", "out", Decimal("100.00")),))
    row_id = await _book_row(db_pool, day=date(2026, 11, 18), concept="Factura A")
    await chat.press(_id("sale"))

    replies = await chat.press(f"gas_lin_pick:BA-PEN:2026-11:1:{row_id}")

    assert _texts(replies) == [("GA-607", 'Gastos\nListo: unida a "Factura A" (18/11/2026).')]
    assert [(button.id, button.title) for button in replies[0].buttons] == [
        (f"gas_lin_undo:BA-PEN:2026-11:1:{row_id}", "Deshacer"),
    ]
    assert await _line(db_pool) == ("sale", None, row_id, False)
    assert sheet.writes == []


async def test_none_leaves_the_line_open_and_links_nothing(db_pool: Pool, tmp_path: Path) -> None:
    """E-D824: Ninguna replies GA-609, leaves the sale line open and links nothing."""
    sheet, folders = FakeSheet(), FakeFolders("root")
    chat = _chat(db_pool, tmp_path, sheet=sheet, folders=folders)
    await _matched(db_pool, (Line(DAY, "COBRO EJEMPLO", "out", Decimal("100.00")),))
    await _book_row(db_pool, day=date(2026, 11, 18), concept="Factura A")
    await chat.press(_id("sale"))

    replies = await chat.press("gas_lin_none:BA-PEN:2026-11:1")

    assert _texts(replies) == [("GA-609", "Gastos\nQueda pendiente. Lo encuentras en «Estados de cuenta».")]
    assert await _line(db_pool) == ("sale", None, None, False)
    assert sheet.writes == []


async def test_undo_removes_the_link_and_replies_ga_610(db_pool: Pool, tmp_path: Path) -> None:
    """E-D824: Deshacer unlinks the sale line again and replies GA-610."""
    sheet, folders = FakeSheet(), FakeFolders("root")
    chat = _chat(db_pool, tmp_path, sheet=sheet, folders=folders)
    await _matched(db_pool, (Line(DAY, "COBRO EJEMPLO", "out", Decimal("100.00")),))
    row_id = await _book_row(db_pool, day=date(2026, 11, 18), concept="Factura A")
    await chat.press(_id("sale"))
    await chat.press(f"gas_lin_pick:BA-PEN:2026-11:1:{row_id}")

    replies = await chat.press(f"gas_lin_undo:BA-PEN:2026-11:1:{row_id}")

    assert _texts(replies) == [("GA-610", "Gastos\nQuité la unión. La línea sigue pendiente.")]
    assert await _line(db_pool) == ("sale", None, None, False)
    assert sheet.writes == []


async def test_a_pick_for_a_row_linked_meanwhile_replies_ga_571(db_pool: Pool, tmp_path: Path) -> None:
    """E-D824: a pick whose row was linked meanwhile replies GA-571 and links nothing."""
    sheet, folders = FakeSheet(), FakeFolders("root")
    chat = _chat(db_pool, tmp_path, sheet=sheet, folders=folders)
    await _matched(
        db_pool,
        (
            Line(DAY, "COBRO EJEMPLO", "out", Decimal("100.00")),
            Line(DAY, "OTRO EJEMPLO", "out", Decimal("100.00")),
        ),
    )
    row_id = await _book_row(db_pool, day=date(2026, 11, 18), concept="Factura A")
    await chat.press(_id("sale"))
    async with db_pool.connection() as conn:
        assert await bank_api.link_line(conn, ("BA-PEN", 2026, 11, 2), row_id)
        await conn.commit()

    replies = await chat.press(f"gas_lin_pick:BA-PEN:2026-11:1:{row_id}")

    assert _texts(replies) == [("GA-571", "Gastos\nEsa pregunta ya no está abierta.")]
    assert await _line(db_pool) == ("sale", None, None, False)
    assert await _line(db_pool, ("BA-PEN", 2026, 11, 2)) == (None, None, row_id, True)


async def test_sale_offer_days_three_offers_only_the_three_day_row(db_pool: Pool, tmp_path: Path) -> None:
    """E-D824: with sale_offer_days 3 only the 3-day row is offered, not the 4-day one."""
    sheet, folders = FakeSheet(), FakeFolders("root")
    chat = _chat(db_pool, tmp_path, sheet=sheet, folders=folders)
    chat.erp_modules["expenses"]["sale_offer_days"] = 3
    await _matched(db_pool, (Line(DAY, "COBRO EJEMPLO", "out", Decimal("100.00")),))
    three = await _book_row(db_pool, day=date(2026, 11, 17), concept="Tres días")
    await _book_row(db_pool, day=date(2026, 11, 18), concept="Cuatro días")

    replies = await chat.press(_id("sale"))

    assert [button.id for button in replies[1].buttons] == [
        f"gas_lin_pick:BA-PEN:2026-11:1:{three}",
        "gas_lin_none:BA-PEN:2026-11:1",
    ]


async def test_a_pick_tapped_twice_replies_ga_571_the_second_time(db_pool: Pool, tmp_path: Path) -> None:
    """E-D824: tapping the same pick button twice replies GA-571 the second time."""
    sheet, folders = FakeSheet(), FakeFolders("root")
    chat = _chat(db_pool, tmp_path, sheet=sheet, folders=folders)
    await _matched(db_pool, (Line(DAY, "COBRO EJEMPLO", "out", Decimal("100.00")),))
    row_id = await _book_row(db_pool, day=date(2026, 11, 18), concept="Factura A")
    await chat.press(_id("sale"))
    pick = f"gas_lin_pick:BA-PEN:2026-11:1:{row_id}"
    assert [sent.rule_id for sent in await chat.press(pick)] == ["GA-607"]

    replies = await chat.press(pick)

    assert _texts(replies) == [("GA-571", "Gastos\nEsa pregunta ya no está abierta.")]
    assert await _line(db_pool) == ("sale", None, row_id, False)


async def test_a_second_pick_after_a_pick_replies_ga_571_and_keeps_the_first_link(
    db_pool: Pool, tmp_path: Path
) -> None:
    """E-D824: picking a second offered row replies GA-571 and keeps the first link."""
    sheet, folders = FakeSheet(), FakeFolders("root")
    chat = _chat(db_pool, tmp_path, sheet=sheet, folders=folders)
    await _matched(db_pool, (Line(DAY, "COBRO EJEMPLO", "out", Decimal("100.00")),))
    first = await _book_row(db_pool, day=date(2026, 11, 18), concept="Factura A")
    second = await _book_row(db_pool, day=date(2026, 11, 19), concept="Factura B")
    await chat.press(_id("sale"))
    await chat.press(f"gas_lin_pick:BA-PEN:2026-11:1:{first}")

    replies = await chat.press(f"gas_lin_pick:BA-PEN:2026-11:1:{second}")

    assert _texts(replies) == [("GA-571", "Gastos\nEsa pregunta ya no está abierta.")]
    assert await _line(db_pool) == ("sale", None, first, False)
    assert sheet.writes == []


async def test_a_pick_on_a_line_answered_as_expense_replies_ga_571_and_links_nothing(
    db_pool: Pool, tmp_path: Path
) -> None:
    """E-D824: a pick after the line was answered as expense replies GA-571 and links nothing."""
    sheet, folders = FakeSheet(), FakeFolders("root")
    chat = _chat(db_pool, tmp_path, sheet=sheet, folders=folders)
    await _matched(db_pool, (Line(DAY, "COBRO EJEMPLO", "out", Decimal("100.00")),))
    row_id = await _book_row(db_pool, day=date(2026, 11, 18), concept="Factura A")
    await chat.press(_id("sale"))
    await chat.press(_id("exp"))

    replies = await chat.press(f"gas_lin_pick:BA-PEN:2026-11:1:{row_id}")

    assert _texts(replies) == [("GA-571", "Gastos\nEsa pregunta ya no está abierta.")]
    assert await _line(db_pool) == ("expense", None, None, False)
    assert sheet.writes == []


async def test_a_sale_offers_a_row_across_a_month_boundary(db_pool: Pool, tmp_path: Path) -> None:
    """E-D824: a row 6 days after the last day of a month is offered across the month boundary."""
    sheet, folders = FakeSheet(), FakeFolders("root")
    chat = _chat(db_pool, tmp_path, sheet=sheet, folders=folders)
    await _matched(
        db_pool,
        (Line(date(2026, 11, 30), "COBRO EJEMPLO", "out", Decimal("100.00")),),
        month=11,
    )
    row_id = await _book_row(db_pool, day=date(2026, 12, 6), concept="Factura Decembrina")

    replies = await chat.press(_id("sale"))

    assert _texts(replies)[1] == ("GA-605", "Gastos\nEncontré filas del libro con el mismo monto:")
    assert [button.id for button in replies[1].buttons] == [
        f"gas_lin_pick:BA-PEN:2026-11:1:{row_id}",
        "gas_lin_none:BA-PEN:2026-11:1",
    ]


async def test_more_than_eight_offered_rows_get_eight_picks_and_ninguna(
    db_pool: Pool, tmp_path: Path
) -> None:
    """E-D824: with more than eight offered rows only eight get a pick button, then Ninguna."""
    sheet, folders = FakeSheet(), FakeFolders("root")
    chat = _chat(db_pool, tmp_path, sheet=sheet, folders=folders)
    await _matched(db_pool, (Line(DAY, "COBRO EJEMPLO", "out", Decimal("100.00")),))
    row_ids = [
        await _book_row(db_pool, day=date(2026, 11, 16), concept=f"Fila {number}") for number in range(10)
    ]

    replies = await chat.press(_id("sale"))

    assert [button.id for button in replies[1].buttons] == [
        *(f"gas_lin_pick:BA-PEN:2026-11:1:{row_id}" for row_id in row_ids[:8]),
        "gas_lin_none:BA-PEN:2026-11:1",
    ]


async def test_undo_tapped_twice_replies_ga_571_the_second_time(db_pool: Pool, tmp_path: Path) -> None:
    """E-D824: tapping Deshacer twice replies GA-571 the second time and changes nothing."""
    sheet, folders = FakeSheet(), FakeFolders("root")
    chat = _chat(db_pool, tmp_path, sheet=sheet, folders=folders)
    await _matched(db_pool, (Line(DAY, "COBRO EJEMPLO", "out", Decimal("100.00")),))
    row_id = await _book_row(db_pool, day=date(2026, 11, 18), concept="Factura A")
    await chat.press(_id("sale"))
    await chat.press(f"gas_lin_pick:BA-PEN:2026-11:1:{row_id}")
    undo = f"gas_lin_undo:BA-PEN:2026-11:1:{row_id}"
    assert [sent.rule_id for sent in await chat.press(undo)] == ["GA-610"]

    replies = await chat.press(undo)

    assert _texts(replies) == [("GA-571", "Gastos\nEsa pregunta ya no está abierta.")]
    assert await _line(db_pool) == ("sale", None, None, False)
    assert sheet.writes == []


@pytest.mark.parametrize(
    ("row_day", "has_undo"),
    [(date(2026, 11, 16), False), (date(2026, 11, 19), True)],
    ids=["two_days", "five_days"],
)
async def test_pick_offers_undo_only_more_than_three_days_away(
    db_pool: Pool, tmp_path: Path, row_day: date, has_undo: bool
) -> None:
    """E-D824: a pick 2 days away replies GA-607 with no buttons; a pick 5 days away has Deshacer."""
    sheet, folders = FakeSheet(), FakeFolders("root")
    chat = _chat(db_pool, tmp_path, sheet=sheet, folders=folders)
    await _matched(db_pool, (Line(DAY, "COBRO EJEMPLO", "out", Decimal("100.00")),))
    row_id = await _book_row(db_pool, day=row_day, concept="Factura A")
    await chat.press(_id("sale"))

    replies = await chat.press(f"gas_lin_pick:BA-PEN:2026-11:1:{row_id}")

    expected = [(f"gas_lin_undo:BA-PEN:2026-11:1:{row_id}", "Deshacer")] if has_undo else []
    assert _texts(replies) == [
        ("GA-607", f'Gastos\nListo: unida a "Factura A" ({row_day.strftime("%d/%m/%Y")}).')
    ]
    assert [(button.id, button.title) for button in replies[0].buttons] == expected
    assert await _line(db_pool) == ("sale", None, row_id, False)


async def test_sale_offer_includes_seven_days_and_excludes_eight(db_pool: Pool, tmp_path: Path) -> None:
    """E-D824: with default settings a row 7 days away is offered and one 8 days away is not."""
    sheet, folders = FakeSheet(), FakeFolders("root")
    chat = _chat(db_pool, tmp_path, sheet=sheet, folders=folders)
    await _matched(db_pool, (Line(DAY, "COBRO EJEMPLO", "out", Decimal("100.00")),))
    seven = await _book_row(db_pool, day=date(2026, 11, 21), concept="Siete días")
    await _book_row(db_pool, day=date(2026, 11, 22), concept="Ocho días")

    replies = await chat.press(_id("sale"))

    assert [button.id for button in replies[1].buttons] == [
        f"gas_lin_pick:BA-PEN:2026-11:1:{seven}",
        "gas_lin_none:BA-PEN:2026-11:1",
    ]


async def test_after_undo_the_same_row_is_offered_again_to_another_sale_line(
    db_pool: Pool, tmp_path: Path
) -> None:
    """E-D824: after linking and undoing, the same row is offered again and picked by the second line."""
    sheet, folders = FakeSheet(), FakeFolders("root")
    chat = _chat(db_pool, tmp_path, sheet=sheet, folders=folders)
    await _matched(
        db_pool,
        (
            Line(DAY, "COBRO UNO", "out", Decimal("100.00")),
            Line(DAY, "COBRO DOS", "out", Decimal("100.00")),
        ),
    )
    row_id = await _book_row(db_pool, day=date(2026, 11, 19), concept="Factura A")
    await chat.press(_id("sale"))
    await chat.press(f"gas_lin_pick:BA-PEN:2026-11:1:{row_id}")
    await chat.press(f"gas_lin_undo:BA-PEN:2026-11:1:{row_id}")
    assert await _line(db_pool) == ("sale", None, None, False)

    offered = await chat.press(_id("sale", 2))

    assert [button.id for button in offered[1].buttons] == [
        f"gas_lin_pick:BA-PEN:2026-11:2:{row_id}",
        "gas_lin_none:BA-PEN:2026-11:2",
    ]
    replies = await chat.press(f"gas_lin_pick:BA-PEN:2026-11:2:{row_id}")

    assert [sent.rule_id for sent in replies] == ["GA-607"]
    assert await _line(db_pool, ("BA-PEN", 2026, 11, 2)) == ("sale", None, row_id, True)
    assert await _line(db_pool) == ("sale", None, None, False)


async def test_sale_pick_and_undo_write_nothing_with_the_old_book_archived(
    db_pool: Pool, tmp_path: Path
) -> None:
    """E-D824: with old_book_archived the sale offer, pick and Deshacer still work and write nothing."""
    sheet, folders = FakeSheet(), FakeFolders("root")
    chat = _chat(db_pool, tmp_path, sheet=sheet, folders=folders)
    chat.erp_modules["expenses"]["book"] = {**SETTINGS["book"], "old_book_archived": True}
    chat.erp_modules["expenses"]["generated_book"] = "generated-sheet-id"
    await _matched(db_pool, (Line(DAY, "COBRO EJEMPLO", "out", Decimal("100.00")),))
    row_id = await _book_row(db_pool, day=date(2026, 11, 19), concept="Factura A")

    await chat.press(_id("sale"))
    assert sheet.writes == []
    await chat.press(f"gas_lin_pick:BA-PEN:2026-11:1:{row_id}")
    assert sheet.writes == []
    assert await _line(db_pool) == ("sale", None, row_id, False)
    await chat.press(f"gas_lin_undo:BA-PEN:2026-11:1:{row_id}")

    assert sheet.writes == []
    assert await _line(db_pool) == ("sale", None, None, False)
