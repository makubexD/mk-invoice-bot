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
    _approve,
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


async def test_back_at_the_reason_asks_the_paid_question_again(db_pool: Pool, tmp_path: Path) -> None:
    """R-K46: "Volver" on RC-006 closes the focus and asks "¿La pagaste tú?" again."""
    world = _World(db_pool, tmp_path, sender=DB_CHATTER)
    person, claim_id = await _sender_and_claim(world)
    reason = await world.chat.press(f"rc_paid_{claim_id}")
    assert _ids(reason) == ["RC-006"]
    assert [(b.id, b.title) for b in reason[0].buttons] == [(f"rc_askpaid_{claim_id}", "Volver")]

    asked = await world.chat.press(f"rc_askpaid_{claim_id}")

    assert _ids(asked) == ["RC-003"]
    assert [b.title for b in asked[0].buttons] == ["Sí, la pagué", "No la pagué yo", "Después"]
    assert await _focus(world, person) is None
    assert (await _state(world, claim_id))[0] == "asking"


async def test_typing_after_volver_at_the_reason_does_not_submit_the_claim(
    db_pool: Pool, tmp_path: Path
) -> None:
    """R-K46: after "Volver" at the reason, a typed line no longer answers the old question."""
    world = _World(db_pool, tmp_path, sender=DB_CHATTER)
    person, claim_id = await _sender_and_claim(world)
    await world.chat.press(f"rc_paid_{claim_id}")
    await world.chat.press(f"rc_askpaid_{claim_id}")

    await world.chat.send("Cinta")

    assert await _state(world, claim_id) == ("asking", True, None)
    assert await _focus(world, person) is None


async def test_answering_no_after_volver_asks_the_reason_again_and_takes_the_line(
    db_pool: Pool, tmp_path: Path
) -> None:
    """R-K46: from the paid question again, "No la pagué yo" asks the reason and a line submits."""
    world = _World(db_pool, tmp_path, sender=DB_CHATTER)
    _person, claim_id = await _sender_and_claim(world)
    await world.chat.press(f"rc_paid_{claim_id}")
    await world.chat.press(f"rc_askpaid_{claim_id}")

    asked = await world.chat.press(f"rc_notpaid_{claim_id}")
    assert _ids(asked) == ["RC-006"]
    assert [b.id for b in asked[0].buttons] == [f"rc_askpaid_{claim_id}"]
    again = await world.chat.send("   ")
    assert _ids(again) == ["RC-006"]
    assert [b.id for b in again[0].buttons] == [f"rc_askpaid_{claim_id}"]

    assert _ids(await world.chat.send("Cinta"))[0] == "RC-007"
    assert await _state(world, claim_id) == ("pending", False, "Cinta")


async def test_volver_on_a_submitted_claim_replies_settled(db_pool: Pool, tmp_path: Path) -> None:
    """R-K46: "Volver" on an RC-006 button of a claim already sent replies SETTLED."""
    world = _World(db_pool, tmp_path, sender=DB_CHATTER)
    _person, claim_id = await _sender_and_claim(world)
    await world.chat.press(f"rc_paid_{claim_id}")
    await world.chat.send("Cinta")

    assert _ids(await world.chat.press(f"rc_askpaid_{claim_id}")) == ["RC-008"]


async def test_volver_on_another_persons_claim_replies_settled(db_pool: Pool, tmp_path: Path) -> None:
    """R-K46: "Volver" on another person's asking claim replies SETTLED and changes nothing."""
    world = _World(db_pool, tmp_path, sender=DB_CHATTER)
    _person, _claim_id = await _sender_and_claim(world)
    theirs = await world.claim(2, numero="2")
    async with world.pool.connection() as conn:
        await conn.execute(
            "UPDATE receipts_claims SET state = 'asking', paid_by_sender = NULL, reason = NULL WHERE id = %s",
            (theirs,),
        )

    assert _ids(await world.chat.press(f"rc_askpaid_{theirs}")) == ["RC-008"]
    assert await _state(world, theirs) == ("asking", None, None)


async def test_back_at_the_rejection_reason_shows_the_card_and_drops_the_question(
    db_pool: Pool, tmp_path: Path
) -> None:
    """R-K46: "Volver" on RC-021 shows the card again and a later typed line rejects nothing."""
    world = _World(db_pool, tmp_path, sender=DB_CHATTER)
    _person, claim_id = await _sender_and_claim(world)
    await world.chat.press(f"rc_paid_{claim_id}")
    await world.chat.send("Cinta")
    owner = world.owner_chat("telegram")
    asked = await owner.press(f"rc_no_{claim_id}")
    assert _ids(asked) == ["RC-021"]
    assert [(b.id, b.title) for b in asked[0].buttons] == [
        (f"rc_noreason_{claim_id}", "Sin motivo"),
        (f"rc_card_{claim_id}", "Volver"),
    ]

    card = await owner.press(f"rc_card_{claim_id}")

    assert card[-1].rule_id == "RC-009"
    assert [b.id for b in card[-1].buttons] == [
        f"rc_ok_{claim_id}",
        f"rc_no_{claim_id}",
        f"rc_later_{claim_id}",
    ]
    assert await _focus(world, OWNER) is None

    await owner.send("No es de la empresa")
    assert (await _state(world, claim_id))[0] == "pending"


async def test_back_on_the_first_category_page_shows_the_card_and_approval_works_again(
    db_pool: Pool, tmp_path: Path
) -> None:
    """R-K46: "Volver" on RC-015 page 1 shows the card, then "Aprobar" works again."""
    world = _World(db_pool, tmp_path, sender=DB_CHATTER)
    _person, claim_id = await _sender_and_claim(world)
    await world.chat.press(f"rc_paid_{claim_id}")
    await world.chat.send("Cinta")
    owner = world.owner_chat("telegram")
    first = await owner.press(f"rc_ok_{claim_id}")
    assert _ids(first) == ["RC-015"]
    assert [(b.id, b.title) for b in first[-1].buttons][-1] == (f"rc_card_{claim_id}", "Volver")

    card = await owner.press(f"rc_card_{claim_id}")
    assert card[-1].rule_id == "RC-009"
    assert (await _state(world, claim_id))[0] == "pending"

    approve = next(b.id for b in card[-1].buttons if b.title == "Aprobar")
    offered = await owner.press(approve)
    assert _ids(offered) == ["RC-015"]
    category = next(b.id for b in offered[-1].buttons if b.id.startswith("rc_cat_"))
    assert _ids(await owner.press(category))[0] == "RC-017"
    assert (await _state(world, claim_id))[0] == "approved"


async def test_a_later_category_page_has_no_card_button(db_pool: Pool, tmp_path: Path) -> None:
    """R-K46: RC-015 page 2 has only its "Volver" to page 1, never the card button."""
    world = _World(db_pool, tmp_path, sender=DB_CHATTER)
    _person, claim_id = await _sender_and_claim(world)
    await world.chat.press(f"rc_paid_{claim_id}")
    await world.chat.send("Cinta")
    owner = world.owner_chat("telegram")
    first = await owner.press(f"rc_ok_{claim_id}")

    later = await owner.press(next(b.id for b in first[-1].buttons if b.title == "Más categorías"))

    assert _ids(later) == ["RC-015"]
    assert not any(b.id.startswith("rc_card_") for b in later[-1].buttons)
    assert [b.id for b in later[-1].buttons if b.title == "Volver"] == [f"rc_more_{claim_id}_0"]


async def test_volver_to_the_card_on_a_decided_claim_replies_settled(db_pool: Pool, tmp_path: Path) -> None:
    """R-K46: "Volver" to the card on a claim already decided replies SETTLED."""
    world = _World(db_pool, tmp_path, sender=DB_CHATTER)
    _person, claim_id = await _sender_and_claim(world)
    await world.chat.press(f"rc_paid_{claim_id}")
    await world.chat.send("Cinta")
    owner = world.owner_chat("telegram")
    await owner.press(f"rc_no_{claim_id}")
    await owner.press(f"rc_noreason_{claim_id}")

    assert _ids(await owner.press(f"rc_card_{claim_id}")) == ["RC-008"]
    assert await _focus(world, OWNER) is None


async def test_later_at_the_rejection_question_leaves_the_claim_pending(
    db_pool: Pool, tmp_path: Path
) -> None:
    """R-K46: "Después" on the rejection question ends it; a typed line then rejects nothing."""
    world = _World(db_pool, tmp_path, sender=DB_CHATTER)
    _person, claim_id = await _sender_and_claim(world)
    await world.chat.press(f"rc_paid_{claim_id}")
    await world.chat.send("Cinta")
    owner = world.owner_chat("telegram")
    await owner.press(f"rc_no_{claim_id}")
    assert await _focus(world, OWNER) == ("reject", {"claim": claim_id})

    assert _ids(await owner.press(f"rc_later_{claim_id}")) == ["RC-045"]
    assert await _focus(world, OWNER) is None

    await owner.send("No es de la empresa")
    assert (await _state(world, claim_id))[0] == "pending"


async def test_later_at_the_reason_leaves_the_claim_asking(db_pool: Pool, tmp_path: Path) -> None:
    """R-K46: "Después" on the reason question ends it; a typed line then submits nothing."""
    world = _World(db_pool, tmp_path, sender=DB_CHATTER)
    person, claim_id = await _sender_and_claim(world)
    await world.chat.press(f"rc_paid_{claim_id}")
    assert await _focus(world, person) == ("reason", {"claim": claim_id})

    assert _ids(await world.chat.press(f"rc_later_{claim_id}")) == ["RC-045"]
    assert await _focus(world, person) is None

    await world.chat.send("Cinta")
    assert await _state(world, claim_id) == ("asking", True, None)


async def test_later_on_a_decided_or_submitted_claim_replies_settled(db_pool: Pool, tmp_path: Path) -> None:
    """R-K46: "Después" on an approved, rejected or submitted claim replies SETTLED."""
    world = _World(db_pool, tmp_path, sender=DB_CHATTER)
    _person, claim_id = await _sender_and_claim(world)
    await world.chat.press(f"rc_paid_{claim_id}")
    await world.chat.send("Cinta")
    assert _ids(await world.chat.press(f"rc_later_{claim_id}")) == ["RC-008"]
    assert (await _state(world, claim_id))[0] == "pending"

    owner = world.owner_chat("telegram")
    await _approve(owner, claim_id)
    assert (await _state(world, claim_id))[0] == "approved"
    assert _ids(await owner.press(f"rc_later_{claim_id}")) == ["RC-008"]

    rejected = await world.claim(2, numero="2")
    await owner.press(f"rc_no_{rejected}")
    await owner.press(f"rc_noreason_{rejected}")
    assert (await _state(world, rejected))[0] == "rejected"
    assert _ids(await owner.press(f"rc_later_{rejected}")) == ["RC-008"]


async def test_later_on_another_persons_claim_replies_settled(db_pool: Pool, tmp_path: Path) -> None:
    """R-K46: "Después" by someone who is neither sender nor admin replies SETTLED."""
    world = _World(db_pool, tmp_path, sender=DB_CHATTER)
    _person, _claim_id = await _sender_and_claim(world)
    theirs = await world.claim(2, numero="2")
    async with world.pool.connection() as conn:
        await conn.execute(
            "UPDATE receipts_claims SET state = 'asking', paid_by_sender = NULL, reason = NULL WHERE id = %s",
            (theirs,),
        )

    assert _ids(await world.chat.press(f"rc_later_{theirs}")) == ["RC-008"]
    assert await _state(world, theirs) == ("asking", None, None)


async def test_card_refused_to_a_non_admin(db_pool: Pool, tmp_path: Path) -> None:
    """R-K46: a non-admin pressing "Volver" to the card replies SETTLED."""
    world = _World(db_pool, tmp_path, sender=DB_CHATTER)
    _person, claim_id = await _sender_and_claim(world)
    await world.chat.press(f"rc_paid_{claim_id}")
    await world.chat.send("Cinta")

    assert _ids(await world.chat.press(f"rc_card_{claim_id}")) == ["RC-008"]
    assert (await _state(world, claim_id))[0] == "pending"


async def test_the_first_category_page_has_eight_rows_and_two_turns(db_pool: Pool, tmp_path: Path) -> None:
    """R-K46: page 1 with more than 8 categories has 8 rows, "Más categorías" and "Volver"."""
    world = _World(db_pool, tmp_path, sender=DB_CHATTER)
    _person, claim_id = await _sender_and_claim(world)
    await world.chat.press(f"rc_paid_{claim_id}")
    await world.chat.send("Cinta")
    owner = world.owner_chat("telegram")

    first = await owner.press(f"rc_ok_{claim_id}")

    buttons = first[-1].buttons
    assert len(buttons) == 10
    assert [b.id.startswith("rc_cat_") for b in buttons] == [True] * 8 + [False] * 2
    assert [b.title for b in buttons[-2:]] == ["Más categorías", "Volver"]
    assert buttons[-1].id == f"rc_card_{claim_id}"
