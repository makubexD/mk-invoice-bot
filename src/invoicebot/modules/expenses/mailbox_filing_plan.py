"""The pure plan of a live filing batch: batch ids, message files and book cells (R-9.16)."""

from __future__ import annotations

import re
from collections import Counter
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date
from decimal import Decimal

from invoicebot.kernel.storage import Cell
from invoicebot.modules.expenses import names
from invoicebot.modules.expenses.mailbox_dry_run import Row
from invoicebot.modules.expenses.settings import Account

#: The most message ids a batch file may name.
_MAX_IDS = 500
#: The largest batch file read, in bytes.
MAX_BATCH_BYTES = 65536
#: A message id: letters, digits, underscores and hyphens, 1 to 200 characters.
_ID = re.compile(r"[A-Za-z0-9_-]{1,200}")
_INVOICE = "invoice"
#: The skip reason of an invoice whose book row cannot be built.
_NO_BOOK_ROW = "no book row"


class BatchError(ValueError):
    """The batch file is not a usable list of message ids (R-9.16)."""


class Refused(Exception):
    """One message is not what the approved run stored, so filing it is refused whole (R-9.16)."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


@dataclass(frozen=True)
class BookCells:
    """The seven book cells A to G of one filed invoice (R-9.16)."""

    sheet_code: str
    date_text: str
    concept: str
    out_pen: Decimal | None
    out_usd: Decimal | None
    issuer: str
    doc: str
    received: date
    #: The active account codes of a currency with several accounts; ``sheet_code`` is then empty.
    codes: tuple[str, ...] = ()
    #: The guía numbers filed with this invoice, named on the concept after its doc.
    guia_docs: tuple[str, ...] = ()

    @property
    def account_codes(self) -> tuple[str, ...]:
        """Return every sheet code a pending row for this invoice may carry."""
        return self.codes or (self.sheet_code,)

    def cells(self) -> list[Cell]:
        """Return columns A to G: the in columns and the other currency's out column stay empty."""
        return [
            self.sheet_code,
            self.date_text,
            self.concept,
            None,
            self.out_pen,
            None,
            self.out_usd,
        ]


@dataclass(frozen=True)
class FilePlan:
    """What filing one ok row would do: its file and the book row it needs (R-9.16)."""

    message_id: str
    kind: str | None
    folder: str | None
    name: str
    file_position: int | None
    book: BookCells | None
    book_skip: str


def read_batch(text: str) -> list[str]:
    """Return the message ids of a batch file, one per line, ignoring blank lines and surrounding spaces.

    Raises:
        BatchError: the text is over 64 KiB, has no id, more than 500 ids, a repeated id, or an id that is
            not 1 to 200 characters of ``[A-Za-z0-9_-]``.
    """
    if len(text.encode("utf-8")) > MAX_BATCH_BYTES:
        raise BatchError(f"batch is over {MAX_BATCH_BYTES} bytes")
    ids: list[str] = []
    seen: set[str] = set()
    for line in text.splitlines():
        message_id = line.strip()
        if not message_id:
            continue
        if _ID.fullmatch(message_id) is None:
            raise BatchError("batch id is not valid")
        if message_id in seen:
            raise BatchError("batch id is repeated")
        if len(ids) == _MAX_IDS:
            raise BatchError(f"batch has more than {_MAX_IDS} ids")
        seen.add(message_id)
        ids.append(message_id)
    if not ids:
        raise BatchError("batch has no id")
    return ids


def _identity(row: Row) -> tuple[str | None, str | None, str]:
    return row.attachment_kind, row.proposed_folder, row.proposed_name


def _book_cells(row: Row, accounts: Sequence[Account]) -> tuple[BookCells | None, str]:
    """Return the book cells of an invoice row, or None and why they cannot be built."""
    if row.attachment_kind != _INVOICE:
        return None, ""
    if (
        row.received is None
        or row.issuer is None
        or row.doc is None
        or row.total is None
        or row.currency is None
    ):
        return None, _NO_BOOK_ROW
    codes = tuple(a.sheet_code for a in accounts if a.active and a.currency == row.currency)
    if not codes:
        return None, _NO_BOOK_ROW
    concept = f"({row.issuer}) -- {row.doc}"
    if row.guia_docs:
        concept = f"{concept}, {', '.join(sorted(row.guia_docs))}"
    return (
        BookCells(
            sheet_code=codes[0] if len(codes) == 1 else "",
            codes=codes if len(codes) > 1 else (),
            date_text=names.date_text(row.received),
            concept=concept,
            out_pen=row.total if row.currency == "PEN" else None,
            out_usd=row.total if row.currency == "USD" else None,
            issuer=row.issuer,
            doc=row.doc,
            received=row.received,
            guia_docs=row.guia_docs,
        ),
        "",
    )


def _plan(row: Row, accounts: Sequence[Account]) -> FilePlan:
    book, book_skip = _book_cells(row, accounts)
    return FilePlan(
        message_id=row.message_id,
        kind=row.attachment_kind,
        folder=row.proposed_folder,
        name=row.proposed_name,
        file_position=row.file_position,
        book=book,
        book_skip=book_skip,
    )


def plan_message(
    message_id: str, stored: Sequence[Row], fresh: Sequence[Row], accounts: Sequence[Account]
) -> list[FilePlan]:
    """Return the filing plan of one message, one plan per fresh ``ok`` row (R-9.16).

    Only ``ok`` rows count: ``duplicate`` and ``needs-human`` rows are ignored. The fresh rows must be
    the same set (kind, folder and name) as the stored ``ok`` rows of the run, or nothing is planned.

    Raises:
        Refused: reason ``unknown`` when the stored rows have no ``ok`` row for the message, or
            ``changed`` when the fresh ``ok`` rows differ from the stored ones.
    """
    stored_ok = [row for row in stored if row.message_id == message_id and row.status == "ok"]
    if not stored_ok:
        raise Refused("unknown")
    fresh_ok = [row for row in fresh if row.message_id == message_id and row.status == "ok"]
    if Counter(map(_identity, stored_ok)) != Counter(map(_identity, fresh_ok)):
        raise Refused("changed")
    return [_plan(row, accounts) for row in fresh_ok]
