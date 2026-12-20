""" "Hacer guía" and the check of its PDF (R-E15, R-E17), against real Postgres."""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path

import pytest

from integration.catalog_chat import (
    CatalogChat,
    Channel,
    Replies,
    Sent,
    clean_catalog_chat,  # noqa: F401  autouse once imported
)
from integration.expenses_fakes import FakeReader, NewFileSheets
from integration.exports_chat import (
    accepted_quote,
    add_branch,
    add_supplier,
    approve_bl,
    bl_approved_at,
    clean_exports,  # noqa: F401  autouse once imported
    exports_chat,
)
from integration.purchases_chat import clean_purchases  # noqa: F401  autouse once imported
from integration.sales_chat import sales_deps, with_data_dir
from invoicebot.kernel import store
from invoicebot.kernel.files import FileText
from invoicebot.modules.exports import records
from invoicebot.modules.exports.audit import By
from invoicebot.store.db import Pool

pytestmark = pytest.mark.asyncio(loop_scope="session")

_PDF = b"%PDF-1.4 guide"
_UNIT = {
    "dam": "118-2027-40-012345",
    "container": "ABCU1234567",
    "carrier_name": "Transportes Ejemplo",
    "carrier_ruc": "20000000001",
    "driver_name": "Juan Ejemplo",
    "driver_dni": "00000001",
    "driver_licence": "Q00000001",
    "plate_tractor": "AAA-111",
    "plate_trailer": "BBB-222",
    "terminal_name": "Terminal Ejemplo",
    "terminal_ruc": "20000000001",
}
_SEALS = {"seal_customs": "A12345", "seal_line": "HL12345"}


def _one(replies: Replies, text_id: str) -> Sent:
    [message] = [reply for reply in replies if reply.rule_id == text_id]
    return message


def _chat(pool: Pool, tmp_path: Path, channel: Channel = "telegram", text: str = "") -> CatalogChat:
    reader = FakeReader({_PDF: FileText(text)})
    deps = replace(with_data_dir(sales_deps(sheet=NewFileSheets()), tmp_path), reader=reader)
    return exports_chat(pool, tmp_path, channel, deps=deps)


async def _operation(pool: Pool, chat: CatalogChat, unit: dict[str, str]) -> int:
    """A confirmed container loading at a branch, with ``unit`` noted."""
    quote_id = await accepted_quote(pool, "COT-2027-001")
    await chat.press(f"emb_ok_{quote_id}")
    branch_id = await add_branch(pool, await add_supplier(pool), "Almacén Ejemplo")
    async with pool.connection() as conn:
        operation = await records.live_operation(conn, quote_id)
        assert operation is not None
        await conn.execute("UPDATE exports_operations SET load_mode = 'branch', branch_id = %s", (branch_id,))
        by = By("ana", await store.db_now(conn))
        await records.save_unit(conn, by, operation, unit)
    return operation.id


async def _unit(pool: Pool, operation_id: int) -> records.Unit:
    async with pool.connection() as conn:
        found = await records.get_unit(conn, operation_id)
    assert found is not None
    return found


async def _upload(chat: CatalogChat, operation_id: int) -> Replies:
    _one(await chat.press(f"emb_kind_{operation_id}_guide"), "EM-017")
    return await chat.send_file("guia.pdf", "application/pdf", _PDF)


@pytest.mark.parametrize("channel", ["telegram", "whatsapp"])
async def test_what_is_missing_is_asked_one_at_a_time(
    db_pool: Pool, tmp_path: Path, channel: Channel
) -> None:
    """R-E13, R-E14, R-E15: each missing fact, the seals and the pallets, then EM-024."""
    chat = _chat(db_pool, tmp_path, channel)
    operation_id = await _operation(db_pool, chat, _UNIT)

    asked = _one(await chat.press(f"emb_guide_{operation_id}"), "EM-021")
    assert "MTC" in asked.text
    assert "TUC" in _one(await chat.send("MTC-1"), "EM-021").text
    await chat.send("TUC-1")
    _one(await chat.send("TUC-2"), "EM-022")
    _one(await chat.send("uno"), "EM-066")
    _one(await chat.send("A12345 / HL12345"), "EM-023")
    data = _one(await chat.send("20"), "EM-024")

    for line in ("anexo 0002", "DAM 118-2027-40-012345", "Peso bruto: 24,000 kg", "MTC MTC-1", "TUC TUC-2"):
        assert line in data.text
    assert [b.title for b in data.buttons] == ["Subir guía", "Cambiar peso", "Ya la hice en SOL"]
    _one(await chat.press(data.buttons[1].id), "EM-036")
    assert "Peso bruto: 23,000 kg" in _one(await chat.send("23000"), "EM-024").text


async def test_the_usual_gross_weight_is_the_configured_one(db_pool: Pool, tmp_path: Path) -> None:
    """R-E15: ``exports.guide_gross_kg`` is the weight until one is noted."""
    chat = _chat(db_pool, tmp_path)
    chat.erp_modules = {**chat.erp_modules, "exports": {"guide_gross_kg": 21000}}
    operation_id = await _operation(db_pool, chat, _UNIT | _SEALS)

    await chat.press(f"emb_guide_{operation_id}")
    await chat.send("MTC-1")
    await chat.send("TUC-1")
    await chat.send("TUC-2")
    data = _one(await chat.send("20"), "EM-024")

    assert "Peso bruto: 21,000 kg" in data.text


async def test_a_guide_that_matches_is_done(db_pool: Pool, tmp_path: Path) -> None:
    """R-E17: all ``✓`` or ``?``: filed, done, with the number read and what could not be."""
    text = "EG07-12 DAM 118-2027-40-012345 ABCU1234567 AAA-111 BBB-222 Q00000001 A12345"
    chat = _chat(db_pool, tmp_path, text=text)
    operation_id = await _operation(db_pool, chat, _UNIT | _SEALS)

    saved = _one(await _upload(chat, operation_id), "EM-025")

    assert "EG07-00000012" in saved.text
    assert "? Precinto línea: HL12345 (no lo pude leer)" in saved.text
    noted = await _unit(db_pool, operation_id)
    assert noted.guide_done_at is not None
    assert noted.guide_doc == "EG07-00000012"
    async with db_pool.connection() as conn:
        [filed] = await records.files_of(conn, operation_id)
    assert filed.name.endswith("_Guía_EG07-00000012.pdf"), filed.name


async def test_a_photo_with_no_text_is_filed_and_its_number_asked(db_pool: Pool, tmp_path: Path) -> None:
    """R-E16, R-E17: all ``?``, the step is done and the number typed."""
    chat = _chat(db_pool, tmp_path)
    operation_id = await _operation(db_pool, chat, _UNIT | _SEALS)

    _one(await _upload(chat, operation_id), "EM-065")

    assert (await _unit(db_pool, operation_id)).guide_done_at is not None
    saved = _one(await chat.send("eg07-99"), "EM-025")
    assert "✓" not in saved.text
    async with db_pool.connection() as conn:
        assert [f.kind for f in await records.files_of(conn, operation_id)] == ["guide"]


async def test_a_difference_is_taken_only_by_vale_la_guia(db_pool: Pool, tmp_path: Path) -> None:
    """R-E17: "Haré otra" leaves it open; "Vale la guía" takes the guide's value, audited."""
    chat = _chat(db_pool, tmp_path, text="EG07-12 XYZU7654321")
    operation_id = await _operation(db_pool, chat, _UNIT | _SEALS)

    warned = _one(await _upload(chat, operation_id), "EM-026")
    assert "XYZU7654321" in warned.text
    assert "ABCU1234567" in warned.text
    await chat.press(warned.buttons[0].id)
    assert (await _unit(db_pool, operation_id)).guide_done_at is None

    again = _one(await _upload(chat, operation_id), "EM-026")
    _one(await chat.press(again.buttons[1].id), "EM-025")

    noted = await _unit(db_pool, operation_id)
    assert noted.container == "XYZU7654321"
    assert noted.guide_done_at is not None
    async with db_pool.connection() as conn:
        cur = await conn.execute(
            "SELECT count(*) FROM k_audit WHERE action = 'unit' AND detail->>'container' = 'XYZU7654321'"
        )
        assert await cur.fetchone() == (1,)


async def test_made_in_sol_needs_no_file(db_pool: Pool, tmp_path: Path) -> None:
    """R-E17: "Ya la hice en SOL" does the step."""
    chat = _chat(db_pool, tmp_path)
    operation_id = await _operation(db_pool, chat, _UNIT)

    card = _one(await chat.press(f"emb_sol_{operation_id}"), "EM-011")

    assert "✓ Guía de remisión" in card.text


@pytest.mark.parametrize("button", ["guide", "sol", "upload"])
async def test_an_unregistered_branch_blocks_the_guide(db_pool: Pool, tmp_path: Path, button: str) -> None:
    """R-E6: EM-009 and the step stays open, however the guide is reached."""
    chat = _chat(db_pool, tmp_path)
    operation_id = await _operation(db_pool, chat, _UNIT | _SEALS)
    async with db_pool.connection() as conn:
        await conn.execute("UPDATE catalog_branches SET anexo_code = NULL")

    if button == "upload":
        replies = await _upload(chat, operation_id)
    else:
        replies = await chat.press(f"emb_{button}_{operation_id}")

    _one(replies, "EM-009")
    assert (await _unit(db_pool, operation_id)).guide_done_at is None


async def test_seals_asked_by_the_guide_undo_the_bl_approval(db_pool: Pool, tmp_path: Path) -> None:
    """R-E29, E-D470: the guide's seal question notes other seals: the BL approval goes."""
    chat = _chat(db_pool, tmp_path)
    operation_id = await _operation(db_pool, chat, _UNIT)
    await approve_bl(db_pool, operation_id)

    await chat.press(f"emb_guide_{operation_id}")
    for answer in ("MTC-1", "TUC-1", "TUC-2"):
        await chat.send(answer)
    _one(await chat.send("A12345 HL12345"), "EM-023")

    assert await bl_approved_at(db_pool, operation_id) is None


async def test_seals_taken_from_the_guide_undo_the_bl_approval(db_pool: Pool, tmp_path: Path) -> None:
    """R-E29, E-D470: "Vale la guía" with another seal: the BL approval goes."""
    chat = _chat(db_pool, tmp_path, text="EG07-12 B99999")
    operation_id = await _operation(db_pool, chat, _UNIT | _SEALS)
    await approve_bl(db_pool, operation_id)

    warned = _one(await _upload(chat, operation_id), "EM-026")
    assert "B99999" in warned.text
    await chat.press(warned.buttons[1].id)

    assert await bl_approved_at(db_pool, operation_id) is None


async def test_a_guide_ask_ends_in_volver_to_the_card(db_pool: Pool, tmp_path: Path) -> None:
    """R-K46: EM-021 ends in "Volver", which opens the card with the focus closed."""
    chat = _chat(db_pool, tmp_path)
    operation_id = await _operation(db_pool, chat, _UNIT)

    asked = _one(await chat.press(f"emb_guide_{operation_id}"), "EM-021")

    assert asked.buttons[-1].id == f"emb_back_{operation_id}"
    assert asked.buttons[-1].title == "Volver"
    card = _one(await chat.press(asked.buttons[-1].id), "EM-011")
    assert "COT-2027-001" in card.text
    async with db_pool.connection() as conn:
        cur = await conn.execute("SELECT count(*) FROM k_focus")
        assert await cur.fetchone() == (0,)


async def test_the_seals_ask_ends_in_volver_to_the_card(db_pool: Pool, tmp_path: Path) -> None:
    """R-K46: EM-022 ends in "Volver", which opens the card with the focus closed."""
    chat = _chat(db_pool, tmp_path)
    operation_id = await _operation(db_pool, chat, _UNIT)
    await chat.press(f"emb_guide_{operation_id}")
    for answer in ("MTC-1", "TUC-1"):
        await chat.send(answer)

    asked = _one(await chat.send("TUC-2"), "EM-022")

    assert asked.buttons[-1].id == f"emb_back_{operation_id}"
    assert asked.buttons[-1].title == "Volver"
    card = _one(await chat.press(asked.buttons[-1].id), "EM-011")
    assert "COT-2027-001" in card.text
    async with db_pool.connection() as conn:
        cur = await conn.execute("SELECT count(*) FROM k_focus")
        assert await cur.fetchone() == (0,)


async def test_the_gross_weight_ask_ends_in_volver_to_the_card(db_pool: Pool, tmp_path: Path) -> None:
    """R-K46: EM-036 ends in "Volver", which opens the card with the focus closed."""
    chat = _chat(db_pool, tmp_path)
    operation_id = await _operation(db_pool, chat, _UNIT | _SEALS)
    await chat.press(f"emb_guide_{operation_id}")
    for answer in ("MTC-1", "TUC-1", "TUC-2"):
        await chat.send(answer)
    data = _one(await chat.send("20"), "EM-024")

    asked = _one(await chat.press(data.buttons[1].id), "EM-036")

    assert asked.buttons[-1].id == f"emb_back_{operation_id}"
    assert asked.buttons[-1].title == "Volver"
    card = _one(await chat.press(asked.buttons[-1].id), "EM-011")
    assert "COT-2027-001" in card.text
    async with db_pool.connection() as conn:
        cur = await conn.execute("SELECT count(*) FROM k_focus")
        assert await cur.fetchone() == (0,)
