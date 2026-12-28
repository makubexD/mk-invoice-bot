"""Reads an invoice or a guía from a PDF's text, with no XML to pair it with (R-9.16)."""

from __future__ import annotations

import re
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from typing import Final, Literal

from invoicebot.modules.expenses import reading
from invoicebot.modules.expenses.names import doc_text

#: A Peruvian RUC: eleven digits starting with 10, 15, 17 or 20, never part of a longer number.
_RUC: Final = re.compile(r"(?<!\d)(?:10|15|17|20)\d{9}(?!\d)")
#: Eleven digits split by spaces, dots or hyphens: a RUC-like group (R-9.16).
_SPLIT_RUC: Final = re.compile(r"(?<![\d.])(?=(\d(?:[ .\-]?\d){10}(?!\d)(?!\.\d)))")
#: A guía's series and number: ``EG01-0000123`` reads as ``EG01-123``.
_GUIA_NUMBER: Final = re.compile(r"\b(E[GV]\d{2}|[TV]\d{3})\s*-\s*(\d{1,8})\b")
#: A series line alone followed directly by a digits-only line: joined into ``SERIES-NUMBER`` (R-9.16).
_SPLIT_NUMBER: Final = re.compile(
    r"^[ \t]*(?!E[GV])([FBE](?=[A-Z0-9]{0,2}[0-9])[A-Z0-9]{3})[ \t]*\n"
    r"[ \t]*(?:[-‐‑–—−][ \t]*|N[°º]\.?[ \t]*)?(\d{1,8})[ \t]*$",
    re.MULTILINE,
)
#: A title line that is only a series-number's digits, with an optional dash or ``N°`` prefix (R-9.16).
_DIGITS_LINE: Final = re.compile(r"^[ \t]*(?:[-‐‑–—−][ \t]*|N[°º]\.?[ \t]*)?\d{1,8}[ \t]*$")
#: How many non-blank lines make a PDF's title.
_TITLE_LINES: Final = 8
#: How far down a PDF a document-word line may start the title when the issuer block comes first.
_TITLE_SEARCH_LINES: Final = 16
#: Folded words of a line before the document word that make it another document's, never the invoice's.
_OTHER_DOC_WORD: Final = re.compile(
    r"\b(?:proforma|cotizacion|constancia|orden|nota de venta|documento|se emitira|pagado|guia|percepcion"
    r"|retencion|comprobante|recibo|letra|pedido|liquidacion|pre-cuenta|estado de cuenta|o/c|presupuesto"
    r"|ticket|o\.s\.|oc|anulad\w*|baja|quotation|purchase|cobranza|voucher|pago|concepto)\b"
)
#: Another document's series and number (``P001-45``, ``R001-9``, ``EG01-55``): no issuer block holds one.
_SERIES_SHAPE: Final = re.compile(r"\b[A-Z](?=[A-Z0-9]{0,2}\d)[A-Z0-9]{3}\s*-\s*\d{1,8}\b")
#: Folded words of an issuer block's contact line, which may carry a colon and digits.
_CONTACT_LINE: Final = re.compile(r"\b(?:ruc|telefonos?|telf?|cel|celular|correo|email|e-mail|web|www)\b|@")
#: A run of four or more digits: no issuer name or address line holds one.
_LONG_DIGITS: Final = re.compile(r"\d{4}")
#: The folded phrases that mark a text as a credit or debit note, as whole words.
_CREDIT_NOTE_PHRASE: Final = re.compile(
    r"\b(?:nota de credito|nota credito|nota de debito|nota debito|documento que modifica)\b"
)
#: A credit or debit note's series starts with one of these.
_CREDIT_NOTE_SERIES: Final = ("FC", "FD", "BC", "BD")
#: The folded phrase that marks a title as a guía, as whole words.
_GUIA_TITLE: Final = re.compile(r"\b(?:guia de remision|guia remision)\b")
#: Folded invoice words, as whole words: a guía title with one anywhere is ambiguous.
_INVOICE_WORD: Final = re.compile(r"\b(?:factura|boleta)\b")
#: The folded word ``serie``: a series apart from its number, so a title code may be another document.
_SPELLED_NUMBER: Final = re.compile(r"\bserie\b")
#: A folded line that is only a document's word: where a title starts when the issuer block comes first.
_TITLE_WORD_LINE: Final = re.compile(r"(?:factura|boleta)(?: de venta)? electronica")
#: A bare amount on a total line, as ``reading`` reads it once a symbol is put before it.
_BARE_MONEY: Final = re.compile(r"\d{1,3}(?:,\d{3})*\.\d{2}|\d+\.\d{2}")
#: The folded word that names a factura, as a whole word.
_FACTURA_WORD: Final = re.compile(r"\bfactura\b")
#: The folded word that names a boleta, as a whole word.
_BOLETA_WORD: Final = re.compile(r"\bboleta\b")
#: The folded English word that names an invoice, as a whole word (R-9.16).
_INVOICE_ENGLISH: Final = re.compile(r"\binvoice\b")
#: A title line naming its document as another document: never the invoice's number.
_RELATED_DOC: Final = re.compile(r"\b(?:anticipo|relacionad|referencia|modifica)\w*")
#: A money shape inside a split RUC group: the group is not a RUC-like group then.
_MONEY_SHAPE: Final = re.compile(r"\d+\.\d{2}(?!\d)")
#: A folded word that keeps the RUC on its line from being the issuer.
_ISSUER_FORBIDDEN: Final = re.compile(
    r"\b(?:transportista|transporte|transportes|cliente|adquiriente|ose"
    r"|proveedor\s+de\s+servicios\s+electronicos)\b"
)
#: Folded words of a PSE or authorization line: its RUC counts but is never a party RUC.
_PSE_AUTHORIZATION: Final = re.compile(r"\b(?:pse|autorizado|resolucion)\b")
#: A guía title naming its transportista is refused.
_GUIA_TRANSPORTISTA: Final = re.compile(r"\btransportista\b")
#: The guía title's own wording, whose ``remitente`` is not a related-document mark.
_GUIA_TITLE_REMITENTE: Final = re.compile(r"\bguia\s+(?:de\s+)?remision\s+(?:electronica\s+)?remitente\b")
#: A guía title line naming a related document or a remitente refuses its number.
_GUIA_RELATED_LINE: Final = re.compile(r"\b(?:anticipo|relacionad|referencia|modifica)\w*|\bremitente\b")
#: The labels that name the total, as whole folded phrases and never after ``sub``.
_TOTAL_LABEL: Final = re.compile(
    r"(?<!sub)(?<!sub )(?<!sub-)\b(?:importe total|total a pagar|importe a pagar|total general)\b"
)
#: Labels that are no candidate when any line holds a deduction.
_PAY_TOTAL_LABELS: Final = frozenset({"total a pagar", "importe a pagar"})
#: Folded words of a deduction line that restrict which total labels are candidates.
_DEDUCTION: Final = re.compile(r"\b(?:detrac\w*|retenc\w*|percep\w*|anticipo\w*|neto\b)")
#: A folded line naming a total under any label (never ``sub total``): it competes when it holds a money.
_TOTAL_WORD: Final = re.compile(r"(?<!sub)(?<!sub )(?<!sub-)\b(?:total|importe|monto)\b")
#: Words that keep a line from competing even when it names a total: a deduction, a part or a tax line.
_NOT_COMPETING: Final = re.compile(
    r"\b(?:op\.|gravad\w*|inafect\w*|exonerad\w*|gratuit\w*|isc\b|detrac\w*|detraid\w*|anticipo\w*"
    r"|descuento\w*|percep\w*|percibid\w*|retenc\w*|retenid\w*|cuotas?\b|pendiente\b|saldo\b)"
)
#: Folded words that mark a line as something else than the total, matched whole.
_NOT_TOTAL: Final = re.compile(
    r"\b(?:op\.|gravad\w*|inafect\w*|exonerad\w*|gratuit\w*|igv\b|isc\b|detrac\w*|anticipo\w*"
    r"|descuento\w*|percep\w*|retenc\w*|cuota\b|pendiente\b"
    r"|retenid\w*|percibid\w*|detraid\w*|saldo\b|neto\b)"
)
#: The folded word ``igv``: a line with it competes when it holds a total word and a money.
_IGV_WORD: Final = re.compile(r"\bigv\b")
#: A plain tax line: ``total igv``, ``igv total`` or ``igv`` with an optional rate, then one money.
_PLAIN_TAX_LINE: Final = re.compile(
    r"(?:total\s+igv|igv\s+total|igv(?:\s+(?:\(\d+(?:\.\d+)?%\)|\d+(?:\.\d+)?%))?)"
    r"\s*:?\s*"
    r"(?:s/\.?|us\$|usd|\$)\s*(?:\d{1,3}(?:,\d{3})+(?:\.\d+)?|\d+(?:\.\d+)?)(?:,\d+)?",
    re.IGNORECASE,
)
#: A money with its symbol; its shape matches what ``reading`` reads.
_MONEY: Final = re.compile(
    r"(?:S/\.?|US\$|USD|\$)\s*(?P<amount>(?:\d{1,3}(?:,\d{3})+(?:\.\d+)?|\d+(?:\.\d+)?)(?:,\d+)?)(?!\d)",
    re.IGNORECASE,
)
#: A money-less amount on a total line: any two-or-more digit run refuses the whole read.
_BARE_AMOUNT: Final = re.compile(r"(?<!\d)\d{2,}(?!\d)")
#: A thousands separator written as an apostrophe, never read as money.
_APOSTROPHE_THOUSANDS: Final = re.compile(r"\d'\d{3}")
#: The text right after ``moneda`` and an optional colon, up to two spaces or the line end.
_MONEDA_VALUE: Final = re.compile(r"\bmoneda\b\s*:?\s*(.*?)(?=\s{2,}|$)")
_DOLARES: Final = re.compile(r"\b(?:dolares|dolar|dollars|dollar|usd)\b|(?<!\w)us\$(?!\w)")
_SOLES: Final = re.compile(r"\b(?:soles|sol|pen)\b")
#: A currency symbol in a folded text, with an amount after it or without one. A letter right before it
#: makes it none (``R$``, ``MESAS/12``) unless it spells dollars (``US$``, ``U$S``), and ``S/N`` is an
#: address with no number.
_DOLLAR_SIGN: Final = re.compile(r"(?<![a-z])(?:us?)?\$")
_SOL_SIGN: Final = re.compile(r"(?<![a-z])s/(?!\s*n\b)")
#: The start of a folded line that writes the amount in words: ``son``, then an optional colon (R-G58).
_WORDS_LINE: Final = re.compile(r"\s*son\b\s*:?")
#: The folded words of an item table's column header: a total word beside them names a column.
_COLUMN_WORDS: Final = re.compile(r"\b(?:cant|um|unid\w*|p\.\s*unit|descripcion|precio|valor)(?!\w)")
#: The column words found only in an item table's header, never in a summary label.
_TABLE_ONLY_WORDS: Final = frozenset({"cant", "um", "unid", "p.unit", "descripcion"})
#: A folded word of an item row that is a currency word, not an item's name.
_CURRENCY_WORDS: Final = frozenset({"sol", "soles", "pen", "usd", "dolares", "dolar"})
#: A run of letters long enough to be a word of an item's name.
_ITEM_WORD: Final = re.compile(r"[a-z]{3,}")
#: A header cell that is only ``importe`` or ``total`` and a currency sign with no amount.
_SIGN_HEADER_CELL: Final = re.compile(r"(?:importe|total)\s*(?:s/\.?|us\$|\$)")
#: What may come before a total label on its line: the amount in words, from ``son`` to its currency word.
_WORDS_PREFIX: Final = re.compile(
    r"son\b\s*:?\s*[a-z ,.\-]*?\s*\d{2}/100\s+(?:soles|sol|dolares|dolar|dollars|dollar)"
)
#: A real table header holds at least this many distinct column words; one is a label such as ``valor total``.
_HEADER_COLUMN_WORDS: Final = 2
#: An item row holds at least this many numbers (quantity, prices, amount).
_ITEM_ROW_NUMBERS: Final = 3
#: A whole number as written: digits with optional ``.`` or ``,`` groups.
_NUMBER_TOKEN: Final = re.compile(r"\d+(?:[.,]\d+)*")
#: A written amount with decimals, as an item row ends with.
_DECIMAL_AMOUNT: Final = re.compile(r"\d+[.,]\d{2}(?!\d)")
#: A date or a time: a line holding one is no item row.
_DATE_OR_TIME: Final = re.compile(r"\d{1,2}[/.-]\d{1,2}[/.-]\d{2,4}|\d{4}-\d{1,2}-\d{1,2}|\d{1,2}:\d{2}")
#: An item code line: zero-padded digits only.
_ITEM_CODE: Final = re.compile(r"0\d{2,}")
#: The cents of an amount in words, written as ``57/100``.
_WORDS_CENTS: Final = re.compile(r"(?<!\d)(\d{2})/100\b")


@dataclass(frozen=True)
class PdfInvoice:
    """What an invoice's PDF text gives: number, kind, issuer, total and currency."""

    doc: str
    kind: str
    issuer: str
    total: Decimal
    currency: Literal["PEN", "USD"]


@dataclass(frozen=True)
class PdfGuia:
    """A guía's number read from its PDF text."""

    number: str


@dataclass(frozen=True)
class PdfUnreadable:
    """Why a PDF's text could not be read: the first field that is missing."""

    field: str


def _title_split(text: str) -> tuple[str, str]:
    """Split ``text`` after the end of its eighth non-blank line (R-9.16)."""
    lines = text.splitlines(keepends=True)
    non_blank = 0
    for index, line in enumerate(lines):
        if not line.strip():
            continue
        non_blank += 1
        if non_blank == _TITLE_LINES:
            return "".join(lines[: index + 1]), "".join(lines[index + 1 :])
    return text, ""


def _join_split_number(text: str) -> str:
    """Join a title's lone series line and next-line number into ``SERIES-NUMBER`` (R-9.16)."""
    head, tail = _title_split(text)
    if any(reading.DOC.search(line.upper()) is not None for line in head.splitlines()):
        return text
    if sum(1 for line in head.splitlines() if _DIGITS_LINE.fullmatch(line)) != 1:
        return text
    return _SPLIT_NUMBER.sub(r"\1-\2", head, count=1) + tail


def _names_other_document(line: str) -> bool:
    """Return True when a line names a related document, a guía or another kind of document (R-9.16)."""
    folded = _collapse(line)
    if _SERIES_SHAPE.search(line.upper()) is not None:
        return True
    if _CONTACT_LINE.search(folded) is None and (":" in line or _LONG_DIGITS.search(line) is not None):
        return True
    return any(pattern.search(folded) is not None for pattern in (_RELATED_DOC, _GUIA_TITLE, _OTHER_DOC_WORD))


def _title_lines(text: str) -> list[str]:
    """Return a PDF's title lines: its first ``_TITLE_LINES`` non-blank lines (R-9.16).

    When none of them holds a document number, the title starts at the first line that is only a
    document's word (``FACTURA ELECTRÓNICA``) when that line or the next holds a number, as in a
    ticket whose issuer's block comes first.
    """
    lines = [line for line in text.splitlines() if line.strip()]
    head = lines[:_TITLE_LINES]
    if any(reading.DOC.search(line.upper()) or _GUIA_TITLE.search(_collapse(line)) for line in head):
        return head
    for index, line in enumerate(lines[:_TITLE_SEARCH_LINES]):
        if _TITLE_WORD_LINE.fullmatch(_collapse(line)) is None:
            continue
        if not any(reading.DOC.search(item.upper()) for item in lines[index : index + 2]):
            break
        if any(_names_other_document(skipped) for skipped in lines[:index]):
            break
        return lines[index : index + _TITLE_LINES]
    return lines[:_TITLE_LINES]


def _title_text(text: str) -> str:
    """Return a PDF's title: its first ``_TITLE_LINES`` non-blank lines, whitespace collapsed."""
    return " ".join(" ".join(_title_lines(text)).split())


def _collapse(text: str) -> str:
    """Return ``text`` folded and with whitespace collapsed to single spaces."""
    return " ".join(reading.fold(text).split())


def _label_at_start(collapsed: str, label: re.Match[str]) -> bool:
    """Return True when a total label starts the line, after at most a leading ``:`` or ``-``."""
    return collapsed[: label.start()].strip() in ("", ":", "-")


def _line_total(
    collapsed: str, label_end: int, today: date, stated: Literal["PEN", "USD"] | None
) -> tuple[Decimal, Literal["PEN", "USD"]] | None:
    """Return the one money when the label line is exactly the label and that money.

    A bare amount (no symbol) takes the currency ``stated`` by a ``moneda`` line.
    """
    if _APOSTROPHE_THOUSANDS.search(collapsed):
        return None
    tail = collapsed[label_end:].strip()
    tail = tail.lstrip(":").strip()
    if _BARE_MONEY.fullmatch(tail) is not None and stated is not None:
        tail = f"{'S/' if stated == 'PEN' else 'US$'} {tail}"
    if _MONEY.fullmatch(tail) is None:
        return None
    proof = reading.read_proof(tail, today)
    if proof.amount is None or proof.currency is None:
        return None
    return proof.amount, proof.currency


def _label_candidate(
    collapsed: str,
    label: re.Match[str],
    has_deduction: bool,
    today: date,
    stated: Literal["PEN", "USD"] | None,
) -> tuple[bool, tuple[Decimal, Literal["PEN", "USD"]] | None]:
    """Return whether a label line is a candidate and its total, or None money when malformed."""
    if has_deduction and label.group(0) in _PAY_TOTAL_LABELS:
        return False, None
    money = _line_total(collapsed, label.end(), today, stated)
    prefix = collapsed[: label.start()]
    if money is not None and not _label_at_start(collapsed, label) and not _words_agree(prefix, money):
        return True, None
    return True, money


def _rival_money(money: str, today: date) -> tuple[Decimal, Literal["PEN", "USD"]]:
    """Return a rival money's amount and currency, or a sentinel no labelled total can equal."""
    proof = reading.read_proof(money, today)
    if proof.amount is None or proof.currency is None:
        return Decimal(-1), "PEN"
    return proof.amount, proof.currency


def _competing_money(
    collapsed: str, later: Iterable[str], today: date
) -> set[tuple[Decimal, Literal["PEN", "USD"]]] | None:
    """Return a competing line's money, or None when it refuses the whole read (R-9.16)."""
    rivals = [match.group(0) for match in _MONEY.finditer(collapsed)]
    if rivals:
        return {_rival_money(money, today) for money in rivals}
    if _BARE_AMOUNT.search(collapsed) is not None:
        return None
    for line in later:
        if not line:
            continue
        if _TOTAL_WORD.search(line) or _NOT_TOTAL.search(line) or _NOT_COMPETING.search(line):
            return set()
        next_rivals = [match.group(0) for match in _MONEY.finditer(line)]
        if next_rivals:
            return {_rival_money(money, today) for money in next_rivals}
        return None
    return set()


def _competing(collapsed: str) -> bool:
    """Return True when a folded line names a total under another label (R-9.16)."""
    if "importe en letras" in collapsed and _MONEY.search(collapsed) is None:
        return False
    if _TOTAL_WORD.search(collapsed) is None or _NOT_COMPETING.search(collapsed):
        return False
    if _PLAIN_TAX_LINE.fullmatch(collapsed) is not None:
        return False
    if _MONEY.search(collapsed) is not None:
        return _NOT_TOTAL.search(collapsed) is None or _IGV_WORD.search(collapsed) is not None
    return _NOT_TOTAL.search(collapsed) is None


def _next_non_blank(lines: list[str], index: int) -> str:
    """Return the first non-blank line after ``index``, or an empty string."""
    for later in range(index + 1, len(lines)):
        if lines[later]:
            return lines[later]
    return ""


def _column_words(collapsed: str) -> set[str]:
    """Return the distinct column words of a folded line, each in one spelling."""
    return {
        "unid" if word.startswith("unid") else "".join(word.split())
        for word in _COLUMN_WORDS.findall(collapsed)
    }


def _is_item_start(line: str) -> bool:
    """Return True when a line starts an item of the table: a zero-padded code or a row of numbers and a word.

    A line with a money, or one that does not start with a digit, is never an item (R-9.16).
    """
    if _MONEY.search(line) is not None or _TOTAL_WORD.search(line) is not None or not line[:1].isdigit():
        return False
    if _ITEM_CODE.fullmatch(line.strip()) is not None:
        return True
    words = [word for word in _ITEM_WORD.findall(line) if word not in _CURRENCY_WORDS]
    has_amount = _DECIMAL_AMOUNT.search(line) is not None and _DATE_OR_TIME.search(line) is None
    return bool(words) and has_amount and len(_NUMBER_TOKEN.findall(line)) >= _ITEM_ROW_NUMBERS


def _is_column_header(collapsed: str, following: str) -> bool:
    """Return True for a total-word line that names an item table's columns, over an item's start."""
    if _TOTAL_LABEL.search(collapsed) or _MONEY.search(collapsed) or _BARE_AMOUNT.search(collapsed):
        return False
    if _TOTAL_WORD.search(collapsed) is None:
        return False
    words = _column_words(collapsed)
    if len(words) < _HEADER_COLUMN_WORDS or not words & _TABLE_ONLY_WORDS:
        return False
    return _is_item_start(following)


def _is_header_line(line: str, following: str) -> bool:
    """Return True when a line names a table column (a header, or a lone sign cell over an item row)."""
    if _SIGN_HEADER_CELL.fullmatch(line) is not None:
        return _is_item_start(following) and _NUMBER_TOKEN.search(following) is not None
    return _is_column_header(line, following)


def _without_header_cells(lines: list[str]) -> list[str]:
    """Blank each line that names a table column."""
    return [
        "" if _is_header_line(line, _next_non_blank(lines, index)) else line
        for index, line in enumerate(lines)
    ]


def _words_prefix(prefix: str) -> bool:
    """Return True when what precedes a total label is the amount in words (``SON ... SOLES``)."""
    stripped = prefix.strip()
    return (
        _WORDS_PREFIX.fullmatch(stripped) is not None
        and _TOTAL_WORD.search(stripped) is None
        and _NOT_TOTAL.search(stripped) is None
    )


def _label_misplaced(collapsed: str, label: re.Match[str]) -> bool:
    """Return True when a total label has text before it other than the words amount."""
    return not _label_at_start(collapsed, label) and not _words_prefix(collapsed[: label.start()])


def _words_agree(prefix: str, money: tuple[Decimal, Literal["PEN", "USD"]]) -> bool:
    """Return True when the amount in words names the total's currency and its cents.

    shortcut: the whole-soles part in words is not parsed, so only the currency and the cents are
    compared; the labelled total stays the one rival-checked total of the line.
    """
    cents = _WORDS_CENTS.findall(prefix)
    if _named_in(prefix) != {money[1]} or len(cents) != 1:
        return False
    return bool(cents[0] == f"{money[0]:.2f}"[-2:])


def _currency_disagrees(lines: list[str], currency: Literal["PEN", "USD"]) -> bool:
    """Return True when a ``moneda`` line names right after it a currency other than ``currency`` (R-9.16)."""
    for line in lines:
        value = _MONEDA_VALUE.search(reading.fold(line))
        if value is None:
            continue
        field = value.group(1)
        if _DOLARES.search(field) is not None and currency != "USD":
            return True
        if _SOLES.search(field) is not None and currency != "PEN":
            return True
    return False


def _agreed_total(
    found: set[tuple[Decimal, Literal["PEN", "USD"]]], candidates: int, lines: list[str]
) -> tuple[Decimal, Literal["PEN", "USD"]] | None:
    """Return the one agreed total, or None when missing, ambiguous or disagreeing with moneda."""
    if candidates == 0 or len(found) != 1:
        return None
    total = next(iter(found))
    if _currency_disagrees(lines, total[1]):
        return None
    return total


def _read_total(text: str, today: date) -> tuple[Decimal, Literal["PEN", "USD"]] | None:
    """Return the one total all candidate lines agree on, or None when missing or ambiguous."""
    raw_lines = text.splitlines()
    folded = [_collapse(line) for line in raw_lines]
    lines = _without_header_cells(folded)
    has_deduction = any(_DEDUCTION.search(line) for line in folded)
    stated = _moneda_currency(text)
    found: set[tuple[Decimal, Literal["PEN", "USD"]]] = set()
    candidates = 0
    for index, collapsed in enumerate(lines):
        label = _TOTAL_LABEL.search(collapsed)
        not_total = _NOT_TOTAL.search(collapsed)
        if label is not None and _label_misplaced(collapsed, label):
            return None
        if label is not None and not not_total:
            is_candidate, money = _label_candidate(collapsed, label, has_deduction, today, stated)
            if not is_candidate:
                continue
            candidates += 1
            if money is None:
                return None
            found.add(money)
        elif _competing(collapsed):
            rivals = _competing_money(collapsed, (lines[i] for i in range(index + 1, len(lines))), today)
            if rivals is None:
                return None
            found.update(rivals)
    return _agreed_total(found, candidates, raw_lines)


def _is_credit_note(text: str) -> bool:
    """Return True when the folded text names a credit or debit note or its series is one."""
    if _CREDIT_NOTE_PHRASE.search(_collapse(text)):
        return True
    return any(found.group(1).startswith(_CREDIT_NOTE_SERIES) for found in reading.DOC.finditer(text.upper()))


def _is_foreign_invoice(text: str) -> bool:
    """Return True when the text names an English invoice with no series-number and no RUC at all (R-9.16)."""
    if _INVOICE_ENGLISH.search(_collapse(text)) is None:
        return False
    if reading.DOC.search(text.upper()) is not None:
        return False
    return not any(_ruc_matches(line) for line in text.splitlines())


def _read_doc(text: str) -> tuple[Literal["factura", "boleta"], str] | None:
    """Return the one document number in the title that its word agrees with, else None (R-9.16)."""
    title = _title_text(text)
    folded = reading.fold(title)
    if _SPELLED_NUMBER.search(folded):
        return None
    found: dict[str, Literal["factura", "boleta"]] = {}
    for line in _title_lines(text):
        matches = list(reading.DOC.finditer(line.upper()))
        if matches and _RELATED_DOC.search(reading.fold(line)):
            return None
        for match in matches:
            series, number = match.group(1), match.group(2)
            kind: Literal["factura", "boleta"] = "boleta" if series.startswith(("B", "EB")) else "factura"
            found[doc_text(series, number)] = kind
    if len(found) != 1:
        return None
    doc, kind = next(iter(found.items()))
    word = _FACTURA_WORD if kind == "factura" else _BOLETA_WORD
    if not word.search(folded):
        return None
    documents = {doc_text(match.group(1), match.group(2)) for match in reading.DOC.finditer(text.upper())}
    if documents != {doc}:
        return None
    return kind, doc


def _split_ruc_counts(group: str) -> bool:
    """Return True when a split group is RUC-prefixed and holds no money shape (R-9.16)."""
    if _MONEY_SHAPE.search(group) is not None:
        return False
    return _RUC.fullmatch(group.replace(" ", "").replace(".", "").replace("-", "")) is not None


def _ruc_matches(line: str) -> list[tuple[int, str]]:
    """Return each RUC or RUC-like group in ``line`` with its position (R-9.16)."""
    found = [(match.start(), match.group(0)) for match in _RUC.finditer(line)]
    for match in _SPLIT_RUC.finditer(line):
        group = match.group(1)
        if any(separator in group for separator in " .-") and _split_ruc_counts(group):
            found.append((match.start(), group))
    return sorted(found)


def _rucs_in_order(text: str) -> list[tuple[str, bool, bool]]:
    """Return each distinct RUC in order with its issuer-forbidden and PSE-line flags (R-9.16)."""
    seen: set[str] = set()
    ordered: list[tuple[str, bool, bool]] = []
    for line in text.splitlines():
        folded = reading.fold(line)
        forbidden = _ISSUER_FORBIDDEN.search(folded) is not None
        on_pse_line = _PSE_AUTHORIZATION.search(folded) is not None
        for _, ruc in _ruc_matches(line):
            if ruc not in seen:
                seen.add(ruc)
                ordered.append((ruc, forbidden, on_pse_line))
    return ordered


def _guia_state(text: str) -> Literal["guia", "invoice", "ambiguous"]:
    """Return whether the text is a guía, an invoice, or both at once."""
    title = reading.fold(_title_text(text))
    if not _GUIA_TITLE.search(title):
        return "invoice"
    if _INVOICE_WORD.search(_collapse(text)) or reading.DOC.search(text.upper()):
        return "ambiguous"
    return "guia"


def _guia_title_line_is_related(text: str) -> bool:
    """Return True when a title line holding a guía number names a related document or a remitente."""
    for line in _title_lines(text):
        if _GUIA_NUMBER.search(line.upper()) is None:
            continue
        folded = _GUIA_TITLE_REMITENTE.sub(" ", _collapse(line))
        if _GUIA_RELATED_LINE.search(folded) is not None:
            return True
    return False


def _guia_number(text: str) -> str | None:
    """Return the one distinct guía number in the title, None when missing or several."""
    title = _title_text(text)
    if _GUIA_TRANSPORTISTA.search(reading.fold(title)):
        return None
    if _guia_title_line_is_related(text):
        return None
    numbers = {
        f"{match.group(1)}-{int(match.group(2))}"
        for match in _GUIA_NUMBER.finditer(title.upper())
        if int(match.group(2)) != 0
    }
    if len(numbers) != 1:
        return None
    return next(iter(numbers))


def _read_issuer(text: str, buyer_ruc: str) -> str | PdfUnreadable:
    """Return the issuer, or why the two-party-RUC rule failed (R-9.16)."""
    rucs = _rucs_in_order(text)
    if len(rucs) > 2:
        return PdfUnreadable("buyer")
    parties = [(ruc, forbidden) for ruc, forbidden, on_pse_line in rucs if not on_pse_line]
    if len(parties) < 2:
        return PdfUnreadable("issuer")
    (first_ruc, first_forbidden), (second_ruc, _) = parties
    if first_forbidden:
        return PdfUnreadable("issuer")
    issuer, buyer = first_ruc, second_ruc
    if _RUC.fullmatch(issuer) is None:
        return PdfUnreadable("issuer")
    if buyer != buyer_ruc:
        return PdfUnreadable("buyer")
    return issuer


def read_invoice(text: str, buyer_ruc: str, today: date) -> PdfInvoice | PdfUnreadable:
    """Read an invoice from its PDF text (R-9.16): number, total, issuer, buyer, first missing wins."""
    text = _join_split_number(text)
    if _is_credit_note(text):
        return PdfUnreadable("credit note")
    if _is_foreign_invoice(text):
        return PdfUnreadable("foreign invoice")
    found = _read_doc(text)
    if found is None:
        return PdfUnreadable("number")
    kind, doc = found
    total = _read_total(text, today)
    if total is None:
        return PdfUnreadable("total")
    issuer = _read_issuer(text, buyer_ruc)
    if isinstance(issuer, PdfUnreadable):
        return issuer
    amount, currency = total
    return PdfInvoice(
        doc=doc,
        kind="Factura" if kind == "factura" else "Boleta",
        issuer=issuer,
        total=amount,
        currency=currency,
    )


def read_pdf(text: str, buyer_ruc: str, today: date) -> PdfInvoice | PdfGuia | PdfUnreadable:
    """Read a PDF's text as a guía by its title, else as an invoice (R-9.16)."""
    if _is_credit_note(text):
        return PdfUnreadable("credit note")
    state = _guia_state(text)
    if state == "ambiguous":
        return PdfUnreadable("guia or invoice")
    if state == "invoice":
        return read_invoice(text, buyer_ruc, today)
    number = _guia_number(text)
    if number is None:
        return PdfUnreadable("guia number")
    return PdfGuia(number)


def _number_stated(text: str, doc: str) -> bool:
    """Return True when the text writes the document ``doc``, zeros before its number or not."""
    found = reading.DOC.finditer(text.upper())
    return any(doc_text(match.group(1), match.group(2)) == doc for match in found)


def _total_stated(text: str, total: Decimal) -> bool:
    """Return True when the text writes ``total`` with two decimals, as a whole amount.

    ``1234.50`` and ``1,234.50`` both count. No digit or comma comes right before it and no digit
    right after; a dot before it counts only as a symbol's (``S/.112.80``), never after a digit.
    """
    written = "|".join(re.escape(shape) for shape in (f"{total:.2f}", f"{total:,.2f}"))
    return re.search(rf"(?<![\d,])(?<!\d\.)(?:{written})(?!\d)", text) is not None


def _named_in(field: str) -> set[Literal["PEN", "USD"]]:
    """Return the currencies a folded piece of text names by word."""
    named: set[Literal["PEN", "USD"]] = set()
    if _SOLES.search(field) is not None:
        named.add("PEN")
    if _DOLARES.search(field) is not None:
        named.add("USD")
    return named


def _currencies_written(text: str) -> set[Literal["PEN", "USD"]]:
    """Return every currency the text writes anywhere, as a word or as a symbol with or without an amount."""
    folded = reading.fold(text)
    written = _named_in(folded)
    if _SOL_SIGN.search(folded) is not None:
        written.add("PEN")
    if _DOLLAR_SIGN.search(folded) is not None:
        written.add("USD")
    return written


def _currencies_in_words(text: str) -> set[Literal["PEN", "USD"]]:
    """Return the currencies named by the amount in words and by a ``moneda`` line."""
    named: set[Literal["PEN", "USD"]] = set()
    for line in text.splitlines():
        folded = reading.fold(line)
        words = _WORDS_LINE.match(folded)
        if words is not None:
            named |= _named_in(folded[words.end() :])
        moneda = _MONEDA_VALUE.search(folded)
        if moneda is not None:
            named |= _named_in(moneda.group(1))
    return named


def _moneda_currency(text: str) -> Literal["PEN", "USD"] | None:
    """Return the currency a bare total takes: the ``moneda`` line's, when the whole text agrees (R-9.16).

    The currency is none when no ``moneda`` line names one, or when any word or symbol of the other
    currency is written anywhere, as ``stated_currency`` does.
    """
    named: set[Literal["PEN", "USD"]] = set()
    for line in text.splitlines():
        value = _MONEDA_VALUE.search(reading.fold(line))
        if value is not None:
            named |= _named_in(value.group(1))
    if len(named) != 1 or _currencies_seen(text) != named:
        return None
    return next(iter(named))


def _currencies_seen(text: str) -> set[Literal["PEN", "USD"]]:
    """Return every currency the text writes, by word or by a symbol anywhere (R-9.16)."""
    return _currencies_written(text) | {currency for currency, _ in _symbol_amounts(text)}


def _symbol_amounts(text: str) -> list[tuple[Literal["PEN", "USD"], str]]:
    """Return the currency and the written number of each amount that has a symbol.

    A symbol right after a letter is none: ``MESAS/12`` is no amount in soles, ``R$ 5`` none in dollars.
    """
    found: list[tuple[Literal["PEN", "USD"], str]] = []
    for money in _MONEY.finditer(text):
        if money.start() > 0 and text[money.start() - 1].isalpha():
            continue
        currency: Literal["PEN", "USD"] = "PEN" if money.group(0)[:2].upper() == "S/" else "USD"
        found.append((currency, money.group("amount")))
    return found


def stated_currency(
    text: str, issuer: str, buyer: str, doc: str, total: Decimal
) -> Literal["PEN", "USD"] | None:
    """Return the one currency the text of a known receipt states, or None (R-G58, E-D861).

    It does not loosen ``read_pdf``, which alone reads an invoice out of a PDF. It answers for a
    receipt whose issuer, number and total are already known, when that reading finds no invoice in
    its PDF, as with a ticket. The text must hold both RUCs, that number and that total, and name
    one currency: in the amount in words (a line that starts with "SON"), in a ``moneda`` line or
    in the symbol of an amount equal to the total. Any other currency in the text, as a word or as
    a symbol anywhere, with an amount or without one, leaves no answer: a deduction in soles does
    not name a total in dollars. A credit or debit note names none.
    """
    if _is_credit_note(text) or not {issuer, buyer} <= set(_RUC.findall(text)):
        return None
    if not _number_stated(text, doc) or not _total_stated(text, total):
        return None
    symbols = _symbol_amounts(text)
    total_written = {f"{total:.2f}", f"{total:,.2f}"}
    named = _currencies_in_words(text) | {currency for currency, amount in symbols if amount in total_written}
    seen = named | {currency for currency, _ in symbols} | _currencies_written(text)
    return next(iter(seen)) if named and len(seen) == 1 else None
