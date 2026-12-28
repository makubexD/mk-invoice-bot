""" "Pendientes", "Buscar gasto" and the expense card on both channels (R-G3, R-G12, R-G22, R-G23)."""

from __future__ import annotations

from collections.abc import AsyncIterator
from dataclasses import replace
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest
import pytest_asyncio
from psycopg import AsyncConnection
from psycopg_pool import AsyncConnectionPool

from integration.catalog_chat import (  # noqa: F401  clean_catalog_chat is autouse once imported
    CHANNELS,
    DB_CHATTER,
    OWNER,
    CatalogChat,
    Channel,
    Replies,
    clean_catalog_chat,
)
from integration.catalog_db import COMPANY_RUC, catalog_fake_sunat
from integration.expenses_db import add_party, category_id, change_text, clear_expenses
from integration.expenses_fakes import SETTINGS, FakeFolders, FakeMedia, FakeSheet
from invoicebot.kernel import store
from invoicebot.kernel.wiring import ModuleDeps
from invoicebot.modules import AVAILABLE
from invoicebot.modules.expenses import changes, expenses
from invoicebot.modules.expenses.records import Expense, InvoiceFile, NewExpense, NewPayment
from invoicebot.modules.expenses.settings import Account

pytestmark = pytest.mark.asyncio(loop_scope="session")

Pool = AsyncConnectionPool[AsyncConnection[Any]]

FACTORIES = {name: AVAILABLE[name] for name in ("admin", "catalog", "expenses")}
BANK = {"accounts": [{"code": "BA-PEN", "name": "Banco A", "currency": "PEN", "sheet_code": "A S/"}]}
OPENED = datetime(2026, 11, 14, 15, 0, tzinfo=UTC)
SENT = datetime(2026, 11, 20, 15, 0, tzinfo=UTC)
OTHER = "luis"
PAID = NewPayment(
    Decimal("1200.00"),
    "PEN",
    date(2026, 11, 14),
    Account(code="BA-PEN", name="Banco A", currency="PEN", sheet_code="A S/"),
    None,
)


@pytest_asyncio.fixture(autouse=True, loop_scope="session")
async def _no_expenses(db_pool: Pool) -> AsyncIterator[None]:
    """Expenses point at catalog parties, so they go before and after each test."""
    async with db_pool.connection() as conn:
        await clear_expenses(conn)
    yield
    async with db_pool.connection() as conn:
        await clear_expenses(conn)


def _chat(pool: Pool, tmp_path: Path, channel: Channel, sender: str = OWNER) -> CatalogChat:
    deps = ModuleDeps(
        sunat=catalog_fake_sunat(),
        company_ruc=COMPANY_RUC,
        folders=FakeFolders("root"),
        sheets=FakeSheet(),
        reader=None,
        media=FakeMedia(),
        data_dir=tmp_path,
    )
    chat = CatalogChat(pool, tmp_path, channel, factories=FACTORIES, deps=deps, sender=sender)
    chat.erp_modules = {"expenses": SETTINGS, "bank": BANK}
    return chat


async def _expenses(
    pool: Pool, count: int, *, creator: str = OWNER, paid: bool = False, vendor: str = "Grifo Sur"
) -> list[Expense]:
    """Open ``count`` November expenses of one vendor, numbered from the month's next number."""
    async with pool.connection() as conn:
        party = await add_party(conn, vendor)
        category = await category_id(conn, "Combustible")
        opened = []
        for i in range(count):
            new = NewExpense(2026, 11, (), party, vendor, category, True, PAID if paid else None)
            opened.append(
                await expenses.open_expense(conn, new, actor=creator, now=OPENED + timedelta(minutes=i))
            )
    return opened


async def _say(chat: CatalogChat, text: str) -> Replies:
    chat.at(SENT)
    return await chat.send(text)


async def _search(chat: CatalogChat, text: str) -> Replies:
    await _say(chat, "/gastos")
    await chat.press("gas_search")
    return await _say(chat, text)


def _titles(replies: Replies) -> list[str]:
    return [b.title for b in replies[-1].buttons]


@pytest.mark.parametrize("channel", CHANNELS)
async def test_pending_lists_each_expense_with_its_vendor(
    db_pool: Pool, tmp_path: Path, channel: Channel
) -> None:
    """R-G3: oldest first, the number as title and the vendor as description."""
    await _expenses(db_pool, 3)
    chat = _chat(db_pool, tmp_path, channel)
    await _say(chat, "/gastos")

    replies = await chat.press("gas_pending")

    assert [r.rule_id for r in replies] == ["GA-034"]
    rows = [(b.title, b.description) for b in replies[0].buttons[:-1]]
    assert rows == [(f"G-2026-11-{n:02d}", "Grifo Sur") for n in (1, 2, 3)]
    assert (replies[0].buttons[-1].title, replies[0].buttons[-1].id) == ("Volver", "gas_home")


@pytest.mark.parametrize("channel", CHANNELS)
async def test_pending_pages_at_eight_rows(db_pool: Pool, tmp_path: Path, channel: Channel) -> None:
    """R-K45, R-G3: eight rows plus "Más"; the second page has "Volver" back to the first."""
    await _expenses(db_pool, 11)
    chat = _chat(db_pool, tmp_path, channel)
    await _say(chat, "/gastos")

    first = await chat.press("gas_pending")
    more = next(b for b in first[0].buttons if b.title == "Más")
    rest = await chat.press(more.id)
    back = await chat.press(rest[0].buttons[-1].id)

    assert len(first[0].buttons) <= 10
    assert _titles(first) == [f"G-2026-11-{n:02d}" for n in range(1, 9)] + ["Más", "Volver"]
    assert len(rest[0].buttons) <= 10
    assert _titles(rest) == ["G-2026-11-09", "G-2026-11-10", "G-2026-11-11", "Volver"]
    assert _titles(back) == _titles(first)


@pytest.mark.parametrize("channel", CHANNELS)
async def test_volver_on_pending_page_one_is_the_menu_and_on_page_two_page_one(
    db_pool: Pool, tmp_path: Path, channel: Channel
) -> None:
    """R-K46: GA-034 page 1 "Volver" opens GA-001; page 2 keeps one "Volver" to page 1."""
    await _expenses(db_pool, 11)
    chat = _chat(db_pool, tmp_path, channel)
    await _say(chat, "/gastos")

    first = await chat.press("gas_pending")
    first_backs = [b for b in first[0].buttons if b.title == "Volver"]
    more = next(b for b in first[0].buttons if b.title == "Más")
    later = await chat.press(more.id)
    later_backs = [b for b in later[0].buttons if b.title == "Volver"]
    page_one = await chat.press(later_backs[0].id)
    home = await chat.press(first_backs[0].id)

    assert [r.rule_id for r in first] == ["GA-034"]
    assert len(first[0].buttons) <= 10
    assert [(b.title, b.id) for b in first_backs] == [("Volver", "gas_home")]
    assert [r.rule_id for r in later] == ["GA-034"]
    assert len(later[0].buttons) <= 10
    assert [(b.title, b.id) for b in later_backs] == [("Volver", "gas_pending_0")]
    assert [b.id for b in page_one[0].buttons] == [b.id for b in first[0].buttons]
    assert [r.rule_id for r in home] == ["GA-001"]


async def test_pending_with_nothing_says_so(db_pool: Pool, tmp_path: Path) -> None:
    """R-G3: GA-035."""
    chat = _chat(db_pool, tmp_path, "telegram")
    await _say(chat, "/gastos")

    replies = await chat.press("gas_pending")

    assert [r.rule_id for r in replies] == ["GA-035"]


@pytest.mark.parametrize("channel", CHANNELS)
@pytest.mark.parametrize("typed", ["G-2026-11-14", "2026-11-14", "11-14", "14"])
async def test_a_typed_number_opens_the_card(
    db_pool: Pool, tmp_path: Path, channel: Channel, typed: str
) -> None:
    """R-G22: every number form, the year and month taken from the message."""
    await _expenses(db_pool, 14)
    chat = _chat(db_pool, tmp_path, channel)

    replies = await _search(chat, typed)

    assert [r.rule_id for r in replies] == ["GA-009"]
    assert replies[0].text.startswith("Gastos · G-2026-11-14\n")


@pytest.mark.parametrize("channel", CHANNELS)
async def test_a_vendor_name_lists_its_expenses_newest_first(
    db_pool: Pool, tmp_path: Path, channel: Channel
) -> None:
    """R-K45, R-G22: other text searches vendor names, eight rows plus "Más" and "Volver" back."""
    await _expenses(db_pool, 11)
    chat = _chat(db_pool, tmp_path, channel)

    first = await _search(chat, "grifo")
    chat.at(SENT + timedelta(minutes=1))  # the focus holding the search must still be live
    more = next(b for b in first[0].buttons if b.title == "Más")
    rest = await chat.press(more.id)
    chat.at(SENT + timedelta(minutes=2))
    back = await chat.press(rest[0].buttons[-1].id)

    assert _titles(first)[0] == "G-2026-11-11"
    assert len(first[0].buttons) <= 10
    assert _titles(first) == [f"G-2026-11-{n:02d}" for n in range(11, 3, -1)] + ["Más", "Volver"]
    assert len(rest[0].buttons) <= 10
    assert _titles(rest) == ["G-2026-11-03", "G-2026-11-02", "G-2026-11-01", "Volver"]
    assert _titles(back) == _titles(first)


@pytest.mark.parametrize("channel", CHANNELS)
async def test_a_search_with_no_match_says_so(db_pool: Pool, tmp_path: Path, channel: Channel) -> None:
    """R-G22: GA-017."""
    await _expenses(db_pool, 1)
    chat = _chat(db_pool, tmp_path, channel)

    replies = await _search(chat, "xyz")

    assert replies.texts_with("GA-017") == ['Gastos\nNo encontré gastos con "xyz".']


@pytest.mark.parametrize("channel", CHANNELS)
async def test_a_number_that_is_no_expense_is_searched_as_a_vendor_name(
    db_pool: Pool, tmp_path: Path, channel: Channel
) -> None:
    """R-G22: "24" opens expense 24 when there is one; else it is part of a payee's name."""
    await _expenses(db_pool, 2, vendor="Tienda 24")
    chat = _chat(db_pool, tmp_path, channel)

    replies = await _search(chat, "24")

    assert [r.rule_id for r in replies] == ["GA-034"]
    assert _titles(replies) == ["G-2026-11-02", "G-2026-11-01", "Volver"]


async def test_the_card_says_the_stored_word_for_a_missing_invoice(db_pool: Pool, tmp_path: Path) -> None:
    """R-A3: a stored "falta" shows on the card."""
    expense = (await _expenses(db_pool, 1))[0]
    chat = _chat(db_pool, tmp_path, "telegram")
    await change_text(chat, "GA-525", "por llegar")

    replies = await chat.press(f"gas_card_{expense.id}")

    assert replies[0].text.endswith("Factura: por llegar")


@pytest.mark.parametrize("channel", CHANNELS)
async def test_the_card_shows_payments_and_the_missing_invoice(
    db_pool: Pool, tmp_path: Path, channel: Channel
) -> None:
    """R-G12: GA-009; "Anular" is not offered once a payment exists."""
    expense = (await _expenses(db_pool, 1, paid=True))[0]
    chat = _chat(db_pool, tmp_path, channel)

    replies = await chat.press(f"gas_card_{expense.id}")

    assert replies[0].text == (
        "Gastos · G-2026-11-01\nGrifo Sur · Combustible\n"
        "Pagos: S/ 1,200.00 · 14/11/2026 (pagado S/ 1,200.00)\nFactura: falta"
    )
    assert _titles(replies) == [
        "Registrar pago",
        "Adjuntar",
        "Cambiar categoría",
        "Marcar sin factura",
        "Unir con otro gasto",
        "Falta un documento",
        "Volver",
    ]
    async with db_pool.connection() as conn:
        focus = await store.get_focus(conn, await chat.ready())
    assert focus is not None
    assert (focus.step, focus.state) == ("ficha", {"expense_id": expense.id, "number": expense.number})


async def _receipt_paid_with(pool: Pool, tip: str | None, extra: str | None, *, invoice: bool) -> Expense:
    """Open an expense paid 115.80, with a tip, a filed invoice of 112.80 and a second payment on request."""
    payment = replace(PAID, amount=Decimal("115.80"), tip=None if tip is None else Decimal(tip))
    filed = InvoiceFile("factura", "FF02-2830", Decimal("112.80"), "PEN", "file-1", "Factura_FF02-2830.pdf")
    async with pool.connection() as conn:
        party = await add_party(conn, "Resto")
        category = await category_id(conn, "Combustible")
        new = NewExpense(2026, 11, (), party, "Resto", category, True, payment)
        expense = await expenses.open_expense(conn, new, actor=OWNER, now=OPENED)
        if invoice:
            await changes.file_invoice(conn, expense.id, filed, actor=OWNER, now=OPENED)
        if extra is not None:
            second = replace(PAID, amount=Decimal(extra))
            await changes.add_payment(conn, expense.id, second, actor=OWNER, now=OPENED)
    return expense


@pytest.mark.parametrize(
    ("tip", "extra", "invoice", "state"),
    [
        ("3.00", None, True, "(pagado)"),
        ("3.00", "1.00", True, "(pagado de más)"),
        (None, None, True, "(pagado de más)"),
        ("3.00", None, False, "(pagado S/ 115.80)"),
    ],
)
async def test_the_card_leaves_a_confirmed_tip_out_of_the_payment_state(
    db_pool: Pool, tmp_path: Path, tip: str | None, extra: str | None, invoice: bool, state: str
) -> None:
    """R-G59: total plus tip is "pagado"; with no invoice yet the whole payment is shown."""
    expense = await _receipt_paid_with(db_pool, tip, extra, invoice=invoice)
    chat = _chat(db_pool, tmp_path, "telegram")

    replies = await chat.press(f"gas_card_{expense.id}")

    payments_line = next(line for line in replies[0].text.splitlines() if line.startswith("Pagos:"))
    assert payments_line.endswith(state)


@pytest.mark.parametrize(
    ("tip_extra", "invoice", "gap", "complete"),
    [
        (("3.00", None), True, None, True),
        (("3.00", "1.00"), True, None, False),
        (("3.00", None), False, None, False),
        (("3.00", None), True, "guia", False),
        ((None, None), False, "no_invoice", True),
    ],
)
async def test_the_card_says_when_nothing_is_left(
    db_pool: Pool,
    tmp_path: Path,
    tip_extra: tuple[str | None, str | None],
    invoice: bool,
    gap: str | None,
    complete: bool,
) -> None:
    """R-G12: GA-711 ends the card of a paid expense that lacks nothing; any gap or overpayment hides it."""
    expense = await _receipt_paid_with(db_pool, *tip_extra, invoice=invoice)
    async with db_pool.connection() as conn:
        if gap == "no_invoice":
            await changes.mark_no_invoice(conn, expense.id, actor=OWNER, now=OPENED)
        if gap == "guia":
            await changes.expect_document(conn, expense.id, "guia", None, actor=OWNER, now=OPENED)
    chat = _chat(db_pool, tmp_path, "telegram")

    replies = await chat.press(f"gas_card_{expense.id}")

    assert ("Completo: ya no falta nada." in replies[0].text) is complete
    assert replies[0].text.endswith("Completo: ya no falta nada.") is complete
    assert (_titles(replies) == ["Más opciones", "Volver"]) is complete
    assert complete or "Registrar pago" in _titles(replies)


async def test_a_refunded_sin_factura_expense_is_not_complete(db_pool: Pool, tmp_path: Path) -> None:
    """R-G12: "sin factura" with its payment refunded in full has nothing settled, so no GA-711."""
    expense = await _receipt_paid_with(db_pool, None, None, invoice=False)
    async with db_pool.connection() as conn:
        await changes.mark_no_invoice(conn, expense.id, actor=OWNER, now=OPENED)
        await changes.add_payment(conn, expense.id, replace(PAID, direction="in"), actor=OWNER, now=OPENED)
    chat = _chat(db_pool, tmp_path, "telegram")

    replies = await chat.press(f"gas_card_{expense.id}")

    assert "Completo" not in replies[0].text


async def test_a_part_paid_or_cancelled_card_has_no_complete_line(db_pool: Pool, tmp_path: Path) -> None:
    """R-G12: "pago parcial" and "Anulado" cards never say complete."""
    part = await _receipt_paid_with(db_pool, "3.00", None, invoice=True)
    async with db_pool.connection() as conn:
        await conn.execute("UPDATE expenses_expenses SET invoice_total = 500 WHERE id = %s", (part.id,))
    cancelled = (await _expenses(db_pool, 1))[0]
    async with db_pool.connection() as conn:
        await changes.cancel(conn, cancelled.id, actor=OWNER, now=SENT)
    chat = _chat(db_pool, tmp_path, "telegram")

    for expense in (part, cancelled):
        replies = await chat.press(f"gas_card_{expense.id}")
        assert "Completo" not in replies[0].text
        assert "Más opciones" not in _titles(replies)


@pytest.mark.parametrize("channel", CHANNELS)
async def test_a_complete_card_opens_every_action_from_more_options(
    db_pool: Pool, tmp_path: Path, channel: Channel
) -> None:
    """R-G12, E-D872: "Más opciones" shows the same card with the actions the person had before."""
    expense = await _receipt_paid_with(db_pool, "3.00", None, invoice=True)
    chat = _chat(db_pool, tmp_path, channel)

    short = await chat.press(f"gas_card_{expense.id}")
    full = await chat.press(f"gas_more_{expense.id}")

    assert _titles(short) == ["Más opciones", "Volver"]
    assert full[0].text == short[0].text
    assert _titles(full) == [
        "Registrar pago",
        "Adjuntar",
        "Cambiar categoría",
        "Unir con otro gasto",
        "Falta un documento",
        "Volver",
    ]
    assert all(len(title) <= 20 for title in _titles(short) + _titles(full))


async def test_a_cover_opens_only_their_actions_from_more_options(db_pool: Pool, tmp_path: Path) -> None:
    """R-G23, E-D872: "Más opciones" lists what the person may do, not the creator's actions."""
    expense = await _receipt_paid_with(db_pool, "3.00", None, invoice=True)
    async with db_pool.connection() as conn:
        await conn.execute("UPDATE expenses_expenses SET created_by = %s WHERE id = %s", (OTHER, expense.id))
    chat = _chat(db_pool, tmp_path, "telegram", DB_CHATTER)
    await _cover(db_pool, await chat.ready(), "gastos")

    short = await chat.press(f"gas_card_{expense.id}")
    full = await chat.press(f"gas_more_{expense.id}")

    assert _titles(short) == ["Más opciones", "Volver"]
    assert _titles(full) == ["Registrar pago", "Adjuntar", "Falta un documento", "Volver"]


async def test_a_stale_more_options_tap_still_shows_the_actions(db_pool: Pool, tmp_path: Path) -> None:
    """E-D872: the expense stopped being complete before the tap: the card with all its actions, no error."""
    expense = await _receipt_paid_with(db_pool, "3.00", "1.00", invoice=True)  # paid over: not complete
    chat = _chat(db_pool, tmp_path, "telegram")

    replies = await chat.press(f"gas_more_{expense.id}")

    assert replies[0].rule_id == "GA-009"
    assert "Completo" not in replies[0].text
    assert "Registrar pago" in _titles(replies)


async def _cover(pool: Pool, holder: str, area: str) -> None:
    async with pool.connection() as conn:
        cur = await conn.execute("SELECT now()")
        row = await cur.fetchone()
        assert row is not None
        cover = store.Cover(holder, OTHER, frozenset({area}), row[0] + timedelta(days=1))
        await store.add_cover(conn, cover, OWNER, row[0])


@pytest.mark.parametrize("channel", CHANNELS)
@pytest.mark.parametrize("area", [None, "compras"])
async def test_another_persons_expense_is_not_found(
    db_pool: Pool, tmp_path: Path, channel: Channel, area: str | None
) -> None:
    """R-G23: not in Pendientes, search or by card id, also with a cover of another area."""
    expense = (await _expenses(db_pool, 1, creator=OTHER))[0]
    chat = _chat(db_pool, tmp_path, channel, DB_CHATTER)
    if area is not None:
        await _cover(db_pool, await chat.ready(), area)

    await _say(chat, "/gastos")
    pending = await chat.press("gas_pending")
    by_number = await _search(chat, expense.number)
    by_vendor = await _search(chat, "grifo")
    by_card = await chat.press(f"gas_card_{expense.id}")

    assert [r.rule_id for r in pending] == ["GA-035"]
    assert [r[0].rule_id for r in (by_number, by_vendor, by_card)] == ["GA-017"] * 3
    assert "Grifo" not in by_card[0].text


@pytest.mark.parametrize("channel", CHANNELS)
async def test_a_cover_sees_the_card_without_the_creators_actions(
    db_pool: Pool, tmp_path: Path, channel: Channel
) -> None:
    """R-G23: a ``gastos`` cover pays and attaches, but may not cancel or change the category."""
    expense = (await _expenses(db_pool, 1, creator=OTHER))[0]
    chat = _chat(db_pool, tmp_path, channel, DB_CHATTER)
    await _cover(db_pool, await chat.ready(), "gastos")

    replies = await chat.press(f"gas_card_{expense.id}")

    assert _titles(replies) == [
        "Registrar pago",
        "Adjuntar",
        "Marcar sin factura",
        "Falta un documento",
        "Volver",
    ]


@pytest.mark.parametrize("channel", CHANNELS)
async def test_the_owner_sees_every_card_and_may_cancel_an_unpaid_one(
    db_pool: Pool, tmp_path: Path, channel: Channel
) -> None:
    """R-G23, R-G12: every action while the expense has no payment, within the channel limits."""
    expense = (await _expenses(db_pool, 1, creator=OTHER))[0]
    chat = _chat(db_pool, tmp_path, channel)

    replies = await chat.press(f"gas_card_{expense.id}")

    titles = _titles(replies)
    assert titles[-3:] == ["Anular", "Falta un documento", "Volver"]
    assert len(titles) <= 10
    assert all(len(title) <= 20 for title in titles)


@pytest.mark.parametrize("channel", CHANNELS)
async def test_a_joined_closed_card_says_where_it_went(
    db_pool: Pool, tmp_path: Path, channel: Channel
) -> None:
    """R-G74: GA-706, "Unido con" the kept expense and no "Factura: falta"."""
    first, second = await _expenses(db_pool, 2, paid=True)
    async with db_pool.connection() as conn:
        kept = await changes.join(conn, first.id, second.id, actor=OWNER, now=SENT)
    closed = second if kept.id == first.id else first
    chat = _chat(db_pool, tmp_path, channel)

    replies = await chat.press(f"gas_card_{closed.id}")

    assert replies[0].rule_id == "GA-706"
    assert replies[0].text.endswith(f"Anulado\nUnido con {kept.number}.")
    assert "Factura" not in replies[0].text


@pytest.mark.parametrize("channel", CHANNELS)
async def test_an_ordinarily_cancelled_card_has_no_joined_line(
    db_pool: Pool, tmp_path: Path, channel: Channel
) -> None:
    """R-G74: a plainly cancelled expense keeps GA-009 without the joined line."""
    expense = (await _expenses(db_pool, 1))[0]
    async with db_pool.connection() as conn:
        await changes.cancel(conn, expense.id, actor=OWNER, now=SENT)
    chat = _chat(db_pool, tmp_path, channel)

    replies = await chat.press(f"gas_card_{expense.id}")

    assert replies[0].rule_id == "GA-009"
    assert "Unido" not in replies[0].text
