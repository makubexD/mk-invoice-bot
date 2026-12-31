"""The expenses records (one dataclass per table) and the inputs the store functions share."""

from __future__ import annotations

import asyncio
from collections.abc import Callable, Collection
from contextlib import AbstractAsyncContextManager
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any, Literal
from zoneinfo import ZoneInfo

from psycopg import AsyncConnection

from invoicebot.kernel.files import FileReader
from invoicebot.kernel.mail import CompanyMail, MailSearch
from invoicebot.kernel.storage import Folders, SheetValues
from invoicebot.modules.expenses.names import InvoiceState
from invoicebot.modules.expenses.settings import Account, ExpenseSettings

#: A transaction factory, like ``TaskContext.transaction``: each call opens a fresh short transaction.
type Tx = Callable[[], AbstractAsyncContextManager[AsyncConnection[Any]]]


@dataclass(frozen=True)
class Expense:
    """One row of ``expenses_expenses``."""

    id: int
    number: str
    year: int
    month: int
    nn: int
    party_id: int
    category_id: int
    folder_name: str
    folder_id: str | None
    invoice_state: InvoiceState
    invoice_kind: str | None
    invoice_doc: str | None
    invoice_total: Decimal | None
    invoice_currency: str | None
    invoice_file_id: str | None
    state: str
    cancelled_at: datetime | None
    created_by: str
    created_at: datetime
    #: E-D144: the bot itself created the folder with the FACTURA PENDIENTE suffix.
    folder_suffixed: bool = False
    #: R-G59: the confirmed tip. A row of ``expenses_tips``, not a column (E-D844): each read supplies it.
    tip: Decimal | None = None
    #: E-D868: the expense adopted a hand-typed book row; its rows are the owner's, not the bot's.
    adopted: bool = False


@dataclass(frozen=True)
class Payment:
    """One row of ``expenses_payments``."""

    id: int
    expense_id: int
    account_code: str
    paid_on: date
    amount: Decimal
    currency: str
    proof_document_id: int | None
    created_by: str
    created_at: datetime
    #: R-Q16: ``in`` is money back, a refund.
    direction: str = "out"


@dataclass(frozen=True)
class Document:
    """One row of ``expenses_documents``."""

    id: int
    expense_id: int
    kind: str
    expected: bool
    label: str | None
    file_id: str | None
    file_name: str | None
    created_by: str
    created_at: datetime


@dataclass(frozen=True)
class BookRow:
    """One row of ``expenses_book_rows``; ``spreadsheet_id`` and ``tab`` say where ``sheet_row`` is."""

    id: int
    origin: str
    idem_key: str
    sheet_code: str
    row_date: date | None
    date_text: str
    concept: str
    in_pen: Decimal | None
    out_pen: Decimal | None
    in_usd: Decimal | None
    out_usd: Decimal | None
    tag: str | None
    occurrence: int
    sheet_row: int | None
    state: str
    payment_id: int | None
    expense_id: int | None
    parsed_nn: int | None
    parsed_name: str | None
    parsed_doc: str | None
    synced_at: datetime | None
    spreadsheet_id: str | None = None
    tab: str | None = None
    #: R-Q16: ``income`` has no expense and no payment; ``ref`` is the receipt it belongs to.
    kind: str = "expense"
    ref: str | None = None


@dataclass(frozen=True)
class NewPayment:
    """A payment to record with its expense; ``proof_ext`` is the proof file's extension, if there is one."""

    amount: Decimal
    currency: str
    paid_on: date
    account: Account
    proof_ext: str | None
    #: ``in`` is money back on the expense, a refund (R-Q16).
    direction: str = "out"
    #: R-G59: the part of ``amount`` that is a confirmed tip; kept only for the payment an expense opens with.
    tip: Decimal | None = None


@dataclass(frozen=True)
class StagedFile:
    """A document's bytes to put on disk, after its transaction commits, until they go to Drive."""

    document_id: int
    ext: str
    data: bytes


@dataclass(frozen=True)
class NewDocument:
    """A document row to insert; with no ``file_id`` it is still to be filed."""

    expense_id: int
    kind: str
    expected: bool
    label: str | None = None
    file_id: str | None = None
    file_name: str | None = None


@dataclass(frozen=True)
class InvoiceFile:
    """An invoice's reading and its filed file, as ``file_invoice`` records them.

    ``recibo`` is a receipt from a seller abroad: it stands in the invoice's place (R-G78).
    """

    kind: Literal["factura", "boleta", "recibo"]
    doc: str
    total: Decimal
    currency: str
    file_id: str
    file_name: str


@dataclass(frozen=True)
class NewExpense:
    """What opening an expense needs.

    ``folder_nns`` are the numbers already used by the payees' folders on Drive, so a new number never
    reuses one (R-G8). ``folder_label`` is the word the settings give the expense's category, which its
    folder carries before the short name; empty, the category has none (R-G9).
    """

    year: int
    month: int
    folder_nns: Collection[int]
    party_id: int
    short_name: str
    category_id: int
    invoice_expected: bool
    payment: NewPayment | None
    folder_label: str = ""


@dataclass(frozen=True)
class AdoptedExpense:
    """What adopting hand-typed book rows needs (R-G71, E-D868).

    ``nn`` is the number of the hand folder the rows name, or None when there is none and the month's next
    number is taken; ``folder_name`` is that folder's name without its pending ending, None when the bot
    names it from ``nn`` and ``short_name``.
    """

    year: int
    month: int
    nn: int | None
    folder_nns: Collection[int]
    party_id: int
    category_id: int
    short_name: str
    folder_name: str | None
    folder_id: str | None
    account: Account
    invoice_expected: bool


@dataclass(frozen=True)
class ExpensesEnv:
    """The ports and settings the functions that touch Drive or the sheet are given."""

    folders: Folders
    sheets: SheetValues
    settings: ExpenseSettings
    data_dir: Path
    tz: ZoneInfo
    #: One for the whole process: folder creation, file saves and background book runs take turns.
    lock: asyncio.Lock
    #: One mailbox search at a time: a search holds every attachment it read.
    search_lock: asyncio.Lock
    #: Without them the mailbox is not searched and its files are not read.
    reader: FileReader | None = None
    mail: MailSearch | None = None
    #: The buyer a PDF with no XML must name (D242); empty, none is read without one.
    company_ruc: str = ""
    #: The company's own mailbox; without it a proof the owner mailed back is not looked for (R-G79).
    company_mail: CompanyMail | None = None
