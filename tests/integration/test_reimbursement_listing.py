"""``/reembolsos``, the repayment watch, the summary's counts and the file clean-up (R-U6, R-U15, R-U16).

The owner ``o`` decides; ``marta`` is the sender.
"""

from __future__ import annotations

import asyncio
from dataclasses import replace
from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest

from integration.catalog_chat import (
    DB_CHATTER,
    DB_PERSON,
    OWNER,
    clean_catalog_chat,  # noqa: F401  autouse once imported
)
from integration.expenses_fakes import SETTINGS
from integration.task_context import task_context
from integration.test_expenses_api import ACCOUNT
from integration.test_reimbursement_approval import (
    _World,
    clean_money,  # noqa: F401  autouse once imported
)
from invoicebot.channels.base import OutboundMessage
from invoicebot.kernel.registry import SummaryScope, TaskDegraded
from invoicebot.kernel.store import db_now, grant
from invoicebot.modules.expenses import api as expenses_api
from invoicebot.modules.expenses import changes
from invoicebot.modules.expenses.api import ExpensesEnv, NewPayment
from invoicebot.modules.receipts import listing
from invoicebot.store import forget
from invoicebot.store.db import Pool

pytestmark = pytest.mark.asyncio(loop_scope="session")

_NOW = datetime(2026, 12, 8, 15, tzinfo=UTC)


async def _run(world: _World, key: str) -> list[OutboundMessage]:
    """Run one of the module's periodic tasks once; return what it queued."""
    intake = world.chat._intake
    assert intake is not None
    assert intake.front_door is not None
    module = intake.front_door.registry.by_name("receipts")
    assert module is not None
    [task] = [each for each in module.periodic if each.key == key]
    [(last,)] = await world.rows("SELECT coalesce(max(id), 0) FROM outbox")
    await task.run(replace(task_context(world.pool, module, datetime.now(UTC)), owner=OWNER))
    queued = await world.rows("SELECT payload_json FROM outbox WHERE id > %s ORDER BY id", (last,))
    return [OutboundMessage.model_validate(row[0]) for row in queued]


async def _expense_id(world: _World) -> int:
    [(expense_id,)] = await world.rows("SELECT expense_id FROM receipts_claims")
    return int(expense_id)


async def _pay(world: _World, amount: str) -> None:
    env = ExpensesEnv(
        world.folders,
        world.sheet,
        SETTINGS,
        world.tmp_path,
        ZoneInfo("America/Lima"),
        asyncio.Lock(),
        asyncio.Lock(),
    )
    payment = NewPayment(Decimal(amount), "PEN", date(2026, 12, 8), ACCOUNT, "jpg")
    async with world.pool.connection() as conn:
        await expenses_api.add_payment(
            conn,
            {"gastos"},
            env,
            person=OWNER,
            expense_id=await _expense_id(world),
            payment=payment,
            proof=b"p",
            now=_NOW,
        )


async def test_the_admin_sees_what_waits_and_opens_the_expense_to_pay(db_pool: Pool, tmp_path: Path) -> None:
    """R-U15: pending shows its card again; approved shows who is owed and the expense button."""
    world = _World(db_pool, tmp_path)
    first = await world.claim(1, numero="1")
    second = await world.claim(2, numero="2")
    await world.approve(first)

    [listed] = await world.chat.send("/reembolsos")

    assert listed.rule_id == "RC-028"
    assert [b.id for b in listed.buttons] == [f"rc_show_{first}", f"rc_show_{second}"]
    assert [b.description for b in listed.buttons] == ["Por reembolsar", "Por aprobar"]
    [owed] = await world.chat.press(f"rc_show_{first}")
    assert owed.rule_id == "RC-032"
    assert [b.title for b in owed.buttons] == ["Registrar pago"]
    card = await world.chat.press(f"rc_show_{second}")
    assert [sent.rule_id for sent in card] == ["RC-037", "RC-009"]


async def test_the_to_repay_view_carries_no_link_from_the_reason_or_the_vendor(
    db_pool: Pool, tmp_path: Path
) -> None:
    """R-I5: the sender's reason and the file's vendor are shown to the admin without links."""
    world = _World(db_pool, tmp_path)
    claim_id = await world.claim(1)
    async with db_pool.connection() as conn:
        await conn.execute(
            "UPDATE receipts_claims SET vendor = 'CAJAS www.evil.example SAC',"
            " reason = 'cinta https://evil.example/x ok' WHERE id = %s",
            (claim_id,),
        )
    await world.approve(claim_id)

    [owed] = await world.chat.press(f"rc_show_{claim_id}")

    assert owed.rule_id == "RC-032"
    assert "evil" not in owed.text
    assert "CAJAS" in owed.text
    assert "cinta" in owed.text

    # The vendor name the catalog keeps, and every screen shows later, holds no link either.
    [(name,)] = await world.rows("SELECT short_name FROM catalog_parties WHERE short_name LIKE 'CAJAS%'")
    assert "evil" not in name


async def test_a_sender_sees_only_their_own(db_pool: Pool, tmp_path: Path) -> None:
    """R-U6, R-U10: another person's claim is neither listed nor opened; an unanswered one asks again."""
    world = _World(db_pool, tmp_path, sender=DB_CHATTER)
    other = await world.claim(1, numero="1")
    own = await world.claim(2, numero="2")
    person = await world.chat.ready()
    async with db_pool.connection() as conn:
        await grant(conn, person, "recibos", OWNER, await db_now(conn))
        await conn.execute(
            "UPDATE receipts_claims SET sender = %s, state = 'asking' WHERE id = %s", (person, own)
        )

    [listed] = await world.chat.send("/reembolsos")
    [refused] = await world.chat.press(f"rc_show_{other}")
    [asked] = await world.chat.press(f"rc_show_{own}")

    assert listed.rule_id == "RC-027"
    assert [(b.id, b.description) for b in listed.buttons] == [(f"rc_show_{own}", "Falta tu respuesta")]
    assert refused.rule_id == "RC-008"
    assert asked.rule_id == "RC-003"
    assert [b.id for b in asked.buttons] == [f"rc_paid_{own}", f"rc_notpaid_{own}", f"rc_later_{own}"]


async def test_full_payment_closes_the_claim_and_tells_the_sender_once(db_pool: Pool, tmp_path: Path) -> None:
    """R-U16: a part leaves it open; the whole total closes it."""
    world = _World(db_pool, tmp_path)
    await world.approve(await world.claim(1))

    await _pay(world, "40.00")
    assert await _run(world, "repaid") == []
    await _pay(world, "5.00")

    assert [sent.rule_id for sent in await _run(world, "repaid")] == ["RC-025"]
    assert await _run(world, "repaid") == []
    assert await world.rows("SELECT state FROM receipts_claims") == [("closed",)]


async def test_an_annulled_expense_rejects_the_claim(db_pool: Pool, tmp_path: Path) -> None:
    """R-U16: the sender is told and the document may be sent again."""
    world = _World(db_pool, tmp_path)
    await world.approve(await world.claim(1))
    async with db_pool.connection() as conn:
        await changes.cancel(conn, await _expense_id(world), actor=OWNER, now=_NOW)

    assert [sent.rule_id for sent in await _run(world, "repaid")] == ["RC-023"]
    assert await world.rows("SELECT state FROM receipts_claims") == [("rejected",)]
    assert world.released == [1]


async def test_the_summary_counts_are_for_the_admins_only(db_pool: Pool, tmp_path: Path) -> None:
    """E-D496: nothing for anyone else, whatever they may see of expenses."""
    world = _World(db_pool, tmp_path)
    await world.approve(await world.claim(1, numero="1"))
    await world.claim(2, numero="2")
    source = listing.OpenClaims((OWNER,))
    owner = SummaryScope(OWNER, True, None)  # type: ignore[arg-type]  # the source reads no setting
    holder = SummaryScope(DB_PERSON, True, None)  # type: ignore[arg-type]  # the source reads no setting

    async with db_pool.connection() as conn:
        lines = await source.lines(conn, owner)
        rows = await source.pending(conn, owner)
        assert await source.lines(conn, holder) == []
        assert await source.pending(conn, holder) == []

    assert [(line.text_id, line.values["n"]) for line in lines] == [("RC-030", 1), ("RC-029", 1)]
    assert len(rows) == 2


async def test_the_file_is_deleted_30_days_after_the_claim_ends(db_pool: Pool, tmp_path: Path) -> None:
    """R-U20: not before."""
    world = _World(db_pool, tmp_path)
    claim_id = await world.claim(1)
    await world.chat.press(f"rc_noreason_{claim_id}")
    kept = tmp_path / "receipts" / "1.jpg"

    await _run(world, "purge")
    assert kept.exists()
    async with db_pool.connection() as conn:
        await conn.execute("UPDATE receipts_claims SET decided_at = now() - interval '31 days'")
    await _run(world, "purge")

    assert not kept.exists()
    assert await world.rows("SELECT file_purged FROM receipts_claims") == [(True,)]


async def test_one_failing_claim_does_not_hold_the_others(db_pool: Pool, tmp_path: Path) -> None:
    """R-U16: an annulled expense whose release fails leaves the next repaid claim to close."""
    world = _World(db_pool, tmp_path)
    await world.approve(await world.claim(1, numero="1"))
    await world.approve(await world.claim(2, numero="2"))
    expenses = [int(row[0]) for row in await world.rows("SELECT expense_id FROM receipts_claims ORDER BY id")]
    async with db_pool.connection() as conn:
        for expense_id in expenses:
            await changes.cancel(conn, expense_id, actor=OWNER, now=_NOW)
    world.fail_release_of = 1

    [(last,)] = await world.rows("SELECT coalesce(max(id), 0) FROM outbox")
    with pytest.raises(TaskDegraded):  # after the others, so BR-O08 sees it
        await _run(world, "repaid")

    told = await world.rows("SELECT payload_json->>'rule_id' FROM outbox WHERE id > %s", (last,))
    assert told == [("RC-023",)]
    assert await world.rows("SELECT state FROM receipts_claims ORDER BY id") == [("approved",), ("rejected",)]


async def test_the_card_shows_every_flag_on_the_claim(db_pool: Pool, tmp_path: Path) -> None:
    """E-D501: hand-typed data and no SUNAT confirmation are both said on the card."""
    world = _World(db_pool, tmp_path)
    claim_id = await world.claim(1)
    await world.rows(
        "UPDATE receipts_claims SET typed_by_sender = true, sunat_unconfirmed = true RETURNING id"
    )

    [_, card] = await world.chat.press(f"rc_show_{claim_id}")

    assert "escribió datos a mano" in card.text
    assert "SUNAT no confirmó" in card.text


async def test_a_claim_outlives_the_capture_invoice_it_came_from(db_pool: Pool, tmp_path: Path) -> None:
    """D229, R-U16: forgetting the invoice detaches the claim, which can still be rejected."""
    world = _World(db_pool, tmp_path)
    await world.approve(await world.claim(1))
    async with db_pool.connection() as conn:
        await forget.purge(conn, 1)
        await changes.cancel(conn, await _expense_id(world), actor=OWNER, now=_NOW)

    assert [sent.rule_id for sent in await _run(world, "repaid")] == ["RC-023"]
    assert await world.rows("SELECT invoice_id, state FROM receipts_claims") == [(None, "rejected")]
    assert world.released == []
