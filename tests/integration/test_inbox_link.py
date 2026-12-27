"""Vincular: a mail's files go to the expense the admin picks (R-I10 to R-I12)."""

from collections.abc import AsyncIterator
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path

import pytest
import pytest_asyncio
from mail_rig import FakeMail

from integration.catalog_chat import OWNER, CatalogChat
from integration.catalog_db import COMPANY_RUC, catalog_fake_sunat, clear_catalog
from integration.expenses_db import add_party, category_id, clear_expenses
from integration.expenses_fakes import SETTINGS, FakeFolders, FakeMedia, FakeSheet
from integration.inbox_chat import (
    Pool,
    _empty_inbox,  # noqa: F401  autouse
    arrive,
    buttons,
    chat_for,
    said,
    watching,
)
from invoicebot.kernel.files import FileText, MediaFile
from invoicebot.kernel.storage import StorageUnavailable
from invoicebot.kernel.wiring import ModuleDeps
from invoicebot.modules import AVAILABLE
from invoicebot.modules.inbox import records

pytestmark = pytest.mark.asyncio(loop_scope="session")

VENDOR = "facturas@servicios-ejemplo.example"
PDF = MediaFile(b"%PDF-1.4 x", "application/pdf", "F002-318.pdf")
XML = MediaFile(b"<Invoice/>", "application/xml", "F002-318.xml")


class _Reader:
    async def read(self, file: MediaFile) -> FileText:
        if file.mime != "application/xml":
            return FileText("")
        return FileText(
            "", doc="F002-318", total=Decimal("118.00"), currency="PEN", issuer=COMPANY_RUC, kind="factura"
        )


@pytest_asyncio.fixture(autouse=True, loop_scope="session")
async def _no_expenses(db_pool: Pool) -> AsyncIterator[None]:
    """No expenses before or after: they point at catalog rows other cleanups remove."""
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
        reader=_Reader(),
        media=FakeMedia(),
    )
    factories = {name: AVAILABLE[name] for name in ("admin", "catalog", "expenses", "inbox")}
    chat = CatalogChat(pool, tmp_path, "telegram", factories=factories, deps=deps, sender=OWNER)
    chat.erp_modules = {"expenses": SETTINGS}
    chat.erp_keys = {"mail": {"account": "company"}}
    folders.add_top_folder(SETTINGS["facturas_folder_id"])
    return chat


async def _expense(pool: Pool, nn: int = 1) -> int:
    async with pool.connection() as conn:
        party = await add_party(conn, "Servicios Ejemplo" if nn == 1 else f"Servicios Ejemplo {nn}")
        row = await (
            await conn.execute(
                "INSERT INTO expenses_expenses (number, year, month, nn, folder_name, party_id, "
                "category_id, invoice_state, state, created_by, created_at) VALUES "
                "(%s, 2026, 11, %s, %s, %s, %s, 'missing', 'open', 'owner', %s) "
                "RETURNING id",
                (
                    f"G-2026-11-{nn:02d}",
                    nn,
                    f"{nn:02d}_Servicios",
                    party,
                    await category_id(conn, "Combustible"),
                    datetime.now(UTC),
                ),
            )
        ).fetchone()
    assert row is not None
    return int(row[0])


async def _state(pool: Pool) -> list[tuple[str, str]]:
    async with pool.connection() as conn:
        cur = await conn.execute(
            "SELECT m.state, e.invoice_state FROM inbox_mail m, expenses_expenses e ORDER BY m.id, e.id"
        )
        return await cur.fetchall()


async def _asked(chat: CatalogChat, mail: FakeMail, thread: str = "t1") -> dict[str, str]:
    """Open the newest mail, press Vincular, pick the first expense; return the question's buttons."""
    sent = mail.add(
        thread, subject="Factura", sender=VENDOR, attachment_names=("F002-318.pdf",), verified=True
    )
    mail.files[sent.id] = (PDF, XML)
    await arrive(chat)
    card = await chat.press(buttons(await chat.send("/correo"))["1"])
    chosen = await chat.press(buttons(card)["Vincular a un gasto"])
    return buttons(await chat.press(buttons(chosen)["1"]))


async def test_the_invoice_is_filed_and_a_second_press_files_nothing(db_pool: Pool, tmp_path: Path) -> None:
    """R-I10, R-I12: filed once as the invoice; the mail leaves the list."""
    mail, folders = FakeMail(), FakeFolders()
    chat = _chat(db_pool, tmp_path, mail, folders)
    await watching(chat)
    await _expense(db_pool)
    asked = await _asked(chat, mail)

    done = await chat.press(asked["Es la factura"])
    saves = len([c for c in folders.calls if c[0] == "put_file"])
    again = await chat.press(asked["Es la factura"])

    assert "factura archivada" in said(done)
    assert "ya no está en la lista" in said(again)
    assert len([c for c in folders.calls if c[0] == "put_file"]) == saves == 2
    assert await _state(db_pool) == [("linked", "filed")]


async def test_another_document_leaves_the_invoice_pending(db_pool: Pool, tmp_path: Path) -> None:
    """R-I12: not the invoice, and the reply says it is still to be attached."""
    mail = FakeMail()
    chat = _chat(db_pool, tmp_path, mail, FakeFolders())
    await watching(chat)
    await _expense(db_pool)

    done = await chat.press((await _asked(chat, mail))["Es otro documento"])

    assert "sigue pendiente" in said(done)
    assert await _state(db_pool) == [("linked", "missing")]


async def test_a_later_mail_of_the_thread_offers_the_same_expense(db_pool: Pool, tmp_path: Path) -> None:
    """R-I11: the expense linked before is the first button, and nothing is linked without a press."""
    mail = FakeMail()
    chat = _chat(db_pool, tmp_path, mail, FakeFolders())
    await watching(chat)
    await _expense(db_pool)
    await chat.press((await _asked(chat, mail))["Es otro documento"])
    mail.add("t1", subject="Guía", sender=VENDOR, attachment_names=("guia.pdf",), verified=True)
    await arrive(chat)

    card = await chat.press(buttons(await chat.send("/correo"))["1"])

    assert next(iter(buttons(card))) == "A G-2026-11-01"


@pytest.mark.parametrize("failing", ["gmail", "drive"])
async def test_an_outage_leaves_the_mail_on_the_list(db_pool: Pool, tmp_path: Path, failing: str) -> None:
    """R-I10: unreachable Gmail or Drive says so and files nothing."""
    mail, folders = FakeMail(), FakeFolders()
    chat = _chat(db_pool, tmp_path, mail, folders)
    await watching(chat)
    await _expense(db_pool)
    asked = await _asked(chat, mail)
    if failing == "gmail":
        mail.fail["attachments"] = [StorageUnavailable("down")]
    else:
        folders.fail("put_file")

    done = await chat.press(asked["Es la factura"])

    assert "No pude guardarlo" in said(done)
    assert await _state(db_pool) == [("pending", "missing")]


async def test_no_expense_without_invoice_says_so(db_pool: Pool, tmp_path: Path) -> None:
    """R-I10: with nothing to pick, the admin is told to register the expense."""
    mail = FakeMail()
    chat = _chat(db_pool, tmp_path, mail, FakeFolders())
    await watching(chat)
    mail.add("t1", subject="Factura", sender=VENDOR, attachment_names=("a.pdf",))
    await arrive(chat)
    card = await chat.press(buttons(await chat.send("/correo"))["1"])

    reply = await chat.press(buttons(card)["Vincular a un gasto"])

    assert "No hay gastos sin factura" in said(reply)


async def _sql(pool: Pool, statement: str) -> None:
    async with pool.connection() as conn:
        await conn.execute(statement)


async def test_an_unverified_sender_is_warned_and_offered_no_expense(db_pool: Pool, tmp_path: Path) -> None:
    """R-I7, R-I11, E-D648: a forged address gets no shortcut; the invoice question repeats the warning."""
    mail = FakeMail()
    chat = _chat(db_pool, tmp_path, mail, FakeFolders())
    await watching(chat)
    await _expense(db_pool)
    await chat.press((await _asked(chat, mail))["Es otro documento"])
    mail.add("t1", subject="Factura", sender=VENDOR, attachment_names=("b.pdf",), verified=False)
    await arrive(chat)

    card = await chat.press(buttons(await chat.send("/correo"))["1"])
    chosen = await chat.press(buttons(card)["Vincular a un gasto"])
    question = await chat.press(buttons(chosen)["1"])

    assert "A G-2026-11-01" not in buttons(card)
    assert "No pude verificar" in said(question)


@pytest.mark.parametrize(
    ("change", "reply"),
    [
        ("UPDATE expenses_expenses SET state = 'cancelled', cancelled_at = now()", "ya no admite archivos"),
        ("unexpected", "No pude guardarlo"),
        ("no files", "no tiene archivos"),
    ],
)
async def test_a_filing_that_fails_puts_the_mail_back(
    db_pool: Pool, tmp_path: Path, change: str, reply: str, caplog: pytest.LogCaptureFixture
) -> None:
    """R-I10, BZ-035, BZ-036, BZ-046: whatever goes wrong, the admin is told and the mail is listed again."""
    mail = FakeMail()
    chat = _chat(db_pool, tmp_path, mail, FakeFolders())
    await watching(chat)
    await _expense(db_pool)
    asked = await _asked(chat, mail)
    if change == "unexpected":
        mail.fail["attachments"] = [KeyError("boom")]
    elif change == "no files":
        mail.files = dict.fromkeys(mail.files, ())
    else:
        original = mail.attachments

        async def cancelled_meanwhile(message_id: str) -> tuple[MediaFile, ...]:
            await _sql(db_pool, change)
            return await original(message_id)

        mail.attachments = cancelled_meanwhile  # type: ignore[method-assign]  # the expense changes mid-job

    with caplog.at_level("WARNING"):
        done = await chat.press(asked["Es otro documento"])

    assert reply in said(done)
    assert await _state(db_pool) == [("pending", "missing")]
    if change == "unexpected":
        assert "a mail was not filed: KeyError at " in caplog.text  # the place, never the error text (R-9.12)
        assert "boom" not in caplog.text


async def test_the_suggested_expense_with_its_invoice_takes_files_unasked(
    db_pool: Pool, tmp_path: Path
) -> None:
    """R-I11, E-D647: nothing to ask, and the reply says only where the files went."""
    mail = FakeMail()
    chat = _chat(db_pool, tmp_path, mail, FakeFolders())
    await watching(chat)
    await _expense(db_pool)
    await chat.press((await _asked(chat, mail))["Es la factura"])
    sent = mail.add("t1", subject="Guía", sender=VENDOR, attachment_names=("guia.pdf",), verified=True)
    mail.files[sent.id] = (MediaFile(b"%PDF-1.4 y", "application/pdf", "guia.pdf"),)
    await arrive(chat)
    card = await chat.press(buttons(await chat.send("/correo"))["1"])

    done = await chat.press(buttons(card)["A G-2026-11-01"])

    assert "Guardé" in said(done)
    assert "factura" not in said(done)


async def test_back_and_cancel_on_the_way_to_filing_hold_nothing(db_pool: Pool, tmp_path: Path) -> None:
    """R-I10: Volver, Cancelar and typed text leave the mail on the list; a later answer still files it."""
    mail = FakeMail()
    chat = _chat(db_pool, tmp_path, mail, FakeFolders())
    await watching(chat)
    await _expense(db_pool)
    sent = mail.add("t1", subject="Factura", sender=VENDOR, attachment_names=("F002-318.pdf",))
    mail.files[sent.id] = (PDF, XML)
    await arrive(chat)

    card = await chat.press(buttons(await chat.send("/correo"))["1"])
    chosen = await chat.press(buttons(card)["Vincular a un gasto"])
    card = await chat.press(buttons(chosen)["Volver"])
    chosen = await chat.press(buttons(card)["Vincular a un gasto"])
    question = await chat.press(buttons(chosen)["1"])
    card = await chat.press(buttons(question)["Cancelar"])
    await chat.send("hola")
    assert await _state(db_pool) == [("pending", "missing")]

    done = await chat.press(buttons(question)["Es la factura"])

    assert "factura archivada" in said(done)
    opened = await chat.press(buttons(done)["G-2026-11-01"])
    assert "G-2026-11-01" in said(opened)
    assert await _state(db_pool) == [("linked", "filed")]


async def test_an_old_more_button_shows_the_expenses_left_not_none(db_pool: Pool, tmp_path: Path) -> None:
    """R-I10: the page "Más" pointed at emptied meanwhile; the first page is shown, not "no hay gastos"."""
    mail = FakeMail()
    chat = _chat(db_pool, tmp_path, mail, FakeFolders())
    await watching(chat)
    for nn in range(1, 7):
        await _expense(db_pool, nn)
    mail.add("t1", subject="Factura", sender=VENDOR, attachment_names=("a.pdf",))
    await arrive(chat)
    card = await chat.press(buttons(await chat.send("/correo"))["1"])
    first = await chat.press(buttons(card)["Vincular a un gasto"])
    assert "Más" in buttons(first)
    await _sql(
        db_pool,
        "UPDATE expenses_expenses SET state = 'cancelled', cancelled_at = now() WHERE nn = 6",
    )

    stale = await chat.press(buttons(first)["Más"])

    assert "G-2026-11-01" in said(stale)
    assert "Más" not in buttons(stale)


async def test_expenses_that_lack_only_a_proof_do_not_crowd_out_one_awaiting_its_invoice(
    db_pool: Pool, tmp_path: Path
) -> None:
    """R-I10, R-G69: 200 older expenses that expect only a proof leave the one without invoice listed."""
    mail = FakeMail()
    chat = _chat(db_pool, tmp_path, mail, FakeFolders())
    await watching(chat)
    await _expense(db_pool)
    await _sql(
        db_pool,
        "WITH older AS ("
        "INSERT INTO expenses_expenses (number, year, month, nn, folder_name, party_id, category_id, "
        "invoice_state, state, created_by, created_at) "
        "SELECT 'G-2026-10-' || lpad(n::text, 3, '0'), 2026, 10, n, lpad(n::text, 3, '0') || '_Servicios', "
        "e.party_id, e.category_id, 'not_applicable', 'open', 'owner', e.created_at - interval '1 day' "
        "FROM generate_series(1, 200) AS n, expenses_expenses e RETURNING id, created_at) "
        "INSERT INTO expenses_documents (expense_id, kind, expected, created_by, created_at) "
        "SELECT id, 'payment_proof', true, 'owner', created_at FROM older",
    )
    mail.add("t1", subject="Factura", sender=VENDOR, attachment_names=("a.pdf",))
    await arrive(chat)
    card = await chat.press(buttons(await chat.send("/correo"))["1"])

    chosen = await chat.press(buttons(card)["Vincular a un gasto"])

    assert "G-2026-11-01" in said(chosen)
    assert "G-2026-10-" not in said(chosen)


async def test_a_pick_after_gastos_is_turned_off_answers(db_pool: Pool, tmp_path: Path) -> None:
    """R-I10: with Gastos off the old button shows the mail again, without "Vincular", and holds nothing."""
    mail = FakeMail()
    chat = _chat(db_pool, tmp_path, mail, FakeFolders())
    await watching(chat)
    await _expense(db_pool)
    mail.add("t1", subject="Factura", sender=VENDOR, attachment_names=("a.pdf",))
    await arrive(chat)
    card = await chat.press(buttons(await chat.send("/correo"))["1"])
    chosen = await chat.press(buttons(card)["Vincular a un gasto"])
    question = await chat.press(buttons(chosen)["1"])
    without = chat_for(db_pool, tmp_path, "telegram", mail)

    for stale in (
        buttons(card)["Vincular a un gasto"],
        buttons(chosen)["1"],
        buttons(question)["Es la factura"],
        buttons(question)["Es otro documento"],
    ):
        reply = await without.press(stale)

        assert "Factura" in said(reply)
        assert "Vincular a un gasto" not in buttons(reply)
    assert await _state(db_pool) == [("pending", "missing")]


async def test_a_filing_that_fails_leaves_an_ignored_sender_off_the_list(
    db_pool: Pool, tmp_path: Path
) -> None:
    """R-I9, R-I10, BZ-038: ignored while the files were being filed; the reply does not promise the list."""
    mail = FakeMail()
    chat = _chat(db_pool, tmp_path, mail, FakeFolders())
    await watching(chat)
    await _expense(db_pool)
    asked = await _asked(chat, mail)

    async def ignored_meanwhile(_message_id: str) -> tuple[MediaFile, ...]:
        await _sql(
            db_pool,
            "INSERT INTO inbox_ignored (address, added_by, hides_verified)"
            " SELECT sender, decided_by, true FROM inbox_mail",
        )
        raise StorageUnavailable("down")

    mail.attachments = ignored_meanwhile  # type: ignore[method-assign]  # ignored mid-job

    done = await chat.press(asked["Es otro documento"])

    assert "ya no está en la lista" in said(done)
    assert await _state(db_pool) == [("ignored", "missing")]


async def test_a_mail_with_no_files_from_an_ignored_sender_stays_off_the_list(
    db_pool: Pool, tmp_path: Path
) -> None:
    """R-I10, BZ-036: no file to save says so only; an address ignored meanwhile keeps the mail off."""
    mail = FakeMail()
    chat = _chat(db_pool, tmp_path, mail, FakeFolders())
    await watching(chat)
    await _expense(db_pool)
    asked = await _asked(chat, mail)

    async def ignored_without_files(_message_id: str) -> tuple[MediaFile, ...]:
        await _sql(
            db_pool,
            "INSERT INTO inbox_ignored (address, added_by, hides_verified)"
            " SELECT sender, decided_by, true FROM inbox_mail",
        )
        return ()

    mail.attachments = ignored_without_files  # type: ignore[method-assign]  # ignored mid-job

    done = await chat.press(asked["Es otro documento"])

    assert "no tiene archivos" in said(done)
    assert "ya no está en la lista" not in said(done)
    assert await _state(db_pool) == [("ignored", "missing")]


@pytest.mark.parametrize("answer", ["Es la factura", "Es otro documento"])
@pytest.mark.parametrize("change", ["seen", "ignored"])
async def test_an_answer_after_the_mail_left_the_list_files_nothing(
    db_pool: Pool, tmp_path: Path, change: str, answer: str
) -> None:
    """R-I10, R-I12, BZ-042: seen, or its sender ignored, since the question; nothing is held or filed."""
    mail, folders = FakeMail(), FakeFolders()
    chat = _chat(db_pool, tmp_path, mail, folders)
    await watching(chat)
    await _expense(db_pool)
    asked = await _asked(chat, mail)
    saves = len([c for c in folders.calls if c[0] == "put_file"])
    async with db_pool.connection() as conn:
        if change == "seen":
            await conn.execute("UPDATE inbox_mail SET state = 'seen'")
        else:
            await records.ignore(conn, VENDOR, "x", verified=True)

    replies = await chat.press(asked[answer])

    assert "ya no está en la lista" in said(replies)
    assert len([c for c in folders.calls if c[0] == "put_file"]) == saves
    assert await _state(db_pool) == [(change, "missing")]


async def test_an_invoice_answer_after_the_expense_got_its_invoice_keeps_that_invoice(
    db_pool: Pool, tmp_path: Path
) -> None:
    """R-I12: "Es la factura" pressed after another file became the invoice files this one as another."""
    mail = FakeMail()
    chat = _chat(db_pool, tmp_path, mail, FakeFolders())
    await watching(chat)
    await _expense(db_pool)
    asked = await _asked(chat, mail)
    await _sql(
        db_pool,
        "UPDATE expenses_expenses SET invoice_state = 'filed', invoice_doc = 'F9-1', invoice_file_id = 'x'",
    )

    done = await chat.press(asked["Es la factura"])

    assert "factura archivada" not in said(done)
    assert "K-001" not in [reply.rule_id for reply in done]
    assert await _state(db_pool) == [("linked", "filed")]
    async with db_pool.connection() as conn:
        cur = await conn.execute("SELECT count(*) FROM expenses_documents WHERE kind = 'invoice'")
        assert (await cur.fetchone()) == (0,)


@pytest.mark.parametrize(
    "stale",
    [
        "bz_link_{e}-x",
        "bz_link_{e}-",
        "bz_link_{e}-" + "9" * 40,
        "bz_link_{e}-٣",
        "bz_link_{e}-5_9",
        "bz_pick_{e}",
        "bz_pick_{e}-",
        "bz_pick_{e}-0",
        "bz_pick_{e}--1",
        "bz_pick_{e}-" + "9" * 40,
        "bz_pick_{e}-٣",
        "bz_pick_999999-999999",
        "bz_inv_{e}-0",
        "bz_inv_{e}-" + "9" * 40,
        "bz_oth_{e}-999999",
        "bz_oth_{e}",
        "bz_oth_-1--1",
    ],
)
async def test_a_filing_button_with_a_made_up_argument_files_nothing_with_gastos_on(
    db_pool: Pool, tmp_path: Path, stale: str
) -> None:
    """R-I10, R-I12: ids that name no expense answer in words, never K-001, and leave the mail pending."""
    mail, folders = FakeMail(), FakeFolders()
    chat = _chat(db_pool, tmp_path, mail, folders)
    await watching(chat)
    await _expense(db_pool)
    mail.add("t1", subject="Factura", sender=VENDOR, attachment_names=("a.pdf",), verified=True)
    await arrive(chat)
    card = await chat.press(buttons(await chat.send("/correo"))["1"])
    entry = buttons(card)["Vincular a un gasto"].removeprefix("bz_link_")

    replies = await chat.press(stale.format(e=entry))

    assert replies
    assert "K-001" not in [reply.rule_id for reply in replies]
    assert [c for c in folders.calls if c[0] == "put_file"] == []
    assert await _state(db_pool) == [("pending", "missing")]
