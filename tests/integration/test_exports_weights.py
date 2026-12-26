"""The net weights of the packing list in the chat (R-E22), against real Postgres."""

from __future__ import annotations

from decimal import Decimal
from pathlib import Path

import pytest

from integration.catalog_chat import (
    CatalogChat,
    clean_catalog_chat,  # noqa: F401  autouse once imported
)
from integration.exports_chat import clean_exports  # noqa: F401  autouse once imported
from integration.purchases_chat import clean_purchases  # noqa: F401  autouse once imported
from integration.test_exports_guide import _chat, _one, _operation
from integration.test_exports_packing_file import seller  # noqa: F401  used by name
from invoicebot.modules.catalog import products
from invoicebot.modules.exports import documents
from invoicebot.store.db import Pool

pytestmark = [pytest.mark.asyncio(loop_scope="session"), pytest.mark.usefixtures("seller")]


async def _setup(pool: Pool, tmp_path: Path, ticket_kg: str = "22100") -> tuple[CatalogChat, int]:
    chat = _chat(pool, tmp_path)
    operation_id = await _operation(pool, chat, {"container": "ABCU1234567"})
    async with pool.connection() as conn:
        await conn.execute(
            "INSERT INTO exports_documents (operation_id, ticket_kg) VALUES (%s, %s)",
            (operation_id, Decimal(ticket_kg)),
        )
    return chat, operation_id


async def _product(pool: Pool, export_unit: str = "caja") -> int:
    async with pool.connection() as conn:
        cur = await conn.execute(
            "INSERT INTO catalog_products (name, category_id, purchase_unit, export_unit, factor, "
            "created_at) SELECT 'Agua Ejemplo', id, 'caja', %s, 1, now() FROM catalog_categories "
            "LIMIT 1 RETURNING id",
            (export_unit,),
        )
        row = await cur.fetchone()
    assert row is not None
    return int(row[0])


async def _line(pool: Pool, product_id: int | None, unit: str, quantity: int = 1000) -> None:
    """Make the quotation's one line ``quantity`` ``unit`` of ``product_id``."""
    async with pool.connection() as conn:
        await conn.execute(
            "UPDATE sales_lines SET product_id = %s, unit = %s, quantity = %s",
            (product_id, unit, quantity),
        )


async def _kept(pool: Pool, operation_id: int) -> dict[int, Decimal]:
    async with pool.connection() as conn:
        return await documents.weights(conn, operation_id)


async def _catalog(pool: Pool, product_id: int) -> Decimal | None:
    async with pool.connection() as conn:
        product = await products.live_product(conn, product_id)
    assert product is not None
    return product.net_weight_kg


async def test_a_line_without_product_is_asked_and_kept_on_the_operation(
    db_pool: Pool, tmp_path: Path
) -> None:
    """R-E22: asked once; a text that is no weight asks again."""
    chat, operation_id = await _setup(db_pool, tmp_path)

    asked = _one(await chat.press(f"emb_packing_{operation_id}"), "EM-043")
    assert asked.text.endswith('Peso neto por unidad de "Agua Ejemplo" (kg):')
    _one(await chat.send("mucho"), "EM-043")
    hint = _one(await chat.send("7,5"), "EM-537")
    assert "12.5" in hint.text
    _one(await chat.send("7.5"), "EM-045")

    assert await _kept(db_pool, operation_id) == {1: Decimal("7.5")}
    _one(await chat.press(f"emb_packing_{operation_id}"), "EM-045")


async def test_a_catalog_line_is_asked_once_ever(db_pool: Pool, tmp_path: Path) -> None:
    """R-E22: the answer goes to the product, not to the operation."""
    chat, operation_id = await _setup(db_pool, tmp_path)
    product_id = await _product(db_pool)
    await _line(db_pool, product_id, "caja")

    asked = _one(await chat.press(f"emb_packing_{operation_id}"), "EM-043")
    assert "por caja" in asked.text
    _one(await chat.send("7.2"), "EM-045")

    assert await _catalog(db_pool, product_id) == Decimal("7.2")
    assert await _kept(db_pool, operation_id) == {}
    _one(await chat.press(f"emb_packing_{operation_id}"), "EM-045")


async def test_a_line_in_another_unit_is_not_saved_in_the_catalog(db_pool: Pool, tmp_path: Path) -> None:
    """R-E22: the catalog's weight is per export unit."""
    chat, operation_id = await _setup(db_pool, tmp_path)
    product_id = await _product(db_pool)
    await _line(db_pool, product_id, "pallet", quantity=10)

    _one(await chat.press(f"emb_packing_{operation_id}"), "EM-043")
    _one(await chat.send("700"), "EM-045")

    assert await _catalog(db_pool, product_id) is None
    assert await _kept(db_pool, operation_id) == {1: Decimal("700")}


async def test_more_net_than_the_ticket_is_refused_and_corregir_asks_again(
    db_pool: Pool, tmp_path: Path
) -> None:
    """R-E22: EM-044, then "Corregir" asks every weight again, known ones included."""
    chat, operation_id = await _setup(db_pool, tmp_path, ticket_kg="5000")
    await _line(db_pool, None, "caja")

    _one(await chat.press(f"emb_packing_{operation_id}"), "EM-043")
    refused = _one(await chat.send("6"), "EM-044")
    assert "(6,000 kg) supera el del ticket (5,000 kg)" in refused.text

    _one(await chat.press(refused.buttons[0].id), "EM-043")
    _one(await chat.send("5"), "EM-045")

    assert await _kept(db_pool, operation_id) == {1: Decimal("5")}


async def test_corregir_asks_every_line_in_order(db_pool: Pool, tmp_path: Path) -> None:
    """R-E22: each line again, once."""
    chat, operation_id = await _setup(db_pool, tmp_path)
    async with db_pool.connection() as conn:
        await conn.execute(
            "INSERT INTO sales_lines (version_id, position, text, quantity, price) "
            "SELECT version_id, 2, 'Jugo Ejemplo', 1, 1 FROM sales_lines"
        )
    await chat.press(f"emb_packing_{operation_id}")
    await chat.send("1")
    _one(await chat.send("2"), "EM-045")

    assert "Agua" in _one(await chat.press(f"emb_reweigh_{operation_id}"), "EM-043").text
    assert "Jugo" in _one(await chat.send("3"), "EM-043").text
    _one(await chat.send("4"), "EM-045")

    assert await _kept(db_pool, operation_id) == {1: Decimal("3"), 2: Decimal("4")}


async def test_dropped_weights_are_asked_again(db_pool: Pool, tmp_path: Path) -> None:
    """E-D455: a new agreed version starts without the kept weights."""
    chat, operation_id = await _setup(db_pool, tmp_path)
    await chat.press(f"emb_packing_{operation_id}")
    await chat.send("1")

    async with db_pool.connection() as conn:
        await documents.drop_weights(conn, operation_id)

    _one(await chat.press(f"emb_packing_{operation_id}"), "EM-043")


@pytest.mark.parametrize(
    "typed",
    [
        "",
        "   ",
        "0",
        "-3",
        "٧.٥",
        "1e3",
        "NaN",
        "9" * 40,
        "100000000000",
        "7.5.1",
        "siete",
        "7.5 kg 8",
        "x" * 3000,
    ],
)
async def test_a_weight_that_is_not_one_is_asked_again_and_keeps_nothing(
    db_pool: Pool, tmp_path: Path, typed: str
) -> None:
    """R-E22, EM-043: empty, oversized, wrong-language or wrong-shape text is asked for again, never kept."""
    chat, operation_id = await _setup(db_pool, tmp_path)
    product_id = await _product(db_pool)
    await _line(db_pool, product_id, "caja")
    _one(await chat.press(f"emb_packing_{operation_id}"), "EM-043")

    replies = await chat.send(typed)

    _one(replies, "EM-043")
    assert await _catalog(db_pool, product_id) is None
    assert await _kept(db_pool, operation_id) == {}
    _one(await chat.send("7.5 kg"), "EM-045")
    assert await _catalog(db_pool, product_id) == Decimal("7.5")


@pytest.mark.parametrize(
    "text",
    [
        "Mango " * 400,
        "文件 マンゴー 🥭" * 20,
        "وثائق المانجو",
        "Línea\ncon\tsaltos\x00y nulos",
        "=SUM(A1:A9)",
        "A" * 5000,
    ],
    ids=["long", "cjk-emoji", "rtl", "control", "formula", "one-word"],
)
async def test_a_line_text_of_any_shape_still_prints_the_list(
    db_pool: Pool, tmp_path: Path, text: str
) -> None:
    """R-E22, R-E23: an oversized or odd product text is cut or kept and the list prints, never K-001."""
    chat, operation_id = await _setup(db_pool, tmp_path)
    async with db_pool.connection() as conn:
        await conn.execute("UPDATE sales_lines SET text = %s", (text.replace("\x00", ""),))
    _one(await chat.press(f"emb_packing_{operation_id}"), "EM-043")

    replies = await chat.send("7.5")

    assert "K-001" not in [r.rule_id for r in replies]
    assert [r.rule_id for r in replies if r.rule_id in ("EM-045", "EM-083")] != []


async def test_a_weight_with_a_decimal_comma_gets_the_point_hint(db_pool: Pool, tmp_path: Path) -> None:
    """R-E22, EM-537: "7,5" is not kept; the reply says to write the weight with a decimal point."""
    chat, operation_id = await _setup(db_pool, tmp_path)
    product_id = await _product(db_pool)
    await _line(db_pool, product_id, "caja")
    _one(await chat.press(f"emb_packing_{operation_id}"), "EM-043")

    _one(await chat.send("7,5"), "EM-537")

    assert await _catalog(db_pool, product_id) is None
    _one(await chat.send("7.5 kg"), "EM-045")
