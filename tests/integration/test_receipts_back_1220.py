"""The receipts module's "Volver" and "Después" ways back (R-K46).

``ana`` (a database person who holds ``recibos``) sends and the owner ``o`` decides, as in
``test_receipts_flow``.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from integration.catalog_chat import (
    DB_CHATTER,
    OWNER,
    clean_catalog_chat,  # noqa: F401  autouse once imported
)
from integration.results_chat import _no_results  # noqa: F401  autouse once imported
from integration.test_erp_join_requests import (
    bot,  # noqa: F401  a fixture
    erp_yaml,  # noqa: F401  a fixture
    owner_prefers,  # noqa: F401  a fixture
)
from integration.test_receipts_flow import (
    _focus,
    _ids,
    _sender_and_claim,
    _state,
)
from integration.test_reimbursement_approval import (
    _World,
    clean_money,  # noqa: F401  autouse once imported
)
from invoicebot.store.db import Pool

pytestmark = pytest.mark.asyncio(loop_scope="session")


async def test_later_on_the_paid_question_leaves_the_claim_asking(db_pool: Pool, tmp_path: Path) -> None:
    """R-K46: pressing "Después" on RC-003 replies LATER and leaves the claim asking with no focus."""
    world = _World(db_pool, tmp_path, sender=DB_CHATTER)
    person, claim_id = await _sender_and_claim(world)
    [asked] = await world.chat.press(f"rc_show_{claim_id}")
    assert asked.rule_id == "RC-003"
    assert [b.title for b in asked.buttons] == ["Sí, la pagué", "No la pagué yo", "Después"]
    later = next(b.id for b in asked.buttons if b.title == "Después")

    assert _ids(await world.chat.press(later)) == ["RC-045"]

    assert await _state(world, claim_id) == ("asking", None, None)
    assert await _focus(world, person) is None


async def test_later_on_the_admin_card_leaves_the_claim_pending(db_pool: Pool, tmp_path: Path) -> None:
    """R-K46: pressing "Después" on the admin card replies LATER and leaves the claim pending."""
    world = _World(db_pool, tmp_path, sender=DB_CHATTER)
    _person, claim_id = await _sender_and_claim(world)
    await world.chat.press(f"rc_paid_{claim_id}")
    await world.chat.send("Cinta")
    owner = world.owner_chat("telegram")
    card = (await owner.press(f"rc_show_{claim_id}"))[-1]
    assert card.rule_id == "RC-009"
    assert [b.title for b in card.buttons] == ["Aprobar", "Rechazar", "Después"]
    later = next(b.id for b in card.buttons if b.title == "Después")

    assert _ids(await owner.press(later)) == ["RC-045"]

    assert (await _state(world, claim_id))[0] == "pending"
    assert await _focus(world, OWNER) is None
