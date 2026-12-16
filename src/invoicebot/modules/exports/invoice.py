"""Compares an export invoice with the agreed proforma: ``✓``, ``✗`` or ``?`` (R-E24). Pure.

An XML states each fact; a PDF or a photo only gives text, searched row by row.
"""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Sequence
from dataclasses import dataclass
from decimal import ROUND_HALF_UP, Decimal

from invoicebot.kernel import export_amounts
from invoicebot.kernel.files import FileText, InvoiceLine
from invoicebot.modules.exports import checks, records
from invoicebot.modules.exports.unit import code

# shortcut: SOL's usual wording; no real export invoice PDF was at hand. An XML does not need it.
_CURRENCY_WORDS = {
    "USD": r"D[OÓ]LAR|US\$|\bUSD\b",
    "PEN": r"\bSOLES\b|S/|\bPEN\b",
    "EUR": r"\bEUROS?\b|€|\bEUR\b",
}
#: A number that is not part of a word, with or without thousands commas.
_NUMBER = r"(?<![A-Z0-9.,])(?:[0-9]{1,3}(?:,[0-9]{3})+|[0-9]+)(?:\.[0-9]+)?(?![A-Z0-9])"
#: A total, where the other notation (``3.000,50``, ``3000,50``, ``3.000``) is asked, never read as another
#: amount. A line's quantity is not held to this: it is only compared, and ``12.500`` kg is written so.
_TOTAL_NUMBER = rf"(?![1-9][0-9]{{0,2}}\.[0-9]{{3}}(?![0-9])){_NUMBER}(?![.,][0-9])"
_TOTAL = re.compile(rf"IMPORTE\s+TOTAL[^0-9\n]{{0,20}}({_TOTAL_NUMBER})")
_DOC = re.compile(r"(?<![A-Z0-9])(E001|F[A-Z0-9]{3}) ?- ?(?:N[°º] ?)?([0-9]{1,8})(?![0-9])")
#: What ``exports_files.total`` holds; a larger number read from a text is no total.
_TOTAL_LIMIT = Decimal(10**10)
_CENT = Decimal("0.01")


@dataclass(frozen=True, slots=True)
class Line:
    """One line of the agreed proforma; no ``amount`` when it was never priced."""

    quantity: Decimal
    amount: Decimal | None


@dataclass(frozen=True, slots=True)
class Wanted:
    """What the invoice must say."""

    tax_id: str | None
    currency: str
    total: Decimal
    lines: tuple[Line, ...]


@dataclass(frozen=True, slots=True)
class Result:
    """The marks of one document; ``lines`` follows the proforma's lines.

    ``count`` is the number of lines an XML holds when it is not the proforma's.
    """

    tax_id: checks.Mark
    currency: checks.Mark
    total: checks.Mark
    lines: tuple[checks.Mark, ...]
    count: int | None = None

    @property
    def ok(self) -> bool:
        """Whether everything is ``✓``."""
        marks = (self.tax_id, self.currency, self.total, *self.lines)
        return self.count is None and all(mark == "✓" for mark in marks)


def _same(read: object, wanted: object) -> checks.Mark:
    if read is None or wanted is None:
        return "?"
    return "✓" if read == wanted else "✗"


def _number(text: str) -> Decimal:
    return Decimal(text.replace(",", ""))


def _taken(wanted: Line, lines: list[InvoiceLine]) -> checks.Mark:
    """``✓`` when one XML line not yet taken has this quantity and amount, which is then taken."""
    for found in lines:
        if (found.quantity, found.amount) == (wanted.quantity, wanted.amount):
            lines.remove(found)
            return "✓"
    return "✗"


def _from_xml(read: FileText, wanted: Wanted) -> Result:
    left = list(read.lines)
    buyer = None if read.buyer is None else code(read.buyer)
    return Result(
        tax_id=_same(buyer, None if wanted.tax_id is None else code(wanted.tax_id)),
        currency=_same(read.stated_currency, wanted.currency),
        total=_same(read.stated_total, wanted.total),
        lines=tuple(_taken(line, left) if read.lines else "?" for line in wanted.lines),
        count=len(read.lines) if read.lines and len(read.lines) != len(wanted.lines) else None,
    )


def _currency(upper: str, currency: str) -> checks.Mark:
    """The "Moneda" rows decide; without one, any mention in the text."""
    named = "\n".join(row for row in upper.splitlines() if "MONEDA" in row) or upper
    found = {name for name, words in _CURRENCY_WORDS.items() if re.search(words, named)}
    if not found:
        return "?"
    return "✓" if currency in found else "✗"


def _rows(wanted: Sequence[Line], upper: str) -> tuple[checks.Mark, ...]:
    """``✓`` for each line whose quantity and amount are on one row that no earlier line took."""
    rows = [[_number(found) for found in re.findall(_NUMBER, row)] for row in upper.splitlines()]
    marks: list[checks.Mark] = []
    for line in wanted:
        if line.amount is None:
            marks.append("?")
            continue
        pair = [line.quantity, line.amount]
        found = next((row for row in rows if _holds(row, pair)), None)
        marks.append("✗" if found is None else "✓")
        if found is not None:
            rows.remove(found)
    return tuple(marks)


def _holds(row: Sequence[Decimal], pair: Sequence[Decimal]) -> bool:
    """Whether ``row`` has both numbers; two equal ones must be written twice."""
    return all(row.count(value) >= pair.count(value) for value in pair)


def _from_text(text: str, wanted: Wanted) -> Result:
    upper = text.upper()
    tax_id: checks.Mark = "?"
    if wanted.tax_id is not None:
        [found] = checks.compare(upper, {"tax_id": wanted.tax_id})
        tax_id = found.mark
    return Result(
        tax_id=tax_id,
        currency=_currency(upper, wanted.currency),
        total=_same(total_read(FileText(text)), wanted.total),
        lines=_rows(wanted.lines, upper),
    )


def check(read: FileText, wanted: Wanted) -> Result:
    """Check a document; one with no text is an XML, or a photo that gave nothing (all ``?``)."""
    return _from_text(read.text, wanted) if read.text.strip() else _from_xml(read, wanted)


def number_read(read: FileText) -> str | None:
    """The invoice's number, as ``E001-12``, or None."""
    if read.doc is not None:
        return read.doc
    found = _DOC.search(read.text.upper())
    return f"{found[1]}-{found[2]}" if found else None


def _in_cents(total: Decimal) -> Decimal | None:
    """``total`` as the cents column keeps it, or None when that would not fit."""
    if not -_TOTAL_LIMIT < total < _TOTAL_LIMIT:
        return None
    cents = total.quantize(_CENT, ROUND_HALF_UP)
    return cents if -_TOTAL_LIMIT < cents < _TOTAL_LIMIT else None


def total_read(read: FileText) -> Decimal | None:
    """The invoice's total, or None."""
    total = read.stated_total
    if total is None and (found := _TOTAL.search(read.text.upper())) is not None:
        total = _number(found[1])
    return None if total is None else _in_cents(total)


def typed_total(text: str) -> Decimal | None:
    """A total a person typed, as ``3,000.00``; None when it is not one."""
    text = unicodedata.normalize("NFKC", text)  # full-width digits are digits
    if re.fullmatch(_TOTAL_NUMBER, text.strip()) is None:
        return None
    cents = _in_cents(_number(text.strip()))
    return cents if cents is not None and cents > 0 else None


def waiting_totals(filed: Sequence[records.File], total: Decimal) -> list[records.File]:
    """The typed totals the admin must confirm before invoices less notes may stand for ``total``.

    Empty when no counted file has one, or when the sum does not match anyway (R-E25).
    """
    issued = [f for f in filed if f.kind in ("invoice", export_amounts.NOTE)]
    counted = export_amounts.counted(issued)
    if any(f.total is None for f in counted):
        return []
    net = export_amounts.net_of((f.kind, f.doc or "", f.total or Decimal(0)) for f in counted)
    return [f for f in counted if f.typed_unconfirmed] if net == total else []
