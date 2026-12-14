"""The "Recibos (19)" script of ``docs/manual/live-run.md``, played on the fake channels (E9).

``ana`` holds only ``recibos``; the owner ``o`` approves. Steps 1, 2, 15, 16 and 18 go through the
Telegram webhook and capture's own jobs; the others start from the claim capture left. Step 19's "Permisos"
screen belongs to the /admin walk, so only its effect is played. Menu entries, the real photo, Drive
and Sheets are [manual] in the script.
"""

from __future__ import annotations

from decimal import Decimal
from pathlib import Path

import httpx
import pytest

from integration.catalog_chat import (
    DB_CHATTER,
    OWNER,
    clean_catalog_chat,  # noqa: F401  autouse once imported
)
from integration.test_erp_receipt_users import (
    DELIVER_STEP,
    EXTRACT_STEP,
    ROUTE_STEP,
    _App,
    _build,
    _claims,
    _handlers,
    _offline,
    _read_receipt,
    _run,
    _to_filing,
    app,  # noqa: F401  a fixture
)
from integration.test_expenses_channels import PROOF
from integration.test_receipts_flow import (
    _approve,
    _ids,
    _mark,
    _outbox,
    _second_claim,
    _sender_and_claim,
    _state,
)
from integration.test_reimbursement_approval import (
    _World,
    clean_money,  # noqa: F401  autouse once imported
)
from integration.test_reimbursement_listing import _run as _periodic
from invoicebot.store.db import Pool

pytestmark = pytest.mark.asyncio(loop_scope="session")


async def test_help_then_a_photo_becomes_the_question(app: _App, tmp_path: Path) -> None:  # noqa: F811
    """live-run #1-#2: K-018, then the company's factura is read and RC-003 asks who paid."""
    await app.send(text="/ayuda")
    [(rule, text)] = await app.replies()
    assert rule == "K-018"
    assert "Envíame la foto o el PDF de tu comprobante a nombre de la empresa." in text

    invoice_id = await _read_receipt(app, tmp_path, app.cfg.owner.ruc)
    async with httpx.AsyncClient(transport=httpx.MockTransport(_offline)) as http:
        handlers = _handlers(app, tmp_path, http, [])
        await _to_filing(app, handlers, invoice_id)
        await _run(app, handlers, invoice_id, DELIVER_STEP)

    assert len(await _claims(app)) == 1


async def test_a_document_to_another_buyer_asks_nothing(app: _App, tmp_path: Path) -> None:  # noqa: F811
    """live-run #15: capture refuses it (R-U4); no claim, so no RC-003."""
    invoice_id = await _read_receipt(app, tmp_path, app.cfg.work.ruc)
    async with httpx.AsyncClient(transport=httpx.MockTransport(_offline)) as http:
        handlers = _handlers(app, tmp_path, http, [])
        await _run(app, handlers, invoice_id, EXTRACT_STEP)
        await _run(app, handlers, invoice_id, ROUTE_STEP)

    assert await _claims(app) == []
    assert "RC-003" not in [rule for rule, _ in await app.replies()]


async def test_ventas_while_it_is_off_gets_the_help(app: _App) -> None:  # noqa: F811
    """live-run #16: with Ventas not turned on yet, /ventas is just another text (R-U3)."""
    await app.send(text="/ventas")

    assert [rule for rule, _ in await app.replies()] == ["K-018"]


async def test_with_receipts_off_the_sender_is_told(db_pool: Pool, tmp_path: Path) -> None:
    """live-run #18: K-019."""
    async for off in _build(db_pool, tmp_path, "enabled: [admin]\n", "recibos"):
        await off.send(text="hola")

        [(rule, text)] = await off.replies()
        assert rule == "K-019"
        assert "Los recibos todavía no están listos. Avísale a quien te invitó." in text


async def test_from_the_question_to_the_repayment(db_pool: Pool, tmp_path: Path) -> None:
    """live-run #2-#11 and #17: paid by the sender, approved, repaid from the expense."""
    world = _World(db_pool, tmp_path, sender=DB_CHATTER)
    person, claim_id = await _sender_and_claim(world)
    mark = await _mark(world)
    await _periodic(world, "ask")
    [(rule, _)] = await _outbox(world, person, mark)
    assert rule == "RC-003"  # 2

    [asked] = await world.chat.press(f"rc_paid_{claim_id}")
    assert asked.rule_id == "RC-006"  # 3
    mark = await _mark(world)
    assert _ids(await world.chat.send("Cinta para el taller"))[0] == "RC-007"  # 4
    queued = await world.rows(
        'SELECT payload_json::text FROM outbox WHERE "to" = %s AND id > %s ORDER BY id', (OWNER, mark)
    )
    assert '"filename": "1.jpg"' in queued[0][0]  # 5: the file comes with the card
    card = (await _outbox(world, OWNER, mark))[-1]
    assert card[0] == "RC-009"  # 5
    assert "Para: Cinta para el taller" in card[1]
    assert _ids(await world.chat.press(f"rc_paid_{claim_id}")) == ["RC-008"]  # 17

    owner = world.owner_chat("telegram")
    [categories] = await owner.press(f"rc_ok_{claim_id}")
    assert categories.rule_id == "RC-015"  # 6
    mark = await _mark(world)
    done = await owner.press(next(b.id for b in categories.buttons if b.id.startswith("rc_cat_")))
    assert done[0].rule_id == "RC-017"  # 7
    assert "Por reembolsar a Ana" in done[0].text
    assert [rule for rule, _ in await _outbox(world, person, mark)] == ["RC-019"]
    assert await world.rows("SELECT kind FROM expenses_documents") == [("invoice",)]  # 8
    assert await world.rows("SELECT count(*) FROM expenses_book_rows") == [(0,)]

    [listed] = await owner.send("/reembolsos")
    assert listed.rule_id == "RC-028"  # 9
    assert [b.description for b in listed.buttons] == ["Por reembolsar"]
    [owed] = await owner.press(listed.buttons[0].id)
    assert owed.rule_id == "RC-032"
    assert "Paga desde el gasto, con el comprobante de la transferencia." in owed.text
    assert [b.title for b in owed.buttons] == ["Registrar pago"]

    [shown] = await owner.press(owed.buttons[0].id)  # 10: the expense's card
    await owner.press(next(b.id for b in shown.buttons if b.title == "Registrar pago"))
    await owner.send_file("proof.jpg", "image/jpeg", PROOF)
    await owner.send("45")  # neither amount nor date is read from the synthetic proof
    [account] = await owner.send("08/12/2026")
    assert account.rule_id == "GA-005"
    paid = await owner.press(account.buttons[0].id)
    assert paid[0].rule_id == "GA-015"
    assert await world.rows("SELECT amount FROM expenses_payments") == [(Decimal("45.00"),)]
    assert await world.rows("SELECT count(*) FROM expenses_book_rows") == [(1,)]

    [repaid] = await _periodic(world, "repaid")
    assert repaid.rule_id == "RC-025"  # 11
    assert _ids(await world.chat.send("/reembolsos")) == ["RC-026"]
    assert (await _state(world, claim_id))[0] == "closed"


async def test_rejected_then_sent_again(db_pool: Pool, tmp_path: Path) -> None:
    """live-run #12: RC-021 with "Sin motivo", RC-024, RC-023; nothing is filed."""
    world = _World(db_pool, tmp_path, sender=DB_CHATTER)
    person, claim_id = await _sender_and_claim(world)
    await world.chat.press(f"rc_paid_{claim_id}")
    await world.chat.send("Cinta")
    owner = world.owner_chat("telegram")

    [why] = await owner.press(f"rc_no_{claim_id}")
    assert why.rule_id == "RC-021"
    assert [b.title for b in why.buttons] == ["Sin motivo"]
    mark = await _mark(world)
    assert _ids(await owner.send("No corresponde"))[0] == "RC-024"

    [(rule, text)] = await _outbox(world, person, mark)
    assert rule == "RC-023"
    assert "No corresponde" in text
    assert await world.rows("SELECT count(*) FROM expenses_expenses") == [(0,)]


async def test_not_paid_by_the_sender_closes_with_no_repayment(db_pool: Pool, tmp_path: Path) -> None:
    """live-run #13: RC-010, RC-018 and RC-020."""
    world = _World(db_pool, tmp_path, sender=DB_CHATTER)
    person, claim_id = await _sender_and_claim(world)
    await world.chat.press(f"rc_notpaid_{claim_id}")
    mark = await _mark(world)
    await world.chat.send("Para la oficina")
    assert (await _outbox(world, OWNER, mark))[-1][0] == "RC-010"

    owner = world.owner_chat("telegram")
    [categories] = await owner.press(f"rc_ok_{claim_id}")
    mark = await _mark(world)
    done = await owner.press(next(b.id for b in categories.buttons if b.id.startswith("rc_cat_")))

    assert done[0].rule_id == "RC-018"
    assert [rule for rule, _ in await _outbox(world, person, mark)] == ["RC-020"]


async def test_the_same_document_again_is_flagged_and_refused(db_pool: Pool, tmp_path: Path) -> None:
    """live-run #14: the card warns with RC-011, and "Aprobar" is refused with RC-016."""
    world = _World(db_pool, tmp_path, sender=DB_CHATTER)
    person, claim_id = await _sender_and_claim(world)
    await world.chat.press(f"rc_paid_{claim_id}")
    await world.chat.send("Cinta")
    owner = world.owner_chat("telegram")
    await _approve(owner, claim_id)

    again = await _second_claim(world, person, 2, numero="1")
    await world.chat.press(f"rc_paid_{again}")
    mark = await _mark(world)
    await world.chat.send("Cinta")
    card = await _outbox(world, OWNER, mark)
    assert card[-1][0] == "RC-009"
    assert "Ojo: ya lo envió Ana." in card[-1][1]

    refused = await owner.press(f"rc_ok_{again}")
    assert "RC-016" in _ids(refused)


async def test_cancel_and_the_area_taken_away(db_pool: Pool, tmp_path: Path) -> None:
    """live-run #19 and a /cancelar: the claim already sent stays with the admin (R-U7)."""
    world = _World(db_pool, tmp_path, sender=DB_CHATTER)
    person, claim_id = await _sender_and_claim(world)
    await world.chat.press(f"rc_paid_{claim_id}")
    await world.chat.send("/cancelar")
    assert (await _state(world, claim_id))[0] == "asking"
    await world.chat.press(f"rc_paid_{claim_id}")
    await world.chat.send("Cinta")

    async with db_pool.connection() as conn:
        await conn.execute("DELETE FROM k_grants WHERE profile_id = %s AND area = 'recibos'", (person,))

    assert _ids(await world.chat.send("/reembolsos")) == ["K-002"]
    owner = world.owner_chat("telegram")
    [listed] = await owner.send("/reembolsos")
    assert [b.description for b in listed.buttons] == ["Por aprobar"]
