"""The price screens on both channels, against real Postgres (R-Q26, R-Q27, R-Q49)."""

from __future__ import annotations

from collections.abc import AsyncIterator
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest
import pytest_asyncio

from integration.catalog_chat import (  # noqa: F401  clean_catalog_chat is autouse once imported
    CHANNELS,
    DB_PERSON,
    SENDER,
    CatalogChat,
    Channel,
    clean_catalog_chat,
)
from integration.expenses_fakes import FakeFolders, FakeSheet
from integration.sales_chat import OPERATIONS, add_category, add_product, sales_chat, sales_deps
from invoicebot.kernel import numbers, store
from invoicebot.modules.catalog import parties, prices
from invoicebot.modules.sales import proforma, records
from invoicebot.modules.sales.audit import By
from invoicebot.store.db import Pool
from invoicebot.sunat.fake import FakeSunat
from invoicebot.sunat.port import SunatUnavailable

pytestmark = pytest.mark.asyncio(loop_scope="session")

NOW = datetime(2027, 3, 1, tzinfo=UTC)
PRODUCT = 7
CUSTOMER = 11
OTHER_CUSTOMER = 12
BY = By("example", NOW)
SERIES = numbers.Series("COT", "America/Lima", ())


@pytest_asyncio.fixture(autouse=True, loop_scope="session")
async def clean_sales(db_pool: Pool) -> AsyncIterator[None]:
    """No quotation or number left from another test."""
    tables = ("sales_lines", "sales_versions", "sales_quotes", "k_numbers")
    for turn in range(2):
        async with db_pool.connection() as conn:
            for table in tables:
                await conn.execute(f"DELETE FROM {table}")  # noqa: S608  fixed table names above
        if turn == 0:
            yield


def _button(replies: Any, title: str) -> str:
    return next(b.id for b in replies[-1].buttons if b.title == title)


async def _catalog(pool: Pool, currency: str) -> None:
    """A customer, a priced product at S/ 10.00 and one never bought."""
    category = await add_category(pool)
    priced = await add_product(pool, "Gaseosa Ejemplo 500 ml", category)
    await add_product(pool, "Agua Ejemplo 1 L", category)
    async with pool.connection() as conn:
        await conn.execute(
            "INSERT INTO catalog_parties (kind, short_name, currency, country) "
            "VALUES ('customer', 'Cliente Uno SL', %s, 'España')",
            (currency,),
        )
        new = parties.NewSupplier(
            "20000000001", "Proveedor Uno", None, None, None, None, "unverified", None, (category,)
        )
        supplier = await parties.add_supplier(conn, new, actor="example", now=NOW)
        price = prices.NewPrice(
            priced, supplier.id, Decimal("10"), "PEN", "caja", date(2027, 2, 1), "typed", "example"
        )
        await prices.add_price(conn, price, actor="example", now=NOW)


async def _quoted(
    pool: Pool, tmp_path: Path, channel: Channel, currency: str, text: str, sheet: FakeSheet
) -> tuple[CatalogChat, Any]:
    """A draft with its lines, at the "Poner precios ya" press; returns that press's replies."""
    await _catalog(pool, currency)
    folders = FakeFolders(OPERATIONS)
    folders.add_top_folder("example-operations-folder-id")
    chat = sales_chat(pool, tmp_path, channel, deps=sales_deps(folders, sheet))
    await chat.send("/ventas")
    await chat.press("ven_new")
    replies = await chat.send("uno")
    await chat.press(_button(replies, "Es este"))
    replies = await chat.send(text)
    return chat, await chat.press(_button(replies, "Poner precios ya"))


async def _version(pool: Pool) -> tuple[Any, ...]:
    async with pool.connection() as conn:
        cursor = await conn.execute("SELECT margin_pct, rate, total FROM sales_versions")
        row = await cursor.fetchone()
    assert row is not None
    return row


async def _prices(pool: Pool) -> list[tuple[str, Decimal | None]]:
    async with pool.connection() as conn:
        cursor = await conn.execute("SELECT text, price FROM sales_lines ORDER BY position")
        return list(await cursor.fetchall())


async def _draft_prices(pool: Pool) -> list[tuple[str, Decimal | None]]:
    """The lines of the draft only, not those of an earlier sale."""
    async with pool.connection() as conn:
        cursor = await conn.execute(
            "SELECT l.text, l.price FROM sales_lines l "
            "JOIN sales_versions v ON v.id = l.version_id "
            "JOIN sales_quotes q ON q.id = v.quote_id "
            "WHERE q.state = 'draft' ORDER BY l.position"
        )
        return list(await cursor.fetchall())


@pytest.mark.parametrize("channel", CHANNELS)
async def test_soles_are_suggested_from_cost_and_margin(
    db_pool: Pool, tmp_path: Path, channel: Channel
) -> None:
    """R-Q27: VE-019, "Usar sugerido", VE-025; the file holds no cost or margin."""
    sheet = FakeSheet()
    chat, replies = await _quoted(db_pool, tmp_path, channel, "PEN", "10 gaseosa ejemplo 500 ml", sheet)
    assert replies[-1].rule_id == "VE-019"
    assert "S/ 100.00" in replies[-1].text

    replies = await chat.press(_button(replies, "Usar sugerido"))

    assert [r.rule_id for r in replies] == ["VE-025", "VE-029"]
    margin, rate, total = await _version(db_pool)
    assert rate is None
    assert total == (Decimal(100) * (100 + margin) / 100).quantize(Decimal("0.01"))
    written = repr(sheet.named)
    assert "Proveedor Uno" not in written
    assert proforma.TERMS in {name for _, name in sheet.named}
    assert {name for _, name in sheet.named} == {
        proforma.NUMBER,
        proforma.DATE,
        proforma.CUSTOMER,
        proforma.LINES,
        proforma.TOTAL,
        proforma.TERMS,
        proforma.VALID_UNTIL,
    }


@pytest.mark.parametrize("channel", CHANNELS)
async def test_dollars_use_the_sunat_rate_and_a_line_without_cost_is_typed(
    db_pool: Pool, tmp_path: Path, channel: Channel
) -> None:
    """R-Q27: VE-018 with the rate; the unbought product is asked with VE-028; then VE-024."""
    chat, replies = await _quoted(
        db_pool,
        tmp_path,
        channel,
        "USD",
        "10 gaseosa ejemplo 500 ml\n5 agua ejemplo 1 l",
        FakeSheet(),
    )
    assert replies[-1].rule_id == "VE-018"
    assert "Proveedor Uno" in replies[-1].text
    assert "—" in replies[-1].text

    replies = await chat.press(_button(replies, "Usar sugerido"))
    assert replies[-1].rule_id == "VE-028"
    assert "Agua Ejemplo 1 L" in replies[-1].text
    replies = await chat.send("2.50")

    assert [r.rule_id for r in replies] == ["VE-024", "VE-029"]
    _, rate, _ = await _version(db_pool)
    assert rate is not None


async def test_the_margin_and_rate_can_be_changed(db_pool: Pool, tmp_path: Path) -> None:
    """R-Q27: "Cambiar % o T.C." asks VE-021 and suggests again."""
    chat, replies = await _quoted(
        db_pool, tmp_path, CHANNELS[0], "USD", "10 gaseosa ejemplo 500 ml", FakeSheet()
    )
    replies = await chat.press(_button(replies, "Cambiar % o T.C."))
    assert replies[-1].rule_id == "VE-021"
    assert (await chat.send("mucho"))[-1].rule_id == "VE-021"

    replies = await chat.send("20 4")

    assert replies[-1].rule_id == "VE-018"
    assert "USD 3.00" in replies[-1].text
    assert (await _version(db_pool))[:2] == (Decimal(20), Decimal(4))


async def test_a_price_too_big_to_keep_asks_for_the_prices(db_pool: Pool, tmp_path: Path) -> None:
    """R-Q27: a tiny typed rate gives no database error; the prices are typed instead."""
    chat, replies = await _quoted(
        db_pool, tmp_path, CHANNELS[0], "USD", "1 gaseosa ejemplo 500 ml", FakeSheet()
    )
    async with db_pool.connection() as conn:
        cursor = await conn.execute("SELECT product_id, party_id FROM catalog_prices")
        row = await cursor.fetchone()
        assert row is not None
        dear = prices.NewPrice(*row, Decimal("100000"), "PEN", "caja", date(2027, 2, 2), "typed", "example")
        await prices.add_price(conn, dear, actor="example", now=NOW)
    await chat.press(_button(replies, "Cambiar % o T.C."))
    replies = await chat.send("20 0.0001")

    replies = await chat.press(_button(replies, "Usar sugerido"))

    assert replies[-1].rule_id == "VE-023"
    assert (await _version(db_pool))[2] == 0


async def test_another_currency_asks_for_the_rate(db_pool: Pool, tmp_path: Path) -> None:
    """R-Q27: SUNAT has no euro rate, so VE-020 at once."""
    _, replies = await _quoted(
        db_pool, tmp_path, CHANNELS[0], "EUR", "10 gaseosa ejemplo 500 ml", FakeSheet()
    )

    assert replies[-1].rule_id == "VE-020"
    assert [b.title for b in replies[-1].buttons] == ["Escribir T.C.", "Escribir precios", "Volver"]


@pytest.mark.parametrize("channel", CHANNELS)
async def test_typed_prices_are_matched_by_name(db_pool: Pool, tmp_path: Path, channel: Channel) -> None:
    """R-Q27: VE-023 takes one price per line; an unmatched one is asked again."""
    chat, replies = await _quoted(
        db_pool,
        tmp_path,
        channel,
        "PEN",
        "10 gaseosa ejemplo 500 ml\n5 agua ejemplo 1 l",
        FakeSheet(),
    )
    replies = await chat.press(_button(replies, "Escribir precios"))
    assert replies[-1].rule_id == "VE-023"

    replies = await chat.send("gaseosa a 12\nvino a 3")
    assert replies[-1].rule_id == "VE-028"
    replies = await chat.send("2")

    assert [r.rule_id for r in replies] == ["VE-025", "VE-029"]
    assert (await _version(db_pool))[2] == Decimal("130.00")


async def test_a_product_never_bought_is_priced_directly(db_pool: Pool, tmp_path: Path) -> None:
    """R-Q27: no cost at all, so VE-028 and then VE-026."""
    chat, replies = await _quoted(db_pool, tmp_path, CHANNELS[0], "PEN", "5 agua ejemplo 1 l", FakeSheet())
    assert replies[-1].rule_id == "VE-028"

    assert [r.rule_id for r in await chat.send("2")] == ["VE-026", "VE-029"]


@pytest.mark.parametrize("covering", [False, True])
async def test_another_seller_reaches_no_cost_unless_covering(
    db_pool: Pool, tmp_path: Path, covering: bool
) -> None:
    """R-Q49: someone else's draft answers nothing; the person covering its creator sees it."""
    _chat, replies = await _quoted(
        db_pool, tmp_path, CHANNELS[0], "PEN", "10 gaseosa ejemplo 500 ml", FakeSheet()
    )
    press = _button(replies, "Usar sugerido")
    other = sales_chat(db_pool, tmp_path, CHANNELS[0], sender=SENDER)
    await other.ready()
    async with db_pool.connection() as conn:
        await conn.execute("UPDATE sales_quotes SET created_by = %s", (DB_PERSON,))
        await conn.execute(
            "INSERT INTO k_grants (profile_id, area, granted_by) VALUES (%s, 'ventas', 'example') "
            "ON CONFLICT DO NOTHING",
            (SENDER,),
        )
        if covering:
            now = datetime.now(UTC)
            cover = store.Cover(SENDER, DB_PERSON, frozenset({"ventas"}), now + timedelta(days=1))
            await store.add_cover(conn, cover, "example", now)

    replies = await other.press(press.replace("suggested", "price"))

    seen = [r.rule_id for r in replies if (r.rule_id or "").startswith("VE-0")]
    assert seen == (["VE-019"] if covering else [])


async def test_dollars_without_a_rate_ask_for_it(
    db_pool: Pool, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """R-Q27: SUNAT does not answer, so VE-020."""

    async def down(_self: FakeSunat, _day: date) -> Decimal:
        raise SunatUnavailable("down")

    monkeypatch.setattr(FakeSunat, "exchange_rate", down)

    _, replies = await _quoted(
        db_pool, tmp_path, CHANNELS[0], "USD", "10 gaseosa ejemplo 500 ml", FakeSheet()
    )

    assert replies[-1].rule_id == "VE-020"


async def test_a_rate_typed_after_ve_020_is_a_rate_not_a_margin(
    db_pool: Pool, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """R-Q27: VE-020 asks for the T.C.; one typed number is the rate and the margin stays."""
    answered: list[bool] = []

    async def rate(_self: FakeSunat, _day: date) -> Decimal:
        if not answered:
            answered.append(True)
            raise SunatUnavailable("down")
        return Decimal("3.5")

    monkeypatch.setattr(FakeSunat, "exchange_rate", rate)
    chat, _ = await _quoted(db_pool, tmp_path, CHANNELS[0], "USD", "10 gaseosa ejemplo 500 ml", FakeSheet())

    replies = await chat.send("3.71")

    assert replies[-1].rule_id != "VE-020"
    margin, saved_rate, _total = await _version(db_pool)
    assert margin == Decimal(10)  # the default margin_pct, kept
    assert saved_rate == Decimal("3.71")


async def test_a_bad_rate_after_ve_020_asks_again(
    db_pool: Pool, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """R-Q27: 0, a word or a rate of 1000 or more is not a T.C.; VE-020 is asked again."""

    async def down(_self: FakeSunat, _day: date) -> Decimal:
        raise SunatUnavailable("down")

    monkeypatch.setattr(FakeSunat, "exchange_rate", down)
    chat, _ = await _quoted(db_pool, tmp_path, CHANNELS[0], "USD", "10 gaseosa ejemplo 500 ml", FakeSheet())

    for typed in ("0", "abc", "1000"):
        assert (await chat.send(typed))[-1].rule_id == "VE-020"


@pytest.mark.parametrize("answers", [True, False], ids=["rate", "no-rate"])
async def test_each_day_is_asked_of_sunat_once(
    db_pool: Pool, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, answers: bool
) -> None:
    """R-Q15: a day is asked once for the whole pricing, whether it gave a rate or not."""
    asked: list[date] = []

    async def rate(_self: FakeSunat, day: date) -> Decimal:
        asked.append(day)
        if not answers:
            raise SunatUnavailable("down")
        return Decimal("3.5")

    monkeypatch.setattr(FakeSunat, "exchange_rate", rate)

    await _quoted(db_pool, tmp_path, CHANNELS[0], "USD", "10 gaseosa ejemplo 500 ml", FakeSheet())

    assert asked
    assert len(asked) == len(set(asked))


@pytest.mark.parametrize(("currency", "rule_id"), [("PEN", "VE-019"), ("USD", "VE-018")])
async def test_volver_on_the_price_summary_asks_ve_007(
    db_pool: Pool, tmp_path: Path, currency: str, rule_id: str
) -> None:
    """R-K46: VE-018 and VE-019 carry "Volver", which asks VE-007 with the kept lines."""
    chat, replies = await _quoted(
        db_pool, tmp_path, CHANNELS[0], currency, "10 gaseosa ejemplo 500 ml", FakeSheet()
    )
    assert replies[-1].rule_id == rule_id
    assert [b.title for b in replies[-1].buttons][-1] == "Volver"

    asked = await chat.press(_button(replies, "Volver"))

    assert asked[-1].rule_id == "VE-007"


@pytest.mark.parametrize(
    ("currency", "typed", "question", "summary"),
    [("PEN", "20", "VE-022", "VE-019"), ("USD", "20 4", "VE-021", "VE-018")],
)
async def test_volver_on_the_margin_question_shows_the_summary_it_had(
    db_pool: Pool, tmp_path: Path, currency: str, typed: str, question: str, summary: str
) -> None:
    """R-K46: "Volver" on VE-021/022 shows the summary it had; a later number is not taken as a margin."""
    chat, replies = await _quoted(
        db_pool, tmp_path, CHANNELS[0], currency, "10 gaseosa ejemplo 500 ml", FakeSheet()
    )
    replies = await chat.press(chat.button_for("ven_adjust"))
    assert replies[-1].rule_id == question
    replies = await chat.send(typed)
    assert replies[-1].rule_id == summary

    replies = await chat.press(chat.button_for("ven_adjust"))
    assert replies[-1].rule_id == question
    assert [b.title for b in replies[-1].buttons] == ["Volver"]
    replies = await chat.press(_button(replies, "Volver"))

    assert replies[-1].rule_id == summary
    assert "margen 20 %" in replies[-1].text
    saved = (await _version(db_pool))[:2]
    assert saved == ((Decimal(20), None) if currency == "PEN" else (Decimal(20), Decimal(4)))
    later = await chat.send("50")
    assert summary not in [r.rule_id for r in later]
    assert (await _version(db_pool))[:2] == saved


async def test_volver_on_ve_023_keeps_prices_already_saved(db_pool: Pool, tmp_path: Path) -> None:
    """R-K46: "Volver" on VE-023 shows the summary and leaves the prices already saved."""
    chat, replies = await _quoted(
        db_pool,
        tmp_path,
        CHANNELS[0],
        "PEN",
        "10 gaseosa ejemplo 500 ml\n5 agua ejemplo 1 l",
        FakeSheet(),
    )
    replies = await chat.press(_button(replies, "Escribir precios"))
    assert replies[-1].rule_id == "VE-023"
    replies = await chat.send("gaseosa a 12")
    assert replies[-1].rule_id == "VE-028"
    replies = await chat.press(_button(replies, "Volver"))
    assert replies[-1].rule_id == "VE-019"
    replies = await chat.press(_button(replies, "Escribir precios"))
    assert replies[-1].rule_id == "VE-023"
    assert [b.title for b in replies[-1].buttons] == ["Volver"]

    replies = await chat.press(_button(replies, "Volver"))

    assert replies[-1].rule_id == "VE-019"
    assert await _prices(db_pool) == [
        ("Gaseosa Ejemplo 500 ml", Decimal("12")),
        ("Agua Ejemplo 1 L", None),
    ]


async def test_volver_on_ve_028_with_no_cost_at_all_asks_ve_007(db_pool: Pool, tmp_path: Path) -> None:
    """R-K46: with no cost at all, "Volver" on VE-028 asks VE-007, not VE-028 again."""
    chat, replies = await _quoted(db_pool, tmp_path, CHANNELS[0], "PEN", "5 agua ejemplo 1 l", FakeSheet())
    assert replies[-1].rule_id == "VE-028"
    assert [b.title for b in replies[-1].buttons] == ["Volver"]

    asked = await chat.press(_button(replies, "Volver"))

    assert [r.rule_id for r in asked] == ["VE-007"]


async def _sold_quote(
    pool: Pool,
    price: Decimal,
    *,
    customer: int = CUSTOMER,
    currency: str = "PEN",
    state: str = "sent",
    sent_at: datetime | None = NOW,
) -> int:
    """A quotation with one priced line, its state and ``sent_at`` set directly."""
    new = records.NewQuote(customer, currency, "es", "Al contado", 2)
    async with pool.connection() as conn:
        quote = await records.create_quote(conn, BY, new, SERIES)
        line = records.Line("Producto", Decimal(1), product_id=PRODUCT, price=price)
        await records.replace_lines(conn, BY, quote, [line])
        await conn.execute("UPDATE sales_quotes SET state = %s WHERE id = %s", (state, quote.id))
        await conn.execute("UPDATE sales_versions SET sent_at = %s WHERE quote_id = %s", (sent_at, quote.id))
    return quote.id


async def _sold_for(pool: Pool, product: int, customer: int, price: Decimal) -> None:
    """A sent sale of ``product`` to ``customer`` at ``price``."""
    quote_id = await _sold_quote(pool, price, customer=customer)
    async with pool.connection() as conn:
        await conn.execute(
            "UPDATE sales_lines SET product_id = %s WHERE version_id IN "
            "(SELECT id FROM sales_versions WHERE quote_id = %s)",
            (product, quote_id),
        )


async def _draft_line(pool: Pool, name: str) -> tuple[int, int]:
    """The customer of the open draft and the product id of its line ``name``."""
    async with pool.connection() as conn:
        cursor = await conn.execute(
            "SELECT q.customer_id, l.product_id FROM sales_quotes q "
            "JOIN sales_versions v ON v.quote_id = q.id "
            "JOIN sales_lines l ON l.version_id = v.id "
            "WHERE q.state = 'draft' AND l.text = %s",
            (name,),
        )
        row = await cursor.fetchone()
    assert row is not None
    return int(row[0]), int(row[1])


async def _hinted(
    pool: Pool, tmp_path: Path, channel: Channel, price: Decimal = Decimal("8")
) -> tuple[CatalogChat, Any]:
    """A draft asking for the price of a line sold before at ``price`` to the same customer."""
    chat, replies = await _quoted(pool, tmp_path, channel, "PEN", "5 agua ejemplo 1 l", FakeSheet())
    assert replies[-1].rule_id == "VE-028"
    customer, product = await _draft_line(pool, "Agua Ejemplo 1 L")
    await _sold_for(pool, product, customer, price)
    replies = await chat.press(_button(replies, "Volver"))
    return chat, await chat.press(_button(replies, "Poner precios ya"))


@pytest.mark.parametrize("channel", CHANNELS)
async def test_the_price_question_hints_the_last_sale_and_uses_it(
    db_pool: Pool, tmp_path: Path, channel: Channel
) -> None:
    """R-Q27: VE-540 with the last price; "Usar último" prices the line and goes on (VE-026, VE-029)."""
    chat, replies = await _hinted(db_pool, tmp_path, channel)

    assert replies[-1].rule_id == "VE-540"
    assert "Agua Ejemplo 1 L" in replies[-1].text
    assert "S/ 8.00" in replies[-1].text
    assert [b.title for b in replies[-1].buttons] == ["Usar último", "Volver"]
    replies = await chat.press(_button(replies, "Usar último"))

    assert [r.rule_id for r in replies] == ["VE-026", "VE-029"]
    assert await _draft_prices(db_pool) == [("Agua Ejemplo 1 L", Decimal("8"))]


@pytest.mark.parametrize("channel", CHANNELS)
async def test_typing_another_price_at_the_hint_still_works(
    db_pool: Pool, tmp_path: Path, channel: Channel
) -> None:
    """R-Q27: a price typed at VE-540 is saved instead of the hint."""
    chat, replies = await _hinted(db_pool, tmp_path, channel)
    assert replies[-1].rule_id == "VE-540"

    replies = await chat.send("12")

    assert [r.rule_id for r in replies] == ["VE-026", "VE-029"]
    assert await _draft_prices(db_pool) == [("Agua Ejemplo 1 L", Decimal("12"))]


@pytest.mark.parametrize("channel", CHANNELS)
async def test_a_bad_amount_at_the_hint_keeps_the_hint(
    db_pool: Pool, tmp_path: Path, channel: Channel
) -> None:
    """R-Q27: text that is not a price at VE-540 asks again with "Usar último" still there."""
    chat, replies = await _hinted(db_pool, tmp_path, channel)
    assert replies[-1].rule_id == "VE-540"

    replies = await chat.send("abc")

    assert replies[-1].rule_id == "VE-540"
    assert [b.title for b in replies[-1].buttons] == ["Usar último", "Volver"]


@pytest.mark.parametrize("channel", CHANNELS)
async def test_an_old_hint_button_does_not_overwrite_a_typed_price(
    db_pool: Pool, tmp_path: Path, channel: Channel
) -> None:
    """R-Q27: an old "Usar último" only re-asks; it never overwrites a price already typed."""
    chat, replies = await _hinted(db_pool, tmp_path, channel)
    assert replies[-1].rule_id == "VE-540"
    old_hint = _button(replies, "Usar último")

    await chat.send("12")
    replies = await chat.press(old_hint)

    assert replies[-1].rule_id == "VE-540"
    assert await _draft_prices(db_pool) == [("Agua Ejemplo 1 L", Decimal("12"))]


@pytest.mark.parametrize("channel", CHANNELS)
async def test_the_hint_rounds_the_last_price_to_cents(
    db_pool: Pool, tmp_path: Path, channel: Channel
) -> None:
    """R-Q27: the hint shows the price rounded half up to cents and saves what it showed."""
    chat, replies = await _hinted(db_pool, tmp_path, channel, price=Decimal("1.2345"))
    assert replies[-1].rule_id == "VE-540"
    assert "S/ 1.23" in replies[-1].text

    replies = await chat.press(_button(replies, "Usar último"))

    assert await _draft_prices(db_pool) == [("Agua Ejemplo 1 L", Decimal("1.23"))]


@pytest.mark.parametrize("channel", CHANNELS)
async def test_using_the_hint_without_its_sale_now_replies_ve_028(
    db_pool: Pool, tmp_path: Path, channel: Channel
) -> None:
    """R-Q27: "Usar último" re-reads the hint; with its sale cancelled meanwhile it asks VE-028."""
    chat, replies = await _hinted(db_pool, tmp_path, channel)
    assert replies[-1].rule_id == "VE-540"
    async with db_pool.connection() as conn:
        await conn.execute("UPDATE sales_quotes SET state = 'cancelled' WHERE state = 'sent'")

    replies = await chat.press(_button(replies, "Usar último"))

    assert [r.rule_id for r in replies] == ["VE-028"]


@pytest.mark.parametrize("channel", CHANNELS)
async def test_using_the_hint_after_the_quotation_left_draft_shows_its_card(
    db_pool: Pool, tmp_path: Path, channel: Channel
) -> None:
    """R-Q27: "Usar último" on a quotation that is no longer a draft shows its card (VE-051)."""
    chat, replies = await _hinted(db_pool, tmp_path, channel)
    assert replies[-1].rule_id == "VE-540"
    async with db_pool.connection() as conn:
        await conn.execute("UPDATE sales_quotes SET state = 'sent' WHERE state = 'draft'")

    replies = await chat.press(_button(replies, "Usar último"))

    assert [r.rule_id for r in replies] == ["VE-051"]


@pytest.mark.parametrize("channel", CHANNELS)
async def test_without_an_earlier_sale_the_price_question_is_ve_028(
    db_pool: Pool, tmp_path: Path, channel: Channel
) -> None:
    """R-Q27: no earlier sale: VE-028 and no "Usar último"."""
    _chat, replies = await _quoted(db_pool, tmp_path, channel, "PEN", "5 agua ejemplo 1 l", FakeSheet())

    assert replies[-1].rule_id == "VE-028"
    assert [b.title for b in replies[-1].buttons] == ["Volver"]


@pytest.mark.parametrize("channel", CHANNELS)
async def test_a_line_without_a_product_gets_no_hint(db_pool: Pool, tmp_path: Path, channel: Channel) -> None:
    """R-Q27: no hint for a line without a product, even when its name sold before."""
    chat, replies = await _quoted(
        db_pool, tmp_path, channel, "PEN", "10 gaseosa ejemplo 500 ml\n5 agua ejemplo 1 l", FakeSheet()
    )
    customer, product = await _draft_line(db_pool, "Agua Ejemplo 1 L")
    await _sold_for(db_pool, product, customer, Decimal("8"))
    async with db_pool.connection() as conn:
        await conn.execute("UPDATE sales_lines SET product_id = NULL WHERE text = %s", ("Agua Ejemplo 1 L",))

    replies = await chat.press(_button(replies, "Usar sugerido"))

    assert replies[-1].rule_id == "VE-028"
    assert [b.title for b in replies[-1].buttons] == ["Volver"]


@pytest.mark.parametrize("channel", CHANNELS)
async def test_volver_on_the_hint_question_goes_to_the_price_summary(
    db_pool: Pool, tmp_path: Path, channel: Channel
) -> None:
    """R-Q27: "Volver" on VE-540 still shows the price summary (VE-019)."""
    chat, replies = await _quoted(
        db_pool, tmp_path, channel, "PEN", "10 gaseosa ejemplo 500 ml\n5 agua ejemplo 1 l", FakeSheet()
    )
    customer, product = await _draft_line(db_pool, "Agua Ejemplo 1 L")
    await _sold_for(db_pool, product, customer, Decimal("8"))
    replies = await chat.press(_button(replies, "Usar sugerido"))
    assert replies[-1].rule_id == "VE-540"

    replies = await chat.press(_button(replies, "Volver"))

    assert replies[-1].rule_id == "VE-019"


async def test_last_sale_prefers_the_same_customer_over_a_newer_one(db_pool: Pool) -> None:
    """R-Q27: the last price is the same customer's, even when another sold later."""
    await _sold_quote(db_pool, Decimal("8"), sent_at=NOW)
    await _sold_quote(db_pool, Decimal("9"), customer=OTHER_CUSTOMER, sent_at=NOW + timedelta(days=1))

    async with db_pool.connection() as conn:
        price = await records.last_sale_price(conn, PRODUCT, "PEN", CUSTOMER, 0)

    assert price == Decimal("8")


async def test_last_sale_falls_back_to_another_customer(db_pool: Pool) -> None:
    """R-Q27: with no sale to this customer, the last sale to anyone is the hint."""
    await _sold_quote(db_pool, Decimal("9"), customer=OTHER_CUSTOMER)

    async with db_pool.connection() as conn:
        price = await records.last_sale_price(conn, PRODUCT, "PEN", CUSTOMER, 0)

    assert price == Decimal("9")


async def test_last_sale_is_none_without_an_earlier_sale(db_pool: Pool) -> None:
    """R-Q27: a product never sold in this currency has no hint."""
    async with db_pool.connection() as conn:
        price = await records.last_sale_price(conn, PRODUCT, "PEN", CUSTOMER, 0)

    assert price is None


async def test_last_sale_ignores_draft_cancelled_and_other_currency(db_pool: Pool) -> None:
    """R-Q27: only sent, accepted or lapsed sales in the quotation's currency count."""
    await _sold_quote(db_pool, Decimal("6"), sent_at=NOW)
    later = NOW + timedelta(days=1)
    await _sold_quote(db_pool, Decimal("5"), state="draft", sent_at=later)
    await _sold_quote(db_pool, Decimal("4"), state="cancelled", sent_at=later)
    await _sold_quote(db_pool, Decimal("3"), currency="USD", sent_at=later)

    async with db_pool.connection() as conn:
        price = await records.last_sale_price(conn, PRODUCT, "PEN", CUSTOMER, 0)

    assert price == Decimal("6")


async def test_last_sale_ignores_discarded_and_unsent_versions(db_pool: Pool) -> None:
    """R-Q27: only a version that was sent and not discarded counts as a sale."""
    await _sold_quote(db_pool, Decimal("6"), sent_at=NOW)
    later = NOW + timedelta(days=1)
    discarded = await _sold_quote(db_pool, Decimal("5"), sent_at=later)
    async with db_pool.connection() as conn:
        await conn.execute(
            "UPDATE sales_versions SET discarded_at = %s WHERE quote_id = %s", (later, discarded)
        )
    await _sold_quote(db_pool, Decimal("4"), sent_at=None)

    async with db_pool.connection() as conn:
        price = await records.last_sale_price(conn, PRODUCT, "PEN", CUSTOMER, 0)

    assert price == Decimal("6")


async def test_last_sale_ignores_a_zero_price(db_pool: Pool) -> None:
    """R-Q27: a past line with no positive price is not a hint."""
    await _sold_quote(db_pool, Decimal("6"), sent_at=NOW)
    await _sold_quote(db_pool, Decimal("0"), sent_at=NOW + timedelta(days=1))

    async with db_pool.connection() as conn:
        price = await records.last_sale_price(conn, PRODUCT, "PEN", CUSTOMER, 0)

    assert price == Decimal("6")


async def test_last_sale_ignores_a_price_that_rounds_to_zero(db_pool: Pool) -> None:
    """R-Q27: a past price under half a cent would show and save as 0.00, so the older one wins."""
    await _sold_quote(db_pool, Decimal("6"), sent_at=NOW)
    await _sold_quote(db_pool, Decimal("0.004"), sent_at=NOW + timedelta(days=1))

    async with db_pool.connection() as conn:
        price = await records.last_sale_price(conn, PRODUCT, "PEN", CUSTOMER, 0)

    assert price == Decimal("6")


async def test_last_sale_ignores_the_quotation_itself(db_pool: Pool) -> None:
    """R-Q27: a quotation's own lines are not an earlier sale for its hint."""
    other = await _sold_quote(db_pool, Decimal("7"), sent_at=NOW)
    mine = await _sold_quote(db_pool, Decimal("8"), sent_at=NOW + timedelta(days=1))

    async with db_pool.connection() as conn:
        price = await records.last_sale_price(conn, PRODUCT, "PEN", CUSTOMER, mine)

    assert other != mine
    assert price == Decimal("7")
