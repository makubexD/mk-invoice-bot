"""Where a container is loaded (R-E6), against real Postgres."""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path

import pytest

from integration.catalog_chat import (
    DB_CHATTER,
    OWNER,
    CatalogChat,
    Channel,
    Replies,
    clean_catalog_chat,  # noqa: F401  autouse once imported
)
from integration.catalog_db import SEEDED_GROUPS
from integration.exports_chat import (
    accepted_quote,
    clean_exports,  # noqa: F401  autouse once imported
    exports_chat,
    sent,
)
from integration.purchases_chat import clean_purchases  # noqa: F401  autouse once imported
from invoicebot.kernel import store
from invoicebot.modules.catalog import parties
from invoicebot.modules.exports import records
from invoicebot.store.db import Pool

pytestmark = pytest.mark.asyncio(loop_scope="session")

_NOW = datetime(2026, 12, 8, 15, 0, tzinfo=UTC)
_LOADS = "Carga de contenedor"


async def _supplier(pool: Pool, *contacts: str) -> int:
    async with pool.connection() as conn:
        cur = await conn.execute("SELECT id FROM catalog_groups WHERE name = %s", (SEEDED_GROUPS[0],))
        row = await cur.fetchone()
        assert row is not None
        category = await parties.add_category(conn, row[0], "Bebidas", actor="ana", now=_NOW)
        new = parties.NewSupplier(
            "20000000001", "Alfa", None, None, None, None, "unverified", None, [category.id]
        )
        supplier = (await parties.add_supplier(conn, new, actor="ana", now=_NOW)).id
        for name in contacts:
            await parties.add_contact(conn, supplier, parties.NewContact(name=name), actor="ana", now=_NOW)
    return supplier


async def _branch(pool: Pool, party_id: int, name: str, anexo: str | None = "0002") -> int:
    new = parties.NewBranch(name=name, address="Av. Ejemplo 1", services=(_LOADS,), anexo_code=anexo)
    async with pool.connection() as conn:
        return (await parties.add_branch(conn, party_id, new, actor="ana", now=_NOW)).id


async def _chat(pool: Pool, tmp_path: Path, channel: Channel = "telegram") -> CatalogChat:
    chat = exports_chat(pool, tmp_path, channel)
    chat.company_anexos = [("0002", "Av. Ejemplo 1")]
    await chat.send("/embarques")
    return chat


async def _confirm(chat: CatalogChat, pool: Pool, number: str = "COT-2027-001") -> Replies:
    return await chat.press(f"emb_ok_{await accepted_quote(pool, number)}")


async def _operation(pool: Pool) -> records.Operation:
    async with pool.connection() as conn:
        return (await records.open_operations(conn))[-1]


def _buttons(replies: Replies, text_id: str) -> list[tuple[str, str]]:
    [message] = [reply for reply in replies if reply.rule_id == text_id]
    return [(b.id, b.title) for b in message.buttons]


@pytest.mark.parametrize("channel", ["telegram", "whatsapp"])
async def test_a_branch_then_its_suppliers_contact(db_pool: Pool, tmp_path: Path, channel: Channel) -> None:
    """R-E6: the branch is saved, then the contact is asked among the supplier's."""
    supplier = await _supplier(db_pool, "Rosa", "Luis")
    branch = await _branch(db_pool, supplier, "Patio")
    chat = await _chat(db_pool, tmp_path, channel)
    asked = await _confirm(chat, db_pool)
    op = (await _operation(db_pool)).id
    assert _buttons(asked, "EM-008") == [
        (f"emb_at_{op}_{branch}", "Patio"),
        (f"emb_port_{op}", "Va al puerto"),
    ]

    contacts = await chat.press(f"emb_at_{op}_{branch}")

    assert "contacto de carga en Alfa" in contacts.texts_with("EM-010")[0]
    rows = _buttons(contacts, "EM-010")
    assert [title for _, title in rows] == ["Rosa", "Luis"]
    await chat.press(rows[1][0])
    operation = await _operation(db_pool)
    assert (operation.load_mode, operation.branch_id) == ("branch", branch)
    assert operation.contact_id == int(rows[1][0].rsplit("_", 1)[1])


@pytest.mark.parametrize("anexo", [None, "0009"])
async def test_a_branch_that_cannot_start_a_guide_asks_first(
    db_pool: Pool, tmp_path: Path, anexo: str | None
) -> None:
    """R-E6: no code, or one that is not the company's, gets EM-009; "La registraré" keeps it."""
    supplier = await _supplier(db_pool, "Rosa")
    branch = await _branch(db_pool, supplier, "Patio", anexo)
    chat = await _chat(db_pool, tmp_path)
    await _confirm(chat, db_pool)
    op = (await _operation(db_pool)).id

    warned = await chat.press(f"emb_at_{op}_{branch}")

    assert "Patio no figura como anexo" in warned.texts_with("EM-009")[0]
    assert _buttons(warned, "EM-009") == [
        (f"emb_places_{op}_0", "Elegir otra"),
        (f"emb_keep_{op}_{branch}", "La registraré"),
    ]
    assert (await _operation(db_pool)).branch_id is None
    again = await chat.press(f"emb_places_{op}_0")
    assert (f"emb_at_{op}_{branch}", "Patio") in _buttons(again, "EM-008")
    kept = await chat.press(f"emb_keep_{op}_{branch}")
    assert kept.texts_with("EM-010")
    assert (await _operation(db_pool)).branch_id == branch


async def test_going_to_the_port_asks_no_contact(db_pool: Pool, tmp_path: Path) -> None:
    """R-E6: the supplier takes the goods, so neither a branch nor a contact is kept."""
    supplier = await _supplier(db_pool, "Rosa")
    await _branch(db_pool, supplier, "Patio")
    chat = await _chat(db_pool, tmp_path)
    await _confirm(chat, db_pool)

    replies = await chat.press(f"emb_port_{(await _operation(db_pool)).id}")

    assert replies.texts_with("EM-010") == []
    operation = await _operation(db_pool)
    assert (operation.load_mode, operation.branch_id, operation.contact_id) == ("port", None, None)


async def test_many_branches_page_with_the_last_used_first(db_pool: Pool, tmp_path: Path) -> None:
    """R-E6, P1: at most 10 rows, "Ver más" reaches the rest, and the last used one leads."""
    supplier = await _supplier(db_pool)
    ids = [await _branch(db_pool, supplier, f"Patio {n:02}") for n in range(12)]
    chat = await _chat(db_pool, tmp_path, "whatsapp")
    first = _buttons(await _confirm(chat, db_pool), "EM-008")
    op = (await _operation(db_pool)).id
    assert len(first) == 10
    assert [title for _, title in first[-2:]] == ["Ver más", "Va al puerto"]
    rest = _buttons(await chat.press(first[-2][0]), "EM-008")
    assert [title for _, title in rest] == ["Patio 08", "Patio 09", "Patio 10", "Patio 11", "Va al puerto"]
    await chat.press(f"emb_at_{op}_{ids[11]}")

    second = _buttons(await _confirm(chat, db_pool, "COT-2027-002"), "EM-008")

    assert [title for _, title in second[:2]] == ["Patio 11", "Patio 00"]


async def test_a_representatives_confirmation_asks_the_admin_where(db_pool: Pool, tmp_path: Path) -> None:
    """R-E6: whoever confirms, the admin gets the branches, and the representative cannot choose."""
    supplier = await _supplier(db_pool, "Rosa")
    branch = await _branch(db_pool, supplier, "Patio")
    quote_id = await accepted_quote(db_pool, "COT-2027-001")
    chat = exports_chat(db_pool, tmp_path, "telegram", sender=DB_CHATTER)
    profile_id = await chat.ready()
    async with db_pool.connection() as conn:
        await conn.execute("DELETE FROM k_grants WHERE profile_id = %s", (profile_id,))
        await store.grant(conn, profile_id, "contenedor", OWNER, await store.db_now(conn))
        await conn.execute(
            "INSERT INTO exports_representatives (customer_id, profile_id) "
            "SELECT customer_id, %s FROM sales_quotes WHERE id = %s",
            (profile_id, quote_id),
        )

    await chat.press(f"emb_ok_{quote_id}")

    [question] = await sent(db_pool, "EM-008")
    assert [b.title for b in question.buttons] == ["Patio", "Va al puerto"]
    await chat.press(f"emb_at_{(await _operation(db_pool)).id}_{branch}")
    assert (await _operation(db_pool)).branch_id is None
