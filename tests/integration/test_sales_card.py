"""A quotation's card and the lists on both channels (R-Q19, R-Q48, R-Q49)."""

from __future__ import annotations

from collections.abc import AsyncIterator
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
import pytest_asyncio

from integration.catalog_chat import (  # noqa: F401  clean_catalog_chat is autouse once imported
    CHANNELS,
    DB_PERSON,
    OWNER,
    SENDER,
    Channel,
    clean_catalog_chat,
)
from integration.sales_chat import sales_chat
from invoicebot.channels.base import BUTTONS_LABEL_MAX_CHARS
from invoicebot.kernel.report_format import DATE_FORMAT_KEY
from invoicebot.kernel.setting_store import StoredSetting
from invoicebot.store.db import Pool

pytestmark = pytest.mark.asyncio(loop_scope="session")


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


async def _quote(pool: Pool, number: str, state: str = "draft", by: str = SENDER) -> int:
    """A quotation with one priced line; a sent one has its validity date and PDF."""
    async with pool.connection() as conn:
        row = await (
            await conn.execute(
                "INSERT INTO catalog_parties (kind, short_name, currency, country) "
                "VALUES ('customer', %s, 'PEN', 'España') RETURNING id",
                (f"Cliente {number}",),
            )
        ).fetchone()
        assert row is not None
        row = await (
            await conn.execute(
                "INSERT INTO sales_quotes (number, customer_id, currency, state, created_by) "
                "VALUES (%s, %s, 'PEN', %s, %s) RETURNING id",
                (number, row[0], state, by),
            )
        ).fetchone()
        assert row is not None
        sent = state != "draft"
        version = await (
            await conn.execute(
                "INSERT INTO sales_versions (quote_id, version, language, terms, validity_days, total, "
                "valid_until, pdf_file_id) VALUES (%s, 1, 'es', 'Pago al contado', 2, 20, %s, %s) "
                "RETURNING id",
                (row[0], "2027-03-05" if sent else None, "example-pdf-id" if sent else None),
            )
        ).fetchone()
        assert version is not None
        await conn.execute(
            "INSERT INTO sales_lines (version_id, position, text, quantity, price) "
            "VALUES (%s, 1, 'Agua Ejemplo', 10, 2)",
            (version[0],),
        )
    return int(row[0])


def _titles(replies: Any) -> list[str]:
    return [b.title for b in replies[-1].buttons]


@pytest.mark.parametrize("channel", CHANNELS)
async def test_the_list_pages_newest_first(db_pool: Pool, tmp_path: Path, channel: Channel) -> None:
    """R-Q19, R-Q48: 8 records, "Más" and "Volver"; then the rest."""
    for n in range(1, 12):
        await _quote(db_pool, f"COT-2027-{n:04}")
    chat = sales_chat(db_pool, tmp_path, channel)
    await chat.send("/ventas")

    replies = await chat.press("ven_list")

    assert replies[-1].rule_id == "VE-052"
    assert _titles(replies) == [f"COT-2027-{n:04}" for n in range(11, 3, -1)] + ["Más", "Volver"]
    assert all(len(title) <= BUTTONS_LABEL_MAX_CHARS for title in _titles(replies))
    replies = await chat.press(replies[-1].buttons[-2].id)
    assert _titles(replies) == ["COT-2027-0003", "COT-2027-0002", "COT-2027-0001", "Volver"]


@pytest.mark.parametrize("paid", ["pending", "partial"])
async def test_the_row_of_a_sent_quotation_says_when_it_lapses(
    db_pool: Pool, tmp_path: Path, paid: str
) -> None:
    """R-Q48, E-D340: "vence" only while it can still lapse, so not once it has a payment."""
    quote_id = await _quote(db_pool, "COT-2027-0001", "sent")
    async with db_pool.connection() as conn:
        await conn.execute("UPDATE sales_quotes SET pay_state = %s WHERE id = %s", (paid, quote_id))
    chat = sales_chat(db_pool, tmp_path, CHANNELS[0])
    await chat.send("/ventas")

    replies = await chat.press("ven_list")

    description = replies[-1].buttons[0].description or ""
    assert ("vence 05/03/2027" in description) == (paid == "pending")


@pytest.mark.parametrize(
    ("state", "buttons"),
    [
        ("draft", ["Enviar", "Editar", "Ver PDF", "Copiar para otro", "Anular", "Volver"]),
        ("sent", ["Ver PDF", "Nueva versión", "Copiar para otro", "Anular", "Volver"]),
        ("cancelled", ["Ver PDF", "Copiar para otro", "Volver"]),
    ],
)
async def test_the_card_offers_what_fits_the_state(
    db_pool: Pool, tmp_path: Path, state: str, buttons: list[str]
) -> None:
    """R-Q48: VE-051; "Enviar" only while a version can still be sent."""
    quote_id = await _quote(db_pool, "COT-2027-0001", state)
    chat = sales_chat(db_pool, tmp_path, CHANNELS[0])
    await chat.send("/ventas")

    replies = await chat.press(f"ven_open_{quote_id}")

    assert replies[-1].rule_id == "VE-051"
    assert "Total S/ 20.00 · Pendiente" in replies[-1].text
    assert ("vence 05/03/2027" in replies[-1].text) == (state == "sent")
    assert _titles(replies) == buttons


@pytest.mark.parametrize("channel", CHANNELS)
async def test_a_sent_versions_pdf_is_linked(db_pool: Pool, tmp_path: Path, channel: Channel) -> None:
    """R-Q48: "Ver PDF" answers VE-043 with the PDF as it was made."""
    quote_id = await _quote(db_pool, "COT-2027-0001", "sent")
    chat = sales_chat(db_pool, tmp_path, channel)
    await chat.send("/ventas")

    replies = await chat.press(f"ven_seepdf_{quote_id}")

    assert replies[-1].rule_id == "VE-043"
    assert "example-pdf-id" in replies[-1].text


async def test_a_seller_sees_only_their_own(db_pool: Pool, tmp_path: Path) -> None:
    """R-Q49: another's quotation is not listed and its buttons answer nothing."""
    mine = await _quote(db_pool, "COT-2027-0001")
    theirs = await _quote(db_pool, "COT-2027-0002", "sent", by=DB_PERSON)
    chat = sales_chat(db_pool, tmp_path, CHANNELS[0], sender=SENDER)
    await chat.ready()
    async with db_pool.connection() as conn:
        await conn.execute(
            "INSERT INTO k_grants (profile_id, area, granted_by) VALUES (%s, 'ventas', 'example') "
            "ON CONFLICT DO NOTHING",
            (SENDER,),
        )
    await chat.send("/ventas")

    assert _titles(await chat.press("ven_list")) == ["COT-2027-0001", "Volver"]
    assert (await chat.press(f"ven_open_{mine}"))[-1].rule_id == "VE-051"
    for name in ("open", "seepdf", "resume", "newver", "copy"):
        replies = await chat.press(f"ven_{name}_{theirs}")
        assert not [r for r in replies if (r.rule_id or "").startswith("VE-")]


async def test_the_date_format_setting_changes_the_dates_of_the_card(db_pool: Pool, tmp_path: Path) -> None:
    """report.date_format: the card writes the validity date as the owner chose; the default is dd/mm/yyyy."""
    quote_id = await _quote(db_pool, "COT-2027-0001", "sent")
    chat = sales_chat(db_pool, tmp_path, CHANNELS[0])
    await chat.send("/ventas")
    settings = await chat.live_settings()
    row = StoredSetting(DATE_FORMAT_KEY, "aaaa-mm-dd", OWNER, datetime.now(UTC))
    settings.put(DATE_FORMAT_KEY, row)

    replies = await chat.press(f"ven_open_{quote_id}")

    assert "vence 2027-03-05" in replies[-1].text
