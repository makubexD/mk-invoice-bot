"""R-G69, R-G54: a file sent right after GA-664, without its button, is asked about once."""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any

import pytest
import pytest_asyncio
from psycopg import AsyncConnection
from psycopg_pool import AsyncConnectionPool

from integration.catalog_chat import (  # noqa: F401  clean_catalog_chat is autouse once imported
    OWNER,
    CatalogChat,
    Replies,
    clean_catalog_chat,
)
from integration.test_expenses_attach_channels import (  # noqa: F401  _no_expenses is autouse once imported
    OPENED,
    PHOTO,
    _chat,
    _expecting_proof,
    _Fakes,
    _no_expenses,
    _proofs,
    _saved_proofs,
)
from invoicebot.channels.base import Button, InboundMessage
from invoicebot.modules.expenses import changes, proof_offer
from invoicebot.modules.expenses.records import Expense, NewDocument
from invoicebot.pipeline.outgoing import Addressee, queue_message

pytestmark = pytest.mark.asyncio(loop_scope="session")

Pool = AsyncConnectionPool[AsyncConnection[Any]]


@pytest_asyncio.fixture(autouse=True, loop_scope="session")
async def _no_held(db_pool: Pool) -> Any:
    async with db_pool.connection() as conn:
        await conn.execute("DELETE FROM held_files")
    yield
    async with db_pool.connection() as conn:
        await conn.execute("DELETE FROM held_files")


async def _told(pool: Pool, chat: CatalogChat, expense: Expense) -> None:
    """Queue GA-664 for the chat's sender, as the opening of the expense does."""
    person = await chat.ready()
    send = Button(id=f"gas_capproof_{expense.id}", title="Enviar constancia")
    async with pool.connection() as conn, conn.transaction():
        await queue_message(
            conn, Addressee("telegram", person), "GA-664 text", rule_id="GA-664", buttons=(send,)
        )


async def _ready(pool: Pool, tmp_path: Path) -> tuple[CatalogChat, Expense, _Fakes]:
    expense = await _expecting_proof(pool)
    fakes = _Fakes()
    chat = _chat(pool, tmp_path, "telegram", fakes=fakes)
    await _told(pool, chat, expense)
    return chat, expense, fakes


async def _invoices(pool: Pool) -> int:
    async with pool.connection() as conn:
        row = await (await conn.execute("SELECT count(*) FROM invoices")).fetchone()
    assert row is not None
    return int(row[0])


async def _held(pool: Pool) -> int:
    async with pool.connection() as conn:
        row = await (await conn.execute("SELECT count(*) FROM held_files")).fetchone()
    assert row is not None
    return int(row[0])


def _rules(replies: Replies) -> list[str | None]:
    return [r.rule_id for r in replies]


async def test_a_photo_right_after_ga664_is_asked_about_and_nothing_is_captured(
    db_pool: Pool, tmp_path: Path
) -> None:
    """The photo is held with GA-726 and two buttons; no receipt is created."""
    chat, expense, fakes = await _ready(db_pool, tmp_path)
    before = await _invoices(db_pool)

    asked = await chat.send_file("voucher.jpg", "image/jpeg", PHOTO)

    assert _rules(asked) == ["GA-726"]
    assert expense.number in asked[0].text
    assert [b.title for b in asked[0].buttons] == ["Es la constancia", "Es otro comprobante"]
    assert await _held(db_pool) == 1
    assert await _invoices(db_pool) == before
    assert _saved_proofs(fakes) == {}


async def test_es_la_constancia_files_the_photo_as_the_payment_proof(db_pool: Pool, tmp_path: Path) -> None:
    """The yes button files it as the proof button's path does: GA-057, one proof, no receipt."""
    chat, expense, fakes = await _ready(db_pool, tmp_path)
    before = await _invoices(db_pool)
    asked = await chat.send_file("voucher.jpg", "image/jpeg", PHOTO)

    filed = await chat.press(asked[0].buttons[0].id)

    assert _rules(filed) == ["GA-057"]
    assert filed[0].text.endswith("Archivo guardado: Comprobantes/Pago_01.jpg")
    assert _saved_proofs(fakes) == {"Pago_01.jpg": PHOTO}
    (proof,) = await _proofs(db_pool, expense)
    assert proof.file_id is not None
    assert await _held(db_pool) == 0
    assert await _invoices(db_pool) == before


async def test_es_otro_comprobante_hands_the_same_file_to_capture_once(db_pool: Pool, tmp_path: Path) -> None:
    """The cap button reads the photo as a receipt: one receipt, no proof filed."""
    chat, expense, fakes = await _ready(db_pool, tmp_path)
    before = await _invoices(db_pool)
    asked = await chat.send_file("voucher.jpg", "image/jpeg", PHOTO)

    captured = await chat.press(asked[0].buttons[1].id)

    assert _rules(captured) == ["BR-S09"]
    assert await _invoices(db_pool) == before + 1
    assert await _held(db_pool) == 0
    assert _saved_proofs(fakes) == {}
    assert [d.file_id for d in await _proofs(db_pool, expense)] == [None]


async def _late(pool: Pool, chat: CatalogChat, expense: Expense) -> None:
    async with pool.connection() as conn:
        await conn.execute("UPDATE outbox SET created_at = now() - interval '1 day'")


async def _proof_dropped(pool: Pool, chat: CatalogChat, expense: Expense) -> None:
    (waiting,) = await _proofs(pool, expense)
    async with pool.connection() as conn:
        assert await changes.drop_expected(conn, expense.id, waiting.id, actor=OWNER, now=OPENED)


async def _proof_filed(pool: Pool, chat: CatalogChat, expense: Expense) -> None:
    async with pool.connection() as conn:
        document = NewDocument(expense.id, "payment_proof", False, file_id="f1", file_name="proof.jpg")
        await changes.file_document(conn, document, actor=OWNER, now=OPENED)


async def _cancelled(pool: Pool, chat: CatalogChat, expense: Expense) -> None:
    async with pool.connection() as conn:
        await changes.cancel(conn, expense.id, actor=OWNER, now=OPENED)


async def _another_message(pool: Pool, chat: CatalogChat, expense: Expense) -> None:
    person = await chat.ready()
    async with pool.connection() as conn, conn.transaction():
        await queue_message(conn, Addressee("telegram", person), "other", rule_id="GA-001")


@pytest.mark.parametrize(
    "arrange", [_late, _proof_dropped, _another_message], ids=["late", "no-proof", "other"]
)
async def test_outside_its_conditions_a_photo_goes_to_capture_as_before(
    db_pool: Pool, tmp_path: Path, arrange: Any
) -> None:
    """Window passed, proof no longer expected or another message told since: capture, no question."""
    chat, expense, _fakes = await _ready(db_pool, tmp_path)
    await arrange(db_pool, chat, expense)
    before = await _invoices(db_pool)

    replies = await chat.send_file("voucher.jpg", "image/jpeg", PHOTO)

    assert "GA-726" not in _rules(replies)
    assert await _held(db_pool) == 0
    assert await _invoices(db_pool) == before + 1


async def test_a_pdf_after_ga664_goes_to_capture_as_before(db_pool: Pool, tmp_path: Path) -> None:
    """Only photos get the question: a PDF is captured, nothing is held."""
    chat, _expense, _fakes = await _ready(db_pool, tmp_path)
    before = await _invoices(db_pool)

    replies = await chat.send_file("invoice.pdf", "application/pdf", b"%PDF-1.4 x")

    assert "GA-726" not in _rules(replies)
    assert await _held(db_pool) == 0
    assert await _invoices(db_pool) == before + 1


async def test_a_photo_just_past_the_window_goes_to_capture(db_pool: Pool, tmp_path: Path) -> None:
    """The limit is the front door's focus window."""
    chat, _expense, _fakes = await _ready(db_pool, tmp_path)
    door = await chat.front_door()
    seconds = int(door.focus_timeout.total_seconds()) + 5
    async with db_pool.connection() as conn:
        await conn.execute("UPDATE outbox SET created_at = now() - make_interval(secs => %s)", (seconds,))
    before = await _invoices(db_pool)

    replies = await chat.send_file("voucher.jpg", "image/jpeg", PHOTO)

    assert "GA-726" not in _rules(replies)
    assert await _invoices(db_pool) == before + 1


async def test_no_answer_releases_the_photo_to_capture_once_with_the_note(
    db_pool: Pool, tmp_path: Path
) -> None:
    """Past release_at the loop captures the photo once and says so (GA-729)."""
    chat, _expense, _fakes = await _ready(db_pool, tmp_path)
    before = await _invoices(db_pool)
    await chat.send_file("voucher.jpg", "image/jpeg", PHOTO)
    async with db_pool.connection() as conn:
        await conn.execute("UPDATE held_files SET release_at = now() - interval '1 minute'")
        cur = await conn.execute("SELECT coalesce(max(id), 0) FROM outbox")
        last = (await cur.fetchone() or (0,))[0]
    [loop] = [i for i in chat.periodic if getattr(i, "args", ())[:1] == ("held_files",)]

    await loop.args[2]()
    await loop.args[2]()

    async with db_pool.connection() as conn:
        cur = await conn.execute(
            "SELECT payload_json->>'rule_id' FROM outbox WHERE id > %s ORDER BY id", (last,)
        )
        rules = [r[0] for r in await cur.fetchall()]
    assert rules.count("GA-729") == 1
    assert await _held(db_pool) == 0
    assert await _invoices(db_pool) == before + 1


async def test_a_late_answer_files_the_expense_of_the_ga664_before_the_photo(
    db_pool: Pool, tmp_path: Path
) -> None:
    """A second GA-664 for another expense, queued after the photo, never takes it."""
    chat, expense, _fakes = await _ready(db_pool, tmp_path)
    other = await _expecting_proof(db_pool)
    asked = await chat.send_file("voucher.jpg", "image/jpeg", PHOTO)
    await asyncio.sleep(2)  # the sender's time has whole seconds, and the lookup allows one
    await _told(db_pool, chat, other)

    filed = await chat.press(asked[0].buttons[0].id)

    assert _rules(filed) == ["GA-057"]
    assert expense.number in filed[0].text
    assert [d.file_id is not None for d in await _proofs(db_pool, expense)] == [True]
    assert [d.file_id for d in await _proofs(db_pool, other)] == [None]


async def test_a_second_photo_after_the_question_goes_to_capture(db_pool: Pool, tmp_path: Path) -> None:
    """R-G69: GA-726 is now the last thing told, so a second photo is a receipt and the first stays asked."""
    chat, _expense, _fakes = await _ready(db_pool, tmp_path)
    await chat.send_file("one.jpg", "image/jpeg", PHOTO)
    before = await _invoices(db_pool)

    replies = await chat.send_file("two.jpg", "image/jpeg", PHOTO)

    assert "GA-726" not in _rules(replies)
    assert await _held(db_pool) == 1
    assert await _invoices(db_pool) == before + 1


@pytest.mark.parametrize(
    "arrange", [_proof_dropped, _proof_filed, _cancelled], ids=["proof-dropped", "proof-filed", "cancelled"]
)
async def test_a_tap_after_the_proof_stopped_being_expected_says_so_and_captures(
    db_pool: Pool, tmp_path: Path, arrange: Any
) -> None:
    """R-G69: proof dropped, filed or expense cancelled before the tap: GA-730, then a receipt."""
    chat, expense, fakes = await _ready(db_pool, tmp_path)
    asked = await chat.send_file("voucher.jpg", "image/jpeg", PHOTO)
    await arrange(db_pool, chat, expense)
    before = await _invoices(db_pool)

    replies = await chat.press(asked[0].buttons[0].id)

    assert "GA-730" in _rules(replies)
    assert expense.number in next(r.text for r in replies if r.rule_id == "GA-730")
    assert await _invoices(db_pool) == before + 1
    assert await _held(db_pool) == 0
    assert _saved_proofs(fakes) == {}


async def test_a_failing_filing_keeps_the_question_so_the_tap_can_be_repeated(
    db_pool: Pool, tmp_path: Path
) -> None:
    """R-G69: a failed saving (K-001) keeps the row and makes no receipt; the next tap files it."""
    chat, expense, fakes = await _ready(db_pool, tmp_path)
    asked = await chat.send_file("voucher.jpg", "image/jpeg", PHOTO)
    before = await _invoices(db_pool)
    fakes.folders.fail("put_file")

    failed = await chat.press(asked[0].buttons[0].id)

    assert _rules(failed) == ["K-001"]
    assert await _held(db_pool) == 1
    assert await _invoices(db_pool) == before
    filed = await chat.press(asked[0].buttons[0].id)
    assert _rules(filed) == ["GA-057"]
    assert await _held(db_pool) == 0
    assert [d.file_id is not None for d in await _proofs(db_pool, expense)] == [True]


async def test_a_person_who_lost_the_right_gets_a_receipt_not_a_lost_photo(
    db_pool: Pool, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """R-G69: the right to change the expense went between the question and the tap: capture, no K-002."""
    chat, _expense, fakes = await _ready(db_pool, tmp_path)
    asked = await chat.send_file("voucher.jpg", "image/jpeg", PHOTO)
    before = await _invoices(db_pool)

    async def denied(*_args: object) -> bool:
        return False

    monkeypatch.setattr(proof_offer.door, "may_change", denied)

    replies = await chat.press(asked[0].buttons[0].id)

    assert "K-002" not in _rules(replies)
    assert await _invoices(db_pool) == before + 1
    assert await _held(db_pool) == 0
    assert _saved_proofs(fakes) == {}


async def _stored_message(pool: Pool) -> InboundMessage:
    async with pool.connection() as conn:
        cur = await conn.execute("SELECT payload_json FROM messages ORDER BY received_at DESC LIMIT 1")
        row = await cur.fetchone()
    assert row is not None
    return InboundMessage.model_validate(row[0])


async def test_a_photo_that_quotes_a_capture_message_is_no_proof(db_pool: Pool, tmp_path: Path) -> None:
    """R-G69: a retake of a running capture quotes its message; GA-726 is not asked for it."""
    chat, _expense, _fakes = await _ready(db_pool, tmp_path)
    async with db_pool.connection() as conn:
        await conn.execute("DELETE FROM outbox WHERE payload_json->>'rule_id' = 'GA-664'")
    await chat.send_file("receipt.jpg", "image/jpeg", PHOTO)  # no GA-664 now: a receipt, linked to an invoice
    first = await _stored_message(db_pool)
    async with db_pool.connection() as conn:
        cur = await conn.execute(
            "UPDATE outbox SET channel_message_id = 'bot-ack-1', invoice_id = (SELECT max(id) FROM invoices) "
            "WHERE payload_json->>'rule_id' LIKE 'BR-S%' RETURNING id"
        )
        assert await cur.fetchall(), "the capture's own reply, now linked to its invoice"
    await _told(db_pool, chat, await _expecting_proof(db_pool))
    door = await chat.front_door()
    retake = first.model_copy(update={"external_id": "retake-1", "reply_to_external_id": "bot-ack-1"})
    plain = first.model_copy(update={"external_id": "plain-1"})

    async with db_pool.connection() as conn:
        quoting = await proof_offer.eligible(conn, retake, door.focus_timeout)
        sending = await proof_offer.eligible(conn, plain, door.focus_timeout)

    assert (quoting, sending) == (False, True)


async def test_a_ga664_later_than_the_photo_or_too_old_is_never_named(db_pool: Pool, tmp_path: Path) -> None:
    """R-G69: a GA-664 queued after the photo is no offer; one days old is not named later."""
    chat, _expense, _fakes = await _ready(db_pool, tmp_path)
    await chat.send_file("receipt.jpg", "image/jpeg", PHOTO)
    photo = await _stored_message(db_pool)
    door = await chat.front_door()
    async with db_pool.connection() as conn:
        await conn.execute(
            "UPDATE outbox SET created_at = %s::timestamptz + interval '1 hour' "
            "WHERE payload_json->>'rule_id' = 'GA-664'",
            (photo.received_at,),
        )
        later = await proof_offer.eligible(conn, photo, door.focus_timeout)
        await conn.execute(
            "UPDATE outbox SET created_at = %s::timestamptz - interval '3 days' "
            "WHERE payload_json->>'rule_id' = 'GA-664'",
            (photo.received_at,),
        )
        old = await proof_offer._asked_about(conn, photo.profile_id, photo)

    assert (later, old) == (False, None)
