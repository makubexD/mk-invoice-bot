"""A supplier's contacts and branches, on both channels, against real Postgres (R-C9)."""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
from psycopg import AsyncConnection
from psycopg_pool import AsyncConnectionPool

from integration.catalog_chat import (  # noqa: F401  clean_catalog_chat is autouse once imported
    CHANNELS,
    OWNER,
    CatalogChat,
    Channel,
    Replies,
    clean_catalog_chat,
)
from integration.catalog_db import COMPANY_RUC, SEEDED_GROUPS, catalog_fake_sunat
from invoicebot.kernel.wiring import ModuleDeps
from invoicebot.modules import AVAILABLE
from invoicebot.modules.catalog import api, parties
from invoicebot.sunat.fake import FakeSunat
from invoicebot.sunat.port import Establishment, SunatUnavailable, Taxpayer

pytestmark = pytest.mark.asyncio(loop_scope="session")

type Pool = AsyncConnectionPool[AsyncConnection[Any]]

FACTORIES = {**AVAILABLE, "catalog": api.build}
NOW = datetime(2026, 12, 1, 15, 0, tzinfo=UTC)


@pytest.fixture
def sunat() -> FakeSunat:
    return catalog_fake_sunat()


@pytest.fixture
def chat(db_pool: Pool, tmp_path: Path, channel: Channel, sunat: FakeSunat) -> CatalogChat:
    deps = ModuleDeps(sunat=sunat, company_ruc=COMPANY_RUC)
    return CatalogChat(db_pool, tmp_path, channel, factories=FACTORIES, deps=deps, sender=OWNER)


async def _supplier(pool: Pool) -> int:
    async with pool.connection() as conn:
        group = next(g for g in await parties.groups(conn) if g.name == SEEDED_GROUPS[1])
        category = await parties.add_category(conn, group.id, "Bebidas", actor=OWNER, now=NOW)
        new = parties.NewSupplier(
            ruc="20000000010",
            short_name="Bebidas Ejemplo",
            legal_name="BEBIDAS EJEMPLO S.A.C.",
            estado="ACTIVO",
            condicion="HABIDO",
            address=None,
            verification="verified",
            checked_at=NOW,
            category_ids=[category.id],
        )
        return (await parties.add_supplier(conn, new, actor=OWNER, now=NOW)).id


async def _contacts(pool: Pool, party_id: int) -> list[tuple[str, str | None, str | None, str | None]]:
    async with pool.connection() as conn:
        found = await parties.contacts(conn, party_id)
    return [(c.name, c.role, c.email, c.phone) for c in found]


async def _branches(pool: Pool, party_id: int) -> list[parties.Branch]:
    async with pool.connection() as conn:
        return await parties.branches(conn, party_id)


async def _audit_rows(pool: Pool, action: str) -> int:
    async with pool.connection() as conn:
        cur = await conn.execute("SELECT count(*) FROM k_audit WHERE action = %s", (action,))
        row = await cur.fetchone()
        assert row is not None
        count: int = row[0]
        return count


def _rules(replies: Replies) -> list[str | None]:
    return [sent.rule_id for sent in replies]


@pytest.mark.parametrize("channel", CHANNELS)
async def test_contact_with_email_and_phone_is_saved(chat: CatalogChat, db_pool: Pool) -> None:
    """R-C9: a contact is saved with the email and the phone sent one per line."""
    party_id = await _supplier(db_pool)
    [listed] = await chat.press(f"cat_contacts_{party_id}")
    await chat.press(f"cat_newcontact_{party_id}")
    await chat.send("Jorge")
    await chat.press("cat_conrole_despacho")

    refused = await chat.send("hola")
    saved = await chat.send("jorge@bebidas-ejemplo.example\n999 000 002")

    assert "Aún no hay contactos." in listed.text
    assert [b.title for b in listed.buttons] == ["Agregar contacto", "Volver"]
    assert _rules(refused) == ["CA-135"]
    assert _rules(saved) == ["CA-136", "CA-130"]
    assert "Contacto Jorge (despacho) guardado." in saved[0].text
    assert "Jorge (despacho) · jorge@bebidas-ejemplo.example · 999000002" in saved[1].text
    assert await _contacts(db_pool, party_id) == [
        ("Jorge", "Despacho", "jorge@bebidas-ejemplo.example", "999000002")
    ]
    assert await _audit_rows(db_pool, "contact_added") == 1


@pytest.mark.parametrize("channel", CHANNELS)
async def test_contact_with_typed_role_and_no_reach(chat: CatalogChat, db_pool: Pool) -> None:
    """R-C9: "Otro" takes a typed role, and "no" leaves the contact without email or phone."""
    party_id = await _supplier(db_pool)
    await chat.press(f"cat_newcontact_{party_id}")
    await chat.send("Eva")
    await chat.press("cat_conrole_otro")
    await chat.send("Gerente")

    await chat.send("no")

    assert await _contacts(db_pool, party_id) == [("Eva", "Gerente", None, None)]


async def _to_services(chat: CatalogChat, party_id: int) -> Replies:
    await chat.press(f"cat_newbranch_{party_id}")
    await chat.send("Norte")
    return await chat.send("Av. Norte 1, Lima")


@pytest.mark.parametrize("channel", CHANNELS)
async def test_branch_takes_one_of_the_company_anexos(chat: CatalogChat, db_pool: Pool) -> None:
    """R-C9: the branch's anexo is picked from the company's own establishments."""
    party_id = await _supplier(db_pool)
    [services] = await _to_services(chat, party_id)
    [marked] = await chat.press("cat_brsvc_toggle_1")

    [asked] = await chat.press("cat_brsvc_done")
    saved = await chat.press("cat_branexo_0003")
    [card] = await chat.press(f"cat_supplier_{party_id}")

    assert len(services.buttons) == 4
    assert marked.buttons[1].title == "✓ Paletizado"
    assert asked.rule_id == "CA-141"
    assert "0001 · AV. EMPRESA 1, LIMA\n0003 · AV. NORTE 300, LIMA" in asked.text
    assert [b.id for b in asked.buttons] == ["cat_branexo_0001", "cat_branexo_0003", "cat_branexo_none"]
    assert _rules(saved) == ["CA-143", "CA-137"]
    assert "Norte (anexo 0003) · Paletizado" in saved[1].text
    [branch] = await _branches(db_pool, party_id)
    assert (branch.anexo_code, branch.address, branch.services) == (
        "0003",
        "Av. Norte 1, Lima",
        ("Paletizado",),
    )
    assert "Sedes: Norte (anexo 0003)" in card.text


@pytest.mark.parametrize("channel", CHANNELS)
async def test_branch_can_be_saved_without_an_anexo(chat: CatalogChat, db_pool: Pool) -> None:
    """R-C9: "Sin anexo aún" saves the branch without one, and no service is allowed."""
    party_id = await _supplier(db_pool)
    await _to_services(chat, party_id)
    await chat.press("cat_brsvc_done")

    await chat.press("cat_branexo_none")

    [branch] = await _branches(db_pool, party_id)
    assert (branch.anexo_code, branch.services) == (None, ())


@pytest.mark.parametrize("channel", CHANNELS)
async def test_branch_is_saved_when_sunat_is_down(chat: CatalogChat, db_pool: Pool, sunat: FakeSunat) -> None:
    """R-C9: when SUNAT does not answer, the branch is saved without an anexo and no question."""
    party_id = await _supplier(db_pool)
    sunat.fail(COMPANY_RUC, SunatUnavailable(None))
    await _to_services(chat, party_id)

    saved = await chat.press("cat_brsvc_done")

    assert _rules(saved) == ["CA-142", "CA-143", "CA-137"]
    [branch] = await _branches(db_pool, party_id)
    assert branch.anexo_code is None


@pytest.mark.parametrize("channel", CHANNELS)
async def test_an_anexo_code_that_is_not_digits_is_left_out(
    db_pool: Pool, tmp_path: Path, channel: Channel
) -> None:
    """R-C9: an establishment whose code can't go into a button is skipped, not an error."""
    codes = ("A-1", "0002")
    places = tuple(Establishment(code, "sucursal", f"AV. {code}", None) for code in codes)
    company = Taxpayer(COMPANY_RUC, "EMPRESA EJEMPLO", "ACTIVO", "HABIDO", "AV. 1", places, "fake", NOW)
    deps = ModuleDeps(sunat=FakeSunat({COMPANY_RUC: company}, {}), company_ruc=COMPANY_RUC)
    chat = CatalogChat(db_pool, tmp_path, channel, factories=FACTORIES, deps=deps, sender=OWNER)
    await _to_services(chat, await _supplier(db_pool))

    [asked] = await chat.press("cat_brsvc_done")

    assert [b.id for b in asked.buttons] == ["cat_branexo_0002", "cat_branexo_none"]
