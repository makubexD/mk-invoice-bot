"""A reimbursement from the questions to the repaid sender, on both channels (R-U8 to R-U16, R-U19).

``daniel`` holds only ``recibos``; the owner ``o`` decides and pays. The claim is what capture left
(``test_erp_receipt_users`` covers the photo up to there, and K-018).
"""

from __future__ import annotations

from pathlib import Path

import pytest

from integration.catalog_chat import (
    CHANNELS,
    DB_CHATTER,
    OWNER,
    Channel,
    clean_catalog_chat,  # noqa: F401  autouse once imported
)
from integration.test_reimbursement_approval import (
    _World,
    clean_money,  # noqa: F401  autouse once imported
)
from integration.test_reimbursement_listing import _run
from invoicebot.kernel.store import db_now, grant
from invoicebot.store.db import Pool

pytestmark = pytest.mark.asyncio(loop_scope="session")


async def _sender_and_claim(world: _World) -> tuple[str, int]:
    """Make ``daniel`` a receipt user with one unanswered claim."""
    claim_id = await world.claim(1)
    person = await world.chat.ready()
    async with world.pool.connection() as conn:
        await grant(conn, person, "recibos", OWNER, await db_now(conn))
        await conn.execute(
            "UPDATE receipts_claims SET sender = %s, state = 'asking', paid_by_sender = NULL,"
            " reason = NULL WHERE id = %s",
            (person, claim_id),
        )
    return person, claim_id


@pytest.mark.parametrize("channel", CHANNELS)
async def test_a_receipt_is_answered_approved_paid_and_the_sender_told(
    db_pool: Pool, tmp_path: Path, channel: Channel
) -> None:
    """R-U10 to R-U16, R-U19: the book row comes only with the proof; no message is a paid template."""
    world = _World(db_pool, tmp_path, sender=DB_CHATTER, channel=channel)
    _, claim_id = await _sender_and_claim(world)

    await world.chat.press(f"rc_paid_{claim_id}")
    sent = await world.chat.send("Cinta para el taller")
    owner = world.owner_chat(channel)
    categories = await owner.press(f"rc_ok_{claim_id}")
    await owner.press(next(b.id for s in categories for b in s.buttons if b.id.startswith("rc_cat_")))
    [(expense_id,)] = await world.rows("SELECT expense_id FROM receipts_claims")
    assert await world.rows("SELECT count(*) FROM expenses_book_rows") == [(0,)]
    await owner.send("/reembolsos")
    [owed] = await owner.press(f"rc_show_{claim_id}")
    await owner.press(owed.buttons[0].id)
    await owner.press(f"gas_pay_{expense_id}")
    await owner.send_file("proof.jpg", "image/jpeg", b"proof")
    await owner.send("45.00")
    accounts = await owner.send("08/12/2026")
    await owner.press(next(b.id for s in accounts for b in s.buttons if b.id.startswith("gas_acct_BA-PEN")))
    told = await _run(world, "repaid")

    assert [each.rule_id for each in sent][:1] == ["RC-007"]
    assert await world.rows("SELECT count(*) FROM expenses_book_rows") == [(1,)]
    assert await world.rows("SELECT state FROM receipts_claims") == [("closed",)]
    assert [each.rule_id for each in told] == ["RC-025"]
    assert await world.rows("SELECT count(*) FROM outbox WHERE template IS NOT NULL") == [(0,)]
