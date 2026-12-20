"""R-G54: a statement sent with no step open is asked about, filed, captured or released.

The owner uses the bank module without opening its waiting step, over real Postgres and the fake
Drive, media and PDF seams. Each test asserts what reached capture (the ``<id>#k`` copy the
kernel hands it, or the original message when it is not held) and what reached Drive.
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Mapping
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest
import pytest_asyncio
from psycopg import AsyncConnection
from psycopg_pool import AsyncConnectionPool
from pydantic import ValidationError

from bank_pdfs import month_lines_of, statement_pdf
from integration.catalog_chat import (  # noqa: F401  clean_catalog_chat is autouse once imported
    OWNER,
    SENDER,
    CatalogChat,
    Replies,
    clean_catalog_chat,
)
from integration.catalog_db import COMPANY_RUC, catalog_fake_sunat
from integration.expenses_db import clear_expenses
from integration.expenses_fakes import FakeFolders, FakeMedia
from integration.test_bank_intake import (
    BA_PEN,
    BB_USD,
    NAME_PEN,
    NOW,
    PASSWORD,
    PDF,
    _Bank,
    _pen,
    _usd,
)
from invoicebot.channels.base import Attachment, InboundMessage, OutboundMessage
from invoicebot.kernel import held_files
from invoicebot.kernel import store as kernel_store
from invoicebot.kernel.registry import K_FILE, PARKED_STEP
from invoicebot.kernel.wiring import ModuleDeps, ModuleFactory
from invoicebot.modules import AVAILABLE
from invoicebot.modules.bank import api, intake
from invoicebot.pdfunlock.unlock import HelperUnlocker
from invoicebot.queue.worker import HEAVY
from invoicebot.store.messages import store_inbound
from invoicebot.store.ops_state import claim

pytestmark = pytest.mark.asyncio(loop_scope="session")

Pool = AsyncConnectionPool[AsyncConnection[Any]]

HEADING = "Admin · Estados de cuenta\n"
QUESTION_BA = "BA-060"
RELEASED_BA = "BA-061"
ASKED = f"{HEADING}Parece el estado de cuenta Banco A · soles de noviembre 2026. ¿Qué es?"
NOTE_BA = (
    f"{HEADING}No respondiste: traté el archivo como factura. Si era el estado de cuenta, "
    "envíalo otra vez desde Admin → Estados de cuenta."
)
BANK_SETTINGS = {"statements_folder_id": "root", "accounts": [BA_PEN, BB_USD]}


@dataclass(frozen=True)
class _Held:
    """One row of ``held_files`` as the tests read it."""

    id: int
    external_id: str
    profile_id: str
    module: str
    release_at: datetime
    note_id: str | None
    note: str | None


@dataclass(frozen=True)
class _Rig:
    """A chat with its own Drive tree, for a second person or another set of modules."""

    folders: FakeFolders
    chat: CatalogChat


def _rig(
    pool: Pool,
    tmp_path: Path,
    *,
    sender: str = OWNER,
    factories: Mapping[str, ModuleFactory] | None = None,
    modules: Mapping[str, Any] | None = None,
) -> _Rig:
    """Build a catalog chat whose front door is ready before the first message."""
    tmp_path.mkdir(parents=True, exist_ok=True)
    folders = FakeFolders("root")
    media = FakeMedia()
    deps = ModuleDeps(
        sunat=catalog_fake_sunat(),
        company_ruc=COMPANY_RUC,
        folders=folders,
        media=media,
        pdf_unlocker=HelperUnlocker(read_password=lambda _name: PASSWORD, slot=HEAVY),
    )
    chat = CatalogChat(
        pool,
        tmp_path,
        "telegram",
        factories=factories if factories is not None else {"bank": api.build},
        deps=deps,
        sender=sender,
    )
    chat.erp_modules = {"bank": BANK_SETTINGS} if modules is None else dict(modules)
    return _Rig(folders, chat)


@pytest_asyncio.fixture(autouse=True, loop_scope="session")
async def clean_held(db_pool: Pool) -> AsyncIterator[None]:
    """Start each test with no held row, no expenses and no bank after-commit marker."""
    async with db_pool.connection() as conn:
        await clear_expenses(conn)
        await _clear_held(conn)
        # K-033 is not what these tests are about (E-D505): take its window before any wiring.
        await claim(conn, "K-033:bank", timedelta(days=1))
    yield
    async with db_pool.connection() as conn:
        await _clear_held(conn)
        await clear_expenses(conn)


async def _clear_held(conn: AsyncConnection[Any]) -> None:
    await conn.execute("DELETE FROM held_files")
    await conn.execute("DELETE FROM ops_state WHERE starts_with(key, 'after_running:bank:')")


@pytest_asyncio.fixture(loop_scope="session")
async def bank(db_pool: Pool, tmp_path: Path) -> AsyncIterator[_Bank]:
    """The owner with the bank module ready and no step open."""
    yield _Bank(db_pool, tmp_path)


async def _held_rows(pool: Pool) -> list[_Held]:
    """Return every held-file row, oldest first."""
    async with pool.connection() as conn:
        cur = await conn.execute(
            "SELECT id, external_id, profile_id, module, release_at, note_id, note "
            "FROM held_files ORDER BY id"
        )
        return [
            _Held(
                int(row[0]),
                str(row[1]),
                str(row[2]),
                str(row[3]),
                row[4],
                None if row[5] is None else str(row[5]),
                None if row[6] is None else str(row[6]),
            )
            for row in await cur.fetchall()
        ]


async def _expire(pool: Pool, row_id: int) -> None:
    """Move the row's ``release_at`` into the past, as the wait passing does."""
    async with pool.connection() as conn, conn.transaction():
        await conn.execute(
            "UPDATE held_files SET release_at = now() - interval '1 minute' WHERE id = %s", (row_id,)
        )


async def _captured(pool: Pool, profile_id: str = OWNER) -> set[str]:
    """Return the external ids of the messages capture took for ``profile_id``."""
    async with pool.connection() as conn:
        cur = await conn.execute(
            "SELECT external_id FROM messages WHERE profile_id = %s AND invoice_id IS NOT NULL",
            (profile_id,),
        )
        return {str(row[0]) for row in await cur.fetchall()}


async def _last_outbox_id(pool: Pool) -> int:
    async with pool.connection() as conn:
        cur = await conn.execute("SELECT coalesce(max(id), 0) FROM outbox")
        row = await cur.fetchone()
        assert row is not None
        return int(row[0])


async def _outbox_after(pool: Pool, last_id: int) -> list[OutboundMessage]:
    async with pool.connection() as conn:
        cur = await conn.execute("SELECT payload_json FROM outbox WHERE id > %s ORDER BY id", (last_id,))
        return [OutboundMessage.model_validate(row[0]) for row in await cur.fetchall()]


async def _run_release_loop(chat: CatalogChat) -> None:
    """Run the kernel's held-files release loop once, as its periodic task does every minute."""
    [loop] = [item for item in chat.periodic if getattr(item, "args", ())[:1] == ("held_files",)]
    await loop.args[2]()


def _uploads(folders: FakeFolders) -> list[tuple[Any, ...]]:
    """The ``(folder_id, name, data, mime)`` of every file put in Drive."""
    return [args for method, args in folders.calls if method == "put_file"]


def _external_id(chat: CatalogChat) -> str:
    """Return the external id of the last message the chat delivered."""
    assert chat._message is not None
    return chat._message.external_id


async def _press(bank: _Bank, button_id: str) -> Replies:
    """Press ``button_id`` as the owner at the tests' time."""
    bank.chat.at(NOW)
    return await bank.chat.press(button_id)


def _button(replies: Replies, prefix: str) -> str:
    """Return the one button id of the last replies that starts with ``prefix``."""
    [button] = [b.id for sent in replies for b in sent.buttons if b.id.startswith(prefix)]
    return button


async def test_a_statement_with_no_step_open_is_asked_about_with_both_buttons(bank: _Bank) -> None:
    """R-G54: a statement from a holder of admin is held and asked about, with nothing captured or filed."""
    before = await _captured(bank.pool)

    replies = await bank.send(_pen())

    message_id = _external_id(bank.chat)
    assert [r.rule_id for r in replies] == [QUESTION_BA]
    assert replies[0].text == ASKED
    [row] = await _held_rows(bank.pool)
    assert (row.external_id, row.profile_id, row.module) == (message_id, OWNER, "bank")
    assert (row.note_id, row.note) == (RELEASED_BA, NOTE_BA)
    assert [b.id for b in replies[0].buttons] == [f"k_of_yes:{row.id}", f"k_of_cap:{row.id}"]
    assert [b.title for b in replies[0].buttons] == ["Estado de cuenta", "Es una factura"]
    assert await _captured(bank.pool) == before
    assert (bank.uploads(), await bank.rows()) == ([], {})


async def test_estado_de_cuenta_files_the_statement_and_removes_the_row(bank: _Bank) -> None:
    """R-G54: "Estado de cuenta" files the held PDF once, leaves capture empty and deletes the row."""
    before = await _captured(bank.pool)
    question = await bank.send(_pen())
    [row] = await _held_rows(bank.pool)
    yes = _button(question, "k_of_yes:")
    assert yes == f"k_of_yes:{row.id}"

    replies = await _press(bank, yes)

    assert [r.rule_id for r in replies] == ["BA-002"]
    assert NAME_PEN in replies[0].text
    assert await _captured(bank.pool) == before
    assert await _held_rows(bank.pool) == []
    assert [args[1] for args in bank.uploads()] == [NAME_PEN]
    assert list(await bank.rows()) == ["BA-PEN"]


async def test_es_una_factura_hands_the_file_to_capture_once_even_when_redelivered(bank: _Bank) -> None:
    """R-G54: "Es una factura" captures the file once; the same press delivered again adds nothing."""
    before = await _captured(bank.pool)
    question = await bank.send(_pen())
    message_id = _external_id(bank.chat)
    cap = _button(question, "k_of_cap:")

    replies = await _press(bank, cap)

    assert [r.rule_id for r in replies] == ["BR-S09"]
    assert await _captured(bank.pool) == before | {f"{message_id}#k"}
    assert await _held_rows(bank.pool) == []
    assert (bank.uploads(), await bank.rows()) == ([], {})

    again = await bank.chat.redeliver()

    assert again == []
    assert await _captured(bank.pool) == before | {f"{message_id}#k"}
    assert (bank.uploads(), await bank.rows()) == ([], {})


async def test_no_answer_releases_the_file_with_the_note_and_a_later_press_does_nothing(bank: _Bank) -> None:
    """R-G54: past release_at the loop captures the file with BA-061; a later press changes nothing."""
    before = await _captured(bank.pool)
    question = await bank.send(_pen())
    message_id = _external_id(bank.chat)
    [row] = await _held_rows(bank.pool)
    await _expire(bank.pool, row.id)
    last_id = await _last_outbox_id(bank.pool)

    await _run_release_loop(bank.chat)

    queued = await _outbox_after(bank.pool, last_id)
    assert [m.rule_id for m in queued] == [RELEASED_BA, "BR-S09"]
    assert queued[0].text == NOTE_BA
    assert await _captured(bank.pool) == before | {f"{message_id}#k"}
    assert await _held_rows(bank.pool) == []
    assert (bank.uploads(), await bank.rows()) == ([], {})

    last_id = await _last_outbox_id(bank.pool)
    for button in question[0].buttons:
        assert await _press(bank, button.id) == []

    assert await _outbox_after(bank.pool, last_id) == []
    assert await _captured(bank.pool) == before | {f"{message_id}#k"}
    assert await _held_rows(bank.pool) == []
    assert (bank.uploads(), await bank.rows()) == ([], {})


async def test_an_invoice_pdf_from_an_admin_reaches_capture_at_once_without_a_question(bank: _Bank) -> None:
    """R-G54: a PDF the check does not read as a statement goes to capture at once, with no question."""
    before = await _captured(bank.pool)

    replies = await bank.send(statement_pdf(["FACTURA ELECTRONICA", "Total 100.00"]))

    message_id = _external_id(bank.chat)
    assert [r.rule_id for r in replies] == ["BR-S09"]
    assert await _captured(bank.pool) == before | {f"{message_id}#k"}
    assert await _held_rows(bank.pool) == []
    assert (bank.uploads(), await bank.rows()) == ([], {})


@pytest.mark.parametrize(
    ("data", "error"),
    [
        pytest.param(_usd("otra-clave"), None, id="locked"),
        pytest.param(b"not a pdf at all", None, id="unreadable"),
        pytest.param(_pen(), RuntimeError("synthetic check failure"), id="check-raises"),
    ],
)
async def test_a_pdf_the_check_cannot_identify_reaches_capture_at_once_silently(
    bank: _Bank, data: bytes, error: Exception | None
) -> None:
    """R-G54: a locked, unreadable or failed check releases the file to capture at once, with no note."""
    bank.unlocker.error = error
    before = await _captured(bank.pool)

    replies = await bank.send(data)

    message_id = _external_id(bank.chat)
    assert [r.rule_id for r in replies] == ["BR-S09"]
    assert await _captured(bank.pool) == before | {f"{message_id}#k"}
    assert await _held_rows(bank.pool) == []
    assert (bank.uploads(), await bank.rows()) == ([], {})


def _never_start(*_args: object, **_kwargs: object) -> None:
    """Run no after-commit job, as a restart right after the commit does."""


async def test_a_row_left_by_a_restart_before_the_check_is_released_silently(
    bank: _Bank, monkeypatch: pytest.MonkeyPatch
) -> None:
    """R-G54: a restart before the check leaves the row; past release_at it is captured once, silently."""
    await bank.chat.ready()
    assert bank.chat._intake is not None
    assert bank.chat._intake.front_door is not None
    after = bank.chat._intake.front_door.after
    assert after is not None
    monkeypatch.setattr(after, "start", _never_start)
    before = await _captured(bank.pool)
    last_id = await _last_outbox_id(bank.pool)
    message = bank.message(_pen())

    await bank.deliver([message])

    [row] = await _held_rows(bank.pool)
    assert (row.external_id, row.profile_id, row.module) == (message.external_id, OWNER, "bank")
    assert (row.note_id, row.note) == (None, None)
    assert await _outbox_after(bank.pool, last_id) == []
    assert await _captured(bank.pool) == before

    await _expire(bank.pool, row.id)
    await _run_release_loop(bank.chat)

    queued = await _outbox_after(bank.pool, last_id)
    assert [m.rule_id for m in queued] == ["BR-S09"]
    assert await _captured(bank.pool) == before | {f"{message.external_id}#k"}
    assert await _held_rows(bank.pool) == []
    assert (bank.uploads(), await bank.rows()) == ([], {})


async def test_a_sender_without_admin_is_captured_directly_with_no_row(db_pool: Pool, tmp_path: Path) -> None:
    """R-G54: a person without admin is not asked: the PDF goes straight to capture, with no held row."""
    rig = _rig(db_pool, tmp_path, sender=SENDER)
    before = await _captured(db_pool, SENDER)

    replies = await rig.chat.send_file("estado.pdf", PDF, _pen())

    message_id = _external_id(rig.chat)
    assert [r.rule_id for r in replies] == ["BR-S09"]
    assert await _captured(db_pool, SENDER) == before | {message_id}
    assert await _held_rows(db_pool) == []
    assert _uploads(rig.folders) == []


async def test_with_the_bank_off_a_pdf_is_captured_directly_and_a_left_row_is_still_released(
    db_pool: Pool, tmp_path: Path
) -> None:
    """R-G54: with the bank off nothing is held, yet the kernel loop still releases an old row to capture."""
    rig = _rig(db_pool, tmp_path, factories={"admin": AVAILABLE["admin"]}, modules={})
    before = await _captured(db_pool)

    replies = await rig.chat.send_file("estado.pdf", PDF, _pen())

    message_id = _external_id(rig.chat)
    assert [r.rule_id for r in replies] == ["BR-S09"]
    assert await _captured(db_pool) == before | {message_id}
    assert await _held_rows(db_pool) == []
    assert _uploads(rig.folders) == []

    left = InboundMessage(
        channel="telegram",
        external_id=f"m{uuid4().hex}",
        profile_id=OWNER,
        sender_role="owner",
        attachments=(Attachment(kind="pdf", media_ref="m-left", mime=PDF, size=10),),
        received_at=NOW,
    )
    async with db_pool.connection() as conn, conn.transaction():
        await store_inbound(conn, left)
        row_id = await held_files.insert(conn, left, "bank", 1)
    await _expire(db_pool, row_id)
    last_id = await _last_outbox_id(db_pool)

    await _run_release_loop(rig.chat)

    queued = await _outbox_after(db_pool, last_id)
    assert [m.rule_id for m in queued] == ["BR-S09"]
    assert await _captured(db_pool) == before | {message_id, f"{left.external_id}#k"}
    assert await _held_rows(db_pool) == []
    assert _uploads(rig.folders) == []


async def test_a_redelivered_held_message_keeps_one_row_and_one_question(bank: _Bank) -> None:
    """R-G54: a channel retry of the held PDF changes nothing: one row and one question."""
    before = await _captured(bank.pool)
    first = await bank.send(_pen())
    message_id = _external_id(bank.chat)
    assert [r.rule_id for r in first] == [QUESTION_BA]
    [row] = await _held_rows(bank.pool)

    again = await bank.chat.redeliver()

    assert again == []
    assert await _held_rows(bank.pool) == [row]
    assert (row.external_id, row.note_id) == (message_id, RELEASED_BA)
    assert [m.rule_id for m in await _outbox_after(bank.pool, 0)] == [QUESTION_BA]
    assert await _captured(bank.pool) == before
    assert (bank.uploads(), await bank.rows()) == ([], {})


async def test_another_persons_press_of_the_row_changes_nothing(
    bank: _Bank, db_pool: Pool, tmp_path: Path
) -> None:
    """R-G54: someone else pressing the offer's buttons deletes, sends and captures nothing."""
    question = await bank.send(_pen())
    [row] = await _held_rows(db_pool)
    other = _rig(db_pool, tmp_path / "other", sender=SENDER)
    before_owner = await _captured(db_pool, OWNER)
    before_other = await _captured(db_pool, SENDER)

    for button in question[0].buttons:
        other.chat.at(NOW)
        assert await other.chat.press(button.id) == []

    assert await _held_rows(db_pool) == [row]
    assert await _captured(db_pool, OWNER) == before_owner
    assert await _captured(db_pool, SENDER) == before_other
    assert _uploads(bank.folders) == []
    assert _uploads(other.folders) == []
    assert await bank.rows() == {}


async def test_a_photo_from_an_admin_reaches_capture_directly_with_no_row(bank: _Bank) -> None:
    """R-G54: only a PDF is held; a photo from an admin goes straight to capture with no held row."""
    before = await _captured(bank.pool)

    replies = await bank.send(b"\xff\xd8synthetic", "image/jpeg", "foto.jpg")

    message_id = _external_id(bank.chat)
    assert [r.rule_id for r in replies] == ["BR-S09"]
    assert await _captured(bank.pool) == before | {message_id}
    assert await _held_rows(bank.pool) == []
    assert (bank.uploads(), await bank.rows()) == ([], {})


async def test_a_statement_of_a_month_not_yet_closed_reaches_capture_at_once_without_a_question(
    bank: _Bank,
) -> None:
    """R-G54: a month not yet closed is not asked about; the file goes to capture at once, silently."""
    before = await _captured(bank.pool)

    replies = await bank.send(statement_pdf(month_lines_of("5678", "USD", "DICIEMBRE", 2026)))

    message_id = _external_id(bank.chat)
    assert [r.rule_id for r in replies] == ["BR-S09"]
    assert await _captured(bank.pool) == before | {f"{message_id}#k"}
    assert await _held_rows(bank.pool) == []
    assert (bank.uploads(), await bank.rows()) == ([], {})


async def test_a_check_that_finishes_after_the_row_was_released_asks_nothing(bank: _Bank) -> None:
    """R-G54: a check that finishes after the release loop took the row asks no question."""
    await bank.chat.ready()
    before = await _captured(bank.pool)
    message = bank.message(_pen())
    bank.unlocker.release.clear()
    try:
        await bank.deliver([message])
        async with asyncio.timeout(10):
            await bank.unlocker.began.wait()
        [row] = await _held_rows(bank.pool)
        await _expire(bank.pool, row.id)
        last_id = await _last_outbox_id(bank.pool)
        await _run_release_loop(bank.chat)
        after_loop = await _last_outbox_id(bank.pool)
    finally:
        bank.unlocker.release.set()
        await bank.settle()

    assert await _captured(bank.pool) == before | {f"{message.external_id}#k"}
    assert await _held_rows(bank.pool) == []
    assert [m.rule_id for m in await _outbox_after(bank.pool, last_id)] == ["BR-S09"]
    assert await _outbox_after(bank.pool, after_loop) == []
    assert (bank.uploads(), await bank.rows()) == ([], {})


async def test_estado_de_cuenta_for_a_month_already_filed_answers_already_filed(bank: _Bank) -> None:
    """R-G54: filing a held statement of a month already filed answers BA-008 and captures nothing."""
    before = await _captured(bank.pool)
    first = await bank.send(_pen())
    assert [r.rule_id for r in first] == [QUESTION_BA]
    assert [r.rule_id for r in await _press(bank, _button(first, "k_of_yes:"))] == ["BA-002"]
    assert len(bank.uploads()) == 1

    second = await bank.send(_pen())

    assert [r.rule_id for r in second] == [QUESTION_BA]
    replies = await _press(bank, _button(second, "k_of_yes:"))

    assert [r.rule_id for r in replies] == ["BA-008"]
    assert replies[0].text == f"{HEADING}Ya tenía {NAME_PEN}. No cambié nada."
    assert await _captured(bank.pool) == before
    assert len(bank.uploads()) == 1
    assert list(await bank.rows()) == ["BA-PEN"]
    assert await _held_rows(bank.pool) == []


async def test_estado_de_cuenta_when_the_second_read_is_not_a_statement_captures_once(
    bank: _Bank,
) -> None:
    """R-G54: a held file no longer read as a statement on "Estado de cuenta" goes to capture, not BA-006."""
    before = await _captured(bank.pool)
    pending = {"channel": "telegram", "external_id": "another#k"}
    async with bank.pool.connection() as conn, conn.transaction():
        await kernel_store.set_focus(conn, OWNER, "bank", PARKED_STEP, {K_FILE: pending}, NOW)
    question = await bank.send(_pen())
    message_id = _external_id(bank.chat)
    assert bank.chat._message is not None
    media_ref = bank.chat._message.attachments[0].media_ref
    bank.media.put(media_ref, statement_pdf(["FACTURA ELECTRONICA", "Total 100.00"]), PDF, "estado.pdf")

    replies = await _press(bank, _button(question, "k_of_yes:"))

    assert [r.rule_id for r in replies] == ["BR-S09"]
    assert [b.title for r in replies for b in r.buttons] == []
    assert await _captured(bank.pool) == before | {f"{message_id}#k"}
    assert await _held_rows(bank.pool) == []
    assert (bank.uploads(), await bank.rows()) == ([], {})
    async with bank.pool.connection() as conn:
        focus = await kernel_store.get_focus(conn, OWNER)
    assert focus is not None
    assert (focus.step, focus.state) == (PARKED_STEP, {K_FILE: pending})


async def test_yes_press_when_the_offer_take_fails_still_captures_the_file_once(
    bank: _Bank, monkeypatch: pytest.MonkeyPatch
) -> None:
    """R-G54: an offer take that raises on "Estado de cuenta" still hands the held file to capture once."""

    async def failing(*_args: object, **_kwargs: object) -> None:
        raise RuntimeError("synthetic take failure")

    monkeypatch.setattr(intake, "take_statement", failing)
    before = await _captured(bank.pool)
    question = await bank.send(_pen())
    message_id = _external_id(bank.chat)

    replies = await _press(bank, _button(question, "k_of_yes:"))

    assert [r.rule_id for r in replies] == ["K-001", "BR-S09"]
    assert await _captured(bank.pool) == before | {f"{message_id}#k"}
    assert await _held_rows(bank.pool) == []
    assert (bank.uploads(), await bank.rows()) == ([], {})


async def test_release_due_raises_when_one_row_fails_and_releases_the_others(bank: _Bank) -> None:
    """R-G54: one failing held row does not stop the release loop, and its error is raised after."""
    before = await _captured(bank.pool)
    await bank.send(_pen())
    failing_id = _external_id(bank.chat)
    await bank.send(_pen())
    released_id = _external_id(bank.chat)
    rows = await _held_rows(bank.pool)
    assert len(rows) == 2
    for row in rows:
        await _expire(bank.pool, row.id)
    async with bank.pool.connection() as conn, conn.transaction():
        await conn.execute(
            "UPDATE messages SET payload_json = %s::jsonb WHERE channel = 'telegram' AND external_id = %s",
            ('{"not": "a message"}', failing_id),
        )

    with pytest.raises(ValidationError):
        await _run_release_loop(bank.chat)

    assert await _captured(bank.pool) == before | {f"{released_id}#k"}
    assert [row.external_id for row in await _held_rows(bank.pool)] == [failing_id]
    assert (bank.uploads(), await bank.rows()) == ([], {})


async def test_a_sixth_pdf_with_five_held_goes_straight_to_capture(bank: _Bank) -> None:
    """R-G54: with MAX_HELD_PER_SENDER files held, the next PDF goes to capture with no question."""
    for _ in range(held_files.MAX_HELD_PER_SENDER):
        assert [r.rule_id for r in await bank.send(_pen())] == [QUESTION_BA]
    assert len(await _held_rows(bank.pool)) == held_files.MAX_HELD_PER_SENDER
    before = await _captured(bank.pool)

    replies = await bank.send(_pen())

    sixth_id = _external_id(bank.chat)
    assert [r.rule_id for r in replies] == ["BR-S09"]
    assert await _captured(bank.pool) == before | {sixth_id}
    assert len(await _held_rows(bank.pool)) == held_files.MAX_HELD_PER_SENDER
    assert (bank.uploads(), await bank.rows()) == ([], {})
