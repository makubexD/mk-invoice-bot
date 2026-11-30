"""R-9.16: a read conversation logs no extracted value (S3.11)."""

import logging
from typing import Any

import pytest

pytestmark = pytest.mark.asyncio(loop_scope="session")

#: Positions in a SUNAT QR payload.
_ISSUER, _SERIE, _NUMERO, _TOTAL, _BUYER = 0, 2, 3, 5, 8
#: Words printed on the OCR photo; no log record may carry them (R-9.16).
_OCR_WORDS = ("FACTURA", "ELECTRONICA", "IMPORTE", "emision")


def _secrets_of(payload: str) -> list[str]:
    """Return the values no log record may carry: RUCs, serie-número, total and the QR text."""
    parts = payload.split("|")
    return [parts[_ISSUER], parts[_BUYER], f"{parts[_SERIE]}-{parts[_NUMERO]}", parts[_TOTAL], payload]


#: A record's clock attributes; a float like ``1764449.9012`` can hold a total's digits by chance.
_CLOCK_ATTRIBUTES = frozenset({"created", "msecs", "relativeCreated"})


def _record_text(record: logging.LogRecord) -> str:
    """Return the record's message and every attribute but its clock, extras included, as one string."""
    values = (str(value) for key, value in vars(record).items() if key not in _CLOCK_ATTRIBUTES)
    return " ".join([record.getMessage(), *values])


async def test_read_conversations_log_no_extracted_value(
    read_conversation: Any, caplog: pytest.LogCaptureFixture
) -> None:
    """R-9.16: neither a QR nor a blank conversation logs a RUC, serie-número, total or QR text."""
    caplog.set_level(logging.DEBUG)

    _, payload = await read_conversation(True)
    await read_conversation(False)

    assert any(getattr(record, "step", None) == "route" for record in caplog.records)
    leaks = [
        (record.name, secret)
        for record in caplog.records
        for secret in _secrets_of(payload)
        if secret in _record_text(record)
    ]
    assert leaks == []


async def test_ocr_conversation_logs_no_ocr_word(
    read_conversation: Any, caplog: pytest.LogCaptureFixture
) -> None:
    """R-9.16: the extraction log on the OCR path carries no RUC, amount or OCR word."""
    caplog.set_level(logging.DEBUG)

    _, payload = await read_conversation(False, printed=True)

    extract_records = [record for record in caplog.records if getattr(record, "step", None) == "extract"]
    assert any(getattr(record, "ocr", None) is True for record in extract_records)
    leaks = [
        (record.name, secret)
        for record in caplog.records
        for secret in (*_secrets_of(payload), *_OCR_WORDS)
        if secret in _record_text(record)
    ]
    assert leaks == []
