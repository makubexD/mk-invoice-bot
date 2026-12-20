"""One container from the accepted quotation to the DAM that closes it, on both channels (E6)."""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path

import pytest

from integration import test_exports_mail_send as sending
from integration.catalog_chat import (
    OWNER,
    CatalogChat,
    Channel,
    Replies,
    Sent,
    clean_catalog_chat,  # noqa: F401  autouse once imported
)
from integration.expenses_fakes import FakeFolders, FakeReader, NewFileSheets
from integration.exports_chat import (
    accepted_quote,
    add_branch,
    add_supplier,
    clean_exports,  # noqa: F401  autouse once imported
    exports_chat,
    sent,
)
from integration.purchases_chat import clean_purchases  # noqa: F401  autouse once imported
from integration.sales_chat import OPERATIONS, sales_deps, with_data_dir
from integration.test_exports_invoice_chat import _matching
from integration.test_exports_mail_send import Reply
from integration.test_exports_packing_file import seller  # noqa: F401  autouse once imported
from invoicebot.kernel.files import FileText
from invoicebot.modules.exports import bl, documents, records
from invoicebot.modules.exports.audit import By
from invoicebot.store.db import Pool

pytestmark = pytest.mark.asyncio(loop_scope="session")

_PDF = b"%PDF-1.4 guide"
_TICKET = b"%PDF-1.4 ticket"
_XML = b"<Invoice/>"
_BL = b"%PDF-1.4 bl draft"
_DAM = b"%PDF-1.4 dam"
reply = sending.reply  # its fixture: an operation linked by the forwarder's first mail


def _one(replies: Replies, text_id: str) -> Sent:
    [message] = [reply for reply in replies if reply.rule_id == text_id]
    return message


async def _documents_to_closed(chat: CatalogChat, pool: Pool, op: int, files: dict[bytes, FileText]) -> None:
    """Ticket, packing list, invoice, sending, BL, sailing and DAM (R-E21 to R-E30)."""
    _one(await chat.press(f"emb_ticket_{op}"), "EM-017")
    weighed = _one(await chat.send_file("ticket.pdf", "application/pdf", _TICKET), "EM-041")
    await chat.press(weighed.buttons[0].id)
    listed = _one(await chat.send("0.5"), "EM-045")
    await chat.press(listed.buttons[0].id)

    files[_XML] = await _matching(pool, op)
    data = _one(await chat.press(f"emb_invoice_{op}"), "EM-047")
    _one(await chat.press(data.buttons[0].id), "EM-017")
    _one(await chat.send_file("factura.xml", "application/xml", _XML), "EM-048")

    to_send = _one(await chat.press(f"emb_open_{op}"), "EM-011")
    forwarder = _one(await chat.press(to_send.buttons[0].id), "EM-053")
    await chat.press(forwarder.buttons[0].id)

    _one(await chat.press(f"emb_kind_{op}_bl_draft"), "EM-017")
    draft = _one(await chat.send_file("bl.pdf", "application/pdf", _BL), "EM-055")
    _one(await chat.press(draft.buttons[0].id), "EM-058")

    sailing_day = datetime(2027, 1, 20, 17, 0, tzinfo=UTC)  # "14/01" is past on any day the test runs
    chat.at(sailing_day)
    _one(await chat.press(f"emb_sail_{op}"), "EM-060")
    chat.at(sailing_day)
    await chat.send("14/01\nNave Ejemplo\n02/02")
    _one(await chat.press(f"emb_kind_{op}_dam"), "EM-017")
    asked = _one(await chat.send_file("dam.pdf", "application/pdf", _DAM), "EM-069")
    _one(await chat.press(asked.buttons[0].id), "EM-061")


@pytest.mark.parametrize("channel", ["telegram", "whatsapp"])
async def test_a_container_goes_from_confirmation_to_closed(
    db_pool: Pool, tmp_path: Path, channel: Channel
) -> None:
    """R-E6, R-E11, R-E13, R-E17, R-E21 to R-E30: every step to closing, each from the last."""
    files = {
        _PDF: FileText("EG07-12 ABCU1234567 AAA-111"),
        _TICKET: FileText("ABCU1234567 Peso Neto 22,100 kg"),
        _BL: FileText("PORT OF LOADING: CALLAO"),
        _DAM: FileText(""),
    }
    deps = sales_deps(FakeFolders(OPERATIONS), NewFileSheets())
    deps = replace(with_data_dir(deps, tmp_path), reader=FakeReader(files))
    chat = exports_chat(db_pool, tmp_path, channel, deps=deps)
    branch_id = await add_branch(db_pool, await add_supplier(db_pool, "Rosa Ejemplo"), "Almacén Ejemplo")
    quote_id = await accepted_quote(db_pool, "COT-2027-001")

    await chat.press(f"emb_ok_{quote_id}")
    async with db_pool.connection() as conn:
        operation = await records.live_operation(conn, quote_id)
    assert operation is not None
    op = operation.id
    contacts = _one(await chat.press(f"emb_at_{op}_{branch_id}"), "EM-010")
    await chat.press(contacts.buttons[0].id)

    await chat.press(f"emb_load_{op}")
    await chat.send("abc90000002")
    await chat.press(f"emb_hc_{op}")
    await chat.send("14/01")
    await chat.press(f"emb_usual_{op}")
    notice = _one(await chat.send("Valencia"), "EM-018")
    await chat.press(notice.buttons[0].id)

    _one(await chat.press(f"emb_unit_{op}"), "EM-020")
    shown = _one(await chat.send("Contenedor: ABCU1234567\nPlaca: AAA-111"), "EM-019")
    await chat.press(shown.buttons[0].id)

    _one(await chat.press(f"emb_kind_{op}_guide"), "EM-017")
    saved = _one(await chat.send_file("guia.pdf", "application/pdf", _PDF), "EM-025")
    card = _one(await chat.press(f"emb_open_{op}"), "EM-011")

    assert "EG07-00000012" in saved.text
    for done in ("✓ Carga", "✓ Unidad", "✓ Guía de remisión"):
        assert done in card.text
    await _documents_to_closed(chat, db_pool, op, files)
    async with db_pool.connection() as conn:
        closed = await records.get_operation(conn, op)
    assert closed is not None
    assert closed.state == "closed"


async def test_a_booking_goes_from_the_first_mail_to_the_approved_bl(reply: Reply) -> None:
    """R-E31, R-E32, R-E34: linked by its first mail, then dated, documented and approved by mail."""
    chat, op = reply.rig.chat, reply.operation.id
    await reply.rig.arrives("t1", "Re", body="La carga es el 5 de marzo a las 19hr", recipients=())
    offered = (await sent(reply.rig.pool, "EM-072"))[-1]
    await chat.press(offered.buttons[0].id)

    forwarder = _one(await chat.press(f"emb_send_{op}"), "EM-053")
    shown = _one(await chat.press(forwarder.buttons[0].id), "EM-077")
    await chat.press(shown.buttons[0].id)

    async with reply.rig.pool.connection() as conn:
        checks = {"file": 1, "rows": [{"label": "Cajas", "expected": "10", "mark": "✓"}]}
        by = By(OWNER, datetime.now(UTC))
        await documents.save(conn, by, reply.operation, {"bl_checks": checks})
    approved = _one(await chat.press(f"emb_blok_{bl.draft_arg(op, checks)}"), "EM-058")
    shown = _one(await chat.press(approved.buttons[0].id), "EM-077")
    await chat.press(shown.buttons[0].id)

    assert [d.thread_id for d in reply.rig.mail.sent] == ["t1", "t1"]
    assert reply.rig.mail.sent[1].body.startswith("Estimados, conforme con el borrador del BL.")
    async with reply.rig.pool.connection() as conn:
        noted = await documents.get(conn, op)
        operation = await records.get_operation(conn, op)
    assert noted.sent_at is not None
    assert noted.bl_approved_at is not None
    assert operation is not None
    assert operation.load_date is not None
