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
    said,
    watching,
)
from invoicebot.kernel.files import FileText, MediaFile
from invoicebot.kernel.storage import StorageUnavailable
from invoicebot.kernel.wiring import ModuleDeps
from invoicebot.modules import AVAILABLE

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


async def _expense(pool: Pool) -> int:
    async with pool.connection() as conn:
        party = await add_party(conn, "Servicios Ejemplo")
        row = await (
            await conn.execute(
                "INSERT INTO expenses_expenses (number, year, month, nn, folder_name, party_id, "
                "category_id, invoice_state, state, created_by, created_at) VALUES "
                "('G-2026-11-01', 2026, 11, 1, '01_Servicios', %s, %s, 'missing', 'open', 'owner', %s) "
                "RETURNING id",
                (party, await category_id(conn, "Combustible"), datetime.now(UTC)),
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
    sent = mail.add(thread, subject="Factura", sender=VENDOR, attachment_names=("F002-318.pdf",))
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
    mail.add("t1", subject="Guía", sender=VENDOR, attachment_names=("guia.pdf",))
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
