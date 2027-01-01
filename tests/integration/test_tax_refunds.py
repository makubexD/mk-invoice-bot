"""R-TX7, R-TX8: the tax refund requests, their decisions, credit and files, on real Postgres."""

from __future__ import annotations

from collections.abc import AsyncIterator, Sequence
from contextlib import asynccontextmanager
from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from uuid import uuid4

import pytest
import pytest_asyncio
from psycopg import AsyncConnection
from psycopg.types.json import Jsonb
from psycopg_pool import AsyncConnectionPool

from integration.catalog_chat import (  # noqa: F401  clean_catalog_chat is autouse once imported
    CHANNELS,
    OWNER,
    CatalogChat,
    Channel,
    Replies,
    clean_catalog_chat,
)
from integration.catalog_db import COMPANY_RUC, catalog_fake_sunat
from integration.expenses_db import clear_expenses
from integration.expenses_fakes import SETTINGS as EXPENSE_SETTINGS
from integration.expenses_fakes import FakeFolders, FakeMedia, FakeReader, FakeSheet
from invoicebot.kernel.files import FileText
from invoicebot.kernel.pdf_unlock import PdfLocked, UnlockedPdf
from invoicebot.kernel import wiring
from invoicebot.kernel.wiring import ModuleDeps
from invoicebot.modules import AVAILABLE
from invoicebot.modules.tax import files, screens_resolution
from invoicebot.modules.tax import records as tax_records

pytestmark = pytest.mark.asyncio(loop_scope="session")

Pool = AsyncConnectionPool[AsyncConnection[Any]]

#: A fixed day in the owner's time zone (America/Lima): 20/12/2026.
NOW = datetime(2026, 12, 20, 15, tzinfo=UTC)


@pytest.fixture(autouse=True)
def _pinned_task_clock(monkeypatch: pytest.MonkeyPatch) -> None:
    """The after-commit tasks read the clock the front door was built with: pin it to NOW like the messages."""
    monkeypatch.setattr(wiring, "_utc_now", lambda: NOW)
FACTORIES = {name: AVAILABLE[name] for name in ("admin", "expenses", "tax")}

_PDF = b"%PDF-1.4 tax refund"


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


def _chat(  # noqa: PLR0913 - the deps a test may swap, then the tax settings
    pool: Pool,
    tmp_path: Path,
    folders: FakeFolders | None = None,
    media: FakeMedia | None = None,
    reader: FakeReader | None = None,
    channel: Channel = CHANNELS[0],
    sender: str = OWNER,
    **tax: Any,
) -> CatalogChat:
    deps = ModuleDeps(
        sunat=catalog_fake_sunat(),
        company_ruc=COMPANY_RUC,
        folders=folders or FakeFolders("root"),
        sheets=FakeSheet(),
        media=media or FakeMedia(),
        data_dir=tmp_path,
        pdf_unlocker=_Unlocker(),
        reader=reader,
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


async def _send_file(chat: CatalogChat, name: str, mime: str, data: bytes) -> Replies:
    chat.at(NOW)
    return await chat.send_file(name, mime, data)


def _button(replies: Replies, title: str) -> str:
    return next(button.id for reply in replies for button in reply.buttons if button.title == title)


def _titles(replies: Replies) -> list[str]:
    return [button.title for button in replies[-1].buttons]


async def _seed_refund(
    pool: Pool,
    *,
    year: int = 2026,
    month: int = 10,
    amount: str = "8500.00",
    filed_on: date | None = None,
) -> int:
    async with pool.connection() as conn:
        cur = await conn.execute(
            "INSERT INTO tax_refunds (year, month, amount, filed_on, state) "
            "VALUES (%s, %s, %s, %s, 'filed') RETURNING id",
            (year, month, Decimal(amount), filed_on or date(year, month, 10)),
        )
        row = await cur.fetchone()
    assert row is not None
    return int(row[0])


async def _book_row(
    pool: Pool,
    *,
    day: date,
    out_pen: str | None = None,
    in_pen: str | None = None,
    concept: str = "Movimiento",
    state: str = "present",
) -> int:
    async with pool.connection() as conn:
        cur = await conn.execute(
            "INSERT INTO expenses_book_rows (origin, idem_key, sheet_code, row_date, date_text, concept, "
            "in_pen, out_pen, state) VALUES ('owner', %s, 'BCA', %s, %s, %s, %s, %s, %s) RETURNING id",
            (
                f"tax-refunds-{uuid4().hex}",
                day,
                day.isoformat(),
                concept,
                None if in_pen is None else Decimal(in_pen),
                None if out_pen is None else Decimal(out_pen),
                state,
            ),
        )
        row = await cur.fetchone()
    assert row is not None
    return int(row[0])


async def _open_list(chat: CatalogChat) -> Replies:
    home = await _send(chat, "/impuestos")
    return await _press(chat, _button(home, "Devoluciones"))


async def _start_request(chat: CatalogChat, month_title: str, text: str) -> Replies:
    listed = await _open_list(chat)
    months = await _press(chat, _button(listed, "Nueva solicitud"))
    await _press(chat, _button(months, month_title))
    return await _send(chat, text)


async def _approve_today(chat: CatalogChat, card: Replies) -> Replies:
    asked = await _press(chat, _button(card, "Aprobada"))
    assert asked.texts_with("IM-149")
    return await _press(chat, _button(asked, "Hoy"))


async def _open_card(chat: CatalogChat, title: str = "1") -> Replies:
    listed = await _open_list(chat)
    return await _press(chat, _button(listed, title))


async def test_home_offers_an_empty_refunds_list(db_pool: Pool, tmp_path: Path) -> None:
    """R-TX7: "Devoluciones" on the home opens an empty list still offering a new request."""
    chat = _chat(db_pool, tmp_path)

    listed = await _open_list(chat)

    assert listed.texts_with("IM-022") == ["Admin\nDevoluciones de IGV\nTodavía no hay solicitudes."]
    assert _titles(listed) == ["Nueva solicitud", "Volver"]


async def test_a_request_without_a_date_is_filed_today(db_pool: Pool, tmp_path: Path) -> None:
    """R-TX7: a new request with just an amount is filed on today's date and shows its card."""
    chat = _chat(db_pool, tmp_path)

    replies = await _start_request(chat, "Noviembre", "8500.00")

    [card] = replies.texts_with("IM-021")
    assert "Devolución · noviembre 2026 · S/ 8,500.00" in card
    assert "Estado: presentada 20/12" in card
    assert "Archivos: —" in card
    assert _titles(replies) == ["Aprobada", "Marcar abono", "Rechazada", "Adjuntar archivo", "Volver"]
    async with db_pool.connection() as conn:
        cur = await conn.execute("SELECT year, month, amount, filed_on, state FROM tax_refunds")
        assert await cur.fetchall() == [(2026, 11, Decimal("8500.00"), date(2026, 12, 20), "filed")]


async def test_a_request_with_a_date_keeps_that_day(db_pool: Pool, tmp_path: Path) -> None:
    """R-TX7: a request typed with ``dd/mm`` keeps that day as the day filed."""
    chat = _chat(db_pool, tmp_path)

    replies = await _start_request(chat, "Noviembre", "8500.00 10/11")

    [card] = replies.texts_with("IM-021")
    assert "Estado: presentada 10/11" in card
    async with db_pool.connection() as conn:
        cur = await conn.execute("SELECT filed_on FROM tax_refunds")
        assert await cur.fetchall() == [(date(2026, 11, 10),)]


@pytest.mark.parametrize("typed", ["8500.00 25/12/2026", "8500.00 32/11", "8500.00 manana"])
async def test_a_bad_or_future_date_is_refused(db_pool: Pool, tmp_path: Path, typed: str) -> None:
    """R-TX7: an invalid or future date answers IM-031 and files nothing."""
    chat = _chat(db_pool, tmp_path)

    replies = await _start_request(chat, "Noviembre", typed)

    assert replies.texts_with("IM-031")
    async with db_pool.connection() as conn:
        cur = await conn.execute("SELECT count(*) FROM tax_refunds")
        assert await cur.fetchone() == (0,)


async def test_a_second_live_request_of_the_month_is_refused(db_pool: Pool, tmp_path: Path) -> None:
    """R-TX7: one live request per month; a second one answers IM-028."""
    await _seed_refund(db_pool, month=11)
    chat = _chat(db_pool, tmp_path)

    replies = await _start_request(chat, "Noviembre", "9000.00")

    assert replies.texts_with("IM-028")
    async with db_pool.connection() as conn:
        cur = await conn.execute("SELECT count(*) FROM tax_refunds")
        assert await cur.fetchone() == (1,)


async def test_approved_request_lists_credit_inflows_and_becomes_paid(db_pool: Pool, tmp_path: Path) -> None:
    """R-TX8: an approved request lists only inflows, and a tap links the row and sets it paid."""
    refund_id = await _seed_refund(db_pool, month=10, amount="8500.00")
    inflow = await _book_row(db_pool, day=date(2026, 10, 15), in_pen="8500.00", concept="Devolucion SUNAT")
    await _book_row(db_pool, day=date(2026, 10, 16), out_pen="1240.00", concept="Pago impuestos")
    await _book_row(db_pool, day=date(2026, 9, 30), in_pen="999.00", concept="Antes del mes")
    chat = _chat(db_pool, tmp_path)

    card = await _open_card(chat)
    assert "Estado: presentada 10/10" in card.texts_with("IM-021")[0]
    approved = await _approve_today(chat, card)
    assert "Estado: aprobada 20/12" in approved.texts_with("IM-021")[0]
    assert _titles(approved) == ["Marcar abono", "Rechazada", "Adjuntar archivo", "Volver"]

    single = await _press(chat, _button(approved, "Marcar abono"))
    assert single.texts_with("IM-148")
    assert _titles(single) == ["Sí, es ese", "Otro", "Volver"]
    offered = await _press(chat, _button(single, "Otro"))
    [lines] = offered.texts_with("IM-029")
    assert '1. 15/10 · BCA · S/ 8,500.00 · "Devolucion SUNAT"' in lines
    assert "Pago impuestos" not in lines
    assert "Antes del mes" not in lines
    assert _titles(offered) == ["1", "No está", "Volver"]

    paid = await _press(chat, _button(offered, "1"))
    [after] = paid.texts_with("IM-021")
    assert "Estado: abonada 15/10" in after
    assert _titles(paid) == ["Adjuntar archivo", "Volver"]
    async with db_pool.connection() as conn:
        cur = await conn.execute(
            "SELECT state, decided_on, paid_on FROM tax_refunds WHERE id = %s", (refund_id,)
        )
        assert await cur.fetchone() == ("paid", date(2026, 12, 20), date(2026, 10, 15))
        cur = await conn.execute(
            "SELECT book_row_id, refund_id FROM tax_links WHERE book_row_id = %s", (inflow,)
        )
        assert await cur.fetchone() == (inflow, refund_id)


async def test_one_inflow_of_the_amount_is_offered_alone_and_one_tap_credits_it(
    db_pool: Pool, tmp_path: Path
) -> None:
    """R-TX21: one inflow has the request's amount: it is offered alone; "Sí, es ese" links and pays."""
    refund_id = await _seed_refund(db_pool, month=10, amount="8500.00")
    inflow = await _book_row(db_pool, day=date(2026, 10, 15), in_pen="8500.00", concept="Devolucion SUNAT")
    await _book_row(db_pool, day=date(2026, 10, 16), in_pen="320.00", concept="Cambio de moneda")
    chat = _chat(db_pool, tmp_path)

    card = await _open_card(chat)
    single = await _press(chat, _button(card, "Marcar abono"))
    [text] = single.texts_with("IM-148")
    assert "Devolucion SUNAT" in text
    assert "Cambio de moneda" not in text

    paid = await _press(chat, _button(single, "Sí, es ese"))
    assert "Estado: abonada 15/10" in paid.texts_with("IM-021")[0]
    async with db_pool.connection() as conn:
        cur = await conn.execute("SELECT book_row_id FROM tax_links WHERE refund_id = %s", (refund_id,))
        assert await cur.fetchone() == (inflow,)


async def test_several_inflows_of_the_amount_show_the_full_list(db_pool: Pool, tmp_path: Path) -> None:
    """R-TX21: several inflows of the amount: the list of every unmarked inflow, as before."""
    await _seed_refund(db_pool, month=10, amount="8500.00")
    for day in (15, 16):
        await _book_row(db_pool, day=date(2026, 10, day), in_pen="8500.00")
    await _book_row(db_pool, day=date(2026, 10, 20), in_pen="320.00")
    chat = _chat(db_pool, tmp_path)

    card = await _open_card(chat)
    offered = await _press(chat, _button(card, "Marcar abono"))

    assert offered.texts_with("IM-029")
    assert not offered.texts_with("IM-148")
    assert not offered.texts_with("IM-156")


async def test_no_inflow_of_the_amount_says_the_credit_is_not_in_the_book_yet(
    db_pool: Pool, tmp_path: Path
) -> None:
    """R-TX21: no inflow of the amount since the filing: no numbered row, the list stays behind a button."""
    await _seed_refund(db_pool, month=10, amount="8500.00", filed_on=date(2026, 10, 10))
    await _book_row(db_pool, day=date(2026, 10, 5), in_pen="8500.00", concept="Antes de presentar")
    await _book_row(db_pool, day=date(2026, 10, 20), in_pen="320.00", concept="Cambio de moneda")
    chat = _chat(db_pool, tmp_path)

    card = await _open_card(chat)
    not_yet = await _press(chat, _button(card, "Marcar abono"))

    [text] = not_yet.texts_with("IM-156")
    assert "S/ 8,500.00" in text
    assert "10/10/2026" in text
    assert "Antes de presentar" not in text
    assert "Cambio de moneda" not in text
    assert _titles(not_yet) == ["Ver otros ingresos", "Volver"]
    assert not not_yet.texts_with("IM-029")
    assert not not_yet.texts_with("IM-148")

    offered = await _press(chat, _button(not_yet, "Ver otros ingresos"))
    [lines] = offered.texts_with("IM-029")
    assert "Cambio de moneda" in lines
    assert "Antes de presentar" in lines
    assert _titles(offered) == ["1", "2", "No está", "Volver"]
    async with db_pool.connection() as conn:
        cur = await conn.execute("SELECT count(*) FROM tax_links")
        assert await cur.fetchone() == (0,)


async def test_a_book_with_no_inflow_says_not_yet_and_then_that_there_is_none(
    db_pool: Pool, tmp_path: Path
) -> None:
    """R-TX21: no inflow at all: the same first answer; "Ver otros ingresos" then says the book has none."""
    await _seed_refund(db_pool, month=10, amount="8500.00")
    chat = _chat(db_pool, tmp_path)

    card = await _open_card(chat)
    not_yet = await _press(chat, _button(card, "Marcar abono"))
    assert not_yet.texts_with("IM-156")
    assert _titles(not_yet) == ["Ver otros ingresos", "Volver"]

    none = await _press(chat, _button(not_yet, "Ver otros ingresos"))
    assert none.texts_with("IM-025")
    assert _titles(none) == ["Volver"]


async def test_the_list_behind_the_button_pages_with_mas(db_pool: Pool, tmp_path: Path) -> None:
    """R-TX8, R-TX21: with no match, "Ver otros ingresos" lists eight rows and "Más" shows the rest."""
    await _seed_refund(db_pool, month=10, amount="8500.00")
    for day in range(11, 20):
        await _book_row(db_pool, day=date(2026, 10, day), in_pen="320.00", concept=f"Ingreso {day}")
    chat = _chat(db_pool, tmp_path)

    card = await _open_card(chat)
    not_yet = await _press(chat, _button(card, "Marcar abono"))
    first = await _press(chat, _button(not_yet, "Ver otros ingresos"))
    [lines] = first.texts_with("IM-029")
    assert "Ingreso 19" in lines
    assert "Ingreso 11" not in lines
    assert "Más" in _titles(first)

    second = await _press(chat, _button(first, "Más"))
    [rest] = second.texts_with("IM-029")
    assert "Ingreso 11" in rest
    assert not second.texts_with("IM-156")
    assert _titles(second) == ["1", "No está", "Volver"]


async def test_an_inflow_of_the_amount_on_the_filing_day_is_offered_alone(
    db_pool: Pool, tmp_path: Path
) -> None:
    """R-TX21: the day filed counts: an inflow of the amount on that day is the single row offered."""
    await _seed_refund(db_pool, month=10, amount="8500.00", filed_on=date(2026, 10, 10))
    await _book_row(db_pool, day=date(2026, 10, 10), in_pen="8500.00", concept="Devolucion SUNAT")
    await _book_row(db_pool, day=date(2026, 10, 5), in_pen="8500.00", concept="Antes de presentar")
    chat = _chat(db_pool, tmp_path)

    card = await _open_card(chat)
    single = await _press(chat, _button(card, "Marcar abono"))

    [text] = single.texts_with("IM-148")
    assert "Devolucion SUNAT" in text
    assert "Antes de presentar" not in text


async def test_a_rejected_request_has_no_decision_buttons(db_pool: Pool, tmp_path: Path) -> None:
    """R-TX8: a rejected request offers only attaching a file and going back."""
    await _seed_refund(db_pool, month=9)
    chat = _chat(db_pool, tmp_path)
    card = await _open_card(chat)

    rejected = await _press(chat, _button(card, "Rechazada"))

    assert "Estado: rechazada 20/12" in rejected.texts_with("IM-021")[0]
    assert _titles(rejected) == ["Adjuntar archivo", "Volver"]


async def test_a_stale_approve_press_on_a_paid_request_is_refused(db_pool: Pool, tmp_path: Path) -> None:
    """R-TX8: pressing an old "Aprobada" button on a paid request answers IM-030."""
    await _seed_refund(db_pool, month=8)
    await _book_row(db_pool, day=date(2026, 8, 20), in_pen="8500.00", concept="Devolucion")
    chat = _chat(db_pool, tmp_path)
    card = await _open_card(chat)
    approve_button = _button(await _press(chat, _button(card, "Aprobada")), "Hoy")
    approved = await _press(chat, approve_button)
    offered = await _press(chat, _button(approved, "Marcar abono"))
    paid = await _press(chat, _button(offered, "Sí, es ese"))
    assert paid.texts_with("IM-021")

    stale = await _press(chat, approve_button)

    assert stale.texts_with("IM-030")
    async with db_pool.connection() as conn:
        cur = await conn.execute("SELECT state, decided_on FROM tax_refunds")
        assert await cur.fetchone() == ("paid", date(2026, 12, 20))


async def test_a_refund_file_is_saved_and_returns_to_the_card(db_pool: Pool, tmp_path: Path) -> None:
    """R-TX8: "Adjuntar archivo" on a refund saves ``Devolucion_MM-YYYY`` and closes the focus."""
    refund_id = await _seed_refund(db_pool, month=9)
    folders, media = FakeFolders("root"), FakeMedia()
    chat = _chat(db_pool, tmp_path, folders, media)
    card = await _open_card(chat)

    ask = await _press(chat, _button(card, "Adjuntar archivo"))
    assert ask.texts_with("IM-013")
    replies = await _send_file(chat, "devolucion.pdf", "application/pdf", _PDF)

    assert replies.texts_with("IM-017") == ["Admin\nGuardé Devolucion_09-2026.pdf."]
    [shown] = replies.texts_with("IM-021")
    assert "Archivos: Devolucion_09-2026.pdf" in shown
    put = [args for method, args in folders.calls if method == "put_file"]
    assert set(folders.files_in(put[0][0])) == {"Devolucion_09-2026.pdf"}
    async with db_pool.connection() as conn:
        cur = await conn.execute("SELECT kind, name, refund_id FROM tax_files")
        assert await cur.fetchall() == [("refund", "Devolucion_09-2026.pdf", refund_id)]
        cur = await conn.execute("SELECT count(*) FROM k_focus")
        assert await cur.fetchone() == (0,)


async def test_the_refund_list_pages_at_seven_buttons(db_pool: Pool, tmp_path: Path) -> None:
    """R-TX7: the list fits 10 buttons a page: seven refunds plus Más, Nueva solicitud and Volver."""
    for month in range(1, 10):
        await _seed_refund(db_pool, month=month)
    chat = _chat(db_pool, tmp_path)

    listed = await _open_list(chat)

    assert len(_titles(listed)) == 10
    assert _titles(listed) == ["1", "2", "3", "4", "5", "6", "7", "Más", "Nueva solicitud", "Volver"]
    [first_lines] = listed.texts_with("IM-020")
    assert "set-2026" in first_lines
    second = await _press(chat, _button(listed, "Más"))
    assert _titles(second) == ["1", "2", "Nueva solicitud", "Volver"]
    [second_lines] = second.texts_with("IM-020")
    assert "feb-2026" in second_lines
    assert "ene-2026" in second_lines
    assert "set-2026" not in second_lines


@pytest.mark.parametrize("state", ["rejected", "paid"])
async def test_a_credit_row_for_a_closed_refund_gets_no_link(
    db_pool: Pool, tmp_path: Path, state: str
) -> None:
    """R-TX8: a stale credit row press on a rejected or paid refund answers IM-030 and links nothing."""
    refund_id = await _seed_refund(db_pool, month=10)
    await _book_row(db_pool, day=date(2026, 10, 15), in_pen="8500.00", concept="Devolucion")
    chat = _chat(db_pool, tmp_path)
    card = await _open_card(chat)
    approved = await _approve_today(chat, card)
    offered = await _press(chat, _button(approved, "Marcar abono"))
    row_button = _button(offered, "Sí, es ese")
    async with db_pool.connection() as conn:
        await conn.execute(
            "UPDATE tax_refunds SET state = %s, decided_on = %s WHERE id = %s",
            (state, date(2026, 12, 20), refund_id),
        )

    stale = await _press(chat, row_button)

    assert stale.texts_with("IM-030")
    async with db_pool.connection() as conn:
        cur = await conn.execute("SELECT count(*) FROM tax_links")
        assert await cur.fetchone() == (0,)


async def test_a_paid_refund_without_paid_on_shows_its_decision_day(db_pool: Pool, tmp_path: Path) -> None:
    """R-TX8: a refund an older image marked paid has no paid_on, so the card shows its decision day."""
    refund_id = await _seed_refund(db_pool, month=10, amount="8500.00")
    async with db_pool.connection() as conn:
        await conn.execute(
            "UPDATE tax_refunds SET state = 'paid', decided_on = %s, paid_on = NULL WHERE id = %s",
            (date(2026, 11, 3), refund_id),
        )
    card = await _open_card(_chat(db_pool, tmp_path))
    assert "Estado: abonada 03/11" in card.texts_with("IM-021")[0]


async def test_a_typed_resolution_day_is_kept_as_the_approval_day(db_pool: Pool, tmp_path: Path) -> None:
    """R-TX8: "Aprobada" waits for the resolution day; a bad or earlier-than-filing one asks again."""
    await _seed_refund(db_pool, month=9, filed_on=date(2026, 10, 21))
    chat = _chat(db_pool, tmp_path)
    asked = await _press(chat, _button(await _open_card(chat), "Aprobada"))

    for bad in ("mañana", "20/10", "30/12"):
        assert (await _send(chat, bad)).texts_with("IM-151")
    done = await _send(chat, "05/11")

    assert "Estado: aprobada 05/11" in done.texts_with("IM-021")[0]
    assert asked.texts_with("IM-149")
    async with db_pool.connection() as conn:
        cur = await conn.execute("SELECT state, decided_on FROM tax_refunds")
        assert await cur.fetchone() == ("approved", date(2026, 11, 5))


_RESOLUTION = (
    "RESOLUCION DE INTENDENCIA Formulario 1649 presentado el 21/10/2026 "
    "Periodo SETIEMBRE 2026 devolucion por S/ 78,526.00 Lima, 05/11/2026"
)
_PHOTO = b"\xff\xd8\xff\xe0 resolution photo"


async def _send_resolution(chat: CatalogChat) -> Replies:
    listed = await _open_list(chat)
    await _press(chat, _button(listed, "Nueva solicitud"))
    return await _send_file(chat, "res.jpg", "image/jpeg", _PHOTO)


async def test_a_resolution_page_is_read_and_filed_with_one_yes(db_pool: Pool, tmp_path: Path) -> None:
    """R-TX22: a full read proposes the record, Sí files it approved on the resolution day with its page."""
    folders = FakeFolders("root")
    reader = FakeReader({_PHOTO: FileText(_RESOLUTION)})
    chat = _chat(db_pool, tmp_path, folders, reader=reader)

    proposed = await _send_resolution(chat)
    [text] = proposed.texts_with("IM-154")
    assert "setiembre 2026 por S/ 78,526.00" in text
    assert "21/10/2026" in text
    assert "05/11/2026" in text

    done = await _press(chat, _button(proposed, "Sí, registrar"))

    assert "Estado: aprobada 05/11" in done.texts_with("IM-021")[0]
    assert "Archivos: Devolucion_09-2026.jpg" in done.texts_with("IM-021")[0]
    async with db_pool.connection() as conn:
        cur = await conn.execute("SELECT year, month, amount, filed_on, state, decided_on FROM tax_refunds")
        assert await cur.fetchall() == [
            (2026, 9, Decimal("78526.00"), date(2026, 10, 21), "approved", date(2026, 11, 5))
        ]
        cur = await conn.execute("SELECT kind, name FROM tax_files")
        assert await cur.fetchall() == [("refund", "Devolucion_09-2026.jpg")]


async def test_an_unreadable_resolution_falls_back_to_the_typed_request(
    db_pool: Pool, tmp_path: Path
) -> None:
    """R-TX22: a page that does not read in full says so and files nothing."""
    chat = _chat(db_pool, tmp_path, reader=FakeReader({_PHOTO: FileText("borroso S/ 1.00")}))

    replies = await _send_resolution(chat)

    assert replies.texts_with("IM-153")
    assert _titles(replies), "the unread answer carries the month buttons"
    picked = await _press(chat, _button(replies, _titles(replies)[0]))
    assert picked.texts_with("IM-024")
    async with db_pool.connection() as conn:
        cur = await conn.execute("SELECT count(*) FROM tax_refunds")
        assert await cur.fetchone() == (0,)
        cur = await conn.execute("SELECT count(*) FROM tax_files")
        assert await cur.fetchone() == (0,)


async def test_no_to_the_proposal_asks_for_the_month_and_a_stale_yes_is_refused(
    db_pool: Pool, tmp_path: Path
) -> None:
    """R-TX22: "No es eso" shows the months again; the old "Sí" then answers IM-030 and files nothing."""
    chat = _chat(db_pool, tmp_path, reader=FakeReader({_PHOTO: FileText(_RESOLUTION)}))
    proposed = await _send_resolution(chat)

    again = await _press(chat, _button(proposed, "No es eso"))
    stale = await _press(chat, _button(proposed, "Sí, registrar"))

    assert again.texts_with("IM-023")
    assert stale.texts_with("IM-030")
    async with db_pool.connection() as conn:
        cur = await conn.execute("SELECT count(*) FROM tax_refunds")
        assert await cur.fetchone() == (0,)


async def test_no_to_the_proposal_bins_the_filed_page(db_pool: Pool, tmp_path: Path) -> None:
    """R-TX22: "No es eso" bins the page the bot filed; the same page sent again is filed anew."""
    folders = FakeFolders("root")
    chat = _chat(db_pool, tmp_path, folders, reader=FakeReader({_PHOTO: FileText(_RESOLUTION)}))
    proposed = await _send_resolution(chat)
    year_folder = folders.mkdir("root/Impuestos 2026")
    assert list(folders.files_in(year_folder)) == ["Devolucion_09-2026.jpg"]
    [drive_id] = [item.id for item in await folders.children(year_folder)]

    await _press(chat, _button(proposed, "No es eso"))

    assert folders.trashed == [drive_id]
    assert folders.files_in(year_folder) == {}
    again = await _send_resolution(chat)
    assert again.texts_with("IM-154")
    assert list(folders.files_in(year_folder)) == ["Devolucion_09-2026.jpg"]


async def test_no_keeps_the_page_when_drive_will_not_bin_it(
    db_pool: Pool, tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    """R-TX22: a Drive failure while binning still asks the month; the page stays for reuse."""
    folders = FakeFolders("root")
    chat = _chat(db_pool, tmp_path, folders, reader=FakeReader({_PHOTO: FileText(_RESOLUTION)}))
    proposed = await _send_resolution(chat)
    folders.fail("trash_file")

    again = await _press(chat, _button(proposed, "No es eso"))

    assert again.texts_with("IM-023")
    assert [call for call in folders.calls if call[0] == "trash_file"]
    assert folders.trashed == []
    assert "stays in Drive (StorageUnavailable)" in caplog.text
    assert list(folders.files_in(folders.mkdir("root/Impuestos 2026"))) == ["Devolucion_09-2026.jpg"]


async def test_no_never_bins_a_page_a_record_holds(db_pool: Pool, tmp_path: Path) -> None:
    """R-TX22: a page already recorded (here by a race) is left in Drive."""
    folders = FakeFolders("root")
    chat = _chat(db_pool, tmp_path, folders, reader=FakeReader({_PHOTO: FileText(_RESOLUTION)}))
    proposed = await _send_resolution(chat)
    [drive_id] = [item.id for item in await folders.children(folders.mkdir("root/Impuestos 2026"))]
    await _seed_refund(db_pool, month=9)
    async with db_pool.connection() as conn:
        await conn.execute(
            "INSERT INTO tax_files (kind, drive_file_id, name, added_by, refund_id) "
            "SELECT 'refund', %s, 'x.jpg', 'p', id FROM tax_refunds",
            (drive_id,),
        )

    await _press(chat, _button(proposed, "No es eso"))

    assert [call for call in folders.calls if call[0] == "trash_file"] == []


async def test_no_keeps_a_page_another_admin_still_proposes(db_pool: Pool, tmp_path: Path) -> None:
    """R-TX22: a page reused by another admin's open proposal is not binned by this admin's No."""
    folders = FakeFolders("root")
    chat = _chat(db_pool, tmp_path, folders, reader=FakeReader({_PHOTO: FileText(_RESOLUTION)}))
    proposed = await _send_resolution(chat)
    [drive_id] = [item.id for item in await folders.children(folders.mkdir("root/Impuestos 2026"))]
    async with db_pool.connection() as conn:
        await conn.execute(
            "INSERT INTO k_focus (profile_id, module, step, state) VALUES ('other-admin', 'tax', %s, %s)",
            ("tax_resolution_ok", Jsonb({"drive_id": drive_id})),
        )

    again = await _press(chat, _button(proposed, "No es eso"))

    assert again.texts_with("IM-023")
    assert [call for call in folders.calls if call[0] == "trash_file"] == []
    async with db_pool.connection() as conn:
        await conn.execute("DELETE FROM k_focus WHERE profile_id = 'other-admin'")


async def test_a_resolution_of_a_different_amount_is_not_filed_twice(db_pool: Pool, tmp_path: Path) -> None:
    """R-TX22: Sí on a month whose live request has another amount answers IM-028 and adds no row."""
    await _seed_refund(db_pool, month=9)
    chat = _chat(db_pool, tmp_path, reader=FakeReader({_PHOTO: FileText(_RESOLUTION)}))
    proposed = await _send_resolution(chat)

    refused = await _press(chat, _button(proposed, "Sí, registrar"))

    assert refused.texts_with("IM-028")
    async with db_pool.connection() as conn:
        cur = await conn.execute("SELECT count(*) FROM tax_refunds")
        assert await cur.fetchone() == (1,)


async def test_a_resolution_of_an_open_month_is_not_proposed(db_pool: Pool, tmp_path: Path) -> None:
    """R-TX22: the read path keeps the typed path's closed-month rule."""
    page = _RESOLUTION.replace("SETIEMBRE 2026", "DICIEMBRE 2026").replace("21/10/2026", "02/12/2026")
    page = page.replace("05/11/2026", "10/12/2026")
    chat = _chat(db_pool, tmp_path, reader=FakeReader({_PHOTO: FileText(page)}))

    replies = await _send_resolution(chat)

    assert replies.texts_with("IM-153")


async def test_a_resolution_approves_the_filed_request_of_the_same_amount(
    db_pool: Pool, tmp_path: Path
) -> None:
    """R-TX22: the typed request is approved on the resolution day and gets the page."""
    refund_id = await _seed_refund(db_pool, month=9, amount="78526.00", filed_on=date(2026, 10, 21))
    chat = _chat(db_pool, tmp_path, reader=FakeReader({_PHOTO: FileText(_RESOLUTION)}))
    proposed = await _send_resolution(chat)

    done = await _press(chat, _button(proposed, "Sí, registrar"))

    assert "Estado: aprobada 05/11" in done.texts_with("IM-021")[0]
    async with db_pool.connection() as conn:
        cur = await conn.execute("SELECT id, state FROM tax_refunds")
        assert await cur.fetchall() == [(refund_id, "approved")]
        cur = await conn.execute("SELECT refund_id FROM tax_files")
        assert await cur.fetchall() == [(refund_id,)]


async def test_an_older_proposals_yes_is_refused(db_pool: Pool, tmp_path: Path) -> None:
    """R-TX22: a Sí carrying another page's token files nothing."""
    chat = _chat(db_pool, tmp_path, reader=FakeReader({_PHOTO: FileText(_RESOLUTION)}))
    first = await _send_resolution(chat)
    chat.at(NOW)
    await chat.send_file("again.jpg", "image/jpeg", _PHOTO + b"2")  # focus still at the Sí: not a page step
    stale = await _press(
        chat, _button(first, "Sí, registrar").replace("resolutionyes", "resolutionyes") + "x"
    )

    assert stale.texts_with("IM-030")
    async with db_pool.connection() as conn:
        cur = await conn.execute("SELECT count(*) FROM tax_refunds")
        assert await cur.fetchone() == (0,)


async def test_a_resolution_without_a_reader_falls_back_with_month_buttons(
    db_pool: Pool, tmp_path: Path
) -> None:
    """R-TX22: with no reader wired the page is not read, and the admin picks the month as before."""
    chat = _chat(db_pool, tmp_path, reader=None)

    replies = await _send_resolution(chat)

    assert replies.texts_with("IM-153")
    assert _titles(replies)


async def test_a_resolution_media_error_answers_and_files_nothing(db_pool: Pool, tmp_path: Path) -> None:
    """R-TX22: an unavailable or refused file answers IM-018 or IM-019 and writes no record."""
    for refused, text_id in ((False, "IM-018"), (True, "IM-019")):
        media = FakeMedia()
        media.fail(refused=refused)
        chat = _chat(db_pool, tmp_path, media=media, reader=FakeReader({_PHOTO: FileText(_RESOLUTION)}))

        replies = await _send_resolution(chat)

        assert replies.texts_with(text_id)
    async with db_pool.connection() as conn:
        cur = await conn.execute("SELECT count(*) FROM tax_refunds")
        assert await cur.fetchone() == (0,)


def _audit_actions(rows: list[tuple[str]]) -> list[str]:
    return [row[0] for row in rows]


async def _tax_audit(pool: Pool) -> list[str]:
    async with pool.connection() as conn:
        cur = await conn.execute("SELECT action FROM k_audit WHERE module = 'tax' ORDER BY id")
        return _audit_actions(await cur.fetchall())


async def test_a_resolution_that_files_the_request_audits_both_steps(db_pool: Pool, tmp_path: Path) -> None:
    """R-TX22: a resolution with no earlier request audits the filing and the approval."""
    chat = _chat(db_pool, tmp_path, reader=FakeReader({_PHOTO: FileText(_RESOLUTION)}))
    proposed = await _send_resolution(chat)

    await _press(chat, _button(proposed, "Sí, registrar"))

    assert await _tax_audit(db_pool) == ["tax_refund", "tax_refund_approved"]


async def test_a_resolution_of_a_typed_request_audits_only_the_approval(
    db_pool: Pool, tmp_path: Path
) -> None:
    """R-TX22: the request was typed (and audited) before; the resolution adds only its approval."""
    await _seed_refund(db_pool, month=9, amount="78526.00", filed_on=date(2026, 10, 21))
    chat = _chat(db_pool, tmp_path, reader=FakeReader({_PHOTO: FileText(_RESOLUTION)}))
    proposed = await _send_resolution(chat)

    await _press(chat, _button(proposed, "Sí, registrar"))

    assert await _tax_audit(db_pool) == ["tax_refund_approved"]


async def test_a_resolution_dated_before_the_typed_filing_is_refused(db_pool: Pool, tmp_path: Path) -> None:
    """R-TX22: a resolution day before the typed filing day answers IM-030 and changes nothing."""
    await _seed_refund(db_pool, month=9, amount="78526.00", filed_on=date(2026, 11, 20))
    chat = _chat(db_pool, tmp_path, reader=FakeReader({_PHOTO: FileText(_RESOLUTION)}))
    proposed = await _send_resolution(chat)

    refused = await _press(chat, _button(proposed, "Sí, registrar"))

    assert refused.texts_with("IM-030")
    async with db_pool.connection() as conn:
        cur = await conn.execute("SELECT state FROM tax_refunds")
        assert await cur.fetchall() == [("filed",)]
        cur = await conn.execute("SELECT count(*) FROM tax_files")
        assert await cur.fetchone() == (0,)


async def test_a_lost_decide_race_answers_im030_and_files_nothing(
    db_pool: Pool, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """R-TX22: when the typed request was decided meanwhile, the Sí answers IM-030 and records no page."""
    await _seed_refund(db_pool, month=9, amount="78526.00", filed_on=date(2026, 10, 21))
    chat = _chat(db_pool, tmp_path, reader=FakeReader({_PHOTO: FileText(_RESOLUTION)}))
    proposed = await _send_resolution(chat)

    async def _lost(*_args: object, **_kwargs: object) -> bool:
        return False

    monkeypatch.setattr(tax_records, "decide_refund", _lost)
    refused = await _press(chat, _button(proposed, "Sí, registrar"))

    assert refused.texts_with("IM-030")
    assert await _tax_audit(db_pool) == []
    async with db_pool.connection() as conn:
        cur = await conn.execute("SELECT count(*) FROM tax_files")
        assert await cur.fetchone() == (0,)


async def test_find_same_reuses_the_unrecorded_page_of_an_earlier_attempt(tmp_path: Path) -> None:
    """R-TX6: the same bytes are found again; other bytes, a taken id, another month or name are not."""
    folders = FakeFolders("root")
    data = b"\xff\xd8\xff\xe0 page"
    first = await files.upload(folders, "root", 2026, 9, "refund", data)

    again = await files.find_same(folders, "root", 2026, 9, "refund", data, set())

    assert again == first
    assert await files.find_same(folders, "root", 2026, 9, "refund", data, {first.drive_id}) is None
    assert await files.find_same(folders, "root", 2026, 9, "refund", data + b"x", set()) is None
    assert await files.find_same(folders, "root", 2026, 10, "refund", data, set()) is None
    second = await files.upload(folders, "root", 2026, 9, "refund", data)
    assert second.name == "Devolucion_09-2026_2.jpg"
    assert await files.find_same(folders, "root", 2026, 9, "refund", data, {first.drive_id}) == second


async def test_a_second_page_while_a_proposal_waits_gets_a_reminder_with_its_buttons(
    db_pool: Pool, tmp_path: Path
) -> None:
    """R-TX22: a photo (or text) sent before the Sí or No is answered, and the same two buttons still work."""
    folders = FakeFolders("root")
    chat = _chat(db_pool, tmp_path, folders, reader=FakeReader({_PHOTO: FileText(_RESOLUTION)}))
    proposed = await _send_resolution(chat)

    second = await _send_file(chat, "res2.jpg", "image/jpeg", b"\xff\xd8\xff\xe0 another photo")
    typed = await _send(chat, "hola")

    for replies in (second, typed):
        assert replies.texts_with("IM-155")
        assert _titles(replies) == ["Sí, registrar", "No es eso"]
    assert list(folders.files_in(folders.mkdir("root/Impuestos 2026"))) == ["Devolucion_09-2026.jpg"]
    done = await _press(chat, _button(proposed, "Sí, registrar"))
    assert "Estado: aprobada 05/11" in done.texts_with("IM-021")[0]


class _Ctx:
    """The little of a message context that ``_read_job`` and ``_remind`` use."""

    def __init__(self, step: str | None, held: str | None) -> None:
        self.focus = SimpleNamespace(step=step, state={"drive_id": held}) if step else None
        self.texts = {"IM-137": "Sí, registrar", "IM-138": "No es eso"}
        self.replies: list[str] = []

    async def reply(self, text_id: str, **_values: object) -> None:
        self.replies.append(text_id)

    async def set_focus(self, *_args: object) -> None:
        raise AssertionError("a page read after another was proposed must not take the focus")


async def _late_read(db_pool: Pool, step: str | None, *, same_bytes: bool) -> tuple[_Ctx, FakeFolders, str]:
    """Run ``_read_job`` for a page whose read finished while ``step`` was the focus; page A is proposed."""
    folders = FakeFolders("root")
    first = await files.upload(folders, "root", 2026, 9, "refund", _PHOTO)
    data = _PHOTO if same_bytes else b"\xff\xd8\xff\xe0 second photo"
    media = FakeMedia()
    media.put("m1", data, "image/jpeg", "b.jpg")
    reader = FakeReader({data: FileText(_RESOLUTION)})
    ctx = _Ctx(step, first.drive_id)

    @asynccontextmanager
    async def transaction() -> AsyncIterator[AsyncConnection[Any]]:
        async with db_pool.connection() as conn:
            yield conn

    async def message_context(_conn: object, _msg: object) -> _Ctx:
        return ctx

    task = SimpleNamespace(
        now=lambda: datetime(2026, 12, 20, 15, tzinfo=UTC),
        timezone="America/Lima",
        transaction=transaction,
        message_context=message_context,
    )
    seams = SimpleNamespace(
        media=media,
        reader=reader,
        folders=folders,
        settings=SimpleNamespace(folder_id="root", first=(2026, 1)),
    )
    msg = SimpleNamespace(channel="telegram", attachments=[SimpleNamespace(media_ref="m1")], profile_id="p")

    await screens_resolution._read_job(msg, seams, task)  # type: ignore[arg-type]

    return ctx, folders, first.drive_id


async def test_a_page_read_after_another_was_proposed_is_reminded_and_binned(db_pool: Pool) -> None:
    """R-TX22: page B finishes reading while page A waits for its Sí: B gets IM-155 and is binned, A stays."""
    ctx, folders, first_id = await _late_read(db_pool, screens_resolution.CONFIRM_STEP, same_bytes=False)

    assert ctx.replies == ["IM-155"]
    assert len(folders.trashed) == 1
    assert first_id not in folders.trashed


async def test_the_same_page_read_again_while_it_waits_is_not_binned(db_pool: Pool) -> None:
    """R-TX22: the very bytes of the waiting page reuse its file (find_same): nothing is binned."""
    ctx, folders, _first_id = await _late_read(db_pool, screens_resolution.CONFIRM_STEP, same_bytes=True)

    assert ctx.replies == ["IM-155"]
    assert folders.trashed == []


async def test_a_page_read_after_the_admin_left_the_flow_is_binned_silently(db_pool: Pool) -> None:
    """R-TX22: when the focus is gone, the page read last is not proposed, not answered, and binned."""
    ctx, folders, _first_id = await _late_read(db_pool, None, same_bytes=False)

    assert ctx.replies == []
    assert len(folders.trashed) == 1
