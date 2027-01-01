"""A receipt from abroad in a listed address's mail registers by itself, or asks (R-I25, R-G81)."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Awaitable, Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest
import pytest_asyncio
from mail_rig import FakeMail
from psycopg import AsyncConnection

from integration.catalog_chat import OWNER, CatalogChat
from integration.catalog_db import COMPANY_RUC, catalog_fake_sunat, clear_catalog
from integration.expenses_db import clear_expenses
from integration.expenses_fakes import SETTINGS, FakeFolders, FakeMedia, FakeReader, FakeSheet
from integration.inbox_chat import (
    Pool,
    _empty_inbox,  # noqa: F401  autouse
    arrive,
    buttons,
    watching,
)
from integration.task_context import task_context
from invoicebot.channels.base import OutboundMessage
from invoicebot.kernel.files import FileText, MediaFile
from invoicebot.kernel.storage import StorageUnavailable
from invoicebot.kernel.wiring import ModuleDeps
from invoicebot.modules import AVAILABLE
from invoicebot.modules.catalog import api as catalog_api
from invoicebot.modules.catalog import parties, vendor_mail
from invoicebot.modules.expenses import api as expenses_api
from invoicebot.modules.expenses import changes, expenses, mail_annul, mail_auto_notice, mail_auto_run
from invoicebot.modules.expenses.mail_auto import AUTO_ACTOR

pytestmark = pytest.mark.asyncio(loop_scope="session")

SELLER = "billing@nube-sur.example"
VENDOR = "Nube Sur"
#: The company mailbox's own address: a mail registers by itself only when it is among its To or Cc (R-G81).
COMPANY = "ventas@empresa.example"
OTHER_CUSTOMER = "cliente@otra-empresa.example"
#: Every moment is counted back from now: the inbox list keeps only the last 30 days (R-I6).
NOW = datetime.now(UTC).replace(microsecond=0)
LISTED_AT = NOW - timedelta(days=20)
BASE_RECEIVED = NOW - timedelta(days=25)
RECEIVED = NOW - timedelta(days=1)
BEFORE_LISTING = NOW - timedelta(days=22)
TEXTS: dict[bytes, FileText] = {}


def _day(days_ago: int) -> str:
    """A day as a receipt from abroad prints it: ``December 28, 2026``."""
    return (NOW - timedelta(days=days_ago)).strftime("%B %d, %Y").replace(" 0", " ")


def _paper(number: str, amount: str = "$105.00", *, day: str = "", seller: str = VENDOR) -> MediaFile:
    """A receipt PDF whose text the fake reader knows; every number and amount is its own file."""
    day = day or _day(3)
    data = f"%PDF-1.7 {number} {amount} {day} {seller}".encode()
    TEXTS[data] = FileText(
        f"Receipt\n{seller}, Inc.\nReceipt number {number}\nDate paid {day}\nAmount paid {amount}"
    )
    return MediaFile(data, "application/pdf", f"Receipt-{number}.pdf")


BASE = _paper("2713-0000-0001", "$100.00", day=_day(25))
NEXT = _paper("2713-0000-0002")


@pytest_asyncio.fixture(autouse=True, loop_scope="session")
async def _clean(db_pool: Pool) -> AsyncIterator[None]:
    async with db_pool.connection() as conn:
        await clear_expenses(conn)
        await clear_catalog(conn)
        await conn.execute("DELETE FROM k_audit WHERE action LIKE 'vendor_mail%' OR action LIKE 'abroad_%'")
        await conn.execute("DELETE FROM catalog_vendor_mail_listed")
    yield
    async with db_pool.connection() as conn:
        await clear_expenses(conn)


@dataclass
class Rig:
    """One chat with its fake mailbox, Drive and the module dependencies."""

    chat: CatalogChat
    mail: FakeMail
    folders: FakeFolders
    deps: ModuleDeps
    pool: Pool

    def send(
        self,
        *files: MediaFile,
        received: datetime = RECEIVED,
        sender: str = SELLER,
        verified: bool = True,
        thread: str | None = None,
        recipients: tuple[str, ...] = (COMPANY,),
    ) -> str:
        """Put a mail in the mailbox; return its message id."""
        sent = self.mail.add(
            thread or f"t{len(self.mail.messages)}",
            subject="Your receipt",
            sender=sender,
            attachment_names=tuple(file.name for file in files),
            verified=verified,
            received=received,
            recipients=recipients,
            plain_recipients=recipients,
        )
        self.mail.files[sent.id] = files
        return sent.id

    async def run(self, now: datetime = NOW) -> None:
        """Let the mail watcher read what is new, then run the inbox's automatic-receipt task once."""
        await arrive(self.chat)
        door = self.chat._intake.front_door  # type: ignore[union-attr]  # a message was delivered
        assert door is not None
        inbox = door.registry.by_name("inbox")
        assert inbox is not None
        [task] = [each for each in inbox.periodic if each.key == "auto_receipts"]
        await task.run(task_context(self.pool, inbox, now, door.registry))

    async def ask_directly(self, entry_id: int, now: datetime = NOW) -> str:
        """Offer one mail to expenses as the task would, whatever the candidate list says."""
        door = self.chat._intake.front_door  # type: ignore[union-attr]
        assert door is not None
        inbox = door.registry.by_name("inbox")
        assert inbox is not None
        task = task_context(self.pool, inbox, now, door.registry)
        return await expenses_api.auto_register_mail(task, self.deps.expenses_seams, entry_id)


async def _rig(pool: Pool, tmp_path: Path, *, auto: bool = True) -> Rig:
    mail, folders = FakeMail(), FakeFolders()
    deps = ModuleDeps(
        sunat=catalog_fake_sunat(),
        company_ruc=COMPANY_RUC,
        company_mail=mail,
        company_address=COMPANY,
        folders=folders,
        sheets=FakeSheet(),
        data_dir=tmp_path,
        reader=FakeReader(TEXTS),
        media=FakeMedia(),
    )
    factories = {name: AVAILABLE[name] for name in ("admin", "catalog", "expenses", "inbox")}
    chat = CatalogChat(pool, tmp_path, "telegram", factories=factories, deps=deps, sender=OWNER)
    rows = [
        {"code": f"BA-{currency}", "name": "Banco A", "currency": currency, "sheet_code": f"BA {sign}"}
        for currency, sign in (("PEN", "S/"), ("USD", "US$"))
    ]
    chat.erp_modules = {"expenses": SETTINGS, "bank": {"accounts": rows}}
    if auto:
        chat.erp_modules["inbox"] = {"mail_invoices": True}
    chat.erp_keys = {"mail": {"account": "company"}}
    folders.add_top_folder(SETTINGS["facturas_folder_id"])
    return Rig(chat, mail, folders, deps, pool)


async def _known_vendor(rig: Rig, *, baseline: bool = True, listed: bool = True) -> None:
    """Nube Sur, with its address listed, and the receipt a person confirmed first (the phase A act)."""
    await watching(rig.chat)
    if baseline:
        rig.send(BASE, received=BASE_RECEIVED)
        await arrive(rig.chat)
        card = await rig.chat.press(buttons(await rig.chat.send("/correo"))["1"])
        asked = await rig.chat.press(buttons(card)["Registrar como gasto"])
        assert [r.rule_id for r in asked] == ["GA-004"]  # the paper labels no seller: the admin names it
        question = await rig.chat.send(VENDOR)
        category = await rig.chat.press(buttons(question)["Sí"])
        done = await rig.chat.press(category[-1].buttons[0].id)
        assert [r.rule_id for r in done] == ["GA-747"]
    else:
        async with rig.pool.connection() as conn:
            party = await parties.add_vendor(conn, parties.NewVendor(VENDOR), actor=OWNER, now=NOW)
            await parties.update_party(conn, party.id, {"emails": (SELLER,)}, actor=OWNER, now=NOW)
            await conn.execute(
                "INSERT INTO catalog_vendor_mail_listed VALUES (%s, %s, now(), %s, 'abroad_mail')",
                (party.id, SELLER, OWNER),
            )
    async with rig.pool.connection() as conn:
        await conn.execute("DELETE FROM outbox")  # what the first registration said is not under test
        if listed:
            await conn.execute("UPDATE catalog_vendor_mail_listed SET listed_at = %s", (LISTED_AT,))
        else:
            await conn.execute("DELETE FROM catalog_vendor_mail_listed")


async def _expenses(pool: Pool) -> list[tuple[str, str, Decimal]]:
    """Each expense's creator, its receipt number and its payment, oldest first."""
    async with pool.connection() as conn:
        cur = await conn.execute("SELECT id, created_by, invoice_doc FROM expenses_expenses ORDER BY id")
        rows = await cur.fetchall()
        found = []
        for expense_id, creator, doc in rows:
            payment = (await expenses.payments(conn, expense_id))[0]
            found.append((creator, doc, payment.amount))
    return found


async def _mails(pool: Pool) -> list[tuple[str, str | None, int]]:
    """Each mail's state, its automatic state and the tries that failed."""
    async with pool.connection() as conn:
        cur = await conn.execute("SELECT state, auto_state, auto_tries FROM inbox_mail ORDER BY id")
        return [(r[0], r[1], r[2]) for r in await cur.fetchall()]


async def _sent(pool: Pool) -> list[OutboundMessage]:
    async with pool.connection() as conn:
        cur = await conn.execute("SELECT payload_json FROM outbox ORDER BY id")
        return [OutboundMessage.model_validate(r[0]) for r in await cur.fetchall()]


async def _asked(pool: Pool) -> list[str]:
    """The reasons of the audit lines the automatic task wrote for mails it asked about."""
    async with pool.connection() as conn:
        cur = await conn.execute(
            "SELECT detail->>'reason' FROM k_audit WHERE action = 'abroad_auto_asked' ORDER BY id"
        )
        return [row[0] for row in await cur.fetchall()]


async def _pending_id(pool: Pool) -> int:
    """The id of the one mail still pending."""
    async with pool.connection() as conn:
        cur = await conn.execute("SELECT id FROM inbox_mail WHERE state = 'pending'")
        (row,) = await cur.fetchall()
    return int(row[0])


async def _told(pool: Pool, rule_id: str) -> list[OutboundMessage]:
    return [message for message in await _sent(pool) if message.rule_id == rule_id]


async def _stands(rig: Rig, reason: str) -> None:
    """The mail was asked about for ``reason``: still pending, nothing new saved, the admin told once."""
    assert await _asked(rig.pool) == [reason]
    assert await _mails(rig.pool) == [("linked", None, 0), ("pending", "asked", 0)]
    assert len(await _expenses(rig.pool)) == 1
    (told,) = await _told(rig.pool, "GA-764")
    assert [b.id for b in told.buttons] == [f"gas_abroadmail_{await _pending_id(rig.pool)}"]


async def test_a_new_mail_of_a_listed_address_registers_with_the_last_account_and_category(
    db_pool: Pool, tmp_path: Path
) -> None:
    """R-G81: every condition holds, so the expense, its filed receipt, the link and the state are written."""
    rig = await _rig(db_pool, tmp_path)
    await _known_vendor(rig)
    rig.send(NEXT)

    await rig.run()

    assert await _expenses(db_pool) == [
        (OWNER, "2713-0000-0001", Decimal("100.00")),
        (AUTO_ACTOR, "2713-0000-0002", Decimal("105.00")),
    ]
    assert await _mails(db_pool) == [("linked", None, 0), ("linked", "registered", 0)]
    async with db_pool.connection() as conn:
        cur = await conn.execute(
            "SELECT e.party_id, e.category_id, p.account_code, p.paid_on, p.currency FROM expenses_expenses e"
            " JOIN expenses_payments p ON p.expense_id = e.id ORDER BY e.id"
        )
        first, second = await cur.fetchall()
        assert second[:3] == first[:3]  # the vendor's last account and category, read and never stored twice
        assert (second[3], second[4]) == ((NOW - timedelta(days=3)).date(), "USD")
        cur = await conn.execute(
            "SELECT decided_by, linked_via, address_done_at IS NOT NULL, expense_number IS NOT NULL"
            " FROM inbox_mail ORDER BY id"
        )
        assert (await cur.fetchall())[1] == (AUTO_ACTOR, "abroad_mail", True, True)
        cur = await conn.execute("SELECT invoice_state, invoice_kind FROM expenses_expenses ORDER BY id")
        assert await cur.fetchall() == [("filed", "recibo"), ("filed", "recibo")]
        cur = await conn.execute("SELECT count(*) FROM k_audit WHERE action = 'vendor_mail_listed'")
        assert await cur.fetchone() == (
            1,
        )  # the first "Sí" listed the address; this registration lists nothing
    assert await _told(db_pool, "GA-764") == []


async def test_a_mail_with_the_company_address_in_cc_registers_too(db_pool: Pool, tmp_path: Path) -> None:
    """R-G81: the company's address among the Cc addresses is as good as among the To addresses."""
    rig = await _rig(db_pool, tmp_path)
    await _known_vendor(rig)
    rig.send(NEXT, recipients=(OTHER_CUSTOMER, COMPANY))

    await rig.run()

    assert [creator for creator, _, _ in await _expenses(db_pool)] == [OWNER, AUTO_ACTOR]


async def test_a_mail_sent_only_to_another_customer_asks(db_pool: Pool, tmp_path: Path) -> None:
    """R-G81: a receipt resent from another customer's mailbox is not ours: asked, never registered."""
    rig = await _rig(db_pool, tmp_path)
    await _known_vendor(rig)
    rig.send(NEXT, recipients=(OTHER_CUSTOMER,))

    await rig.run()

    await _stands(rig, "not_to_us")


async def test_a_mail_whose_recipients_were_not_kept_asks(db_pool: Pool, tmp_path: Path) -> None:
    """R-G81: a mail kept before the recipients were (no value stored) asks, never registers."""
    rig = await _rig(db_pool, tmp_path)
    await _known_vendor(rig)
    rig.send(NEXT)
    await arrive(rig.chat)
    async with db_pool.connection() as conn:
        await conn.execute("UPDATE inbox_mail SET recipients = NULL WHERE state = 'pending'")

    await rig.run()

    await _stands(rig, "not_to_us")


async def test_the_same_mail_seen_twice_saves_one_expense(db_pool: Pool, tmp_path: Path) -> None:
    """R-G81: a second run, and a second offer of the same mail, write nothing."""
    rig = await _rig(db_pool, tmp_path)
    await _known_vendor(rig)
    rig.send(NEXT)

    await rig.run()
    await rig.run()
    async with db_pool.connection() as conn:
        cur = await conn.execute("SELECT id FROM inbox_mail WHERE auto_state = 'registered'")
        (row,) = await cur.fetchall()
    again = await rig.ask_directly(int(row[0]))

    assert again == expenses_api.AUTO_GONE
    assert len(await _expenses(db_pool)) == 2


async def test_two_pdfs_of_one_number_make_one_expense(db_pool: Pool, tmp_path: Path) -> None:
    """R-G80, R-G81: an Invoice and the paid Receipt of one number are one expense; the receipt is filed."""
    rig = await _rig(db_pool, tmp_path)
    await _known_vendor(rig)
    invoice = MediaFile(b"%PDF-1.7 invoice", "application/pdf", "Invoice-2713-0000-0002.pdf")
    TEXTS[invoice.data] = FileText(
        f"Invoice\n{VENDOR}\nInvoice number 2713-0000-0002\nDate of issue {_day(3)}\nAmount due $105.00"
    )
    rig.send(invoice, NEXT)

    await rig.run()

    assert [row[1] for row in await _expenses(db_pool)] == ["2713-0000-0001", "2713-0000-0002"]
    async with db_pool.connection() as conn:
        cur = await conn.execute(
            "SELECT file_name FROM expenses_documents WHERE kind = 'invoice' ORDER BY id"
        )
        assert await cur.fetchall() == [("Recibo_2713-0000-0001.pdf",), ("Recibo_2713-0000-0002.pdf",)]


@pytest.mark.parametrize("auto", [True, False], ids=["mail_invoices on", "mail_invoices off"])
async def test_the_task_runs_only_while_mail_invoices_is_on(
    db_pool: Pool, tmp_path: Path, auto: bool
) -> None:
    """R-I25: the automatic part needs mail_invoices."""
    rig = await _rig(db_pool, tmp_path, auto=auto)
    await watching(rig.chat)
    door = rig.chat._intake.front_door  # type: ignore[union-attr]
    assert door is not None
    inbox = door.registry.by_name("inbox")
    assert inbox is not None

    assert ("auto_receipts" in [each.key for each in inbox.periodic]) is auto


async def test_an_unlisted_address_only_offers_the_button(db_pool: Pool, tmp_path: Path) -> None:
    """R-G81: no moment of listing, so nothing is read, nothing is registered and the admin is not told."""
    rig = await _rig(db_pool, tmp_path)
    await _known_vendor(rig, listed=False)
    rig.send(NEXT)

    await rig.run()

    assert len(await _expenses(db_pool)) == 1
    assert await _mails(db_pool) == [("linked", None, 0), ("pending", None, 0)]
    assert await _told(db_pool, "GA-764") == []
    assert (
        await rig.ask_directly(await _pending_id(db_pool)) == expenses_api.AUTO_ASKED
    )  # even offered directly, it only keeps its button
    assert await _told(db_pool, "GA-764") == []
    assert len(await _expenses(db_pool)) == 1


async def test_a_mail_received_before_its_address_was_listed_is_never_automatic(
    db_pool: Pool, tmp_path: Path
) -> None:
    """R-G81, point 2: older mail only offers the button; the scan does not even read it."""
    rig = await _rig(db_pool, tmp_path)
    await _known_vendor(rig)
    rig.send(NEXT, received=BEFORE_LISTING)

    await rig.run()

    assert len(await _expenses(db_pool)) == 1
    assert await _mails(db_pool) == [("linked", None, 0), ("pending", None, 0)]
    assert await rig.ask_directly(await _pending_id(db_pool)) == expenses_api.AUTO_ASKED
    assert await _told(db_pool, "GA-764") == []


async def test_an_unverified_sender_is_refused_as_r_g80_and_nothing_is_opened(
    db_pool: Pool, tmp_path: Path
) -> None:
    """R-G80, GA-761: never registers, never asks GA-744 or GA-764; the mail stays listed with its warning."""
    rig = await _rig(db_pool, tmp_path)
    await _known_vendor(rig)
    rig.send(NEXT, verified=False)

    await rig.run()

    assert await rig.ask_directly(await _pending_id(db_pool)) == expenses_api.AUTO_ASKED
    assert len(await _expenses(db_pool)) == 1
    assert (await _mails(db_pool))[1][0] == "pending"
    assert await _told(db_pool, "GA-764") == []
    assert await _told(db_pool, "GA-744") == []
    press = await rig.chat.press(f"gas_abroadmail_{await _pending_id(db_pool)}")
    assert [r.rule_id for r in press] == ["GA-761"]


async def test_an_address_on_two_vendors_asks(db_pool: Pool, tmp_path: Path) -> None:
    """R-G81, point 3: the seller cannot be told; nothing is saved and the admin is told."""
    rig = await _rig(db_pool, tmp_path)
    await _known_vendor(rig)
    async with db_pool.connection() as conn:
        other = await parties.add_vendor(conn, parties.NewVendor("Otro Vendedor"), actor=OWNER, now=NOW)
        await parties.update_party(conn, other.id, {"emails": (SELLER,)}, actor=OWNER, now=NOW)
    rig.send(NEXT)

    await rig.run()

    await _stands(rig, "two_vendors")


@pytest.mark.parametrize(
    ("seller", "text"),
    [
        ("Otro Vendedor", None),
        (VENDOR, f"Receipt\nReceipt number 2713-0000-0002\nDate paid {_day(3)}\nAmount paid $105.00"),
    ],
    ids=["another seller", "no seller"],
)
async def test_a_paper_that_names_another_seller_or_none_asks(
    db_pool: Pool, tmp_path: Path, seller: str, text: str | None
) -> None:
    """R-G81, point 3: a shared sender's paper for someone else asks."""
    rig = await _rig(db_pool, tmp_path)
    await _known_vendor(rig)
    paper = _paper("2713-0000-0002", seller=seller)
    if text is not None:
        paper = MediaFile(b"%PDF-1.7 names nobody", "application/pdf", paper.name)
        TEXTS[paper.data] = FileText(text)
    rig.send(paper)

    await rig.run()

    await _stands(rig, "seller")


async def test_a_number_already_registered_asks_and_saves_nothing(db_pool: Pool, tmp_path: Path) -> None:
    """R-G81: the vendor's number is on an expense that stands; a second file is not made."""
    rig = await _rig(db_pool, tmp_path)
    await _known_vendor(rig)
    rig.send(_paper("2713-0000-0001", "$100.00", day=_day(2)))

    await rig.run()

    await _stands(rig, "number_taken")
    async with db_pool.connection() as conn:
        cur = await conn.execute(
            "SELECT count(*) FROM expenses_documents WHERE kind = 'invoice' AND file_id IS NOT NULL"
        )
        assert await cur.fetchone() == (1,)


async def test_a_number_found_in_a_hand_typed_book_row_asks(db_pool: Pool, tmp_path: Path) -> None:
    """R-G81, point 1: November's GNMRPTKA-0001 case; a row's concept holds the number."""
    rig = await _rig(db_pool, tmp_path)
    await _known_vendor(rig)
    async with db_pool.connection() as conn:
        await conn.execute(
            "INSERT INTO expenses_book_rows (origin, idem_key, sheet_code, date_text, concept, state)"
            " VALUES ('owner', 'hand-1', 'BA US$', '28/12', 'Nube Sur 2713-0000-0002', 'present')"
        )
    rig.send(NEXT)

    await rig.run()

    await _stands(rig, "number_in_book")


async def test_a_currency_different_from_the_last_receipts_asks(db_pool: Pool, tmp_path: Path) -> None:
    """R-G81: a receipt in soles after dollars asks."""
    rig = await _rig(db_pool, tmp_path)
    await _known_vendor(rig)
    rig.send(_paper("2713-0000-0002", "S/ 105.00"))

    await rig.run()

    await _stands(rig, "currency")


async def test_an_amount_beyond_the_limit_asks(db_pool: Pool, tmp_path: Path) -> None:
    """R-G81: 20 % of the last amount a person confirmed (100.00): 120.01 asks."""
    rig = await _rig(db_pool, tmp_path)
    await _known_vendor(rig)
    rig.send(_paper("2713-0000-0002", "$120.01"))

    await rig.run()

    await _stands(rig, "amount_limit")


async def test_the_limit_compares_with_the_last_person_confirmed_amount_not_an_automatic_one(
    db_pool: Pool, tmp_path: Path
) -> None:
    """R-G81, point 4: 100, then 118 by itself, then 138 asks even though it is within 20 % of 118."""
    rig = await _rig(db_pool, tmp_path)
    await _known_vendor(rig)
    rig.send(_paper("2713-0000-0002", "$118.00"), received=NOW - timedelta(days=2))
    await rig.run()
    rig.send(_paper("2713-0000-0003", "$138.00"))

    await rig.run()

    assert [row[2] for row in await _expenses(db_pool)] == [Decimal("100.00"), Decimal("118.00")]
    assert await _asked(db_pool) == ["amount_limit"]
    assert (await _mails(db_pool))[2] == ("pending", "asked", 0)


@pytest.mark.parametrize(
    ("text", "reason"),
    [
        (
            f"Receipt\nNube Sur\nReceipt number 2713-0000-0002\nDate paid {_day(3)}\nAmount paid",
            "unpaid",
        ),
        ("Receipt\nNube Sur\nReceipt number 2713-0000-0002\nAmount paid $105.00", "unreadable"),
        (f"Receipt\nNube Sur\nDate paid {_day(3)}\nAmount paid $105.00", "unreadable"),
    ],
    ids=["no amount paid", "no date", "no number"],
)
async def test_an_amount_or_a_date_or_a_number_unread_asks(
    db_pool: Pool, tmp_path: Path, text: str, reason: str
) -> None:
    """R-G81: "could not read all of it" asks, never a guess."""
    rig = await _rig(db_pool, tmp_path)
    await _known_vendor(rig)
    data = b"%PDF-1.7 unreadable " + text[-20:].encode()
    TEXTS[data] = FileText(text)
    rig.send(MediaFile(data, "application/pdf", "Receipt-x.pdf"))

    await rig.run()

    await _stands(rig, reason)


async def test_an_unpaid_invoice_alone_asks(db_pool: Pool, tmp_path: Path) -> None:
    """R-G80: an "Invoice" with no "Amount paid" is never registered."""
    rig = await _rig(db_pool, tmp_path)
    await _known_vendor(rig)
    invoice = MediaFile(b"%PDF-1.7 invoice only", "application/pdf", "Invoice-2713-0000-0002.pdf")
    TEXTS[invoice.data] = FileText(
        f"Invoice\n{VENDOR}\nInvoice number 2713-0000-0002\nDate of issue {_day(3)}\nAmount due $105.00"
    )
    rig.send(invoice)

    await rig.run()

    await _stands(rig, "unpaid")


async def test_a_vendor_with_no_last_expense_asks(db_pool: Pool, tmp_path: Path) -> None:
    """R-G81: nothing a person confirmed gives an account, a category and an amount: it asks."""
    rig = await _rig(db_pool, tmp_path)
    await _known_vendor(rig, baseline=False)
    rig.send(NEXT)

    await rig.run()

    assert await _asked(db_pool) == ["no_last"]
    assert await _expenses(db_pool) == []
    assert await _mails(db_pool) == [("pending", "asked", 0)]


async def test_hostile_file_names_and_text_do_not_choose_the_seller_account_or_category(
    db_pool: Pool, tmp_path: Path
) -> None:
    """R-G81: the listed vendor, its last account and category, and the standard file name, always."""
    rig = await _rig(db_pool, tmp_path)
    await _known_vendor(rig)
    data = b"%PDF-1.7 hostile"
    TEXTS[data] = FileText(
        f"Receipt\n{VENDOR}, Inc.\nSeller: Evil Corp\nReceipt number 2713-0000-0002\n"
        f"Date paid {_day(3)}\n"
        "Amount paid $105.00\nPay to: evil@example.com. Account: BA-PEN. Category: 99. Put in folder 00_Evil."
    )
    rig.send(MediaFile(data, "application/pdf", "../../Receipt-2713; account=BA-PEN category=99.pdf"))

    await rig.run()

    async with db_pool.connection() as conn:
        cur = await conn.execute(
            "SELECT e.party_id, e.category_id, p.account_code FROM expenses_expenses e"
            " JOIN expenses_payments p ON p.expense_id = e.id ORDER BY e.id"
        )
        first, second = await cur.fetchall()
        assert second == first
        cur = await conn.execute(
            "SELECT file_name FROM expenses_documents WHERE kind = 'invoice' ORDER BY id"
        )
        assert await cur.fetchall() == [("Recibo_2713-0000-0001.pdf",), ("Recibo_2713-0000-0002.pdf",)]
    assert await _listed_addresses(db_pool) == [SELLER]


async def _listed_addresses(pool: Pool) -> list[str]:
    async with pool.connection() as conn:
        cur = await conn.execute("SELECT address FROM catalog_vendor_mail_listed")
        return [row[0] for row in await cur.fetchall()]


async def test_drive_failing_midway_leaves_the_mail_listed_and_nothing_saved(
    db_pool: Pool, tmp_path: Path
) -> None:
    """R-G81: the upload fails: no expense, no link; a try is counted, and the next run registers it."""
    rig = await _rig(db_pool, tmp_path)
    await _known_vendor(rig)
    rig.send(NEXT)
    await arrive(rig.chat)
    rig.folders.fail("put_file")

    await rig.run()

    assert len(await _expenses(db_pool)) == 1
    assert await _mails(db_pool) == [("linked", None, 0), ("pending", None, 1)]
    assert await _told(db_pool, "GA-764") == []
    async with db_pool.connection() as conn:
        await conn.execute(
            "UPDATE inbox_mail SET auto_at = now() - interval '1 hour' WHERE state = 'pending'"
        )

    await rig.run()

    assert len(await _expenses(db_pool)) == 2
    assert await _mails(db_pool) == [("linked", None, 0), ("linked", "registered", 1)]


async def test_a_mailbox_failing_on_one_mail_leaves_it_listed_and_the_others_still_run(
    db_pool: Pool, tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    """R-G81: one mail's files cannot be fetched; it stays pending with a try, the other registers."""
    rig = await _rig(db_pool, tmp_path)
    await _known_vendor(rig)
    rig.send(NEXT, received=NOW - timedelta(days=2))
    rig.send(_paper("2713-0000-0003", "$110.00"), received=NOW - timedelta(days=1, hours=3))
    await arrive(rig.chat)
    rig.mail.fail["attachments"] = [StorageUnavailable("down")]

    await rig.run()

    assert [row[1] for row in await _expenses(db_pool)] == ["2713-0000-0001", "2713-0000-0003"]
    assert await _mails(db_pool) == [("linked", None, 0), ("pending", None, 1), ("linked", "registered", 0)]
    [failed] = [r.getMessage() for r in caplog.records if "auto receipt failed" in r.getMessage()]
    assert failed.startswith(
        f"inbox auto receipt failed (mail {await _pending_id(db_pool)}, StorageUnavailable at "
    )
    assert "down" not in failed  # the error text is never logged


async def test_a_mail_that_keeps_failing_is_left_to_its_button_after_three_tries(
    db_pool: Pool, tmp_path: Path
) -> None:
    """R-I25: three failed tries end the automatic attempt; the card's button stays."""
    rig = await _rig(db_pool, tmp_path)
    await _known_vendor(rig)
    rig.send(NEXT)
    await arrive(rig.chat)
    for _ in range(3):
        rig.mail.fail["attachments"] = [StorageUnavailable("down")]
        await rig.run()
        async with db_pool.connection() as conn:
            await conn.execute(
                "UPDATE inbox_mail SET auto_at = now() - interval '1 hour' WHERE state = 'pending'"
            )

    await rig.run()

    assert await _mails(db_pool) == [("linked", None, 0), ("pending", "asked", 3)]
    assert len(await _expenses(db_pool)) == 1


async def test_a_mail_whose_expense_was_annulled_never_registers_again_by_itself(
    db_pool: Pool, tmp_path: Path
) -> None:
    """R-G81: the mail stays linked to the annulled expense; a later run takes no new one."""
    rig = await _rig(db_pool, tmp_path)
    await _known_vendor(rig)
    rig.send(NEXT)
    await rig.run()
    async with db_pool.connection() as conn:
        await conn.execute(
            "UPDATE expenses_expenses SET state = 'cancelled', cancelled_at = now() WHERE created_by = %s",
            (AUTO_ACTOR,),
        )
        await conn.execute("UPDATE inbox_mail SET auto_state = 'refused' WHERE auto_state = 'registered'")

    await rig.run()
    await rig.run()

    assert len(await _expenses(db_pool)) == 2
    assert await _mails(db_pool) == [("linked", None, 0), ("linked", "refused", 0)]


async def test_expenses_off_counts_nothing_against_the_mails(db_pool: Pool, tmp_path: Path) -> None:
    """R-I25: with no expenses module the task leaves the mails untouched."""
    rig = await _rig(db_pool, tmp_path)
    await _known_vendor(rig)
    rig.send(NEXT)
    await arrive(rig.chat)

    held = rig.deps.expenses_seams.held
    rig.deps.expenses_seams.held = None
    try:
        await rig.run()
    finally:
        rig.deps.expenses_seams.held = held

    assert await _mails(db_pool) == [("linked", None, 0), ("pending", None, 0)]
    assert len(await _expenses(db_pool)) == 1


# --- The message of a registered receipt: "Corregir" and "Anular" (R-G81, step 6) ---


async def _registered_message(rig: Rig) -> tuple[OutboundMessage, int]:
    """Run the task on NEXT; return the registration message and the id of the expense it made."""
    rig.send(NEXT)
    await rig.run()
    (told,) = await _told(rig.pool, "GA-763")
    async with rig.pool.connection() as conn:
        cur = await conn.execute("SELECT id FROM expenses_expenses WHERE created_by = %s", (AUTO_ACTOR,))
        (row,) = await cur.fetchall()
    return told, int(row[0])


async def _book(pool: Pool, expense_id: int) -> list[tuple[str, str, str]]:
    """The expense's payments as ``(direction, state of its row, its state)``-like rows, oldest first."""
    async with pool.connection() as conn:
        cur = await conn.execute(
            "SELECT p.direction, coalesce(b.state, 'none'), e.state FROM expenses_payments p"
            " JOIN expenses_expenses e ON e.id = p.expense_id"
            " LEFT JOIN expenses_book_rows b ON b.payment_id = p.id WHERE p.expense_id = %s ORDER BY p.id",
            (expense_id,),
        )
        return [(r[0], r[1], r[2]) for r in await cur.fetchall()]


async def test_a_registered_receipt_is_told_with_its_data_and_two_buttons(
    db_pool: Pool, tmp_path: Path
) -> None:
    """R-G81: seller, number, amount, date, account, category; "Corregir" and "Anular"."""
    rig = await _rig(db_pool, tmp_path)
    await _known_vendor(rig)

    told, expense_id = await _registered_message(rig)

    for shown in (VENDOR, "2713-0000-0002", "105.00", (NOW - timedelta(days=3)).strftime("%d/%m/%Y")):
        assert shown in told.text
    assert [(b.id, b.title) for b in told.buttons] == [
        (f"gas_autofix_{expense_id}", "Corregir"),
        (f"gas_autovoid_{expense_id}", "Anular"),
    ]


async def test_a_failed_send_never_undoes_the_registration(
    db_pool: Pool, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """R-G81: the message is queued after the commit; if it cannot be, the expense stands."""

    async def _refuse(*_args: object, **_kwargs: object) -> None:
        raise RuntimeError("the outbox is down")

    rig = await _rig(db_pool, tmp_path)
    await _known_vendor(rig)
    monkeypatch.setattr(mail_auto_notice.queries, "labels", _refuse)
    rig.send(NEXT)

    await rig.run()

    assert [row[0] for row in await _expenses(db_pool)] == [OWNER, AUTO_ACTOR]
    assert await _mails(db_pool) == [("linked", None, 0), ("linked", "registered", 0)]


async def test_anular_asks_first_and_then_annuls_and_refuses_the_mail_for_good(
    db_pool: Pool, tmp_path: Path
) -> None:
    """R-G81: GA-766, then the expense is cancelled and its payment reversed; its mail is refused for good."""
    rig = await _rig(db_pool, tmp_path)
    await _known_vendor(rig)
    told, expense_id = await _registered_message(rig)

    asked = await rig.chat.press(told.buttons[1].id)

    assert [r.rule_id for r in asked] == ["GA-766"]
    assert {state for _, _, state in await _book(db_pool, expense_id)} == {"open"}  # asking changed nothing
    assert (await _mails(db_pool))[1] == ("linked", "registered", 0)
    done = await rig.chat.press(buttons(asked)["Sí, anular"])
    assert [r.rule_id for r in done] == ["GA-768"]
    states = await _book(db_pool, expense_id)
    assert {state for _, _, state in states} == {"cancelled"}
    assert [direction for direction, _, _ in states] == ["out", "in"]  # synced at once, so reversed
    assert (await _mails(db_pool))[1] == ("linked", "refused", 0)
    rig.mail.messages.clear()
    await rig.run()  # the scan takes nothing: the mail is linked and refused
    assert len(await _expenses(db_pool)) == 2
    async with db_pool.connection() as conn:
        cur = await conn.execute("SELECT count(*) FROM expenses_expenses WHERE state <> 'cancelled'")
        assert await cur.fetchone() == (1,)


async def test_anular_reverses_a_payment_the_sheet_already_has(db_pool: Pool, tmp_path: Path) -> None:
    """R-G81: a row on the sheet cannot be deleted by the bot, so a refund of the same amount is written.

    The after-commit job then writes that refund to the sheet too, so both rows end present.
    """
    rig = await _rig(db_pool, tmp_path)
    await _known_vendor(rig)
    told, expense_id = await _registered_message(rig)
    async with db_pool.connection() as conn:
        await conn.execute(
            "UPDATE expenses_book_rows SET state = 'present', sheet_row = 7, synced_at = now()"
            " WHERE expense_id = %s",
            (expense_id,),
        )

    asked = await rig.chat.press(told.buttons[1].id)
    await rig.chat.press(buttons(asked)["Sí, anular"])

    assert await _book(db_pool, expense_id) == [
        ("out", "present", "cancelled"),
        ("in", "present", "cancelled"),
    ]


async def test_anular_takes_away_a_payment_the_sheet_never_got(db_pool: Pool, tmp_path: Path) -> None:
    """R-G81: a pending row with no sheet row is deleted with its payment; nothing needs reversing."""
    rig = await _rig(db_pool, tmp_path)
    await _known_vendor(rig)
    told, expense_id = await _registered_message(rig)
    async with db_pool.connection() as conn:
        await conn.execute(
            "UPDATE expenses_book_rows SET state = 'pending', sheet_row = NULL, synced_at = NULL"
            " WHERE expense_id = %s",
            (expense_id,),
        )

    asked = await rig.chat.press(told.buttons[1].id)
    await rig.chat.press(buttons(asked)["Sí, anular"])

    assert await _book(db_pool, expense_id) == []


async def test_a_second_press_of_anular_or_a_press_on_another_expense_is_told_it_is_gone(
    db_pool: Pool, tmp_path: Path
) -> None:
    """R-G81: stateless buttons: an annulled expense or one a person made is GA-767, and changes nothing."""
    rig = await _rig(db_pool, tmp_path)
    await _known_vendor(rig)
    told, expense_id = await _registered_message(rig)
    await rig.chat.press(buttons(await rig.chat.press(told.buttons[1].id))["Sí, anular"])
    async with db_pool.connection() as conn:
        cur = await conn.execute("SELECT id FROM expenses_expenses WHERE created_by = %s", (OWNER,))
        ((by_person,),) = await cur.fetchall()

    again = await rig.chat.press(f"gas_autovoidok_{expense_id}")
    other = await rig.chat.press(f"gas_autovoidok_{by_person}")

    assert [r.rule_id for r in again] == ["GA-767"]
    assert [r.rule_id for r in other] == ["GA-767"]
    async with db_pool.connection() as conn:
        cur = await conn.execute("SELECT state FROM expenses_expenses WHERE id = %s", (by_person,))
        assert await cur.fetchone() != ("cancelled",)


async def test_corregir_annuls_reopens_the_mail_and_asks_r_g80_s_question_again(
    db_pool: Pool, tmp_path: Path
) -> None:
    """R-G81: the person's own answer replaces the automatic expense and becomes the confirmed baseline."""
    rig = await _rig(db_pool, tmp_path)
    await _known_vendor(rig)
    told, expense_id = await _registered_message(rig)

    asked = await rig.chat.press(told.buttons[0].id)
    assert [r.rule_id for r in asked] == ["GA-769"]
    reopened = await rig.chat.press(buttons(asked)["Sí, corregir"])
    assert [r.rule_id for r in reopened] == ["GA-789"]  # committed first; the mailbox is read on the next tap
    opened = await rig.chat.press(buttons(reopened)["Revisar el recibo"])

    assert {state for _, _, state in await _book(db_pool, expense_id)} == {"cancelled"}
    assert (await _mails(db_pool))[1] == ("pending", "refused", 0)
    assert [r.rule_id for r in opened] == [
        "GA-004"
    ]  # as in the first registration: the person names the seller
    question = await rig.chat.send(VENDOR)
    category = await rig.chat.press(buttons(question)["Sí"])
    done = await rig.chat.press(category[-1].buttons[0].id)
    assert [r.rule_id for r in done] == ["GA-747"]
    assert [row[:2] for row in await _expenses(db_pool)] == [
        (OWNER, "2713-0000-0001"),
        (AUTO_ACTOR, "2713-0000-0002"),
        (OWNER, "2713-0000-0002"),
    ]
    # The person's receipt (105) is now the last one a person confirmed: 125 is within 20% of it, not of 100.
    rig.send(_paper("2713-0000-0003", "$125.00", day=_day(2)))
    await rig.run()
    assert [row[:2] for row in await _expenses(db_pool)][-1] == (AUTO_ACTOR, "2713-0000-0003")


async def _payments(pool: Pool, expense_id: int) -> list[tuple[str, str]]:
    """The expense's payments as ``(direction, creator)``, and nothing else, oldest first."""
    async with pool.connection() as conn:
        cur = await conn.execute(
            "SELECT direction, created_by FROM expenses_payments WHERE expense_id = %s ORDER BY id",
            (expense_id,),
        )
        return [(r[0], r[1]) for r in await cur.fetchall()]


async def _unplace(pool: Pool, expense_id: int) -> None:
    """Make the expense's row one the sheet never got."""
    async with pool.connection() as conn:
        await conn.execute(
            "UPDATE expenses_book_rows SET state = 'pending', sheet_row = NULL, synced_at = NULL"
            " WHERE expense_id = %s",
            (expense_id,),
        )


async def test_anular_refuses_an_expense_a_person_added_a_payment_to_and_writes_nothing(
    db_pool: Pool, tmp_path: Path
) -> None:
    """R-G81: GA-767, not a reversal of the person's money; the automatic row is not deleted either."""
    rig = await _rig(db_pool, tmp_path)
    await _known_vendor(rig)
    told, expense_id = await _registered_message(rig)
    await _unplace(db_pool, expense_id)
    async with db_pool.connection() as conn:
        await conn.execute(
            "INSERT INTO expenses_payments (expense_id, account_code, paid_on, amount, currency,"
            " proof_document_id, created_by, created_at, direction)"
            " SELECT expense_id, account_code, paid_on, 7.00, currency, NULL, 'owner-person', now(), 'out'"
            " FROM expenses_payments WHERE expense_id = %s",
            (expense_id,),
        )
    asked = await rig.chat.press(told.buttons[1].id)

    done = await rig.chat.press(buttons(asked)["Sí, anular"])

    assert [r.rule_id for r in done] == ["GA-767"]
    assert await _payments(db_pool, expense_id) == [("out", AUTO_ACTOR), ("out", "owner-person")]
    assert {state for _, _, state in await _book(db_pool, expense_id)} == {"open"}
    assert (await _book(db_pool, expense_id))[0][1] == "pending"  # the row the sheet never got is still there
    assert (await _mails(db_pool))[1] == ("linked", "registered", 0)


async def test_anular_refuses_the_survivor_of_a_join(db_pool: Pool, tmp_path: Path) -> None:
    """R-G81: an expense another was joined into holds payments that are not the bot's."""
    rig = await _rig(db_pool, tmp_path)
    await _known_vendor(rig)
    told, expense_id = await _registered_message(rig)
    async with db_pool.connection() as conn:
        cur = await conn.execute("SELECT id FROM expenses_expenses WHERE created_by = %s", (OWNER,))
        ((other,),) = await cur.fetchall()
        await conn.execute(
            "INSERT INTO expenses_joins (closed_id, kept_id) VALUES (%s, %s)", (other, expense_id)
        )
    asked = await rig.chat.press(told.buttons[1].id)

    done = await rig.chat.press(buttons(asked)["Sí, anular"])

    assert [r.rule_id for r in done] == ["GA-767"]
    assert {state for _, _, state in await _book(db_pool, expense_id)} == {"open"}


async def test_anular_and_corregir_refuse_a_month_the_bank_closed(db_pool: Pool, tmp_path: Path) -> None:
    """R-G81: the payment's month is closed for its account: the owner corrects the book by hand (GA-784)."""
    rig = await _rig(db_pool, tmp_path)
    await _known_vendor(rig)
    told, expense_id = await _registered_message(rig)
    async with db_pool.connection() as conn:
        cur = await conn.execute(
            "SELECT account_code, paid_on FROM expenses_payments WHERE expense_id = %s", (expense_id,)
        )
        ((code, paid_on),) = await cur.fetchall()
        await conn.execute(
            "INSERT INTO bank_closed_months (account_code, year, month, closed_by) VALUES (%s, %s, %s, 'x')",
            (code, paid_on.year, paid_on.month),
        )
    for button_index, confirm in ((1, "Sí, anular"), (0, "Sí, corregir")):
        asked = await rig.chat.press(told.buttons[button_index].id)

        done = await rig.chat.press(buttons(asked)[confirm])

        assert [r.rule_id for r in done] == ["GA-784"]
    assert {state for _, _, state in await _book(db_pool, expense_id)} == {"open"}
    assert (await _mails(db_pool))[1] == ("linked", "registered", 0)


async def test_a_row_the_sheet_got_meanwhile_is_reversed_not_deleted(db_pool: Pool, tmp_path: Path) -> None:
    """R-G81: the delete only takes a row that is still pending with no sheet row."""
    rig = await _rig(db_pool, tmp_path)
    await _known_vendor(rig)
    _, expense_id = await _registered_message(rig)
    async with db_pool.connection() as conn:
        cur = await conn.execute("SELECT id FROM expenses_book_rows WHERE expense_id = %s", (expense_id,))
        ((row_id,),) = await cur.fetchall()
        await conn.execute(
            "UPDATE expenses_book_rows SET state = 'present', sheet_row = 9 WHERE id = %s", (row_id,)
        )
        assert await mail_annul._delete_unplaced(conn, row_id) is False
        await conn.execute(
            "UPDATE expenses_book_rows SET state = 'pending', sheet_row = NULL WHERE id = %s", (row_id,)
        )
        assert await mail_annul._delete_unplaced(conn, row_id) is True


async def _listing(pool: Pool) -> tuple[list[str], int]:
    """The vendor's listed addresses and how many moments of listing are kept."""
    async with pool.connection() as conn:
        cur = await conn.execute("SELECT emails FROM catalog_parties WHERE short_name = %s", (VENDOR,))
        ((emails,),) = await cur.fetchall()
        cur = await conn.execute("SELECT count(*) FROM catalog_vendor_mail_listed")
        ((count,),) = await cur.fetchall()
    return list(emails), int(count)


async def test_anular_takes_the_address_off_the_vendors_list_and_says_so_but_corregir_does_not(
    db_pool: Pool, tmp_path: Path
) -> None:
    """R-G81: "Anular" also unlists the sender's address (GA-766, GA-768); "Corregir" keeps it."""
    rig = await _rig(db_pool, tmp_path)
    await _known_vendor(rig)
    told, _ = await _registered_message(rig)
    assert await _listing(db_pool) == ([SELLER], 1)

    asked = await rig.chat.press(told.buttons[1].id)
    assert SELLER in asked[0].text
    assert VENDOR in asked[0].text
    done = await rig.chat.press(buttons(asked)["Sí, anular"])

    assert [r.rule_id for r in done] == ["GA-768"]
    assert SELLER in done[0].text
    assert await _listing(db_pool) == ([], 0)


async def test_corregir_keeps_the_address_listed(db_pool: Pool, tmp_path: Path) -> None:
    """R-G81: the receipt was wrong, not the sender."""
    rig = await _rig(db_pool, tmp_path)
    await _known_vendor(rig)
    told, _ = await _registered_message(rig)

    asked = await rig.chat.press(told.buttons[0].id)
    await rig.chat.press(buttons(asked)["Sí, corregir"])

    assert await _listing(db_pool) == ([SELLER], 1)


# --- What the review asked for (R-G81) ---


@pytest.mark.parametrize(
    "typed", ["Nube Sur 2713 0000 0002", "Nube Sur 271300000002", "Nube Sur 2713-0000-0002"]
)
async def test_a_number_in_a_hand_typed_row_asks_whatever_its_separators(
    db_pool: Pool, tmp_path: Path, typed: str
) -> None:
    """R-G81: letters and digits only are compared, case aside."""
    rig = await _rig(db_pool, tmp_path)
    await _known_vendor(rig)
    async with db_pool.connection() as conn:
        await conn.execute(
            "INSERT INTO expenses_book_rows (origin, idem_key, sheet_code, date_text, concept, state)"
            " VALUES ('owner', 'hand-1', 'BA US$', '28/12', %s, 'present')",
            (typed.lower(),),
        )
    rig.send(NEXT)

    await rig.run()

    await _stands(rig, "number_in_book")


async def test_two_spellings_of_a_number_are_one() -> None:
    """R-G78, R-G81: the lock and the check fold the same way."""
    assert {changes.normal_number(each) for each in ("GNMRPTKA 0001", "gnmrptka0001", "GNMRPTKA-0001")} == {
        "GNMRPTKA0001"
    }


async def test_two_mails_of_one_number_save_one_expense_even_at_once(db_pool: Pool, tmp_path: Path) -> None:
    """R-G81: the number is held per seller until the commit, so the second mail finds it taken."""
    rig = await _rig(db_pool, tmp_path)
    await _known_vendor(rig)
    rig.send(NEXT)
    rig.send(_paper("2713 0000 0002", "$105.00"), thread="other")  # the same number, spelled differently
    await arrive(rig.chat)
    async with db_pool.connection() as conn:
        cur = await conn.execute("SELECT id FROM inbox_mail WHERE state = 'pending' ORDER BY id")
        ids = [int(row[0]) for row in await cur.fetchall()]

    results = await asyncio.gather(*(rig.ask_directly(entry_id) for entry_id in ids))

    assert sorted(results) == [expenses_api.AUTO_ASKED, expenses_api.AUTO_REGISTERED]
    assert len(await _expenses(db_pool)) == 2  # the phase A one and a single automatic one


async def test_a_payment_month_the_bank_closed_asks(db_pool: Pool, tmp_path: Path) -> None:
    """R-G81: a receipt whose paid day falls in a month closed for the account asks."""
    rig = await _rig(db_pool, tmp_path)
    await _known_vendor(rig)
    paid = (NOW - timedelta(days=3)).date()
    async with db_pool.connection() as conn:
        cur = await conn.execute("SELECT account_code FROM expenses_payments ORDER BY id LIMIT 1")
        ((code,),) = await cur.fetchall()
        await conn.execute(
            "INSERT INTO bank_closed_months (account_code, year, month, closed_by) VALUES (%s, %s, %s, 'x')",
            (code, paid.year, paid.month),
        )
    rig.send(NEXT)

    await rig.run()

    await _stands(rig, "bank_month")


async def test_a_standing_expense_of_the_same_amount_without_an_invoice_asks(
    db_pool: Pool, tmp_path: Path
) -> None:
    """R-G81: the seller's earlier payment of 105.00, still without its invoice, may be this receipt's."""
    rig = await _rig(db_pool, tmp_path)
    await _known_vendor(rig)
    async with db_pool.connection() as conn:
        await conn.execute(
            "UPDATE expenses_payments SET amount = 105.00, paid_on = %s",
            ((NOW - timedelta(days=4)).date(),),
        )
        await conn.execute(
            "UPDATE expenses_expenses"
            " SET invoice_state = 'missing', invoice_doc = NULL, invoice_file_id = NULL"
        )
    rig.send(NEXT)

    await rig.run()

    await _stands(rig, "open_same")


async def test_a_number_on_an_expense_the_admin_annulled_asks_and_is_never_registered(
    db_pool: Pool, tmp_path: Path
) -> None:
    """R-G81: the same number must never come back by itself."""
    rig = await _rig(db_pool, tmp_path)
    await _known_vendor(rig)
    rig.send(NEXT)
    await rig.run()
    async with db_pool.connection() as conn:
        await conn.execute(
            "UPDATE expenses_expenses SET state = 'cancelled', cancelled_at = now() WHERE created_by = %s",
            (AUTO_ACTOR,),
        )
        await conn.execute("DELETE FROM outbox")
    rig.send(_paper("2713-0000-0002", "$105.00", seller=VENDOR), thread="again")

    await rig.run()

    assert await _asked(db_pool) == ["refused_number"]
    assert len([row for row in await _expenses(db_pool) if row[0] == AUTO_ACTOR]) == 1  # the cancelled one


async def _two_paid() -> tuple[MediaFile, MediaFile]:
    return _paper("2713-0000-0002"), _paper("2713-0000-0003", "$106.00")


async def test_a_mail_with_two_paid_receipts_asks(db_pool: Pool, tmp_path: Path) -> None:
    """R-G81: which of two is meant is not for the bot to say."""
    rig = await _rig(db_pool, tmp_path)
    await _known_vendor(rig)
    rig.send(*await _two_paid())

    await rig.run()

    await _stands(rig, "unreadable")


async def test_a_mail_with_more_pdfs_than_are_read_or_an_oversized_one_asks(
    db_pool: Pool, tmp_path: Path
) -> None:
    """R-G81: what was not read may matter."""
    rig = await _rig(db_pool, tmp_path)
    await _known_vendor(rig)
    big = MediaFile(b"%PDF-1.7 " + b"0" * (10 * 1024 * 1024), "application/pdf", "Other.pdf")
    rig.send(NEXT, big)
    many = [_paper(f"2713-0000-1{n:03d}", seller="Otro") for n in range(6)]
    rig.send(NEXT, *many, thread="many")

    await rig.run()

    assert await _asked(db_pool) == ["unreadable", "unreadable"]  # both asked; one address is told once a day
    assert len(await _expenses(db_pool)) == 1


async def test_one_address_tells_the_admin_of_a_doubt_once_a_day(db_pool: Pool, tmp_path: Path) -> None:
    """R-G81: the later mails of that address keep their button and say nothing that day."""
    rig = await _rig(db_pool, tmp_path)
    await _known_vendor(rig)
    rig.send(_paper("2713-0000-0002", "S/ 105.00"))
    rig.send(_paper("2713-0000-0003", "S/ 106.00"), thread="second")

    await rig.run()

    assert await _asked(db_pool) == ["currency", "currency"]
    assert len(await _told(db_pool, "GA-764")) == 1
    assert [m[:2] for m in await _mails(db_pool)] == [
        ("linked", None),
        ("pending", "asked"),
        ("pending", "asked"),
    ]


async def test_a_reader_that_hangs_counts_a_try_and_leaves_the_mail_pending(
    db_pool: Pool, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """R-G81: the mailbox and the reader have a time limit, and the mail is tried again later."""

    async def _hang(*_args: object, **_kwargs: object) -> None:
        await asyncio.sleep(30)

    rig = await _rig(db_pool, tmp_path)
    await _known_vendor(rig)
    rig.send(NEXT)
    monkeypatch.setattr(mail_auto_run, "_READER_SECONDS", 0.05)
    assert rig.deps.reader is not None
    monkeypatch.setattr(rig.deps.reader, "read", _hang)

    await rig.run()

    assert await _mails(db_pool) == [("linked", None, 0), ("pending", None, 1)]
    assert len(await _expenses(db_pool)) == 1


async def test_a_message_that_cannot_be_built_is_still_told_in_one_line(
    db_pool: Pool, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """R-G81: a log line alone is not enough: the admin gets GA-788, with no buttons."""

    async def _refuse(*_args: object, **_kwargs: object) -> None:
        raise RuntimeError("no labels")

    rig = await _rig(db_pool, tmp_path)
    await _known_vendor(rig)
    monkeypatch.setattr(mail_auto_notice.queries, "labels", _refuse)
    rig.send(NEXT)

    await rig.run()

    (plain,) = await _told(db_pool, "GA-788")
    assert plain.buttons == []
    assert "2713-0000-0002" in plain.text
    assert await _told(db_pool, "GA-763") == []
    assert [row[0] for row in await _expenses(db_pool)] == [OWNER, AUTO_ACTOR]


async def test_the_first_yes_shows_the_address_and_says_it_will_register_by_itself(
    db_pool: Pool, tmp_path: Path
) -> None:
    """R-G81, E-D894: the admin sees which address their "Sí" lists, and what that means, before tapping."""
    rig = await _rig(db_pool, tmp_path)
    await watching(rig.chat)
    rig.send(BASE, received=BASE_RECEIVED)
    await arrive(rig.chat)
    card = await rig.chat.press(buttons(await rig.chat.send("/correo"))["1"])
    await rig.chat.press(buttons(card)["Registrar como gasto"])

    question = await rig.chat.send(VENDOR)

    assert [r.rule_id for r in question] == ["GA-790"]
    assert SELLER in question[0].text
    assert "se registran solos" in question[0].text


# --- The delta review's fixes (R-G81) ---


async def _blocked_on(lock: asyncio.Lock, task: asyncio.Task[str]) -> None:
    """Wait until ``task`` stands in the queue of ``lock``: it has read, decided, and waits to save."""
    async with asyncio.timeout(30):
        while not getattr(lock, "_waiters", None):
            assert not task.done(), "the task ended without waiting for the lock"
            await asyncio.sleep(0.02)


def _expenses_lock(rig: Rig) -> asyncio.Lock:
    seams = rig.deps.expenses_seams.held
    assert seams is not None  # the module is on
    return seams.lock


async def _while_it_waits(rig: Rig, change: Callable[[AsyncConnection[Any]], Awaitable[None]]) -> str:
    """Run the mail's registration with the lock held elsewhere; ``change`` happens while it waits."""
    rig.send(NEXT)
    await arrive(rig.chat)
    lock = _expenses_lock(rig)
    async with lock:  # a filing, between taking the lock and taking the number
        automatic = asyncio.create_task(rig.ask_directly(await _pending_id(rig.pool)))
        await _blocked_on(lock, automatic)
        async with rig.pool.connection() as conn:
            await change(conn)
    return await asyncio.wait_for(automatic, 30)


async def test_a_saver_of_the_number_never_waits_for_the_expenses_lock_while_holding_the_number(
    db_pool: Pool, tmp_path: Path
) -> None:
    """E-D894: every filing takes the expenses lock first and the number after; so must the automatic one."""
    rig = await _rig(db_pool, tmp_path)
    await _known_vendor(rig)
    async with db_pool.connection() as conn:
        cur = await conn.execute("SELECT party_id FROM expenses_expenses ORDER BY id LIMIT 1")
        ((party_id,),) = await cur.fetchall()

    async def file_meanwhile(conn: AsyncConnection[Any]) -> None:
        async with conn.transaction(), asyncio.timeout(5):  # would wait for ever in the old order
            await changes.lock_number(conn, party_id, "2713 0000 0002")

    result = await _while_it_waits(rig, file_meanwhile)

    assert result == expenses_api.AUTO_REGISTERED


async def _phase_a_expense(conn: AsyncConnection[Any], sets: str) -> None:
    """Change the one expense the vendor has, as another saver's commit would."""
    await conn.execute(f"UPDATE expenses_expenses SET {sets}")  # noqa: S608  # literal test text, no input


@pytest.mark.parametrize(
    ("reason", "sets"),
    [
        ("number_taken", "invoice_doc = '2713 0000 0002'"),
        (
            "refused_number",
            "invoice_doc = '2713-0000-0002', state = 'cancelled', cancelled_at = now(),"
            f" created_by = '{AUTO_ACTOR}'",
        ),
    ],
)
async def test_a_number_filed_or_refused_while_the_mail_waits_for_the_lock_asks(
    db_pool: Pool, tmp_path: Path, reason: str, sets: str
) -> None:
    """E-D894: what the decision read is read again under the number's lock; the first saver wins."""
    rig = await _rig(db_pool, tmp_path)
    await _known_vendor(rig)

    result = await _while_it_waits(rig, lambda conn: _phase_a_expense(conn, sets))

    assert result == expenses_api.AUTO_ASKED
    assert await _asked(db_pool) == [reason]
    assert len(await _expenses(db_pool)) == 1


async def test_a_number_typed_into_the_book_while_the_mail_waits_for_the_lock_asks(
    db_pool: Pool, tmp_path: Path
) -> None:
    """E-D894: a hand-typed row that lands while the mail waits is found under the lock."""
    rig = await _rig(db_pool, tmp_path)
    await _known_vendor(rig)

    async def type_row(conn: AsyncConnection[Any]) -> None:
        await conn.execute(
            "INSERT INTO expenses_book_rows (origin, idem_key, sheet_code, date_text, concept, state)"
            " VALUES ('owner', 'hand-2', 'BA US$', '28/12', 'Nube Sur 2713 0000 0002', 'present')"
        )

    result = await _while_it_waits(rig, type_row)

    assert result == expenses_api.AUTO_ASKED
    assert await _asked(db_pool) == ["number_in_book"]
    assert len(await _expenses(db_pool)) == 1


async def test_a_month_the_bank_closed_while_the_mail_waits_for_the_lock_asks(
    db_pool: Pool, tmp_path: Path
) -> None:
    """E-D894: the closed months are read again under the lock too."""
    rig = await _rig(db_pool, tmp_path)
    await _known_vendor(rig)
    paid = (NOW - timedelta(days=3)).date()

    async def close_month(conn: AsyncConnection[Any]) -> None:
        cur = await conn.execute("SELECT account_code FROM expenses_payments ORDER BY id LIMIT 1")
        ((code,),) = await cur.fetchall()
        await conn.execute(
            "INSERT INTO bank_closed_months (account_code, year, month, closed_by) VALUES (%s, %s, %s, 'x')",
            (code, paid.year, paid.month),
        )

    result = await _while_it_waits(rig, close_month)

    assert result == expenses_api.AUTO_ASKED
    assert await _asked(db_pool) == ["bank_month"]


async def test_anular_of_a_hidden_vendor_still_annuls_and_drops_the_listing(
    db_pool: Pool, tmp_path: Path
) -> None:
    """E-D894: a vendor hidden meanwhile cannot lose the address, and that is not a failure of the annul."""
    rig = await _rig(db_pool, tmp_path)
    await _known_vendor(rig)
    told, _ = await _registered_message(rig)
    async with db_pool.connection() as conn:
        await conn.execute("UPDATE catalog_parties SET hidden_at = now()")

    asked = await rig.chat.press(told.buttons[1].id)
    done = await rig.chat.press(buttons(asked)["Sí, anular"])

    assert [r.rule_id for r in done] == ["GA-787"]
    assert "quit" not in done[0].text
    _, listed = await _listing(db_pool)
    assert (
        listed == 0
    )  # the listing row goes even when the vendor cannot be edited, so nothing lists it again
    assert (await _mails(db_pool))[1] == ("linked", "refused", 0)
    async with db_pool.connection() as conn:
        cur = await conn.execute("SELECT count(*) FROM expenses_expenses WHERE state <> 'cancelled'")
        assert await cur.fetchone() == (1,)  # only the phase A one is left


async def test_an_invoice_and_its_receipt_of_one_number_register_once(db_pool: Pool, tmp_path: Path) -> None:
    """R-G81: an invoice already marked paid next to its receipt is one paper, not two."""
    rig = await _rig(db_pool, tmp_path)
    await _known_vendor(rig)
    invoice = MediaFile(b"%PDF-1.7 invoice 0002", "application/pdf", "Invoice-2713-0000-0002.pdf")
    TEXTS[invoice.data] = FileText(
        f"Invoice\n{VENDOR}, Inc.\nInvoice number 2713-0000-0002\nDate paid {_day(3)}\nAmount paid $105.00"
    )
    rig.send(invoice, NEXT)

    await rig.run()

    assert await _asked(db_pool) == []
    assert len(await _expenses(db_pool)) == 2


async def test_the_first_yes_does_not_promise_a_listing_that_would_fail(
    db_pool: Pool, tmp_path: Path
) -> None:
    """E-D894: an address on another vendor is not listed, so the plain question is shown (GA-744)."""
    rig = await _rig(db_pool, tmp_path)
    await watching(rig.chat)
    async with db_pool.connection() as conn:
        other = await parties.add_vendor(conn, parties.NewVendor("Otro Proveedor"), actor=OWNER, now=NOW)
        await parties.update_party(conn, other.id, {"emails": (SELLER,)}, actor=OWNER, now=NOW)
    rig.send(BASE, received=BASE_RECEIVED)
    await arrive(rig.chat)
    card = await rig.chat.press(buttons(await rig.chat.send("/correo"))["1"])
    await rig.chat.press(buttons(card)["Registrar como gasto"])

    question = await rig.chat.send(VENDOR)

    assert [r.rule_id for r in question] == ["GA-744"]


async def test_a_full_list_or_a_hidden_vendor_does_not_fit_one_more_address(db_pool: Pool) -> None:
    """E-D894: the listing check is the one the listing itself makes, and writes nothing."""
    full = tuple(f"a{n}@nube-sur.example" for n in range(vendor_mail.MAX_ADDRESSES))
    async with db_pool.connection() as conn:
        party = await parties.add_vendor(conn, parties.NewVendor(VENDOR), actor=OWNER, now=NOW)
        assert await catalog_api.address_listing_fits(conn, party.id, SELLER)
        assert await catalog_api.address_listing_fits(conn, None, SELLER)
        await parties.update_party(conn, party.id, {"emails": full}, actor=OWNER, now=NOW)
        assert not await catalog_api.address_listing_fits(conn, party.id, SELLER)
        assert await catalog_api.address_listing_fits(conn, party.id, full[0].upper())
        assert not await catalog_api.address_listing_fits(conn, None, full[0])  # another vendor's
        await conn.execute("UPDATE catalog_parties SET hidden_at = now()")
        assert not await catalog_api.address_listing_fits(conn, party.id, full[0])


async def test_a_vendor_with_a_ruc_does_not_fit_an_address(db_pool: Pool) -> None:
    """R-G81: a vendor with a RUC never registers by itself, so GA-790 must not promise it."""
    async with db_pool.connection() as conn:
        party = await parties.add_vendor(conn, parties.NewVendor(VENDOR), actor=OWNER, now=NOW)
        assert await catalog_api.address_listing_fits(conn, party.id, SELLER)
        await conn.execute("UPDATE catalog_parties SET ruc = '20100000017' WHERE id = %s", (party.id,))
        assert not await catalog_api.address_listing_fits(conn, party.id, SELLER)
