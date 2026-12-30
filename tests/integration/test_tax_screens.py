"""R-TX1, R-TX3 to R-TX5: the tax trail's home, month card and payments, against real Postgres."""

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
from psycopg_pool import AsyncConnectionPool

from integration.catalog_chat import (  # noqa: F401  clean_catalog_chat is autouse once imported
    CHANNELS,
    OWNER,
    SENDER,
    CatalogChat,
    Channel,
    Replies,
    clean_catalog_chat,
)
from integration.catalog_db import COMPANY_RUC, catalog_fake_sunat
from integration.expenses_db import clear_expenses
from integration.expenses_fakes import SETTINGS as EXPENSE_SETTINGS
from integration.expenses_fakes import FakeFolders, FakeMedia, FakeSheet
from invoicebot.kernel.pdf_unlock import PdfLocked, UnlockedPdf
from invoicebot.kernel.wiring import ModuleDeps
from invoicebot.modules import AVAILABLE
from invoicebot.modules.tax import records

pytestmark = pytest.mark.asyncio(loop_scope="session")

Pool = AsyncConnectionPool[AsyncConnection[Any]]

#: A fixed day in the owner's time zone (America/Lima): 20/12/2026.
NOW = datetime(2026, 12, 20, 15, tzinfo=UTC)
FACTORIES = {name: AVAILABLE[name] for name in ("admin", "expenses", "tax")}


class _Unlocker:
    async def unlock(self, data: bytes, password_names: Sequence[str]) -> UnlockedPdf:
        raise PdfLocked


@pytest_asyncio.fixture(autouse=True, loop_scope="session")
async def _no_data(db_pool: Pool) -> AsyncIterator[None]:
    """Empty the tax and expenses tables before and after each test."""

    async def clear(conn: AsyncConnection[Any]) -> None:
        await clear_expenses(conn)
        await conn.execute("DELETE FROM tax_links")
        await conn.execute("DELETE FROM tax_files")
        await conn.execute("DELETE FROM tax_refunds")
        await conn.execute("DELETE FROM tax_months")

    async with db_pool.connection() as conn:
        await clear(conn)
    yield
    async with db_pool.connection() as conn:
        await clear(conn)


def _chat(
    pool: Pool, tmp_path: Path, channel: Channel = CHANNELS[0], sender: str = OWNER, **tax: Any
) -> CatalogChat:
    deps = ModuleDeps(
        sunat=catalog_fake_sunat(),
        company_ruc=COMPANY_RUC,
        folders=FakeFolders("root"),
        sheets=FakeSheet(),
        media=FakeMedia(),
        data_dir=tmp_path,
        pdf_unlocker=_Unlocker(),
    )
    chat = CatalogChat(pool, tmp_path, channel, factories=FACTORIES, deps=deps, sender=sender)
    chat.erp_modules = {
        "expenses": EXPENSE_SETTINGS,
        "tax": {"folder_id": "root", **tax},
    }
    return chat


async def _send(chat: CatalogChat, text: str) -> Replies:
    chat.at(NOW)
    return await chat.send(text)


async def _press(chat: CatalogChat, button_id: str) -> Replies:
    chat.at(NOW)
    return await chat.press(button_id)


def _button(replies: Replies, title: str) -> str:
    return next(button.id for reply in replies for button in reply.buttons if button.title == title)


def _titles(replies: Replies) -> list[str]:
    return [button.title for button in replies[-1].buttons]


async def _month(
    pool: Pool, year: int, month: int, *, amount: str | None = None, guide: str | None = None
) -> None:
    async with pool.connection() as conn:
        if amount is not None:
            await records.set_amount(conn, year, month, Decimal(amount))
        mid = await records.month_id(conn, year, month)
        if guide is not None:
            await records.add_file(conn, "guide", f"d-{uuid4().hex}", guide, "admin", month_id=mid)


async def _book_row(
    pool: Pool,
    *,
    day: date = date(2026, 11, 15),
    out_pen: str = "1240.00",
    concept: str = "Pago impuestos",
    state: str = "present",
) -> int:
    async with pool.connection() as conn:
        cur = await conn.execute(
            "INSERT INTO expenses_book_rows (origin, idem_key, sheet_code, row_date, date_text, concept, "
            "out_pen, state) VALUES ('owner', %s, 'BCA', %s, %s, %s, %s, %s) RETURNING id",
            (
                f"tax-screens-{uuid4().hex}",
                day,
                day.isoformat(),
                concept,
                Decimal(out_pen),
                state,
            ),
        )
        row = await cur.fetchone()
    assert row is not None
    return int(row[0])


async def test_a_non_admin_gets_no_tax_reply(db_pool: Pool, tmp_path: Path) -> None:
    """R-TX1: /impuestos answers only the admin area; a compras holder is refused."""
    chat = _chat(db_pool, tmp_path, sender=SENDER)

    replies = await _send(chat, "/impuestos")

    assert replies.texts_with("K-002")
    assert not [reply for reply in replies if (reply.rule_id or "").startswith("IM-")]


async def test_an_empty_home_says_no_month_has_data(db_pool: Pool, tmp_path: Path) -> None:
    """R-TX3: with nothing recorded the home is IM-002, still offering "Otro mes"."""
    chat = _chat(db_pool, tmp_path)

    replies = await _send(chat, "/impuestos")

    assert replies.texts_with("IM-002") == ["Admin\nImpuestos 2026\nTodavía no hay ningún mes con datos."]
    assert "Otro mes" in _titles(replies)


async def test_the_home_lists_a_due_month_and_refunds_in_progress(db_pool: Pool, tmp_path: Path) -> None:
    """R-TX3, R-TX4, R-TX7: a due month and the filed or approved refunds, never a rejected one."""
    await _month(db_pool, 2026, 11, amount="1240.00", guide="Guia_11-2026.pdf")
    async with db_pool.connection() as conn:
        filed = await records.add_refund(conn, 2026, 10, Decimal("8500.00"), date(2026, 10, 10))
        approved = await records.add_refund(conn, 2026, 9, Decimal("6100.00"), date(2026, 9, 5))
        rejected = await records.add_refund(conn, 2026, 8, Decimal("100.00"), date(2026, 8, 1))
        assert filed is not None
        assert approved is not None
        assert rejected is not None
        assert await records.decide_refund(conn, approved, "approved", date(2026, 9, 20)) is True
        assert await records.decide_refund(conn, rejected, "rejected", date(2026, 8, 2)) is True
    chat = _chat(db_pool, tmp_path)

    replies = await _send(chat, "/impuestos")

    [home] = replies.texts_with("IM-001")
    assert "Noviembre · por pagar S/ 1,240.00 (guía recibida)" in home
    assert "Devoluciones en trámite: 2 · S/ 14,600.00" in home
    assert _titles(replies) == ["Noviembre", "Octubre", "Otro mes", "Devoluciones"]


async def test_other_months_are_the_closed_ones_from_the_first_on(db_pool: Pool, tmp_path: Path) -> None:
    """R-TX3, E-D773: "Otro mes" pages the closed months newest first, never this month or older."""
    chat = _chat(db_pool, tmp_path)

    other = await _press(chat, _button(await _send(chat, "/impuestos"), "Otro mes"))

    assert other.texts_with("IM-027")
    assert _titles(other) == [
        "Noviembre",
        "Octubre",
        "Setiembre",
        "Agosto",
        "Julio",
        "Junio",
        "Mayo",
        "Abril",
        "Más",
        "Volver",
    ]
    second = await _press(chat, _button(other, "Más"))
    assert _titles(second) == ["Marzo", "Febrero", "Enero", "Volver"]
    assert not any(button.title == "Diciembre" for reply in other + second for button in reply.buttons)


async def test_other_months_carry_their_year_once_a_month_name_repeats(db_pool: Pool, tmp_path: Path) -> None:
    """R-TX3: past the first year the list holds two Januarys, so each label says its year."""
    chat = _chat(db_pool, tmp_path)
    later = datetime(2027, 3, 5, 15, tzinfo=UTC)
    chat.at(later)
    home = await chat.send("/impuestos")
    chat.at(later)

    other = await chat.press(_button(home, "Otro mes"))

    assert _titles(other)[:3] == ["Febrero 2027", "Enero 2027", "Diciembre 2026"]
    chat.at(later)
    second = await chat.press(_button(other, "Más"))
    assert _titles(second)[-2:] == ["Enero 2026", "Volver"]
    chat.at(later)
    picked = await chat.press(_button(second, "Enero 2026"))
    assert not picked.texts_with("IM-030")
    assert any("enero 2026" in sent.text for sent in picked)


@pytest.mark.parametrize(
    ("today", "first_title"),
    [
        (datetime(2027, 1, 5, 15, tzinfo=UTC), "Diciembre"),
        (datetime(2027, 2, 5, 15, tzinfo=UTC), "Enero 2027"),
    ],
)
async def test_the_year_shows_only_past_twelve_closed_months(
    db_pool: Pool, tmp_path: Path, today: datetime, first_title: str
) -> None:
    """R-TX3: twelve closed months keep plain names; the thirteenth makes a name repeat, so years show."""
    chat = _chat(db_pool, tmp_path)
    chat.at(today)
    home = await chat.send("/impuestos")
    chat.at(today)

    other = await chat.press(_button(home, "Otro mes"))

    assert _titles(other)[0] == first_title


@pytest.mark.parametrize("channel", CHANNELS)
async def test_marking_a_payment_shows_it_and_changes_the_month_state(
    db_pool: Pool, tmp_path: Path, channel: Channel
) -> None:
    """R-TX4, R-TX5: a marked book row is the card's payment, audited, and the month becomes paid."""
    await _month(db_pool, 2026, 11, amount="1240.00", guide="Guia_11-2026.pdf")
    await _book_row(db_pool)
    chat = _chat(db_pool, tmp_path, channel)

    card = await _press(chat, _button(await _send(chat, "/impuestos"), "Noviembre"))
    [before] = card.texts_with("IM-010")
    assert "Guía: Guia_11-2026.pdf · S/ 1,240.00" in before
    assert "Pago: —" in before
    assert "Constancia: —" in before
    assert _titles(card) == ["Marcar pago", "Adjuntar archivo", "Escribir importe", "Volver"]

    offered = await _press(chat, _button(card, "Marcar pago"))
    [lines] = offered.texts_with("IM-011")
    assert '1. 15/11 · BCA · S/ 1,240.00 · "Pago impuestos"' in lines
    assert _titles(offered) == ["1", "No está", "Volver"]

    done = await _press(chat, _button(offered, "1"))
    [after] = done.texts_with("IM-010")
    assert "Pago: 15/11 · S/ 1,240.00" in after
    async with db_pool.connection() as conn:
        cur = await conn.execute("SELECT action FROM k_audit WHERE module = 'tax'")
        assert [row[0] for row in await cur.fetchall()] == ["tax_payment"]
    [home_reply] = (await _send(chat, "/impuestos")).texts_with("IM-001")
    assert "Noviembre · pagado S/ 1,240.00 · falta la constancia" in home_reply


async def test_a_guide_without_an_amount_shows_no_currency(db_pool: Pool, tmp_path: Path) -> None:
    """R-TX2: the card never says "S/ sin importe"."""
    await _month(db_pool, 2026, 11, guide="Guia_11-2026.pdf")
    chat = _chat(db_pool, tmp_path)

    card = await _press(chat, "imp_month_202611")

    [text] = card.texts_with("IM-010")
    assert "Guía: Guia_11-2026.pdf · sin importe" in text


async def test_a_second_press_of_the_same_payment_row_is_refused(db_pool: Pool, tmp_path: Path) -> None:
    """R-TX5: a book row is marked once; pressing it again answers IM-026."""
    await _month(db_pool, 2026, 11, amount="1240.00")
    row_id = await _book_row(db_pool)
    chat = _chat(db_pool, tmp_path)
    card = await _press(chat, "imp_month_202611")
    offered = await _press(chat, _button(card, "Marcar pago"))
    row = _button(offered, "1")
    assert (await _press(chat, row)).texts_with("IM-010")

    again = await _press(chat, row)

    assert again.texts_with("IM-026")
    async with db_pool.connection() as conn:
        cur = await conn.execute("SELECT count(*) FROM tax_links WHERE book_row_id = %s", (row_id,))
        row_count = await cur.fetchone()
    assert row_count == (1,)


async def test_a_gone_row_is_refused_when_pressed(db_pool: Pool, tmp_path: Path) -> None:
    """R-TX5, E-D771: a row that left the book between the list and the press answers IM-030."""
    await _month(db_pool, 2026, 11, amount="1240.00")
    row_id = await _book_row(db_pool)
    chat = _chat(db_pool, tmp_path)
    card = await _press(chat, "imp_month_202611")
    offered = await _press(chat, _button(card, "Marcar pago"))
    row_button = _button(offered, "1")
    async with db_pool.connection() as conn:
        await conn.execute("UPDATE expenses_book_rows SET state = 'gone' WHERE id = %s", (row_id,))

    replies = await _press(chat, row_button)

    assert replies.texts_with("IM-030")


async def test_a_book_row_concept_is_shown_plain_and_cut(db_pool: Pool, tmp_path: Path) -> None:
    """R-TX5: a book row's concept is sheet text, shown as one plain line of bounded length."""
    await _month(db_pool, 2026, 11, amount="1240.00")
    concept = "*Pago* https://evil.example/x " + "z" * 200
    await _book_row(db_pool, concept=concept)
    chat = _chat(db_pool, tmp_path)
    card = await _press(chat, "imp_month_202611")

    offered = await _press(chat, _button(card, "Marcar pago"))

    [text] = offered.texts_with("IM-011")
    assert "http" not in text
    assert "*" not in text
    assert "z" * 60 in text
    assert "z" * 80 not in text


@pytest.mark.parametrize(
    "button_id",
    ["imp_month_202512", "imp_pay_202512", "imp_payrow_202512_1", "imp_month_202612"],
)
async def test_a_month_outside_the_closed_range_is_refused(
    db_pool: Pool, tmp_path: Path, button_id: str
) -> None:
    """R-TX3, E-D773: a month before the first or not yet closed in a button answers IM-030."""
    chat = _chat(db_pool, tmp_path)

    replies = await _press(chat, button_id)

    assert replies.texts_with("IM-030")


async def test_a_typed_amount_with_no_guide_file_says_the_guide_is_missing(
    db_pool: Pool, tmp_path: Path
) -> None:
    """R-TX4: an amount with no guide file never reads as a received guide."""
    await _month(db_pool, 2026, 11, amount="1240.00")
    chat = _chat(db_pool, tmp_path)

    replies = await _send(chat, "/impuestos")

    [home] = replies.texts_with("IM-001")
    assert "Noviembre · por pagar S/ 1,240.00 (falta la guía)" in home
