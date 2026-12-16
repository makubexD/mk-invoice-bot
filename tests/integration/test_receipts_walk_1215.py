"""A walk of the receipts module through its wrong turns (R-U6 to R-U18), on top of ``test_receipts_flow``.

``ana`` (a database person who holds ``recibos``) sends, the owner ``o`` decides. Every test names the
requirement it proves.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from integration.catalog_chat import (
    DB_CHATTER,
    OWNER,
    clean_catalog_chat,  # noqa: F401  autouse once imported
)
from integration.test_erp_join_requests import (
    bot,  # noqa: F401  a fixture
    erp_yaml,  # noqa: F401  a fixture
    owner_prefers,  # noqa: F401  a fixture
)
from integration.test_receipts_flow import (
    _approve,
    _focus,
    _ids,
    _second_claim,
    _sender_and_claim,
    _state,
)
from integration.test_reimbursement_approval import (
    _World,
    clean_money,  # noqa: F401  autouse once imported
)
from invoicebot.kernel import store
from invoicebot.store.db import Pool

pytestmark = pytest.mark.asyncio(loop_scope="session")


async def _submitted(world: _World, claim_id: int, reason: str = "Cinta", *, paid: bool = True) -> None:
    await world.chat.press(f"rc_{'paid' if paid else 'notpaid'}_{claim_id}")
    await world.chat.send(reason)


async def test_a_reject_question_answered_after_its_timeout_is_not_taken(
    db_pool: Pool, tmp_path: Path
) -> None:
    """R-U14: a late line rejects nothing; the claim stays pending and both buttons still work."""
    world = _World(db_pool, tmp_path, sender=DB_CHATTER)
    _person, claim_id = await _sender_and_claim(world)
    await _submitted(world, claim_id)
    owner = world.owner_chat("telegram")
    assert _ids(await owner.press(f"rc_no_{claim_id}")) == ["RC-021"]

    owner.at(datetime.now(UTC) + timedelta(hours=3))
    await owner.send("No es de la empresa")
    assert (await _state(world, claim_id))[0] == "pending"

    owner.at(datetime.now(UTC) + timedelta(hours=3))
    assert _ids(await owner.press(f"rc_no_{claim_id}")) == ["RC-021"]
    assert _ids(await owner.press(f"rc_noreason_{claim_id}")) == ["RC-024", "RC-023"]
    assert (await _state(world, claim_id))[0] == "rejected"


async def test_an_approval_leaves_another_modules_open_question_alone(db_pool: Pool, tmp_path: Path) -> None:
    """R-U13, R-K8: only this module's rejection question is ended by an approval press."""
    world = _World(db_pool, tmp_path, sender=DB_CHATTER)
    _person, claim_id = await _sender_and_claim(world)
    await _submitted(world, claim_id)
    owner = world.owner_chat("telegram")
    await owner.ready()
    async with world.pool.connection() as conn:
        await store.set_focus(conn, OWNER, "catalog", "reject", {"claim": claim_id}, datetime.now(UTC))

    assert _ids(await _approve(owner, claim_id)) == ["RC-017", "RC-019"]

    assert await _focus(world, OWNER) == ("reject", {"claim": claim_id})


async def test_answering_a_second_claim_moves_the_question_and_leaves_the_first_open(
    db_pool: Pool, tmp_path: Path
) -> None:
    """R-U10, E-D500: the line goes to the claim last answered; the other is offered again in /reembolsos."""
    world = _World(db_pool, tmp_path, sender=DB_CHATTER)
    person, first = await _sender_and_claim(world)
    second = await _second_claim(world, person, 7, "7")
    await world.chat.press(f"rc_paid_{first}")
    assert _ids(await world.chat.press(f"rc_notpaid_{second}")) == ["RC-006"]

    assert _ids(await world.chat.send("Para la otra"))[0] == "RC-007"

    assert (await _state(world, first))[0] == "asking"
    assert await _state(world, second) == ("pending", False, "Para la otra")
    assert await _focus(world, person) is None
    listed = await world.chat.send("/reembolsos")
    assert [b.id for b in listed[0].buttons] == [f"rc_show_{first}", f"rc_show_{second}"]
    assert _ids(await world.chat.press(f"rc_show_{first}")) == ["RC-003"]


@pytest.mark.parametrize(
    "button",
    [
        "rc_paid_0",
        "rc_paid_-1",
        "rc_paid_ {id}",
        "rc_paid_{id}_1",
        "rc_paid_{id}x",
        "rc_show_{id}_2",
        "rc_cat__1",
        "rc_cat_{id}_",
        "rc_cat_{id}_-1",
        "rc_more_{id}_-9",
        "rc_noreason_x",
    ],
)
async def test_a_malformed_button_id_is_settled_never_a_failure(
    db_pool: Pool, tmp_path: Path, button: str
) -> None:
    """R-U6, R-U13: a button id that is not ``action_<number>`` changes nothing and says RC-008."""
    world = _World(db_pool, tmp_path, sender=DB_CHATTER)
    _person, claim_id = await _sender_and_claim(world)
    asking = button.startswith("rc_paid")  # the sender's paid answer only counts while the claim asks
    if not asking:
        await _submitted(world, claim_id)
    owner = world.owner_chat("telegram")
    chat = owner if button.startswith(("rc_cat", "rc_more", "rc_noreason")) else world.chat

    assert _ids(await chat.press(button.format(id=claim_id))) == ["RC-008"]

    assert await _state(world, claim_id) == (("asking", None, None) if asking else ("pending", True, "Cinta"))


@pytest.mark.parametrize("button", ["rc_zzz_1", "rc_"])
async def test_an_unknown_action_of_the_module_opens_the_list(
    db_pool: Pool, tmp_path: Path, button: str
) -> None:
    """R-U6: a button the module does not know is answered with the person's own list."""
    world = _World(db_pool, tmp_path, sender=DB_CHATTER)
    _person, claim_id = await _sender_and_claim(world)

    [listed] = await world.chat.press(button)

    assert listed.rule_id == "RC-027"
    assert [b.id for b in listed.buttons] == [f"rc_show_{claim_id}"]


@pytest.mark.parametrize(
    ("state", "paid", "sender_sees", "owner_sees"),
    [
        ("asking", None, ["RC-003"], ["RC-008"]),
        ("pending", True, ["RC-007"], ["RC-037", "RC-009"]),
        ("closed", False, ["RC-008"], ["RC-008"]),
        ("rejected", True, ["RC-008"], ["RC-008"]),
    ],
)
async def test_a_list_row_opens_what_the_claim_is_in_for_each_viewer(
    db_pool: Pool,
    tmp_path: Path,
    state: str,
    paid: bool | None,
    sender_sees: list[str],
    owner_sees: list[str],
) -> None:
    """R-U6, R-U10, R-U15: an admin sees the card of a pending claim, the sender what was asked or sent."""
    world = _World(db_pool, tmp_path, sender=DB_CHATTER)
    _person, claim_id = await _sender_and_claim(world)
    async with world.pool.connection() as conn:
        await conn.execute(
            "UPDATE receipts_claims SET state = %s, paid_by_sender = %s, reason = 'Cinta' WHERE id = %s",
            (state, paid, claim_id),
        )
    owner = world.owner_chat("telegram")

    assert _ids(await world.chat.press(f"rc_show_{claim_id}")) == sender_sees
    assert _ids(await owner.press(f"rc_show_{claim_id}")) == owner_sees


@pytest.mark.parametrize("vendor", ["www.cajas.com.pe", "   "])
async def test_a_vendor_name_with_nothing_to_show_is_added_under_its_ruc(
    db_pool: Pool, tmp_path: Path, vendor: str
) -> None:
    """R-U13, R-I5: a name that is only a link or blanks must not add a vendor with an empty name."""
    world = _World(db_pool, tmp_path, sender=DB_CHATTER)
    _person, claim_id = await _sender_and_claim(world)
    await _submitted(world, claim_id)
    async with world.pool.connection() as conn:
        await conn.execute("UPDATE receipts_claims SET vendor = %s WHERE id = %s", (vendor, claim_id))
    [(ruc,)] = await world.rows("SELECT ruc FROM receipts_claims WHERE id = %s", (claim_id,))

    assert _ids(await _approve(world.owner_chat("telegram"), claim_id)) == ["RC-017", "RC-019"]

    assert await world.rows("SELECT short_name, ruc FROM catalog_parties") == [(ruc, ruc)]
