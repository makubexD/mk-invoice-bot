"""Read invoice fields from OCR text with keyword-anchored rules (S3.6, R-2.3, R-2.10, R-2.14).

The rules live in ``config/parsing_rules.yaml`` and are loaded and compiled once by
:mod:`invoicebot.extract.parsing_rules`. Each field is read from the first matching rule, its
confidence is the mean confidence of the OCR words its match covers, and ``source`` is ``"ocr"``.
The OCR text is never logged (R-9.16).
"""

from __future__ import annotations

import itertools
import re
from collections.abc import Iterator
from dataclasses import dataclass, replace
from decimal import Decimal

from invoicebot.extract.fields import (
    BUYER_DNI_ANCHORED,
    BUYER_NAME,
    DNI_DOCUMENT_TYPE,
    ISSUER_NAME,
    MAX_PRINTED_URL_CHARS,
    PRINTED_URL_PATH_CHARS,
    RUC_DOCUMENT_TYPE,
    RUC_LENGTH,
    UNCHECKED_BUYER_RUC,
    Field,
    Flag,
    Reading,
    is_printed_host,
)
from invoicebot.extract.ocr import OcrText
from invoicebot.extract.parsing_rules import ParsingRules
from invoicebot.extract.qr_payload import (
    DOCUMENT_TYPE_BY_SERIE_LETTER,
    canonical_numero,
    parse_amount,
    parse_date,
)
from invoicebot.extract.validate import check_serie
from invoicebot.ruc import is_valid_ruc
from invoicebot.sunat_origins import looks_like_sunat_host

WORD_SEPARATOR = " "
LINE_SEPARATOR = "\n"
#: Longest buyer name kept, so a long OCR line cannot fill a field (D213).
MAX_BUYER_NAME_CHARS = 100
#: Fewest letters a buyer name needs, so a lone dash or digit string is no name (D213).
MIN_BUYER_NAME_LETTERS = 3
#: Most lines above the issuer's RUC read as its name, and the longest name kept (D216).
ISSUER_NAME_LINES = 3
MAX_ISSUER_NAME_CHARS = 120
#: Lines after a buyer label whose RUC still belongs to the buyer (D198).
BUYER_LINES = 2
#: How a buyer label ends when it names the buyer: ``CLIENTE FRECUENTE`` does not (D248).
_LABEL_ENDINGS = tuple(":;.,!|<>-")
#: A loyalty-programme or staff line, whose DNI is not the buyer's (D248).
_NOT_THE_BUYER = re.compile(
    r"FRECUENTE|BONUS|PUNTOS|TARJETA|SOCIO|CAJER[OA]|VENDEDOR|ATENDIDO", re.IGNORECASE
)
#: A sale to nobody in particular, right after the label (D248).
_NOBODY = re.compile(r"\W*(?:CLIENTES?\s+)?(?:VARIOS|P[UÚ]BLICO|CONSUMIDOR\s+FINAL)\b", re.IGNORECASE)
SERIE_FIX_LENGTH = 3
SERIE_DIGIT_FIXES = {"O": "0", "Q": "0", "D": "0", "I": "1", "L": "1"}
#: OCR letters and marks read in place of a RUC digit, applied after upper-casing (D212).
RUC_DIGIT_FIXES = {"O": "0", "U": "0", "D": "0", "Q": "0", "I": "1", "L": "1", "|": "1", "/": "7"}
#: Years a date misread as a four-digit serie can start with (D211).
DATE_YEARS = range(1900, 2100)
#: Digits of the month and day a date misread as a número carries, ``mmdd`` (D211).
MONTH_DAY_DIGITS = 4
AMOUNT_SEPARATOR = "."
AMOUNT_SEPARATORS = frozenset(".,")
AMOUNT_DECIMALS = 2
AMOUNT_SEPARATOR_OFFSET = AMOUNT_DECIMALS + 1
AMOUNT_SEPARATORS_PATTERN = re.compile(r"[.,]")
#: A line starting with this is the value of a label on the line before: a buyer's name or address (D272).
VALUE_LINE_MARK = ":"
#: Colon lines above the RUC that make a buyer block with no label (a lone ":" is OCR noise)
MIN_COLON_LINES = 2
BUYER_WORD_LABEL = re.compile(
    r"\W*(?:SE[ÑN]OR(?:\(?ES\)?)?|SR(?:\(?ES\)?)?|CLIENTE|ADQUIRIENTE)\W*", re.IGNORECASE
)
ADDRESS_LABEL = re.compile(r"\W*DIRECCI[OÓ]N\W*", re.IGNORECASE)
#: How many lines under an "IMPORTE TOTAL" label its value may sit (D272).
LATE_TOTAL_LINES = 5
LATE_TOTAL_LABEL = re.compile(r"IMPORTE\s+TOTAL|TOTAL\s+A\s+PAGAR", re.IGNORECASE)
_AMOUNT_FORM = r"\d{1,3}(?:[.,\x20]\d{3})*[.,]\d{1,2}|\d+[.,]\d{1,2}"
LINE_AMOUNT = re.compile(rf"(?:S/?\.?\s*)?(?P<value>{_AMOUNT_FORM})")
#: The longest line the last printed amount is looked for in (an amount line is short).
MAX_AMOUNT_LINE_CHARS = 200
LAST_AMOUNT = re.compile(rf"(?<![\d.,])({_AMOUNT_FORM})(?![\d.,])")
#: A letter or digit before a buyer label means the label does not start its line (D213).
_WORD_CHAR = re.compile(r"\w")
NO_CONFIDENCE = 0.0
#: Most OCR text characters parsed, so a huge read cannot exhaust the helper (R-9.2).
MAX_OCR_TEXT_CHARS = 64 * 1024
#: Most matches considered per parsing rule, so a pathological text cannot exhaust it (R-9.2).
MAX_MATCHES_PER_RULE = 50
#: The scheme every printed URL is normalized to (D189).
HTTPS_SCHEME = "https://"
#: Punctuation a sentence puts after a printed URL, never part of it (D189).
TRAILING_URL_PUNCTUATION = ".,;:)"
#: A printed address: an optional scheme, a dotted host and an optional path (D189).
#: One quantifier per part and a boundary that refuses a start inside a longer word, so the
#: scan stays linear on untrusted OCR text (R-9.2).
PRINTED_URL_PATTERN = re.compile(
    r"(?<![A-Za-z0-9.-])"
    r"(?P<scheme>https?://)?"
    r"(?P<host>[A-Za-z0-9.-]+)"
    rf"(?P<path>/{PRINTED_URL_PATH_CHARS}*)?",
    re.IGNORECASE,
)


@dataclass(frozen=True)
class OcrReading:
    """What the OCR reader produced: the reading."""

    reading: Reading


@dataclass(frozen=True)
class _WordSpan:
    """The character span of one OCR word and its confidence."""

    start: int
    end: int
    confidence: float


def parse_ocr(text: OcrText, rules: ParsingRules) -> OcrReading:
    """Return the fields read from ``text`` with ``rules`` (S3.6, R-2.3)."""
    searched, spans = _build_text(text)
    searched = searched[:MAX_OCR_TEXT_CHARS]
    fields: dict[str, Field] = {}
    _add_rucs(fields, searched, spans, rules)
    serie, numero = _read_serie_numero(searched, spans, rules)
    if serie is not None:
        fields["serie"] = serie
    if numero is not None:
        fields["numero"] = numero
    tipo = _read_tipo(searched, spans, rules, serie)
    if tipo is not None:
        fields["tipo"] = tipo
    fecha = _read_date(searched, spans, rules)
    if fecha is not None:
        fields["fecha_emision"] = fecha
    fields.update(_read_amounts(searched, spans, rules))
    reading = Reading(fields=fields, document_url=None, printed_url=_read_printed_url(searched))
    return OcrReading(reading=reading)


def _read_printed_url(searched: str) -> str | None:
    """Return the first web address printed in ``searched``, normalized to https, or None (D189)."""
    for match in PRINTED_URL_PATTERN.finditer(searched):
        path = match.group("path") or ""
        if not match.group("scheme") and not path:
            continue
        if match.start("host") > 0 and searched[match.start("host") - 1] == "@":
            continue
        host = match.group("host").lower().rstrip(".")
        if not is_printed_host(host):
            continue
        if looks_like_sunat_host(host):
            continue
        url = f"{HTTPS_SCHEME}{host}{path.rstrip(TRAILING_URL_PUNCTUATION)}"
        if len(url) > MAX_PRINTED_URL_CHARS:
            return None
        return url
    return None


def _matches(pattern: re.Pattern[str], searched: str) -> Iterator[re.Match[str]]:
    """Return at most :data:`MAX_MATCHES_PER_RULE` matches of ``pattern`` in ``searched``."""
    return itertools.islice(pattern.finditer(searched), MAX_MATCHES_PER_RULE)


def _build_text(text: OcrText) -> tuple[str, tuple[_WordSpan, ...]]:
    """Join the OCR words and lines, recording each word's span in the joined text."""
    lines: list[str] = []
    spans: list[_WordSpan] = []
    offset = 0
    for line in text.lines:
        line_text = WORD_SEPARATOR.join(word.text for word in line)
        position = offset
        for word in line:
            end = position + len(word.text)
            spans.append(_WordSpan(start=position, end=end, confidence=word.confidence))
            position = end + len(WORD_SEPARATOR)
        lines.append(line_text)
        offset += len(line_text) + len(LINE_SEPARATOR)
    return LINE_SEPARATOR.join(lines), tuple(spans)


def _ocr_field(value: str, confidence: float, flag: Flag | None = None) -> Field:
    """Return an OCR-sourced field with ``confidence`` and ``flag``."""
    return Field(value=value, source="ocr", confidence=confidence, flag=flag)


def _confidence(spans: tuple[_WordSpan, ...], start: int, end: int) -> float:
    """Return the mean confidence of the words overlapping ``start``..``end``."""
    overlapping = [span.confidence for span in spans if span.start < end and span.end > start]
    return sum(overlapping) / len(overlapping) if overlapping else NO_CONFIDENCE


@dataclass(frozen=True)
class _RucMatch:
    """One valid RUC read from the text; ``repaired`` means OCR letters became digits (D212)."""

    value: str
    confidence: float
    is_buyer: bool
    repaired: bool
    line: int

    def to_field(self) -> Field:
        """Return the RUC as an OCR field, flagged ``inferred`` when it was repaired (D212)."""
        return _ocr_field(self.value, self.confidence, flag="inferred" if self.repaired else None)


def _add_rucs(
    fields: dict[str, Field],
    searched: str,
    spans: tuple[_WordSpan, ...],
    rules: ParsingRules,
) -> None:
    """Add the issuer and buyer RUCs; a RUC under a buyer label is never the issuer's (R-2.4, D198).

    A RUC repaired from OCR letters is flagged ``inferred`` (D212).
    """
    found = _ruc_matches(searched, spans, rules)
    buyers = [match for match in found if match.is_buyer]
    others = [match for match in found if not match.is_buyer]
    if others:
        fields["ruc_emisor"] = others[0].to_field()
        labels = _buyer_label_lines(searched, rules, starting_line=True)
        name = _read_issuer_name(searched, spans, others[0].line, labels)
        if name is not None:
            fields[ISSUER_NAME] = name
    buyer = buyers[0] if buyers else (others[1] if len(others) > 1 else None)
    if buyer is not None:
        fields["num_doc_adq"] = buyer.to_field()
        fields["tipo_doc_adq"] = _ocr_field(RUC_DOCUMENT_TYPE, buyer.confidence, flag="inferred")
    else:
        fields.update(_buyer_hints(searched, spans, rules))
        _add_buyer_dni(fields, searched, spans, rules)


def _add_buyer_dni(
    fields: dict[str, Field],
    searched: str,
    spans: tuple[_WordSpan, ...],
    rules: ParsingRules,
) -> None:
    """Set the buyer's document to the DNI read after a DNI keyword, flagged ``inferred`` (D232).

    The first DNI tied to a buyer label wins over an earlier one that is not, and is also kept
    as the ``BUYER_DNI_ANCHORED`` hint (D248).
    """
    matches = [match for pattern in rules.dni for match in _matches(pattern, searched)]
    if not matches:
        return
    lines = searched.split(LINE_SEPARATOR)
    anchored = next((match for match in matches if _is_anchored(match, lines, rules)), None)
    chosen = anchored or matches[0]
    confidence = _confidence(spans, *chosen.span("value"))
    dni = _ocr_field(chosen.group("value"), confidence, flag="inferred")
    fields["num_doc_adq"] = dni
    fields["tipo_doc_adq"] = _ocr_field(DNI_DOCUMENT_TYPE, confidence, flag="inferred")
    # A buyer RUC that was printed but misread means the DNI is only a contact's (D248).
    if anchored is not None and UNCHECKED_BUYER_RUC not in fields:
        fields[BUYER_DNI_ANCHORED] = dni


def _is_anchored(match: re.Match[str], lines: list[str], rules: ParsingRules) -> bool:
    """Tell whether the DNI ``match`` belongs to a buyer label, with no loyalty or staff line (D248).

    The label starts its line and ends in punctuation. The DNI is on that line, or starts one of
    the :data:`BUYER_LINES` lines after it. A sale to ``VARIOS`` or the public names nobody. The
    loyalty and staff words are also looked for on the line above the label.
    """
    before = match.string[: match.start()].split(LINE_SEPARATOR)
    keyword_line, column = len(before) - 1, len(before[-1])
    value_line = match.string.count(LINE_SEPARATOR, 0, match.start("value"))
    for number in range(max(0, keyword_line - BUYER_LINES), keyword_line + 1):
        label = rules.buyer_label.search(lines[number])
        if label is None or _WORD_CHAR.search(lines[number], 0, label.start()):
            continue
        if not label.group().rstrip().endswith(_LABEL_ENDINGS):
            continue
        if number != keyword_line and _WORD_CHAR.search(lines[keyword_line], 0, column):
            continue
        block = lines[number : value_line + 1]
        after = LINE_SEPARATOR.join([block[0][label.end() :], *block[1:]])
        around = lines[max(0, number - 1) : value_line + 1]
        if not _NOBODY.match(after) and not any(_NOT_THE_BUYER.search(line) for line in around):
            return True
    return False


def _read_issuer_name(
    searched: str,
    spans: tuple[_WordSpan, ...],
    ruc_line: int,
    buyer_labels: list[int],
) -> Field | None:
    """Return the up to :data:`ISSUER_NAME_LINES` non-empty lines above the issuer RUC's line, or None (D216).

    The lines are joined by a space and cut to :data:`MAX_ISSUER_NAME_CHARS`; the confidence is that of
    their words and the field is flagged ``inferred``. A RUC on the first line has no name above it, and
    a buyer-label line and everything above it are the buyer's, never the issuer's name (D222); so is a line
    starting with ``:``, the value of a "Señor(es)" or "Dirección" label (D272).
    """
    lines = searched.split(LINE_SEPARATOR)
    starts = list(itertools.accumulate((len(line) + len(LINE_SEPARATOR) for line in lines), initial=0))
    first = max((number + 1 for number in buyer_labels if number < ruc_line), default=0)
    first = max(first, _buyer_values_end(lines, buyer_labels, ruc_line))
    if _colon_block_then_text(lines, first, ruc_line):
        first = ruc_line  # ":" values with text after them and no label above: a buyer block, not a name
    above = [number for number in range(first, ruc_line) if lines[number].strip()][-ISSUER_NAME_LINES:]
    if not above:
        return None
    name = WORD_SEPARATOR.join(lines[number].strip() for number in above)[:MAX_ISSUER_NAME_CHARS].strip()
    confidence = _confidence(spans, starts[above[0]], starts[above[-1]] + len(lines[above[-1]]))
    return _ocr_field(name, confidence, flag="inferred")


def _buyer_hints(
    searched: str,
    spans: tuple[_WordSpan, ...],
    rules: ParsingRules,
) -> dict[str, Field]:
    """Return the buyer hints OCR can give when no valid buyer RUC was read (D213).

    ``num_doc_adq_unchecked`` is the buyer-line RUC that fails its check digit and ``nombre_adq``
    the text after the first buyer label. Both are flagged ``inferred``.
    """
    hints: dict[str, Field] = {}
    unchecked = _read_unchecked_buyer_ruc(searched, spans, rules)
    if unchecked is not None:
        hints[UNCHECKED_BUYER_RUC] = unchecked
    name = _read_buyer_name(searched, spans, rules)
    if name is not None:
        hints[BUYER_NAME] = name
    return hints


def _read_unchecked_buyer_ruc(
    searched: str,
    spans: tuple[_WordSpan, ...],
    rules: ParsingRules,
) -> Field | None:
    """Return the first buyer-line RUC of 11 digits that fails :func:`is_valid_ruc`, or None (D213)."""
    buyer_lines = _buyer_line_numbers(searched, rules, starting_line=False)
    for pattern in rules.ruc:
        for match in _matches(pattern, searched):
            repair = _repair_ruc(match.group("value"))
            line = searched.count(LINE_SEPARATOR, 0, match.start("value"))
            if repair is None or line not in buyer_lines or is_valid_ruc(repair[0]):
                continue
            confidence = _confidence(spans, *match.span("value"))
            return _ocr_field(repair[0], confidence, flag="inferred")
    return None


def _read_buyer_name(
    searched: str,
    spans: tuple[_WordSpan, ...],
    rules: ParsingRules,
) -> Field | None:
    """Return the text after the first buyer label that holds a name, or None (D213).

    The name is capped at :data:`MAX_BUYER_NAME_CHARS` and needs
    :data:`MIN_BUYER_NAME_LETTERS` letters.
    """
    line_start = 0
    for line in searched.split(LINE_SEPARATOR):
        label = rules.buyer_label.search(line)
        if label is not None:
            rest = line[label.end() :]
            name = rest.strip()[:MAX_BUYER_NAME_CHARS].strip()
            if sum(char.isalpha() for char in name) >= MIN_BUYER_NAME_LETTERS:
                start = line_start + label.end() + len(rest) - len(rest.lstrip())
                confidence = _confidence(spans, start, start + len(name))
                return _ocr_field(name, confidence, flag="inferred")
        line_start += len(line) + len(LINE_SEPARATOR)
    return None


def _buyer_line_numbers(searched: str, rules: ParsingRules, *, starting_line: bool) -> set[int]:
    """Return the line numbers of buyer-label lines and the :data:`BUYER_LINES` lines after each (D198)."""
    return {
        number
        for label in _buyer_label_lines(searched, rules, starting_line=starting_line)
        for number in range(label, label + BUYER_LINES + 1)
    }


def _buyer_label_lines(searched: str, rules: ParsingRules, *, starting_line: bool) -> list[int]:
    """Return the line numbers of the buyer-label lines, in text order (D198, D222).

    With ``starting_line``, only a label that starts its line counts: a mid-line ``CLIENTE:``
    (``ATENCION AL CLIENTE:``) may give D213's hints but never makes a valid RUC the buyer.
    """
    return [
        number
        for number, line in enumerate(searched.split(LINE_SEPARATOR))
        if (label := rules.buyer_label.search(line)) is not None
        and not (starting_line and _WORD_CHAR.search(line, 0, label.start()))
    ]


def _repair_ruc(raw: str) -> tuple[str, bool] | None:
    """Return a RUC candidate with OCR letters mapped back to digits and whether that changed it (D212).

    Returns ``None`` when the result is not 11 digits.
    """
    upper = raw.upper()
    fixed = "".join(RUC_DIGIT_FIXES.get(char, char) for char in upper)
    if len(fixed) != RUC_LENGTH or not fixed.isdigit():
        return None
    return fixed, fixed != upper


def _ruc_matches(
    searched: str,
    spans: tuple[_WordSpan, ...],
    rules: ParsingRules,
) -> list[_RucMatch]:
    """Return the distinct valid RUCs with a buyer-line flag, anchored matches first, each in text order.

    A keyword-anchored match is repaired before its check digit is tested (D212).
    """
    buyer_lines = _buyer_line_numbers(searched, rules, starting_line=True)
    found: list[_RucMatch] = []
    seen: set[str] = set()
    for pattern in rules.ruc:
        for match in _matches(pattern, searched):
            repair = _repair_ruc(match.group("value"))
            if repair is None or repair[0] in seen or not is_valid_ruc(repair[0]):
                continue
            value, repaired = repair
            seen.add(value)
            line = searched.count(LINE_SEPARATOR, 0, match.start("value"))
            confidence = _confidence(spans, *match.span("value"))
            found.append(_RucMatch(value, confidence, line in buyer_lines, repaired, line))
    return found


def _colon_block_then_text(lines: list[str], first: int, ruc_line: int) -> bool:
    """Return whether a ":" line above the RUC is followed by a line that is not one before the RUC (D272).

    The value column of labels printed elsewhere ("Señor(es)", "Dirección") reads this way; an issuer's own
    ":" value right above its RUC ("RAZON SOCIAL" / ": ACME SAC") does not.
    """
    marked = [
        number for number in range(first, ruc_line) if lines[number].strip().startswith(VALUE_LINE_MARK)
    ]
    return len(marked) >= MIN_COLON_LINES and any(lines[n].strip() for n in range(marked[-1] + 1, ruc_line))


def _buyer_values_end(lines: list[str], buyer_labels: list[int], ruc_line: int) -> int:
    """Return the first line after the buyer's ``:`` value lines (and a "Dirección" label) (D272).

    A label alone on its line ("Señor(es)") counts too; a ``:`` line after any other label is not the buyer's.
    """
    word_labels = [
        number for number, line in enumerate(lines[:ruc_line]) if BUYER_WORD_LABEL.fullmatch(line.strip())
    ]
    # One backward pass: where the run of value lines that starts at each line ends (not once per label).
    run_end = [ruc_line] * (ruc_line + 1)
    for number in range(ruc_line - 1, -1, -1):
        line = lines[number].strip()
        continues = not line or line.startswith(VALUE_LINE_MARK) or ADDRESS_LABEL.fullmatch(line)
        run_end[number] = run_end[number + 1] if continues else number
    above = [label for label in buyer_labels if label < ruc_line]
    return max((run_end[label + 1] for label in (*above, *word_labels)), default=0)


def _read_serie_numero(
    searched: str,
    spans: tuple[_WordSpan, ...],
    rules: ParsingRules,
) -> tuple[Field | None, Field | None]:
    """Return the first letter serie, else the first four-digit serie (R-2.3).

    A candidate whose repaired serie fails :func:`check_serie` is skipped, numero included.
    A letter serie outranks a four-digit one, which is usually an address or a date. A letter
    serie needs a digit after its letter, so a word such as ``BASE`` is not one. A four-digit
    serie that is a date with one hyphen lost (``2026-0222``) is skipped (D211).
    """
    fallback: tuple[re.Match[str], str] | None = None
    for match in _matches(rules.serie_numero, searched):
        serie = _fix_serie(match.group("serie").upper())
        if not check_serie(serie):
            continue
        if serie[:1].isalpha() and any(char.isdigit() for char in serie[1:]):
            return _serie_numero_fields(match, serie, spans)
        if serie.isdigit() and fallback is None and not _is_date(serie, match.group("numero")):
            fallback = (match, serie)
    if fallback is None:
        return None, None
    match, serie = fallback
    return _serie_numero_fields(match, serie, spans)


def _is_date(serie: str, numero: str) -> bool:
    """Return whether a four-digit serie and its número read as one ``yyyy-mmdd`` date (D211)."""
    if int(serie) not in DATE_YEARS or len(numero) != MONTH_DAY_DIGITS:
        return False
    return parse_date(f"{serie}-{numero[:2]}-{numero[2:]}") is not None


def _serie_numero_fields(
    match: re.Match[str],
    serie: str,
    spans: tuple[_WordSpan, ...],
) -> tuple[Field, Field]:
    """Return the serie and numero fields for one accepted serie-numero match.

    A repaired serie is ``inferred`` and keeps the read form as its ``alternative`` (D246).
    """
    numero = canonical_numero(match.group("numero"))
    serie_field = _ocr_field(serie, _confidence(spans, *match.span("serie")))
    read = match.group("serie").upper()
    if read != serie:
        serie_field = replace(serie_field, flag="inferred", alternative=read)
    return (
        serie_field,
        _ocr_field(numero, _confidence(spans, *match.span("numero"))),
    )


def _fix_serie(serie: str) -> str:
    """Map the serie's last three OCR letters back to digits (S0.3)."""
    fixed = "".join(SERIE_DIGIT_FIXES.get(char, char) for char in serie[-SERIE_FIX_LENGTH:])
    return serie[:-SERIE_FIX_LENGTH] + fixed


def _read_tipo(
    searched: str,
    spans: tuple[_WordSpan, ...],
    rules: ParsingRules,
    serie: Field | None,
) -> Field | None:
    """Return the first document-type keyword found, else infer it from the serie (R-2.3)."""
    best: tuple[int, str, float] | None = None
    for code, patterns in rules.tipo.items():
        for pattern in patterns:
            match = pattern.search(searched)
            if match is not None and (best is None or match.start() < best[0]):
                best = (match.start(), code, _confidence(spans, *match.span()))
    if best is not None:
        return _ocr_field(best[1], best[2])
    if serie is None:
        return None
    inferred = DOCUMENT_TYPE_BY_SERIE_LETTER.get(serie.value[:1])
    return None if inferred is None else _ocr_field(inferred, serie.confidence, flag="inferred")


def _read_date(
    searched: str,
    spans: tuple[_WordSpan, ...],
    rules: ParsingRules,
) -> Field | None:
    """Return the first date the shared QR date parser accepts, as an ISO string (R-2.3).

    Spaces OCR put around a separator are dropped before parsing (D212).
    """
    for match in _matches(rules.date, searched):
        value = "".join(match.group("value").split())
        normalized = value.replace("-", "/") if value[2] == "-" else value
        iso = parse_date(normalized)
        if iso is not None:
            return _ocr_field(iso, _confidence(spans, *match.span("value")))
    return None


def _read_amounts(
    searched: str,
    spans: tuple[_WordSpan, ...],
    rules: ParsingRules,
) -> dict[str, Field]:
    """Return every printed amount field, each from its first parseable keyword match."""
    fields: dict[str, Field] = {}
    for name, patterns in rules.amount_patterns.items():
        amount = _read_amount(searched, spans, patterns)
        if amount is not None:
            fields[name] = amount
    if "total" not in fields:
        late = _read_late_total(searched, spans)
        if late is not None:
            fields["total"] = late
    return fields


def _read_late_total(searched: str, spans: tuple[_WordSpan, ...]) -> Field | None:
    """Return the total whose value is a few lines under its label, only when it is unambiguous (D272).

    The first line holding only an amount within :data:`LATE_TOTAL_LINES` lines after an "IMPORTE TOTAL" or
    "TOTAL A PAGAR" label counts only when it equals the last amount printed in the text; other lines
    ("ICBPER S/ 0.00", "PERCEPCION S/") are skipped; a zero total is never read this way.
    """
    lines = searched.split(LINE_SEPARATOR)
    if not any(LATE_TOTAL_LABEL.search(line) for line in lines):
        return None
    starts = list(itertools.accumulate((len(line) + len(LINE_SEPARATOR) for line in lines), initial=0))
    last = _last_amount(lines)
    if last is None:
        return None
    for number, line in enumerate(lines):
        if not LATE_TOTAL_LABEL.search(line):
            continue
        for offset in range(1, LATE_TOTAL_LINES + 1):
            if number + offset >= len(lines):
                break
            under = lines[number + offset].strip()
            candidate = LINE_AMOUNT.fullmatch(under)
            if candidate is None:
                continue
            if last == 0 or _amount_of([candidate.group("value")]) != last:
                return None
            at = number + offset
            return _ocr_field(str(last), _confidence(spans, starts[at], starts[at] + len(lines[at])))
    return None


def _last_amount(lines: list[str]) -> Decimal | None:
    """Return the last amount printed on a line of at most :data:`MAX_AMOUNT_LINE_CHARS` characters, or None.

    Long lines are skipped: an amount line is short, and the amount pattern costs more the longer a line of
    grouped digits is (security audit 2026-12-30).
    """
    for line in reversed(lines):
        if len(line) <= MAX_AMOUNT_LINE_CHARS and (found := LAST_AMOUNT.findall(line)):
            return _amount_of(found[-1:])
    return None


def _amount_of(texts: list[str]) -> Decimal | None:
    """Return the amount of the first of ``texts``, accepting one decimal ("503.8"), or None."""
    if not texts:
        return None
    compact = "".join(texts[0].split())
    if len(compact) > 1 and compact[-2] in AMOUNT_SEPARATORS:
        compact += "0"
    return parse_amount(_normalise_amount(compact))


def _read_amount(
    searched: str,
    spans: tuple[_WordSpan, ...],
    patterns: tuple[re.Pattern[str], ...],
) -> Field | None:
    """Return the first amount a keyword-gap-value pattern reads and the amount parser accepts."""
    for pattern in patterns:
        for match in _matches(pattern, searched):
            amount = parse_amount(_normalise_amount(match.group("value")))
            if amount is not None:
                return _ocr_field(str(amount), _confidence(spans, *match.span("value")))
    return None


def _normalise_amount(text: str) -> str:
    """Drop whitespace and make the last separator the decimal point, so ``parse_amount`` reads it."""
    compact = "".join(text.split())
    if len(compact) > AMOUNT_DECIMALS and compact[-AMOUNT_SEPARATOR_OFFSET] in AMOUNT_SEPARATORS:
        whole = AMOUNT_SEPARATORS_PATTERN.sub("", compact[:-AMOUNT_SEPARATOR_OFFSET])
        return f"{whole}{AMOUNT_SEPARATOR}{compact[-AMOUNT_DECIMALS:]}"
    return compact
