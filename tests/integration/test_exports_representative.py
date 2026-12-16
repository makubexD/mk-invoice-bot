"""The customer's representative: asked, may only confirm, and only their customer's (R-E5)."""

from __future__ import annotations

from pathlib import Path

import pytest

from integration.catalog_chat import (
    DB_CHATTER,
    OWNER,
    CatalogChat,
    clean_catalog_chat,  # noqa: F401  autouse once imported
)
from integration.exports_chat import (
    accepted_quote,
    add_person,
    clean_exports,  # noqa: F401  autouse once imported
    exports_chat,
    run_gate,
    sent,
)
from integration.purchases_chat import clean_purchases  # noqa: F401  autouse once imported
from invoicebot.kernel import readers, store
from invoicebot.modules.exports import gate, records
from invoicebot.store.db import Pool

pytestmark = pytest.mark.asyncio(loop_scope="session")


async def _link(pool: Pool, quote_id: int, profile_id: str, *, asked: bool = True) -> None:
    """Link the person to the quotation's customer, with its question already ``asked``."""
    async with pool.connection() as conn:
        await conn.execute(
            "INSERT INTO exports_representatives (customer_id, profile_id) "
            "SELECT customer_id, %s FROM sales_quotes WHERE id = %s",
            (profile_id, quote_id),
        )
        if asked:
            await records.ask_again(conn, quote_id)


async def _representative(pool: Pool, tmp_path: Path) -> tuple[CatalogChat, str]:
    """A chat of someone whose one area is ``contenedor``."""
    chat = exports_chat(pool, tmp_path, "telegram", sender=DB_CHATTER)
    profile_id = await chat.ready()
    async with pool.connection() as conn:
        await conn.execute("DELETE FROM k_grants WHERE profile_id = %s", (profile_id,))
        await store.grant(conn, profile_id, "contenedor", OWNER, await store.db_now(conn))
    return chat, profile_id


async def _operations(pool: Pool) -> list[records.Operation]:
    async with pool.connection() as conn:
        return await records.open_operations(conn)


async def test_who_confirms_offers_only_added_people_with_the_area(db_pool: Pool, tmp_path: Path) -> None:
    """R-E5: never the owner, a config admin or someone without the area."""
    quote_id = await accepted_quote(db_pool, "COT-2027-001")
    rosa = await add_person(db_pool, "Rosa")
    await add_person(db_pool, "Pedro", area="ventas")
    chat = exports_chat(db_pool, tmp_path, "telegram")

    replies = await chat.press(f"emb_who_{quote_id}")

    [question] = [r for r in replies if r.rule_id == "EM-006"]
    assert "Cliente COT-2027-001" in question.text
    assert [(b.id, b.title) for b in question.buttons] == [(f"emb_pick_{quote_id}_{rosa}", "Rosa")]


async def test_picking_a_person_links_and_asks_them(db_pool: Pool, tmp_path: Path) -> None:
    """R-E5: EM-003 holds the version, cases and total, and no cost or margin."""
    quote_id = await accepted_quote(db_pool, "COT-2027-001")
    rosa = await add_person(db_pool, "Rosa", whatsapp="51900000050")
    chat = exports_chat(db_pool, tmp_path, "telegram")

    await chat.press(f"emb_pick_{quote_id}_{rosa}")

    [question] = await sent(db_pool, "EM-003")
    assert (question.recipient, question.channel) == (rosa, "whatsapp")
    assert question.text.split("\n")[1:] == [
        "Proforma v1 aceptada: 1 cajas, USD 1,000.00.",
        "¿Confirmas el contenedor?",
    ]
    assert [b.title for b in question.buttons] == ["Confirmar", "Aún no"]


async def test_the_gate_asks_the_representative_too(db_pool: Pool, tmp_path: Path) -> None:
    """R-E4: the admin gets EM-002 and the representative EM-003; neither once the area is gone."""
    first = await accepted_quote(db_pool, "COT-2027-001")
    rosa = await add_person(db_pool, "Rosa")
    await _link(db_pool, first, rosa, asked=False)
    chat = exports_chat(db_pool, tmp_path, "telegram")
    await chat.send("/embarques")

    await run_gate(chat, db_pool)

    [admin] = await sent(db_pool, "EM-002")
    assert [b.title for b in admin.buttons] == ["Confirmar", "Aún no", "Quién confirma"]
    assert [m.recipient for m in await sent(db_pool, "EM-003")] == [rosa]


async def test_a_representative_confirms_their_customers_container(db_pool: Pool, tmp_path: Path) -> None:
    """R-E5, R-E6: they get EM-007, the admin EM-008 with their name."""
    quote_id = await accepted_quote(db_pool, "COT-2027-001")
    chat, profile_id = await _representative(db_pool, tmp_path)
    await _link(db_pool, quote_id, profile_id)

    replies = await chat.press(f"emb_ok_{quote_id}")
    again = await chat.press(f"emb_ok_{quote_id}")

    assert replies.texts_with("EM-007")
    [told] = await sent(db_pool, "EM-008")
    assert told.recipient == OWNER
    assert "Ana confirmó" in told.text
    assert again.texts_with("EM-004")
    assert [o.quote_id for o in await _operations(db_pool)] == [quote_id]


async def test_the_admins_confirmation_thanks_the_representative(db_pool: Pool, tmp_path: Path) -> None:
    """R-E6: EM-007 goes to the representative whoever confirmed."""
    quote_id = await accepted_quote(db_pool, "COT-2027-001")
    rosa = await add_person(db_pool, "Rosa")
    await _link(db_pool, quote_id, rosa)
    chat = exports_chat(db_pool, tmp_path, "telegram")

    await chat.press(f"emb_ok_{quote_id}")

    assert [m.recipient for m in await sent(db_pool, "EM-007")] == [rosa]


@pytest.mark.parametrize("button", ["emb_ok", "emb_later", "emb_who"])
async def test_a_representative_reaches_no_other_customer(db_pool: Pool, tmp_path: Path, button: str) -> None:
    """R-E5: a forged button id for another customer's quotation is refused."""
    own = await accepted_quote(db_pool, "COT-2027-001")
    other = await accepted_quote(db_pool, "COT-2027-002")
    chat, profile_id = await _representative(db_pool, tmp_path)
    await _link(db_pool, own, profile_id)

    replies = await chat.press(f"{button}_{other}")

    assert [r.rule_id for r in replies] == ["K-006"]
    assert await _operations(db_pool) == []


async def test_removing_the_area_stops_the_press(db_pool: Pool, tmp_path: Path) -> None:
    """R-E5: the link alone opens nothing."""
    quote_id = await accepted_quote(db_pool, "COT-2027-001")
    chat, profile_id = await _representative(db_pool, tmp_path)
    await _link(db_pool, quote_id, profile_id)
    async with db_pool.connection() as conn:
        await conn.execute("DELETE FROM k_grants WHERE profile_id = %s", (profile_id,))

    await chat.press(f"emb_ok_{quote_id}")

    assert await _operations(db_pool) == []


@pytest.mark.parametrize(("area", "may"), [("contenedor", True), (None, False)])
async def test_the_question_is_sent_only_while_they_hold_the_area(
    db_pool: Pool, tmp_path: Path, area: str | None, may: bool
) -> None:
    """R-E5, R-Q8: a held EM-003 goes out at the next message only to a holder of the area."""
    rosa = await add_person(db_pool, "Rosa", area=area, whatsapp="51900000050")
    chat = exports_chat(db_pool, tmp_path, "telegram")
    await chat.send("/embarques")
    exports = chat._intake.front_door.registry.by_name("exports")  # type: ignore[union-attr]  # opened above
    assert exports is not None
    assert exports.guest == gate.GUEST

    async with db_pool.connection() as conn:
        reader = await readers.reader(conn, rosa, "sender", [exports])

    assert reader.may_read("EM-003", ["emb_ok_1"]) is may
    assert not reader.may_read("EM-008", [])


async def test_an_old_confirm_button_does_nothing_after_a_cancel(db_pool: Pool, tmp_path: Path) -> None:
    """R-E5, R-E8: only the admin asking again opens the question for the representative."""
    quote_id = await accepted_quote(db_pool, "COT-2027-001")
    chat, profile_id = await _representative(db_pool, tmp_path)
    await _link(db_pool, quote_id, profile_id)
    await chat.press(f"emb_ok_{quote_id}")
    admin = exports_chat(db_pool, tmp_path, "telegram")
    async with db_pool.connection() as conn:
        [operation] = await records.open_operations(conn)
    await admin.press(f"emb_drop_{operation.id}")
    assert await _operations(db_pool) == []

    await chat.press(f"emb_ok_{quote_id}")
    assert await _operations(db_pool) == []

    await admin.press(f"emb_pick_{quote_id}_{profile_id}")
    await chat.press(f"emb_ok_{quote_id}")
    assert [o.quote_id for o in await _operations(db_pool)] == [quote_id]


async def test_a_representative_cannot_answer_what_was_never_asked(db_pool: Pool, tmp_path: Path) -> None:
    """R-E4, R-E5: a linked person's forged press on an unasked quotation is refused."""
    quote_id = await accepted_quote(db_pool, "COT-2027-001")
    chat, profile_id = await _representative(db_pool, tmp_path)
    await _link(db_pool, quote_id, profile_id, asked=False)

    await chat.press(f"emb_ok_{quote_id}")

    assert await _operations(db_pool) == []


async def test_a_press_with_a_longer_argument_is_not_read_by_its_last_part(
    db_pool: Pool, tmp_path: Path
) -> None:
    """R-E5: the guest check reads the argument as the screen does, so ``emb_ok_<other>_<theirs>`` is refused."""
    quote_id = await accepted_quote(db_pool, "COT-2027-001")
    chat, profile_id = await _representative(db_pool, tmp_path)
    await _link(db_pool, quote_id, profile_id)

    replies = await chat.press(f"emb_ok_{quote_id + 1}_{quote_id}")

    assert not replies.texts_with("EM-007")
    assert await _operations(db_pool) == []
