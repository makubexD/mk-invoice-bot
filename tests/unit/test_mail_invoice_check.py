"""R-I15, R-I16, E-D652: the mailed-invoice checker reads as capture does and asks SUNAT."""

from __future__ import annotations

import asyncio
from pathlib import Path

import pytest

from invoicebot.config.loader import load_config
from invoicebot.extract.fields import Field, Reading
from invoicebot.kernel.mail_invoice import Confirmation, MailInvoice
from invoicebot.mail_invoice_check import CaptureMailInvoiceChecker
from invoicebot.store.invoices import CpStatus

EXAMPLE = Path(__file__).resolve().parents[2] / "config" / "example.yaml"
_CFG = load_config(EXAMPLE)
_COMPANY = _CFG.owner.ruc
_SELLER = "20000000001"


def _reading(**changes: str | None) -> Reading:
    values: dict[str, str | None] = {
        "ruc_emisor": _SELLER,
        "tipo": "01",
        "serie": "f001",
        "numero": "00000042",
        "fecha_emision": "2026-12-18",
        "total": "118.00",
        "num_doc_adq": _COMPANY,
    } | changes
    fields = {name: Field(value, "text", 0.9) for name, value in values.items() if value is not None}
    return Reading(fields=fields, document_url=None)


class _Reader:
    def __init__(self, reading: Reading | None) -> None:
        self.reading = reading
        self.seen: list[bytes] = []

    async def __call__(self, path: Path) -> Reading | None:
        assert path.parent.name == "tmp"
        self.seen.append(await asyncio.to_thread(path.read_bytes))
        return self.reading


class _Validator:
    def __init__(self, status: CpStatus | None) -> None:
        self.status = status
        self.asked: list[Reading] = []

    async def check(self, reading: Reading) -> CpStatus | None:
        self.asked.append(reading)
        return self.status


def _checker(
    tmp_path: Path, reading: Reading | None, status: CpStatus | None = None
) -> tuple[CaptureMailInvoiceChecker, _Reader, _Validator]:
    reader, validator = _Reader(reading), _Validator(status)
    return CaptureMailInvoiceChecker(_CFG, tmp_path, reader, validator), reader, validator


async def test_an_invoice_to_the_company_is_read_with_capture_s_key_and_its_file_removed(
    tmp_path: Path,
) -> None:
    """R-I15: serie upper case, number without zeros, as capture stores it; the staged file is gone."""
    checker, reader, _ = _checker(tmp_path, _reading())

    invoice = await checker.read(b"%PDF-x")

    assert invoice is not None
    assert (invoice.issuer, invoice.doc) == (_SELLER, "F001-42")
    assert reader.seen == [b"%PDF-x"]
    assert list((tmp_path / "tmp").iterdir()) == []


@pytest.mark.parametrize(
    "changes",
    [
        {"num_doc_adq": "20000000009"},
        {"ruc_emisor": _COMPANY},
        {"tipo": "07"},
        {"fecha_emision": None},
        {"total": None},
    ],
    ids=["other-buyer", "issued-by-the-company", "credit-note", "no-date", "no-total"],
)
async def test_a_document_that_is_not_an_invoice_to_the_company_reads_as_none(
    tmp_path: Path, changes: dict[str, str | None]
) -> None:
    """R-I15: another buyer, our own, a credit note or a missing required field is no invoice."""
    checker, _, _ = _checker(tmp_path, _reading(**changes))

    assert await checker.read(b"%PDF-x") is None


async def test_a_pdf_the_helper_cannot_read_is_none(tmp_path: Path) -> None:
    """R-I15: a reader that gives nothing is a silent no."""
    checker, _, _ = _checker(tmp_path, None)

    assert await checker.read(b"%PDF-x") is None


@pytest.mark.parametrize(
    ("status", "expected"),
    [
        (CpStatus(1, None, None), Confirmation.CONFIRMED),
        (CpStatus(0, None, None), Confirmation.UNCONFIRMED),
        (CpStatus(2, None, None), Confirmation.UNCONFIRMED),
        (CpStatus(4, None, None), Confirmation.UNCONFIRMED),
        (None, Confirmation.NO_ANSWER),
    ],
)
async def test_sunat_s_answer_maps_to_one_confirmation(
    tmp_path: Path, status: CpStatus | None, expected: Confirmation
) -> None:
    """R-I16: only an accepted or authorized code confirms; no answer is its own case."""
    checker, _, validator = _checker(tmp_path, _reading(), status)
    invoice = await checker.read(b"%PDF-x")
    assert invoice is not None

    assert await checker.confirm(invoice) is expected
    assert len(validator.asked) == 1


async def test_a_foreign_reading_is_no_answer_and_asks_nothing(tmp_path: Path) -> None:
    """R-I16: only an invoice this checker read is asked about."""
    checker, _, validator = _checker(tmp_path, _reading(), CpStatus(1, None, None))

    assert await checker.confirm(MailInvoice(_SELLER, "F001-1", object())) is Confirmation.NO_ANSWER
    assert validator.asked == []


@pytest.mark.parametrize("error", [RuntimeError("helper failed"), TimeoutError("too slow")])
async def test_a_helper_that_fails_or_times_out_reads_as_none_and_leaves_no_file(
    tmp_path: Path, error: Exception
) -> None:
    """R-I15: the port never raises for a file it cannot read; the staged file is removed."""

    async def broken(path: Path) -> Reading | None:
        raise error

    checker = CaptureMailInvoiceChecker(_CFG, tmp_path, broken, _Validator(None))

    assert await checker.read(b"%PDF-x") is None
    assert list((tmp_path / "tmp").iterdir()) == []
