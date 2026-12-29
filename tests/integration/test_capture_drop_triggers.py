"""Every way a receipt is dropped sends its files to ``00_No es gasto`` (E-D882, R-G68).

The "No es un gasto" tap, an admin's "Ninguno es un gasto" and the receipt of a remembered vendor, each
through the chat and the capture task. Real Postgres and the fake Drive.
"""

# ruff: noqa: F811  # pytest passes the imported fixtures by their parameter name

from __future__ import annotations

from collections.abc import AsyncIterator
from pathlib import Path

import pytest
import pytest_asyncio

from integration.catalog_chat import clean_catalog_chat  # noqa: F401  autouse once imported
from integration.expenses_fakes import SETTINGS
from integration.test_expenses_after import Pool
from integration.test_expenses_capture_drop_flow import EVERY, _offered
from integration.test_expenses_capture_flow import (  # noqa: F401  _clean is autouse once imported
    CAPTURER,
    DROP,
    ISSUED,
    MONTH,
    PDF,
    _button,
    _clean,
    _Company,
    _waiting,
)
from invoicebot.kernel.capture_lookup import PDF_KIND

pytestmark = pytest.mark.asyncio(loop_scope="session")

_INBOX = f"{MONTH}/00_Por registrar"
_NO_EXPENSE = f"{MONTH}/00_No es gasto"


@pytest_asyncio.fixture(autouse=True, loop_scope="session")
async def _no_drive_rows(db_pool: Pool, _clean: None) -> AsyncIterator[None]:
    """Remove capture's Drive rows before ``_clean`` removes the invoices they point at."""
    yield
    async with db_pool.connection() as conn:
        await conn.execute(
            "DELETE FROM capture_drive_files WHERE invoice_id IN "
            "(SELECT id FROM invoices WHERE profile_id = %s)",
            (CAPTURER,),
        )


async def _in_inbox(company: _Company, invoice_id: int, numero: str) -> str:
    """Put the reader's PDF of FF02-``numero`` in the month's inbox, with capture's row; return its id."""
    name = f"{ISSUED.isoformat()}_FF02-{numero}.pdf"
    inbox = company.folders.mkdir(_INBOX)
    file_id = await company.folders.put_file(inbox, name, PDF, "application/pdf")
    async with company.pool.connection() as conn:
        await conn.execute(
            "INSERT INTO capture_drive_files"
            " (invoice_id, kind, position, account, file_id, name, sha256, folder_id)"
            " VALUES (%s, %s, 0, %s, %s, %s, 'abc', %s)",
            (invoice_id, PDF_KIND, SETTINGS["account"], file_id, name, inbox),
        )
    return file_id


async def _where(company: _Company, invoice_id: int, file_id: str) -> tuple[str, str | None, bool]:
    """The receipt's state, the folder that holds its file, and whether a move is still owed."""
    [(marked,)] = await company.rows(
        "SELECT pending_move FROM expenses_captured WHERE capture_id = %s", invoice_id
    )
    return (await company.captured(invoice_id)).state, company.folders.folder_of(file_id), bool(marked)


async def test_the_no_es_un_gasto_tap_sends_the_file_to_no_es_gasto(db_pool: Pool, tmp_path: Path) -> None:
    """E-D882, R-G68: the tap marks the receipt, and the task's next run moves its PDF out of the tray."""
    company = _Company(db_pool, tmp_path)
    invoice_id, told = await _waiting(company)
    file_id = await _in_inbox(company, invoice_id, "2830")
    inbox = company.folders.mkdir(_INBOX)

    await company.chat.press(_button(told, DROP))
    tapped = await _where(company, invoice_id, file_id)
    await company.task("capture")

    assert tapped == ("dropped", inbox, True)
    assert await _where(company, invoice_id, file_id) == (
        "dropped",
        company.folders.mkdir(_NO_EXPENSE),
        False,
    )
    assert company.folders.files_in(inbox) == {}


async def test_ninguno_es_un_gasto_sends_the_open_receipts_files_to_no_es_gasto(
    db_pool: Pool, tmp_path: Path
) -> None:
    """E-D882, R-G68: the admin's word drops the vendor's waiting receipt; its PDF moves on the next run."""
    company = _Company(db_pool, tmp_path)
    _, offer = await _offered(company)
    invoice_id = await company.receipt("2830")
    await company.task("capture")
    file_id = await _in_inbox(company, invoice_id, "2830")
    before = (await company.captured(invoice_id)).state

    await company.chat.press(_button(offer, EVERY))
    await company.task("capture")

    assert before == "waiting"
    assert await _where(company, invoice_id, file_id) == (
        "dropped",
        company.folders.mkdir(_NO_EXPENSE),
        False,
    )


async def test_a_remembered_vendors_receipt_goes_to_no_es_gasto_as_it_is_taken(
    db_pool: Pool, tmp_path: Path
) -> None:
    """E-D882, R-G68: taken as dropped, with nobody asked, its PDF moves in that same run of the task."""
    company = _Company(db_pool, tmp_path)
    _, offer = await _offered(company)
    await company.chat.press(_button(offer, EVERY))
    invoice_id = await company.receipt("2830")
    file_id = await _in_inbox(company, invoice_id, "2830")

    said = await company.task("capture")

    assert said == []
    assert await _where(company, invoice_id, file_id) == (
        "dropped",
        company.folders.mkdir(_NO_EXPENSE),
        False,
    )
