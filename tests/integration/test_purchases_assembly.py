"""R-Q69: what was bought for a sale against what the assembler charged."""

from __future__ import annotations

from decimal import Decimal
from pathlib import Path

import pytest

from integration.catalog_chat import (  # noqa: F401  clean_catalog_chat is autouse once imported
    OWNER,
    CatalogChat,
    clean_catalog_chat,
)
from integration.expenses_fakes import FakeReader
from integration.purchases_chat import (  # noqa: F401  clean_purchases is autouse once imported
    Paying,
    clean_paying,
    clean_purchases,
    mail_tick,
)
from integration.test_purchases_prices import _draft, _rows
from integration.test_purchases_supplier import _press, _ruc, _seed
from invoicebot.kernel.files import FileText, InvoiceLine
from invoicebot.store.db import Pool

pytestmark = [pytest.mark.asyncio(loop_scope="session"), pytest.mark.usefixtures("clean_paying")]

_XML = b"<Invoice/>"


async def _order(chat: CatalogChat, pool: Pool, supplier: int, product: int, price: str) -> int:
    request = await _draft(pool, OWNER, supplier, [product], 10)
    asked = await chat.press(f"com_price_{request}")
    await chat.press(_press(asked, "Sin IGV"))
    replies = await chat.send(price)
    await chat.press(_press(replies, "No dice"))
    # Two requests of one number would be compared as rival offers, so the order is pressed directly.
    await chat.press(f"com_order_{request}_1")
    return request


@pytest.mark.parametrize(
    ("assembled", "factor", "shortfall"),
    [(8, 1, "2"), (10, 1, None), (12, 1, None), (20, 6, "40")],
    ids=["fewer", "equal", "more", "units follow the factor"],
)
async def test_fewer_assembled_than_bought_is_shown_and_registered(
    db_pool: Pool, tmp_path: Path, assembled: int, factor: int, shortfall: str | None
) -> None:
    """R-Q69: units charged by the assembler against units bought for the same sale."""
    (maker, warehouse), (box, work) = await _seed(
        db_pool, ["Cajas Uno", "Almacén Sur"], ["Caja de cartón", "Armado de caja"]
    )
    async with db_pool.connection() as conn:
        await conn.execute("UPDATE catalog_products SET factor = %s WHERE id = %s", (factor, box))
    line = InvoiceLine("Armado de caja", Decimal(assembled), None)
    read = FileText(
        "",
        doc="F001-9",
        total=Decimal("11.80"),
        currency="PEN",
        issuer=_ruc(2),
        kind="factura",
        lines=(line,),
    )
    chat = Paying(db_pool, tmp_path, reader=FakeReader({_XML: read})).chat()
    chat.erp_modules["purchases"] = {"assembly": [[str(work), str(box)]]}
    await _order(chat, db_pool, maker, box, "2")
    service = await _order(chat, db_pool, warehouse, work, "1")
    await chat.press(f"com_invhave_{service}")

    replies = await chat.send_file("factura.xml", "application/xml", _XML)

    short = [sent for sent in replies if sent.rule_id == "CP-062"]
    assert bool(short) == (shortfall is not None)
    if shortfall is None:
        return
    assert f"{shortfall} compradas y no armadas" in short[0].text
    await chat.press(_press(replies, "Registrar merma"))
    await chat.send("faltó")
    rows = await _rows(db_pool, "SELECT assembled, note FROM purchases_merma WHERE assembled IS NOT NULL")
    assert rows == [(Decimal(assembled), "faltó")]


async def test_another_buyers_supplier_and_money_are_not_shown(db_pool: Pool, tmp_path: Path) -> None:
    """R-Q77: the units are the whole sale's, but not whose they were or what they cost."""
    (maker, warehouse), (box, work) = await _seed(
        db_pool, ["Cajas Uno", "Almacén Sur"], ["Caja de cartón", "Armado de caja"]
    )
    line = InvoiceLine("Armado de caja", Decimal(8), None)
    read = FileText(
        "",
        doc="F001-9",
        total=Decimal("11.80"),
        currency="PEN",
        issuer=_ruc(2),
        kind="factura",
        lines=(line,),
    )
    world = Paying(db_pool, tmp_path, reader=FakeReader({_XML: read}))
    section = {"assembly": [[str(work), str(box)]]}
    owner = world.chat()
    owner.erp_modules["purchases"] = section
    await _order(owner, db_pool, maker, box, "2")
    service = await _order(owner, db_pool, warehouse, work, "1")
    chat = world.chat(sender="daniel")
    chat.erp_modules["purchases"] = section
    await chat.ready()
    async with db_pool.connection() as conn:
        await conn.execute("UPDATE purchases_requests SET created_by = 'daniel' WHERE id = %s", (service,))
        await conn.execute(
            "INSERT INTO k_grants (profile_id, area, granted_by) VALUES ('daniel', 'gastos', 'o')"
            " ON CONFLICT DO NOTHING"
        )
    await chat.press(f"com_invhave_{service}")

    replies = await chat.send_file("factura.xml", "application/xml", _XML)

    short = next(sent.text for sent in replies if sent.rule_id == "CP-062")
    assert "Compradas 10 (—)" in short
    assert "(— con IGV)" in short
    assert "Cajas Uno" not in short


@pytest.mark.parametrize(
    ("second_currency", "value"),
    [("PEN", "S/ 9.44"), ("USD", "S/ 4.72 + USD 4.72")],
    ids=["one currency", "two currencies"],
)
async def test_who_sees_every_purchase_is_told_the_suppliers_and_the_cost(
    db_pool: Pool, tmp_path: Path, second_currency: str, value: str
) -> None:
    """R-Q69: the units not assembled cost their share of each purchase, by currency, with IGV."""
    (maker, other, warehouse), (box, work) = await _seed(
        db_pool, ["Cajas Uno", "Cajas Dos", "Almacén Sur"], ["Caja de cartón", "Armado de caja"]
    )
    line = InvoiceLine("Armado de caja", Decimal(16), None)
    read = FileText(
        "",
        doc="F001-9",
        total=Decimal("18.88"),
        currency="PEN",
        issuer=_ruc(3),
        kind="factura",
        lines=(line,),
    )
    chat = Paying(db_pool, tmp_path, reader=FakeReader({_XML: read})).chat()
    chat.erp_modules["purchases"] = {"assembly": [[str(work), str(box)]]}
    await _order(chat, db_pool, maker, box, "2")
    second = await _order(chat, db_pool, other, box, "2")
    async with db_pool.connection() as conn:
        await conn.execute(
            "UPDATE purchases_requests SET currency = %s WHERE id = %s", (second_currency, second)
        )
    service = await _order(chat, db_pool, warehouse, work, "1")
    await chat.press(f"com_invhave_{service}")

    replies = await chat.send_file("factura.xml", "application/xml", _XML)

    short = next(sent.text for sent in replies if sent.rule_id == "CP-062")
    assert "Compradas 20 (Cajas Uno, Cajas Dos)" in short
    assert f"({value} con IGV)" in short


async def test_a_buyer_who_sees_part_is_told_those_suppliers_and_no_cost(
    db_pool: Pool, tmp_path: Path
) -> None:
    """R-Q77: a cost that includes another buyer's purchase is not shown, even in part."""
    (maker, other, warehouse), (box, work) = await _seed(
        db_pool, ["Cajas Uno", "Cajas Dos", "Almacén Sur"], ["Caja de cartón", "Armado de caja"]
    )
    line = InvoiceLine("Armado de caja", Decimal(16), None)
    read = FileText(
        "",
        doc="F001-9",
        total=Decimal("18.88"),
        currency="PEN",
        issuer=_ruc(3),
        kind="factura",
        lines=(line,),
    )
    world = Paying(db_pool, tmp_path, reader=FakeReader({_XML: read}))
    section = {"assembly": [[str(work), str(box)]]}
    owner = world.chat()
    owner.erp_modules["purchases"] = section
    mine = await _order(owner, db_pool, maker, box, "2")
    await _order(owner, db_pool, other, box, "2")
    service = await _order(owner, db_pool, warehouse, work, "1")
    chat = world.chat(sender="daniel")
    chat.erp_modules["purchases"] = section
    await chat.ready()
    async with db_pool.connection() as conn:
        await conn.execute(
            "UPDATE purchases_requests SET created_by = 'daniel' WHERE id = ANY(%s)", ([mine, service],)
        )
        await conn.execute(
            "INSERT INTO k_grants (profile_id, area, granted_by) VALUES ('daniel', 'gastos', 'o')"
            " ON CONFLICT DO NOTHING"
        )
    await chat.press(f"com_invhave_{service}")

    replies = await chat.send_file("factura.xml", "application/xml", _XML)

    short = next(sent.text for sent in replies if sent.rule_id == "CP-062")
    assert "Compradas 20 (Cajas Uno, otras compras)" in short
    assert "(— con IGV)" in short
    assert "Cajas Dos" not in short


async def test_the_warehouse_is_told_the_shortfall_without_the_seller(db_pool: Pool, tmp_path: Path) -> None:
    """R-Q69, E-D384: CP-211 in the warehouse's thread names the order, not whom it was bought from."""
    (maker, warehouse), (box, work) = await _seed(
        db_pool, ["Cajas Uno", "Almacén Sur"], ["Caja de cartón", "Armado de caja"]
    )
    async with db_pool.connection() as conn:
        await conn.execute(
            "UPDATE catalog_parties SET quote_email = 'almacen@example.com' WHERE id = %s", (warehouse,)
        )
    line = InvoiceLine("Armado de caja", Decimal(8), None)
    read = FileText(
        "",
        doc="F001-9",
        total=Decimal("11.80"),
        currency="PEN",
        issuer=_ruc(2),
        kind="factura",
        lines=(line,),
    )
    world = Paying(db_pool, tmp_path, reader=FakeReader({_XML: read}))
    chat = world.chat()
    chat.erp_modules["purchases"] = {"assembly": [[str(work), str(box)]]}
    await _order(chat, db_pool, maker, box, "2")
    service = await _draft(db_pool, OWNER, warehouse, [work], 10)
    await chat.press(f"com_send_{service}")
    await mail_tick(chat)
    asked = await chat.press(f"com_price_{service}")
    await chat.press(_press(asked, "Sin IGV"))
    await chat.press(_press(await chat.send("1"), "No dice"))
    await chat.press(f"com_order_{service}_1")
    await chat.press(f"com_invhave_{service}")
    replies = await chat.send_file("factura.xml", "application/xml", _XML)
    short = [sent for sent in replies if sent.rule_id == "CP-062"]
    before = len(world.mail.sent)

    asked = await chat.press(_press(short, "Avisar en su hilo"))
    await chat.press(_press(asked, "Enviar"))

    (mail,) = world.mail.sent[before:]
    assert "Compramos 10 de Caja de cartón (pedido " in mail.body
    assert "quedan 2 sin armar" in mail.body
    assert "Cajas Uno" not in mail.body
