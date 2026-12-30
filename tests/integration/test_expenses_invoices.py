"""Finding and filing supplier invoices, against real Postgres and a fake mailbox and sheet (R-G20)."""

from __future__ import annotations

import asyncio
import re
from collections.abc import AsyncIterator, Awaitable, Callable
from dataclasses import dataclass, field, replace
from datetime import date, timedelta
from decimal import Decimal
from pathlib import Path
from unittest.mock import AsyncMock

import pytest
import pytest_asyncio

from integration.catalog_chat import (  # noqa: F401  clean_catalog_chat is autouse once imported
    DB_CHATTER,
    OWNER,
    clean_catalog_chat,
)
from integration.expenses_db import add_party, category_id, clear_expenses
from integration.expenses_fakes import FakeFolders, FakeReader, FakeSheet
from integration.test_expenses_after import ACCOUNT, NOW, Pool, _World
from integration.test_kernel_capture_lookup import _RUC, _invoice, clean  # noqa: F401  autouse
from invoicebot.channels.base import OutboundMessage
from invoicebot.kernel.files import FileText, MediaFile
from invoicebot.kernel.mail import MailMessage
from invoicebot.kernel.registry import TaskContext
from invoicebot.kernel.storage import StorageUnavailable
from invoicebot.modules.expenses import api, capture_store, changes, drive, expenses, invoices, sync
from invoicebot.modules.expenses.capture_store import ATTACH_BY_HAND, EXPENSE_QUESTION, Captured
from invoicebot.modules.expenses.records import Expense, ExpensesEnv, NewPayment

pytestmark = pytest.mark.asyncio(loop_scope="session")

_ARRIVED = date(2026, 11, 14)
_OTHER_RUC = "20999999992"


@pytest_asyncio.fixture(autouse=True, loop_scope="session")
async def _no_expenses(db_pool: Pool) -> AsyncIterator[None]:
    async with db_pool.connection() as conn:
        await clear_expenses(conn)
    yield
    async with db_pool.connection() as conn:
        await clear_expenses(conn)


@dataclass
class _Mail:
    """A ``MailSearch`` over the messages put in it; ``during`` runs while a search is in progress."""

    messages: list[MailMessage] = field(default_factory=list)
    texts: dict[bytes, FileText] = field(default_factory=dict)
    during: Callable[[], Awaitable[None]] | None = None
    down: bool = False
    asked: list[date] = field(default_factory=list)

    async def find(self, term: str, since: date) -> list[MailMessage]:
        assert term == _RUC
        self.asked.append(since)
        if self.down:
            raise StorageUnavailable("mailbox down")
        if self.during is not None:
            await self.during()
        return [m for m in self.messages if m.received >= since]

    def deliver(
        self,
        doc: str = "F001-5",
        total: str | None = "1200.00",
        currency: str = "PEN",
        issuer: str = _RUC,
        *,
        pdf: bool = True,
        sender: str = "someone@example.com",
    ) -> None:
        """Put one message with a PDF and, when ``total`` is given, its XML."""
        files = []
        if pdf:
            data = f"%PDF-{doc}".encode()
            files.append(MediaFile(data=data, mime="application/pdf", name=f"{issuer}-{doc}.pdf"))
        if total is not None:
            data = f"xml {doc}".encode()
            files.append(MediaFile(data=data, mime="text/xml", name=f"{doc}.xml"))
            self.texts[data] = FileText(
                "", doc=doc, total=Decimal(total), currency=currency, issuer=issuer, kind="factura"
            )
        self.messages.append(MailMessage(_ARRIVED, tuple(files), sender, "Su factura"))


@dataclass
class _Search:
    world: _World
    env: ExpensesEnv
    mail: _Mail
    run_in: Callable[[], Awaitable[list[OutboundMessage]]]
    party_id: int

    async def expense(
        self, *, amount: str | None = "1200.00", creator: str = OWNER, tip: str | None = None
    ) -> Expense:
        """Open an expense of the vendor, paid unless ``amount`` is None, with its book row written.

        ``tip`` is the part of ``amount`` kept as a confirmed tip (R-G59).
        """
        payment = None
        if amount is not None:
            kept = None if tip is None else Decimal(tip)
            payment = NewPayment(Decimal(amount), "PEN", _ARRIVED, ACCOUNT, "jpg", tip=kept)
        async with self.world.pool.connection() as conn:
            expense, staged = await api.create_expense(
                conn,
                {"admin"},
                self.env,
                person=creator,
                opened_at=NOW,
                party_id=self.party_id,
                short_name="Grifo Sur",
                category_id=await category_id(conn, "Combustible"),
                payment=payment,
                proof=None if payment is None else b"proof",
                now=NOW,
            )
        if staged is not None:
            await drive.stage(self.env.data_dir, staged)
        chat = self.world.chat()
        await self.world.run(chat, lambda task: sync.run(self.env, task))
        return expense

    async def capture(self, numero: int = 5, *, total: str | None = "1200.00", currency: str = "PEN") -> None:
        """Have capture deliver the vendor's factura ``F001-<numero>`` with its PDF."""
        padded = f"{numero:08}"
        pdf = self.world.tmp_path / f"captured-{padded}.pdf"
        pdf.write_bytes(f"%PDF-captured-{padded}".encode())
        async with self.world.pool.connection() as conn:
            await _invoice(conn, padded, pdf, fecha=_ARRIVED)
            await conn.execute(
                "UPDATE invoices SET total = %s, moneda = %s WHERE numero = %s",
                (None if total is None else Decimal(total), currency, padded),
            )

    async def get(self, expense: Expense) -> Expense:
        async with self.world.pool.connection() as conn:
            found = await expenses.get(conn, expense.id)
        assert found is not None
        return found


@pytest_asyncio.fixture(loop_scope="session")
async def search(db_pool: Pool, tmp_path: Path) -> _Search:
    world = _World(db_pool, tmp_path, FakeFolders("root"), FakeSheet())
    chat = world.chat()
    mail = _Mail()
    env = replace(await world.env(chat), mail=mail, reader=FakeReader(mail.texts))

    async def run() -> list[OutboundMessage]:
        return await world.run(chat, lambda task: invoices.run(env, task))

    async with db_pool.connection() as conn:
        party_id = await add_party(conn, "Grifo Sur", ruc=_RUC)
    return _Search(world, env, mail, run, party_id)


def _rules(sent: list[OutboundMessage]) -> list[str | None]:
    return [message.rule_id for message in sent]


async def hold_receipt(
    pool: Pool,
    state: str = "waiting",
    *,
    told: str | None = None,
    asked: int | None = None,
    refused: tuple[int, ...] = (),
    total: str = "1200.00",
) -> None:
    """Have Gastos hold the receipt of the vendor's ``F001-5``, as the capture flow left it (R-G63).

    ``asked`` is the expense GA-631 asked about or GA-616 named, and ``refused`` the expenses a person
    said it is not of.
    """
    receipt = Captured(
        invoice_id=1,
        state=state,
        sender=OWNER,
        ruc=_RUC,
        issuer_name="Grifo Sur",
        kind="factura",
        doc="F001-5",
        total=Decimal(total),
        currency="PEN",
        issued_on=_ARRIVED,
        told=told,
        asked_expense=asked,
        refused_expenses=refused,
    )
    async with pool.connection() as conn:
        await capture_store.save(conn, receipt)


async def test_one_equal_candidate_is_filed_and_the_row_rewritten(search: _Search) -> None:
    """R-G20, R-G16: saved at the expense folder's level, the book row cleared, GA-019 once to the owner."""
    expense = await search.expense()
    await search.capture()

    sent = await search.run_in()

    assert _rules(sent) == ["GA-019"]
    assert "F001-5 de Grifo Sur por S/ 1,200.00" in sent[0].text
    assert (await search.get(expense)).invoice_doc == "F001-5"
    [(state, concept)] = await search.world.book_states()
    assert (state, concept.endswith("-- F001-5")) == ("present", True)
    assert "-- F001-5" in str(search.world.sheet.writes[-1])


async def test_the_search_starts_the_set_number_of_days_before(search: _Search) -> None:
    """R-G20, R-A25: the window is the setting in use, 15 days unless changed."""
    await search.expense()
    await search.run_in()
    shorter = search.env.settings.model_copy(update={"invoice_days_before": 5})

    env = replace(search.env, settings=shorter)
    await search.world.run(search.world.chat(), lambda task: invoices.run(env, task))

    first, second = search.mail.asked
    assert second - first == timedelta(days=10)


async def test_a_mailed_invoice_is_offered_never_filed(search: _Search) -> None:
    """R-G20, E-D093: even the one candidate with the paid total waits for a person."""
    expense = await search.expense()
    search.mail.deliver()

    sent = await search.run_in()

    assert _rules(sent) == ["GA-020"]
    assert [b.title for b in sent[0].buttons] == ["F001-5", "Ninguno", "Después"]
    assert (await search.get(expense)).invoice_state == "missing"


async def _hold_in_capture(search: _Search, *, state: str, purged: bool = False) -> None:
    """Have capture hold the vendor's factura F001-5 in ``state``; ``purged`` leaves its PDF missing."""
    pdf = search.world.tmp_path / "held.pdf"
    if not purged:
        pdf.write_bytes(b"%PDF-held")
    async with search.world.pool.connection() as conn:
        await _invoice(conn, "00000005", pdf, fecha=_ARRIVED, state=state)


async def test_a_mailed_number_capture_holds_in_flight_is_not_offered(search: _Search) -> None:
    """R-G20, inbox R-I19: a number capture already holds, not yet delivered, is left out of GA-020."""
    expense = await search.expense()
    search.mail.deliver()
    await _hold_in_capture(search, state="VALIDATING")

    assert _rules(await search.run_in()) == []
    assert (await search.get(expense)).invoice_state == "missing"


@pytest.mark.parametrize("state", ["CANCELLED", "FAILED"])
async def test_a_mailed_number_capture_gave_up_is_offered_as_before(search: _Search, state: str) -> None:
    """R-G20: a cancelled or failed capture invoice holds nothing."""
    await search.expense()
    search.mail.deliver()
    await _hold_in_capture(search, state=state)

    assert _rules(await search.run_in()) == ["GA-020"]


async def test_a_mailed_number_delivered_with_its_pdf_purged_is_still_offered(search: _Search) -> None:
    """R-G20: delivery deletes the PDF, so a delivered number is no reason to hide the mailed copy."""
    await search.expense()
    search.mail.deliver()
    await _hold_in_capture(search, state="DONE", purged=True)

    assert _rules(await search.run_in()) == ["GA-020"]


async def test_a_number_capture_delivered_too_is_filed_from_capture(search: _Search) -> None:
    """E-D093: the copy capture checked wins over the mailed one."""
    expense = await search.expense()
    search.mail.deliver()
    await search.capture()

    assert _rules(await search.run_in()) == ["GA-019"]
    assert (await search.get(expense)).invoice_doc == "F001-5"
    saved = [args[2] for call, args in search.world.folders.calls if call == "put_file"]
    assert saved[-1] == b"%PDF-captured-00000005"


async def test_the_creator_and_the_owner_are_both_told(search: _Search) -> None:
    """R-G20: GA-019 to the expense's creator and the admin."""
    person = await search.world.chat(DB_CHATTER).ready()
    await search.expense(creator=person)
    await search.capture()

    sent = await search.run_in()

    assert _rules(sent) == ["GA-019", "GA-019"]
    assert len({message.recipient for message in sent}) == 2


@pytest.mark.parametrize(
    "deliveries",
    [
        [{"total": "1199.99"}],
        [{"total": None}],
        [{"currency": "USD"}],
        [{}, {"numero": 6}],
    ],
    ids=["other-total", "no-total", "other-currency", "two-candidates"],
)
async def test_any_doubt_asks_and_files_nothing(search: _Search, deliveries: list[dict[str, object]]) -> None:
    """R-G20: GA-020 with the candidates and "Ninguno"."""
    expense = await search.expense()
    for delivery in deliveries:
        await search.capture(**delivery)  # type: ignore[arg-type]  # the cases name real arguments

    sent = await search.run_in()

    assert _rules(sent) == ["GA-020"]
    assert [b.title for b in sent[0].buttons] == [
        *["F001-5", "F001-6"][: len(deliveries)],
        "Ninguno",
        "Después",
    ]
    assert sent[0].buttons[0].id.endswith(f"_{expense.id}_F001-5")
    assert (await search.get(expense)).invoice_state == "missing"


async def test_a_kept_tip_is_taken_off_what_was_paid(search: _Search) -> None:
    """R-G20, R-G59: 115.80 paid with a tip of 3.00 kept is the invoice of 112.80 in full: filed alone."""
    expense = await search.expense(amount="115.80", tip="3.00")
    await search.capture(total="112.80")

    sent = await search.run_in()

    assert _rules(sent) == ["GA-019"]
    assert (await search.get(expense)).invoice_doc == "F001-5"


@pytest.mark.parametrize(
    ("amount", "tip"), [("115.80", None), ("112.80", "3.00")], ids=["paid-over", "tip-inside-the-total"]
)
async def test_a_payment_that_is_not_the_total_plus_the_tip_is_asked(
    search: _Search, amount: str, tip: str | None
) -> None:
    """R-G20, R-G59: without a kept tip 115.80 is not 112.80, and 112.80 with a tip of 3.00 paid 109.80."""
    expense = await search.expense(amount=amount, tip=tip)
    await search.capture(total="112.80")

    sent = await search.run_in()

    assert _rules(sent) == ["GA-020"]
    assert (await search.get(expense)).invoice_state == "missing"


async def test_two_expenses_waiting_for_the_vendor_are_both_asked(search: _Search) -> None:
    """R-G20: one invoice, two expenses it could be of."""
    first, second = await search.expense(), await search.expense()
    await search.capture()

    sent = await search.run_in()

    assert _rules(sent) == ["GA-020", "GA-020"]
    assert [(await search.get(e)).invoice_state for e in (first, second)] == ["missing", "missing"]


async def test_a_declined_invoice_is_never_filed_by_itself(search: _Search) -> None:
    """R-G20, E-D088: "Ninguno" stands, also once the expense is the only one the invoice fits."""
    first, second = await search.expense(), await search.expense()
    await search.capture()
    await search.run_in()
    async with search.world.pool.connection() as conn:
        await invoices.decline(conn, first, person=OWNER, now=NOW)
        await conn.execute(
            "UPDATE expenses_expenses SET invoice_state = 'not_applicable' WHERE id = %s", (second.id,)
        )

    sent = await search.run_in()

    assert sent == []
    assert (await search.get(first)).invoice_state == "missing"


async def test_another_number_is_still_filed_after_ninguno(search: _Search) -> None:
    """R-G20, E-D088: "Ninguno" holds for the numbers that were shown, not for the expense."""
    expense = await search.expense()
    await search.capture(total="900.00")
    await search.run_in()
    async with search.world.pool.connection() as conn:
        await invoices.decline(conn, expense, person=OWNER, now=NOW)
        # F001-5 is no longer on offer, so F001-6 is the only candidate.
        await conn.execute(
            "DELETE FROM files WHERE invoice_id = (SELECT id FROM invoices WHERE numero = %s)", (f"{5:08}",)
        )
        await conn.execute("DELETE FROM invoices WHERE numero = %s", (f"{5:08}",))
    await search.capture(6)

    await search.run_in()

    assert (await search.get(expense)).invoice_doc == "F001-6"


async def test_an_expense_with_no_payment_is_asked(search: _Search) -> None:
    """R-G20: nothing to compare the total with."""
    await search.expense(amount=None)
    search.mail.deliver()

    sent = await search.run_in()

    assert _rules(sent) == ["GA-020"]
    assert "(pagado ninguno)" in sent[0].text


async def test_nine_mailed_candidates_show_three_then_more_and_none(search: _Search) -> None:
    """R-G20, E-D191: a shorter page, so each sender and subject fit the message."""
    expense = await search.expense()
    for number in range(1, 10):
        search.mail.deliver(doc=f"F001-{number}")

    [sent] = await search.run_in()

    assert len(sent.buttons) == 6
    assert [b.id for b in sent.buttons[-3:]] == [
        f"gas_invmore_{expense.id}_3",
        f"gas_invnone_{expense.id}",
        "gas_later",
    ]


async def test_a_full_list_fits_ten_rows_on_every_page_and_keeps_every_candidate(search: _Search) -> None:
    """R-K46: a full GA-020 list, on page 1 and on a middle page, has at most 10 rows and no gap."""
    expense = await search.expense()
    for number in range(1, 15):
        await search.capture(number, total=None)

    [first] = await search.run_in()
    pages = [first]
    for offset in (6, 12):
        job = invoices.next_page(search.env, expense.id, offset, person=OWNER)
        [page] = await search.world.run(search.world.chat(), job)
        pages.append(page)

    assert all(len(page.buttons) <= 10 for page in pages)
    docs = [b.title for page in pages for b in page.buttons if b.title.startswith("F001-")]
    assert sorted(docs) == sorted(f"F001-{number}" for number in range(1, 15))
    assert [page.buttons[-1].id for page in pages[:2]] == ["gas_later", "gas_later"]


async def test_a_number_already_filed_is_skipped(search: _Search) -> None:
    """R-G20: the vendor's invoice on one expense is no candidate for another."""
    await search.capture()
    await search.expense()
    await search.run_in()
    await search.expense()

    assert await search.run_in() == []


@pytest.mark.parametrize(
    "delivery",
    [{"pdf": False}, {"issuer": _OTHER_RUC}],
    ids=["xml-without-pdf", "another-issuer"],
)
async def test_a_message_without_the_vendors_pdf_offers_nothing(
    search: _Search, delivery: dict[str, str | bool]
) -> None:
    """R-G10, R-G20: no PDF, or another company's document."""
    await search.expense()
    search.mail.deliver(**delivery)  # type: ignore[arg-type]  # the cases name real arguments

    assert await search.run_in() == []


@pytest.mark.parametrize("action", ["files", "marks_none"])
async def test_what_a_person_does_during_the_search_stands(search: _Search, action: str) -> None:
    """R-G20: the expense is read again before filing."""
    expense = await search.expense()
    await search.capture()

    async def act() -> None:
        async with search.world.pool.connection() as conn:
            if action == "marks_none":
                await changes.mark_no_invoice(conn, expense.id, actor=OWNER, now=NOW)
                return
            async with search.env.lock:
                await api.file_document(
                    conn,
                    {"admin"},
                    search.env,
                    person=OWNER,
                    expense_id=expense.id,
                    kind="invoice",
                    label=None,
                    data=b"mine",
                    ext="pdf",
                    mime="application/pdf",
                    invoice=("factura", "F009-1", Decimal("1200.00"), "PEN"),
                    now=NOW,
                )

    search.mail.during = act

    assert await search.run_in() == []
    after = await search.get(expense)
    assert after.invoice_doc == ("F009-1" if action == "files" else None)


async def test_a_second_payment_during_the_search_turns_it_into_a_question(search: _Search) -> None:
    """R-G20: the total is compared with the payments as they are when filing."""
    expense = await search.expense()
    await search.capture()

    async def pay() -> None:
        async with search.world.pool.connection() as conn:
            payment = NewPayment(Decimal("1.00"), "PEN", _ARRIVED + timedelta(days=1), ACCOUNT, "jpg")
            await changes.add_payment(conn, expense.id, payment, actor=OWNER, now=NOW)

    search.mail.during = pay

    assert _rules(await search.run_in()) == ["GA-020"]
    assert (await search.get(expense)).invoice_state == "missing"


async def test_identical_rows_are_asked_of_every_holder(search: _Search) -> None:
    """R-G16: the daily filing asks each profile holding ``gastos``."""
    person = await search.world.chat(DB_CHATTER).ready()
    await search.expense()
    await search.capture()
    [grid] = [g for key, g in search.world.sheet.grid.items() if key[0] == "book-sheet-id"]
    last = max(grid)
    grid[last + 1] = list(grid[last])
    grid[last + 2] = list(grid.pop(last))

    sent = await search.run_in()

    asked = [message.recipient for message in sent if message.rule_id == "GA-022"]
    assert len(asked) == len(set(asked)) >= 2
    assert person  # the second holder


async def test_with_the_mailbox_down_captures_invoices_are_still_filed(
    search: _Search, tmp_path: Path
) -> None:
    """R-G20: capture is searched first."""
    pdf = tmp_path / "captured.pdf"
    pdf.write_bytes(b"captured")
    expense = await search.expense(amount="118.00")
    async with search.world.pool.connection() as conn:
        await _invoice(conn, "00000007", pdf, fecha=_ARRIVED)
    search.mail.down = True

    assert _rules(await search.run_in()) == ["GA-019"]
    assert (await search.get(expense)).invoice_doc == "F001-7"


async def test_the_same_candidates_are_not_asked_again_until_a_new_one(search: _Search) -> None:
    """R-G20: an unanswered question is not repeated; a new number asks again."""
    await search.expense()
    search.mail.deliver(total=None)
    assert _rules(await search.run_in()) == ["GA-020"]
    assert await search.run_in() == []

    search.mail.deliver(doc="F001-6", total=None)

    assert _rules(await search.run_in()) == ["GA-020"]


async def test_a_pick_with_the_mailbox_down_says_so(search: _Search) -> None:
    """R-G20: a chosen invoice that cannot be fetched is not dropped silently (GA-038)."""
    expense = await search.expense()
    search.mail.down = True
    job = invoices.pick(search.env, expense.id, "F001-5", person=OWNER)

    sent = await search.world.run(search.world.chat(), job)

    assert _rules(sent) == ["GA-038"]
    assert (await search.get(expense)).invoice_doc is None


async def test_a_mailed_file_that_is_no_pdf_is_not_offered(search: _Search) -> None:
    """R-G10: only real PDF bytes can become the invoice."""
    await search.expense()
    name = f"{_RUC}-F001-5.pdf"
    fake = MediaFile(data=b"<html>", mime="application/pdf", name=name)
    search.mail.messages.append(MailMessage(_ARRIVED, (fake,)))

    assert await search.run_in() == []


async def test_an_unreadable_mailbox_leaves_the_search_incomplete(
    search: _Search, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """R-G20, BR-O06: the next run searches again, and this one says it left work undone."""
    await search.expense()
    monkeypatch.setattr(search.env.mail, "find", AsyncMock(side_effect=StorageUnavailable("down")))
    results: list[bool] = []

    async def run(task: TaskContext) -> None:
        results.append(await invoices.run(search.env, task))

    await search.world.run(search.world.chat(), run)

    assert results == [False]
    assert re.search(r"mailbox could not be read \(StorageUnavailable at \w+\.py:\d+[^)]*\)", caplog.text)


async def test_expenses_left_by_an_unavailable_store_are_logged_once_with_a_count(
    search: _Search, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """R-G20, BR-O06: two expenses left for the next run make one log line with the count and the place."""
    await search.expense()
    await search.expense()
    monkeypatch.setattr(invoices, "_search", AsyncMock(side_effect=StorageUnavailable("down")))

    await search.world.run(search.world.chat(), lambda task: invoices.run(search.env, task))

    [line] = [r.getMessage() for r in caplog.records if "left for the next run" in r.getMessage()]
    assert re.search(r"2 invoice\(s\) left for the next run \(StorageUnavailable at \w+\.py:\d+", line)


@pytest.mark.parametrize("mailed_too", [False, True], ids=["captured", "captured-and-mailed"])
async def test_a_receipt_asked_about_the_expense_is_left_to_that_question(
    search: _Search, mailed_too: bool
) -> None:
    """R-G20, R-G63: GA-631 asked about this expense, so no GA-020 and no filing, from capture or the mail."""
    expense = await search.expense()
    await search.capture()
    if mailed_too:
        search.mail.deliver()
    await hold_receipt(search.world.pool, told=EXPENSE_QUESTION, asked=expense.id)

    assert await search.run_in() == []
    assert (await search.get(expense)).invoice_state == "missing"


async def test_a_receipt_asked_about_another_expense_is_offered_for_this_one(search: _Search) -> None:
    """R-G20, R-G63: the question names one expense; the vendor's other one is asked as today."""
    first, second = await search.expense(), await search.expense()
    await search.capture()
    await hold_receipt(search.world.pool, told=EXPENSE_QUESTION, asked=first.id)

    sent = await search.run_in()

    assert _rules(sent) == ["GA-020"]
    assert sent[0].buttons[0].id.endswith(f"_{second.id}_F001-5")
    assert [(await search.get(e)).invoice_state for e in (first, second)] == ["missing", "missing"]


async def test_a_receipt_refused_for_the_expense_is_not_offered_for_it(search: _Search) -> None:
    """R-G63: "No, es otro gasto" stands whatever the receipt does next, here asked about a bank line."""
    expense = await search.expense()
    await search.capture()
    await hold_receipt(search.world.pool, "asked", refused=(expense.id,))

    assert await search.run_in() == []
    assert (await search.get(expense)).invoice_state == "missing"


@pytest.mark.parametrize(
    ("state", "told"),
    [("waiting", ATTACH_BY_HAND), ("known", EXPENSE_QUESTION), ("done", EXPENSE_QUESTION), (None, None)],
    ids=["told-to-attach-by-hand", "known", "done", "no-receipt"],
)
async def test_a_receipt_with_no_question_open_is_filed_as_today(
    search: _Search, state: str | None, told: str | None
) -> None:
    """R-G20, R-G63: a waiting receipt told GA-616, a known or done one and none at all hold nothing back."""
    expense = await search.expense()
    await search.capture()
    if state is not None:
        await hold_receipt(search.world.pool, state, told=told, asked=expense.id)

    assert _rules(await search.run_in()) == ["GA-019"]
    assert (await search.get(expense)).invoice_doc == "F001-5"


@pytest.mark.parametrize("told", [EXPENSE_QUESTION, ATTACH_BY_HAND], ids=["asked", "told-to-attach-by-hand"])
async def test_a_dropped_receipt_stays_out_of_the_expense_that_held_it(search: _Search, told: str) -> None:
    """R-G20, R-G68: said to be no expense after GA-631 or GA-616 about this one: no filing and no GA-020."""
    expense = await search.expense()
    await search.capture()
    await hold_receipt(search.world.pool, "dropped", told=told, asked=expense.id)

    assert await search.run_in() == []
    assert (await search.get(expense)).invoice_state == "missing"


async def test_a_receipt_waiting_for_its_statement_is_offered_for_a_part_payment(search: _Search) -> None:
    """R-G20, R-G63: 50.00 paid of 112.80 is not the capture flow's to ask; GA-020 as today."""
    expense = await search.expense(amount="50.00")
    await search.capture(total="112.80")
    await hold_receipt(search.world.pool, told="GA-623", total="112.80")

    sent = await search.run_in()

    assert _rules(sent) == ["GA-020"]
    assert sent[0].buttons[0].id.endswith(f"_{expense.id}_F001-5")


async def test_two_filings_of_one_number_at_once_file_it_once(search: _Search) -> None:
    """R-G20: ``env.lock`` and the row lock serialize two expenses of one vendor taking one number."""
    first = await search.expense()
    second = await search.expense()
    candidate = invoices.Candidate("F001-9", "factura", Decimal("1200.00"), "PEN", b"%PDF-9")

    async def file(expense: Expense) -> bool:
        sent: list[bool] = []

        async def job(task: TaskContext) -> bool:
            sent.append(await invoices.file_candidate(search.env, task, expense.id, candidate))
            return True

        await search.world.run(search.world.chat(), job)
        return sent[0]

    results = await asyncio.gather(file(first), file(second))

    assert sorted(results) == [False, True]
    docs = [(await search.get(e)).invoice_doc for e in (first, second)]
    assert sorted(doc or "" for doc in docs) == ["", "F001-9"]
