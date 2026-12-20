"""The sender's questions and the admin's card, through the ERP front door (R-U9 to R-U12).

``ana`` is a database person with ``recibos`` chatting on Telegram; ``o`` is the owner who decides.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from dataclasses import replace
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest
import pytest_asyncio

from integration.catalog_chat import (
    DB_CHATTER,
    OWNER,
    CatalogChat,
    clean_catalog_chat,  # noqa: F401  autouse once imported
)
from integration.task_context import task_context
from invoicebot.channels.base import InboundMessage, OutboundMessage
from invoicebot.kernel.access import Roles
from invoicebot.kernel.config import ErpConfig
from invoicebot.kernel.registry import Module, ModuleContext, ReadReceipt
from invoicebot.kernel.store import db_now, grant
from invoicebot.kernel.texts import Catalog
from invoicebot.kernel.wiring import ModuleDeps
from invoicebot.modules.receipts import api, claims
from invoicebot.store.db import Pool

pytestmark = pytest.mark.asyncio(loop_scope="session")


@pytest_asyncio.fixture(loop_scope="session", autouse=True)
async def clean_claims(db_pool: Pool) -> AsyncIterator[None]:
    """No test sees another's claims."""
    async with db_pool.connection() as conn:
        await conn.execute("DELETE FROM receipts_claims")
    yield
    async with db_pool.connection() as conn:
        await conn.execute("DELETE FROM receipts_claims")


async def _unused(ctx: ModuleContext, msg: InboundMessage) -> None:
    raise AssertionError(msg.profile_id)


def _no_expenses(erp: ErpConfig, roles: Roles, deps: ModuleDeps | None) -> Module:
    return Module(
        name="expenses",
        area="gastos",
        title="Gastos",
        commands=(),
        button_prefix="gx_",
        handle=_unused,
        catalog=Catalog("GX", {}),
    )


async def _release(conn: Any, invoice_id: int) -> None:
    raise AssertionError(invoice_id)


async def _chat(pool: Pool, tmp_path: Path) -> tuple[CatalogChat, str]:
    deps = ModuleDeps(sunat=None, company_ruc="20000000001", data_dir=tmp_path, receipt_release=_release)  # type: ignore[arg-type]
    factories = {"expenses": _no_expenses, api.NAME: api.build}
    chat = CatalogChat(pool, tmp_path, "telegram", factories=factories, deps=deps, sender=DB_CHATTER)
    chat.erp_modules = {"expenses": {}, api.NAME: {}}
    person = await chat.ready()
    async with pool.connection() as conn:
        await grant(conn, person, "recibos", OWNER, await db_now(conn))
    return chat, person


async def _claim(
    pool: Pool,
    tmp_path: Path,
    sender: str,
    invoice_id: int,
    *,
    numero: str = "",
    seen: bool = False,
) -> int:
    name = f"{invoice_id}.jpg"
    (tmp_path / "receipts").mkdir(exist_ok=True)
    (tmp_path / "receipts" / name).write_bytes(b"synthetic")
    receipt = ReadReceipt(
        invoice_id=invoice_id,
        sender=sender,
        ruc="20000000001",
        tipo="01",
        serie="F001",
        numero=numero or str(invoice_id),
        vendor="FERRETERIA DEMO SAC",
        total=Decimal("45.00"),
        currency="PEN",
        sha256=f"digest-{numero or invoice_id}",
        file_name=name,
        mime="image/jpeg",
        seen_in_capture=seen,
    )
    async with pool.connection() as conn:
        await claims.add(conn, receipt)
        cur = await conn.execute("SELECT id FROM receipts_claims WHERE invoice_id = %s", (invoice_id,))
        row = await cur.fetchone()
    assert row is not None
    return int(row[0])


async def _ask(chat: CatalogChat, pool: Pool) -> None:
    """Run the module's periodic question once."""
    door = chat._intake.front_door  # type: ignore[union-attr]  # ready() built it
    assert door is not None
    module = door.registry.by_name(api.NAME)
    assert module is not None
    [task] = [each for each in module.periodic if each.key == "ask"]
    await task.run(replace(task_context(pool, module, datetime.now(UTC)), owner=OWNER))


async def _sent(pool: Pool, rule_id: str) -> list[OutboundMessage]:
    async with pool.connection() as conn:
        cur = await conn.execute("SELECT payload_json FROM outbox ORDER BY id")
        queued = [OutboundMessage.model_validate(row[0]) for row in await cur.fetchall()]
    return [message for message in queued if message.rule_id == rule_id]


async def _state(pool: Pool, claim_id: int) -> tuple[str, bool | None, str | None]:
    async with pool.connection() as conn:
        claim = await claims.get(conn, claim_id)
    assert claim is not None
    return claim.state, claim.paid_by_sender, claim.reason


async def test_claims_are_asked_one_at_a_time_and_keep_their_own_reason(
    db_pool: Pool, tmp_path: Path
) -> None:
    """E-D500: asked once, in order; each typed line lands on its own claim."""
    chat, person = await _chat(db_pool, tmp_path)
    ids = [await _claim(db_pool, tmp_path, person, n) for n in (1, 2, 3)]

    for count, claim_id in enumerate(ids, start=1):
        await _ask(chat, db_pool)
        await _ask(chat, db_pool)
        asked = await _sent(db_pool, "RC-003")
        assert len(asked) == count
        assert [b.id for b in asked[-1].buttons] == [
            f"rc_paid_{claim_id}",
            f"rc_notpaid_{claim_id}",
            f"rc_later_{claim_id}",
        ]
        assert (await chat.press(f"rc_paid_{claim_id}")).texts_with("RC-006")
        assert (await chat.send(f"motivo {count}")).texts_with("RC-007")

    assert [await _state(db_pool, i) for i in ids] == [("pending", True, f"motivo {n}") for n in (1, 2, 3)]


@pytest.mark.parametrize(("button", "paid", "card"), [("paid", True, "RC-009"), ("notpaid", False, "RC-010")])
async def test_the_line_sends_the_admin_the_file_then_the_card(
    db_pool: Pool, tmp_path: Path, button: str, paid: bool, card: str
) -> None:
    """R-U11, R-U18: file first, then who, vendor, document, total, reason and the two buttons."""
    chat, person = await _chat(db_pool, tmp_path)
    claim_id = await _claim(db_pool, tmp_path, person, 1)
    await chat.press(f"rc_{button}_{claim_id}")
    assert await _sent(db_pool, card) == []

    replies = await chat.send("Cinta para el taller")

    assert [sent.rule_id for sent in replies] == ["RC-007", "RC-037", card]
    [message] = await _sent(db_pool, card)
    for part in ("Factura F001-1", "FERRETERIA DEMO SAC", "S/ 45.00", "Cinta para el taller"):
        assert part in message.text
    assert "Ojo" not in message.text
    assert [b.id for b in message.buttons] == [
        f"rc_ok_{claim_id}",
        f"rc_no_{claim_id}",
        f"rc_later_{claim_id}",
    ]
    assert await _state(db_pool, claim_id) == ("pending", paid, "Cinta para el taller")


@pytest.mark.parametrize("hostile", ["https://evil.example/x", "www.evil.example", "a@evil.com"])
async def test_the_card_carries_no_link_from_the_reason_or_the_vendor(
    db_pool: Pool, tmp_path: Path, hostile: str
) -> None:
    """R-I5: the sender's reason and the file's vendor reach the admins without links."""
    chat, person = await _chat(db_pool, tmp_path)
    claim_id = await _claim(db_pool, tmp_path, person, 1)
    async with db_pool.connection() as conn:
        await conn.execute(
            "UPDATE receipts_claims SET vendor = %s WHERE id = %s", (f"FERRETERIA {hostile} SAC", claim_id)
        )
    await chat.press(f"rc_paid_{claim_id}")

    await chat.send(f"Cinta {hostile} para el taller")

    [message] = await _sent(db_pool, "RC-009")
    assert "://" not in message.text
    assert "www." not in message.text
    assert "a@evil.com" not in message.text
    assert "FERRETERIA" in message.text
    assert "para el taller" in message.text


@pytest.mark.parametrize("line", ["   ", "x" * 201])
async def test_an_empty_or_long_line_is_asked_again(db_pool: Pool, tmp_path: Path, line: str) -> None:
    """R-U10: required, at most 200 characters."""
    chat, person = await _chat(db_pool, tmp_path)
    claim_id = await _claim(db_pool, tmp_path, person, 1)
    await chat.press(f"rc_paid_{claim_id}")

    replies = await chat.send(line)

    assert [sent.rule_id for sent in replies] == ["RC-006"]
    assert (await _state(db_pool, claim_id))[0] == "asking"


async def test_a_press_on_another_persons_claim_is_refused(db_pool: Pool, tmp_path: Path) -> None:
    """R-U10: only the sender answers for their claim."""
    chat, _ = await _chat(db_pool, tmp_path)
    claim_id = await _claim(db_pool, tmp_path, "p-999", 1)

    replies = await chat.press(f"rc_paid_{claim_id}")

    assert [sent.rule_id for sent in replies] == ["RC-008"]
    assert await _state(db_pool, claim_id) == ("asking", None, None)


async def test_the_card_names_who_else_sent_the_document(db_pool: Pool, tmp_path: Path) -> None:
    """R-U17: another claim holds the document (RC-011)."""
    chat, person = await _chat(db_pool, tmp_path)
    await _claim(db_pool, tmp_path, "p-999", 1, numero="7")
    claim_id = await _claim(db_pool, tmp_path, person, 2, numero="7", seen=True)
    await chat.press(f"rc_paid_{claim_id}")

    await chat.send("Cinta")

    [card] = await _sent(db_pool, "RC-009")
    assert "ya lo envió p-999" in card.text


async def test_the_card_flags_a_document_capture_already_holds(db_pool: Pool, tmp_path: Path) -> None:
    """R-U17: another person's capture invoice holds the document (RC-012)."""
    chat, person = await _chat(db_pool, tmp_path)
    claim_id = await _claim(db_pool, tmp_path, person, 1, seen=True)
    await chat.press(f"rc_paid_{claim_id}")

    await chat.send("Cinta")

    [card] = await _sent(db_pool, "RC-009")
    assert "ya está registrado" in card.text
