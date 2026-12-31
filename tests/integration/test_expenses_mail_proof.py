"""R-G79: the payment proof the owner mailed back in the thread of the invoice.

The receipt, the statement and the opening are ``test_expenses_capture_open``'s.
"""
# ruff: noqa: F811  # pytest passes the imported ``world`` fixture by its parameter name

from __future__ import annotations

import time
from dataclasses import replace
from datetime import date, timedelta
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
from invoicebot.kernel.files import FileText, MediaFile, MediaUnavailable
from invoicebot.kernel.storage import StorageUnavailable
from invoicebot.modules.expenses import expenses, mail_proof

pytestmark = pytest.mark.asyncio(loop_scope="session")

THREAD: Final = "thread-vendor"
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
        self,
        data: bytes,
        text: str,
        *,
        name: str = "image.png",
        labels: tuple[str, ...] = ("SENT",),
        ago: timedelta = timedelta(days=8),
    ) -> str:
        """The owner's message in the thread with one file the reader reads as ``text``."""
        mail = self.mail.add(THREAD, *labels, received=NOW - ago, attachment_names=(name,))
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
    rig.reply(PNG + b"tiny", EXACT_TEXT)
    again = _image("logo")
    first = rig.reply(again, OTHER_AMOUNT)
    rig.reply(again, OTHER_AMOUNT)
    await rig.opened()

    assert await rig.sweep() == ["GA-664"]  # nothing found: the chat offer goes out

    assert not await rig.proof_filed()
    # the tiny picture is dropped before it is read; the logo of two messages is decided once
    assert sorted(state for _, state in await rig.ledger()) == ["not_proof"]
    assert {message for message, _ in await rig.ledger()} == {first}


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
    rig.reply(data, EXACT_TEXT, labels=("INBOX",), ago=timedelta(days=8, hours=2))
    rig.reply(data, EXACT_TEXT)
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


async def _clone_expense(world: _World, *, capture_id: int, paid_on: date | None = None) -> int:
    """A second expense of the same mailed thread: the rows of the first, with new keys (and a new day)."""
    async with world.pool.connection() as conn:
        [first] = await world.expenses()
        copies: dict[str, int] = {}
        for table, key in (
            ("expenses_expenses", "id"),
            ("expenses_captured", "expense_id"),
            ("expenses_documents", "expense_id"),
            ("expenses_payments", "expense_id"),
        ):
            cur = await conn.execute(
                "SELECT column_name FROM information_schema.columns WHERE table_name = %s "
                "AND is_identity = 'NO' AND is_generated = 'NEVER' ORDER BY ordinal_position",
                (table,),
            )
            columns = [row[0] for row in await cur.fetchall()]
            cur = await conn.execute(
                f"SELECT {', '.join(columns)} FROM {table} WHERE {key} = %s",  # noqa: S608  # fixed names
                (first.id,),
            )
            for row in await cur.fetchall():
                values = dict(zip(columns, row, strict=True))
                if table == "expenses_expenses":
                    values["number"], values["nn"] = "G-2026-10-99", 99
                else:
                    values["expense_id"] = copies["expenses_expenses"]
                if table == "expenses_captured":
                    values["capture_id"] = capture_id
                if table == "expenses_payments" and paid_on is not None:
                    values["paid_on"] = paid_on
                cur = await conn.execute(
                    f"INSERT INTO {table} ({', '.join(values)}) VALUES ({', '.join(['%s'] * len(values))}) "  # noqa: S608
                    "RETURNING " + ("id" if table == "expenses_expenses" else "expense_id"),
                    tuple(values.values()),
                )
                copies[table] = (await cur.fetchone())[0]  # type: ignore[index]
        await conn.execute(
            "INSERT INTO inbox_invoice_reads (message_id, position, outcome, capture_id) "
            "VALUES (%s, 1, 'registered', %s)",
            (INVOICE_MAIL, capture_id),
        )
    return copies["expenses_expenses"]


async def test_the_proof_of_the_newer_expense_goes_to_it_and_the_older_is_not_asked(world: _World) -> None:
    """R-G79: two expenses of one thread: a file that fits the newer one's payment is filed on it only."""
    await _ready(world)
    rig = _Rig(world)
    await rig.opened()
    newer = await _clone_expense(world, capture_id=INVOICE_ID + 1, paid_on=PAID_ON + timedelta(days=2))
    other_day = f"Operación exitosa\nMonto: S/ 115.80\nFecha: {PAID_ON + timedelta(days=2):%d/%m/%Y}"
    rig.reply(_image("m"), other_day)

    # the older one is not asked, its chat offer goes out; the newer one's proof is filed
    assert sorted(await rig.sweep()) == ["GA-664", "GA-752"]

    async with world.pool.connection() as conn:
        cur = await conn.execute("SELECT expense_id, state FROM expenses_mail_proofs ORDER BY expense_id")
        rows = await cur.fetchall()
    assert [state for _, state in rows] == ["not_proof", "filed"]  # the older one's file is the newer's
    assert rows[1][0] == newer


async def test_the_live_case_an_expense_opened_before_this_code(world: _World) -> None:
    """R-G79: no row in the offers or looks tables, the chat offer already sent, a large inline image."""
    await _ready(world)
    rig = _Rig(world)
    big = PNG + b"live" + b"." * 280_000
    message = rig.reply(big, EXACT_TEXT)
    await rig.opened()
    async with world.pool.connection() as conn:
        await conn.execute("DELETE FROM expenses_mail_offers")
        await conn.execute("DELETE FROM expenses_mail_looks")

    assert await rig.sweep() == ["GA-752"]  # filed; GA-664 is not sent again

    assert await rig.proof_filed()
    assert await rig.ledger() == [(message, "filed")]


async def test_five_files_with_the_proof_last_still_find_it(world: _World) -> None:
    """R-G79: the cap on files counts the files that may be proofs, in the order of the message."""
    await _ready(world)
    rig = _Rig(world)
    files = tuple(MediaFile(b"x" * 100, "text/plain", f"n{n}.txt") for n in range(4))
    proof = MediaFile(_image("n"), "image/png", "proof.png")
    mail = rig.mail.add(
        THREAD, "SENT", received=NOW - timedelta(days=8), attachment_names=("a", "b", "c", "d", "proof.png")
    )
    rig.mail.files[mail.id] = (*files, proof)
    rig.reader._texts[proof.data] = FileText(EXACT_TEXT)
    await rig.opened()

    assert await rig.sweep() == ["GA-752"]


async def test_a_wrong_declared_type_is_read_by_its_bytes(world: _World) -> None:
    """R-G79: the reader gets the type of the real bytes, not the sender's."""
    await _ready(world)
    rig = _Rig(world)
    data = _image("o")
    mail = rig.mail.add(THREAD, "SENT", received=NOW - timedelta(days=8), attachment_names=("p.png",))
    rig.mail.files[mail.id] = (MediaFile(data, "application/pdf", "p.png"),)
    rig.reader._texts[data] = FileText(EXACT_TEXT)
    await rig.opened()

    assert await rig.sweep() == ["GA-752"]
    assert rig.reader.mimes == ["image/png"]


async def test_a_failure_midway_through_a_message_loses_nothing(world: _World) -> None:
    """R-G79: the reader fails on a file; nothing is lost and the next look files the proof."""
    await _ready(world)
    rig = _Rig(world)
    logo, proof = PNG + b"tiny", _image("p")
    mail = rig.mail.add(THREAD, "SENT", received=NOW - timedelta(days=8), attachment_names=("a.png", "b.png"))
    rig.mail.files[mail.id] = (MediaFile(logo, "image/png", "a.png"), MediaFile(proof, "image/png", "b.png"))
    rig.reader._texts[proof] = FileText(EXACT_TEXT)
    await rig.opened()
    reads = rig.reader.read
    failing = [MediaUnavailable()]

    async def read(file: MediaFile) -> FileText:
        if failing:
            raise failing.pop()
        return await reads(file)

    rig.reader.read = read  # type: ignore[method-assign]

    left = await mail_proof.sweep(world.env, world.task)

    assert len(left) == 1
    assert not await rig.proof_filed()
    assert await rig.ledger() == []
    assert await rig.sweep() == ["GA-752"]
    assert await rig.proof_filed()


async def test_the_question_says_when_and_what_was_read(world: _World) -> None:
    """R-G79: GA-753 names the mail's day and the amount and day read, so the person can decide."""
    await _ready(world)
    rig = _Rig(world)
    rig.reply(_image("r"), OTHER_AMOUNT)
    await rig.opened()
    before = await world._max_outbox()

    await mail_proof.sweep(world.env, world.task)

    [message] = [m for m in await world._sent(before) if m.rule_id == "GA-753"]
    assert "S/ 99.00" in message.text
    assert f"{PAID_ON:%d/%m/%Y}" in message.text
    assert f"{(NOW - timedelta(days=8)):%d/%m/%Y}" in message.text


async def test_a_person_who_lost_gastos_is_not_told_the_owner_is(world: _World) -> None:
    """R-G79: the filed-proof notice goes to the owner when the capture's person lost Gastos."""
    await _ready(world)
    rig = _Rig(world)
    rig.reply(_image("s"), EXACT_TEXT)
    await rig.opened()
    async with world.pool.connection() as conn:
        await conn.execute("UPDATE expenses_captured SET person = 'someone-else'")
    before = await world._max_outbox()

    await mail_proof.sweep(world.env, world.task)

    [message] = [m for m in await world._sent(before) if m.rule_id == "GA-752"]
    assert message.recipient != "someone-else"


_MONTHS: Final = (
    "Enero",
    "Febrero",
    "Marzo",
    "Abril",
    "Mayo",
    "Junio",
    "Julio",
    "Agosto",
    "Septiembre",
    "Octubre",
    "Noviembre",
    "Diciembre",
)
#: The text of the owner's real voucher: the amount alone on its line, the day written out.
LIVE_TEXT: Final = (
    "¡Transferencia exitosa!\nS/ 115.80\n"
    f"Martes, {PAID_ON.day} {_MONTHS[PAID_ON.month - 1]} {PAID_ON.year} - 12:06 p.m.\n"
    "Enviado a\nPersona Ejemplo\nMoneda Soles\nDesde\nCorriente Soles\n"
    "Número de operación\n00123456\nMensaje\n"
)


async def _states(world: _World) -> list[str]:
    async with world.pool.connection() as conn:
        cur = await conn.execute("SELECT state FROM expenses_mail_proofs ORDER BY id")
        return [row[0] for row in await cur.fetchall()]


async def test_the_real_vouchers_text_is_filed_without_asking(world: _World) -> None:
    """R-G79: the shape of the owner's own voucher passes the strict rule."""
    await _ready(world)
    rig = _Rig(world)
    rig.reply(_image("live"), LIVE_TEXT)
    await rig.opened()

    assert await rig.sweep() == ["GA-752"]


@pytest.mark.parametrize(
    "text",
    [
        f"Monto: S/ 115.80\nFecha: {PAID_ON:%d/%m/%Y}",
        f"Proforma\nTransferencia\nTotal: S/ 115.80\nFecha: {PAID_ON:%d/%m/%Y}",
        f"Transferencia exitosa\nMonto: S/ 115.80\nFecha: {PAID_ON:%d/%m/%Y}\nFactura F001-5",
        f"NOTA DE VENTA\nTotal: S/ 115.80\nFecha: {PAID_ON:%d/%m/%Y}\nPago: transferencia bancaria",
        f"PRO FORMA\nTotal: S/ 115.80\nFecha: {PAID_ON:%d/%m/%Y}\nConstancia de pago",
        f"TICKET\nTotal: S/ 115.80\nFecha: {PAID_ON:%d/%m/%Y}\nAceptamos Yape y Plin",
        f"Total: S/ 115.80\nFecha: {PAID_ON:%d/%m/%Y}\nIndicar numero de operacion al pagar",
        f"Total: S/ 115.80\nFecha: {PAID_ON:%d/%m/%Y}\nEnviar constancia de pago a ventas",
        f"Total: S/ 115.80\nFecha: {PAID_ON:%d/%m/%Y}\nEnviar la constancia del pago realizado a ventas",
        f"Total: S/ 115.80\nFecha: {PAID_ON:%d/%m/%Y}\nConstancia de pago: enviar a ventas@x.pe",
        f"NOTA DE PEDIDO\nTotal: S/ 115.80\nFecha: {PAID_ON:%d/%m/%Y}\nNumero de operacion",
    ],
    ids=[
        "no-sign-of-a-bank",
        "proforma",
        "invoice-word",
        "paper-paid-by-transfer",
        "pro-forma",
        "takes-yape",
        "operation-number-asked",
        "constancia-sent-to-sales",
        "paid-voucher-to-send",
        "constancia-line-to-send",
        "order-note",
    ],
)
async def test_a_file_that_fits_but_does_not_read_as_a_voucher_is_asked(world: _World, text: str) -> None:
    """R-G79: the amount and day alone never file a file: a bank voucher's own words are needed."""
    await _ready(world)
    rig = _Rig(world)
    rig.reply(_image("p"), text)
    await rig.opened()

    assert await rig.sweep() == ["GA-753"]
    assert not await rig.proof_filed()


async def test_four_small_pictures_then_the_proof_still_find_it(world: _World) -> None:
    """R-G79: logos are dropped before the cap, so they never push the proof out."""
    await _ready(world)
    rig = _Rig(world)
    mail = rig.mail.add(THREAD, "SENT", received=NOW - timedelta(days=8), attachment_names=("a",))
    proof = _image("after-logos")
    logos = [MediaFile(PNG + bytes([n]), "image/png", f"l{n}.png") for n in range(4)]
    rig.mail.files[mail.id] = (*logos, MediaFile(proof, "image/png", "proof.png"))
    rig.reader._texts[proof] = FileText(EXACT_TEXT)
    await rig.opened()

    assert await rig.sweep() == ["GA-752"]


async def test_more_files_than_a_look_takes_are_not_dropped_in_silence(world: _World) -> None:
    """R-G79: eleven candidates: none is filed or lost; the chat offer goes out."""
    await _ready(world)
    rig = _Rig(world)
    mail = rig.mail.add(THREAD, "SENT", received=NOW - timedelta(days=8), attachment_names=("a",))
    many = [MediaFile(_image(f"m{n}"), "image/png", f"m{n}.png") for n in range(11)]
    rig.mail.files[mail.id] = tuple(many)
    for one in many:
        rig.reader._texts[one.data] = FileText(EXACT_TEXT)
    await rig.opened()

    assert await rig.sweep() == ["GA-664"]
    assert not await rig.proof_filed()
    assert rig.reader.calls == 0


def _theirs(rig: _Rig, files: tuple[MediaFile, ...], *, labels: tuple[str, ...] = ("INBOX",)) -> str:
    """A message of the supplier, earlier than the owner's reply, with ``files``."""
    mail = rig.mail.add(THREAD, *labels, received=NOW - timedelta(days=8, hours=3), attachment_names=("a",))
    rig.mail.files[mail.id] = files
    return mail.id


async def test_their_fifth_file_forwarded_by_us_is_not_a_proof(world: _World) -> None:
    """R-G79: the supplier's mail has five files; the owner forwarded the fifth: it is theirs."""
    await _ready(world)
    rig = _Rig(world)
    five = [MediaFile(_image(f"t{n}"), "image/png", f"t{n}.png") for n in range(5)]
    _theirs(rig, tuple(five))
    rig.reply(five[4].data, EXACT_TEXT)
    await rig.opened()

    assert await rig.sweep() == ["GA-664"]
    assert await _states(world) == ["not_proof"]


@pytest.mark.parametrize("labels", [("INBOX",), ("TRASH",), ("SPAM",)])
async def test_their_file_with_no_suffix_in_any_folder_is_not_a_proof(
    world: _World, labels: tuple[str, ...]
) -> None:
    """R-G79: a file of theirs with no suffix, in the trash or spam, still keeps ours from being filed."""
    await _ready(world)
    rig = _Rig(world)
    data = _image("nosuffix")
    _theirs(rig, (MediaFile(data, "image/png", "scan"),), labels=labels)
    rig.reply(data, EXACT_TEXT)
    await rig.opened()

    assert await rig.sweep() == ["GA-664"]
    assert await _states(world) == ["not_proof"]


async def test_their_message_that_could_not_be_read_makes_the_owners_file_asked(world: _World) -> None:
    """R-G79: their message unreadable or cut: the file that fits is asked, never filed."""
    await _ready(world)
    rig = _Rig(world)
    unread = _theirs(rig, ())
    rig.mail.incomplete.add(unread)
    rig.reply(_image("u"), EXACT_TEXT)
    await rig.opened()

    assert await rig.sweep() == ["GA-753"]
    assert not await rig.proof_filed()


async def test_the_question_says_when_their_side_was_not_fully_read(world: _World) -> None:
    """R-G79: an incomplete look at their messages is said in the question, not hidden."""
    await _ready(world)
    rig = _Rig(world)
    rig.mail.incomplete.add(_theirs(rig, ()))
    rig.reply(_image("p"), EXACT_TEXT)
    await rig.opened()
    before = await world._max_outbox()

    await mail_proof.sweep(world.env, world.task)

    [message] = [m for m in await world._sent(before) if m.rule_id == "GA-753"]
    assert "no pude revisar todo el hilo" in message.text


async def test_more_than_six_earlier_messages_of_theirs_is_not_complete(world: _World) -> None:
    """R-G79: the other side is not read past six earlier messages: ask instead."""
    await _ready(world)
    rig = _Rig(world)
    for _ in range(7):
        _theirs(rig, ())
    rig.reply(_image("seven"), EXACT_TEXT)
    await rig.opened()

    assert await rig.sweep() == ["GA-753"]


async def test_their_later_reply_quoting_our_proof_does_not_take_it_away(world: _World) -> None:
    """R-G79: a message of theirs that came AFTER ours may quote our image: the proof is still filed."""
    await _ready(world)
    rig = _Rig(world)
    data = _image("ours")
    rig.reply(data, EXACT_TEXT)
    later = rig.mail.add(THREAD, "INBOX", received=NOW - timedelta(days=7), attachment_names=("q",))
    rig.mail.files[later.id] = (MediaFile(data, "image/png", "quoted.png"),)
    await rig.opened()

    assert await rig.sweep() == ["GA-752"]


async def test_a_file_refused_once_is_not_asked_again_in_a_second_reply(world: _World) -> None:
    """R-G79: the same refused logo sent again, in another message, is decided already."""
    await _ready(world)
    rig = _Rig(world)
    logo = _image("refused")
    rig.reply(logo, OTHER_AMOUNT)
    await rig.opened()
    assert await rig.sweep() == ["GA-753"]
    async with world.pool.connection() as conn:
        await conn.execute("UPDATE expenses_mail_proofs SET state = 'refused'")
    rig.reply(logo, OTHER_AMOUNT)

    assert await rig.sweep() == ["GA-664"]
    assert await _states(world) == ["refused"]


async def test_no_file_is_read_while_a_question_waits(world: _World) -> None:
    """R-G79: one question open in the thread: the reader is not called for anything else."""
    await _ready(world)
    rig = _Rig(world)
    rig.reply(_image("q1"), OTHER_AMOUNT)
    await rig.opened()
    assert await rig.sweep() == ["GA-753"]
    calls = rig.reader.calls
    rig.reply(_image("q2"), OTHER_DAY)

    assert await rig.sweep() == []
    assert rig.reader.calls == calls


async def test_two_exact_siblings_the_older_says_no_and_the_newer_is_asked(world: _World) -> None:
    """R-G79: a file that fits two expenses: the older is asked; after its "No" the newer is asked too."""
    await _ready(world)
    rig = _Rig(world)
    await rig.opened()
    newer = await _clone_expense(world, capture_id=INVOICE_ID + 1)
    rig.reply(_image("two"), EXACT_TEXT)
    assert await rig.sweep() == ["GA-753"]
    async with world.pool.connection() as conn:
        await conn.execute("UPDATE expenses_mail_proofs SET state = 'refused'")
        await mail_proof.wake_thread(conn, newer)

    # the older one's chat offer goes out, and the newer one is asked
    assert sorted(await rig.sweep()) == ["GA-664", "GA-753"]
    assert "filed" not in await _states(world)


async def test_a_proof_that_came_by_chat_meanwhile_is_not_asked(world: _World) -> None:
    """R-G79: the expense no longer waits for its proof: nothing is asked or filed."""
    await _ready(world)
    rig = _Rig(world)
    rig.reply(_image("late"), EXACT_TEXT)
    await rig.opened()
    async with world.pool.connection() as conn:
        await conn.execute("UPDATE expenses_documents SET expected = false WHERE kind = 'payment_proof'")

    assert await rig.sweep() == []
    assert await _states(world) == []


async def test_a_held_offer_older_than_sixty_days_is_not_looked_at(world: _World) -> None:
    """R-G79: the 60-day limit holds for an expense whose chat offer is held too."""
    await _ready(world)
    rig = _Rig(world)
    rig.reply(_image("old"), EXACT_TEXT)
    await rig.opened()
    async with world.pool.connection() as conn:
        await conn.execute("UPDATE expenses_expenses SET created_at = now() - interval '61 days'")

    assert await rig.sweep() == []
    assert rig.reader.calls == 0


async def test_a_drive_failure_is_reported_and_the_next_run_files_the_proof(world: _World) -> None:
    """R-G79: only the mailbox's outage is silent; a Drive failure is left over, then filed."""
    await _ready(world)
    rig = _Rig(world)
    rig.reply(_image("drive"), EXACT_TEXT)
    await rig.opened()
    world.folders.fail("put_file")

    left = await mail_proof.sweep(world.env, world.task)

    assert len(left) == 1
    assert not await rig.proof_filed()
    assert await rig.sweep() == ["GA-752"]


@pytest.mark.parametrize("closed_by", ["proof", "cancelled"])
async def test_a_question_nobody_needs_does_not_hold_the_thread(world: _World, closed_by: str) -> None:
    """R-G79: the open question of an expense with its proof, or cancelled, never stops another one's look."""
    await _ready(world)
    rig = _Rig(world)
    asked = rig.reply(_image("q1"), OTHER_AMOUNT)
    await rig.opened()
    assert await rig.sweep() == ["GA-753"]
    newer = await _clone_expense(world, capture_id=INVOICE_ID + 1, paid_on=PAID_ON + timedelta(days=2))
    theirs = f"Operación exitosa\nMonto: S/ 115.80\nFecha: {PAID_ON + timedelta(days=2):%d/%m/%Y}"
    rig.reply(_image("q2"), theirs)
    assert await rig.sweep() == []  # the question is still open: nothing is read
    del rig.mail.messages[asked]  # so that only the newer one's proof is left to decide

    async with world.pool.connection() as conn:
        if closed_by == "proof":
            await conn.execute(
                "UPDATE expenses_documents SET file_id = 'x', file_name = 'Pago_01.png' "
                "WHERE kind = 'payment_proof' AND expense_id <> %s",
                (newer,),
            )
        else:
            await conn.execute(
                "UPDATE expenses_expenses SET state = 'cancelled', cancelled_at = now() WHERE id <> %s",
                (newer,),
            )

    assert await rig.sweep() == ["GA-752"]


async def test_a_file_that_fits_no_expense_of_two_is_asked_about_none(world: _World) -> None:
    """R-G79: with two expenses waiting nobody can tell whose an unknown file is: both chat offers stand."""
    await _ready(world)
    rig = _Rig(world)
    await rig.opened()
    await _clone_expense(world, capture_id=INVOICE_ID + 1)
    rig.reply(_image("whose"), "")

    assert await rig.sweep() == ["GA-664"]  # the first one's held offer; the second one has none held
    assert [state for _, state in await rig.ledger()] == ["not_proof", "not_proof"]


async def test_more_expenses_than_one_run_takes_are_all_looked_at(
    world: _World, monkeypatch: pytest.MonkeyPatch
) -> None:
    """R-G79: a run takes a few expenses; the ones left come first in the next."""
    monkeypatch.setattr(mail_proof, "_MAX_TARGETS", 1)
    monkeypatch.setattr(mail_proof, "_LOOK_EVERY_SECONDS", 600)
    monkeypatch.setattr(mail_proof, "_LOOK_SLOW_SECONDS", 3600)
    await _ready(world)
    rig = _Rig(world)
    await rig.opened()
    newer = await _clone_expense(world, capture_id=INVOICE_ID + 1)

    await rig.sweep()
    await rig.sweep()

    async with world.pool.connection() as conn:
        cur = await conn.execute("SELECT expense_id FROM expenses_mail_looks")
        looked = {row[0] for row in await cur.fetchall()}
    assert len(looked) == 2
    assert newer in looked


async def test_a_later_exact_proof_is_filed_before_an_older_unclear_file_is_asked(world: _World) -> None:
    """R-G79: the question about an older file waits until every file of the thread was read."""
    await _ready(world)
    rig = _Rig(world)
    rig.reply(_image("older"), OTHER_AMOUNT, ago=timedelta(days=9))
    rig.reply(_image("later"), EXACT_TEXT, ago=timedelta(days=8))
    await rig.opened()

    assert await rig.sweep() == ["GA-752"]
    assert await rig.proof_filed()


async def test_a_later_file_that_cannot_be_read_yet_is_not_passed_over(world: _World) -> None:
    """R-G79: the unreadable later file may be the proof: no question is sent, the next look files it."""
    await _ready(world)
    rig = _Rig(world)
    rig.reply(_image("older"), OTHER_AMOUNT, ago=timedelta(days=9))
    later = _image("later")
    rig.reply(later, EXACT_TEXT, ago=timedelta(days=8))
    read = rig.reader.read
    down = True

    async def flaky(file: MediaFile) -> FileText:
        if down and file.data == later:
            raise MediaUnavailable("down")
        return await read(file)

    rig.reader.read = flaky
    await rig.opened()
    before = await world._max_outbox()
    left = await mail_proof.sweep(world.env, world.task)

    assert len(left) == 1
    assert left[0].endswith("(unavailable)")
    assert _rules(await world._sent(before)) == []
    down = False
    async with world.pool.connection() as conn:
        await conn.execute("DELETE FROM expenses_mail_looks")
    assert await rig.sweep() == ["GA-752"]


async def test_the_voucher_rule_runs_in_linear_time_on_many_blank_lines() -> None:
    """R-G79: a file with thousands of blank lines must not stall the event loop."""
    started = time.perf_counter()
    assert mail_proof._BANK_SIGN.search("\n" * 80_000) is None
    assert time.perf_counter() - started < 1
