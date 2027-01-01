"""Mail nobody took reaches the inbox, in plain words (R-I1 to R-I5)."""

from datetime import UTC, datetime
from pathlib import Path

import pytest
from mail_rig import FakeMail

from integration.inbox_chat import (
    Pool,
    _empty_inbox,  # noqa: F401  autouse
    arrive,
    buttons,
    chat_for,
    said,
    watching,
)
from invoicebot.kernel.access import Roles
from invoicebot.kernel.config import ErpConfig
from invoicebot.kernel.mail import ReadMail
from invoicebot.kernel.registry import ModuleOff
from invoicebot.modules.inbox import module, records
from invoicebot.modules.inbox.intake import entry_of

pytestmark = pytest.mark.asyncio(loop_scope="session")


async def test_a_new_mail_is_listed(db_pool: Pool, tmp_path: Path) -> None:
    """R-I2: what the watcher found no taker for is on the list."""
    mail = FakeMail()
    chat = chat_for(db_pool, tmp_path, "telegram", mail)
    await watching(chat)
    mail.add("t1", subject="Factura F002-318", sender="facturas@servicios.example")

    await arrive(chat)
    replies = await chat.send("/correo")

    assert "facturas@servicios․example" in said(replies)
    assert "Factura F002-318" in said(replies)


async def test_keeping_and_ignoring_a_mail_acts_on_nothing(db_pool: Pool, tmp_path: Path) -> None:
    """R-I4: no mail is sent or drafted, and no message goes out about one that arrives."""
    mail = FakeMail()
    chat = chat_for(db_pool, tmp_path, "telegram", mail)
    await watching(chat)
    arrived = mail.add("t1", subject="Factura F002-318", sender="facturas@servicios.example")
    async with db_pool.connection() as conn:
        before = await (await conn.execute("SELECT count(*) FROM outbox")).fetchone()

    await arrive(chat)
    async with db_pool.connection() as conn:
        after = await (await conn.execute("SELECT count(*) FROM outbox")).fetchone()
    listed = buttons(await chat.send("/correo"))
    card = buttons(await chat.press(listed["1"]))
    confirm = buttons(await chat.press(card["Ignorar remitente"]))
    done = await chat.press(confirm["Confirmar"])

    assert "No hay correo sin atender." in said(done)

    assert after == before
    assert (mail.sent, mail.drafts) == ([], {})
    assert mail.messages == {arrived.id: arrived}


async def test_what_is_kept_of_a_mail_is_plain() -> None:
    """R-I5: a link and formatting go; a sender that is no plain address is dropped."""
    kept = entry_of(
        ReadMail(
            "m1",
            "t1",
            frozenset({"INBOX"}),
            datetime.now(UTC),
            sender="a@b.example, c@d.example",
            subject="*Paga* en https://mal.example",
            snippet="uno\ndos",
            attachment_names=("a_b.pdf",),
        )
    )

    assert (kept.sender, kept.subject, kept.snippet) == ("", "Paga en", "uno dos")
    assert kept.files == "a b․pdf"


@pytest.mark.parametrize("oversized", [True, False])
async def test_entry_of_keeps_oversized(oversized: bool) -> None:
    """R-I7: a mail too big to read is marked as such, and one that fits is not."""
    kept = entry_of(ReadMail("m3", "t3", frozenset({"INBOX"}), datetime.now(UTC), oversized=oversized))

    assert kept.oversized is oversized


async def test_the_module_needs_the_company_mailbox() -> None:
    """R-I1: without the mail section it does not start."""
    with pytest.raises(ModuleOff) as off:
        module.build(ErpConfig(enabled=("inbox",)), Roles("o", frozenset()), None)

    assert off.value.problem.names == ("mail",)


def _mail(*names: str) -> ReadMail:
    return ReadMail(
        "m2", "t2", frozenset({"INBOX"}), datetime.now(UTC), sender="a@b.example", attachment_names=names
    )


async def test_an_attachment_named_like_a_link_is_still_listed() -> None:
    """R-I5, R-I10: the name keeps its text with look-alike dots, so the mail can still be linked."""
    kept = entry_of(_mail("www.proveedor.com_F001-12.pdf"))

    assert kept.files != ""
    assert "www" in kept.files


async def test_the_pdf_is_kept_even_among_many_attachments() -> None:
    """R-I12: with six or more files the PDF is among the five shown, so the invoice question is asked."""
    kept = entry_of(_mail("a.jpg", "b.jpg", "c.jpg", "d.jpg", "e.jpg", "f.jpg", "F001-1.pdf"))

    assert "pdf" in kept.files
    assert len(kept.files.split(", ")) == 5


class _Checker:
    """Stands in for the mail-invoice checker; the keep path never calls it."""

    async def read(self, pdf: bytes) -> None:
        raise AssertionError("the keep path does no I/O")

    async def confirm(self, invoice: object) -> None:
        raise AssertionError("the keep path does no I/O")


async def _scans(
    db_pool: Pool, tmp_path: Path, *, settings: dict[str, object] | None, deps: bool = True, **mail: object
) -> list[object]:
    """Keep one mail through the watcher; return the ``scan`` mark of each kept row."""
    box = FakeMail()
    extra: dict[str, object] = {}
    if deps:
        extra = {"mail_invoices": _Checker(), "invoices": _Door()}
    chat = chat_for(db_pool, tmp_path, "telegram", box, deps=extra)
    if settings is not None:
        chat.erp_modules["inbox"] = settings
    await watching(chat)
    box.add("t1", **{"sender": "facturas@servicios.example", "attachment_names": ("F001-1.pdf",), **mail})
    await arrive(chat)
    async with db_pool.connection() as conn:
        rows = await (await conn.execute("SELECT scan FROM inbox_mail")).fetchall()
    return [row[0] for row in rows]


class _Door:
    max_pdf_bytes = 1_000_000


_ON: dict[str, object] = {"mail_invoices": True}


async def test_switch_off_keeps_the_mail_with_no_scan_mark(db_pool: Pool, tmp_path: Path) -> None:
    """R-I14: off (the default), a vouched mail with a PDF is kept exactly as before."""
    assert await _scans(db_pool, tmp_path, settings=None, verified=True) == [None]


async def test_switch_on_marks_a_vouched_mail_with_a_pdf(db_pool: Pool, tmp_path: Path) -> None:
    """R-I14: on, the keep marks it 'todo' and does no I/O."""
    assert await _scans(db_pool, tmp_path, settings=_ON, verified=True) == ["todo"]


@pytest.mark.parametrize(
    "mail",
    [
        {"verified": False},
        {"verified": True, "attachment_names": ("a.xml", "b.docx")},
        {"verified": True, "oversized": True},
    ],
    ids=["unvouched", "no-pdf", "oversized"],
)
async def test_switch_on_leaves_other_mail_unmarked(
    db_pool: Pool, tmp_path: Path, mail: dict[str, object]
) -> None:
    """R-I14: an unvouched, no-PDF or oversized mail is kept and left on the list, unmarked."""
    assert await _scans(db_pool, tmp_path, settings=_ON, **mail) == [None]


async def test_an_ignored_sender_is_not_kept_even_with_the_switch_on(db_pool: Pool, tmp_path: Path) -> None:
    """R-I3, R-I14: ignoring wins; nothing is kept or marked."""
    async with db_pool.connection() as conn:
        await records.ignore(conn, "facturas@servicios.example", "x", verified=True)
    assert await _scans(db_pool, tmp_path, settings=_ON, verified=True) == []


async def test_without_the_sunat_check_the_scan_stays_off_with_one_warning(
    db_pool: Pool, tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    """R-I14: on but with no checker, the module still runs and marks nothing."""
    with caplog.at_level("WARNING"):
        marks = await _scans(db_pool, tmp_path, settings=_ON, deps=False, verified=True)

    assert marks == [None]
    assert [r.getMessage() for r in caplog.records if "mail_invoices is on" in r.getMessage()] != []


async def test_a_bad_inbox_section_keeps_the_module_on_and_the_scan_off(
    db_pool: Pool, tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    """R-I21: a bad key never turns the inbox off; only the scan stays off, and the log names the key."""
    with caplog.at_level("WARNING"):
        marks = await _scans(
            db_pool, tmp_path, settings={"mail_invoices": True, "max_pdfs_per_mail": 0}, verified=True
        )

    assert marks == [None]
    assert any("max_pdfs_per_mail" in r.getMessage() for r in caplog.records)


async def test_entry_of_keeps_only_the_plain_recipients_and_at_most_fifty() -> None:
    """R-G81: what is kept is the plain To and Cc list, cut at 50; the lax list is never kept."""
    many = tuple(f"a{n}@example.org" for n in range(60))
    mail = ReadMail(
        "m9",
        "t9",
        frozenset({"INBOX"}),
        datetime.now(UTC),
        recipients=("lax@example.org",),
        plain_recipients=many,
    )

    assert entry_of(mail).recipients == list(many[:50])
