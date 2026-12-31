"""R-G79: the answer to "¿Es la constancia?" about a file of the owner's own mail reply."""

from __future__ import annotations

import hashlib
from pathlib import Path
from typing import Any

import pytest
from psycopg import AsyncConnection
from psycopg_pool import AsyncConnectionPool

from integration.catalog_chat import CatalogChat, Replies, clean_catalog_chat  # noqa: F401  autouse once imported
from integration.catalog_db import COMPANY_RUC, catalog_fake_sunat
from integration.expenses_fakes import FakeMedia, FakeReader
from integration.mail_rig import FakeMail
from integration.test_expenses_attach_channels import (  # noqa: F401  _no_expenses is autouse once imported
    BANK,
    FACTORIES,
    OPENED,
    OWNER,
    SETTINGS,
    _expecting_proof,
    _Fakes,
    _no_expenses,
    _proofs,
    _saved_proofs,
)
from invoicebot.kernel.files import MediaFile
from invoicebot.kernel.wiring import ModuleDeps
from invoicebot.modules.expenses.records import Expense

pytestmark = pytest.mark.asyncio(loop_scope="session")

Pool = AsyncConnectionPool[AsyncConnection[Any]]

PNG = b"\x89PNG\r\n\x1a\n" + b"p" * 8000


async def _asked(
    pool: Pool, tmp_path: Path, *, in_mail: bool = True
) -> tuple[CatalogChat, Expense, _Fakes, int]:
    """An expense that expects its proof, a file of its thread asked about, and the chat that will answer."""
    expense = await _expecting_proof(pool)
    mail = FakeMail()
    sent = mail.add("t1", "SENT", attachment_names=("image.png",))
    if in_mail:
        mail.files[sent.id] = (MediaFile(PNG, "image/png", "image.png"),)
    fakes = _Fakes()
    deps = ModuleDeps(
        sunat=catalog_fake_sunat(),
        company_ruc=COMPANY_RUC,
        folders=fakes.folders,
        sheets=fakes.sheet,
        reader=FakeReader({}),
        media=FakeMedia(),
        data_dir=tmp_path,
        company_mail=mail,
    )
    chat = CatalogChat(pool, tmp_path, "telegram", factories=FACTORIES, deps=deps, sender=OWNER)
    chat.erp_modules = {"expenses": SETTINGS, "bank": BANK}
    await chat.ready()
    async with pool.connection() as conn:
        cur = await conn.execute(
            "INSERT INTO expenses_mail_proofs (message_id, sha256, expense_id, name, state) "
            "VALUES (%s, %s, %s, 'image.png', 'asked') RETURNING id",
            (sent.id, hashlib.sha256(PNG).hexdigest(), expense.id),
        )
        row = await cur.fetchone()
        await conn.execute(
            "INSERT INTO expenses_mail_offers (expense_id, person, state) VALUES (%s, %s, 'deferred')",
            (expense.id, OWNER),
        )
    assert row is not None
    return chat, expense, fakes, int(row[0])


@pytest.fixture(autouse=True)
async def _tables(db_pool: Pool):  # type: ignore[no-untyped-def]
    yield
    async with db_pool.connection() as conn:
        await conn.execute("DELETE FROM expenses_mail_proofs")
        await conn.execute("DELETE FROM expenses_mail_offers")


def _rules(replies: Replies) -> list[str | None]:
    return [r.rule_id for r in replies]


async def _state(pool: Pool, row_id: int) -> str:
    async with pool.connection() as conn:
        cur = await conn.execute("SELECT state FROM expenses_mail_proofs WHERE id = %s", (row_id,))
        row = await cur.fetchone()
    assert row is not None
    return str(row[0])


async def test_yes_files_the_mails_file_as_the_proof(db_pool: Pool, tmp_path: Path) -> None:
    """R-G79: "Sí, es la constancia" files the file read again from the mail, and says where."""
    chat, expense, fakes, row_id = await _asked(db_pool, tmp_path)

    replies = await chat.press(f"gas_mproof_{row_id}_y")

    assert _rules(replies) == ["GA-752"]
    assert _saved_proofs(fakes) == {"Pago_01.png": PNG}
    (proof,) = await _proofs(db_pool, expense)
    assert proof.file_id is not None
    assert await _state(db_pool, row_id) == "filed"


async def test_no_keeps_the_file_out_and_lets_the_chat_offer_go(db_pool: Pool, tmp_path: Path) -> None:
    """R-G79: "No es": GA-756, then the held GA-664; the file is not asked about again."""
    chat, expense, fakes, row_id = await _asked(db_pool, tmp_path)

    replies = await chat.press(f"gas_mproof_{row_id}_n")

    assert _rules(replies) == ["GA-756", "GA-664"]
    assert _saved_proofs(fakes) == {}
    assert await _state(db_pool, row_id) == "refused"
    assert [d.file_id for d in await _proofs(db_pool, expense)] == [None]


async def test_a_second_tap_is_an_old_button(db_pool: Pool, tmp_path: Path) -> None:
    """R-G79: once answered the row no longer waits: the same button files nothing."""
    chat, expense, fakes, row_id = await _asked(db_pool, tmp_path)
    await chat.press(f"gas_mproof_{row_id}_n")

    replies = await chat.press(f"gas_mproof_{row_id}_y")

    assert "GA-752" not in _rules(replies)
    assert _saved_proofs(fakes) == {}
    assert [d.file_id for d in await _proofs(db_pool, expense)] == [None]


async def test_yes_with_the_file_gone_from_the_mail_says_so(db_pool: Pool, tmp_path: Path) -> None:
    """R-G79: the mail no longer holds the file: GA-757, nothing filed, the question is closed."""
    chat, _, fakes, row_id = await _asked(db_pool, tmp_path, in_mail=False)

    replies = await chat.press(f"gas_mproof_{row_id}_y")

    assert _rules(replies)[0] == "GA-757"
    assert await _state(db_pool, row_id) == "not_proof"
    assert _saved_proofs(fakes) == {}


async def test_the_gone_file_always_gives_the_send_button_while_the_proof_is_expected(
    db_pool: Pool, tmp_path: Path
) -> None:
    """R-G79: with no held offer, GA-757 still carries "Enviar constancia"."""
    chat, _, _, row_id = await _asked(db_pool, tmp_path, in_mail=False)
    async with db_pool.connection() as conn:
        await conn.execute("DELETE FROM expenses_mail_offers")

    replies = await chat.press(f"gas_mproof_{row_id}_y")

    assert _rules(replies) == ["GA-757"]
    assert [b.id for b in replies[0].buttons or ()] == [
        f"gas_capproof_{replies[0].buttons[0].id.split('_')[-1]}"
    ]


async def test_yes_after_the_proof_came_by_chat_says_it_is_already_there(
    db_pool: Pool, tmp_path: Path
) -> None:
    """R-G79: the proof arrived another way meanwhile: "Sí" says the expense has it, files nothing."""
    chat, expense, fakes, row_id = await _asked(db_pool, tmp_path)
    async with db_pool.connection() as conn:
        await conn.execute(
            "UPDATE expenses_documents SET expected = false WHERE expense_id = %s AND kind = 'payment_proof'",
            (expense.id,),
        )

    replies = await chat.press(f"gas_mproof_{row_id}_y")

    assert _rules(replies) == ["GA-758"]
    assert _saved_proofs(fakes) == {}
    assert await _state(db_pool, row_id) == "not_proof"
