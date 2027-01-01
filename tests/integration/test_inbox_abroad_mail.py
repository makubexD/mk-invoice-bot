"""A receipt from abroad taken from a listed mail: the card button and what it opens (R-I24, R-G80)."""

from __future__ import annotations

from collections.abc import AsyncIterator
from decimal import Decimal
from pathlib import Path

import pytest
import pytest_asyncio
from mail_rig import FakeMail

from integration.catalog_chat import OWNER, CatalogChat, Replies
from integration.catalog_db import COMPANY_RUC, catalog_fake_sunat, clear_catalog
from integration.expenses_db import clear_expenses
from integration.expenses_fakes import SETTINGS, FakeFolders, FakeMedia, FakeReader, FakeSheet
from integration.inbox_chat import (
    Pool,
    _empty_inbox,  # noqa: F401  autouse
    arrive,
    buttons,
    said,
    watching,
)
from invoicebot.kernel.files import FileText, MediaFile
from invoicebot.kernel.storage import StorageUnavailable
from invoicebot.kernel.wiring import ModuleDeps
from invoicebot.modules import AVAILABLE
from invoicebot.modules.expenses import expenses

pytestmark = pytest.mark.asyncio(loop_scope="session")

SELLER = "billing@nube-sur.example"
NUMBER = "2713-0183-0853"
BUTTON = "Registrar como gasto"
INVOICE = MediaFile(b"%PDF-1.7 invoice", "application/pdf", "Invoice-GNMRPTKA-0002.pdf")
RECEIPT = MediaFile(b"%PDF-1.7 receipt", "application/pdf", f"Receipt-{NUMBER}.pdf")
TEXTS = {
    INVOICE.data: FileText(
        "Invoice\nInvoice number GNMRPTKA-0002\nDate of issue December 28, 2026\nAmount due $100.00"
    ),
    RECEIPT.data: FileText(
        f"Receipt\nReceipt number {NUMBER}\nDate paid December 28, 2026\nAmount paid $100.00"
    ),
    b"%PDF-1.7 nothing": FileText("A page with nothing to read"),
}
NOTHING = MediaFile(b"%PDF-1.7 nothing", "application/pdf", "Hello.pdf")


@pytest_asyncio.fixture(autouse=True, loop_scope="session")
async def _no_expenses(db_pool: Pool) -> AsyncIterator[None]:
    async with db_pool.connection() as conn:
        await clear_expenses(conn)
        await clear_catalog(conn)
    yield
    async with db_pool.connection() as conn:
        await clear_expenses(conn)


def _chat(pool: Pool, tmp_path: Path, mail: FakeMail, folders: FakeFolders) -> CatalogChat:
    deps = ModuleDeps(
        sunat=catalog_fake_sunat(),
        company_ruc=COMPANY_RUC,
        company_mail=mail,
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
    chat.erp_keys = {"mail": {"account": "company"}}
    folders.add_top_folder(SETTINGS["facturas_folder_id"])
    return chat


def _mail(mail: FakeMail, files: tuple[MediaFile, ...], *, verified: bool = True, thread: str = "t1") -> None:
    sent = mail.add(
        thread,
        subject="Your receipt",
        sender=SELLER,
        attachment_names=tuple(file.name for file in files),
        verified=verified,
    )
    mail.files[sent.id] = files


async def _card(chat: CatalogChat) -> Replies:
    await arrive(chat)
    return await chat.press(buttons(await chat.send("/correo"))["1"])


async def _states(pool: Pool) -> list[str]:
    async with pool.connection() as conn:
        cur = await conn.execute("SELECT state FROM inbox_mail ORDER BY id")
        return [row[0] for row in await cur.fetchall()]


async def _register(chat: CatalogChat, card: Replies) -> Replies:
    """Press the card's button, name the seller and say yes; return the category question."""
    asked = await chat.press(buttons(card)[BUTTON])
    assert [r.rule_id for r in asked] == ["GA-004"]  # no such receipt labels its seller
    question = await chat.send("Nube Sur")
    return await chat.press(buttons(question)["Sí"])


async def test_a_verified_mail_is_registered_from_its_paid_receipt(db_pool: Pool, tmp_path: Path) -> None:
    """R-G80: one expense from an Invoice and a Receipt; the receipt is filed; the mail leaves the list."""
    mail, folders = FakeMail(), FakeFolders()
    chat = _chat(db_pool, tmp_path, mail, folders)
    await watching(chat)
    _mail(mail, (INVOICE, RECEIPT))
    card = await _card(chat)

    category = await _register(chat, card)
    assert await _states(db_pool) == ["pending"]  # nothing before the category press
    done = await chat.press(category[-1].buttons[0].id)

    assert [r.rule_id for r in done] == ["GA-747"]
    assert await _states(db_pool) == ["linked"]
    async with db_pool.connection() as conn:
        cur = await conn.execute("SELECT decided_by FROM inbox_mail")
        assert [row[0] for row in await cur.fetchall()] == [OWNER]
    async with db_pool.connection() as conn:
        cur = await conn.execute("SELECT id FROM expenses_expenses")
        (expense_id,) = [row[0] for row in await cur.fetchall()]
        expense = await expenses.get(conn, expense_id)
        (document,) = await expenses.documents(conn, expense_id)
        (payment,) = await expenses.payments(conn, expense_id)
    assert expense is not None
    assert (expense.invoice_kind, expense.invoice_doc) == ("recibo", NUMBER)
    assert document.file_name == f"Recibo_{NUMBER}.pdf"
    assert (payment.amount, payment.currency) == (Decimal("100.00"), "USD")


async def test_an_unverified_sender_has_no_button(db_pool: Pool, tmp_path: Path) -> None:
    """R-I24: the button needs a sender the mailbox vouches for."""
    mail = FakeMail()
    chat = _chat(db_pool, tmp_path, mail, FakeFolders())
    await watching(chat)
    _mail(mail, (RECEIPT,), verified=False)

    assert BUTTON not in buttons(await _card(chat))


async def test_a_mail_with_no_pdf_has_no_button(db_pool: Pool, tmp_path: Path) -> None:
    """R-I24: a mail with no PDF is not offered."""
    mail = FakeMail()
    chat = _chat(db_pool, tmp_path, mail, FakeFolders())
    await watching(chat)
    _mail(mail, (MediaFile(b"x", "image/png", "logo.png"),))

    assert BUTTON not in buttons(await _card(chat))


async def test_an_unpaid_invoice_alone_is_not_offered_as_paid(db_pool: Pool, tmp_path: Path) -> None:
    """R-G80: GA-760, nothing opened, the mail stays listed."""
    mail = FakeMail()
    chat = _chat(db_pool, tmp_path, mail, FakeFolders())
    await watching(chat)
    _mail(mail, (INVOICE,))
    card = await _card(chat)

    answered = await chat.press(buttons(card)[BUTTON])

    assert [r.rule_id for r in answered] == ["GA-760"]
    assert await _states(db_pool) == ["pending"]


async def test_a_mail_with_no_readable_receipt_stays_listed(db_pool: Pool, tmp_path: Path) -> None:
    """R-G80: GA-759, and the same when the mailbox cannot be read."""
    mail = FakeMail()
    chat = _chat(db_pool, tmp_path, mail, FakeFolders())
    await watching(chat)
    _mail(mail, (NOTHING,))
    card = await _card(chat)

    nothing = await chat.press(buttons(card)[BUTTON])
    mail.fail["attachments"] = [StorageUnavailable("down")]
    down = await chat.press(buttons(card)[BUTTON])

    assert [r.rule_id for r in nothing] == ["GA-759"]
    assert [r.rule_id for r in down] == ["GA-759"]
    assert await _states(db_pool) == ["pending"]


async def test_a_number_already_registered_saves_nothing(db_pool: Pool, tmp_path: Path) -> None:
    """R-G80, R-G78: the same receipt twice makes one expense and leaves the second mail listed."""
    mail = FakeMail()
    chat = _chat(db_pool, tmp_path, mail, FakeFolders())
    await watching(chat)
    _mail(mail, (RECEIPT,))
    first = await _card(chat)
    await chat.press((await _register(chat, first))[-1].buttons[0].id)
    _mail(mail, (RECEIPT,), thread="t2")
    await arrive(chat)
    await chat.send("/correo")
    second = await chat.press("bz_open_2")

    done = await chat.press((await _register(chat, second))[-1].buttons[0].id)

    assert [r.rule_id for r in done] == ["GA-746"]
    assert await _states(db_pool) == ["linked", "pending"]


async def test_not_abroad_ends_the_draft_and_keeps_the_mail(db_pool: Pool, tmp_path: Path) -> None:
    """R-G80: "No es del exterior" says so and leaves the mail listed."""
    mail = FakeMail()
    chat = _chat(db_pool, tmp_path, mail, FakeFolders())
    await watching(chat)
    _mail(mail, (RECEIPT,))
    card = await _card(chat)
    await chat.press(buttons(card)[BUTTON])
    question = await chat.send("Nube Sur")

    done = await chat.press(buttons(question)["No es del exterior"])

    assert [r.rule_id for r in done] == ["GA-762"]
    assert await _states(db_pool) == ["pending"]
    assert "Sigue en la lista" in said(done)


async def test_a_mail_gone_before_the_press_is_refused(db_pool: Pool, tmp_path: Path) -> None:
    """R-G80: a mail taken off the list meanwhile gets GA-761."""
    mail = FakeMail()
    chat = _chat(db_pool, tmp_path, mail, FakeFolders())
    await watching(chat)
    _mail(mail, (RECEIPT,))
    card = await _card(chat)
    async with db_pool.connection() as conn:
        await conn.execute("UPDATE inbox_mail SET state = 'seen'")

    answered = await chat.press(buttons(card)[BUTTON])

    assert [r.rule_id for r in answered] == ["GA-761"]


async def _asked_category(chat: CatalogChat) -> Replies:
    card = await _card(chat)
    return await _register(chat, card)


async def _expense_count(pool: Pool) -> int:
    async with pool.connection() as conn:
        cur = await conn.execute("SELECT count(*) FROM expenses_expenses")
        row = await cur.fetchone()
    assert row is not None
    return int(row[0])


async def test_other_bytes_at_the_category_press_save_nothing(db_pool: Pool, tmp_path: Path) -> None:
    """R-G80: the mail no longer gives the file that was read: GA-759, no expense, the mail stays listed."""
    mail = FakeMail()
    chat = _chat(db_pool, tmp_path, mail, FakeFolders())
    await watching(chat)
    _mail(mail, (RECEIPT,))
    category = await _asked_category(chat)
    (message_id,) = mail.files
    mail.files[message_id] = (MediaFile(b"%PDF-1.7 other", "application/pdf", RECEIPT.name),)

    done = await chat.press(category[-1].buttons[0].id)

    assert [r.rule_id for r in done] == ["GA-759"]
    assert await _expense_count(db_pool) == 0
    assert await _states(db_pool) == ["pending"]


async def test_a_mail_taken_off_the_list_meanwhile_saves_nothing(db_pool: Pool, tmp_path: Path) -> None:
    """R-G80: GA-761 at the category press, no expense."""
    mail = FakeMail()
    chat = _chat(db_pool, tmp_path, mail, FakeFolders())
    await watching(chat)
    _mail(mail, (RECEIPT,))
    category = await _asked_category(chat)
    async with db_pool.connection() as conn:
        await conn.execute("UPDATE inbox_mail SET state = 'seen'")

    done = await chat.press(category[-1].buttons[0].id)

    assert [r.rule_id for r in done] == ["GA-761"]
    assert await _expense_count(db_pool) == 0


async def test_a_forged_press_is_refused(db_pool: Pool, tmp_path: Path) -> None:
    """R-G80: an unverified mail and a junk argument both get GA-761."""
    mail = FakeMail()
    chat = _chat(db_pool, tmp_path, mail, FakeFolders())
    await watching(chat)
    _mail(mail, (RECEIPT,), verified=False)
    await arrive(chat)

    unverified = await chat.press("gas_abroadmail_1")
    junk = await chat.press("gas_abroadmail_x1")

    assert [r.rule_id for r in unverified] == ["GA-761"]
    assert [r.rule_id for r in junk] == ["GA-761"]


async def test_an_oversized_mail_has_no_button(db_pool: Pool, tmp_path: Path) -> None:
    """R-I24: the mailbox gave no files for it, so the button would lead nowhere."""
    mail = FakeMail()
    chat = _chat(db_pool, tmp_path, mail, FakeFolders())
    await watching(chat)
    _mail(mail, (RECEIPT,))
    await arrive(chat)
    async with db_pool.connection() as conn:
        await conn.execute("UPDATE inbox_mail SET oversized = true")

    assert BUTTON not in buttons(await chat.press(buttons(await chat.send("/correo"))["1"]))
