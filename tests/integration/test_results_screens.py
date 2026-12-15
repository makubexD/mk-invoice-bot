"""R-W1, R-W2, R-W9 to R-W15: ``/resultados`` and the rate it asks for, on both channels."""

from pathlib import Path

import pytest

from integration import results_db
from integration.catalog_chat import (  # noqa: F401  clean_catalog_chat is autouse once imported
    CHANNELS,
    OWNER,
    SENDER,
    Channel,
    clean_catalog_chat,
)
from integration.results_chat import Pool, _no_results, chat_for, rs001  # noqa: F401  autouse
from invoicebot.kernel import store

pytestmark = pytest.mark.asyncio(loop_scope="session")


@pytest.mark.parametrize("channel", CHANNELS)
async def test_the_command_shows_the_newest_containers_result(
    db_pool: Pool, tmp_path: Path, channel: Channel
) -> None:
    """R-W9 to R-W15: RS-001's numbers from what the modules recorded."""
    await rs001(db_pool)

    replies = await chat_for(db_pool, tmp_path, channel).send("/resultados")

    [card] = replies.texts_with("RS-001")
    assert "Resultados · RK-2026-013 · Hostelería Ejemplo\n" in card
    assert "Venta USD 15,400.00 (T.C. 3.40): S/ 52,360.00" in card
    assert "= Resultado: S/ 5,400.00 · 10.3 %" in card
    assert "Cobrado: USD 10,780.00 de USD 15,400.00 (70 %)" in card
    assert "por recuperar: S/ 7,920.00" in card
    assert "Gastos sin factura: 1" in card
    assert "provisional" not in card


@pytest.mark.parametrize(
    ("typed", "shown", "hidden"),
    [(True, "Venta (proforma) USD 12,000.00", "11,000.00"), (False, "Venta USD 11,000.00", "(proforma)")],
)
async def test_a_typed_invoice_total_counts_only_once_confirmed(
    db_pool: Pool, tmp_path: Path, typed: bool, shown: str, hidden: str
) -> None:
    """R-W9, E-D472: Resultados shows the proforma until the admin confirms a typed total."""
    async with db_pool.connection() as conn:
        quote = await results_db.sale(conn, "RK-2026-015", "12000")
        operation = await results_db.embarque(conn, quote, "RK-2026-015", None)
        await results_db.export_file(conn, operation, "invoice", "11000", typed=typed)

    replies = await chat_for(db_pool, tmp_path, CHANNELS[0]).send("/resultados")

    [card] = replies.texts_with("RS-001")
    assert shown in card
    assert hidden not in card


async def test_a_container_with_nothing_final_says_what_is_missing(db_pool: Pool, tmp_path: Path) -> None:
    """R-W14: provisional, with the missing papers named."""
    async with db_pool.connection() as conn:
        await results_db.sale(conn, "RK-2026-014", "12000")

    replies = await chat_for(db_pool, tmp_path, CHANNELS[0]).send("/resultados")

    [card] = replies.texts_with("RS-001")
    assert "· provisional" in card
    assert "Venta (proforma) USD 12,000.00" in card
    assert "Falta: factura de exportación, compra, gastos." in card


@pytest.mark.parametrize("channel", CHANNELS)
async def test_a_missing_rate_is_asked_once_and_kept_here(
    db_pool: Pool, tmp_path: Path, channel: Channel
) -> None:
    """R-W13, E-D462: a bad rate asks again; the good one is kept and the quotation is not written."""
    async with db_pool.connection() as conn:
        await results_db.sale(conn, "RK-2026-014", "100", results_db.Terms(rate=None))
    chat = chat_for(db_pool, tmp_path, channel)

    asked = await chat.send("/resultados")
    assert "soles por 1 USD" in asked.texts_with("RS-003")[0]
    for bad in ("tres", "0", "100", "3.12345"):
        assert (await chat.send(bad)).texts_with("RS-012"), bad
    answered = await chat.send("3.5")

    assert "S/ 350.00" in answered.texts_with("RS-001")[0]
    again = await chat.send("/resultados")
    assert again.texts_with("RS-001")
    assert not again.texts_with("RS-003")
    async with db_pool.connection() as conn:
        row = await (await conn.execute("SELECT rate FROM sales_versions")).fetchone()
    assert row == (None,)


async def test_a_second_foreign_currency_is_named(db_pool: Pool, tmp_path: Path) -> None:
    """E-D466: a dollar gasto on a euro sale is never converted with the euro rate."""
    async with db_pool.connection() as conn:
        terms = results_db.Terms(currency="EUR", rate="3.9")
        quote = await results_db.sale(conn, "RK-2026-015", "100", terms)
        await results_db.gasto(conn, 4, "5", (quote, "RK-2026-015"), results_db.Paid(currency="USD"))

    replies = await chat_for(db_pool, tmp_path, CHANNELS[0]).send("/resultados")

    assert "USD" in replies.texts_with("RS-008")[0]


async def test_with_no_accepted_quotation_it_says_so(db_pool: Pool, tmp_path: Path) -> None:
    """R-W3: nothing to compute."""
    replies = await chat_for(db_pool, tmp_path, CHANNELS[0]).send("/resultados")

    assert replies.texts_with("RS-011")


async def test_with_the_module_off_there_is_no_result(db_pool: Pool, tmp_path: Path) -> None:
    """R-W1: nothing of results answers."""
    await rs001(db_pool)

    replies = await chat_for(db_pool, tmp_path, CHANNELS[0], results_on=False).send("/resultados")

    assert not replies.texts_with("RS-001")


async def test_another_admin_is_refused(db_pool: Pool, tmp_path: Path) -> None:
    """R-W2: the admin area is not enough; only the owner sees results."""
    await rs001(db_pool)
    chat = chat_for(db_pool, tmp_path, CHANNELS[0], sender=SENDER)
    await chat.ready()
    async with db_pool.connection() as conn:
        await store.grant(conn, SENDER, "admin", OWNER, await store.db_now(conn))

    replies = await chat.send("/resultados")

    assert replies.texts_with("RS-009")
    assert not replies.texts_with("RS-001")
