"""Choosing the receipt from abroad among a mail's files (R-G80)."""

from __future__ import annotations

from datetime import date
from hashlib import sha256

from invoicebot.kernel.files import MediaFile
from invoicebot.modules.expenses import mail_receipt, reading
from invoicebot.modules.expenses.screens_proof import mail_proof

TODAY = date(2026, 12, 31)
PAID = "Receipt\nReceipt number 2713-0183-0853\nDate paid December 28, 2026\nAmount paid $100.00"
UNPAID = "Invoice\nInvoice number GNMRPTKA-0002\nDate of issue December 28, 2026\nAmount due $100.00"
PAID_INVOICE = "Invoice\nInvoice number GNMRPTKA-0002\nDate paid December 28, 2026\nAmount paid $100.00"


def _read(name: str, text: str) -> tuple[MediaFile, reading.ProofReading]:
    return MediaFile(name.encode(), "application/pdf", name), reading.read_proof(text, TODAY)


def test_the_paid_receipt_wins_over_an_unpaid_invoice() -> None:
    picked = mail_receipt.choose([_read("Invoice-1.pdf", UNPAID), _read("Receipt-1.pdf", PAID)])

    assert picked.kind == mail_receipt.FOUND
    assert picked.file is not None
    assert picked.file.name == "Receipt-1.pdf"


def test_of_two_paid_papers_the_receipt_is_the_one_filed() -> None:
    picked = mail_receipt.choose([_read("Invoice-1.pdf", PAID_INVOICE), _read("Receipt-1.pdf", PAID)])

    assert picked.file is not None
    assert picked.file.name == "Receipt-1.pdf"


def test_an_unpaid_invoice_alone_is_unpaid() -> None:
    assert mail_receipt.choose([_read("Invoice-1.pdf", UNPAID)]).kind == mail_receipt.UNPAID


def test_no_readable_receipt_is_none() -> None:
    assert mail_receipt.choose([_read("x.pdf", "Hello")]).kind == mail_receipt.NONE
    assert mail_receipt.choose([]).kind == mail_receipt.NONE


def test_a_mail_proof_names_the_bytes_that_were_read() -> None:
    file = MediaFile(b"%PDF-1.7 a", "application/pdf", "Receipt-1.pdf")

    proof = mail_proof(7, "m1", file, "billing@nube-sur.example")

    assert proof == {
        "mail": 7,
        "message_id": "m1",
        "sender": "billing@nube-sur.example",
        "name": "Receipt-1.pdf",
        "sha256": sha256(b"%PDF-1.7 a").hexdigest(),
    }
