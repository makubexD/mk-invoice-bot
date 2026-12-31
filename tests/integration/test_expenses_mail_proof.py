"""R-G79: the payment proof the owner mailed back in the thread of the invoice.

The receipt, the statement and the opening are ``test_expenses_capture_open``'s.
"""
# ruff: noqa: F811  # pytest passes the imported ``world`` fixture by its parameter name

from __future__ import annotations

from dataclasses import replace
from datetime import timedelta
from typing import Final

import pytest

from integration.expenses_fakes import FakeReader
from integration.mail_rig import FakeMail
from integration.test_expenses_capture_open import (  # noqa: F401  _clean is autouse once imported
    INVOICE_ID,
    NOW,
    PAID_ON,
    _clean,
    _ready,
    _rules,
    _World,
    world,
)
from invoicebot.kernel.files import FileText, MediaFile
from invoicebot.kernel.storage import StorageUnavailable
from invoicebot.modules.expenses import expenses, mail_proof

pytestmark = pytest.mark.asyncio(loop_scope="session")

THREAD: Final = "thread-urbina"
INVOICE_MAIL: Final = "mail-invoice"
PNG: Final = b"\x89PNG\r\n\x1a\n"
#: Reads as the payment: 115.80 soles on the payment's day.
EXACT_TEXT: Final = f"Operación exitosa\nMonto: S/ 115.80\nFecha: {PAID_ON:%d/%m/%Y}"
OTHER_AMOUNT: Final = f"Operación exitosa\nMonto: S/ 99.00\nFecha: {PAID_ON:%d/%m/%Y}"
OTHER_DAY: Final = f"Operación exitosa\nMonto: S/ 115.80\nFecha: {PAID_ON + timedelta(days=3):%d/%m/%Y}"


def _image(tag: str) -> bytes:
    """A PNG of a real proof's size, told from any other by ``tag``."""
    return PNG + tag.encode() + b"." * 8000


@pytest.fixture(autouse=True)
def _look_every_time(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(mail_proof, "_LOOK_EVERY_SECONDS", 0)
    monkeypatch.setattr(mail_proof, "_LOOK_SLOW_SECONDS", 0)


class _Rig:
    """The world with the company mailbox and a reader, and the thread of the invoice's mail."""

    def __init__(self, world: _World) -> None:
        self.world = world
        self.mail = FakeMail()
        self.reader = FakeReader({})
        world.env = replace(world.env, company_mail=self.mail, reader=self.reader)
        self.invoice = self.mail.add(THREAD, "INBOX", received=NOW - timedelta(days=9))

    def reply(
        self, data: bytes, text: str, *, name: str = "image.png", labels: tuple[str, ...] = ("SENT",)
    ) -> str:
        """The owner's message in the thread with one file the reader reads as ``text``."""
        mail = self.mail.add(THREAD, *labels, received=NOW - timedelta(days=8), attachment_names=(name,))
        self.mail.files[mail.id] = (MediaFile(data, "image/png", name),)
        self.reader._texts[data] = FileText(text)
        return mail.id

    async def opened(self) -> list[str | None]:
        """Open the expense from a mailed invoice; return what the opening told."""
        async with self.world.pool.connection() as conn:
            await conn.execute(
                "INSERT INTO inbox_mail (message_id, thread_id, sender, subject, snippet, files, verified, "
                "received_at) VALUES (%s, %s, 'u@x.pe', 's', '', 'f.pdf', true, %s)",
                (INVOICE_MAIL, THREAD, NOW - timedelta(days=9)),
            )
            await conn.execute(
                "INSERT INTO inbox_invoice_reads (message_id, position, outcome, capture_id) "
                "VALUES (%s, 0, 'registered', %s)",
                (INVOICE_MAIL, INVOICE_ID),
            )
        self.invoice = replace(self.invoice, id=INVOICE_MAIL)
        self.mail.messages[INVOICE_MAIL] = self.invoice
        return _rules(await self.world.open())

    async def sweep(self) -> list[str | None]:
        """Run the sweep; return the rules of what it queued."""
        before = await self.world._max_outbox()
        left = await mail_proof.sweep(self.world.env, self.world.task)
        assert left == [], left
        return _rules(await self.world._sent(before))

    async def proof_filed(self) -> bool:
        async with self.world.pool.connection() as conn:
            [expense] = await self.world.expenses()
            documents = await expenses.documents(conn, expense.id)
        proofs = [d for d in documents if d.kind == "payment_proof"]
        return bool(proofs) and all(d.file_id is not None for d in proofs)

    async def ledger(self) -> list[tuple[str, str]]:
        async with self.world.pool.connection() as conn:
            cur = await conn.execute(
                "SELECT message_id, state FROM expenses_mail_proofs WHERE sha256 <> '' ORDER BY id"
            )
            return [(row[0], row[1]) for row in await cur.fetchall()]


@pytest.fixture(autouse=True)
async def _tables(world: _World):  # type: ignore[no-untyped-def]
    yield
    async with world.pool.connection() as conn:
        for table in (
            "expenses_mail_proofs",
            "expenses_mail_offers",
            "expenses_mail_looks",
            "inbox_invoice_reads",
            "inbox_mail",
        ):
            await conn.execute(f"DELETE FROM {table}")  # noqa: S608  # fixed names


async def test_the_chat_offer_waits_while_the_mail_is_looked_at(world: _World) -> None:
    """R-G79: an expense that came by mail is not asked for its proof by chat at the opening."""
    await _ready(world)
    rig = _Rig(world)

    assert await rig.opened() == ["GA-617"]


async def test_a_proof_equal_to_the_payment_is_filed_and_not_asked_by_chat(world: _World) -> None:
    """R-G79: amount, currency and day equal: filed, told in one line, no "Enviar constancia"."""
    await _ready(world)
    rig = _Rig(world)
    message = rig.reply(_image("a"), EXACT_TEXT)
    await rig.opened()

    assert await rig.sweep() == ["GA-752"]

    assert await rig.proof_filed()
    assert await rig.ledger() == [(message, "filed")]
    assert await rig.sweep() == []


@pytest.mark.parametrize("text", [OTHER_AMOUNT, OTHER_DAY, ""], ids=["amount", "day", "unreadable"])
async def test_anything_else_is_asked_once_and_never_filed(world: _World, text: str) -> None:
    """R-G79: a different amount, a different day or no reading asks GA-753 once; nothing is filed."""
    await _ready(world)
    rig = _Rig(world)
    message = rig.reply(_image("b"), text)
    await rig.opened()

    asked = await rig.sweep()

    assert asked == ["GA-753"]
    assert not await rig.proof_filed()
    assert await rig.ledger() == [(message, "asked")]
    assert await rig.sweep() == []


async def test_a_logo_is_never_asked_about(world: _World) -> None:
    """R-G79: a small picture is a signature, and so is one repeated in two messages of the thread."""
    await _ready(world)
    rig = _Rig(world)
    small = rig.reply(PNG + b"tiny", EXACT_TEXT)
    again = _image("logo")
    first, second = rig.reply(again, OTHER_AMOUNT), rig.reply(again, OTHER_AMOUNT)
    await rig.opened()

    assert await rig.sweep() == ["GA-664"]  # nothing found: the chat offer goes out

    assert not await rig.proof_filed()
    assert sorted(state for _, state in await rig.ledger()) == ["not_proof"] * 3
    assert {message for message, _ in await rig.ledger()} == {small, first, second}


async def test_a_message_from_the_supplier_is_not_the_owners(world: _World) -> None:
    """R-G79: only a message the mailbox itself marks SENT counts, whoever it says wrote it."""
    await _ready(world)
    rig = _Rig(world)
    rig.reply(_image("c"), EXACT_TEXT, labels=("INBOX",))
    await rig.opened()

    assert await rig.sweep() == ["GA-664"]
    assert not await rig.proof_filed()


async def test_nothing_in_the_thread_sends_the_chat_offer_once(world: _World) -> None:
    """R-G79: with no proof in the mail the offer of today goes out, and only once."""
    await _ready(world)
    rig = _Rig(world)
    await rig.opened()

    assert await rig.sweep() == ["GA-664"]
    assert await rig.sweep() == []


async def test_a_proof_that_arrives_later_is_taken_later(world: _World) -> None:
    """R-G79: the offer went out, then the owner replies in the thread: the proof is filed."""
    await _ready(world)
    rig = _Rig(world)
    await rig.opened()
    assert await rig.sweep() == ["GA-664"]
    rig.reply(_image("d"), EXACT_TEXT)

    assert await rig.sweep() == ["GA-752"]
    assert await rig.proof_filed()


async def test_one_file_is_never_filed_on_two_expenses(world: _World) -> None:
    """R-G79: the digest of a file already decided is not read again for another expense."""
    await _ready(world)
    rig = _Rig(world)
    data = _image("e")
    rig.reply(data, EXACT_TEXT)
    await rig.opened()
    async with world.pool.connection() as conn:
        await conn.execute(
            "INSERT INTO expenses_mail_proofs (message_id, sha256, expense_id, state) "
            "SELECT m.message_id, sha256, 999, 'filed' FROM (SELECT 'x' AS message_id) m, "
            "(SELECT encode(sha256(%s::bytea), 'hex') AS sha256) h",
            (data,),
        )

    assert await rig.sweep() == ["GA-664"]
    assert not await rig.proof_filed()


async def test_a_proof_sent_by_chat_is_not_looked_for_in_the_mail(world: _World) -> None:
    """R-G79: the proof is no longer expected: the mailbox is not asked at all."""
    await _ready(world)
    rig = _Rig(world)
    rig.reply(_image("f"), EXACT_TEXT)
    await rig.opened()
    async with world.pool.connection() as conn:
        [expense] = await world.expenses()
        await conn.execute(
            "UPDATE expenses_documents SET expected = false WHERE expense_id = %s", (expense.id,)
        )

    assert await rig.sweep() == []
    assert rig.reader.calls == 0


async def test_a_forwarded_invoice_is_asked_never_filed(world: _World) -> None:
    """R-G79: a file that shows other amounts too (an invoice) is asked about, even on the payment's day."""
    await _ready(world)
    rig = _Rig(world)
    invoice = f"Factura\nSubtotal: S/ 98.14\nIGV: S/ 17.66\nTotal: S/ 115.80\nFecha: {PAID_ON:%d/%m/%Y}"
    message = rig.reply(_image("g"), invoice)
    await rig.opened()

    assert await rig.sweep() == ["GA-753"]

    assert not await rig.proof_filed()
    assert await rig.ledger() == [(message, "asked")]


async def test_a_second_file_asked_while_a_question_waits_is_not_asked_too(world: _World) -> None:
    """R-G79: one question at a time for an expense; the other file is looked at again later."""
    await _ready(world)
    rig = _Rig(world)
    rig.reply(_image("h"), OTHER_AMOUNT)
    rig.reply(_image("i"), OTHER_DAY)
    await rig.opened()

    assert await rig.sweep() == ["GA-753"]
    assert await rig.sweep() == []
    assert [state for _, state in await rig.ledger()] == ["asked"]


async def test_a_mailbox_that_fails_still_lets_a_late_offer_out(world: _World) -> None:
    """R-G79: a held chat offer older than the wait goes out although the mail cannot be read."""
    await _ready(world)
    rig = _Rig(world)
    await rig.opened()
    async with world.pool.connection() as conn:
        await conn.execute("UPDATE expenses_mail_offers SET at = now() - interval '2 hours'")

    rig.mail.fail["thread_headers"] = [StorageUnavailable()]
    before = await world._max_outbox()
    left = await mail_proof.sweep(world.env, world.task)

    assert left == []  # a mailbox outage is logged, not a capture left over
    assert _rules(await world._sent(before)) == ["GA-664"]


async def test_the_look_goes_round_the_expenses(world: _World, monkeypatch: pytest.MonkeyPatch) -> None:
    """R-G79: an expense looked at is not looked at again before the wait is over."""
    await _ready(world)
    rig = _Rig(world)
    await rig.opened()
    monkeypatch.setattr(mail_proof, "_LOOK_EVERY_SECONDS", 600)
    monkeypatch.setattr(mail_proof, "_LOOK_SLOW_SECONDS", 3600)
    assert await rig.sweep() == ["GA-664"]
    rig.reply(_image("j"), EXACT_TEXT)

    assert await rig.sweep() == []
    assert not await rig.proof_filed()


async def test_the_same_proof_in_two_sent_messages_is_filed_once(world: _World) -> None:
    """R-G79: a digest in two sent messages is read once; when it fits the payment it is filed once."""
    await _ready(world)
    rig = _Rig(world)
    data = _image("k")
    rig.reply(data, EXACT_TEXT)
    rig.reply(data, EXACT_TEXT)
    await rig.opened()

    assert await rig.sweep() == ["GA-752"]
    assert len(await rig.ledger()) == 1


async def test_a_file_the_other_side_sent_is_never_filed(world: _World) -> None:
    """R-G79: the supplier's own file quoted in the owner's reply is not a payment proof."""
    await _ready(world)
    rig = _Rig(world)
    data = _image("l")
    rig.reply(data, EXACT_TEXT)
    rig.reply(data, EXACT_TEXT, labels=("INBOX",))
    await rig.opened()

    assert await rig.sweep() == ["GA-664"]
    assert not await rig.proof_filed()
    assert [state for _, state in await rig.ledger()] == ["not_proof"]


async def test_a_mailbox_not_configured_still_releases_a_late_offer(world: _World) -> None:
    """R-G79: the held chat offer goes out after the wait even with no company mailbox."""
    await _ready(world)
    rig = _Rig(world)
    await rig.opened()
    async with world.pool.connection() as conn:
        await conn.execute("UPDATE expenses_mail_offers SET at = now() - interval '2 hours'")
    world.env = replace(world.env, company_mail=None)
    before = await world._max_outbox()

    assert await mail_proof.sweep(world.env, world.task) == []
    assert _rules(await world._sent(before)) == ["GA-664"]
