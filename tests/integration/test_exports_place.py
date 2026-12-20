"""Where a container is loaded (R-E6), against real Postgres."""

from __future__ import annotations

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
from integration.exports_chat import (
    accepted_quote,
    add_branch,
    add_supplier,
    clean_exports,  # noqa: F401  autouse once imported
    exports_chat,
    sent,
)
from integration.purchases_chat import clean_purchases  # noqa: F401  autouse once imported
from invoicebot.kernel import store
from invoicebot.modules.exports import records
from invoicebot.store.db import Pool

pytestmark = pytest.mark.asyncio(loop_scope="session")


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
    supplier = await add_supplier(db_pool, "Rosa", "Luis")
    branch = await add_branch(db_pool, supplier, "Patio")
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
    assert [title for _, title in rows] == ["Rosa", "Luis", "Volver"]
    await chat.press(rows[1][0])
    operation = await _operation(db_pool)
    assert (operation.load_mode, operation.branch_id) == ("branch", branch)
    assert operation.contact_id == int(rows[1][0].rsplit("_", 1)[1])


@pytest.mark.parametrize("anexo", [None, "0009"])
async def test_a_branch_that_cannot_start_a_guide_asks_first(
    db_pool: Pool, tmp_path: Path, anexo: str | None
) -> None:
    """R-E6: no code, or one that is not the company's, gets EM-009; "La registraré" keeps it."""
    supplier = await add_supplier(db_pool, "Rosa")
    branch = await add_branch(db_pool, supplier, "Patio", anexo)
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
    supplier = await add_supplier(db_pool, "Rosa")
    await add_branch(db_pool, supplier, "Patio")
    chat = await _chat(db_pool, tmp_path)
    await _confirm(chat, db_pool)

    replies = await chat.press(f"emb_port_{(await _operation(db_pool)).id}")

    assert replies.texts_with("EM-010") == []
    operation = await _operation(db_pool)
    assert (operation.load_mode, operation.branch_id, operation.contact_id) == ("port", None, None)


async def test_many_branches_page_with_the_last_used_first(db_pool: Pool, tmp_path: Path) -> None:
    """R-K45, R-E6, P1: at most 10 rows, "Ver más" reaches the rest, "Volver" goes back, last used leads."""
    supplier = await add_supplier(db_pool)
    ids = [await add_branch(db_pool, supplier, f"Patio {n:02}") for n in range(12)]
    chat = await _chat(db_pool, tmp_path, "whatsapp")
    first = _buttons(await _confirm(chat, db_pool), "EM-008")
    op = (await _operation(db_pool)).id
    assert len(first) == 10
    assert [title for _, title in first[-2:]] == ["Ver más", "Va al puerto"]
    rest = _buttons(await chat.press(first[-2][0]), "EM-008")
    assert len(rest) <= 10
    assert [title for _, title in rest] == [
        "Patio 08",
        "Patio 09",
        "Patio 10",
        "Patio 11",
        "Volver",
        "Va al puerto",
    ]
    back = _buttons(await chat.press(rest[-2][0]), "EM-008")
    assert [title for _, title in back[:7]] == [title for _, title in first[:7]]
    assert [title for _, title in back[-3:]] == ["Ver más", "Va al puerto", "Volver"]
    await chat.press(f"emb_at_{op}_{ids[11]}")

    second = _buttons(await _confirm(chat, db_pool, "COT-2027-002"), "EM-008")

    assert [title for _, title in second[:2]] == ["Patio 11", "Patio 00"]


async def test_places_pages_never_pass_ten_rows_and_volver_returns_to_the_first(
    db_pool: Pool, tmp_path: Path
) -> None:
    """R-K45: EM-008 later pages show "Volver" to offset 0 and keep at most 10 rows with "Ver más"."""
    supplier = await add_supplier(db_pool)
    for n in range(20):
        await add_branch(db_pool, supplier, f"Patio {n:02}")
    chat = await _chat(db_pool, tmp_path, "whatsapp")
    first = _buttons(await _confirm(chat, db_pool), "EM-008")

    assert len(first) <= 10
    assert [title for _, title in first[-2:]] == ["Ver más", "Va al puerto"]
    second = _buttons(await chat.press(first[-2][0]), "EM-008")
    assert len(second) <= 10
    assert [title for _, title in second[:6]] == [f"Patio {n:02}" for n in range(8, 14)]
    assert [title for _, title in second[-3:]] == ["Ver más", "Volver", "Va al puerto"]
    third = _buttons(await chat.press(second[-3][0]), "EM-008")
    assert len(third) <= 10
    assert [title for _, title in third[:5]] == [f"Patio {n:02}" for n in range(15, 20)]
    assert [title for _, title in third[-2:]] == ["Volver", "Va al puerto"]

    back = _buttons(await chat.press(second[-2][0]), "EM-008")

    assert [title for _, title in back[:7]] == [title for _, title in first[:7]]
    assert [title for _, title in back[-3:]] == ["Ver más", "Va al puerto", "Volver"]


async def test_the_open_list_pages_carry_volver_to_the_first(db_pool: Pool, tmp_path: Path) -> None:
    """R-K45: EM-001 later pages show "Volver" to offset 0 and no page holds over 10 rows."""
    for n in range(20):
        await accepted_quote(db_pool, f"COT-2027-{n:03}")
    chat = await _chat(db_pool, tmp_path, "whatsapp")
    first = _buttons(await chat.send("/embarques"), "EM-001")

    assert len(first) <= 10
    assert [title for _, title in first[-1:]] == ["Ver más"]
    second = _buttons(await chat.press(first[-1][0]), "EM-001")
    assert len(second) <= 10
    assert [title for _, title in second[-2:]] == ["Ver más", "Volver"]
    third = _buttons(await chat.press(second[-2][0]), "EM-001")
    assert len(third) <= 10
    assert [title for _, title in third[-1:]] == ["Volver"]

    back = _buttons(await chat.press(second[-1][0]), "EM-001")

    assert [title for _, title in back] == [title for _, title in first]


async def test_the_closed_list_pages_carry_volver_to_the_first(db_pool: Pool, tmp_path: Path) -> None:
    """R-K45: EM-107 later pages show "Volver" to offset 0 and no page holds over 10 rows."""
    for n in range(20):
        quote_id = await accepted_quote(db_pool, f"COT-2027-{n:03}")
        async with db_pool.connection() as conn:
            await conn.execute("UPDATE sales_quotes SET agreed_version = 1 WHERE id = %s", (quote_id,))
            await conn.execute(
                "INSERT INTO exports_operations (quote_id, number, customer_id, state, confirmed_by) "
                "SELECT id, number, customer_id, 'closed', 'tester' FROM sales_quotes WHERE id = %s",
                (quote_id,),
            )
    chat = await _chat(db_pool, tmp_path, "whatsapp")
    home = _buttons(await chat.send("/embarques"), "EM-001")
    assert home == [("emb_closed_0", "Cerradas")]
    first = _buttons(await chat.press(home[0][0]), "EM-107")

    assert len(first) <= 10
    assert [title for _, title in first[-1:]] == ["Ver más"]
    second = _buttons(await chat.press(first[-1][0]), "EM-107")
    assert len(second) <= 10
    assert [title for _, title in second[-2:]] == ["Ver más", "Volver"]
    third = _buttons(await chat.press(second[-2][0]), "EM-107")
    assert len(third) <= 10
    assert [title for _, title in third[-1:]] == ["Volver"]

    back = _buttons(await chat.press(second[-1][0]), "EM-107")

    assert [title for _, title in back] == [title for _, title in first]


async def test_a_representatives_confirmation_asks_the_admin_where(db_pool: Pool, tmp_path: Path) -> None:
    """R-E6: whoever confirms, the admin gets the branches, and the representative cannot choose."""
    supplier = await add_supplier(db_pool, "Rosa")
    branch = await add_branch(db_pool, supplier, "Patio")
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
        await records.ask_again(conn, quote_id)

    await chat.press(f"emb_ok_{quote_id}")

    [question] = await sent(db_pool, "EM-008")
    assert [b.title for b in question.buttons] == ["Patio", "Va al puerto"]
    await chat.press(f"emb_at_{(await _operation(db_pool)).id}_{branch}")
    assert (await _operation(db_pool)).branch_id is None


async def test_places_screen_ends_in_volver_to_the_card(db_pool: Pool, tmp_path: Path) -> None:
    """R-K46: EM-008 from "places" ends in "Volver", which opens the operation's card."""
    supplier = await add_supplier(db_pool, "Rosa")
    await add_branch(db_pool, supplier, "Patio")
    chat = await _chat(db_pool, tmp_path)
    await _confirm(chat, db_pool)
    op = (await _operation(db_pool)).id

    places = _buttons(await chat.press(f"emb_places_{op}_0"), "EM-008")

    assert places[-1] == (f"emb_back_{op}", "Volver")
    card = await chat.press(places[-1][0])
    assert "COT-2027-001" in card.texts_with("EM-011")[0]


async def test_a_contact_question_ends_in_volver_to_the_places(db_pool: Pool, tmp_path: Path) -> None:
    """R-K46: EM-010 ends in "Volver", which shows EM-008 again."""
    supplier = await add_supplier(db_pool, "Rosa", "Luis")
    branch = await add_branch(db_pool, supplier, "Patio")
    chat = await _chat(db_pool, tmp_path)
    await _confirm(chat, db_pool)
    op = (await _operation(db_pool)).id

    contacts = _buttons(await chat.press(f"emb_at_{op}_{branch}"), "EM-010")

    assert contacts[-1] == (f"emb_places_{op}_0", "Volver")
    again = await chat.press(contacts[-1][0])
    assert (f"emb_at_{op}_{branch}", "Patio") in _buttons(again, "EM-008")


async def test_a_list_of_ten_places_fits_with_volver(db_pool: Pool, tmp_path: Path) -> None:
    """R-K46: EM-008 never goes over ten rows, even with its "Volver", and still pages the rest."""
    supplier = await add_supplier(db_pool)
    for n in range(10):
        await add_branch(db_pool, supplier, f"Patio {n:02}")
    chat = await _chat(db_pool, tmp_path, "whatsapp")
    await _confirm(chat, db_pool)
    op = (await _operation(db_pool)).id

    first = _buttons(await chat.press(f"emb_places_{op}_0"), "EM-008")

    assert len(first) == 10
    assert [title for _, title in first[:7]] == [f"Patio {n:02}" for n in range(7)]
    assert [title for _, title in first[-3:]] == ["Ver más", "Va al puerto", "Volver"]
    second = _buttons(await chat.press(first[-3][0]), "EM-008")
    assert len(second) <= 10
    assert [title for _, title in second[:3]] == ["Patio 07", "Patio 08", "Patio 09"]
    assert [title for _, title in second[-2:]] == ["Volver", "Va al puerto"]  # page 1 "Volver", no card one
