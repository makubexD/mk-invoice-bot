"""The receipts flow from the first question to the last, with the wrong turns a person takes (R-U6 to R-U18).

``ana`` (a database person who holds ``recibos``) is the sender and the owner ``o`` decides. The
claim is what capture left (``test_erp_receipt_users`` covers the photo up to there). Each test reads
the replies and the state they change against ``specs/erp/receipts/spec.md``.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from integration import results_db
from integration.catalog_chat import (
    CHANNELS,
    DB_CHATTER,
    OWNER,
    CatalogChat,
    Channel,
    Replies,
    clean_catalog_chat,  # noqa: F401  autouse once imported
)
from integration.results_chat import _no_results  # noqa: F401  autouse once imported
from integration.test_erp_join_requests import (
    STRANGER,
    _Bot,
    _buttons,
    bot,  # noqa: F401  a fixture
    erp_yaml,  # noqa: F401  a fixture
    owner_prefers,  # noqa: F401  a fixture
)
from integration.test_expenses_container_question import _stub
from integration.test_reimbursement_approval import (
    _World,
    clean_money,  # noqa: F401  autouse once imported
)
from integration.test_reimbursement_channels import _sender_and_claim as _seed
from integration.test_reimbursement_listing import _run
from invoicebot.kernel import store
from invoicebot.kernel.access import Roles
from invoicebot.kernel.readers import SendCheck
from invoicebot.modules.receipts import claims
from invoicebot.modules.receipts.screens import REASON_MAX
from invoicebot.queue.outbox import OutboxRow
from invoicebot.store.db import Pool

pytestmark = pytest.mark.asyncio(loop_scope="session")


def _ids(replies: Replies) -> list[str | None]:
    return [sent.rule_id for sent in replies]


async def _outbox(world: _World, to: str, after: int = 0) -> list[tuple[str | None, str]]:
    """The (rule id, text) rows queued for ``to`` since outbox row ``after``."""
    rows = await world.rows(
        "SELECT payload_json->>'rule_id', payload_json->>'text' FROM outbox WHERE \"to\" = %s AND id > %s"
        " ORDER BY id",
        (to, after),
    )
    return [(row[0], row[1].removeprefix("Recibos\n")) for row in rows]  # the module's title heads each text


async def _mark(world: _World) -> int:
    [(last,)] = await world.rows("SELECT coalesce(max(id), 0) FROM outbox")
    return int(last)


async def _state(world: _World, claim_id: int) -> tuple[str, bool | None, str | None]:
    [row] = await world.rows(
        "SELECT state, paid_by_sender, reason FROM receipts_claims WHERE id = %s", (claim_id,)
    )
    return row[0], row[1], row[2]


async def _sender_and_claim(world: _World) -> tuple[str, int]:
    """``ana`` holds ``recibos`` and has one claim nobody has asked about yet."""
    person, claim_id = await _seed(world)
    async with world.pool.connection() as conn:
        await conn.execute("UPDATE receipts_claims SET asked_at = NULL WHERE id = %s", (claim_id,))
    return person, claim_id


async def _second_claim(world: _World, sender: str, invoice_id: int, numero: str) -> int:
    """Another unanswered claim of ``sender``."""
    claim_id = await world.claim(invoice_id, numero=numero)
    async with world.pool.connection() as conn:
        await conn.execute(
            "UPDATE receipts_claims SET sender = %s, state = 'asking', paid_by_sender = NULL,"
            " reason = NULL, asked_at = NULL WHERE id = %s",
            (sender, claim_id),
        )
    return claim_id


async def _approve(owner: CatalogChat, claim_id: int) -> Replies:
    """Press [Aprobar] and the first category."""
    categories = await owner.press(f"rc_ok_{claim_id}")
    return await owner.press(next(b.id for b in categories[0].buttons if b.id.startswith("rc_cat_")))


def _container_modules(chat: CatalogChat, *, results_on: bool) -> None:
    """Switch on the stub sales and results modules the container question checks (R-W1, R-W6)."""
    chat.add_module("sales", _stub("sales", "vx_"))
    if results_on:
        chat.add_module("results", _stub("results", "rx_"))
    chat.erp_modules["sales"] = {}


async def _container_world(
    db_pool: Pool, tmp_path: Path, *, results_on: bool = True
) -> tuple[_World, CatalogChat, int]:
    """A pending claim of ana, an accepted quotation, and the owner's chat with the modules on."""
    world = _World(db_pool, tmp_path, sender=DB_CHATTER, channel="telegram")
    _container_modules(world.chat, results_on=results_on)
    async with db_pool.connection() as conn:
        await results_db.sale(conn, "COT-2026-014", "100")
    _person, claim_id = await _sender_and_claim(world)
    await world.chat.press(f"rc_paid_{claim_id}")
    await world.chat.send("Cinta")
    owner = world.owner_chat("telegram")
    _container_modules(owner, results_on=results_on)
    return world, owner, claim_id


async def _approve_in(owner: CatalogChat, claim_id: int, title: str) -> Replies:
    """Press [Aprobar], page to the category ``title`` and press it."""
    replies = await owner.press(f"rc_ok_{claim_id}")
    while True:
        found = next((b.id for sent in replies for b in sent.buttons if b.title == title), None)
        if found is not None:
            return await owner.press(found)
        more = next((b.id for sent in replies for b in sent.buttons if b.id.startswith("rc_more_")), None)
        assert more is not None, [b.title for sent in replies for b in sent.buttons]
        replies = await owner.press(more)


async def test_an_old_claim_is_filed_in_the_month_it_is_approved(db_pool: Pool, tmp_path: Path) -> None:
    """E-D499: the expense's month is that of approval, not of the claim."""
    world = _World(db_pool, tmp_path, sender=DB_CHATTER, channel="telegram")
    _, claim_id = await _sender_and_claim(world)
    await _run(world, "ask")
    await world.chat.press(f"rc_notpaid_{claim_id}")
    await world.chat.send("Cinta para el taller")
    async with world.pool.connection() as conn:
        await conn.execute(
            "UPDATE receipts_claims SET created_at = now() - interval '70 days' WHERE id = %s",
            (claim_id,),
        )

    await _approve(world.owner_chat("telegram"), claim_id)

    assert await world.rows(
        "SELECT (e.year, e.month) = (extract(year FROM c.decided_at AT TIME ZONE 'America/Lima')::int,"
        " extract(month FROM c.decided_at AT TIME ZONE 'America/Lima')::int)"
        " FROM expenses_expenses e JOIN receipts_claims c ON c.expense_id = e.id"
    ) == [(True,)]


async def _focus(world: _World, person: str) -> tuple[str, dict[str, object]] | None:
    rows = await world.rows("SELECT step, state FROM k_focus WHERE profile_id = %s", (person,))
    return None if not rows else (rows[0][0], rows[0][1])


@pytest.mark.parametrize("channel", CHANNELS)
async def test_the_whole_flow_with_a_repeat_and_a_change_of_mind(
    db_pool: Pool, tmp_path: Path, channel: Channel
) -> None:
    """R-U9 to R-U13, R-U18: ask, answer twice, one line, file and card, approve, both told."""
    world = _World(db_pool, tmp_path, sender=DB_CHATTER, channel=channel)
    person, claim_id = await _sender_and_claim(world)
    mark = await _mark(world)

    await _run(world, "ask")
    [(rule, text)] = await _outbox(world, person, mark)
    assert rule == "RC-003"
    assert text == "Factura F001-1 de CAJAS EJEMPLO S.A.C. por S/ 45.00. ¿La pagaste tú?"
    await _run(world, "ask")  # nothing is asked twice
    assert len(await _outbox(world, person, mark)) == 1

    first = await world.chat.press(f"rc_notpaid_{claim_id}")
    second = await world.chat.press(f"rc_paid_{claim_id}")  # a change of mind before the line
    assert _ids(first) == _ids(second) == ["RC-006"]
    assert await _state(world, claim_id) == ("asking", True, None)

    mark = await _mark(world)
    sent = await world.chat.send("  Cinta\n  para el   taller ")
    assert _ids(sent)[0] == "RC-007"
    assert await _state(world, claim_id) == ("pending", True, "Cinta para el taller")
    assert await _focus(world, person) is None
    to_owner = await _outbox(world, OWNER, mark)
    assert to_owner[-1][0] == "RC-009"
    assert to_owner[-1][1] == (
        "Ana pide reembolso\nFactura F001-1 de CAJAS EJEMPLO S․A․C․\nTotal: S/ 45.00\n"
        "Para: Cinta para el taller"
    )

    owner = world.owner_chat(channel)
    categories = await owner.press(f"rc_ok_{claim_id}")
    assert _ids(categories) == ["RC-015"]
    mark = await _mark(world)
    done = await owner.press(next(b.id for b in categories[0].buttons if b.id.startswith("rc_cat_")))
    assert _ids(done)[0] == "RC-017"
    told = await _outbox(world, person, mark)
    assert [rule for rule, _ in told] == ["RC-019"]
    assert told[0][1] == "Aprobaron Factura F001-1. Queda pendiente tu reembolso de S/ 45.00."
    assert (await _state(world, claim_id))[0] == "approved"
    assert await world.rows("SELECT count(*) FROM expenses_expenses") == [(1,)]


async def test_a_claim_not_paid_by_the_sender_is_an_ordinary_expense_and_closes(
    db_pool: Pool, tmp_path: Path
) -> None:
    """R-U18: RC-010 card, RC-018 for the admin and RC-020 for the sender, closed at once."""
    world = _World(db_pool, tmp_path, sender=DB_CHATTER)
    person, claim_id = await _sender_and_claim(world)
    await world.chat.press(f"rc_notpaid_{claim_id}")
    mark = await _mark(world)
    await world.chat.send("Para la oficina")
    card = (await _outbox(world, OWNER, mark))[-1]
    assert card[0] == "RC-010"
    assert card[1].startswith("Ana envía un comprobante que no pagó\n")
    owner = world.owner_chat("telegram")
    categories = await owner.press(f"rc_ok_{claim_id}")
    mark = await _mark(world)
    await owner.press(next(b.id for b in categories[0].buttons if b.id.startswith("rc_cat_")))
    assert [rule for rule, _ in await _outbox(world, person, mark)] == ["RC-020"]
    assert (await _state(world, claim_id))[0] == "closed"


async def test_wrong_input_at_the_reason_keeps_the_question_open(db_pool: Pool, tmp_path: Path) -> None:
    """R-U10: empty or too long is asked again; exactly 200 characters is taken."""
    world = _World(db_pool, tmp_path, sender=DB_CHATTER)
    person, claim_id = await _sender_and_claim(world)
    await world.chat.press(f"rc_paid_{claim_id}")

    assert _ids(await world.chat.send("   ")) == ["RC-006"]
    assert _ids(await world.chat.send("x" * (REASON_MAX + 1))) == ["RC-006"]
    assert (await _state(world, claim_id))[0] == "asking"
    assert await _focus(world, person) is not None
    await world.chat.send("x" * REASON_MAX)
    assert await _state(world, claim_id) == ("pending", True, "x" * REASON_MAX)


async def test_a_repeated_message_and_stale_buttons_change_nothing(db_pool: Pool, tmp_path: Path) -> None:
    """Redelivery is dropped; after the line every button of the sender says RC-008."""
    world = _World(db_pool, tmp_path, sender=DB_CHATTER)
    person, claim_id = await _sender_and_claim(world)
    await world.chat.press(f"rc_paid_{claim_id}")
    await world.chat.send("Cinta")
    mark = await _mark(world)
    assert await world.chat.redeliver() == []  # the same update id, as a channel retry
    assert await _mark(world) == mark

    for stale in (f"rc_paid_{claim_id}", f"rc_notpaid_{claim_id}", f"rc_ok_{claim_id}", f"rc_no_{claim_id}"):
        assert _ids(await world.chat.press(stale)) == ["RC-008"], stale
    assert await _state(world, claim_id) == ("pending", True, "Cinta")
    assert await _focus(world, person) is None
    assert await world.rows("SELECT count(*) FROM expenses_expenses") == [(0,)]


async def test_a_button_that_names_nothing_real_says_it_is_settled(db_pool: Pool, tmp_path: Path) -> None:
    """A claim that does not exist, a text for an id, a huge id: RC-008, never a failure."""
    world = _World(db_pool, tmp_path, sender=DB_CHATTER)
    await _sender_and_claim(world)
    for button in ("rc_paid_999999", "rc_paid_x", "rc_show_999999", "rc_cat_1_1", "rc_more_1_x", "rc_no_"):
        assert _ids(await world.chat.press(button)) == ["RC-008"], button
    for button in (
        "rc_show_99999999999999999999",
        "rc_paid_99999999999999999999",
        "rc_ok_99999999999999999999",
        "rc_no_99999999999999999999",
        "rc_more_99999999999999999999_0",
        "rc_more_1_99999999999999999999",
    ):
        assert _ids(await world.chat.press(button)) == ["RC-008"], button


async def test_cancelar_during_the_question_leaves_the_claim_to_be_answered_later(
    db_pool: Pool, tmp_path: Path
) -> None:
    """A command ends the focus; the claim stays asked and /reembolsos offers the buttons again (R-U10)."""
    world = _World(db_pool, tmp_path, sender=DB_CHATTER)
    person, claim_id = await _sender_and_claim(world)
    await world.chat.press(f"rc_paid_{claim_id}")
    await world.chat.send("/cancelar")
    assert await _focus(world, person) is None
    assert (await _state(world, claim_id))[0] == "asking"

    listed = await world.chat.send("/reembolsos")
    assert _ids(listed) == ["RC-027"]
    assert listed[0].buttons[0].id == f"rc_show_{claim_id}"
    [asked] = await world.chat.press(listed[0].buttons[0].id)
    assert asked.rule_id == "RC-003"
    assert [b.id for b in asked.buttons] == [
        f"rc_paid_{claim_id}",
        f"rc_notpaid_{claim_id}",
        f"rc_later_{claim_id}",
    ]
    await world.chat.press(f"rc_paid_{claim_id}")
    assert _ids(await world.chat.send("Cinta"))[0] == "RC-007"


async def test_a_reason_typed_after_the_focus_timed_out_is_not_taken_and_the_buttons_still_work(
    db_pool: Pool, tmp_path: Path
) -> None:
    """R-U10: an answer that comes too late does not submit; the claim can be answered again."""
    world = _World(db_pool, tmp_path, sender=DB_CHATTER)
    _person, claim_id = await _sender_and_claim(world)
    await world.chat.press(f"rc_paid_{claim_id}")
    world.chat.at(datetime.now(UTC) + timedelta(hours=3))
    await world.chat.send("Cinta")
    assert (await _state(world, claim_id))[0] == "asking"

    world.chat.at(datetime.now(UTC) + timedelta(hours=3))
    [asked] = await world.chat.press(f"rc_show_{claim_id}")
    assert asked.rule_id == "RC-003"
    await world.chat.press(f"rc_notpaid_{claim_id}")
    await world.chat.send("Cinta")
    assert await _state(world, claim_id) == ("pending", False, "Cinta")


async def test_the_sender_sees_only_their_own_and_cannot_decide(db_pool: Pool, tmp_path: Path) -> None:
    """R-U6, E-D491: a sender's presses on an admin button or another person's row change nothing."""
    world = _World(db_pool, tmp_path, sender=DB_CHATTER)
    person, claim_id = await _sender_and_claim(world)
    await world.chat.press(f"rc_paid_{claim_id}")
    await world.chat.send("Cinta")
    theirs = await world.claim(2, numero="2")  # marta's, pending

    assert _ids(await world.chat.press(f"rc_ok_{claim_id}")) == ["RC-008"]
    assert _ids(await world.chat.press(f"rc_cat_{claim_id}_1")) == ["RC-008"]
    assert _ids(await world.chat.press(f"rc_no_{claim_id}")) == ["RC-008"]
    assert _ids(await world.chat.press(f"rc_noreason_{claim_id}")) == ["RC-008"]
    assert _ids(await world.chat.press(f"rc_show_{theirs}")) == ["RC-008"]
    assert _ids(await world.chat.press(f"rc_paid_{theirs}")) == ["RC-008"]
    assert (await _state(world, claim_id))[0] == "pending"
    assert (await _state(world, theirs))[0] == "pending"
    listed = await world.chat.send("/reembolsos")
    assert [b.id for b in listed[0].buttons] == [f"rc_show_{claim_id}"]
    [shown] = await world.chat.press(f"rc_show_{claim_id}")
    assert shown.rule_id == "RC-007"  # their own pending claim: "Enviado para aprobación"
    assert await _focus(world, person) is None


async def test_a_sender_without_the_area_is_refused_and_nothing_changes(
    db_pool: Pool, tmp_path: Path
) -> None:
    """R-U7: with ``recibos`` taken away, a press and a typed line are refused; the claim is untouched."""
    world = _World(db_pool, tmp_path, sender=DB_CHATTER)
    person, claim_id = await _sender_and_claim(world)
    await world.chat.press(f"rc_paid_{claim_id}")
    async with world.pool.connection() as conn:
        await conn.execute("DELETE FROM k_grants WHERE profile_id = %s AND area = 'recibos'", (person,))

    typed = await world.chat.send("Cinta")
    assert _ids(typed) == ["K-002"]  # "No tienes acceso a Recibos."
    assert (await _state(world, claim_id))[0] == "asking"
    assert await _focus(world, person) is None  # the focus ended with the refusal (R-K8)
    pressed = await world.chat.press(f"rc_paid_{claim_id}")
    assert _ids(pressed) == ["K-002"]
    command = await world.chat.send("/reembolsos")
    assert _ids(command) == ["K-002"]
    assert await world.rows("SELECT count(*) FROM expenses_expenses") == [(0,)]


async def test_a_claim_sent_before_the_area_was_taken_stays_with_the_admin(
    db_pool: Pool, tmp_path: Path
) -> None:
    """R-U7, E-D503: the admin still approves and the sender (no longer a receipt user) is still told."""
    world = _World(db_pool, tmp_path, sender=DB_CHATTER)
    person, claim_id = await _sender_and_claim(world)
    await world.chat.press(f"rc_paid_{claim_id}")
    await world.chat.send("Cinta")
    async with world.pool.connection() as conn:
        await conn.execute("DELETE FROM k_grants WHERE profile_id = %s AND area = 'recibos'", (person,))
    owner = world.owner_chat("telegram")
    mark = await _mark(world)
    await _approve(owner, claim_id)
    assert [rule for rule, _ in await _outbox(world, person, mark)] == ["RC-019"]
    [row] = await world.rows(
        'SELECT id, channel, "to", payload_json, template, attempts, state FROM outbox'
        ' WHERE "to" = %s AND id > %s',
        (person, mark),
    )
    async with world.pool.connection() as conn:
        assert await SendCheck(Roles(OWNER, frozenset()))(conn, OutboxRow(*row))
    assert (await _state(world, claim_id))[0] == "approved"


async def test_rejecting_with_a_reason_frees_the_document_for_another_try(
    db_pool: Pool, tmp_path: Path
) -> None:
    """R-U14, E-D495: RC-021, then the line; the sender hears RC-023 with it and the buttons are spent."""
    world = _World(db_pool, tmp_path, sender=DB_CHATTER)
    person, claim_id = await _sender_and_claim(world)
    await world.chat.press(f"rc_paid_{claim_id}")
    await world.chat.send("Cinta")
    owner = world.owner_chat("telegram")

    asked = await owner.press(f"rc_no_{claim_id}")
    assert _ids(asked) == ["RC-021"]
    assert asked[0].buttons[0].id == f"rc_noreason_{claim_id}"
    assert _ids(await owner.send("   ")) == ["RC-021"]  # an empty line is asked again
    mark = await _mark(world)
    assert _ids(await owner.send("Está borroso"))[0] == "RC-024"
    assert await _outbox(world, person, mark) == [("RC-023", "Rechazaron Factura F001-1. Está borroso")]
    assert (await _state(world, claim_id))[0] == "rejected"
    assert await _focus(world, OWNER) is None
    assert world.released == [1]
    for stale in (
        f"rc_ok_{claim_id}",
        f"rc_no_{claim_id}",
        f"rc_noreason_{claim_id}",
        f"rc_cat_{claim_id}_1",
    ):
        assert _ids(await owner.press(stale)) == ["RC-008"], stale
    assert world.released == [1]


async def test_the_skip_button_closes_its_own_rejection_question(db_pool: Pool, tmp_path: Path) -> None:
    """The skip button of card A ends the question asked about A; the next line is not a reason."""
    world = _World(db_pool, tmp_path, sender=DB_CHATTER)
    _, claim_id = await _sender_and_claim(world)
    await world.chat.press(f"rc_paid_{claim_id}")
    await world.chat.send("Cinta")
    owner = world.owner_chat("telegram")
    await owner.press(f"rc_no_{claim_id}")

    assert _ids(await owner.press(f"rc_noreason_{claim_id}"))[0] == "RC-024"
    assert await _focus(world, OWNER) is None


async def test_a_second_rejection_question_is_not_closed_by_the_first_ones_skip_button(
    db_pool: Pool, tmp_path: Path
) -> None:
    """The skip button of card A decides A only; the question the admin opened on card B stays open."""
    world = _World(db_pool, tmp_path, sender=DB_CHATTER)
    person, first = await _sender_and_claim(world)
    second = await _second_claim(world, person, 2, "2")
    for claim_id in (first, second):
        await world.chat.press(f"rc_paid_{claim_id}")
        await world.chat.send("Cinta")
    owner = world.owner_chat("telegram")
    await owner.press(f"rc_no_{first}")
    await owner.press(f"rc_no_{second}")

    assert _ids(await owner.press(f"rc_noreason_{first}"))[0] == "RC-024"
    assert (await _state(world, first))[0] == "rejected"
    focus = await _focus(world, OWNER)
    assert focus is not None
    assert focus[1] == {"claim": second}
    assert _ids(await owner.send("Duplicado"))[0] == "RC-024"
    assert (await _state(world, second))[0] == "rejected"


async def test_a_reason_for_a_claim_decided_meanwhile_is_not_applied(db_pool: Pool, tmp_path: Path) -> None:
    """The rejection question of a claim already decided elsewhere ends with RC-008 and no rejection."""
    world = _World(db_pool, tmp_path, sender=DB_CHATTER)
    person, claim_id = await _sender_and_claim(world)
    await world.chat.press(f"rc_paid_{claim_id}")
    await world.chat.send("Cinta")
    owner = world.owner_chat("telegram")
    await owner.press(f"rc_no_{claim_id}")
    async with world.pool.connection() as conn:
        await claims.reject(conn, claim_id)
    mark = await _mark(world)
    assert _ids(await owner.send("tarde")) == ["RC-008"]
    assert await _outbox(world, person, mark) == []
    assert await _focus(world, OWNER) is None


async def test_double_tap_on_a_category_makes_one_expense(db_pool: Pool, tmp_path: Path) -> None:
    """E-D493: the second press finds the claim approved: RC-008, one expense, one message to the sender."""
    world = _World(db_pool, tmp_path, sender=DB_CHATTER)
    person, claim_id = await _sender_and_claim(world)
    await world.chat.press(f"rc_paid_{claim_id}")
    await world.chat.send("Cinta")
    owner = world.owner_chat("telegram")
    categories = await owner.press(f"rc_ok_{claim_id}")
    category = next(b.id for b in categories[0].buttons if b.id.startswith("rc_cat_"))
    mark = await _mark(world)
    first = await owner.press(category)
    again = await owner.press(category)
    assert "RC-017" in _ids(first)
    assert _ids(again) == ["RC-008"]
    assert _ids(await owner.press(f"rc_ok_{claim_id}")) == ["RC-008"]
    assert await world.rows("SELECT count(*) FROM expenses_expenses") == [(1,)]
    assert [rule for rule, _ in await _outbox(world, person, mark)] == ["RC-019"]


async def test_approving_a_container_category_asks_the_question_and_links(
    db_pool: Pool, tmp_path: Path
) -> None:
    """R-W6: after "Aprobado", GA-041 offers the number and "De ninguno"; pressing it links."""
    world, owner, claim_id = await _container_world(db_pool, tmp_path)

    done = await _approve_in(owner, claim_id, "Transporte")

    assert "Aprobado" in done.texts_with("RC-017")[0]
    [question] = [sent for sent in done if sent.rule_id == "GA-041"]
    assert [b.title for b in question.buttons] == ["COT-2026-014", "De ninguno", "Después"]
    answered = await owner.press(next(b.id for b in question.buttons if b.title == "COT-2026-014"))

    assert "COT-2026-014" in answered.texts_with("GA-042")[0]
    assert await world.rows(
        "SELECT ec.container_number FROM expenses_containers ec"
        " JOIN receipts_claims rc ON rc.expense_id = ec.expense_id"
    ) == [("COT-2026-014",)]


async def test_approving_another_category_does_not_ask_a_container(db_pool: Pool, tmp_path: Path) -> None:
    """R-W1, R-W6: a category that is not a container's cost gets no GA-041."""
    world, owner, claim_id = await _container_world(db_pool, tmp_path)

    done = await _approve_in(owner, claim_id, "Combustible")

    assert done.texts_with("RC-017")
    assert not done.texts_with("GA-041")
    assert await world.rows("SELECT count(*) FROM expenses_containers") == [(0,)]


async def test_with_results_off_a_container_category_does_not_ask(db_pool: Pool, tmp_path: Path) -> None:
    """R-W1: with the results module off, a container category gets no GA-041."""
    world, owner, claim_id = await _container_world(db_pool, tmp_path, results_on=False)

    done = await _approve_in(owner, claim_id, "Transporte")

    assert done.texts_with("RC-017")
    assert not done.texts_with("GA-041")
    assert await world.rows("SELECT count(*) FROM expenses_containers") == [(0,)]


async def test_a_second_claim_of_the_same_document_is_flagged_and_cannot_be_approved_twice(
    db_pool: Pool, tmp_path: Path
) -> None:
    """R-U17: the later card names the first sender; approving the first makes the second RC-016."""
    world = _World(db_pool, tmp_path, sender=DB_CHATTER)
    person, first = await _sender_and_claim(world)
    same = await _second_claim(world, person, 2, "1")  # the same F001-1
    for claim_id in (first, same):
        await world.chat.press(f"rc_paid_{claim_id}")
        mark = await _mark(world)
        await world.chat.send("Cinta")
        card = (await _outbox(world, OWNER, mark))[-1]
        assert card[0] == "RC-009"
        if claim_id == same:
            assert card[1].endswith("\nOjo: ya lo envió Ana.")
    owner = world.owner_chat("telegram")
    await _approve(owner, first)
    assert _ids(await owner.press(f"rc_ok_{same}")) == ["RC-016"]
    assert (await _state(world, same))[0] == "pending"
    assert await world.rows("SELECT count(*) FROM expenses_expenses") == [(1,)]


async def test_a_category_not_on_the_list_is_refused(db_pool: Pool, tmp_path: Path) -> None:
    """A category that is not on the list is refused (RC-008) and the claim stays pending."""
    world = _World(db_pool, tmp_path, sender=DB_CHATTER)
    _person, claim_id = await _sender_and_claim(world)
    await world.chat.press(f"rc_paid_{claim_id}")
    await world.chat.send("Cinta")
    owner = world.owner_chat("telegram")
    await owner.press(f"rc_ok_{claim_id}")
    assert _ids(await owner.press(f"rc_cat_{claim_id}_999999")) == ["RC-008"]
    assert _ids(await owner.press(f"rc_cat_{claim_id}_x")) == ["RC-008"]
    assert (await _state(world, claim_id))[0] == "pending"
    assert await world.rows("SELECT count(*) FROM expenses_expenses") == [(0,)]


async def test_the_admin_list_is_empty_then_shows_pending_and_unpaid(db_pool: Pool, tmp_path: Path) -> None:
    """R-U15, RC-026 and RC-028: nothing open, then what waits for approval."""
    world = _World(db_pool, tmp_path, sender=DB_CHATTER)
    _person, claim_id = await _sender_and_claim(world)
    owner = world.owner_chat("telegram")
    assert _ids(await owner.send("/reembolsos")) == ["RC-026"]  # still asking: not the admin's yet
    assert _ids(await world.chat.send("/reembolsos")) == ["RC-027"]
    await world.chat.press(f"rc_paid_{claim_id}")
    await world.chat.send("Cinta")
    listed = await owner.send("/reembolsos")
    assert _ids(listed) == ["RC-028"]
    assert [b.id for b in listed[0].buttons] == [f"rc_show_{claim_id}"]
    shown = await owner.press(f"rc_show_{claim_id}")
    assert _ids(shown)[-1] == "RC-009"


async def test_a_sender_with_nothing_open_hears_so(db_pool: Pool, tmp_path: Path) -> None:
    """RC-026 for a sender with no claim."""
    world = _World(db_pool, tmp_path, sender=DB_CHATTER)
    person = await world.chat.ready()
    async with world.pool.connection() as conn:
        await store.grant(conn, person, "recibos", OWNER, await store.db_now(conn))
    assert _ids(await world.chat.send("/reembolsos")) == ["RC-026"]
    assert _ids(await world.chat.send("reembolsos")) == ["RC-026"]


async def test_an_admin_cannot_decide_a_claim_still_being_asked(db_pool: Pool, tmp_path: Path) -> None:
    """R-U10: nothing reaches the admin before the line is in, so a press on it is RC-008."""
    world = _World(db_pool, tmp_path, sender=DB_CHATTER)
    _, claim_id = await _sender_and_claim(world)
    owner = world.owner_chat("telegram")
    for button in (
        f"rc_ok_{claim_id}",
        f"rc_no_{claim_id}",
        f"rc_noreason_{claim_id}",
        f"rc_show_{claim_id}",
    ):
        assert _ids(await owner.press(button)) == ["RC-008"], button
    assert await _state(world, claim_id) == ("asking", None, None)
    assert await _focus(world, OWNER) is None


async def test_text_with_braces_and_a_slash_is_a_plain_reason_or_a_home(
    db_pool: Pool, tmp_path: Path
) -> None:
    """A reason is data: braces reach the card as typed; a ``/`` line is a command, never the reason."""
    world = _World(db_pool, tmp_path, sender=DB_CHATTER)
    _person, claim_id = await _sender_and_claim(world)
    await world.chat.press(f"rc_paid_{claim_id}")
    assert _ids(await world.chat.send("/nada"))[0] == "RC-027"
    assert (await _state(world, claim_id))[0] == "asking"
    mark = await _mark(world)
    await world.chat.send("Cinta {aviso} {0} %s")
    card = (await _outbox(world, OWNER, mark))[-1]
    assert card[0] == "RC-009"
    assert "Para: Cinta {aviso} {0} %s" in card[1]


@pytest.mark.parametrize("decision", ["approve", "reject"])
async def test_a_sender_removed_meanwhile_does_not_stop_the_decision(
    db_pool: Pool, tmp_path: Path, decision: str
) -> None:
    """Claims of a removed person stay with the admin (R-U7): the decision still lands."""
    world = _World(db_pool, tmp_path, sender=DB_CHATTER)
    person, claim_id = await _sender_and_claim(world)
    await world.chat.press(f"rc_paid_{claim_id}")
    await world.chat.send("Cinta")
    async with world.pool.connection() as conn:
        await conn.execute("DELETE FROM k_grants WHERE profile_id = %s", (person,))
        await conn.execute("DELETE FROM k_people WHERE profile_id = %s", (person,))
    owner = world.owner_chat("telegram")
    if decision == "approve":
        await _approve(owner, claim_id)
        assert (await _state(world, claim_id))[0] == "approved"
    else:
        await owner.press(f"rc_no_{claim_id}")
        await owner.press(f"rc_noreason_{claim_id}")
        assert (await _state(world, claim_id))[0] == "rejected"


async def test_a_stranger_let_in_with_only_recibos_is_told_the_receipts_are_not_ready_while_the_module_is_off(
    bot: _Bot,  # noqa: F811  the imported fixture
) -> None:
    """R-U1, R-U2, E-D241: the owner approves a request with only Recibos; K-019 until the module is on."""
    await bot.telegram()
    await bot.press((await _buttons(bot))["Aprobar"])
    await bot.press("ad_choose_recibos")
    await bot.press("ad_done")

    [(profile_id,)] = await bot.rows("SELECT profile_id FROM k_people WHERE telegram_user_id = %s", STRANGER)
    assert await bot.rows("SELECT area FROM k_grants WHERE profile_id = %s", profile_id) == [("recibos",)]
    assert [p["rule_id"] for p in await bot.queued(profile_id)][-1:] == ["K-019"]
    await bot.telegram(text="hola")
    assert [p["rule_id"] for p in await bot.queued(profile_id)][-1] == "K-019"


async def test_a_stale_more_categories_button_never_leaves_a_question_without_answers(
    db_pool: Pool, tmp_path: Path
) -> None:
    """A "Más categorías" press past the end of the list is RC-008, not RC-015 with no category to pick."""
    world = _World(db_pool, tmp_path, sender=DB_CHATTER)
    _person, claim_id = await _sender_and_claim(world)
    await world.chat.press(f"rc_paid_{claim_id}")
    await world.chat.send("Cinta")
    owner = world.owner_chat("telegram")
    await owner.press(f"rc_ok_{claim_id}")

    assert _ids(await owner.press(f"rc_more_{claim_id}_999")) == ["RC-008"]
    assert (await _state(world, claim_id))[0] == "pending"


async def test_a_later_category_page_has_volver_to_the_first_page(db_pool: Pool, tmp_path: Path) -> None:
    """R-K45: RC-015 page 2 has "Volver" to page 1, and no page has over 10 rows."""
    world = _World(db_pool, tmp_path, sender=DB_CHATTER)
    _person, claim_id = await _sender_and_claim(world)
    await world.chat.press(f"rc_paid_{claim_id}")
    await world.chat.send("Cinta")
    owner = world.owner_chat("telegram")

    first = await owner.press(f"rc_ok_{claim_id}")
    later = await owner.press(next(b.id for b in first[0].buttons if b.title == "Más categorías"))
    back = await owner.press(next(b.id for b in later[0].buttons if b.title == "Volver"))

    _prove_turns(first, later, back)


def _prove_turns(first: Replies, later: Replies, back: Replies) -> None:
    """Prove "Más", then "Volver", turn the RC-015 category list between pages two and one (R-K45)."""
    assert len(first[-1].buttons) <= 10
    assert _ids(first) == ["RC-015"]
    assert len(later[-1].buttons) <= 10
    assert [b.title for b in later[-1].buttons][-1] == "Volver"
    assert [b.title for b in first[-1].buttons][-2:] == ["Más categorías", "Volver"]
    assert all(b.id not in {other.id for other in first[-1].buttons} for b in later[-1].buttons[:-1])
    assert _ids(back) == ["RC-015"]
    assert [b.id for b in back[-1].buttons] == [b.id for b in first[-1].buttons]
