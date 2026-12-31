"""R-G20, R-G57: the read-only lookup of capture's delivered invoices."""

from collections.abc import AsyncIterator
from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest
import pytest_asyncio
from psycopg import AsyncConnection
from psycopg.types.json import Jsonb
from psycopg_pool import AsyncConnectionPool

from invoicebot.channels.base import Document
from invoicebot.extract.fields import Field, Reading
from invoicebot.kernel import capture_lookup
from invoicebot.kernel.capture_lookup import (
    CapturedInvoice,
    CaptureState,
    CompanyQuery,
    CompanyReceipt,
    company_receipts,
    delivered,
    existing,
    held,
    state_of,
)
from invoicebot.pipeline.chat_docs import keep_documents, kept_documents
from invoicebot.states import DELIVERING, DONE, MANUAL_REQUIRED
from invoicebot.store.invoices import create_invoice, save_reading, set_state

pytestmark = pytest.mark.asyncio(loop_scope="session")

_PROFILE = "capture-lookup-test"
_RUC = "20999999991"
_OTHER_RUC = "20999999992"
_SINCE = date(2026, 3, 1)
_COMPANY = "20999999993"
_ISSUER = "20999999994"
_NAMED_ISSUER = "20999999995"
#: Every receipt is created now, so after this; the one test of an older receipt moves its ``created_at``.
_RECEIVED_SINCE = datetime(2026, 1, 1, tzinfo=UTC)
_PDF = b"%PDF-1.4"

type Db = AsyncConnectionPool[AsyncConnection[Any]]


@pytest_asyncio.fixture(autouse=True, loop_scope="session")
async def clean(db_pool: Db) -> AsyncIterator[None]:
    """Remove this module's invoices and files."""

    async def wipe() -> None:
        async with db_pool.connection() as conn:
            await conn.execute(
                "DELETE FROM files WHERE invoice_id IN (SELECT id FROM invoices WHERE profile_id = %s)",
                (_PROFILE,),
            )
            await conn.execute("DELETE FROM invoices WHERE profile_id = %s", (_PROFILE,))

    await wipe()
    yield
    await wipe()


async def _invoice(conn: AsyncConnection[Any], numero: str, pdf: Path, **changes: object) -> int:
    """Insert a delivered factura of ``_RUC`` dated ``_SINCE`` with its PDF and ``changes``; return its id."""
    row = {"state": "DONE", "ruc": _RUC, "fecha": _SINCE, "tipo": "01"} | changes
    cur = await conn.execute(
        "INSERT INTO invoices (profile_id, origin_channel, state, ruc_emisor, tipo, serie, numero, fecha,"
        " moneda, total) VALUES (%s, 'telegram', %s, %s, %s, 'F001', %s, %s, 'PEN', 118.00) RETURNING id",
        (_PROFILE, row["state"], int(str(row["ruc"])), row["tipo"], numero, row["fecha"]),
    )
    created = await cur.fetchone()
    assert created is not None
    await conn.execute(
        "INSERT INTO files (invoice_id, kind, local_path, sha256, size) VALUES (%s, 'pdf', %s, 'x', 1)",
        (created[0], str(pdf)),
    )
    return int(created[0])


async def test_only_a_delivered_invoice_with_its_pdf_is_found(db_pool: Db, tmp_path: Path) -> None:
    """R-G20: undelivered, another issuer, older, another type and purged are all left out."""
    pdf = tmp_path / "a.pdf"
    pdf.write_bytes(b"%PDF-1.4")
    async with db_pool.connection() as conn:
        invoice_id = await _invoice(conn, "1", pdf)
        await _invoice(conn, "2", pdf, state="DELIVERING")
        await _invoice(conn, "3", pdf, ruc=_OTHER_RUC)
        await _invoice(conn, "4", pdf, fecha=date(2026, 2, 28))
        await _invoice(conn, "5", tmp_path / "purged.pdf")
        await _invoice(conn, "6", pdf, tipo="07")

        found = await delivered(conn, _RUC, _SINCE)

    assert found == (CapturedInvoice("F001-1", "factura", Decimal("118.00"), "PEN", _SINCE, pdf, invoice_id),)


@pytest_asyncio.fixture(loop_scope="session")
async def conn(db_pool: Db) -> AsyncIterator[AsyncConnection[Any]]:
    """A connection whose writes are rolled back with the test."""
    async with db_pool.connection() as connection:
        yield connection
        await connection.rollback()


async def _receipt(conn: AsyncConnection[Any], state: str = DONE, **changes: str | None) -> int:
    """Create a factura FF02-2830 of ``_ISSUER`` made out to the company, as capture stores one."""
    values = {
        "ruc_emisor": _ISSUER,
        "tipo": "01",
        "serie": "FF02",
        "numero": "2830",
        "fecha_emision": _SINCE.isoformat(),
        "total": "118.00",
        "num_doc_adq": _COMPANY,
    } | changes
    fields = {
        name: Field(value=value, source="qr", confidence=1.0)
        for name, value in values.items()
        if value is not None
    }
    invoice_id = await create_invoice(conn, _PROFILE, "telegram")
    await save_reading(conn, invoice_id, Reading(fields=fields, document_url=None))
    await set_state(conn, invoice_id, state)
    return invoice_id


async def _claim(
    conn: AsyncConnection[Any],
    invoice_id: int | None,
    state: str,
    numero: str = "2830",
    expense_id: int | None = None,
) -> None:
    """Insert a claim on FF02-``numero`` of ``_ISSUER``, held by ``invoice_id``."""
    await conn.execute(
        "INSERT INTO receipts_claims (invoice_id, sender, ruc, tipo, serie, numero, vendor, total, currency,"
        " sha256, file_name, mime, seen_in_capture, typed_by_sender, sunat_unconfirmed, state, expense_id)"
        " VALUES (%s, %s, %s, '01', 'FF02', %s, 'DEMO SAC', 118.00, 'PEN', 'x', '1.jpg', 'image/jpeg',"
        " true, false, false, %s, %s)",
        (invoice_id, _PROFILE, _ISSUER, numero, state, expense_id),
    )


async def _an_expense(conn: AsyncConnection[Any]) -> int:
    """Insert a bare expense for a claim's foreign key."""
    cur = await conn.execute("SELECT id FROM catalog_categories LIMIT 1")
    category = await cur.fetchone()
    cur = await conn.execute(
        "INSERT INTO catalog_parties (kind, short_name, created_by) VALUES ('vendor', 'Demo', 'owner')"
        " RETURNING id"
    )
    party = await cur.fetchone()
    assert category is not None
    assert party is not None
    cur = await conn.execute(
        "INSERT INTO expenses_expenses (number, year, month, nn, party_id, category_id, folder_name,"
        " invoice_state, created_by, created_at)"
        " VALUES ('G-2026-01-01', 2026, 1, 1, %s, %s, '01_Demo', 'missing', 'owner', now()) RETURNING id",
        (party[0], category[0]),
    )
    row = await cur.fetchone()
    assert row is not None
    return int(row[0])


async def _found(conn: AsyncConnection[Any], data_dir: Path, skip: tuple[int, ...] = ()) -> list[int]:
    """Return the ids of the company's receipts the lookup finds."""
    query = CompanyQuery(_COMPANY, _RECEIVED_SINCE, data_dir, skip)
    return [receipt.invoice_id for receipt in await company_receipts(conn, query)]


async def test_a_factura_and_a_boleta_of_the_company_come_with_their_pdf(
    conn: AsyncConnection[Any], tmp_path: Path
) -> None:
    """R-G57: both kinds are returned as Gastos writes them, each with the PDF capture kept."""
    factura = await _receipt(conn)
    boleta = await _receipt(conn, tipo="03", serie="B001", numero="7")
    keep_documents(tmp_path, factura, [("a.pdf", _PDF)])
    keep_documents(tmp_path, boleta, [("a.jpg", b"photo"), ("b.pdf", _PDF)])

    found = await company_receipts(conn, CompanyQuery(_COMPANY, _RECEIVED_SINCE, tmp_path))

    kept = (tmp_path / "docs").resolve()
    assert found == (
        CompanyReceipt(
            invoice_id=factura,
            sender=_PROFILE,
            issuer_ruc=_ISSUER,
            issuer_name="",
            kind="factura",
            doc="FF02-2830",
            total=Decimal("118.00"),
            currency=None,
            issued_on=_SINCE,
            pdf_path=kept / str(factura) / "a.pdf",
        ),
        CompanyReceipt(
            invoice_id=boleta,
            sender=_PROFILE,
            issuer_ruc=_ISSUER,
            issuer_name="",
            kind="boleta",
            doc="B001-7",
            total=Decimal("118.00"),
            currency=None,
            issued_on=_SINCE,
            pdf_path=kept / str(boleta) / "b.pdf",
        ),
    )


async def test_a_document_stored_in_another_form_reads_the_same(
    conn: AsyncConnection[Any], tmp_path: Path
) -> None:
    """R-G57: leading zeros and a lower-case series, which capture does not write today, change nothing."""
    await _receipt(conn, serie="ff02", numero="00002830")

    (found,) = await company_receipts(conn, CompanyQuery(_COMPANY, _RECEIVED_SINCE, tmp_path))

    assert found.doc == "FF02-2830"


async def test_the_issuer_is_named_by_the_padron_then_by_the_reading(
    conn: AsyncConnection[Any], tmp_path: Path
) -> None:
    """R-G57: the padrón names an issuer the reading does not, the reading one the padrón lacks."""
    await conn.execute(
        "INSERT INTO padron (ruc, razon_social, estado, condicion)"
        " VALUES (%s, 'PADRON SAC', 'ACTIVO', 'HABIDO')"
        " ON CONFLICT (ruc) DO UPDATE SET razon_social = EXCLUDED.razon_social",
        (int(_NAMED_ISSUER),),
    )
    await _receipt(conn, ruc_emisor=_NAMED_ISSUER)
    await _receipt(conn, numero="2831", nombre_emisor="LECTURA SAC")
    await _receipt(conn, numero="2832")

    found = await company_receipts(conn, CompanyQuery(_COMPANY, _RECEIVED_SINCE, tmp_path))

    assert [receipt.issuer_name for receipt in found] == ["PADRON SAC", "LECTURA SAC", ""]


async def test_only_a_delivered_receipt_of_the_company_is_found(
    conn: AsyncConnection[Any], tmp_path: Path
) -> None:
    """R-G57: another buyer, undelivered, a credit note, older, skipped and no total are all left out."""
    kept = await _receipt(conn)
    await _receipt(conn, numero="2", num_doc_adq=_OTHER_RUC)
    await _receipt(conn, DELIVERING, numero="3")
    await _receipt(conn, numero="4", tipo="07")
    older = await _receipt(conn, numero="5")
    await conn.execute(
        "UPDATE invoices SET created_at = %s WHERE id = %s", (datetime(2025, 12, 31, tzinfo=UTC), older)
    )
    skipped = await _receipt(conn, numero="6")
    await _receipt(conn, numero="7", total=None)

    assert await _found(conn, tmp_path, skip=(skipped,)) == [kept]


@pytest.mark.parametrize("state", ["asking", "pending", "approved", "closed", "rejected"])
async def test_a_receipt_with_its_own_claim_is_left_out(
    conn: AsyncConnection[Any], tmp_path: Path, state: str
) -> None:
    """R-G57, R-U14: its claim holds it in every state, also when the approver refused it."""
    receipt = await _receipt(conn)
    await _claim(conn, receipt, state)

    assert await _found(conn, tmp_path) == []


async def test_a_receipt_whose_claim_lost_its_expense_is_left_out(
    conn: AsyncConnection[Any], tmp_path: Path
) -> None:
    """R-G57, R-U16: a claim rejected because its expense was annulled still holds its receipt."""
    receipt = await _receipt(conn)
    await _claim(conn, receipt, "rejected", expense_id=await _an_expense(conn))

    assert await _found(conn, tmp_path) == []


async def test_a_claim_of_another_receipt_holds_the_same_document(
    conn: AsyncConnection[Any], tmp_path: Path
) -> None:
    """R-G57: the document is compared without leading zeros, so ``00002830`` holds ``2830``."""
    await _receipt(conn)
    other = await create_invoice(conn, _PROFILE, "telegram")
    await _claim(conn, other, "pending", numero="00002830")

    assert await _found(conn, tmp_path) == []


@pytest.mark.parametrize("claimed_by_other", [True, False])
async def test_a_rejected_claim_of_another_receipt_holds_nothing(
    conn: AsyncConnection[Any], tmp_path: Path, claimed_by_other: bool
) -> None:
    """R-G57: a rejected claim on the same document frees it, also one whose invoice was forgotten."""
    receipt = await _receipt(conn)
    other = await create_invoice(conn, _PROFILE, "telegram") if claimed_by_other else None
    await _claim(conn, other, "rejected", numero="00002830")

    assert await _found(conn, tmp_path) == [receipt]


async def test_a_receipt_without_a_kept_pdf_has_no_path(conn: AsyncConnection[Any], tmp_path: Path) -> None:
    """R-G57: with no kept folder, or only a photo in it, the receipt is returned without a PDF."""
    await _receipt(conn)
    photo_only = await _receipt(conn, numero="2831")
    keep_documents(tmp_path, photo_only, [("a.jpg", b"photo")])

    found = await company_receipts(conn, CompanyQuery(_COMPANY, _RECEIVED_SINCE, tmp_path))

    assert [receipt.pdf_path for receipt in found] == [None, None]


async def test_a_receipt_purged_during_the_lookup_has_no_path(
    conn: AsyncConnection[Any], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """R-G57: a kept folder that capture purges while it is listed gives no PDF, and the others theirs."""
    purged = await _receipt(conn)
    other = await _receipt(conn, numero="2831")
    keep_documents(tmp_path, other, [("b.pdf", b"%PDF-b")])

    def listed(data_dir: Path, invoice_id: int) -> list[Document]:
        if invoice_id == purged:
            raise FileNotFoundError(str(data_dir / "docs" / str(invoice_id)))
        return kept_documents(data_dir, invoice_id)

    monkeypatch.setattr(capture_lookup, "kept_documents", listed)

    found = await company_receipts(conn, CompanyQuery(_COMPANY, _RECEIVED_SINCE, tmp_path))

    assert [receipt.pdf_path is None for receipt in found] == [True, False]


async def test_existing_leaves_out_a_deleted_invoice(conn: AsyncConnection[Any]) -> None:
    """R-G57: only the ids that are still invoices come back."""
    here = await create_invoice(conn, _PROFILE, "telegram")
    gone = await create_invoice(conn, _PROFILE, "telegram")
    await conn.execute("DELETE FROM invoices WHERE id = %s", (gone,))

    assert await existing(conn, [here, gone]) == frozenset({here})


async def _parked(
    conn: AsyncConnection[Any],
    photo: Path | None,
    *,
    code: int | None = 1,
    rule_id: str = "BR-F07",
    pdf: bool = False,
    **changes: str | None,
) -> int:
    """Create a receipt whose chain ended in MANUAL_REQUIRED, with its SUNAT answer and photo."""
    invoice_id = await _receipt(conn, DONE, **changes)
    await conn.execute(
        "UPDATE invoices SET state = %s, rule_id = %s, sunat_status_json = %s WHERE id = %s",
        (MANUAL_REQUIRED, rule_id, None if code is None else Jsonb({"estado_cp": code}), invoice_id),
    )
    for kind, path in (("photo", photo), ("pdf", Path("/x.pdf") if pdf else None)):
        if path is not None:
            await conn.execute(
                "INSERT INTO files (invoice_id, kind, local_path, sha256, size) VALUES (%s, %s, %s, 'x', 1)",
                (invoice_id, kind, str(path)),
            )
    return invoice_id


async def test_a_confirmed_receipt_with_no_pdf_and_a_photo_is_found_with_it(
    conn: AsyncConnection[Any], tmp_path: Path
) -> None:
    """R-G57, D260: SUNAT code 1, BR-F07 and a photo on disk give a receipt with a photo and no PDF."""
    photo = tmp_path / "a.jpg"
    photo.write_bytes(b"photo")
    parked = await _parked(conn, photo)

    found = await company_receipts(conn, CompanyQuery(_COMPANY, _RECEIVED_SINCE, tmp_path))

    assert [(r.invoice_id, r.pdf_path, r.photo_path) for r in found] == [(parked, None, photo)]


async def test_a_delivered_receipt_has_no_photo_path(conn: AsyncConnection[Any], tmp_path: Path) -> None:
    """R-G57: a delivered receipt is unchanged, even when capture still lists a photo for it."""
    photo = tmp_path / "a.jpg"
    photo.write_bytes(b"photo")
    done = await _receipt(conn)
    await conn.execute(
        "INSERT INTO files (invoice_id, kind, local_path, sha256, size) VALUES (%s, 'photo', %s, 'x', 1)",
        (done, str(photo)),
    )

    found = await company_receipts(conn, CompanyQuery(_COMPANY, _RECEIVED_SINCE, tmp_path))

    assert [(r.invoice_id, r.photo_path) for r in found] == [(done, None)]


async def test_a_parked_receipt_that_does_not_qualify_is_left_out(
    conn: AsyncConnection[Any], tmp_path: Path
) -> None:
    """D260: code 0, no answer, another rule, a pdf row, no photo and a photo gone from disk are left out."""
    photo = tmp_path / "a.jpg"
    photo.write_bytes(b"photo")
    await _parked(conn, photo, code=0, numero="1")
    await _parked(conn, photo, code=None, numero="2")
    await _parked(conn, photo, rule_id="BR-V07", numero="3")
    await _parked(conn, photo, pdf=True, numero="4")
    await _parked(conn, None, numero="5")
    await _parked(conn, tmp_path / "gone.jpg", numero="6")

    assert await _found(conn, tmp_path) == []


async def test_a_parked_receipt_with_a_claim_is_left_out(conn: AsyncConnection[Any], tmp_path: Path) -> None:
    """R-G57, D260: a claim of the receipt holds it as for a delivered one."""
    photo = tmp_path / "a.jpg"
    photo.write_bytes(b"photo")
    parked = await _parked(conn, photo)
    await _claim(conn, parked, "pending")

    assert await _found(conn, tmp_path) == []


async def test_state_of_reads_capture_s_state_of_an_invoice(
    conn: AsyncConnection[Any], tmp_path: Path
) -> None:
    """D260: delivered with a kept PDF, parked with a photo, cancelled and deleted."""
    photo = tmp_path / "a.jpg"
    photo.write_bytes(b"photo")
    done = await _receipt(conn)
    keep_documents(tmp_path, done, [("a.pdf", _PDF)])
    parked = await _parked(conn, photo, numero="9")
    cancelled = await _receipt(conn, numero="8")
    await conn.execute("UPDATE invoices SET state = 'CANCELLED' WHERE id = %s", (cancelled,))
    gone = await create_invoice(conn, _PROFILE, "telegram")
    await conn.execute("DELETE FROM invoices WHERE id = %s", (gone,))

    assert await state_of(conn, done, tmp_path) == CaptureState(DONE, True, False)
    assert await state_of(conn, parked, tmp_path) == CaptureState(MANUAL_REQUIRED, False, True)
    assert await state_of(conn, cancelled, tmp_path) == CaptureState("CANCELLED", False, False)
    assert await state_of(conn, gone, tmp_path) is None


async def test_held_finds_a_number_in_flight_of_any_profile_and_ignores_the_rest(
    db_pool: Db, tmp_path: Path
) -> None:
    """Inbox R-I17, R-I19: in flight, padded, other profile: held; cancelled, failed, other issuer: not."""
    pdf = tmp_path / "a.pdf"
    pdf.write_bytes(_PDF)
    async with db_pool.connection() as conn:
        flying = await _invoice(conn, "00000007", pdf, state="VALIDATING")
        await _invoice(conn, "8", pdf, state="CANCELLED")
        await _invoice(conn, "9", pdf, state="FAILED")
        await _invoice(conn, "10", pdf, ruc=_OTHER_RUC)
        done = await _invoice(conn, "11", pdf)

        found = await held(conn, _RUC, ["F001-7", "F001-8", "F001-9", "F001-10", "F001-11", "F001-12"])

        assert set(found) == {"F001-7", "F001-11"}
        assert (found["F001-7"].invoice_id, found["F001-7"].delivered) == (flying, False)
        assert (found["F001-11"].invoice_id, found["F001-11"].delivered) == (done, True)


async def test_held_with_no_documents_asks_nothing_and_returns_nothing(db_pool: Db) -> None:
    """Inbox R-I17: an empty list of numbers is an empty answer."""
    async with db_pool.connection() as conn:
        assert await held(conn, _RUC, []) == {}
