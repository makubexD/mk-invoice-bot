"""R-W17, R-W18: a month of results and what is open today."""

from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import pytest

from integration import results_db
from integration.catalog_chat import (  # noqa: F401  clean_catalog_chat is autouse once imported
    CHANNELS,
    Channel,
    Replies,
    clean_catalog_chat,
)
from integration.results_chat import Pool, _no_results, chat_for, rs001  # noqa: F401  autouse

pytestmark = pytest.mark.asyncio(loop_scope="session")

#: The last evening of January in Lima; in UTC it is already February.
MONTH_END = datetime(2027, 1, 31, 23, 30, tzinfo=timezone(timedelta(hours=-5)))


def _button(replies: Replies, title: str) -> str:
    return next(b.id for reply in replies for b in reply.buttons if b.title == title)


async def _december(pool: Pool) -> None:
    """RS-001's container, one loaded in November, and December's gastos with no container."""
    await rs001(pool)
    async with pool.connection() as conn:
        old = await results_db.sale(conn, "RK-2026-010", "100")
        await results_db.embarque(conn, old, "RK-2026-010", date(2026, 11, 3))
        await results_db.gasto(conn, 11, "600", paid=results_db.Paid(category="Fumigación"))
        usd = results_db.Paid(category="Pallets", currency="USD")
        await results_db.gasto(conn, 12, "20", paid=usd)
        # Compras' own gasto waits for the supplier's invoice and is still not one (R-W8).
        goods = await results_db.gasto(conn, 13, "100", paid=results_db.Paid(invoice_state="missing"))
        await conn.execute("UPDATE purchases_requests SET expense_id = %s", (goods,))


@pytest.mark.parametrize("channel", CHANNELS)
async def test_the_month_sums_its_containers_and_gastos(
    db_pool: Pool, tmp_path: Path, channel: Channel
) -> None:
    """R-W17, R-W18: only what was loaded that month; dollar gastos named, not subtracted."""
    await _december(db_pool)
    chat = chat_for(db_pool, tmp_path, channel)

    card = await chat.send("/resultados")
    shown = await chat.press("res_month_202612")

    assert _button(card, "Mes") == "res_month_0"
    [text] = shown.texts_with("RS-020")
    assert "diciembre 2026" in text
    assert "Embarques cargados: 1 (RK-2026-013)" in text
    assert "Ventas: S/ 52,360.00" in text
    assert "Resultado de embarques: S/ 5,400.00 · 10.3 %" in text
    assert "− Gastos sin embarque: S/ 600.00" in text
    assert "= Queda en el mes: S/ 4,800.00" in text
    assert "IGV por recuperar de estos embarques: S/ 7,920.00" in text
    assert "En otra moneda, no restados: Pallets USD 20.00" in text
    assert "Gastos sin factura: 1" in text

    loose = await chat.press(_button(shown, "Gastos sin embarque"))
    assert "Fumigación: S/ 600.00" in loose.texts_with("RS-021")[0]
    assert "Total: S/ 600.00" in loose.texts_with("RS-021")[0]

    before = await chat.press(_button(shown, "Mes anterior"))
    [november] = before.texts_with("RS-020")
    assert "noviembre 2026" in november
    assert "Embarques cargados: 1 (RK-2026-010)" in november
    assert "Provisionales: RK-2026-010" in november


async def test_an_empty_month_and_a_container_with_no_rate(db_pool: Pool, tmp_path: Path) -> None:
    """R-W17: an empty month is zeros; a container with no rate is named and left out."""
    async with db_pool.connection() as conn:
        quote = await results_db.sale(conn, "RK-2026-014", "100", results_db.Terms(rate=None))
        await results_db.embarque(conn, quote, "RK-2026-014", MONTH_END.date())
    chat = chat_for(db_pool, tmp_path, CHANNELS[0])
    await chat.send("/resultados")

    chat.at(MONTH_END)
    current = await chat.press("res_month_0")
    empty = await chat.press("res_month_202001")

    [text] = current.texts_with("RS-020")
    assert "(al " in text
    assert "Sin resultado, fuera de los totales: RK-2026-014" in text
    assert "Ventas: S/ 0.00" in text
    [nothing] = empty.texts_with("RS-020")
    assert "Embarques cargados: 0\n" in nothing
    assert "(al " not in nothing


async def test_a_gasto_of_a_cancelled_sale_counts_as_loose(db_pool: Pool, tmp_path: Path) -> None:
    """R-W17: a cancelled quotation is no container, so its gastos are not lost from the month."""
    async with db_pool.connection() as conn:
        quote = await results_db.sale(conn, "RK-2026-011", "100")
        await results_db.gasto(conn, 11, "600", (quote, "RK-2026-011"))
        await conn.execute(
            "UPDATE sales_quotes SET state = 'cancelled', cancelled_at = now() WHERE id = %s", (quote,)
        )
    chat = chat_for(db_pool, tmp_path, "telegram")

    shown = await chat.press("res_month_202612")

    [text] = shown.texts_with("RS-020")
    assert "− Gastos sin embarque: S/ 600.00" in text
