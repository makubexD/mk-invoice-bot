""" "Adjuntar", "Marcar sin factura" and the expense's file steps (R-G10, R-G11, R-G13, R-G26, D10, D11)."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from dataclasses import dataclass, field, replace
from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest
import pytest_asyncio
from psycopg import AsyncConnection
from psycopg_pool import AsyncConnectionPool

from integration.catalog_chat import (  # noqa: F401  clean_catalog_chat is autouse once imported
    CHANNELS,
    DB_CHATTER,
    OWNER,
    CatalogChat,
    Channel,
    Replies,
    clean_catalog_chat,
)
from integration.catalog_db import COMPANY_RUC, catalog_fake_sunat
from integration.expenses_db import add_party, category_id, change_text, clear_expenses
from integration.expenses_fakes import SETTINGS, FakeFolders, FakeMedia, FakeReader, FakeSheet
from invoicebot.kernel import store
from invoicebot.kernel.files import FileText
from invoicebot.kernel.wiring import ModuleDeps
from invoicebot.modules import AVAILABLE
from invoicebot.modules.expenses import changes, expenses, screens_attach
from invoicebot.modules.expenses.records import Document, Expense, InvoiceFile, NewExpense, NewPayment
from invoicebot.modules.expenses.settings import Account

pytestmark = pytest.mark.asyncio(loop_scope="session")

Pool = AsyncConnectionPool[AsyncConnection[Any]]

FACTORIES = {name: AVAILABLE[name] for name in ("admin", "catalog", "expenses")}
BANK = {"accounts": [{"code": "BA-PEN", "name": "Banco A", "currency": "PEN", "sheet_code": "A S/"}]}
OPENED = datetime(2026, 11, 14, 15, 0, tzinfo=UTC)
FOLDER = "root/2026/11/Compras - Pagos/01_Grifo Sur"
#: The same folder while its invoice is missing (E-D144).
PENDING_FOLDER = f"{FOLDER} -- FACTURA PENDIENTE"
PDF = b"%PDF-1.4 invoice"
SCAN = b"%PDF-1.4 scanned"
XML = b"<invoice/>"
VENDOR_RUC = "20123456786"
WHOLE = b"%PDF-1.4 whole"
OTHER_ISSUER = b"%PDF-1.4 other issuer"
NO_TOTAL = b"%PDF-1.4 no total"
OTHER_BUYER = b"%PDF-1.4 other buyer"
PROOF = b"payment proof"
PHOTO = b"\xff\xd8\xff voucher photo"
PROOF_FOLDER = f"{PENDING_FOLDER}/Comprobantes"
#: What an old button is answered with when no question is open.
OLD_BUTTON = ["GA-001"]
TEXTS = {
    PROOF: FileText("Monto: S/ 1,200.00\nFecha: 14/11/2026\nPara: GRIFO SUR"),
    SCAN: FileText("Factura electrónica F001-77"),
    XML: FileText("", doc="F001-9", total=Decimal("1180.00"), currency="PEN"),
    WHOLE: FileText(
        f"FACTURA ELECTRÓNICA F001-31\nRUC {VENDOR_RUC}\nCliente RUC {COMPANY_RUC}\n"
        "Importe Total: S/ 1,200.00"
    ),
    OTHER_ISSUER: FileText(
        f"FACTURA ELECTRÓNICA F001-32\nRUC 20111111118\nCliente RUC {COMPANY_RUC}\nImporte Total: S/ 1,200.00"
    ),
    OTHER_BUYER: FileText(
        f"FACTURA ELECTRÓNICA F001-34\nRUC {VENDOR_RUC}\nCliente RUC 20111111118\nImporte Total: S/ 1,200.00"
    ),
    NO_TOTAL: FileText(f"FACTURA ELECTRÓNICA F001-33\nRUC {VENDOR_RUC}\nCliente RUC {COMPANY_RUC}"),
}
PAID = NewPayment(
    Decimal("1200.00"),
    "PEN",
    date(2026, 11, 14),
    Account(code="BA-PEN", name="Banco A", currency="PEN", sheet_code="A S/"),
    "jpg",
)


@pytest_asyncio.fixture(autouse=True, loop_scope="session")
async def _no_expenses(db_pool: Pool) -> AsyncIterator[None]:
    """Expenses point at catalog parties, so they go before and after each test."""
    async with db_pool.connection() as conn:
        await clear_expenses(conn)
    yield
    async with db_pool.connection() as conn:
        await clear_expenses(conn)


@dataclass(frozen=True)
class _Fakes:
    folders: FakeFolders = field(default_factory=lambda: FakeFolders("root"))
    sheet: FakeSheet = field(default_factory=FakeSheet)


def _chat(
    pool: Pool, tmp_path: Path, channel: Channel, *, sender: str = OWNER, fakes: _Fakes | None = None
) -> CatalogChat:
    fakes = fakes or _Fakes()
    deps = ModuleDeps(
        sunat=catalog_fake_sunat(),
        company_ruc=COMPANY_RUC,
        folders=fakes.folders,
        sheets=fakes.sheet,
        reader=FakeReader(TEXTS),
        media=FakeMedia(),
        data_dir=tmp_path,
    )
    chat = CatalogChat(pool, tmp_path, channel, factories=FACTORIES, deps=deps, sender=sender)
    chat.erp_modules = {"expenses": SETTINGS, "bank": BANK}
    return chat


async def _expense(
    pool: Pool,
    *,
    creator: str = OWNER,
    paid: bool = False,
    tip: Decimal | None = None,
    ruc: str | None = None,
) -> Expense:
    """Open an expense; with a ``tip`` it is paid, and the tip is part of that payment."""
    payment = replace(PAID, tip=tip) if paid or tip is not None else None
    async with pool.connection() as conn:
        party = await add_party(conn, "Grifo Sur", ruc=ruc)
        category = await category_id(conn, "Combustible")
        new = NewExpense(2026, 11, (), party, "Grifo Sur", category, True, payment)
        return await expenses.open_expense(conn, new, actor=creator, now=OPENED)


async def _stored(pool: Pool, expense: Expense) -> Expense:
    async with pool.connection() as conn:
        found = await expenses.get(conn, expense.id)
    assert found is not None
    return found


async def _choose_kind(chat: CatalogChat, expense: Expense, kind: str) -> Replies:
    await chat.press(f"gas_attach_{expense.id}")
    return await chat.choose(f"gas_kind_{kind}")


async def _pdf(chat: CatalogChat, name: str, data: bytes = PDF) -> Replies:
    return await chat.send_file(name, "application/pdf", data)


def _titles(replies: Replies) -> list[str]:
    return [b.title for b in replies[-1].buttons]


async def _assert_files_nothing(pool: Pool, fakes: _Fakes, expense: Expense) -> None:
    async with pool.connection() as conn:
        stored = await expenses.get(conn, expense.id)
        documents = await expenses.documents(conn, expense.id)
    assert stored is not None
    assert stored.invoice_state == "missing"
    assert not [d for d in documents if d.file_name or d.file_id]
    assert not [call for call, _ in fakes.folders.calls if call == "put_file"]


@pytest.mark.parametrize("channel", CHANNELS)
async def test_an_invoice_named_by_its_file_asks_only_the_total(
    db_pool: Pool, tmp_path: Path, channel: Channel
) -> None:
    """R-G10, R-G11: saved at the expense's level, GA-014, the sheet row rewritten once."""
    expense = await _expense(db_pool)
    fakes = _Fakes()
    chat = _chat(db_pool, tmp_path, channel, fakes=fakes)
    await chat.press(f"gas_pay_{expense.id}")
    await chat.send_file("proof.jpg", "image/jpeg", PROOF)  # its row is now on the sheet
    appended = len(fakes.sheet.writes)

    kinds = await chat.press(f"gas_attach_{expense.id}")
    asked = await chat.choose("gas_kind_invoice")
    total = await _pdf(chat, "F001-123.pdf")
    done = await chat.send("1200")
    card = await chat.press(f"gas_card_{expense.id}")

    assert _titles(kinds) == [
        "Factura",
        "Guía",
        "Cotización",
        "Constancia de pago",
        "Otro documento",
        "Volver",
    ]
    assert [r.rule_id for r in (*asked, *total, *done)] == ["GA-011", "GA-013", "GA-014"]
    assert done[0].text.endswith("(01_Grifo Sur) -- F001-123")
    assert "Factura: F001-123 · S/ 1,200.00" in card[0].text
    assert fakes.folders.files_in(fakes.folders.mkdir(FOLDER))["Factura_F001-123.pdf"] == PDF
    assert (await _stored(db_pool, expense)).invoice_state == "filed"
    assert appended == 1
    rewrites = [str(write) for write in fakes.sheet.writes[appended:]]
    assert len(rewrites) == 1
    assert "(01_Grifo Sur) -- F001-123" in rewrites[0]


async def test_a_pdf_that_reads_whole_is_filed_without_asking_the_total(
    db_pool: Pool, tmp_path: Path
) -> None:
    """R-G13: number, total and currency from the PDF's own text, vendor and company matched (D242)."""
    expense = await _expense(db_pool, ruc=VENDOR_RUC)
    chat = _chat(db_pool, tmp_path, "telegram")
    await _choose_kind(chat, expense, "invoice")

    replies = await _pdf(chat, "factura.pdf", WHOLE)

    assert [r.rule_id for r in replies] == ["GA-014"]
    stored = await _stored(db_pool, expense)
    assert (stored.invoice_state, stored.invoice_doc) == ("filed", "F001-31")
    assert (stored.invoice_total, stored.invoice_currency) == (Decimal("1200.00"), "PEN")


@pytest.mark.parametrize(
    ("data", "ruc"),
    [
        (OTHER_ISSUER, VENDOR_RUC),  # another issuer: reading is a help, not a gate (E-D045)
        (OTHER_BUYER, VENDOR_RUC),  # not billed to the company
        (NO_TOTAL, VENDOR_RUC),  # no total read: it is asked as before
        (WHOLE, None),  # a vendor with no RUC cannot be compared
    ],
)
async def test_a_pdf_that_does_not_read_whole_still_asks_the_total(
    db_pool: Pool, tmp_path: Path, data: bytes, ruc: str | None
) -> None:
    """R-G13, GA-013: anything less than the whole reading keeps the number and asks the total."""
    expense = await _expense(db_pool, ruc=ruc)
    chat = _chat(db_pool, tmp_path, "telegram")
    await _choose_kind(chat, expense, "invoice")

    replies = await _pdf(chat, "factura.pdf", data)

    assert [r.rule_id for r in replies] == ["GA-013"]
    assert (await _stored(db_pool, expense)).invoice_state == "missing"


@pytest.mark.parametrize(
    ("name", "data", "expected"), [("scan.pdf", SCAN, "GA-013"), ("scan.pdf", PDF, "GA-012")]
)
async def test_the_number_comes_from_the_text_or_is_asked(
    db_pool: Pool, tmp_path: Path, name: str, data: bytes, expected: str
) -> None:
    """R-G11: the PDF's text layer gives the number, else GA-012."""
    expense = await _expense(db_pool)
    chat = _chat(db_pool, tmp_path, "telegram")
    await _choose_kind(chat, expense, "invoice")

    replies = await _pdf(chat, name, data)

    assert [r.rule_id for r in replies] == [expected]


async def test_a_typed_number_and_total_file_the_invoice(db_pool: Pool, tmp_path: Path) -> None:
    """R-G11: an answer that reads as neither asks again."""
    expense = await _expense(db_pool)
    chat = _chat(db_pool, tmp_path, "whatsapp")
    await _choose_kind(chat, expense, "invoice")
    await _pdf(chat, "scan.pdf")

    again = await chat.send("no sé")
    total = await chat.send("F001-5")
    still = await chat.send("mucho")
    done = await chat.send("50")

    assert [r.rule_id for r in (*again, *total, *still, *done)] == ["GA-012", "GA-013", "GA-013", "GA-014"]
    stored = await _stored(db_pool, expense)
    assert (stored.invoice_doc, stored.invoice_total, stored.invoice_currency) == (
        "F001-5",
        Decimal("50"),
        "PEN",
    )


@pytest.mark.parametrize("channel", CHANNELS)
async def test_an_xml_then_the_pdf_asks_nothing(db_pool: Pool, tmp_path: Path, channel: Channel) -> None:
    """D11: the XML gives the number and total; the invoice is filed only with its PDF."""
    expense = await _expense(db_pool)
    chat = _chat(db_pool, tmp_path, channel)
    await _choose_kind(chat, expense, "invoice")

    asked = await chat.send_file("factura.xml", "application/xml", XML)
    before = await _stored(db_pool, expense)
    done = await _pdf(chat, "scan.pdf")

    assert [r.rule_id for r in (*asked, *done)] == ["GA-011", "GA-014"]
    assert before.invoice_state == "missing"
    stored = await _stored(db_pool, expense)
    assert (stored.invoice_doc, stored.invoice_total) == ("F001-9", Decimal("1180.00"))


async def test_a_photo_is_no_invoice(db_pool: Pool, tmp_path: Path) -> None:
    """R-G11: the invoice is a PDF."""
    expense = await _expense(db_pool)
    chat = _chat(db_pool, tmp_path, "telegram")
    await _choose_kind(chat, expense, "invoice")

    replies = await chat.send_file("factura.jpg", "image/jpeg", b"photo")

    assert [r.rule_id for r in replies] == ["GA-011"]


@pytest.mark.parametrize("channel", CHANNELS)
async def test_an_unreachable_drive_records_nothing(db_pool: Pool, tmp_path: Path, channel: Channel) -> None:
    """R-G11: K-001, the invoice still missing and the book unchanged."""
    expense = await _expense(db_pool)
    fakes = _Fakes()
    chat = _chat(db_pool, tmp_path, channel, fakes=fakes)
    await _choose_kind(chat, expense, "invoice")
    await _pdf(chat, "F001-123.pdf")
    fakes.folders.fail("put_file")

    replies = await chat.send("1200")

    assert [r.rule_id for r in replies] == ["K-001"]
    assert (await _stored(db_pool, expense)).invoice_state == "missing"
    assert fakes.sheet.writes == []


@pytest.mark.parametrize(
    ("kind", "sent", "folder", "saved"),
    [
        ("guia", "x.pdf", "/Guias", "Guia_01.pdf"),
        ("quote", "x.pdf", "/Cotizaciones", "Cotizacion_01.pdf"),
        ("other", "contrato marco.pdf", None, "contrato marco.pdf"),
    ],
)
async def test_other_documents_are_saved_under_the_bots_name(
    db_pool: Pool, tmp_path: Path, kind: str, sent: str, folder: str | None, saved: str
) -> None:
    """R-G10, R-G13, D10: each kind in its place, named in GA-057; "Otro documento" takes the file's name."""
    expense = await _expense(db_pool)
    fakes = _Fakes()
    chat = _chat(db_pool, tmp_path, "telegram", fakes=fakes)
    await _choose_kind(chat, expense, kind)

    replies = await _pdf(chat, sent)

    assert [r.rule_id for r in replies] == ["GA-057"]
    assert [(b.id, b.title) for b in replies[0].buttons] == [(f"gas_card_{expense.id}", "Volver")]
    place = f"{folder.removeprefix('/')}/{saved}" if folder else saved
    assert replies[0].text.endswith(f"Archivo guardado: {place}")
    assert expense.number in replies[0].text
    async with db_pool.connection() as conn:
        document = next(d for d in await expenses.documents(conn, expense.id) if d.kind == kind)
    assert document.file_name == saved
    if folder is not None:
        assert saved in fakes.folders.files_in(fakes.folders.mkdir(PENDING_FOLDER + folder))
    else:
        assert document.label == "contrato marco"


@pytest.mark.parametrize("channel", CHANNELS)
async def test_adjuntar_aqui_files_the_kept_pdf_without_asking_for_it(
    db_pool: Pool, tmp_path: Path, channel: Channel
) -> None:
    """R-G26: at the card, the sent PDF is kept, GA-010 asked, and the kind files it."""
    expense = await _expense(db_pool)
    chat = _chat(db_pool, tmp_path, channel)
    await chat.press(f"gas_card_{expense.id}")

    question = await _pdf(chat, "F001-123.pdf")
    kinds = await chat.press("k_fq_att")
    total = await chat.choose("gas_kind_invoice")

    assert question[0].rule_id == "K-010"
    assert _titles(question)[0] == "Adjuntar aquí"
    assert [r.rule_id for r in (*kinds, *total)] == ["GA-010", "GA-013"]


async def test_a_second_tap_on_the_kind_asks_the_total_again(db_pool: Pool, tmp_path: Path) -> None:
    """R-C22: the old kind button at the typed total shows that question again and keeps the file."""
    expense = await _expense(db_pool)
    chat = _chat(db_pool, tmp_path, "telegram")
    await chat.press(f"gas_card_{expense.id}")
    await _pdf(chat, "F001-123.pdf")
    await chat.press("k_fq_att")
    kind = chat.button_for("gas_kind_invoice")
    await chat.press(kind)

    again = await chat.press(kind)
    done = await chat.send("118.00")

    assert [r.rule_id for r in (*again, *done)] == ["GA-013", "GA-014"]


async def test_an_old_adjuntar_never_files_on_another_expense(db_pool: Pool, tmp_path: Path) -> None:
    """R-G26: a file sent at one card is not attached from another."""
    first = await _expense(db_pool)
    async with db_pool.connection() as conn:
        category = await category_id(conn, "Combustible")
        party = await add_party(conn, "Otro Grifo")
        new = NewExpense(2026, 11, (), party, "Otro Grifo", category, True, None)
        second = await expenses.open_expense(conn, new, actor=OWNER, now=OPENED)
    chat = _chat(db_pool, tmp_path, "telegram")
    await chat.press(f"gas_card_{first.id}")
    await _pdf(chat, "F001-123.pdf")
    await chat.press(f"gas_card_{second.id}")
    before = await _copies_for_capture(db_pool)

    assert list(await chat.press("k_fq_att")) == []
    await chat.press("k_fq_cap")
    assert await _copies_for_capture(db_pool) == before + 1  # the file was still waiting


async def test_a_database_person_is_asked_to_attach_to_the_expense(db_pool: Pool, tmp_path: Path) -> None:
    """R-G26: K-011 names the record."""
    chat = _chat(db_pool, tmp_path, "telegram", sender=DB_CHATTER)
    expense = await _expense(db_pool, creator=await chat.ready())
    await chat.press(f"gas_card_{expense.id}")

    replies = await _pdf(chat, "F001-123.pdf")

    assert replies.texts_with("K-011") == ["Gastos\n¿Adjunto el archivo a el gasto G-2026-11-01?"]


async def test_the_question_names_the_record_with_the_stored_words(db_pool: Pool, tmp_path: Path) -> None:
    """R-A3: a changed record name is in K-011, and "Adjuntar" still reaches that expense."""
    chat = _chat(db_pool, tmp_path, "telegram", sender=DB_CHATTER)
    expense = await _expense(db_pool, creator=await chat.ready())
    await change_text(chat, "GA-522", "la compra {number}")
    await chat.press(f"gas_card_{expense.id}")

    replies = await _pdf(chat, "F001-123.pdf")

    assert replies.texts_with("K-011") == ["Gastos\n¿Adjunto el archivo a la compra G-2026-11-01?"]
    assert list(await chat.press("k_fq_att")) != []


async def _copies_for_capture(pool: Pool, person: str = OWNER) -> int:
    async with pool.connection() as conn:
        cur = await conn.execute(
            "SELECT count(*) FROM messages WHERE profile_id = %s AND external_id LIKE '%%#k'", (person,)
        )
        row = await cur.fetchone()
    assert row is not None
    return int(row[0])


@pytest.mark.parametrize("channel", CHANNELS)
async def test_a_photo_at_the_home_can_go_to_capture(db_pool: Pool, tmp_path: Path, channel: Channel) -> None:
    """R-G26: no expense to join, so only "Es una factura" and "Descartar"."""
    chat = _chat(db_pool, tmp_path, channel)
    await chat.send("/gastos")
    before = await _copies_for_capture(db_pool)

    question = await chat.send_file("foto.jpg", "image/jpeg", b"photo")
    await chat.press("k_fq_cap")

    assert _titles(question) == ["Es una factura", "Descartar"]
    assert await _copies_for_capture(db_pool) == before + 1


@pytest.mark.parametrize("channel", CHANNELS)
async def test_marking_no_invoice_rewrites_the_row_and_leaves_pending(
    db_pool: Pool, tmp_path: Path, channel: Channel
) -> None:
    """R-G13: GA-024, ``-- SIN FACTURA``, and nothing left missing."""
    expense = await _expense(db_pool, paid=True)
    chat = _chat(db_pool, tmp_path, channel)

    done = await chat.press(f"gas_noinv_{expense.id}")
    pending = await chat.press("gas_pending")
    again = await chat.press(f"gas_noinv_{expense.id}")

    assert done[0].rule_id == "GA-024"
    assert done[0].text.endswith("(01_Grifo Sur) -- SIN FACTURA")
    assert [r.rule_id for r in (*pending, *again)] == ["GA-035", "GA-009"]
    async with db_pool.connection() as conn:
        assert [row.concept for row in await expenses.book_rows(conn, expense.id)] == [
            "(01_Grifo Sur) -- SIN FACTURA"
        ]


async def _row_concepts(pool: Pool, expense: Expense) -> list[str]:
    async with pool.connection() as conn:
        return [row.concept for row in await expenses.book_rows(conn, expense.id)]


@pytest.mark.parametrize("channel", CHANNELS)
async def test_an_invoice_filed_on_a_tipped_expense_keeps_the_tip_mark(
    db_pool: Pool, tmp_path: Path, channel: Channel
) -> None:
    """R-G59: GA-014 shows the concept ending with the tip mark, and so does the book row."""
    expense = await _expense(db_pool, tip=Decimal("3.00"))
    chat = _chat(db_pool, tmp_path, channel)
    await _choose_kind(chat, expense, "invoice")
    await _pdf(chat, "F001-123.pdf")

    done = await chat.send("1197")

    assert done[0].rule_id == "GA-014"
    assert done[0].text.endswith("(01_Grifo Sur) -- F001-123 [+3 DE PROPINA]")
    assert await _row_concepts(db_pool, expense) == ["(01_Grifo Sur) -- F001-123 [+3 DE PROPINA]"]


@pytest.mark.parametrize("channel", CHANNELS)
async def test_no_invoice_on_a_tipped_expense_keeps_the_tip_mark(
    db_pool: Pool, tmp_path: Path, channel: Channel
) -> None:
    """R-G59: GA-024 shows ``SIN FACTURA`` followed by the tip mark, and so does the book row."""
    expense = await _expense(db_pool, tip=Decimal("3.00"))
    chat = _chat(db_pool, tmp_path, channel)

    done = await chat.press(f"gas_noinv_{expense.id}")

    assert done[0].rule_id == "GA-024"
    assert done[0].text.endswith("(01_Grifo Sur) -- SIN FACTURA [+3 DE PROPINA]")
    assert await _row_concepts(db_pool, expense) == ["(01_Grifo Sur) -- SIN FACTURA [+3 DE PROPINA]"]


async def test_no_invoice_losing_to_a_filed_invoice_shows_the_card(
    db_pool: Pool, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """R-G14: when the invoice check is stale, "Sin factura" shows the current card, not K-001."""
    expense = await _expense(db_pool, paid=True)
    fakes = _Fakes()
    chat = _chat(db_pool, tmp_path, "telegram", fakes=fakes)
    invoice = InvoiceFile("factura", "F001-7", Decimal("1200.00"), "PEN", "inv-7", "Factura_F001-7.pdf")
    async with db_pool.connection() as conn:
        await changes.file_invoice(conn, expense.id, invoice, actor=OWNER, now=OPENED)

    real_allowed = screens_attach.allowed_expense

    async def stale_allowed(ctx: Any, expense_id: int | None, action: Any) -> Expense | None:
        found = await real_allowed(ctx, expense_id, action)
        return None if found is None else replace(found, invoice_state="missing")

    monkeypatch.setattr(screens_attach, "allowed_expense", stale_allowed)
    replies = await chat.press(f"gas_noinv_{expense.id}")

    assert [r.rule_id for r in replies] == ["GA-009"]
    assert fakes.sheet.writes == []
    assert (await _stored(db_pool, expense)).invoice_state == "filed"


async def test_a_second_other_document_of_the_same_name_is_saved_too(db_pool: Pool, tmp_path: Path) -> None:
    """R-G10, R-G13: two files of one name are both kept; GA-057 gives each the name it was saved under."""
    expense = await _expense(db_pool)
    fakes = _Fakes()
    chat = _chat(db_pool, tmp_path, "telegram", fakes=fakes)

    told = []
    for data in (b"%PDF-1 first", b"%PDF-1 second"):
        await _choose_kind(chat, expense, "other")
        told.append((await _pdf(chat, "scan.pdf", data))[0].text)

    assert [text.rsplit(": ", 1)[-1] for text in told] == ["scan.pdf", "scan_02.pdf"]
    saved = fakes.folders.files_in(fakes.folders.mkdir(PENDING_FOLDER))
    assert (saved["scan.pdf"], saved["scan_02.pdf"]) == (b"%PDF-1 first", b"%PDF-1 second")


async def test_a_payment_proof_waits_for_another_one_being_named(db_pool: Pool) -> None:
    """R-G10: the expense is locked before its proofs are counted."""
    expense = await _expense(db_pool)

    async def pay() -> None:
        async with db_pool.connection() as conn:
            await expenses.record_payment(conn, expense, PAID, actor=OWNER, now=OPENED)

    async with db_pool.connection() as conn:
        await expenses.record_payment(conn, expense, PAID, actor=OWNER, now=OPENED)
        other = asyncio.create_task(pay())
        done, _ = await asyncio.wait({other}, timeout=1)
        assert not done
    await other

    async with db_pool.connection() as conn:
        names = [d.file_name for d in await expenses.documents(conn, expense.id) if d.file_name]
    assert len(names) == len(set(names)) == 2


async def test_a_second_pdf_is_not_filed_under_the_first_ones_number(db_pool: Pool, tmp_path: Path) -> None:
    """R-G11, R-G26: a replacement file's own number is read; nothing of the replaced one stays."""
    expense = await _expense(db_pool)
    chat = _chat(db_pool, tmp_path, "telegram")
    await _choose_kind(chat, expense, "invoice")
    await _pdf(chat, "F001-123.pdf")

    await _pdf(chat, "F001-456.pdf", b"%PDF-1.4 the corrected invoice")
    await chat.press("k_fq_att")
    done = await chat.send("1200")

    assert [r.rule_id for r in done] == ["GA-014"]
    assert (await _stored(db_pool, expense)).invoice_doc == "F001-456"


async def test_a_kept_file_refused_at_filing_leaves_nothing_of_it(db_pool: Pool, tmp_path: Path) -> None:
    """R-G11: the next file is read on its own, not filed under the refused one's number and total."""
    expense = await _expense(db_pool)
    chat = _chat(db_pool, tmp_path, "telegram")
    await _choose_kind(chat, expense, "invoice")
    await _pdf(chat, "F001-123.pdf")
    media = chat._deps.media  # type: ignore[union-attr]  # _chat passes a FakeMedia
    media.fail(refused=True)  # type: ignore[union-attr]

    refused = await chat.send("1200")
    asked = await _pdf(chat, "F001-456.pdf")
    done = await chat.send("500")

    assert [r.rule_id for r in (*refused, *asked, *done)] == ["GA-011", "GA-013", "GA-014"]
    stored = await _stored(db_pool, expense)
    assert (stored.invoice_doc, stored.invoice_total) == ("F001-456", Decimal("500"))


async def _same_vendor_expense(pool: Pool, first: Expense) -> Expense:
    async with pool.connection() as conn:
        category = await category_id(conn, "Combustible")
        new = NewExpense(2026, 11, (), first.party_id, "Grifo Sur", category, True, None)
        return await expenses.open_expense(conn, new, actor=OWNER, now=OPENED)


async def test_a_number_on_another_expense_of_the_vendor_is_asked_again(
    db_pool: Pool, tmp_path: Path
) -> None:
    """R-G40: the typed number of an invoice already on another expense of that vendor is not filed twice."""
    first = await _expense(db_pool)
    chat = _chat(db_pool, tmp_path, "whatsapp")
    await _choose_kind(chat, first, "invoice")
    await _pdf(chat, "scan.pdf")
    await chat.send("F001-5")
    await chat.send("50")
    second = await _same_vendor_expense(db_pool, first)
    await _choose_kind(chat, second, "invoice")
    await _pdf(chat, "scan.pdf")

    await chat.send("F001-5")
    asked = await chat.send("50")

    assert [r.rule_id for r in asked] == ["GA-055", "GA-012"]
    assert (await _stored(db_pool, second)).invoice_state == "missing"


async def _invoice_rows(pool: Pool, expense: Expense) -> int:
    async with pool.connection() as conn:
        cur = await conn.execute(
            "SELECT count(*) FROM expenses_documents WHERE expense_id = %s AND kind = 'invoice'",
            (expense.id,),
        )
        row = await cur.fetchone()
    assert row is not None
    return int(row[0])


async def test_an_invoice_filed_meanwhile_is_not_filed_a_second_time(db_pool: Pool, tmp_path: Path) -> None:
    """R-G40: an invoice filed while the total was being typed is not filed a second time."""
    expense = await _expense(db_pool)
    chat = _chat(db_pool, tmp_path, "whatsapp")
    await _choose_kind(chat, expense, "invoice")
    await _pdf(chat, "F001-9.pdf")
    before = await _invoice_rows(db_pool, expense)
    async with db_pool.connection() as conn:
        await conn.execute(
            "UPDATE expenses_expenses SET invoice_state = 'filed', invoice_kind = 'factura',"
            " invoice_doc = 'F001-9', invoice_file_id = 'x' WHERE id = %s",
            (expense.id,),
        )

    done = await chat.send("118.00")

    assert [r.rule_id for r in done] == ["GA-009"]
    assert await _invoice_rows(db_pool, expense) == before


async def test_a_file_announced_as_a_pdf_that_is_not_one_is_refused(db_pool: Pool, tmp_path: Path) -> None:
    """R-G2: the file is filed by what it is; an HTML page announced as a PDF is not kept."""
    expense = await _expense(db_pool)
    chat = _chat(db_pool, tmp_path, "telegram")
    await _choose_kind(chat, expense, "invoice")

    refused = await _pdf(chat, "F001-123.pdf", b"<html>pay to www.example.com</html>")

    assert [r.rule_id for r in refused] == ["GA-011"]
    async with db_pool.connection() as conn:
        assert not [d for d in await expenses.documents(conn, expense.id) if d.file_name]


@pytest.mark.parametrize("channel", CHANNELS)
async def test_volver_on_ga011_of_attach_shows_the_card_and_files_nothing(
    db_pool: Pool, tmp_path: Path, channel: Channel
) -> None:
    """R-K46: GA-011 of "Adjuntar" has "Volver" that shows the card and files nothing."""
    expense = await _expense(db_pool)
    fakes = _Fakes()
    chat = _chat(db_pool, tmp_path, channel, fakes=fakes)
    await _choose_kind(chat, expense, "invoice")

    asked = await chat.send_file("factura.jpg", "image/jpeg", b"photo")
    back = next(b for b in asked[-1].buttons if b.title == "Volver")
    card = await chat.press(back.id)

    assert [r.rule_id for r in asked] == ["GA-011"]
    assert back.id == f"gas_card_{expense.id}"
    assert [r.rule_id for r in card] == ["GA-009"]
    assert expense.number in card[0].text
    await _assert_files_nothing(db_pool, fakes, expense)


@pytest.mark.parametrize("channel", CHANNELS)
async def test_volver_on_ga012_shows_the_card_and_files_nothing(
    db_pool: Pool, tmp_path: Path, channel: Channel
) -> None:
    """R-K46: GA-012 has "Volver" that shows the card and files nothing."""
    expense = await _expense(db_pool)
    fakes = _Fakes()
    chat = _chat(db_pool, tmp_path, channel, fakes=fakes)
    await _choose_kind(chat, expense, "invoice")

    asked = await _pdf(chat, "scan.pdf")
    back = next(b for b in asked[-1].buttons if b.title == "Volver")
    card = await chat.press(back.id)

    assert [r.rule_id for r in asked] == ["GA-012"]
    assert back.id == f"gas_card_{expense.id}"
    assert [r.rule_id for r in card] == ["GA-009"]
    assert expense.number in card[0].text
    await _assert_files_nothing(db_pool, fakes, expense)


@pytest.mark.parametrize("channel", CHANNELS)
async def test_volver_on_ga013_of_attach_shows_the_card_and_files_nothing(
    db_pool: Pool, tmp_path: Path, channel: Channel
) -> None:
    """R-K46: GA-013 of "Adjuntar" has "Volver" that shows the card and files nothing."""
    expense = await _expense(db_pool)
    fakes = _Fakes()
    chat = _chat(db_pool, tmp_path, channel, fakes=fakes)
    await _choose_kind(chat, expense, "invoice")

    asked = await _pdf(chat, "F001-123.pdf")
    back = next(b for b in asked[-1].buttons if b.title == "Volver")
    card = await chat.press(back.id)

    assert [r.rule_id for r in asked] == ["GA-013"]
    assert back.id == f"gas_card_{expense.id}"
    assert [r.rule_id for r in card] == ["GA-009"]
    assert expense.number in card[0].text
    await _assert_files_nothing(db_pool, fakes, expense)


@pytest.mark.parametrize("channel", CHANNELS)
async def test_volver_on_both_ga013_of_an_invoice_pick_shows_the_card(
    db_pool: Pool, tmp_path: Path, channel: Channel
) -> None:
    """R-K46: both GA-013 of a GA-020 pick have "Volver" that shows the card and files nothing."""
    expense = await _expense(db_pool)
    fakes = _Fakes()
    chat = _chat(db_pool, tmp_path, channel, fakes=fakes)

    first = await chat.press(f"gas_invt_{expense.id}_F001-5")
    first_back = next(b for b in first[-1].buttons if b.title == "Volver")
    first_card = await chat.press(first_back.id)
    await chat.press(f"gas_invt_{expense.id}_F001-5")
    retry = await chat.send("no sé")
    retry_back = next(b for b in retry[-1].buttons if b.title == "Volver")
    retry_card = await chat.press(retry_back.id)

    assert [r.rule_id for r in first] == ["GA-013"]
    assert [r.rule_id for r in first_card] == ["GA-009"]
    assert [r.rule_id for r in retry] == ["GA-013"]
    assert [r.rule_id for r in retry_card] == ["GA-009"]
    assert first_back.id == retry_back.id == f"gas_card_{expense.id}"
    assert expense.number in first_card[0].text
    assert expense.number in retry_card[0].text
    await _assert_files_nothing(db_pool, fakes, expense)


# --- The button that asks for a captured payment's proof (R-G69) ---


async def _expecting_proof(pool: Pool) -> Expense:
    """Open an expense that expects its payment proof, as one opened from a capture does."""
    expense = await _expense(pool)
    async with pool.connection() as conn:
        await changes.expect_document(conn, expense.id, "payment_proof", None, actor=OWNER, now=OPENED)
    return expense


async def test_a_saved_file_that_completes_the_expense_says_so_in_the_same_message(
    db_pool: Pool, tmp_path: Path
) -> None:
    """R-G13, E-D872: GA-057 carries GA-711 when nothing is left; one message, one button back."""
    expense = await _expense(db_pool, paid=True)
    filed = InvoiceFile("factura", "F001-7", Decimal("1200.00"), "PEN", "inv-7", "Factura_F001-7.pdf")
    async with db_pool.connection() as conn:
        await changes.file_invoice(conn, expense.id, filed, actor=OWNER, now=OPENED)
        await changes.expect_document(conn, expense.id, "guia", None, actor=OWNER, now=OPENED)
    chat = _chat(db_pool, tmp_path, "telegram", fakes=_Fakes())
    await _choose_kind(chat, expense, "guia")

    replies = await _pdf(chat, "guia.pdf")

    assert [r.rule_id for r in replies] == ["GA-057"]
    assert replies[0].text.endswith("Completo: ya no falta nada.")
    assert [b.id for b in replies[0].buttons] == [f"gas_card_{expense.id}"]


async def test_a_saved_file_on_an_expense_still_missing_its_invoice_has_no_complete_line(
    db_pool: Pool, tmp_path: Path
) -> None:
    """R-G13, E-D872: the path and the way back to the card, nothing about being complete."""
    expense = await _expense(db_pool, paid=True)
    chat = _chat(db_pool, tmp_path, "telegram", fakes=_Fakes())
    await _choose_kind(chat, expense, "guia")

    replies = await _pdf(chat, "guia.pdf")

    assert [r.rule_id for r in replies] == ["GA-057"]
    assert "Completo" not in replies[0].text
    assert [b.id for b in replies[0].buttons] == [f"gas_card_{expense.id}"]


async def _proofs(pool: Pool, expense: Expense) -> list[Document]:
    async with pool.connection() as conn:
        return [d for d in await expenses.documents(conn, expense.id) if d.kind == "payment_proof"]


async def _missing(pool: Pool, expense: Expense) -> tuple[str, ...]:
    async with pool.connection() as conn:
        return await changes.missing(conn, expense.id)


async def _open_step(pool: Pool, chat: CatalogChat) -> str | None:
    """Return the step the chat's sender has open, if any."""
    async with pool.connection() as conn:
        focus = await store.get_focus(conn, await chat.ready())
    return None if focus is None else focus.step


def _saved_proofs(fakes: _Fakes) -> dict[str, bytes]:
    return fakes.folders.files_in(fakes.folders.mkdir(PROOF_FOLDER))


@pytest.mark.parametrize("channel", CHANNELS)
async def test_the_proof_button_asks_for_the_file_and_files_it_as_the_expected_proof(
    db_pool: Pool, tmp_path: Path, channel: Channel
) -> None:
    """R-G69, R-G13: the tap answers GA-011; the photo sent then fills the proof, GA-057 says where."""
    expense = await _expecting_proof(db_pool)
    fakes = _Fakes()
    chat = _chat(db_pool, tmp_path, channel, fakes=fakes)

    asked = await chat.press(f"gas_capproof_{expense.id}")
    step = await _open_step(db_pool, chat)
    card = await chat.send_file("voucher.jpg", "image/jpeg", PHOTO)

    assert [r.rule_id for r in asked] == ["GA-011"]
    assert step == screens_attach.ATTACH_STEP
    assert [r.rule_id for r in card] == ["GA-057"]
    assert card[0].text.endswith("Archivo guardado: Comprobantes/Pago_01.jpg")
    assert expense.number in card[0].text
    assert [b.id for b in card[0].buttons] == [f"gas_card_{expense.id}"]
    assert _saved_proofs(fakes) == {"Pago_01.jpg": PHOTO}
    (proof,) = await _proofs(db_pool, expense)
    assert proof.file_name == "Pago_01.jpg"
    assert proof.file_id is not None
    assert await _missing(db_pool, expense) == ("factura",)


async def test_a_second_tap_on_the_proof_button_is_an_old_button(db_pool: Pool, tmp_path: Path) -> None:
    """R-G69, R-C22: once the proof is filed the button is an old one, and nothing more is filed."""
    expense = await _expecting_proof(db_pool)
    fakes = _Fakes()
    chat = _chat(db_pool, tmp_path, "telegram", fakes=fakes)
    await chat.press(f"gas_capproof_{expense.id}")
    await chat.send_file("voucher.jpg", "image/jpeg", PHOTO)

    again = await chat.press(f"gas_capproof_{expense.id}")

    assert [r.rule_id for r in again] == OLD_BUTTON
    assert await _open_step(db_pool, chat) != screens_attach.ATTACH_STEP
    assert list(_saved_proofs(fakes)) == ["Pago_01.jpg"]
    assert len(await _proofs(db_pool, expense)) == 1


async def test_the_proof_button_after_ya_no_falta_is_an_old_button(db_pool: Pool, tmp_path: Path) -> None:
    """R-G69, R-G13: a proof dropped with "Ya no falta" is not asked for by its button."""
    expense = await _expecting_proof(db_pool)
    (waiting,) = await _proofs(db_pool, expense)
    chat = _chat(db_pool, tmp_path, "telegram")
    await chat.press(f"gas_unexpect_{expense.id}")
    await chat.choose(f"gas_undo_{waiting.id}")

    replies = await chat.press(f"gas_capproof_{expense.id}")

    assert [r.rule_id for r in replies] == OLD_BUTTON
    assert await _open_step(db_pool, chat) != screens_attach.ATTACH_STEP
    assert await _proofs(db_pool, expense) == []


async def test_the_proof_button_of_another_persons_expense_opens_no_step(
    db_pool: Pool, tmp_path: Path
) -> None:
    """R-G69, R-G23: a person who may not change the expense is told it was not found; no step opens."""
    expense = await _expecting_proof(db_pool)
    chat = _chat(db_pool, tmp_path, "telegram", sender=DB_CHATTER)

    replies = await chat.press(f"gas_capproof_{expense.id}")

    assert [r.rule_id for r in replies] == ["GA-017"]
    assert await _open_step(db_pool, chat) != screens_attach.ATTACH_STEP
    assert await _missing(db_pool, expense) == ("factura", "constancia de pago")


async def test_the_proof_button_of_a_cancelled_expense_opens_no_step(db_pool: Pool, tmp_path: Path) -> None:
    """R-G69, R-G12: a cancelled expense takes no file; the tap shows its card and asks for nothing."""
    expense = await _expecting_proof(db_pool)
    async with db_pool.connection() as conn:
        await changes.cancel(conn, expense.id, actor=OWNER, now=OPENED)
    chat = _chat(db_pool, tmp_path, "telegram")

    replies = await chat.press(f"gas_capproof_{expense.id}")

    assert "GA-011" not in [r.rule_id for r in replies]
    assert expense.number in replies[0].text
    assert await _open_step(db_pool, chat) != screens_attach.ATTACH_STEP
    assert [proof.file_id for proof in await _proofs(db_pool, expense)] == [None]


async def test_a_proof_button_that_names_no_expense_opens_no_step(db_pool: Pool, tmp_path: Path) -> None:
    """R-G69: a button id with no expense behind it is answered GA-017."""
    expense = await _expecting_proof(db_pool)
    chat = _chat(db_pool, tmp_path, "telegram")

    replies = await chat.press(f"gas_capproof_{expense.id + 1}")

    assert [r.rule_id for r in replies] == ["GA-017"]
    assert await _open_step(db_pool, chat) != screens_attach.ATTACH_STEP


@pytest.mark.parametrize("channel", CHANNELS)
async def test_volver_on_ga011_of_the_proof_button_shows_the_card_and_keeps_the_proof_expected(
    db_pool: Pool, tmp_path: Path, channel: Channel
) -> None:
    """R-G69, R-K46: "Volver" at GA-011 shows the card; the proof is still expected and nothing is filed."""
    expense = await _expecting_proof(db_pool)
    fakes = _Fakes()
    chat = _chat(db_pool, tmp_path, channel, fakes=fakes)

    asked = await chat.press(f"gas_capproof_{expense.id}")
    back = next(b for b in asked[-1].buttons if b.title == "Volver")
    card = await chat.press(back.id)

    assert back.id == f"gas_card_{expense.id}"
    assert [r.rule_id for r in card] == ["GA-009"]
    assert expense.number in card[0].text
    assert await _missing(db_pool, expense) == ("factura", "constancia de pago")
    await _assert_files_nothing(db_pool, fakes, expense)


async def _adopt_row(chat: CatalogChat, pool: Pool, amount: str) -> int:
    """Insert a pending owner row of Grifo Sur, adopt it through the chat and return its expense id."""
    async with pool.connection() as conn:
        party = await add_party(conn, "Grifo Sur")
        category = await category_id(conn, "Combustible")
        new = NewExpense(2026, 10, (), party, "Grifo Sur", category, True, None)
        await expenses.open_expense(conn, new, actor=OWNER, now=OPENED)  # gives the vendor a last category
        cur = await conn.execute(
            "INSERT INTO expenses_book_rows (origin, idem_key, sheet_code, row_date, date_text, concept, "
            "out_pen, state, kind, sheet_row) VALUES ('owner', %s, 'A S/', %s, 'x', "
            "'(01_Grifo Sur) -- FACTURA PENDIENTE', %s, 'present', 'expense', 12) RETURNING id",
            (uuid4().hex, date(2026, 11, 14), Decimal(amount)),
        )
        [(row_id,)] = await cur.fetchall()
    await chat.send("/gastos")
    await chat.press(f"gas_handpick_{row_id}")
    async with pool.connection() as conn:
        cur = await conn.execute("SELECT id FROM expenses_expenses WHERE adopted")
        [(expense_id,)] = await cur.fetchall()
    return int(expense_id)


@pytest.mark.parametrize("channel", CHANNELS)
@pytest.mark.parametrize(
    ("row", "total", "state"),
    [("118.00", "118", "filed"), ("118.00", "100", "missing"), ("140.00", "118", "missing")],
)
async def test_an_adopted_row_takes_only_an_invoice_that_fits(
    db_pool: Pool, tmp_path: Path, channel: Channel, row: str, total: str, state: str
) -> None:
    """R-G73: the total must equal the row, or sit within the tip limit; else GA-671 files nothing."""
    chat = _chat(db_pool, tmp_path, channel)
    expense_id = await _adopt_row(chat, db_pool, row)

    await _pdf(chat, "scan.pdf", SCAN)
    replies = await chat.send(total)

    async with db_pool.connection() as conn:
        stored = await expenses.get(conn, expense_id)
    assert stored is not None
    assert stored.invoice_state == state
    if state == "missing":
        assert [r.rule_id for r in replies][:1] == ["GA-671"]
        assert replies[-1].rule_id == "GA-011"
    else:
        assert replies[0].rule_id == "GA-014"


@pytest.mark.parametrize("channel", CHANNELS)
async def test_a_row_above_the_total_files_and_offers_the_tip(
    db_pool: Pool, tmp_path: Path, channel: Channel
) -> None:
    """R-G73, R-G66: a row of 120.00 against an invoice of 118.00 files and sends GA-643 once."""
    chat = _chat(db_pool, tmp_path, channel)
    await _adopt_row(chat, db_pool, "120.00")

    await _pdf(chat, "scan.pdf", SCAN)
    replies = await chat.send("118")

    assert replies[0].rule_id == "GA-014"
    assert len(replies.texts_with("GA-643")) == 1


async def _give_vendor_its_ruc(pool: Pool) -> None:
    async with pool.connection() as conn:
        await conn.execute(
            "UPDATE catalog_parties SET ruc = %s WHERE short_name = 'Grifo Sur'", (VENDOR_RUC,)
        )


@pytest.mark.parametrize(("row", "state"), [("1200.00", "filed"), ("140.00", "missing")])
async def test_a_total_read_from_the_pdf_is_checked_against_the_adopted_row(
    db_pool: Pool, tmp_path: Path, row: str, state: str
) -> None:
    """R-G13, R-G73: a total the PDF gives meets the same row fit as a typed one; GA-671 files nothing."""
    chat = _chat(db_pool, tmp_path, "telegram")
    expense_id = await _adopt_row(chat, db_pool, row)
    await _give_vendor_its_ruc(db_pool)

    replies = await _pdf(chat, "factura.pdf", WHOLE)

    async with db_pool.connection() as conn:
        stored = await expenses.get(conn, expense_id)
    assert stored is not None
    assert stored.invoice_state == state
    assert replies[0].rule_id == ("GA-014" if state == "filed" else "GA-671")


async def test_a_pdf_whose_number_is_on_another_expense_asks_as_before(db_pool: Pool, tmp_path: Path) -> None:
    """R-G13, R-G40: a number already filed for the vendor is asked again (GA-055)."""
    first = await _expense(db_pool, ruc=VENDOR_RUC)
    chat = _chat(db_pool, tmp_path, "telegram")
    await _choose_kind(chat, first, "invoice")
    await _pdf(chat, "factura.pdf", WHOLE)
    second = await _same_vendor_expense(db_pool, first)
    await _choose_kind(chat, second, "invoice")

    asked = await _pdf(chat, "factura.pdf", WHOLE)
    refused = await chat.send("1200")

    assert [r.rule_id for r in asked] == ["GA-013"]
    assert "GA-055" in [r.rule_id for r in refused]
    assert (await _stored(db_pool, second)).invoice_state == "missing"


async def _complete_expense(pool: Pool, *, creator: str = OWNER) -> Expense:
    """A paid expense whose filed invoice is the amount paid: its card says GA-711."""
    expense = await _expense(pool, creator=creator, paid=True)
    filed = InvoiceFile("factura", "F001-9", Decimal("1200.00"), "PEN", "file-1", "Factura_F001-9.pdf")
    async with pool.connection() as conn:
        await changes.file_invoice(conn, expense.id, filed, actor=creator, now=OPENED)
    return expense


async def _focus_of(pool: Pool, person: str) -> store.Focus | None:
    async with pool.connection() as conn:
        return await store.get_focus(conn, person)


@pytest.mark.parametrize("channel", CHANNELS)
@pytest.mark.parametrize(
    ("name", "mime", "data"),
    [("foto.jpg", "image/jpeg", b"photo"), ("F001-1.pdf", "application/pdf", PDF)],
)
async def test_a_file_on_a_complete_card_goes_to_capture_unasked(
    db_pool: Pool, tmp_path: Path, channel: Channel, name: str, mime: str, data: bytes
) -> None:
    """R-G26: a capture person's file on the card of a complete expense is asked nothing, capture takes it."""
    chat = _chat(db_pool, tmp_path, channel)
    expense = await _complete_expense(db_pool)
    shown = await chat.press(f"gas_card_{expense.id}")
    assert "Completo: ya no falta nada." in shown[0].text
    before = await _copies_for_capture(db_pool)

    replies = await chat.send_file(name, mime, data)

    assert replies.texts_with("K-010") == []
    assert await _copies_for_capture(db_pool) == before + 1
    assert await _focus_of(db_pool, OWNER) is None  # the focus ended, so the next message is capture's


@pytest.mark.parametrize("channel", CHANNELS)
async def test_a_file_on_a_card_that_lacks_something_is_still_asked(
    db_pool: Pool, tmp_path: Path, channel: Channel
) -> None:
    """R-G26: with something lacking "Adjuntar aquí" is a real choice, so K-010 keeps both buttons."""
    chat = _chat(db_pool, tmp_path, channel)
    expense = await _expense(db_pool, paid=True)
    await chat.press(f"gas_card_{expense.id}")
    before = await _copies_for_capture(db_pool)

    replies = await chat.send_file("foto.jpg", "image/jpeg", b"photo")

    assert _titles(replies) == ["Adjuntar aquí", "Es una factura"]
    assert await _copies_for_capture(db_pool) == before


async def test_a_database_person_on_a_complete_card_is_asked_as_before(db_pool: Pool, tmp_path: Path) -> None:
    """R-G26, R-K21: capture is never a database person's, so K-011 stays and capture is not called."""
    chat = _chat(db_pool, tmp_path, "telegram", sender=DB_CHATTER)
    person = await chat.ready()
    expense = await _complete_expense(db_pool, creator=person)
    await chat.press(f"gas_card_{expense.id}")
    before = await _copies_for_capture(db_pool, person)

    replies = await chat.send_file("foto.jpg", "image/jpeg", b"photo")

    assert replies.texts_with("K-011") != []
    assert await _copies_for_capture(db_pool, person) == before
    assert await _focus_of(db_pool, person) is not None
