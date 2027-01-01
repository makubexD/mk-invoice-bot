"""Reads a payment proof's text and an invoice's number; a help, never a gate (R-G4, R-G13, E-D045)."""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from typing import Final, Literal

from invoicebot.modules.expenses.names import doc_text, parse_date_text

#: The column holding an invoice's total is ``numeric(12,2)``: a total from a file must fit it.
_TOTAL_LIMIT: Final = Decimal("1e10")
_CENT: Final = Decimal("0.01")


def usable_total(total: Decimal | None) -> Decimal | None:
    """Return ``total`` when it is a positive amount of at most two decimals the column holds, else None.

    A file's total is a help, never a gate: one that does not fit counts as unread, so the total is asked.
    """
    if total is None or not 0 < total < _TOTAL_LIMIT or total != total.quantize(_CENT):
        return None
    return total


# A comma that is not a thousands separator ("S/ 15,50", "S/ 12,3456", "S/ 1234,567") is matched as money
# too, so it can be told apart: it is never read as 15, 12345 or 1234. A "$" glued to one or two letters, or
# after a country's code, is another country's dollar ("CA$21.20", "CAD $21.20"): it is not read as US ones.
# shortcut: a code after the amount ("$21.20 CAD"), or two spaces before the "$", is not seen.
_MONEY: Final = re.compile(
    r"(S/\.?|US\$|(?<!\bA)U\$|USD|(?<!\b[A-Z])(?<!\b[A-Z]{2})"
    r"(?<!\b(?:CAD|AUD|NZD|HKD|SGD|MXN))(?<!\b(?:CAD|AUD|NZD|HKD|SGD|MXN)\s)(?<!\b(?:CA|AU|NZ|HK|SG|MX)\s)\$)"
    r"\s*(\d{1,3}(?:,\d{3})+(?:\.\d+)?|\d+(?:\.\d+)?)(,\d+)?(?!\d)",
    re.IGNORECASE,
)
# A whole word (a currency may follow glued): "subtotal", "sub total" and "sub-total" are not the total.
_AMOUNT_LABEL: Final = re.compile(r"(?<!sub)(?<!sub )(?<!sub-)\b(?:monto|importe|total)(?=\b|s/|us\$|usd|\$)")
# Thousands set apart by a space ("S/ 1 234.50"): the first group alone is never the amount.
_SPACED_THOUSANDS: Final = re.compile(r"[ \t\u00a0\u202f][0-9]{3}(?![0-9])")
# A number with two decimals, whatever stands around it ("Total 21.20", "21.20 USD"): no part of a date, an
# hour, a longer number, a rate of more decimals or a percentage. A label's colon may touch it
# ("Total:21.20").
# shortcut: a bare number with a decimal comma, one decimal or none ("303,50", "303.5", "310") is not seen
# (E-D885 states the two-decimal rule).
_TWO_DECIMALS: Final = re.compile(
    r"(?<![\d.,/])(?<!\d:)((?:\d{1,3}(?:,\d{3})+|\d+)\.\d{2})(?![\d/:]|\.\d|\s?%)"
)
_DATE: Final = re.compile(
    r"\b(\d{1,2})/(\d{1,2})/(\d{4})\b|\b(\d{1,2})\s+(?:de\s+)?([a-z]{3,10})\.?\s+(?:del?\s+)?(\d{4})\b"
    r"|\b([a-z]{3,10})\.?\s+(\d{1,2}),\s*(\d{4})\b"  # "December 15, 2026", as a receipt from abroad prints it
)
# Each month by its short and full names, Spanish and English; the text is folded first, so no accents.
_MONTH_NAMES: Final = (
    ("ene", "enero", "jan", "january"),
    ("feb", "febrero", "february"),
    ("mar", "marzo", "march"),
    ("abr", "abril", "apr", "april"),
    ("may", "mayo"),
    ("jun", "junio", "june"),
    ("jul", "julio", "july"),
    ("ago", "agosto", "aug", "august"),
    ("set", "sep", "sept", "setiembre", "septiembre", "september"),
    ("oct", "octubre", "october"),
    ("nov", "noviembre", "november"),
    ("dic", "diciembre", "dec", "december"),
)
_MONTHS: Final = {name: number for number, names in enumerate(_MONTH_NAMES, start=1) for name in names}
# "Para" labels a payee only on its own, before a colon or before a column gap of two spaces:
# "Para pagar el recibo" is a sentence.
_PAYEE_LABEL: Final = re.compile(
    r"^\s*(?:(?:destinatario|beneficiario|enviado a|a nombre de)\b|para(?=\s*:|\s*$|\s{2,}\S))\s*:?\s*(.*)$",
    re.IGNORECASE,
)
_PAYEE_MAX: Final = 60
_GROUP: Final = 3
# A typed amount: an optional currency, then thousands grouped by commas or not, cents after a point.
_TYPED_AMOUNT: Final = re.compile(
    r"(S/\.?|US\$|USD|\$)?\s*([0-9]{1,3}(?:,[0-9]{3}){1,2}|[0-9]{1,8})(\.[0-9]{1,2})?", re.IGNORECASE
)
_DAY_MONTH: Final = re.compile(r"[0-9]{1,2}/[0-9]{1,2}")
# A guía series (EG01, EV01) is no invoice. A series holds a digit ("F001"), so "fact - 5" or "BANK-2024" is
# no document; a number is never all zeros.
DOC: Final = re.compile(
    r"(?<![^\W_])(?!E[GV])([FBE](?=[A-Z0-9]{0,2}[0-9])[A-Z0-9]{3})\s*[-‐‑–—−]\s*(?!0+(?![^\W_]))0*([0-9]{1,8})(?![^\W_])"
)
# The number a receipt from abroad prints (R-G78), on its label's line or alone on the next one.
_RECEIPT_LABELS: Final = tuple(
    re.compile(rf"^\s*{word} number\b\s*[:#]?\s*(.*)$", re.IGNORECASE) for word in ("invoice", "receipt")
)
_RECEIPT_NO: Final = re.compile(r"(?=[A-Za-z-]*[0-9])[A-Za-z0-9](?:[A-Za-z0-9-]{2,38})[A-Za-z0-9]")
_DASHES: Final = re.compile(r"[‐‑–—−]")
_AMOUNT_PAID: Final = re.compile(r"\bamount paid\b", re.IGNORECASE)
_DATE_PAID: Final = re.compile(r"\bdate paid\b", re.IGNORECASE)


@dataclass(frozen=True)
class ProofReading:
    """What the rules found in a proof's text; each field is None when not found."""

    amount: Decimal | None
    currency: Literal["PEN", "USD"] | None
    paid_on: date | None
    payee: str | None
    #: The text shows another positive money than ``amount``: the one read may not be the one paid.
    other_amounts: bool = False
    #: The number of a receipt from a seller abroad (R-G78); None for any other proof.
    receipt_no: str | None = None
    #: The receipt shows an "Amount paid" above zero: it is a paid one, not an invoice still to pay (R-G80).
    paid: bool = False


def fold(text: str) -> str:
    """Lower-case a text and drop its accents."""
    decomposed = unicodedata.normalize("NFKD", text.casefold())
    return "".join(ch for ch in decomposed if not unicodedata.combining(ch))


class _DecimalComma(Exception):
    """A money written with a decimal comma: its cents are not read, so no other amount is taken."""


def _money_of(text: str) -> tuple[Decimal, Literal["PEN", "USD"]] | None:
    """Return the first money in a text.

    Raises:
        _DecimalComma: the first money has a decimal comma.
    """
    found = _MONEY.search(text)
    if found is None:
        return None
    if _cents_unread(found, text):
        raise _DecimalComma
    return Decimal(found.group(2).replace(",", "")), _currency_of(found)


def _cents_unread(found: re.Match[str], text: str) -> bool:
    """Whether a money's cents are not read: a decimal comma, or thousands set apart by a space."""
    spaced = (
        len(found.group(2)) <= _GROUP
        and found.group(2).isdigit()
        and _SPACED_THOUSANDS.match(text, found.end())
    )
    return bool(found.group(3) or spaced)


def _currency_of(found: re.Match[str]) -> Literal["PEN", "USD"]:
    return "PEN" if found.group(1).upper().startswith("S/") else "USD"


def _read_amount(text: str) -> tuple[Decimal, Literal["PEN", "USD"]] | None:
    """Return the money on or after a labelled line, else the only money in the text.

    None when that money has a decimal comma: the amount is asked, not taken from another line.
    """
    try:
        return _labelled_or_only_money(text)
    except _DecimalComma:
        return None


def _money_at(lines: list[str], index: int) -> tuple[Decimal, Literal["PEN", "USD"]] | None:
    """Return the first money of a label's line, else of the next one."""
    return _money_of(lines[index]) or (_money_of(lines[index + 1]) if index + 1 < len(lines) else None)


def _labelled_or_only_money(text: str) -> tuple[Decimal, Literal["PEN", "USD"]] | None:
    lines = text.splitlines()
    for index, line in enumerate(lines):
        if _AMOUNT_LABEL.search(fold(line)):
            nearby = _money_at(lines, index)
            if nearby is not None and nearby[0] > 0:  # a "Total S/ 0.00" ahead of the real total is skipped
                return nearby
    if len(_MONEY.findall(text)) == 1:
        return _money_of(text)
    return None


def _other_amounts(text: str, money: tuple[Decimal, Literal["PEN", "USD"]]) -> bool:
    """Whether the text shows another amount than ``money``; a zero is none.

    Another one is a money of another value or currency, a money whose cents are not read, or a number with
    two decimals and no currency before it ("Total 21.20", "21.20 USD").
    """
    for found in _MONEY.finditer(text):
        if _cents_unread(found, text):
            return True
        value = Decimal(found.group(2).replace(",", ""))
        if value != 0 and (value, _currency_of(found)) != money:
            return True
    return any(Decimal(bare.replace(",", "")) not in (0, money[0]) for bare in _TWO_DECIMALS.findall(text))


#: A year before this is a slip or a misread; "01/01/0001" would not read back from the book.
_FIRST_YEAR = 2000
#: How far back a typed ``dd/mm`` looks for a year that has that day: ``29/02`` needs up to four.
_DAY_MONTH_YEARS_BACK = 4


def _read_date(text: str, today: date, *, month_named: bool = False) -> date | None:
    """Return the first past date of the text from the year 2000 on, None when every one is in the future.

    A future date (a due date is common on a proof) is passed over for a later past one. ``month_named``
    passes over the dates in digits too.
    """
    for found in _DATE.finditer(fold(text)):
        day, month, year, day2, name2, year2, name3, day3, year3 = found.groups()
        if year and month_named:
            continue
        try:
            if year:
                paid_on = date(int(year), int(month), int(day))
            else:
                paid_on = date(int(year2 or year3), _MONTHS[name2 or name3], int(day2 or day3))
        except (KeyError, ValueError):
            continue
        if paid_on.year < _FIRST_YEAR:
            continue  # an old or misread year is no payment date: the next one, or the person, is asked
        if paid_on <= today:
            return paid_on
    return None


def _read_payee(text: str) -> str | None:
    """Return the text after a payee label, on its line or the next non-empty one."""
    lines = text.splitlines()
    for index, line in enumerate(lines):
        labelled = _PAYEE_LABEL.match(line)
        if labelled is None:
            continue
        value = labelled.group(1).strip() or next(
            (later.strip() for later in lines[index + 1 :] if later.strip()), ""
        )
        return value[:_PAYEE_MAX].strip() or None
    return None


def _read_receipt_no(text: str) -> str | None:
    """Return the number of a receipt from abroad, the invoice's before the receipt's (R-G78).

    None when the text holds a Peruvian document number: that proof is about an invoice SUNAT knows.
    """
    if DOC.search(text.upper()) is not None:
        return None
    lines = text.splitlines()
    for label in _RECEIPT_LABELS:
        for index, line in enumerate(lines):
            labelled = label.match(line)
            if labelled is None:
                continue
            value = labelled.group(1).strip() or (lines[index + 1].strip() if index + 1 < len(lines) else "")
            value = _DASHES.sub("-", value)
            if _RECEIPT_NO.fullmatch(value) is not None:
                return value
    return None


def _has_digit(text: str) -> bool:
    return any(ch.isdigit() for ch in text)


def _after_label(lines: list[str], index: int, end: int, value: re.Pattern[str]) -> str | None:
    """Return the text after a label that ends at ``end``: the rest of its line, else the next line with text.

    None when that next line holds several of ``value``: a row of columns does not say which is the label's.
    """
    rest = lines[index][end:]
    if _has_digit(rest):
        return rest
    below = next((lines[later] for later in range(index + 1, len(lines)) if lines[later].strip()), "")
    return below if len(value.findall(fold(below))) <= 1 else None


def _receipt_date(text: str, today: date) -> date | None:
    """Return the "Date paid" of a receipt from abroad, else its first past date (R-G78).

    Only a date that names its month: "12/05/2026" is December there and May here, so it is asked.
    """
    lines = text.splitlines()
    for index, line in enumerate(lines):
        if (label := _DATE_PAID.search(line)) is None:
            continue
        value = _after_label(lines, index, label.end(), _DATE)
        if value is None:
            return None
        if _has_digit(value):
            return _read_date(value, today, month_named=True)
    return _read_date(text, today, month_named=True)


def _amount_paid(text: str) -> tuple[Decimal, Literal["PEN", "USD"]] | None:
    """Return the "Amount paid" of a receipt from abroad, its last total; None with no such line above zero.

    It is the money after the label, on its line or alone on the next one: a line may hold other totals.

    Raises:
        _DecimalComma: its cents are not read.
    """
    lines = text.splitlines()
    for index, line in enumerate(lines):
        if (label := _AMOUNT_PAID.search(line)) is not None:
            money = _money_of(_after_label(lines, index, label.end(), _MONEY) or "")
            if money is not None and money[0] > 0:
                return money
    return None


def read_proof(text: str, today: date) -> ProofReading:
    """Read amount, currency, date and payee from a payment proof's text (R-G4).

    A receipt from abroad gives its number too, and its "Amount paid" is the amount, whatever other amounts
    it shows (R-G78).
    """
    receipt_no = _read_receipt_no(text)
    try:
        paid = None if receipt_no is None else _amount_paid(text)
        money = paid or _read_amount(text)
    except _DecimalComma:
        paid = money = None
    if money is not None and typed_amount(str(money[0])) is None:
        money = None  # an amount nobody could type cannot be stored either: it is asked (GA-004)
    return ProofReading(
        amount=money[0] if money else None,
        currency=money[1] if money else None,
        paid_on=_read_date(text, today) if receipt_no is None else _receipt_date(text, today),
        payee=_read_payee(text),
        other_amounts=money is not None and paid is None and _other_amounts(text, money),
        receipt_no=receipt_no,
        paid=paid is not None,
    )


def typed_amount(text: str) -> tuple[Decimal, Literal["PEN", "USD"] | None] | None:
    """Return a typed amount and its currency (None when no symbol), or None when it is not an amount."""
    found = _TYPED_AMOUNT.fullmatch(unicodedata.normalize("NFKC", text).strip())
    if found is None:
        return None
    amount = Decimal(found[2].replace(",", "") + (found[3] or ""))
    if amount <= 0:
        return None
    if found[1] is None:
        return amount, None
    return amount, "PEN" if found[1].upper().startswith("S/") else "USD"


def typed_date(text: str, today: date) -> date | None:
    """Return a typed ``dd/mm/yyyy``, or ``dd/mm`` as its last past one; None when not a past day.

    A ``dd/mm`` looks back up to ``_DAY_MONTH_YEARS_BACK`` years, so ``29/02`` finds the last leap year.
    """
    bare = unicodedata.normalize("NFKC", text).strip()
    if not _DAY_MONTH.fullmatch(bare):
        day = parse_date_text(bare)
        return day if day is not None and day.year >= _FIRST_YEAR and day <= today else None
    for years_back in range(_DAY_MONTH_YEARS_BACK + 1):
        found = parse_date_text(f"{bare}/{today.year - years_back}")
        if found is not None and found <= today:
            return found
    return None


def _doc_in(text: str) -> tuple[Literal["factura", "boleta"], str] | None:
    """Return the kind and number of the first series-number pair in a text."""
    found = DOC.search(text.upper())
    if found is None:
        return None
    kind: Literal["factura", "boleta"] = "boleta" if found.group(1).startswith(("B", "EB")) else "factura"
    return kind, doc_text(found.group(1), found.group(2))


def doc_from_name(name: str) -> tuple[Literal["factura", "boleta"], str] | None:
    """Return the invoice's kind and number from its file name (R-G13)."""
    return _doc_in(name)


def doc_from_text(text: str) -> tuple[Literal["factura", "boleta"], str] | None:
    """Return the invoice's kind and number from the PDF's text (R-G13)."""
    return _doc_in(text)
