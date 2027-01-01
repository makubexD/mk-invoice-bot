"""Numbers, folder names, book concepts, dates and money texts of expenses (R-G8 to R-G22). Pure functions."""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Collection, Sequence
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal
from typing import Final, Literal
from zoneinfo import ZoneInfo

from invoicebot.kernel.storage import INBOX_FOLDER, NO_EXPENSE_FOLDER

InvoiceState = Literal["missing", "filed", "not_applicable"]

_MAX_MONTH: Final = 12
_SYMBOLS: Final = {"PEN": "S/", "USD": "USD"}
_CONTROL: Final = re.compile(r"[\x00-\x1f\x7f]")
_SPACES: Final = re.compile(r" {2,}")
_NN_PREFIX: Final = re.compile(r"^(\d{1,3})_")
#: The bot's own folders of a month, which hold receipts and never an expense (E-D882).
_RECEIPT_FOLDERS: Final = frozenset({INBOX_FOLDER, NO_EXPENSE_FOLDER})
_OVERSIZED_NN_PREFIX: Final = re.compile(r"^\d{4,}_")
_SHORT_NAME_MAX: Final = 40
_LABEL_MAX: Final = 20
#: A legal name longer than this would push the rest of a message past the channel's limit.
_ISSUER_NAME_MAX: Final = 120
_CONCEPT: Final = re.compile(r"^\s*\((\d{1,3})_([^)]+)\)\s*(?:--\s*(.*))?$")
#: The tip mark that ends a concept, with the spaces before it (R-G59).
_TIP_MARK: Final = re.compile(r"\s*\[\+\d+(?:\.\d{2})?\s+DE\s+PROPINA\]\s*$", re.IGNORECASE)
#: The tail a book concept carries while its invoice is missing.
PENDING_TAIL: Final = "FACTURA PENDIENTE"
#: The pending mark in a book concept (also a typed ``__PENDING``), its separators before and a ``)`` after.
PENDING_MARK: Final = re.compile(
    r"(?<![\s\-_(])[\s\-_(]*(?<![^\W_])(?:FACTURA\s+)?(?:PENDIENTE|(?<=_)PENDING)(?!\w)\)?", re.IGNORECASE
)
#: The label of the photo that stands in for an invoice no PDF of which exists yet (D260).
PHOTO_LABEL: Final = "Foto del comprobante"
#: The mark of a hand row or folder, also ``PENDIENTE COMPROBANTE`` (E-D869); the link keeps the one above.
HAND_PENDING_MARK: Final = re.compile(
    r"(?<![\s\-_(])[\s\-_(]*(?<![^\W_])(?:FACTURA\s+)?(?:PENDIENTE(?:\s+COMPROBANTE)?|(?<=_)PENDING)(?!\w)\)?",
    re.IGNORECASE,
)
#: A hand row that waits for its invoice: ``__PENDING``, ``FACTURA PENDIENTE`` or ``PENDIENTE COMPROBANTE``
#: anywhere, a bare ``PENDIENTE`` only in a ``(NN_name)`` concept: a bank fee wording is not one (R-G70).
WAITS_FOR_INVOICE: Final = re.compile(
    r"^\s*\(\d{1,3}_.*?(?<![^\W_])(?:PENDIENTE|(?<=_)PENDING)(?!\w)"
    r"|(?<![^\W_])(?:FACTURA\s+PENDIENTE|PENDIENTE\s+COMPROBANTE|(?<=_)PENDING)(?!\w)",
    re.IGNORECASE | re.DOTALL,
)
_DATE_TEXT: Final = re.compile(r"^(\d{1,2})/(\d{1,2})/(\d{4})$")
_PAIR_FORMS: Final = (
    re.compile(r"^G-(\d{4})-(\d{1,2})-(\d{1,3})$"),
    re.compile(r"^(\d{4})-(\d{1,2})-(\d{1,3})$"),
)
_MONTH_FORM: Final = re.compile(r"^(\d{1,2})-(\d{1,3})$")
_NUMBER_ONLY: Final = re.compile(r"^(\d{1,3})$")


@dataclass(frozen=True)
class ParsedConcept:
    """The parts of a book concept the bot reads back: the payee's number and name, and the document."""

    nn: int
    name: str
    doc: str | None


#: A cancelled or trial expense a renumber took out of the month's count holds a number from here up (R-G8).
RETIRED_FROM: Final = 900


def nn_text(nn: int) -> str:
    """Return the payee number with two digits, or three past 99 (R-G8)."""
    return f"{nn:02d}"


def number_text(year: int, month: int, nn: int) -> str:
    """Return the expense number such as ``G-2026-11-14`` (R-G10)."""
    return f"G-{year}-{month:02d}-{nn_text(nn)}"


def _file_safe(text: str) -> str:
    clean = _CONTROL.sub("", text.replace("/", "-").replace("\\", "-"))
    return _SPACES.sub(" ", clean).strip()


def folder_name(nn: int, short_name: str, label: str = "") -> str:
    """Return the payee's folder name: ``14_Grifo Sur``, or ``13_Comida_Pan del Sur`` with a label (R-G9).

    The number is the payee's (R-G8). The short name and the label are made safe for a file name; a label
    with nothing left adds nothing.
    """
    word = _file_safe(label)
    name = _file_safe(short_name)
    return f"{nn_text(nn)}_{word}_{name}" if word else f"{nn_text(nn)}_{name}"


def pending_folder_name(name: str) -> str:
    """Return the name a folder the bot creates carries while its invoice is missing (E-D144)."""
    return f"{name} -- FACTURA PENDIENTE"


def short_name_of(name: str) -> str:
    """Return the part of a folder name after its first underscore."""
    return name.partition("_")[2]


def fold_name(text: str) -> str:
    """Return a name without accents and in one case, to compare two spellings of it."""
    decomposed = unicodedata.normalize("NFKD", text)
    return "".join(c for c in decomposed if not unicodedata.combining(c)).casefold()


def folder_key(name: str, labels: Collection[str] = ()) -> tuple[int, str] | None:
    """Return a folder's number and folded payee name, or None with no number (R-G8, R-G9).

    The pending ending and a leading category label (``13_Comida_Pan del Sur`` with the label ``Comida``) are
    left out of the name.
    """
    number = nn_prefix(name)
    if number is None:
        return None
    payee = HAND_PENDING_MARK.sub("", short_name_of(name))
    for label in labels:
        word = _file_safe(label)
        if word and payee.startswith(f"{word}_"):
            payee = payee[len(word) + 1 :]
            break
    return number, fold_name(payee)


def nn_prefix(name: str) -> int | None:
    """Return the number a folder name starts with, one to three digits, or None (R-G8).

    The two folders that hold receipts are never an expense folder, so they have no number (E-D882).
    """
    if name in _RECEIPT_FOLDERS:
        return None
    found = _NN_PREFIX.match(name)
    return int(found.group(1)) if found else None


def has_oversized_prefix(name: str) -> bool:
    """Say whether a folder name starts with four or more digits, which is never a payee number."""
    return _OVERSIZED_NN_PREFIX.match(name) is not None


def _clean(text: str, limit: int) -> str:
    """Remove control and invisible characters (zero-width, bidi), collapse spaces, cut to ``limit``."""
    visible = "".join(ch for ch in text if unicodedata.category(ch) != "Cf")
    spaced = " ".join(_CONTROL.sub("", visible).split())
    return spaced[:limit].rstrip()


def clean_short_name(text: str) -> str | None:
    """Return a payee's short name as a folder may carry it, or None if nothing usable is left (D10).

    Parentheses are refused so the book concept ``(NN_name)`` reads back to the same name (R-G17).
    """
    cleaned = _clean(" ".join(text.split()), _SHORT_NAME_MAX)  # a typed line break parts two words
    if not cleaned or "(" in cleaned or ")" in cleaned:
        return None
    return cleaned


def clean_issuer_name(text: str) -> str:
    """Return a receipt's issuer name as a message may carry it: one line, cut, maybe empty (R-G60).

    The name comes from a photo, a link or an XML, so it is never shown as it was read.
    """
    return _clean(" ".join(text.split()), _ISSUER_NAME_MAX)  # a line break parts two words


def clean_label(text: str) -> str:
    """Return a document label as a file name may carry it (D10).

    Leading dots go, so a label never makes a hidden file name.
    """
    return _clean(text, _LABEL_MAX).lstrip(". ")


def tip_mark(tip: Decimal) -> str:
    """Return the mark of a confirmed tip, ``[+3 DE PROPINA]`` or ``[+2.50 DE PROPINA]`` (R-G59)."""
    amount = f"{tip:.0f}" if tip == tip.to_integral_value() else f"{tip:.2f}"
    return f"[+{amount} DE PROPINA]"


def concept(folder: str, invoice_state: InvoiceState, doc: str | None, tip: Decimal | None = None) -> str:
    """Return the book concept ``(14_Grifo Sur) -- F001-123`` or its pending or no-invoice form (R-G15).

    A confirmed ``tip`` adds its mark at the end of every form (R-G59).
    """
    if invoice_state == "filed":
        tail = doc or ""
    elif invoice_state == "missing":
        tail = PENDING_TAIL
    else:
        tail = "SIN FACTURA"
    mark = "" if tip is None else f" {tip_mark(tip)}"
    return f"({folder}) -- {tail}{mark}"


def linked_concept(old: str, docs: Sequence[str]) -> str:
    """Return ``old`` with its pending mark replaced by the sorted ``docs`` of its link (R-9.16)."""
    found = PENDING_MARK.search(old)
    if found is None:
        return old
    joined = ", ".join(sorted(docs))
    prefix = old[: found.start()]
    suffix = old[found.end() :]
    if prefix.rstrip(" -_(").endswith(joined):  # a hand row that already cites the document
        return prefix.rstrip(" -_") + suffix
    if not prefix.strip():
        return f"{joined}{suffix}"
    has_open_paren = prefix.count("(") > prefix.count(")")
    closing = ")" if found.group(0).endswith(")") and has_open_paren else ""
    return f"{prefix} -- {joined}{closing}{suffix}"


def parse_concept(text: str) -> ParsedConcept | None:
    """Read a book concept back: number, name, and the document without spaces in capitals (R-G17).

    A tip mark at the end is not part of the document (R-G59).
    """
    found = _CONCEPT.match(text)
    if found is None:
        return None
    doc = "".join(_TIP_MARK.sub("", found.group(3) or "").split()).upper()
    return ParsedConcept(int(found.group(1)), found.group(2), doc or None)


def date_text(day: date) -> str:
    """Return a date as ``04/11/2026``."""
    return day.strftime("%d/%m/%Y")


def parse_date_text(text: str) -> date | None:
    """Read ``d/m/yyyy`` or ``dd/mm/yyyy``; None when it is not a real date."""
    found = _DATE_TEXT.match(text.strip())
    if found is None:
        return None
    try:
        return date(int(found.group(3)), int(found.group(2)), int(found.group(1)))
    except ValueError:
        return None


def money(amount: Decimal, currency: str) -> str:
    """Return an amount as ``S/ 1,200.00`` or ``USD 1,200.00``."""
    return f"{_SYMBOLS[currency]} {amount:,.2f}"


def doc_text(serie: str, numero: str) -> str:
    """Return a document's number as ``F001-123``."""
    return f"{serie}-{numero}"


def doc_key(doc: str) -> str:
    """Return the document with the number's leading zeros stripped (``F001-000123`` -> ``F001-123``)."""
    serie, dash, numero = doc.partition("-")
    if not dash:
        return doc
    return f"{serie}-{numero.lstrip('0') or '0'}"


def invoice_file_name(kind: str, doc: str) -> str:
    """Return the file name of a filed invoice, ``Factura_F001-123.pdf`` (R-G14)."""
    return f"{kind}_{doc}.pdf"


def photo_file_name(doc: str, place: int, ext: str) -> str:
    """Return the file name of a receipt's photo: ``Foto_F001-123.jpg``, then ``_2``, ``_3`` (R-G10, E-D882).

    ``place`` counts the receipt's photos from 1.
    """
    return f"Foto_{doc}{'' if place == 1 else f'_{place}'}.{ext}"


_KIND_PREFIX = re.compile(r"[^\W\d_]+_(?=[A-Z][A-Z0-9]*-[0-9])")


def bot_file_stem(name: str) -> str:
    """Return a file name less its extension and the kind prefix ``invoice_file_name`` writes (R-G72)."""
    stem = name.rsplit(".", 1)[0] if "." in name.strip(".") else name
    found = _KIND_PREFIX.match(stem)
    rest = stem[found.end() :] if found else stem
    return rest.strip() or name


#: How a proof's file name starts, by the direction of its money.
PROOF_PREFIXES = {"out": "Pago_", "in": "Devolucion_"}


def proof_file_name(pp: int, ext: str, direction: str = "out") -> str:
    """Return the file name of a proof, ``Pago_01.jpg`` or ``Devolucion_01.jpg`` (R-G14, R-Q16)."""
    return f"{PROOF_PREFIXES[direction]}{pp:02d}.{ext}"


def number_query(text: str, today: date) -> tuple[int, int, int] | None:
    """Read an expense number typed in full or short, filling the year and month from ``today`` (R-G22)."""
    typed = text.strip().upper()
    parts: tuple[int, int, int]
    if full := next((m for form in _PAIR_FORMS if (m := form.match(typed))), None):
        parts = (int(full.group(1)), int(full.group(2)), int(full.group(3)))
    elif month_form := _MONTH_FORM.match(typed):
        parts = (today.year, int(month_form.group(1)), int(month_form.group(2)))
    elif only := _NUMBER_ONLY.match(typed):
        parts = (today.year, today.month, int(only.group(1)))
    else:
        return None
    return parts if 1 <= parts[1] <= _MAX_MONTH and parts[2] >= 1 else None


def month_of(received_at: datetime, tz: ZoneInfo) -> tuple[int, int]:
    """Return the local year and month of a moment (E-D007)."""
    local = received_at.astimezone(tz)
    return local.year, local.month
