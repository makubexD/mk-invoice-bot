"""R-Q5, R-Q72: the Compras lines of the daily summary and their rows."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from integration.catalog_chat import (  # noqa: F401  clean_catalog_chat is autouse once imported
    OWNER,
    clean_catalog_chat,
)
from integration.purchases_chat import (  # noqa: F401  clean_purchases is autouse once imported
    Paying,
    clean_paying,
    clean_purchases,
)
from integration.test_purchases_payments import ordered, pay
from invoicebot.kernel.live_settings import LiveSection
from invoicebot.kernel.registry import SummaryScope
from invoicebot.modules.purchases.settings import PurchasesSettings
from invoicebot.modules.purchases.summary import PurchasesSummary
from invoicebot.modules.purchases.texts_es import PURCHASES
from invoicebot.store.db import Pool

pytestmark = [pytest.mark.asyncio(loop_scope="session"), pytest.mark.usefixtures("clean_paying")]


def _source(hours: int = 24) -> PurchasesSummary:
    section = {"unanswered_hours": hours}
    return PurchasesSummary(LiveSection(section, PurchasesSettings.model_validate, ()))


async def _said(pool: Pool, person: str, everyone: bool) -> tuple[list[str], list[Any]]:
    unused: Any = None
    scope = SummaryScope(person, everyone, unused, PURCHASES.entries, "America/Lima")
    async with pool.connection() as conn:
        lines = await _source().lines(conn, scope)
        rows = await _source().pending(conn, scope)
    texts = [PURCHASES.entries[line.text_id].format(**line.values) for line in lines]
    return texts, [row.button_id for row in rows]


async def test_summary_says_the_debt_then_the_missing_invoice_and_yesterday(
    db_pool: Pool, tmp_path: Path
) -> None:
    """R-Q72: a debt is a line; once paid, its missing invoice and, a day later, the payment."""
    chat = Paying(db_pool, tmp_path).chat()
    request = await ordered(chat, db_pool)

    owed, rows = await _said(db_pool, OWNER, everyone=True)
    assert owed == ["Debes S/ 23.60 a Bebidas Alfa (COT-2027-007)."]
    assert rows == [f"com_card_{request}"]

    await pay(chat, request, "23.60")
    async with db_pool.connection() as conn:
        await conn.execute("UPDATE purchases_payments SET created_at = now() - interval '1 day'")
    paid, rows = await _said(db_pool, OWNER, everyone=True)
    assert paid == [
        "Facturas pendientes: 01_Bebidas Alfa.",
        "Ayer: 0 solicitudes enviadas, 1 pagos a proveedores.",
    ]
    assert rows == [f"com_missing_{request}"]


async def test_summary_covers_only_the_persons_own(db_pool: Pool, tmp_path: Path) -> None:
    """R-Q5: another person's records are in neither the lines nor the rows."""
    await ordered(Paying(db_pool, tmp_path).chat(), db_pool)

    assert await _said(db_pool, "daniel", everyone=False) == ([], [])
