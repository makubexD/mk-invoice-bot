"""The request mail: what it says, that it leaves once and what becomes of it (R-Q55, R-Q56)."""

from __future__ import annotations

from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest

from integration.catalog_chat import (  # noqa: F401  clean_catalog_chat is autouse once imported
    CHANNELS,
    OWNER,
    SENDER,
    CatalogChat,
    Channel,
    clean_catalog_chat,
)
from integration.mail_rig import FakeMail
from integration.purchases_chat import (  # noqa: F401  clean_purchases is autouse once imported
    clean_purchases,
    mail_tick,
    purchases_chat,
)
from integration.sales_chat import sales_deps
from integration.test_catalog_api import NOW
from integration.test_purchases_supplier import _seed, _titles
from invoicebot.kernel.storage import StorageRefused, StorageUnavailable
from invoicebot.kernel.wiring import ModuleDeps
from invoicebot.modules.catalog import parties
from invoicebot.modules.purchases import mail_records, records
from invoicebot.modules.purchases.audit import By
from invoicebot.store.db import Pool

pytestmark = pytest.mark.asyncio(loop_scope="session")


async def asking(
    pool: Pool,
    tmp_path: Path,
    channel: Channel = "telegram",
    *,
    sender: str = OWNER,
    address: str | None = "ventas@example.com",
    product: str = "Gaseosa A",
) -> tuple[CatalogChat, FakeMail, int, int]:
    """A chat, its mailbox, a supplier and a draft request of the sender's to it."""
    deps = sales_deps()
    chat = purchases_chat(pool, tmp_path, channel, sender, deps)
    return await draft_request(pool, chat, deps, address, product)


async def draft_request(
    pool: Pool, chat: CatalogChat, deps: ModuleDeps, address: str | None, product: str
) -> tuple[CatalogChat, FakeMail, int, int]:
    """A supplier and a draft request of the chat's person to it."""
    (alfa,), (soda,) = await _seed(pool, ["Bebidas Alfa"], [product])
    me = await chat.ready()
    line = records.Line(soda, soda, Decimal(10), "caja")
    async with pool.connection() as conn:
        await conn.execute("UPDATE catalog_parties SET quote_email = %s WHERE id = %s", (address, alfa))
        new = records.NewRequest(alfa, "PEN", (line,))
        request = await records.create_request(conn, By(me, NOW), new, "COT-2027-007")
    mail = deps.company_mail
    assert isinstance(mail, FakeMail)
    return chat, mail, request.id, alfa


async def state_of(pool: Pool, request: int) -> str:
    async with pool.connection() as conn:
        found = await records.get_request(conn, request)
    assert found is not None
    return found.state


@pytest.mark.parametrize("channel", CHANNELS)
async def test_enviar_sends_the_request_mail_once(db_pool: Pool, tmp_path: Path, channel: Channel) -> None:
    """R-Q56: one mail in a new thread; the request is "Enviada" and who pressed is told."""
    chat, mail, request, _ = await asking(db_pool, tmp_path, channel)

    told = await chat.press(f"com_send_{request}")

    assert [sent.rule_id for sent in told] == ["CP-011"]
    (draft,) = mail.sent
    assert draft.to == ("ventas@example.com",)
    assert draft.subject.endswith("· COT-2027-007")
    assert "10 · caja · Gaseosa A" in draft.body
    assert draft.body.startswith("Hola,")
    assert draft.body.endswith("· Compras")
    assert "<td>Gaseosa A</td>" in draft.html
    assert await state_of(db_pool, request) == "sent"
    assert "CP-168" in [sent.rule_id for sent in await chat.press(f"com_send_{request}")]
    assert len(mail.sent) == 1


async def test_ver_correo_shows_the_mail_and_sends_nothing(db_pool: Pool, tmp_path: Path) -> None:
    """R-Q55: CP-010 is the whole mail."""
    chat, mail, request, _ = await asking(db_pool, tmp_path)

    (shown,) = await chat.press(f"com_mail_{request}")

    assert shown.rule_id == "CP-010"
    assert "Necesitamos sus precios" in shown.text
    assert not mail.sent


async def test_markup_in_a_name_stays_text(db_pool: Pool, tmp_path: Path) -> None:
    """R-Q56: every typed value is escaped in the HTML."""
    chat, mail, request, _ = await asking(db_pool, tmp_path, product="Agua <img src=x>")

    await chat.press(f"com_send_{request}")

    (draft,) = mail.sent
    assert "<img" not in draft.html
    assert "&lt;img src=x&gt;" in draft.html


async def test_a_live_stamp_sends_nothing_and_a_stale_one_sends(db_pool: Pool, tmp_path: Path) -> None:
    """R-Q56: a second press while a send is live does nothing; a job that died never blocks."""
    chat, mail, request, _ = await asking(db_pool, tmp_path)
    stamp = "UPDATE purchases_requests SET send_started_at = now() - %s::interval WHERE id = %s"
    async with db_pool.connection() as conn:
        await conn.execute(stamp, ("1 minute", request))

    assert [s.rule_id for s in await chat.press(f"com_send_{request}")] == ["CP-191"]
    assert not mail.sent

    async with db_pool.connection() as conn:
        await conn.execute(stamp, ("1 hour", request))
    await chat.press(f"com_send_{request}")
    assert len(mail.sent) == 1


async def test_a_send_gmail_refuses_leaves_the_draft(db_pool: Pool, tmp_path: Path) -> None:
    """R-Q56: the state is unchanged, the person is told and may try again."""
    chat, mail, request, _ = await asking(db_pool, tmp_path)
    mail.fail["send_draft"] = [StorageRefused("no")]

    (told,) = await chat.press(f"com_send_{request}")

    assert told.rule_id == "CP-192"
    assert await state_of(db_pool, request) == "draft"
    await chat.choose("com_send")
    assert await state_of(db_pool, request) == "sent"


async def test_no_address_then_one_added(db_pool: Pool, tmp_path: Path) -> None:
    """R-Q56: CP-012, CP-013, CP-014 for what is not an address, then the request is ready."""
    chat, mail, request, supplier = await asking(db_pool, tmp_path, address=None)

    first = await chat.press(f"com_send_{request}")
    assert first[-1].rule_id == "CP-012"
    assert _titles(first) == ["Escribir correo", "Precio a mano", "Volver"]
    assert (await chat.choose("com_addr"))[-1].rule_id == "CP-013"
    assert (await chat.send("no es"))[-1].rule_id == "CP-014"
    ready = await chat.send("Ventas@Example.com")

    assert ready[-1].rule_id == "CP-009"
    await chat.choose("com_send")
    assert mail.sent[0].to == ("ventas@example.com",)
    async with db_pool.connection() as conn:
        cur = await conn.execute("SELECT quote_email FROM catalog_parties WHERE id = %s", (supplier,))
        assert await cur.fetchone() == ("ventas@example.com",)


async def test_the_sender_goes_in_copy_and_the_admin_hears(db_pool: Pool, tmp_path: Path) -> None:
    """R-Q14, R-Q56: the sender's own e-mail is copied; ``quote_sent`` when another sent."""
    chat, mail, request, _ = await asking(db_pool, tmp_path, sender=SENDER)
    async with db_pool.connection() as conn:
        await conn.execute(
            "UPDATE k_people SET email = 'creador@example.com' WHERE profile_id = %s", (SENDER,)
        )

    told = await chat.press(f"com_send_{request}")

    assert mail.sent[0].cc == ("creador@example.com",)
    assert [s.rule_id for s in told] == ["CP-011", "CP-086"]


@pytest.mark.parametrize("address", ["Av. Ejemplo 123", None])
async def test_the_mail_names_the_contact_the_place_and_the_category(
    db_pool: Pool, tmp_path: Path, address: str | None
) -> None:
    """R-Q55: the greeting, the place with its anexo, with or without an address, and the group."""
    chat, mail, request, supplier = await asking(db_pool, tmp_path)
    async with db_pool.connection() as conn:
        site = parties.NewBranch("Planta", address, (), "0002")
        branch = await parties.add_branch(conn, supplier, site, actor="ana", now=NOW)
        contact = parties.NewContact("Rosa", "Ventas")
        await parties.add_contact(conn, supplier, contact, actor="ana", now=NOW)
        await conn.execute(
            "UPDATE purchases_requests SET place_branch_id = %s WHERE id = %s", (branch.id, request)
        )

    await chat.press(f"com_send_{request}")

    (draft,) = mail.sent
    assert draft.subject == "Pedido de precios: Bebidas · COT-2027-007"
    assert draft.body.startswith("Hola Rosa,")
    expected = "(Av. Ejemplo 123, anexo 0002)" if address else "(anexo 0002)"
    assert f"Planta {expected}" in draft.body
    assert f"Planta {expected}" in draft.html


async def test_a_send_still_being_tried_blocks_cancel_order_and_a_second_press(
    db_pool: Pool, tmp_path: Path
) -> None:
    """R-Q56: nothing changes the request while its mail may still leave, even with an old stamp."""
    chat, mail, request, _ = await asking(db_pool, tmp_path)
    mail.fail["save_draft"] = [StorageUnavailable()]
    await chat.press(f"com_send_{request}")
    async with db_pool.connection() as conn:
        await conn.execute(
            "UPDATE purchases_requests SET send_started_at = now() - interval '1 hour' WHERE id = %s",
            (request,),
        )

    assert [s.rule_id for s in await chat.press(f"com_send_{request}")] == ["CP-191"]
    assert [s.rule_id for s in await chat.press(f"com_cdo_{request}")] == ["CP-191"]
    assert await state_of(db_pool, request) == "draft"
    async with db_pool.connection() as conn:
        await conn.execute("UPDATE k_mail_sends SET next_try_at = now()")
    await mail_tick(chat)
    assert len(mail.sent) == 1


async def test_a_claim_that_lost_its_request_is_not_current(db_pool: Pool, tmp_path: Path) -> None:
    """R-Q56: the job sends only while its own claim holds on a draft."""
    _, _, request, _ = await asking(db_pool, tmp_path)
    async with db_pool.connection() as conn:
        stamped = await mail_records.stamp(conn, request, "ventas@example.com")
        assert stamped is not None
        assert await mail_records.stamp_is_current(conn, request, stamped)
        await conn.execute("UPDATE purchases_requests SET state = 'cancelled' WHERE id = %s", (request,))
        assert not await mail_records.stamp_is_current(conn, request, stamped)


async def test_a_mail_found_late_on_a_closed_request_announces_nothing(db_pool: Pool, tmp_path: Path) -> None:
    """R-Q56: a request that moved on keeps its state, and nobody is told it is "Enviada"."""
    chat, mail, request, _ = await asking(db_pool, tmp_path)
    mail.fail["save_draft"] = [StorageUnavailable()]
    await chat.press(f"com_send_{request}")
    async with db_pool.connection() as conn:
        await conn.execute("UPDATE purchases_requests SET state = 'cancelled' WHERE id = %s", (request,))
        await conn.execute("UPDATE k_mail_sends SET next_try_at = now()")

    await mail_tick(chat)

    assert len(mail.sent) == 1
    assert await state_of(db_pool, request) == "cancelled"
    async with db_pool.connection() as conn:
        cur = await conn.execute("SELECT 1 FROM outbox WHERE payload_json->>'rule_id' = 'CP-011'")
        assert await cur.fetchone() is None


async def test_an_admin_sending_a_colleagues_request_copies_the_admin(db_pool: Pool, tmp_path: Path) -> None:
    """R-Q14: the one who pressed is in copy, not the request's creator."""
    chat, mail, request, _ = await asking(db_pool, tmp_path)
    async with db_pool.connection() as conn:
        await conn.execute("UPDATE k_people SET email = 'admin@example.com' WHERE profile_id = %s", (OWNER,))
        await conn.execute(
            "INSERT INTO k_people (profile_id, display_name, source, email, created_at)"
            " VALUES ('p-creator', 'Creador', 'config', 'creador@example.com', now())"
        )
        await conn.execute("UPDATE purchases_requests SET created_by = 'p-creator' WHERE id = %s", (request,))
    try:
        await chat.press(f"com_send_{request}")
    finally:
        async with db_pool.connection() as conn:
            await conn.execute(
                "UPDATE purchases_requests SET created_by = %s WHERE id = %s", (OWNER, request)
            )
            await conn.execute("DELETE FROM k_people WHERE profile_id = 'p-creator'")

    assert mail.sent[0].cc == ("admin@example.com",)


async def test_the_request_mail_says_how_many_a_unit_holds_and_the_place_to_agree(
    db_pool: Pool, tmp_path: Path
) -> None:
    """E-D370: "Presentación" is ``x {n}`` above one per purchase unit; with no place it says CP-190."""
    chat, mail, request, _ = await asking(db_pool, tmp_path)
    async with db_pool.connection() as conn:
        await conn.execute("UPDATE catalog_products SET factor = 24")

    await chat.press(f"com_send_{request}")

    (draft,) = mail.sent
    assert "10 · caja · Gaseosa A · x 24" in draft.body
    assert "<td>x 24</td>" in draft.html
    assert "el lugar que coordinemos" in draft.body
    assert "el lugar que coordinemos" in draft.html


@pytest.mark.parametrize(
    ("policy", "held"),
    [({}, "K-519"), ({"send_enabled": True, "send_only_to": ["otro@example.com"]}, "K-520")],
)
async def test_a_send_held_by_the_mail_switch_says_so_and_keeps_only_the_card(
    db_pool: Pool, tmp_path: Path, policy: dict[str, Any], held: str
) -> None:
    """Q38: K-519 or K-520, nothing leaves, the request stays a draft, and there is no retry button."""
    deps = sales_deps()
    chat = purchases_chat(db_pool, tmp_path, "telegram", OWNER, deps)
    chat.erp_keys["mail"] = {"account": "ejemplo", **policy}
    chat, mail, request, _ = await draft_request(db_pool, chat, deps, "ventas@example.com", "Gaseosa A")

    (told,) = await chat.press(f"com_send_{request}")

    assert told.rule_id == held
    assert not mail.sent
    assert await state_of(db_pool, request) == "draft"
    assert [button.id for button in told.buttons] == [f"com_card_{request}"]
