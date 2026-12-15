"""R-G29, R-G32, R-G33: walks of the bank's chat flow with wrong turns.

Another person, a button pressed twice, text and "Recordarme mañana" while a PDF is read, a message
delivered again, Drive failing at each of its calls, and two files in a row that are not statements.
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Iterable
from datetime import timedelta
from pathlib import Path
from typing import Any, Protocol
from uuid import uuid4

import pytest
import pytest_asyncio
from psycopg import AsyncConnection
from psycopg_pool import AsyncConnectionPool

from bank_pdfs import statement_pdf
from integration.catalog_chat import (  # noqa: F401  clean_catalog_chat is autouse once imported
    OWNER,
    SENDER,
    CatalogChat,
    Replies,
    clean_catalog_chat,
)
from integration.expenses_db import clear_expenses
from integration.test_bank_intake import BA_PEN, BB_USD, NAME_PEN, NAME_USD, NOW, _Bank, _pen, _usd
from invoicebot.channels.base import InboundMessage
from invoicebot.modules.bank import ids
from invoicebot.store.ops_state import claim

pytestmark = pytest.mark.asyncio(loop_scope="session")

Pool = AsyncConnectionPool[AsyncConnection[Any]]

PDF = "application/pdf"


class _HasRule(Protocol):
    @property
    def rule_id(self) -> str | None: ...


@pytest_asyncio.fixture(loop_scope="session")
async def bank(db_pool: Pool, tmp_path: Path) -> AsyncIterator[_Bank]:
    """The owner in the waiting step, with a clean database."""
    async with db_pool.connection() as conn:
        await clear_expenses(conn)
        await claim(conn, "K-033:bank", timedelta(days=1))  # K-033 is not what these walks are about
    chat = _Bank(db_pool, tmp_path)
    await chat.open()
    yield chat
    async with db_pool.connection() as conn:
        await clear_expenses(conn)


def _ids(replies: Iterable[_HasRule]) -> list[str]:
    return [r.rule_id or "" for r in replies]


async def _press(bank: _Bank, button_id: str) -> Replies:
    bank.chat.at(NOW)
    return await bank.chat.press(button_id)


def _owner_says(text: str = "", button_id: str | None = None) -> InboundMessage:
    """A text or a press of the owner's, for a moment when a PDF is being read and ``settle`` would wait."""
    return InboundMessage(
        channel="telegram",
        external_id=f"t{uuid4().hex}",
        profile_id=OWNER,
        sender_role="owner",
        text=text,
        button_id=button_id,
        received_at=NOW,
    )


async def _captured(bank: _Bank) -> list[str]:
    """The ids of the messages capture was handed through "Es una factura"."""
    async with bank.pool.connection() as conn:
        cur = await conn.execute(
            "SELECT external_id FROM messages WHERE profile_id = %s AND external_id LIKE '%%#k'",
            (OWNER,),
        )
        return [row[0] for row in await cur.fetchall()]


async def test_a_person_without_admin_cannot_use_the_banks_buttons_or_move_its_step(
    bank: _Bank, db_pool: Pool, tmp_path: Path
) -> None:
    """R-G29: a stale button of the owner's, pressed by someone else, is refused and changes nothing."""
    other = CatalogChat(
        db_pool, tmp_path, "telegram", factories=bank.chat._factories, deps=bank.chat._deps, sender=SENDER
    )
    other.erp_modules = {"bank": {"statements_folder_id": "root", "accounts": [BA_PEN, BB_USD]}}

    for button_id in (ids.FOLDER, ids.LATER, ids.SEND, ids.OPEN):
        other.at(NOW)
        replies = await other.press(button_id)
        assert _ids(replies) == ["K-002"]
        assert "drive.google.com" not in replies[0].text
    other.at(NOW)
    await other.send_file("estado.pdf", PDF, _pen())

    assert (bank.uploads(), await bank.rows()) == ([], {})
    assert await bank.focus() == ids.WAITING


async def test_text_later_and_send_while_a_pdf_is_read_leave_it_filed_and_the_step_as_last_said(
    bank: _Bank,
) -> None:
    """R-G32, R-G33, D7: the PDF read in the background is filed whatever the person did meanwhile."""
    last_id = await bank.last_outbox_id()
    bank.unlocker.release.clear()
    try:
        await bank.deliver([bank.message(_pen())])
        async with asyncio.timeout(10):
            await bank.unlocker.began.wait()
        await bank.deliver([_owner_says("hola")])
        assert await bank.focus() == ids.WAITING
        await bank.deliver([_owner_says(button_id=ids.LATER)])
        assert await bank.focus() is None
        await bank.deliver([_owner_says(button_id=ids.LATER)])  # the same button again
        assert await bank.focus() is None
        await bank.deliver([_owner_says(button_id=ids.SEND)])
        assert await bank.focus() == ids.WAITING
    finally:
        bank.unlocker.release.set()
        await bank.settle()

    assert _ids(await bank.queued_after(last_id)) == ["BA-001", "BA-001", "BA-002"]
    assert [args[1] for args in bank.uploads()] == [NAME_PEN]
    assert list(await bank.rows()) == ["BA-PEN"]
    assert await bank.focus() == ids.WAITING


async def test_the_same_message_delivered_again_adds_nothing(bank: _Bank) -> None:
    """R-K7: a channel retry of a statement already filed makes no second upload, row or answer."""
    message = bank.message(_usd())
    await bank.deliver([message])
    await bank.settle()
    last_id = await bank.last_outbox_id()

    await bank.deliver([message])
    await bank.settle()

    assert await bank.last_outbox_id() == last_id
    assert [args[1] for args in bank.uploads()] == [NAME_USD]


async def test_both_statements_delivered_at_once_are_filed_in_turn_and_the_last_closes_the_step(
    bank: _Bank,
) -> None:
    """R-G33, D9: one read at a time; the first answer counts one left, the second ends the wait."""
    last_id = await bank.last_outbox_id()

    await bank.deliver([bank.message(_usd()), bank.message(_pen())])
    await bank.settle()

    assert _ids(await bank.queued_after(last_id)) == ["BA-002", "BA-011"]
    assert sorted(await bank.rows()) == ["BA-PEN", "BB-USD"]
    assert await bank.focus() is None


@pytest.mark.parametrize("call", ["ensure_folder", "children", "child", "put_file"])
async def test_drive_failing_at_any_call_leaves_no_row_and_the_resend_files_it_once(
    bank: _Bank, call: str
) -> None:
    """R-K14, D10: K-001, no row, the step still waiting; the same PDF sent again is filed once."""
    bank.folders.fail(call)

    failed = await bank.send(_pen())

    assert _ids(failed) == ["K-001"]
    assert await bank.rows() == {}
    assert await bank.focus() == ids.WAITING
    again = await bank.send(_pen())
    assert _ids(again) == ["BA-002"]
    assert list(await bank.rows()) == ["BA-PEN"]
    assert list(bank.folders.files_in(await bank.year_folder("Banco A", "Soles"))) == [NAME_PEN]


@pytest.mark.xfail(
    strict=True,
    reason=(
        "the kernel keeps one pending file per focus (K_FILE): a second file that is not a statement "
        "replaces the first, so the first button captures the second file and the first is lost"
    ),
)
async def test_the_button_under_each_file_that_is_not_a_statement_captures_that_file(bank: _Bank) -> None:
    """R-G26, R-G33: two invoices sent in a row; neither is lost when the person answers."""
    first = await bank.send(statement_pdf(["FACTURA ELECTRONICA", "Total 100.00"]))
    assert bank.chat._message is not None
    first_id = bank.chat._message.external_id
    second = await bank.send(statement_pdf(["FACTURA ELECTRONICA", "Total 200.00"]))
    assert bank.chat._message is not None
    second_id = bank.chat._message.external_id
    assert _ids(first) == _ids(second) == ["BA-006"]

    await _press(bank, first[0].buttons[0].id)
    await _press(bank, second[0].buttons[0].id)

    assert sorted(await _captured(bank)) == sorted([f"{first_id}#k", f"{second_id}#k"])
