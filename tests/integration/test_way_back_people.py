"""R-K47, E-D880: the idle warnings and the close name the month, quotation, claim or person."""

from __future__ import annotations

from collections.abc import AsyncIterator, Mapping
from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest
import pytest_asyncio

from integration.catalog_chat import (
    DB_CHATTER,
    clean_catalog_chat,  # noqa: F401  autouse once imported
)
from integration.sales_pay_chat import add_quote
from integration.test_erp_join_requests import (
    bot,  # noqa: F401  a fixture
    erp_yaml,  # noqa: F401  a fixture
    owner_prefers,  # noqa: F401  a fixture
)
from integration.test_receipts_flow import _sender_and_claim
from integration.test_reimbursement_approval import (
    _World,
    clean_money,  # noqa: F401  autouse once imported
)
from invoicebot.channels.base import BUTTONS_LABEL_MAX_CHARS
from invoicebot.kernel.registry import Focus, WayBack, WayBackFn
from invoicebot.kernel.texts import Catalog
from invoicebot.kernel.texts_es import KERNEL
from invoicebot.modules.admin.handler import EMAIL_PREFIX
from invoicebot.modules.admin.limits import tag_of
from invoicebot.modules.admin.remove import ASK_PREFIX
from invoicebot.modules.admin.texts_es import ADMIN_CATALOG as ADMIN
from invoicebot.modules.admin.way import WAY_BACK as ADMIN_WAY
from invoicebot.modules.partner import store
from invoicebot.modules.partner.screens import TABLE as PARTNER_TABLE
from invoicebot.modules.partner.texts_es import PARTNER
from invoicebot.modules.partner.way import WAY_BACK as PARTNER_WAY
from invoicebot.modules.receipts import claims
from invoicebot.modules.receipts.screens import TABLE as RECEIPTS_TABLE
from invoicebot.modules.receipts.screens import document_of
from invoicebot.modules.receipts.texts_es import RECEIPTS
from invoicebot.modules.receipts.way import WAY_BACK as RECEIPTS_WAY
from invoicebot.modules.tax import records as tax_records
from invoicebot.modules.tax.screens import TABLE as TAX_TABLE
from invoicebot.modules.tax.texts_es import TAX
from invoicebot.modules.tax.way import WAY_BACK as TAX_WAY
from invoicebot.store.db import Pool

pytestmark = pytest.mark.asyncio(loop_scope="session")

NOW = datetime(2026, 12, 29, tzinfo=UTC)
STALE = 999_999


def _texts(catalog: Catalog) -> Mapping[str, str]:
    return {**KERNEL.entries, **catalog.entries}


async def _way(
    pool: Pool, give: WayBackFn, catalog: Catalog, module: str, step: str, state: dict[str, Any]
) -> WayBack:
    async with pool.connection() as conn:
        way = await give(conn, Focus(module, step, state, NOW), _texts(catalog))
    assert way is not None
    return way


def _within_limits(way: WayBack) -> None:
    """R-K47: at most three buttons, each title short enough for every channel."""
    assert len(way.buttons) <= 3
    assert all(len(b.title) <= BUTTONS_LABEL_MAX_CHARS for b in way.buttons)


@pytest_asyncio.fixture(autouse=True, loop_scope="session")
async def clean(db_pool: Pool) -> AsyncIterator[None]:
    """Give each test no refunds and no partner data."""
    async with db_pool.connection() as conn:
        await conn.execute("TRUNCATE tax_refunds, sales_quotes CASCADE")
    yield
    async with db_pool.connection() as conn:
        await conn.execute("TRUNCATE tax_refunds CASCADE")


# --- tax -----------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("step", "state", "press"),
    [
        ("tax_file", {"year": 2026, "month": 9, "kind": "guide"}, "imp_filekind_202609_guide"),
        ("tax_file", {"year": 2026, "month": 9, "kind": "proof"}, "imp_filekind_202609_proof"),
        ("tax_amount", {"year": 2026, "month": 9}, "imp_amount_202609"),
        ("tax_refund", {"year": 2026, "month": 9}, "imp_newrefundmonth_202609"),
    ],
)
async def test_a_tax_step_names_the_month_and_gives_the_press_that_asks_again(
    db_pool: Pool, step: str, state: dict[str, Any], press: str
) -> None:
    """E-D880: the month is named, one button asks the step's question again, in the module's own table."""
    way = await _way(db_pool, TAX_WAY, TAX, "tax", step, state)
    assert way.place.endswith(": setiembre 2026")
    assert [b.id for b in way.buttons] == [press]
    assert way.buttons[0].title == "Retomar Setiembre"
    assert way.back == "escribe /impuestos"
    assert press.removeprefix("imp_").split("_")[0] in TAX_TABLE.screens
    _within_limits(way)


async def test_a_refund_file_step_gives_the_refund_press(db_pool: Pool) -> None:
    """E-D880: a file for a refund asks again through ``refundattach`` with the refund's id."""
    async with db_pool.connection() as conn:
        refund_id = await tax_records.add_refund(conn, 2026, 9, Decimal("100"), date(2026, 12, 1))
    assert refund_id is not None
    state = {"year": 2026, "month": 9, "kind": "refund", "refund_id": refund_id}
    way = await _way(db_pool, TAX_WAY, TAX, "tax", "tax_file", state)
    assert [b.id for b in way.buttons] == [f"imp_refundattach_{refund_id}"]


@pytest.mark.parametrize(
    ("step", "state"),
    [
        ("tax_file", {}),
        ("tax_file", {"year": 2026, "month": 13, "kind": "guide"}),
        ("tax_file", {"year": 2026, "month": 9, "kind": "other"}),
        ("tax_file", {"year": 2026, "month": 9, "kind": "refund", "refund_id": STALE}),
        ("tax_file", {"year": 2026, "month": 9, "kind": "refund"}),
        ("tax_amount", {"year": "x", "month": 9}),
        ("tax_refund", {"year": True, "month": 9}),
    ],
)
async def test_a_tax_step_without_a_record_keeps_the_table(
    db_pool: Pool, step: str, state: dict[str, Any]
) -> None:
    """E-D880: no month, a forged one or a refund that is gone gives the table's place and no button."""
    way = await _way(db_pool, TAX_WAY, TAX, "tax", step, state)
    assert way.buttons == ()
    assert way.place in {TAX.entries[n] for n in ("IM-521", "IM-522", "IM-523")}


# --- partner -------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("step", "press"),
    [
        ("partner_build_line", "open"),
        ("partner_markup_line", "perline"),
        ("partner_markup_total", "ontotal"),
    ],
)
async def test_a_partner_step_names_the_quotation_and_gives_the_press_that_asks_again(
    db_pool: Pool, step: str, press: str
) -> None:
    """E-D880: the quotation is named and one button (PD-131) reopens it at the step."""
    quote_id = await add_quote(db_pool, "COT-2027-901")
    way = await _way(db_pool, PARTNER_WAY, PARTNER, "partner", step, {"quote_id": quote_id})
    assert way.place.endswith(", en la cotización COT-2027-901")
    assert [(b.id, b.title) for b in way.buttons] == [(f"pd_{press}_{quote_id}", "Abrir COT-2027-901")]
    assert press in PARTNER_TABLE.screens
    _within_limits(way)


@pytest.mark.parametrize("state", [{}, {"quote_id": STALE}, {"quote_id": "x"}, {"operation_id": 3}])
async def test_a_partner_step_without_a_quotation_keeps_the_table(
    db_pool: Pool, state: dict[str, Any]
) -> None:
    """E-D880: no quotation, a gone one or only an operation gives the table's place and no button."""
    way = await _way(db_pool, PARTNER_WAY, PARTNER, "partner", "partner_markup_total", state)
    assert (way.place, way.buttons) == ("Colaborador, esperando el ajuste del total", ())


# --- partner steps of the owner, which admin hosts ------------------------------------------------


@pytest.mark.parametrize(
    ("step", "press"), [("partner_owner_note", "return"), ("partner_owner_rate", "typerate")]
)
async def test_an_owner_quotation_step_names_the_quotation(db_pool: Pool, step: str, press: str) -> None:
    """E-D880: the owner's step keeps the version; the quotation is named and the owner's press asks again."""
    quote_id = await add_quote(db_pool, "COT-2027-902")
    async with db_pool.connection() as conn:
        row = await (
            await conn.execute("SELECT id FROM sales_versions WHERE quote_id = %s", (quote_id,))
        ).fetchone()
    assert row is not None
    way = await _way(db_pool, ADMIN_WAY, ADMIN, "admin", step, {"version_id": row[0]})
    assert way.place == "Administración, en la cotización COT-2027-902"
    assert [b.id for b in way.buttons] == [f"ad_pco_{press}_{row[0]}"]


@pytest.mark.parametrize(
    ("step", "press"),
    [
        ("partner_owner_rename", "rename"),
        ("partner_owner_add_email", "addemail"),
        ("partner_owner_search", "company"),
    ],
)
async def test_an_owner_company_step_names_the_company(db_pool: Pool, step: str, press: str) -> None:
    """E-D880: the owner's company step names the company and the owner's press asks again."""
    async with db_pool.connection() as conn:
        company_id = await store.create_company(conn, "Hosteleria Ejemplo SL")
    way = await _way(db_pool, ADMIN_WAY, ADMIN, "admin", step, {"company_id": company_id})
    assert way.place == "Administración, en Hosteleria Ejemplo SL"
    assert [(b.id, b.title) for b in way.buttons] == [
        (f"ad_pco_{press}_{company_id}", "Abrir Hosteleria Ejem"[:20])
    ]
    _within_limits(way)


@pytest.mark.parametrize(
    ("step", "state"),
    [
        ("partner_owner_note", {"version_id": STALE}),
        ("partner_owner_rate", {}),
        ("partner_owner_rename", {"company_id": STALE}),
        ("partner_owner_new_name", {}),
    ],
)
async def test_an_owner_partner_step_without_a_record_keeps_the_table(
    db_pool: Pool, step: str, state: dict[str, Any]
) -> None:
    """E-D880: a gone record, or the step that names a new company, gives admin's place and no button."""
    way = await _way(db_pool, ADMIN_WAY, ADMIN, "admin", step, state)
    assert (way.place, way.buttons) == ("Administración", ())


# --- receipts ------------------------------------------------------------------------------------


@pytest.mark.parametrize(("step", "press"), [("reason", "askpaid"), ("reject", "card")])
async def test_a_receipts_step_names_the_document_and_gives_the_press_that_asks_again(
    db_pool: Pool, tmp_path: Path, step: str, press: str
) -> None:
    """E-D880: the claim's document is named, one button asks the step's question again."""
    world = _World(db_pool, tmp_path, sender=DB_CHATTER)
    _person, claim_id = await _sender_and_claim(world)
    async with db_pool.connection() as conn:
        claim = await claims.get(conn, claim_id)
    assert claim is not None
    way = await _way(db_pool, RECEIPTS_WAY, RECEIPTS, "receipts", step, {"claim": claim_id})
    assert way.place.endswith(f", de {document_of(claim)}")
    assert [(b.id, b.title) for b in way.buttons] == [(f"rc_{press}_{claim_id}", "Seguir con el recibo")]
    assert press in RECEIPTS_TABLE.screens
    _within_limits(way)


@pytest.mark.parametrize("state", [{}, {"claim": STALE}, {"claim": "x"}])
async def test_a_receipts_step_without_a_claim_keeps_the_table(db_pool: Pool, state: dict[str, Any]) -> None:
    """E-D880: no claim, or one that is gone, gives the table's place and no button."""
    way = await _way(db_pool, RECEIPTS_WAY, RECEIPTS, "receipts", "reason", state)
    assert (way.place, way.buttons) == ("Reembolsos, esperando para qué fue el gasto", ())


# --- admin ---------------------------------------------------------------------------------------


async def _person(pool: Pool, profile: str, name: str) -> None:
    async with pool.connection() as conn:
        await conn.execute("DELETE FROM k_people WHERE profile_id = %s", (profile,))
        await conn.execute(
            "INSERT INTO k_people (profile_id, display_name, source) VALUES (%s, %s, 'db')", (profile, name)
        )


@pytest.mark.parametrize(
    ("step", "place", "prefix"),
    [
        ("rm_confirm", "Administración, esperando tu confirmación para quitar a Luis", ASK_PREFIX),
        ("mail_ask", "Administración, esperando el correo de Luis", EMAIL_PREFIX),
    ],
)
async def test_an_admin_person_step_names_the_person(
    db_pool: Pool, step: str, place: str, prefix: str
) -> None:
    """E-D880: the person is named and the button is the press that opened the question."""
    await _person(db_pool, "p-way-luis", "Luis")
    way = await _way(db_pool, ADMIN_WAY, ADMIN, "admin", step, {"person": "p-way-luis"})
    assert way.place == place
    assert [(b.id, b.title) for b in way.buttons] == [(f"{prefix}{tag_of('p-way-luis')}", "Seguir con Luis")]
    _within_limits(way)


@pytest.mark.parametrize("state", [{}, {"person": "p-way-gone"}])
@pytest.mark.parametrize("step", ["rm_confirm", "mail_ask"])
async def test_an_admin_person_step_without_a_person_keeps_the_table(
    db_pool: Pool, step: str, state: dict[str, Any]
) -> None:
    """E-D880: no person, or one who is gone, gives the table's place and no button."""
    way = await _way(db_pool, ADMIN_WAY, ADMIN, "admin", step, state)
    assert way.buttons == ()
    assert way.place == ADMIN.entries["AD-898" if step == "rm_confirm" else "AD-899"]


async def test_other_admin_steps_keep_the_table(db_pool: Pool) -> None:
    """E-D880: a step with no record keeps its place and has no button."""
    way = await _way(db_pool, ADMIN_WAY, ADMIN, "admin", "set_ask", {})
    assert (way.place, way.buttons) == ("Administración, en los ajustes", ())
