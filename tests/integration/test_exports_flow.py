"""One container from the accepted quotation to the filed guide, on both channels (E6a)."""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path

import pytest

from integration.catalog_chat import (
    Channel,
    Replies,
    Sent,
    clean_catalog_chat,  # noqa: F401  autouse once imported
)
from integration.expenses_fakes import FakeReader
from integration.exports_chat import (
    accepted_quote,
    add_branch,
    add_supplier,
    clean_exports,  # noqa: F401  autouse once imported
    exports_chat,
)
from integration.purchases_chat import clean_purchases  # noqa: F401  autouse once imported
from integration.sales_chat import sales_deps, with_data_dir
from invoicebot.kernel.files import FileText
from invoicebot.modules.exports import records
from invoicebot.store.db import Pool

pytestmark = pytest.mark.asyncio(loop_scope="session")

_PDF = b"%PDF-1.4 guide"


def _one(replies: Replies, text_id: str) -> Sent:
    [message] = [reply for reply in replies if reply.rule_id == text_id]
    return message


@pytest.mark.parametrize("channel", ["telegram", "whatsapp"])
async def test_a_container_goes_from_confirmation_to_its_guide(
    db_pool: Pool, tmp_path: Path, channel: Channel
) -> None:
    """R-E6, R-E11, R-E13, R-E17: confirm, place, booking, unit and guide, each from the last."""
    reader = FakeReader({_PDF: FileText("EG07-12 ABCU1234567 AAA-111")})
    deps = replace(with_data_dir(sales_deps(), tmp_path), reader=reader)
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
