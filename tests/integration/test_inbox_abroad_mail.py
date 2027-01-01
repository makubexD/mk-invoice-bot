"""A receipt from abroad taken from a listed mail: the card button and what it opens (R-I24, R-G80)."""

from __future__ import annotations

from collections.abc import AsyncIterator
from dataclasses import replace
from datetime import UTC, datetime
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
from integration.task_context import task_context
from invoicebot.kernel.files import FileText, MediaFile
from invoicebot.kernel.storage import StorageUnavailable
from invoicebot.kernel.wiring import ModuleDeps
from invoicebot.modules import AVAILABLE
from invoicebot.modules.catalog import parties, vendor_mail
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
        await conn.execute("DELETE FROM k_audit WHERE action LIKE 'vendor_mail%' OR action LIKE 'abroad_%'")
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


# --- The first "Sí" lists the sender on the seller (R-G81, E-D894) ---

NOW = datetime(2026, 12, 31, 15, 0, tzinfo=UTC)


async def _vendor(pool: Pool, name: str, emails: tuple[str, ...] = ()) -> int:
    """A vendor with no RUC, with ``emails`` already listed."""
    async with pool.connection() as conn:
        party = await parties.add_vendor(conn, parties.NewVendor(name), actor=OWNER, now=NOW)
        if emails:
            await parties.update_party(conn, party.id, {"emails": emails}, actor=OWNER, now=NOW)
    return party.id


async def _listed(pool: Pool) -> dict[str, tuple[str, ...]]:
    """Each vendor's listed addresses, by its name."""
    async with pool.connection() as conn:
        cur = await conn.execute("SELECT short_name, emails FROM catalog_parties WHERE kind = 'vendor'")
        return {row[0]: tuple(row[1]) for row in await cur.fetchall()}


async def _audits(pool: Pool, action: str) -> list[dict[str, object]]:
    async with pool.connection() as conn:
        cur = await conn.execute("SELECT detail FROM k_audit WHERE action = %s ORDER BY id", (action,))
        return [row[0] for row in await cur.fetchall()]


async def test_the_first_yes_lists_the_sender_and_it_shows_in_catalogo(db_pool: Pool, tmp_path: Path) -> None:
    """R-G81: the address is listed with the save, audited, and the seller's Catálogo card shows it."""
    mail, folders = FakeMail(), FakeFolders()
    chat = _chat(db_pool, tmp_path, mail, folders)
    await watching(chat)
    _mail(mail, (INVOICE, RECEIPT))
    category = await _asked_category(chat)
    assert await _listed(db_pool) == {"Nube Sur": ()}  # nothing listed before the category press

    await chat.press(category[-1].buttons[0].id)

    assert await _listed(db_pool) == {"Nube Sur": (SELLER,)}
    async with db_pool.connection() as conn:
        cur = await conn.execute("SELECT address, listed_by, via FROM catalog_vendor_mail_listed")
        assert await cur.fetchall() == [(SELLER, OWNER, "abroad_mail")]
        cur = await conn.execute("SELECT linked_via, address_done_at IS NOT NULL FROM inbox_mail")
        assert await cur.fetchall() == [("abroad_mail", True)]
    (line,) = await _audits(db_pool, "vendor_mail_listed")
    assert line["via"] == "abroad_mail"
    assert line["result"] == "listed"
    assert SELLER not in str(line)
    party_id = await _vendor_id(db_pool, "Nube Sur")
    [card] = await chat.press(f"cat_vmail_{party_id}")
    assert card.rule_id == "CA-257"
    assert SELLER in card.text
    assert [b.title for b in card.buttons] == ["Quitar correo", "Volver"]


async def _vendor_id(pool: Pool, name: str) -> int:
    async with pool.connection() as conn:
        cur = await conn.execute("SELECT id FROM catalog_parties WHERE short_name = %s", (name,))
        row = await cur.fetchone()
    assert row is not None
    return int(row[0])


async def test_a_tenth_address_is_refused_and_the_expense_still_saves(db_pool: Pool, tmp_path: Path) -> None:
    """E-D890: nine addresses are the most; the sender is not listed, the expense and the link are kept."""
    mail, folders = FakeMail(), FakeFolders()
    chat = _chat(db_pool, tmp_path, mail, folders)
    await watching(chat)
    nine = tuple(f"a{n}@nube-sur.example" for n in range(vendor_mail.MAX_ADDRESSES))
    await _vendor(db_pool, "Nube Sur", nine)
    _mail(mail, (RECEIPT,))

    done = await chat.press((await _asked_category(chat))[-1].buttons[0].id)

    assert [r.rule_id for r in done] == ["GA-747"]
    assert await _listed(db_pool) == {"Nube Sur": nine}
    assert await _expense_count(db_pool) == 1
    assert await _states(db_pool) == ["linked"]
    (line,) = await _audits(db_pool, "vendor_mail_not_listed")
    assert line["result"] == "full"


async def test_an_address_on_another_vendor_is_not_listed(db_pool: Pool, tmp_path: Path) -> None:
    """Point 3: one address never sits on two vendors through this act; the expense saves."""
    mail, folders = FakeMail(), FakeFolders()
    chat = _chat(db_pool, tmp_path, mail, folders)
    await watching(chat)
    await _vendor(db_pool, "Otro Vendedor", (SELLER,))
    _mail(mail, (RECEIPT,))

    done = await chat.press((await _asked_category(chat))[-1].buttons[0].id)

    assert [r.rule_id for r in done] == ["GA-747"]
    assert await _listed(db_pool) == {"Otro Vendedor": (SELLER,), "Nube Sur": ()}
    (line,) = await _audits(db_pool, "vendor_mail_not_listed")
    assert line["result"] == "on_another"
    async with db_pool.connection() as conn:
        cur = await conn.execute("SELECT count(*) FROM catalog_vendor_mail_listed")
        assert await cur.fetchone() == (0,)


async def test_an_unverified_sender_lists_nothing(db_pool: Pool, tmp_path: Path) -> None:
    """R-G81: a sender the mailbox stops vouching for before the category press is refused, nothing listed."""
    mail, folders = FakeMail(), FakeFolders()
    chat = _chat(db_pool, tmp_path, mail, folders)
    await watching(chat)
    _mail(mail, (RECEIPT,))
    category = await _asked_category(chat)
    async with db_pool.connection() as conn:
        await conn.execute("UPDATE inbox_mail SET verified = false")

    done = await chat.press(category[-1].buttons[0].id)

    assert [r.rule_id for r in done] == ["GA-761"]
    assert await _listed(db_pool) == {"Nube Sur": ()}
    assert await _expense_count(db_pool) == 0
    assert await _audits(db_pool, "vendor_mail_listed") == []


async def test_the_removal_of_a_listed_address_is_forgotten(db_pool: Pool, tmp_path: Path) -> None:
    """The listing moment goes with the address: "Quitar correo" on the card removes both."""
    mail, folders = FakeMail(), FakeFolders()
    chat = _chat(db_pool, tmp_path, mail, folders)
    await watching(chat)
    _mail(mail, (RECEIPT,))
    await chat.press((await _asked_category(chat))[-1].buttons[0].id)
    party_id = await _vendor_id(db_pool, "Nube Sur")
    [card] = await chat.press(f"cat_vmail_{party_id}")

    await chat.press(buttons([card])["Quitar correo"])

    assert await _listed(db_pool) == {"Nube Sur": ()}
    async with db_pool.connection() as conn:
        cur = await conn.execute("SELECT count(*) FROM catalog_vendor_mail_listed")
        assert await cur.fetchone() == (0,)


# --- The pass over mails linked before their address was listed (R-I25, E-D894) ---

LATER = datetime(2027, 1, 5, 9, 0, tzinfo=UTC)


async def _run_pickup(chat: CatalogChat, pool: Pool, now: datetime = LATER) -> None:
    """Run the inbox's pick-up task once at ``now``, as the kernel's periodic loop would."""
    door = chat._intake.front_door  # type: ignore[union-attr]  # a message was delivered
    assert door is not None
    inbox = door.registry.by_name("inbox")
    assert inbox is not None
    [task] = [each for each in inbox.periodic if each.key == "pick_up_addresses"]
    await task.run(replace(task_context(pool, inbox, now), owner=OWNER))


async def _linked_as_phase_a_did(chat: CatalogChat, pool: Pool, mail: FakeMail) -> int:
    """Register one receipt, then put the mail and seller back as phase A left them (linked, not listed)."""
    _mail(mail, (RECEIPT,))
    await chat.press((await _asked_category(chat))[-1].buttons[0].id)
    party_id = await _vendor_id(pool, "Nube Sur")
    async with pool.connection() as conn:
        await vendor_mail.remove_email(conn, {"admin"}, party_id, SELLER, actor=OWNER, now=NOW)
        await conn.execute("UPDATE inbox_mail SET address_done_at = NULL")
        await conn.execute("DELETE FROM k_audit WHERE action LIKE 'vendor_mail%'")
    assert await _listed(pool) == {"Nube Sur": ()}
    return party_id


async def test_the_pass_lists_the_address_of_a_linked_mail(db_pool: Pool, tmp_path: Path) -> None:
    """R-I25: the address is listed with no question, audited, and its moment is the pass's own."""
    mail = FakeMail()
    chat = _chat(db_pool, tmp_path, mail, FakeFolders())
    await watching(chat)
    await _linked_as_phase_a_did(chat, db_pool, mail)

    await _run_pickup(chat, db_pool)

    assert await _listed(db_pool) == {"Nube Sur": (SELLER,)}
    async with db_pool.connection() as conn:
        cur = await conn.execute("SELECT address, listed_at, listed_by, via FROM catalog_vendor_mail_listed")
        assert await cur.fetchall() == [(SELLER, LATER, OWNER, "pickup")]
        cur = await conn.execute("SELECT address_done_at IS NOT NULL FROM inbox_mail")
        assert await cur.fetchall() == [(True,)]
    (line,) = await _audits(db_pool, "vendor_mail_listed")
    assert line["via"] == "pickup"
    assert line["result"] == "listed"
    assert SELLER not in str(line)


async def test_the_pass_run_twice_changes_nothing(db_pool: Pool, tmp_path: Path) -> None:
    """R-I25: the mail is dealt with once, so a second run, even much later, writes nothing."""
    mail = FakeMail()
    chat = _chat(db_pool, tmp_path, mail, FakeFolders())
    await watching(chat)
    await _linked_as_phase_a_did(chat, db_pool, mail)
    await _run_pickup(chat, db_pool)

    await _run_pickup(chat, db_pool, datetime(2027, 2, 1, tzinfo=UTC))

    async with db_pool.connection() as conn:
        cur = await conn.execute("SELECT listed_at FROM catalog_vendor_mail_listed")
        assert await cur.fetchall() == [(LATER,)]
    assert len(await _audits(db_pool, "vendor_mail_listed")) == 1


async def test_an_address_the_admin_removed_is_not_listed_again(db_pool: Pool, tmp_path: Path) -> None:
    """R-I25: a mail already dealt with is left alone, so a removal stands."""
    mail = FakeMail()
    chat = _chat(db_pool, tmp_path, mail, FakeFolders())
    await watching(chat)
    party_id = await _linked_as_phase_a_did(chat, db_pool, mail)
    await _run_pickup(chat, db_pool)
    async with db_pool.connection() as conn:
        await vendor_mail.remove_email(conn, {"admin"}, party_id, SELLER, actor=OWNER, now=NOW)

    await _run_pickup(chat, db_pool, datetime(2027, 2, 1, tzinfo=UTC))

    assert await _listed(db_pool) == {"Nube Sur": ()}


async def test_a_mail_linked_by_hand_lists_nothing(db_pool: Pool, tmp_path: Path) -> None:
    """R-I25: no ``linked_via``, no listing: a link by hand (R-I11) is not the act of listing."""
    mail = FakeMail()
    chat = _chat(db_pool, tmp_path, mail, FakeFolders())
    await watching(chat)
    await _linked_as_phase_a_did(chat, db_pool, mail)
    async with db_pool.connection() as conn:
        await conn.execute("UPDATE inbox_mail SET linked_via = NULL")

    await _run_pickup(chat, db_pool)

    assert await _listed(db_pool) == {"Nube Sur": ()}
    assert await _audits(db_pool, "vendor_mail_listed") == []
    async with db_pool.connection() as conn:
        cur = await conn.execute("SELECT address_done_at IS NULL FROM inbox_mail")
        assert await cur.fetchall() == [(True,)]


async def test_a_linked_mail_the_mailbox_no_longer_vouches_for_lists_nothing(
    db_pool: Pool, tmp_path: Path
) -> None:
    """R-G81: only a verified sender is ever listed; the mail is marked dealt with."""
    mail = FakeMail()
    chat = _chat(db_pool, tmp_path, mail, FakeFolders())
    await watching(chat)
    await _linked_as_phase_a_did(chat, db_pool, mail)
    async with db_pool.connection() as conn:
        await conn.execute("UPDATE inbox_mail SET verified = false")

    await _run_pickup(chat, db_pool)

    assert await _listed(db_pool) == {"Nube Sur": ()}
    async with db_pool.connection() as conn:
        cur = await conn.execute("SELECT address_done_at IS NOT NULL FROM inbox_mail")
        assert await cur.fetchall() == [(True,)]


async def test_a_seller_with_a_full_list_is_refused_and_the_mail_is_done(
    db_pool: Pool, tmp_path: Path
) -> None:
    """E-D890: nine addresses are the most; the pass audits the refusal and does not try again."""
    mail = FakeMail()
    chat = _chat(db_pool, tmp_path, mail, FakeFolders())
    await watching(chat)
    party_id = await _linked_as_phase_a_did(chat, db_pool, mail)
    nine = tuple(f"a{n}@nube-sur.example" for n in range(vendor_mail.MAX_ADDRESSES))
    async with db_pool.connection() as conn:
        await parties.update_party(conn, party_id, {"emails": nine}, actor=OWNER, now=NOW)

    await _run_pickup(chat, db_pool)

    assert await _listed(db_pool) == {"Nube Sur": nine}
    (line,) = await _audits(db_pool, "vendor_mail_not_listed")
    assert line["result"] == "full"
    async with db_pool.connection() as conn:
        cur = await conn.execute("SELECT address_done_at IS NOT NULL FROM inbox_mail")
        assert await cur.fetchall() == [(True,)]


async def test_the_pass_leaves_a_mail_alone_after_five_failed_tries(
    db_pool: Pool, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """E-D894: a mail that fails every time is counted and dropped from the pass after five tries."""
    calls: list[int] = []

    async def _fails(*_args: object, **_kwargs: object) -> None:
        calls.append(1)
        raise RuntimeError("the catalog is down")

    mail = FakeMail()
    chat = _chat(db_pool, tmp_path, mail, FakeFolders())
    await watching(chat)
    await _linked_as_phase_a_did(chat, db_pool, mail)
    monkeypatch.setattr("invoicebot.modules.inbox.pickup.expenses_api.pick_up_mail_address", _fails)

    for _ in range(8):
        await _run_pickup(chat, db_pool)

    assert len(calls) == 5
    async with db_pool.connection() as conn:
        cur = await conn.execute(
            "SELECT address_tries, address_done_at IS NULL FROM inbox_mail WHERE linked_via IS NOT NULL"
        )
        assert await cur.fetchall() == [(5, True)]
