"""Tests for the OCR rule parser and printed URLs (S3.6, R-2.3, R-2.4, R-2.10, R-2.14)."""

from __future__ import annotations

import time
from pathlib import Path

import pytest
import yaml

from invoicebot.extract.fields import Field, without_hints
from invoicebot.extract.ocr import OcrText, OcrWord
from invoicebot.extract.ocr_parse import MAX_BUYER_NAME_CHARS, MAX_ISSUER_NAME_CHARS, parse_ocr
from invoicebot.extract.parsing_rules import ParsingRules, load_rules

ROOT = Path(__file__).resolve().parents[2]
RULES_PATH = ROOT / "config" / "parsing_rules.yaml"

# Synthetic RUCs from tests/synthetic_rucs.txt. No real RUC may appear here.
SYNTHETIC_RUC = "20000000001"
SYNTHETIC_RUC_OTHER = "51900000000"
#: A listed synthetic RUC the bare pattern matches, printed before the anchored issuer.
EARLIER_BARE_RUC = "20000000010"
WRONG_CHECK_DIGIT_RUC = "20000000002"
DEFAULT_CONFIDENCE = 0.95
LONG_FILLER = "A" * 100_000
RULE_MATCH_CAP = 50
RUC_CHECK_MODULUS = 11
RUC_CHECK_DIGIT_WRAP = 10
LONG_NAME_LETTERS = 150
LONG_URL = "https://portal.example.pe/" + "a" * 224


@pytest.fixture(scope="module")
def rules() -> ParsingRules:
    """Return the checked-in parsing rules."""
    return load_rules(RULES_PATH)


def _ocr(*lines: str) -> OcrText:
    """Return an :class:`OcrText` whose words all carry the default confidence."""
    return OcrText(
        lines=tuple(
            tuple(OcrWord(text=word, confidence=DEFAULT_CONFIDENCE) for word in line.split())
            for line in lines
        )
    )


def _fields(text: OcrText, rules: ParsingRules) -> dict[str, str]:
    """Return the values the OCR parser reads from ``text``."""
    return {name: field.value for name, field in parse_ocr(text, rules).reading.fields.items()}


def test_load_rules_config_file_returns_compiled_rules(rules: ParsingRules) -> None:
    """S3.6: the checked-in rules load and every pattern is compiled ignoring case."""
    assert rules.ruc
    assert rules.amount_patterns["total"]


def test_load_rules_pattern_without_named_group_raises(tmp_path: Path) -> None:
    """S3.6: a rule pattern that loses its named group is rejected when the file loads."""
    document = yaml.safe_load(RULES_PATH.read_text(encoding="utf-8"))
    document["date"] = r"\d{2}/\d{2}/\d{4}"
    path = tmp_path / "parsing_rules.yaml"
    path.write_text(yaml.safe_dump(document), encoding="utf-8")

    with pytest.raises(ValueError, match="lacks named group"):
        load_rules(path)


def test_load_rules_unknown_amount_field_raises(tmp_path: Path) -> None:
    """S3.6: an amount rule under a field name the readers do not produce is rejected at load."""
    document = yaml.safe_load(RULES_PATH.read_text(encoding="utf-8"))
    document["amounts"]["totl"] = ["TOTAL"]
    path = tmp_path / "parsing_rules.yaml"
    path.write_text(yaml.safe_dump(document), encoding="utf-8")

    with pytest.raises(ValueError, match="totl"):
        load_rules(path)


def test_load_rules_unknown_document_type_raises(tmp_path: Path) -> None:
    """S3.6: a tipo rule mapping to a document type code the OCR reader cannot produce is rejected."""
    document = yaml.safe_load(RULES_PATH.read_text(encoding="utf-8"))
    document["tipo"]["99"] = ["NOTA DE CRÉDITO"]
    path = tmp_path / "parsing_rules.yaml"
    path.write_text(yaml.safe_dump(document), encoding="utf-8")

    with pytest.raises(ValueError, match="99"):
        load_rules(path)


@pytest.mark.parametrize(
    "line",
    [
        pytest.param("ESTE COMPROBANTE PODRÁ SER CONSULTADO EN:", id="accented-colon"),
        pytest.param("ESTE COMPROSANTE PODRÁ SER CONSULTADO EN;", id="garble-semicolon"),
        pytest.param("Consulte su comprobante en", id="no-punctuation"),
        pytest.param("CONSULTADO EN :", id="spaced-colon"),
    ],
)
def test_anchor_pattern_matches_the_line_above_a_printed_url(rules: ParsingRules, line: str) -> None:
    """D191: the CONSULT… EN line printed above a portal address matches the anchor."""
    assert rules.anchor_pattern.search(line)


@pytest.mark.parametrize(
    "line",
    [
        pytest.param("CONSULTADO EN https://portal.example.pe", id="url-on-the-same-line"),
        pytest.param("TOTAL EN SOLES", id="no-consult-keyword"),
    ],
)
def test_anchor_pattern_does_not_match_a_line_without_an_anchor(rules: ParsingRules, line: str) -> None:
    """D191: a URL on the anchor's own line or an unrelated EN line is not an anchor."""
    assert rules.anchor_pattern.search(line) is None


def test_load_rules_anchor_pattern_that_does_not_compile_raises(tmp_path: Path) -> None:
    """D191: a printed_url_anchor that is not a valid regex is rejected when the file loads."""
    document = yaml.safe_load(RULES_PATH.read_text(encoding="utf-8"))
    document["printed_url_anchor"] = "("
    path = tmp_path / "parsing_rules.yaml"
    path.write_text(yaml.safe_dump(document), encoding="utf-8")

    with pytest.raises(ValueError, match="does not compile"):
        load_rules(path)


def test_parse_ocr_factura_reads_six_required_fields(rules: ParsingRules) -> None:
    """R-2.3: a factura with every required field reads them all with source 'ocr'."""
    text = _ocr(
        f"RUC {SYNTHETIC_RUC}",
        "FACTURA ELECTRÓNICA",
        "F001-123",
        "Fecha de emisión: 13/11/2026",
        "TOTAL S/ 12.50",
    )

    result = parse_ocr(text, rules)

    assert result.reading.document_url is None
    assert _fields(text, rules) == {
        "ruc_emisor": SYNTHETIC_RUC,
        "tipo": "01",
        "serie": "F001",
        "numero": "123",
        "fecha_emision": "2026-11-13",
        "total": "12.50",
    }
    assert all(field.source == "ocr" for field in result.reading.fields.values())
    assert all(
        field.confidence == pytest.approx(DEFAULT_CONFIDENCE) for field in result.reading.fields.values()
    )


def test_parse_ocr_boleta_reads_type_serie_and_numero(rules: ParsingRules) -> None:
    """R-2.3: a boleta with B001-123 reads tipo 03, serie B001 and numero 123."""
    fields = _fields(_ocr(f"RUC {SYNTHETIC_RUC}", "BOLETA ELECTRÓNICA", "B001-123"), rules)

    assert (fields["tipo"], fields["serie"], fields["numero"]) == ("03", "B001", "123")


def test_parse_ocr_serie_letter_o_is_read_as_zero(rules: ParsingRules) -> None:
    """S0.3: FOO1-123 read with the letter O becomes serie F001 and numero 123."""
    fields = _fields(_ocr(f"RUC {SYNTHETIC_RUC}", "FOO1-123"), rules)

    assert (fields["serie"], fields["numero"]) == ("F001", "123")


@pytest.mark.parametrize(
    ("lines", "numero"),
    [
        pytest.param(
            ("AV. JAVIER PRADO ESTE 4200 - 302 SURCO", "FACTURA ELECTRONICA", "F001-123"),
            "123",
            id="address-before-serie",
        ),
        pytest.param(("FECHA: 2026-11-10", "F001-123"), "123", id="iso-date-before-serie"),
        pytest.param(("BASE-12 F001-9",), "9", id="word-before-serie"),
    ],
)
def test_parse_ocr_serie_numero_skips_number_like_noise(
    rules: ParsingRules, lines: tuple[str, ...], numero: str
) -> None:
    """R-2.3: a dash-joined number or word before the printed serie is not read as serie-numero."""
    fields = _fields(_ocr(*lines), rules)

    assert (fields["serie"], fields["numero"]) == ("F001", numero)


def test_parse_ocr_four_digit_serie_is_read_without_a_letter_serie(rules: ParsingRules) -> None:
    """R-2.3: a four-digit serie is still read when no letter serie is printed."""
    fields = _fields(_ocr(f"RUC {SYNTHETIC_RUC}", "0001-123"), rules)

    assert (fields["serie"], fields["numero"]) == ("0001", "123")


def test_parse_ocr_date_with_a_lost_hyphen_is_not_a_serie(rules: ParsingRules) -> None:
    """D211: a date read as 2026-0222, with a hyphen lost, is not read as serie 2026 and numero 222."""
    fields = _fields(_ocr(f"RUC {SYNTHETIC_RUC}", "2026-0222 00 17:34"), rules)

    assert "serie" not in fields
    assert "numero" not in fields


@pytest.mark.parametrize(
    ("line", "serie", "numero"),
    [
        pytest.param("0001-0222", "0001", "222", id="not-year-shaped"),
        pytest.param("2026-1399", "2026", "1399", id="not-a-valid-date"),
    ],
)
def test_parse_ocr_four_digit_serie_that_is_not_a_date_is_read(
    rules: ParsingRules, line: str, serie: str, numero: str
) -> None:
    """D211: a four-digit serie and numero that do not form a yyyy-mmdd date are still read."""
    fields = _fields(_ocr(f"RUC {SYNTHETIC_RUC}", line), rules)

    assert (fields["serie"], fields["numero"]) == (serie, numero)


def test_parse_ocr_alphanumeric_letter_serie_outranks_an_address(rules: ParsingRules) -> None:
    """R-2.4: a valid letter serie with letters after the first, such as FA01, is still a letter serie."""
    fields = _fields(_ocr("JR. PUNO 1050 - 201", "FA01-55"), rules)

    assert (fields["serie"], fields["numero"]) == ("FA01", "55")


def test_parse_ocr_document_without_total_has_no_total_field(rules: ParsingRules) -> None:
    """R-2.13: a document that never prints a total gives no total field."""
    fields = _fields(_ocr(f"RUC {SYNTHETIC_RUC}", "FACTURA ELECTRÓNICA", "F001-123"), rules)

    assert "total" not in fields


def test_parse_ocr_invalid_ruc_before_valid_ruc_is_skipped(rules: ParsingRules) -> None:
    """R-2.4: an 11-digit number with a bad check digit is not read as the issuer."""
    fields = _fields(_ocr(f"RUC {WRONG_CHECK_DIGIT_RUC}", f"RUC {SYNTHETIC_RUC}"), rules)

    assert fields["ruc_emisor"] == SYNTHETIC_RUC
    assert "num_doc_adq" not in fields


def test_parse_ocr_two_valid_rucs_read_issuer_and_buyer(rules: ParsingRules) -> None:
    """R-2.4: the first valid RUC is the issuer and the next distinct one the buyer."""
    result = parse_ocr(_ocr(f"RUC {SYNTHETIC_RUC}", f"RUC {SYNTHETIC_RUC_OTHER}"), rules)
    fields = result.reading.fields

    assert fields["ruc_emisor"].value == SYNTHETIC_RUC
    assert fields["num_doc_adq"].value == SYNTHETIC_RUC_OTHER
    assert fields["tipo_doc_adq"].value == "6"
    assert fields["tipo_doc_adq"].flag == "inferred"
    assert fields["tipo_doc_adq"].confidence == fields["num_doc_adq"].confidence


def test_parse_ocr_reads_charges_when_printed(rules: ParsingRules) -> None:
    """R-2.14: RECARGO and ICBPER lines are read as service_charge and icbper."""
    fields = _fields(_ocr(f"RUC {SYNTHETIC_RUC}", "RECARGO AL CONSUMO 5.00", "ICBPER 0.50"), rules)

    assert fields["service_charge"] == "5.00"
    assert fields["icbper"] == "0.50"


@pytest.mark.parametrize(
    ("line", "expected"),
    [
        pytest.param("RC: S/ 2.03", "2.03", id="rc-colon"),
        pytest.param("RC; S/ 1.24", "1.24", id="rc-semicolon"),
        pytest.param("RC (4.0%): S/ 1.01", "1.01", id="rc-rate"),
        pytest.param("R.Cons DL25988 10.00% S/ : 2.80", "2.80", id="r-cons-dl"),
        pytest.param("ARC 2.03", None, id="arc-is-not-rc"),
        pytest.param("RCP 2.03", None, id="rcp-is-not-rc"),
        pytest.param("PRC: 2.03", None, id="prc-is-not-rc"),
        pytest.param("RC COLA 2.50", None, id="rc-cola-item-is-not-rc"),
        pytest.param("RC EXPORT SAC 2.50", None, id="rc-name-is-not-rc"),
    ],
)
def test_parse_ocr_reads_recargo_al_consumo_labels(
    rules: ParsingRules, line: str, expected: str | None
) -> None:
    """D224: RC and R.Cons DL labels read as service_charge; look-alikes and a bare RC do not."""
    fields = _fields(_ocr(f"RUC {SYNTHETIC_RUC}", line), rules)

    assert fields.get("service_charge") == expected


def test_parse_ocr_low_confidence_words_lower_field_confidence(rules: ParsingRules) -> None:
    """R-2.6: a field's confidence is the mean confidence of the words its match covers."""
    text = OcrText(
        lines=(
            (OcrWord(text="RUC", confidence=DEFAULT_CONFIDENCE), OcrWord(text=SYNTHETIC_RUC, confidence=0.5)),
            (OcrWord(text="FACTURA", confidence=1.0), OcrWord(text="ELECTRÓNICA", confidence=0.4)),
        )
    )

    fields = parse_ocr(text, rules).reading.fields

    assert fields["ruc_emisor"].confidence == pytest.approx(0.5)
    assert fields["tipo"].confidence == pytest.approx(0.7)


@pytest.mark.parametrize(
    ("line", "expected"),
    [
        pytest.param("IMPORTE TOTAL S/ 1,234.50", "1234.50", id="importe-total"),
        pytest.param("TOTAL: 12,50", "12.50", id="total-colon-comma"),
        pytest.param("TOTAL 49.90", "49.90", id="plain-total"),
        pytest.param("SUB TOTAL 10.00", None, id="sub-total-is-not-total"),
    ],
)
def test_parse_ocr_total_from_printed_line(rules: ParsingRules, line: str, expected: str | None) -> None:
    """R-2.14: the total is read from the amount the total keyword anchors."""
    fields = _fields(_ocr(f"RUC {SYNTHETIC_RUC}", line), rules)

    if expected is None:
        assert "total" not in fields
    else:
        assert fields["total"] == expected


@pytest.mark.parametrize(
    ("line", "field", "expected"),
    [
        pytest.param("I.G.V. 18.00% 9.00", "igv", "9.00", id="igv-rate-before-amount"),
        pytest.param("IGV (18%) S/ 9.00", "igv", "9.00", id="igv-rate-in-parentheses"),
        pytest.param("SUB-TOTAL 50.00", "total", None, id="sub-total-is-not-total"),
        pytest.param("SERVICIO DE LAVADO 25.00", "service_charge", None, id="service-line-is-not-a-charge"),
        pytest.param("RECARGO POR SERVICIO 5.00", "service_charge", "5.00", id="recargo-is-a-charge"),
    ],
)
def test_parse_ocr_amount_line_not_misread(
    rules: ParsingRules, line: str, field: str, expected: str | None
) -> None:
    """R-2.14: a printed rate, sub-total or service line does not hide the amount behind it."""
    fields = _fields(_ocr(f"RUC {SYNTHETIC_RUC}", line), rules)

    if expected is None:
        assert field not in fields
    else:
        assert fields[field] == expected


@pytest.mark.parametrize(
    ("line", "field", "expected"),
    [
        pytest.param("IGV 18% 17.20", "igv", "17.20", id="igv-plain"),
        pytest.param("TGV 18% 17.20", "igv", "17.20", id="igv-t-for-i"),
        pytest.param("1GV 17.20", "igv", "17.20", id="igv-one-for-i"),
        pytest.param("I.G.V. 17.20", "igv", "17.20", id="igv-dotted"),
        pytest.param("OP. GRAVADA 95.60", "base", "95.60", id="base-op-dot"),
        pytest.param("DP. GRAVADA 95.60", "base", "95.60", id="base-d-for-o"),
        pytest.param("OP .GRAVADA 95.60", "base", "95.60", id="base-space-before-dot"),
        pytest.param("0P GRAVADAS 95.60", "base", "95.60", id="base-zero-for-o"),
        pytest.param("TOTAL IGV 17.20", "total", None, id="total-igv-is-not-total"),
        pytest.param("GRAVADA 95.60", "base", None, id="gravada-without-op-is-no-base"),
    ],
)
def test_parse_ocr_ocr_misread_igv_and_base_labels(
    rules: ParsingRules, line: str, field: str, expected: str | None
) -> None:
    """D216: an OCR-garbled IGV or OP. GRAVADA label is still read; TOTAL IGV and a bare GRAVADA are not."""
    fields = _fields(_ocr(f"RUC {SYNTHETIC_RUC}", line), rules)

    if expected is None:
        assert field not in fields
    else:
        assert fields[field] == expected


def test_parse_ocr_dash_date_becomes_iso(rules: ParsingRules) -> None:
    """R-2.3: a dd-mm-yyyy date is read as an ISO date."""
    fields = _fields(_ocr(f"RUC {SYNTHETIC_RUC}", "Fecha: 13-11-2026"), rules)

    assert fields["fecha_emision"] == "2026-11-13"


@pytest.mark.parametrize(
    ("line", "expected"),
    [
        pytest.param("FECHA DE EMISION: 29- 10- 2026 01: 32 PM", "2026-10-29", id="spaced-dd-mm-yyyy"),
        pytest.param("FECHA: 2026 -10- 29", "2026-10-29", id="spaced-iso"),
        pytest.param("FECHA: 29-10-2026", "2026-10-29", id="unspaced"),
        pytest.param("FECHA: 29 10 2026", None, id="no-separator"),
    ],
)
def test_parse_ocr_date_with_spaces_around_separators(
    rules: ParsingRules, line: str, expected: str | None
) -> None:
    """D212: spaces around a date separator are tolerated; a date with no separator is not read."""
    fields = _fields(_ocr(f"RUC {SYNTHETIC_RUC}", line), rules)

    assert fields.get("fecha_emision") == expected


@pytest.mark.parametrize(
    ("lines", "field", "misread"),
    [
        pytest.param(("TOTAL ITEMS 3", "125.50"), "total", "3125.50", id="total-across-lines"),
        pytest.param(("IGV 18", "100.00"), "igv", "18100.00", id="igv-across-lines"),
    ],
)
def test_parse_ocr_amount_does_not_join_across_lines(
    rules: ParsingRules, lines: tuple[str, ...], field: str, misread: str
) -> None:
    """R-2.14: a space in the thousands group never spans a line break."""
    fields = _fields(_ocr(f"RUC {SYNTHETIC_RUC}", *lines), rules)

    assert field not in fields
    assert fields.get(field) != misread


def test_parse_ocr_serie_without_type_keyword_infers_tipo(rules: ParsingRules) -> None:
    """R-2.3: without a FACTURA keyword, the serie's first letter infers tipo."""
    fields = parse_ocr(_ocr(f"RUC {SYNTHETIC_RUC}", "F001-123"), rules).reading.fields

    assert fields["tipo"].value == "01"
    assert fields["tipo"].flag == "inferred"
    assert fields["tipo"].confidence == fields["serie"].confidence


def test_parse_ocr_ruc_after_text_cap_is_not_read(rules: ParsingRules) -> None:
    """R-9.2: a RUC printed after the 64 KB text cap is never parsed."""
    fields = _fields(_ocr(f"{LONG_FILLER} {SYNTHETIC_RUC}"), rules)

    assert "ruc_emisor" not in fields


def test_parse_ocr_ruc_before_text_cap_is_read(rules: ParsingRules) -> None:
    """R-9.2: a RUC printed before the 64 KB text cap is still read."""
    fields = _fields(_ocr(f"{SYNTHETIC_RUC} {LONG_FILLER}"), rules)

    assert fields["ruc_emisor"] == SYNTHETIC_RUC


def test_parse_ocr_rule_with_sixty_rejected_matches_stops_at_cap(rules: ParsingRules) -> None:
    """R-9.2: a rule stops after 50 matches, so a valid 60th candidate is never read."""
    rejected = " ".join([WRONG_CHECK_DIGIT_RUC] * (RULE_MATCH_CAP + 10))

    fields = _fields(_ocr(f"{rejected} {SYNTHETIC_RUC}"), rules)

    assert "ruc_emisor" not in fields


def test_parse_ocr_rule_with_forty_nine_rejected_matches_reads_next(rules: ParsingRules) -> None:
    """R-9.2: a valid candidate within the first 50 rule matches is read."""
    rejected = " ".join([WRONG_CHECK_DIGIT_RUC] * (RULE_MATCH_CAP - 1))

    fields = _fields(_ocr(f"{rejected} {SYNTHETIC_RUC}"), rules)

    assert fields["ruc_emisor"] == SYNTHETIC_RUC


def test_parse_ocr_reads_printed_url_with_scheme(rules: ParsingRules) -> None:
    """D189: the first https address printed on the ticket is kept as the printed URL."""
    reading = parse_ocr(_ocr("Consulte su comprobante en https://portal.example.pe/tienda"), rules).reading

    assert reading.printed_url == "https://portal.example.pe/tienda"


def test_parse_ocr_reads_bare_printed_url_without_trailing_dot(rules: ParsingRules) -> None:
    """D189: a bare host and path become an https URL and the sentence's dot is dropped."""
    reading = parse_ocr(_ocr("portal.example.pe/tienda."), rules).reading

    assert reading.printed_url == "https://portal.example.pe/tienda"


def test_parse_ocr_printed_url_scheme_and_host_are_normalized(rules: ParsingRules) -> None:
    """D189: an uppercase http URL becomes https with a lowercase host and keeps the path."""
    reading = parse_ocr(_ocr("HTTP://Facturas.Example.PE/consulta"), rules).reading

    assert reading.printed_url == "https://facturas.example.pe/consulta"


def test_parse_ocr_skips_a_sunat_printed_url(rules: ParsingRules) -> None:
    """D189: SUNAT's generic query page is skipped and the next printed address is kept."""
    reading = parse_ocr(_ocr("www.sunat.gob.pe/consulta https://portal.example.pe/x"), rules).reading

    assert reading.printed_url == "https://portal.example.pe/x"


def test_parse_ocr_skips_a_sunat_look_alike_printed_url(rules: ParsingRules) -> None:
    """R-5.2, D227: a printed SUNAT look-alike is skipped like SUNAT itself and the next address is kept."""
    reading = parse_ocr(_ocr("https://5unat.gob.pe/consulta https://portal.example.pe/x"), rules).reading

    assert reading.printed_url == "https://portal.example.pe/x"


def test_parse_ocr_does_not_read_an_email_as_printed_url(rules: ParsingRules) -> None:
    """D189: an e-mail address alone is not a printed URL."""
    reading = parse_ocr(_ocr("ventas@example.pe"), rules).reading

    assert reading.printed_url is None


def test_parse_ocr_text_without_an_address_has_no_printed_url(rules: ParsingRules) -> None:
    """D189: a ticket that prints no web address has no printed URL."""
    reading = parse_ocr(_ocr(f"RUC {SYNTHETIC_RUC}", "TOTAL S/ 12.50"), rules).reading

    assert reading.printed_url is None


def test_parse_ocr_too_long_printed_url_is_not_kept(rules: ParsingRules) -> None:
    """D189: a printed URL longer than 200 characters is not kept."""
    reading = parse_ocr(_ocr(f"Consulte en {LONG_URL}"), rules).reading

    assert len(LONG_URL) == 250
    assert reading.printed_url is None


def test_parse_ocr_printed_url_does_not_change_the_fields(rules: ParsingRules) -> None:
    """D189: adding a printed URL to a ticket leaves every field it already read unchanged."""
    without_url = _ocr(
        f"RUC {SYNTHETIC_RUC}",
        "FACTURA ELECTRÓNICA",
        "F001-123",
        "Fecha de emisión: 13/11/2026",
        "TOTAL S/ 12.50",
    )
    with_url = _ocr(
        f"RUC {SYNTHETIC_RUC}",
        "FACTURA ELECTRÓNICA",
        "F001-123",
        "Fecha de emisión: 13/11/2026",
        "TOTAL S/ 12.50",
        "Consulte su comprobante en https://portal.example.pe/tienda",
    )

    assert _fields(with_url, rules) == _fields(without_url, rules)
    assert parse_ocr(with_url, rules).reading.printed_url == "https://portal.example.pe/tienda"


@pytest.mark.parametrize("unsafe", ["‮", "​", "ñ", " "])
def test_parse_ocr_printed_url_path_stops_at_a_non_ascii_character(rules: ParsingRules, unsafe: str) -> None:
    """D189: a bidi, zero-width or other non-ASCII character ends the printed path and is never kept."""
    reading = parse_ocr(_ocr(f"https://portal.example.pe/con{unsafe}sulta"), rules).reading

    assert reading.printed_url == "https://portal.example.pe/con"


def test_parse_ocr_skips_a_punycode_printed_host(rules: ParsingRules) -> None:
    """D189: an internationalized (xn--) host is skipped, so a lookalike domain is never offered."""
    reading = parse_ocr(_ocr("https://xn--sunt-gra.pe/x https://portal.example.pe/y"), rules).reading

    assert reading.printed_url == "https://portal.example.pe/y"


def test_parse_ocr_misread_ruc_separator_keeps_issuer_and_buyer(rules: ParsingRules) -> None:
    """D198: a '!' read for the ':' after RUC still anchors the issuer; the buyer's RUC is num_doc_adq."""
    text = _ocr(
        "BODEGA EJEMPLO SAC",
        "AV EJEMPLO 123",
        f"RUC! {SYNTHETIC_RUC}",
        "FACTURA ELECTRÓNICA",
        "CLIENTE: EMPRESA CLIENTE SAC",
        f"RUC: {SYNTHETIC_RUC_OTHER}",
    )

    fields = _fields(text, rules)

    assert fields["ruc_emisor"] == SYNTHETIC_RUC
    assert fields["num_doc_adq"] == SYNTHETIC_RUC_OTHER


@pytest.mark.parametrize("separator", ["|", ";", ",", "!", "[", "]"])
def test_parse_ocr_ruc_separator_misreads_anchor_the_issuer(rules: ParsingRules, separator: str) -> None:
    """D198: '|', ';', ',', '!', '[' or ']' after RUC anchors the issuer ahead of an earlier bare RUC."""
    text = _ocr(f"REF {EARLIER_BARE_RUC}", f"RUC{separator} {SYNTHETIC_RUC}")

    assert _fields(text, rules)["ruc_emisor"] == SYNTHETIC_RUC


BUYER_RUC = "20000000028"


@pytest.mark.parametrize("label", ["SR.:", "SRES.:", "SEÑOR(ES):", "SENOR:", "CLIENTE:", "ADQUIRIENTE:"])
def test_buyer_label_matches_every_printed_form(rules: ParsingRules, label: str) -> None:
    """D198: each buyer label form starting a line, with the punctuation OCR keeps after it, matches."""
    assert rules.buyer_label.search(f"{label} EMPRESA SAC")


def test_parse_ocr_ruc_under_buyer_label_alone_is_no_issuer(rules: ParsingRules) -> None:
    """D198: a lone RUC under CLIENTE is the buyer's; there is no ruc_emisor."""
    fields = _fields(_ocr("CLIENTE: EMPRESA SAC", f"RUC: {BUYER_RUC}"), rules)

    assert "ruc_emisor" not in fields
    assert fields["num_doc_adq"] == BUYER_RUC
    assert fields["tipo_doc_adq"] == "6"


def test_parse_ocr_issuer_on_top_and_buyer_under_label(rules: ParsingRules) -> None:
    """D198: the RUC at the top is the issuer and the one under CLIENTE is the buyer."""
    fields = _fields(_ocr(f"RUC: {SYNTHETIC_RUC}", "CLIENTE: EMPRESA SAC", f"RUC: {BUYER_RUC}"), rules)

    assert fields["ruc_emisor"] == SYNTHETIC_RUC
    assert fields["num_doc_adq"] == BUYER_RUC


def test_parse_ocr_buyer_ruc_on_the_label_line_is_not_the_issuer(rules: ParsingRules) -> None:
    """D198: a RUC on the SEÑOR(ES) line itself is the buyer's."""
    fields = _fields(
        _ocr(
            f"SEÑOR(ES): EMPRESA SAC RUC {BUYER_RUC}",
            "AV EJEMPLO 123",
            "LIMA",
            "TELEFONO",
            f"RUC: {SYNTHETIC_RUC}",
        ),
        rules,
    )

    assert fields["ruc_emisor"] == SYNTHETIC_RUC
    assert fields["num_doc_adq"] == BUYER_RUC


def test_parse_ocr_buyer_label_three_lines_above_does_not_make_a_buyer(rules: ParsingRules) -> None:
    """D198: a RUC more than two lines below the buyer label stays the issuer's."""
    text = _ocr("CLIENTE: EMPRESA SAC", "AV EJEMPLO 123", "LIMA", f"RUC: {SYNTHETIC_RUC}")

    fields = _fields(text, rules)

    assert fields["ruc_emisor"] == SYNTHETIC_RUC
    assert "num_doc_adq" not in fields


@pytest.mark.parametrize(
    "line", ["INVERSIONES EL SEÑOR DE SIPAN SAC", "SEÑOR DE LUREN SAC", f"RUC: {SYNTHETIC_RUC} SEÑOR(ES): X"]
)
def test_buyer_label_needs_the_line_start_and_a_separator(rules: ParsingRules, line: str) -> None:
    """D198: SEÑOR inside an issuer name, without a separator or after other text, is no buyer label."""
    assert not rules.buyer_label.search(line)


def test_parse_ocr_issuer_named_senor_keeps_its_ruc(rules: ParsingRules) -> None:
    """D198: an issuer whose name holds SEÑOR keeps the RUC printed under it."""
    fields = _fields(_ocr("INVERSIONES EL SEÑOR DE SIPAN SAC", f"RUC: {SYNTHETIC_RUC}"), rules)

    assert fields["ruc_emisor"] == SYNTHETIC_RUC
    assert "num_doc_adq" not in fields


def test_parse_ocr_labelled_buyer_wins_over_a_second_unlabelled_ruc(rules: ParsingRules) -> None:
    """D198: with two unlabelled RUCs and one under CLIENTE, the labelled one is the buyer."""
    text = _ocr(
        f"RUC: {SYNTHETIC_RUC}", f"REF {EARLIER_BARE_RUC}", "CLIENTE: EMPRESA SAC", f"RUC: {BUYER_RUC}"
    )

    fields = _fields(text, rules)

    assert fields["ruc_emisor"] == SYNTHETIC_RUC
    assert fields["num_doc_adq"] == BUYER_RUC


def test_parse_ocr_ruc_with_letter_o_is_repaired_and_inferred(rules: ParsingRules) -> None:
    """D212: letters O read in place of zeros are repaired and the RUC is flagged inferred."""
    field = parse_ocr(_ocr("RUC: 2OOOOOOOOO1"), rules).reading.fields["ruc_emisor"]

    assert field.value == SYNTHETIC_RUC
    assert field.flag == "inferred"


def test_parse_ocr_ruc_with_slash_reads_as_seven(rules: ParsingRules) -> None:
    """D212: a slash read in place of a 7 is repaired and the RUC is flagged inferred."""
    field = parse_ocr(_ocr("RUC: 200000000/9"), rules).reading.fields["ruc_emisor"]

    assert field.value == "20000000079"
    assert field.flag == "inferred"


def test_parse_ocr_repaired_ruc_failing_check_digit_is_not_read(rules: ParsingRules) -> None:
    """D212: a repaired RUC that fails the check digit is dropped."""
    assert "ruc_emisor" not in _fields(_ocr("RUC: 2OOOOOOOOO2"), rules)


def test_parse_ocr_clean_ruc_is_not_flagged(rules: ParsingRules) -> None:
    """D212: a RUC read as 11 digits is unchanged and carries no flag."""
    field = parse_ocr(_ocr(f"RUC: {SYNTHETIC_RUC}"), rules).reading.fields["ruc_emisor"]

    assert field.value == SYNTHETIC_RUC
    assert field.flag is None


def test_parse_ocr_bare_ruc_with_letters_is_not_repaired(rules: ParsingRules) -> None:
    """D212: without the RUC keyword a letter-bearing string is never repaired."""
    assert "ruc_emisor" not in _fields(_ocr("2OOOOOOOOO1"), rules)


def test_parse_ocr_repaired_ruc_under_buyer_label_is_the_buyer(rules: ParsingRules) -> None:
    """D212: a repaired RUC under CLIENTE goes to num_doc_adq, flagged inferred."""
    fields = parse_ocr(_ocr("CLIENTE: EMPRESA SAC", "RUC: 2OOOOOOOOO1"), rules).reading.fields

    assert "ruc_emisor" not in fields
    assert fields["num_doc_adq"].value == SYNTHETIC_RUC
    assert fields["num_doc_adq"].flag == "inferred"


def _with_check_digit(body: str) -> str:
    """Return the synthetic ten-digit ``body`` with the RUC check digit appended (D213)."""
    weights = (5, 4, 3, 2, 7, 6, 5, 4, 3, 2)
    total = sum(int(digit) * weight for digit, weight in zip(body, weights, strict=True))
    return body + str((RUC_CHECK_MODULUS - total % RUC_CHECK_MODULUS) % RUC_CHECK_DIGIT_WRAP)


@pytest.mark.parametrize(
    "line",
    ["XX AN CLIENTE: RK EXPORT PERU SAC", "CLIENTE: X", "Señor(es): X", "SR.: X", "ADQUIRIENTE; X"],
)
def test_buyer_label_matches_clients_after_text_and_line_start_forms(rules: ParsingRules, line: str) -> None:
    """D213: CLIENTE may follow other text; the existing line-start forms still match."""
    assert rules.buyer_label.search(line)


@pytest.mark.parametrize("line", ["MI CLIENTE", "XX SR.: EMPRESA"])
def test_buyer_label_refuses_unpunctuated_cliente_and_mid_line_sr(rules: ParsingRules, line: str) -> None:
    """D213: CLIENTE needs its punctuation and SR stays at the line start."""
    assert not rules.buyer_label.search(line)


def test_parse_ocr_failed_buyer_ruc_keeps_unchecked_ruc_and_name(rules: ParsingRules) -> None:
    """D213: a buyer RUC failing the check digit and the name are kept as inferred hints."""
    fields = parse_ocr(
        _ocr("CLIENTE: RC EXPORT PLRU SAC", f"RUC: {WRONG_CHECK_DIGIT_RUC}"), rules
    ).reading.fields

    assert "num_doc_adq" not in fields
    assert fields["num_doc_adq_unchecked"].value == WRONG_CHECK_DIGIT_RUC
    assert fields["num_doc_adq_unchecked"].flag == "inferred"
    assert fields["nombre_adq"].value == "RC EXPORT PLRU SAC"
    assert fields["nombre_adq"].flag == "inferred"
    assert fields["nombre_adq"].source == "ocr"


def test_parse_ocr_valid_buyer_ruc_adds_no_hints(rules: ParsingRules) -> None:
    """D213: a buyer RUC that passes the check digit gives num_doc_adq and neither hint."""
    valid = _with_check_digit("2012345678")
    fields = _fields(_ocr("CLIENTE: EMPRESA SAC", f"RUC: {valid}"), rules)

    assert fields["num_doc_adq"] == valid
    assert "num_doc_adq_unchecked" not in fields
    assert "nombre_adq" not in fields


def test_parse_ocr_buyer_label_without_a_name_gives_no_nombre(rules: ParsingRules) -> None:
    """D213: CLIENTE: - holds fewer than three letters, so there is no nombre_adq."""
    assert "nombre_adq" not in _fields(_ocr("CLIENTE: -"), rules)


def test_parse_ocr_long_buyer_name_is_cut(rules: ParsingRules) -> None:
    """D213: a 150-letter name is cut to MAX_BUYER_NAME_CHARS characters."""
    fields = _fields(_ocr("CLIENTE: " + "A" * LONG_NAME_LETTERS), rules)

    assert len(fields["nombre_adq"]) == MAX_BUYER_NAME_CHARS


def test_parse_ocr_mid_line_cliente_label_does_not_make_a_valid_ruc_the_buyer(rules: ParsingRules) -> None:
    """D213: a RUC under ATENCION AL CLIENTE: is not the buyer's; only a line-start label marks one."""
    fields = _fields(_ocr("ATENCION AL CLIENTE: 0800 12345", f"RUC: {BUYER_RUC}"), rules)
    assert fields.get("ruc_emisor") == BUYER_RUC
    assert "num_doc_adq" not in fields


def test_parse_ocr_buyer_name_skips_a_label_line_without_a_name(rules: ParsingRules) -> None:
    """D213: ATENCION AL CLIENTE: with a phone number gives no name; the later CLIENTE: line does."""
    fields = _fields(_ocr("ATENCION AL CLIENTE: 0800 12345", "CLIENTE: ACME SAC"), rules)
    assert fields.get("nombre_adq") == "ACME SAC"


def test_parse_ocr_issuer_name_joins_the_lines_above_the_ruc(rules: ParsingRules) -> None:
    """D216: two name lines above RUC: 20... join, with a space, into the nombre_emisor hint."""
    fields = parse_ocr(
        _ocr("ACME COMERCIAL", "SOCIEDAD ANONIMA CERRADA", f"RUC: {SYNTHETIC_RUC}"), rules
    ).reading.fields
    assert fields["nombre_emisor"].value == "ACME COMERCIAL SOCIEDAD ANONIMA CERRADA"
    assert fields["nombre_emisor"].flag == "inferred"
    assert fields["nombre_emisor"].confidence == DEFAULT_CONFIDENCE


def test_parse_ocr_issuer_name_stops_at_a_buyer_label(rules: ParsingRules) -> None:
    """D222: the issuer-name hint takes only the lines after a buyer label, never the buyer's name."""
    fields = _fields(
        _ocr("ACME COMERCIAL", "CLIENTE: ACME SAC", "MOZO: X", "CAJA 1", f"RUC: {SYNTHETIC_RUC}"), rules
    )
    assert fields["ruc_emisor"] == SYNTHETIC_RUC
    assert fields["nombre_emisor"] == "MOZO: X CAJA 1"


def test_parse_ocr_issuer_name_without_a_buyer_label_keeps_three_lines(rules: ParsingRules) -> None:
    """D222: with no buyer label, the three lines above the RUC are the issuer-name hint, as before."""
    fields = _fields(_ocr("ACME", "COMERCIAL", "SAC", f"RUC: {SYNTHETIC_RUC}"), rules)
    assert fields["nombre_emisor"] == "ACME COMERCIAL SAC"


def test_parse_ocr_issuer_name_needs_a_line_above_the_ruc(rules: ParsingRules) -> None:
    """D216: a RUC on the first line has nothing above it, so there is no nombre_emisor hint."""
    fields = _fields(_ocr(f"RUC: {SYNTHETIC_RUC}", "ACME COMERCIAL"), rules)
    assert fields["ruc_emisor"] == SYNTHETIC_RUC
    assert "nombre_emisor" not in fields


def test_parse_ocr_issuer_name_is_cut_to_the_cap(rules: ParsingRules) -> None:
    """D216: a 300-character line above the RUC is cut to MAX_ISSUER_NAME_CHARS characters."""
    fields = _fields(_ocr("A" * 300, f"RUC: {SYNTHETIC_RUC}"), rules)
    assert len(fields["nombre_emisor"]) == MAX_ISSUER_NAME_CHARS == 120


def _label_text(label_line: str, ruc_line: str) -> OcrText:
    """Return OCR text with an invalid RUC above the title, then ``label_line`` and ``ruc_line`` (D222)."""
    return _ocr(f"RUC: {WRONG_CHECK_DIGIT_RUC}", "FACTURA ELECTRONICA", label_line, ruc_line)


@pytest.mark.parametrize(
    "label_line",
    [
        "CLIENTE < ACME SAC",
        "CLIENTE > ACME SAC",
        "CLIENTE ACME SAC",
        "CLIENTE- ACME SAC",
        "SEÑOR(ES) < ACME SAC",
    ],
)
def test_parse_ocr_misread_buyer_label_makes_the_ruc_below_the_buyers(
    rules: ParsingRules, label_line: str
) -> None:
    """D222: a line-start label with `<`, `>`, `-` or no separator marks the RUC below as the buyer's."""
    fields = _fields(_label_text(label_line, f"RUC: {BUYER_RUC}"), rules)

    assert fields["num_doc_adq"] == BUYER_RUC
    assert "ruc_emisor" not in fields


def test_parse_ocr_cliente_inside_a_line_is_no_buyer_label(rules: ParsingRules) -> None:
    """D222: ATENCION AL CLIENTE mid-line is no buyer line; the RUC below stays the issuer's."""
    fields = _fields(_label_text("ATENCION AL CLIENTE 01-800", f"RUC: {BUYER_RUC}"), rules)

    assert fields["ruc_emisor"] == BUYER_RUC
    assert "num_doc_adq" not in fields


def test_parse_ocr_issuer_name_with_senor_is_no_buyer_label(rules: ParsingRules) -> None:
    """D222: an issuer name line starting EL SEÑOR is no buyer line; the RUC below stays the issuer's."""
    fields = _fields(_label_text("EL SEÑOR DE LOS MILAGROS SAC", f"RUC: {BUYER_RUC}"), rules)

    assert fields["ruc_emisor"] == BUYER_RUC
    assert "num_doc_adq" not in fields


@pytest.mark.parametrize(
    "line",
    [
        pytest.param("Op... Grayadas. S/ 84.75", id="dots-and-y-typo"),
        pytest.param("Operaciones gravadas. S/:84,75", id="full-word-comma-decimal"),
        pytest.param("OP. GRAVADA 84.75", id="singular-with-dot"),
        pytest.param("OP . . GRAVADAS 84.75", id="spaced-dots"),
        pytest.param("0P GRABADAS 84.75", id="zero-and-b-typo"),
    ],
)
def test_parse_ocr_base_label_variants_read_amount(rules: ParsingRules, line: str) -> None:
    """D223: the taxable-base label survives OCR typos, a spelled-out word and stray dots."""
    fields = _fields(_ocr(f"RUC {SYNTHETIC_RUC}", line), rules)

    assert fields["base"] == "84.75"


def test_parse_ocr_base_exonerated_line_is_not_base(rules: ParsingRules) -> None:
    """D223: an exonerated-operations line is not read as the taxable base."""
    fields = _fields(_ocr(f"RUC {SYNTHETIC_RUC}", "Operaciones exoneradas S/ 0.00"), rules)

    assert "base" not in fields


@pytest.mark.parametrize(
    "line",
    [
        pytest.param("TGV: S/ 15.25", id="tgv"),
        pytest.param("TOY: S/ 15.25", id="toy"),
        pytest.param("JOY: 15.25", id="joy"),
        pytest.param("I.G.V. 15.25", id="dotted"),
        pytest.param("IGV (18%): 15.25", id="with-rate"),
    ],
)
def test_parse_ocr_igv_label_variants_read_amount(rules: ParsingRules, line: str) -> None:
    """D223: the IGV label survives OCR typos and stray dots."""
    fields = _fields(_ocr(f"RUC {SYNTHETIC_RUC}", line), rules)

    assert fields["igv"] == "15.25"


@pytest.mark.parametrize(
    "line",
    [
        pytest.param("TOYOTA 15.25", id="toyota"),
        pytest.param("IGVA 15.25", id="igva"),
        pytest.param("PILA 10V 2.50", id="pila-10v"),
        pytest.param("CARGADOR 1 0V 2.50", id="cargador-1-0v"),
    ],
)
def test_parse_ocr_igv_lookalike_words_are_not_igv(rules: ParsingRules, line: str) -> None:
    """D223, D224: a longer word, or a `10V` item, that only looks like the IGV label is not read as IGV."""
    fields = _fields(_ocr(f"RUC {SYNTHETIC_RUC}", line), rules)

    assert "igv" not in fields


@pytest.mark.parametrize(
    "line",
    [
        pytest.param("Sub-Total: S/ 84.75", id="hyphen"),
        pytest.param("sub total 84,75", id="space-comma"),
        pytest.param("sub-Totali S/ 84.75", id="ocr-suffix"),
        pytest.param("SUBTOTAL 84.75", id="joined"),
    ],
)
def test_parse_ocr_sub_total_label_variants_read_sub_total(rules: ParsingRules, line: str) -> None:
    """D223: a sub-total line is read as sub_total and never as the base."""
    fields = _fields(_ocr(f"RUC {SYNTHETIC_RUC}", line), rules)

    assert fields["sub_total"] == "84.75"
    assert "base" not in fields


def test_parse_ocr_sub_total_line_does_not_become_total(rules: ParsingRules) -> None:
    """D223: the total keyword's SUB lookbehind still holds next to a sub-total line."""
    fields = _fields(_ocr(f"RUC {SYNTHETIC_RUC}", "Sub-Total: 84.75", "TOTAL 100.00"), rules)

    assert fields["total"] == "100.00"
    assert fields["sub_total"] == "84.75"


def _dni_fields(rules: ParsingRules, *lines: str) -> dict[str, Field]:
    """Return the fields the OCR parser reads from ``lines``, flags included."""
    return dict(parse_ocr(_ocr(*lines), rules).reading.fields)


def test_parse_ocr_reads_a_buyer_dni_as_inferred(rules: ParsingRules) -> None:
    """D232: a DNI on a boleta with no buyer RUC is the buyer's document, type 1, flagged inferred."""
    fields = _dni_fields(rules, f"RUC: {SYNTHETIC_RUC}", "BOLETA ELECTRONICA", "DNI: 12345678")

    assert fields["ruc_emisor"].value == SYNTHETIC_RUC
    assert fields["num_doc_adq"].value == "12345678"
    assert fields["num_doc_adq"].flag == "inferred"
    assert fields["tipo_doc_adq"].value == "1"
    assert fields["tipo_doc_adq"].flag == "inferred"


@pytest.mark.parametrize("line", ["DNI 12345678", "D.N.I.: 12345678", "D.N.I. N° 12345678", "dni:12345678"])
def test_parse_ocr_reads_a_buyer_dni_keyword_forms(rules: ParsingRules, line: str) -> None:
    """D232: each DNI keyword form reads the same eight digits."""
    fields = _fields(_ocr(f"RUC: {SYNTHETIC_RUC}", line), rules)

    assert fields["num_doc_adq"] == "12345678"
    assert fields["tipo_doc_adq"] == "1"


def test_parse_ocr_buyer_ruc_wins_over_a_dni(rules: ParsingRules) -> None:
    """D232: a buyer RUC on a buyer label line is the buyer's document and the DNI is not read."""
    fields = _fields(
        _ocr(f"RUC: {SYNTHETIC_RUC}", "CLIENTE: EMPRESA SAC", f"RUC: {SYNTHETIC_RUC_OTHER}", "DNI: 12345678"),
        rules,
    )

    assert fields["num_doc_adq"] == SYNTHETIC_RUC_OTHER
    assert fields["tipo_doc_adq"] == "6"


@pytest.mark.parametrize("line", ["DNI: 123456789", "DNI: 1234567", "12345678"])
def test_parse_ocr_ignores_a_dni_of_the_wrong_shape(rules: ParsingRules, line: str) -> None:
    """D232: a 9-digit or 7-digit DNI, or eight bare digits without the keyword, is not read."""
    fields = _fields(_ocr(f"RUC: {SYNTHETIC_RUC}", line), rules)

    assert "num_doc_adq" not in fields


def test_parse_ocr_repaired_serie_is_inferred_and_keeps_the_read_form(rules: ParsingRules) -> None:
    """R-2.3: FOO1 fixed to F001 is flagged, with FOO1 kept beside it; numero is not flagged."""
    fields = parse_ocr(_ocr(f"RUC {SYNTHETIC_RUC}", "FOO1-123"), rules).reading.fields

    assert (fields["serie"].value, fields["serie"].flag, fields["serie"].alternative) == (
        "F001",
        "inferred",
        "FOO1",
    )
    assert (fields["numero"].flag, fields["numero"].alternative) == (None, None)


def test_parse_ocr_serie_read_as_printed_is_not_flagged(rules: ParsingRules) -> None:
    """R-2.3: an unrepaired serie carries no flag and no alternative."""
    serie = parse_ocr(_ocr(f"RUC {SYNTHETIC_RUC}", "F001-123"), rules).reading.fields["serie"]

    assert (serie.flag, serie.alternative) == (None, None)


@pytest.mark.parametrize(
    "lines",
    [
        ("CLIENTE: ANA DNI 12345678",),
        ("CLIENTE:", "ANA PEREZ", "DNI 12345678"),
        ("DNI 87654321", "GRACIAS", "CLIENTE: ANA DNI 12345678"),
    ],
    ids=["same-line", "next-lines", "after-an-unanchored-one"],
)
def test_parse_ocr_marks_a_dni_tied_to_a_buyer_label(rules: ParsingRules, lines: tuple[str, ...]) -> None:
    """D248: a DNI under a buyer label is read and also given as the anchored hint."""
    fields = _dni_fields(rules, *lines)

    assert fields["num_doc_adq"].value == "12345678"
    assert fields["num_doc_adq"].flag == "inferred"
    assert fields["num_doc_adq_anchored"] == fields["num_doc_adq"]


@pytest.mark.parametrize(
    "lines",
    [
        ("CLIENTE FRECUENTE DNI 12345678",),
        ("CLIENTE BONUS", "TARJETA 123", "DNI 12345678"),
        ("CLIENTE: VARIOS", "PUNTOS BONUS DNI 12345678"),
        ("CLIENTE: VARIOS", "TARJETA BONUS", "DNI 12345678"),
        ("ATENCION AL CLIENTE:", "DNI 12345678"),
        ("CLIENTE: VARIOS", "DNI 12345678"),
        ("CLIENTE:", "VARIOS", "DNI 12345678"),
        ("CLIENTE: ANA", "CAJERO DNI 12345678"),
        ("CLIENTE ANA DNI 12345678",),
        ("CLIENTE: ANA PUNTOS DNI 12345678",),
        ("CLIENTE: ANA", "TARJETA BONUS", "DNI 12345678"),
        ("PROGRAMA BONUS", "CLIENTE: ANA", "DNI 12345678"),
        ("CLIENTE: ANA CAJERO DNI 12345678",),
        ("CLIENTE: ANA", "VENDEDOR: JUAN", "DNI 12345678"),
        ("CLIENTE: CLIENTES VARIOS", "DNI 12345678"),
        ("SEÑORES: CLIENTE VARIOS", "DNI 12345678"),
        ("CLIENTE: PUBLICO GENERAL", "DNI 12345678"),
        ("CLIENTE: CONSUMIDOR FINAL", "DNI 12345678"),
        ("CLIENTE: EMPRESA SAC", f"RUC: {WRONG_CHECK_DIGIT_RUC}", "DNI 12345678"),
    ],
)
def test_parse_ocr_leaves_a_loose_dni_unmarked(rules: ParsingRules, lines: tuple[str, ...]) -> None:
    """D248: a loyalty, seller or nobody line never ties a DNI to the buyer."""
    fields = _dni_fields(rules, *lines)

    assert fields["num_doc_adq"].value == "12345678"
    assert fields["num_doc_adq"].flag == "inferred"
    assert "num_doc_adq_anchored" not in fields


def test_without_hints_drops_the_anchored_dni(rules: ParsingRules) -> None:
    """D248: the anchored DNI hint is never stored."""
    reading = parse_ocr(_ocr("CLIENTE: ANA DNI 12345678"), rules).reading

    assert "num_doc_adq_anchored" not in without_hints(reading).fields


_SEE_SOL_TEXT = (
    f"FACTURA ELECTRONICA RUC: {SYNTHETIC_RUC} E001-138",
    "Fecha de Emisión : 22/11/2026 Señor(es) : COMPRADOR SAC RUC : 51900000000",
    "Cantidad Unidad Medida Descripción Valor Unitario ICBPER",
    "1.00 UNIDAD 1JARRA DE MARACUYA, 1DUO MARINO",
    "179.185520362 0.00",
    "Valor de Venta de Operaciones Gratuitas : S/ 0.00",
    "Sub Total Ventas : S/ 179.19 Anticipos : S/ 0.00 Descuentos : S/ 0.00",
    "Valor Venta : S/ 179.19 ISC : S/ 0.00",
    "IGV : S/ 18.81 ICBPER : S/ 0.00 Otros Cargos : S/ 0.00 Otros Tributos : S/ 0.00",
    "Importe Total : S/ 198.00 Esta es una representación impresa de la factura electrónica",
)


def test_parse_ocr_sunat_printed_pdf_reads_base_from_valor_venta_and_icbper_from_totals(
    rules: ParsingRules,
) -> None:
    """The item table's ICBPER header and quantity are not the ICBPER; Valor Venta is the base."""
    fields = _fields(_ocr(*_SEE_SOL_TEXT), rules)

    assert fields["base"] == "179.19"
    assert fields["igv"] == "18.81"
    assert fields["icbper"] == "0.00"
    assert fields["total"] == "198.00"


def test_parse_ocr_sunat_printed_pdf_reads_a_real_icbper_in_the_totals_block(rules: ParsingRules) -> None:
    """A non-zero ICBPER in the totals block is read as printed."""
    lines = tuple(line.replace("ICBPER : S/ 0.00", "ICBPER : S/ 0.50") for line in _SEE_SOL_TEXT)

    assert _fields(_ocr(*lines), rules)["icbper"] == "0.50"


def test_parse_ocr_sunat_printed_pdf_item_table_header_with_the_quantity_is_not_icbper(
    rules: ParsingRules,
) -> None:
    """Header and first row on one line (the order Drive's text may differ in) still give 0.00."""
    lines = list(_SEE_SOL_TEXT)
    lines[2:4] = [lines[2] + " 1.00 UNIDAD 1JARRA"]

    assert _fields(_ocr(*lines), rules)["icbper"] == "0.00"


# D272: a two-page store invoice, number as "<serie> - Nº <zero-padded>", total's value under its label.
@pytest.mark.parametrize(
    "form", ["FC64 - Nº 00005869", "FC64 - N° 00005869", "FC64 - No. 00005869", "FC64-Nº00005869"]
)
def test_serie_numero_takes_the_n_degree_form_and_drops_zeros(form: str, rules: ParsingRules) -> None:
    """D272: "<serie> - Nº <number>" reads as serie and number, zeros dropped."""
    fields = _fields(_ocr(f"RUC: {SYNTHETIC_RUC}", form), rules)

    assert fields["serie"] == "FC64"
    assert fields["numero"] == "5869"


def test_total_under_its_label_is_read_when_it_is_the_last_amount(rules: ParsingRules) -> None:
    """D272: the value two lines under "IMPORTE TOTAL S/" counts when it equals the last amount printed."""
    text = _ocr("OP. GRAVADAS S/ 359.07", "IMPORTE TOTAL S/", "ICBPER", "503.8", "Gracias", "503.80")

    assert _fields(text, rules)["total"] == "503.80"


def test_total_under_its_label_is_left_unread_when_it_differs(rules: ParsingRules) -> None:
    """D272: a value that is not the last amount is no total, never a wrong one."""
    text = _ocr("IMPORTE TOTAL S/", "ICBPER", "503.8", "Gracias", "12.50")

    assert "total" not in _fields(text, rules)


def test_issuer_name_never_takes_the_buyers_colon_lines(rules: ParsingRules) -> None:
    """D272: lines starting with ": " are the buyer's name and address, not the issuer's."""
    text = _ocr("Señor(es)", ": JUAN PEREZ", ": AV LIMA 123", f"RUC: {SYNTHETIC_RUC}")

    assert "nombre_emisor" not in _fields(text, rules)


def test_printed_url_after_validado_en_on_the_next_line(rules: ParsingRules) -> None:
    """D272: "puede ser validado en:" with the link on the next line sets the printed URL."""
    text = _ocr("Este documento puede ser validado en:", "https://facturas.tienda.example.pe/consulta")

    reading = parse_ocr(text, rules).reading

    assert reading.printed_url == "https://facturas.tienda.example.pe/consulta"


def test_late_total_with_thousands_separators_is_never_the_igv(rules: ParsingRules) -> None:
    """D272 review: values with a thousands separator count, so the IGV is not mistaken for the total."""
    text = _ocr("IMPORTE TOTAL", "S/", "1,271.19", "228.81", "1,500.00")

    assert "total" not in _fields(text, rules)


def test_late_total_with_thousands_separator_is_read_when_it_is_last(rules: ParsingRules) -> None:
    """D272 review: "1,500.00" under the label and as the last amount reads as 1500.00."""
    text = _ocr("IMPORTE TOTAL", "S/", "1,500.00", "Gracias", "1,500.00")

    assert _fields(text, rules)["total"] == "1500.00"


def test_issuer_name_kept_when_its_own_block_uses_colon_values(rules: ParsingRules) -> None:
    """D272 review: a ":" value that follows no buyer label does not drop the issuer's name."""
    text = _ocr("RAZON SOCIAL", ": EMPRESA DEMO SAC", f"RUC: {SYNTHETIC_RUC}")

    assert "EMPRESA DEMO SAC" in _fields(text, rules)["nombre_emisor"]


def test_issuer_name_kept_when_the_buyer_label_is_under_the_ruc(rules: ParsingRules) -> None:
    """D272 (audit 2026-12-30): a "CLIENTE:" line under the RUC does not drop the issuer's name."""
    text = _ocr("EMPRESA DEMO SAC", f"RUC: {SYNTHETIC_RUC}", "CLIENTE: JUAN PEREZ")

    assert "EMPRESA DEMO SAC" in _fields(text, rules)["nombre_emisor"]


def test_issuer_name_skips_buyer_values_with_an_address_label(rules: ParsingRules) -> None:
    """D272: the buyer's ":" lines and a "Dirección" label after "Señor(es)" are not the issuer's name."""
    text = _ocr(
        "Señor(es)", ": JUAN PEREZ", "Dirección", ": AV LIMA 123", "TIENDA DEMO SAC", f"RUC: {SYNTHETIC_RUC}"
    )

    assert _fields(text, rules)["nombre_emisor"] == "TIENDA DEMO SAC"


VEGA_PAGE_TWO = (
    "OP. EXONERADAS S/ 31.20\r",
    "OP. INAFECTAS S/ 48.90\r",
    "OP. GRAVADAS S/ 359.07\r",
    "TOTAL DSCTO S/ 0.00\r",
    "I.G.V. (18%) S/ 64.63\r",
    "IMPORTE TOTAL S/\r",
    "ICBPER S/ 0.00\r",
    "TOTAL CON\r",
    "PERCEPCION S/\r",
    "503.8\r",
    "QUINIENTOS TRES CON 80/100 SOLES\r",
    "PERCEPCION S/ 0.00\r",
    "503.80\r",
)


def test_parse_ocr_discount_total_is_never_the_total(rules: ParsingRules) -> None:
    """D272: TOTAL DSCTO / DCTO / DESCUENTO are no invoice total."""
    for label in ("TOTAL DSCTO", "TOTAL DCTO", "TOTAL DESCUENTOS"):
        assert "total" not in _fields(_ocr(f"{label} S/ 0.00"), rules)


def test_parse_ocr_total_under_label_skips_lines_with_their_own_label(rules: ParsingRules) -> None:
    """D272: the lone amount under IMPORTE TOTAL is the total when it is last, past labelled lines."""
    assert _fields(_ocr(*VEGA_PAGE_TWO), rules)["total"] == "503.80"


def test_parse_ocr_total_under_label_not_the_last_amount_stays_unread(rules: ParsingRules) -> None:
    """D272: a lone amount that is not the text's last amount is not taken."""
    assert "total" not in _fields(
        _ocr("IMPORTE TOTAL S/", "ICBPER S/ 0.00", "503.8", "SON: CIEN", "9.00"), rules
    )


def test_parse_ocr_issuer_name_skips_colon_lines_without_a_label(rules: ParsingRules) -> None:
    """D272: ':' value lines and what follows them up to the RUC are never the issuer's name."""
    text = _ocr(
        "ACME SAC",
        "FACTURA",
        ": AV UNO 123",
        ": COMPRADOR DEMO SAC",
        "LIMA",
        "PERU",
        f"R.U.C. {SYNTHETIC_RUC}",
    )
    assert "nombre_emisor" not in _fields(text, rules)


def test_parse_ocr_zero_total_under_label_is_never_read(rules: ParsingRules) -> None:
    """D274: a bare 0.00 under IMPORTE TOTAL is no total even when it is the last amount."""
    assert "total" not in _fields(_ocr("IMPORTE TOTAL S/", "ICBPER S/ 0.00", "0.00"), rules)


def test_parse_ocr_issuer_name_survives_a_lone_colon_line(rules: ParsingRules) -> None:
    """D274: one ":" line above the RUC is noise and keeps the issuer's name."""
    text = _ocr("ACME SAC", ": AV UNO 123", "LIMA", f"R.U.C. {SYNTHETIC_RUC}")
    assert _fields(text, rules)["nombre_emisor"] == "ACME SAC : AV UNO 123 LIMA"


#: The old quadratic scans took tens of seconds on these inputs; the linear ones meet this easily.
TIME_BUDGET_S = 3.0


def test_late_total_on_one_huge_line_of_grouped_digits_is_fast(rules: ParsingRules) -> None:
    """R-9.2 (audit 2026-12-30): a line of 80 000 characters of grouped digits does not stall the parse."""
    text = _ocr("IMPORTE TOTAL", "x " + "234 " * 20_000)
    started = time.perf_counter()
    parse_ocr(text, rules)
    assert time.perf_counter() - started < TIME_BUDGET_S


def test_thousands_of_buyer_label_lines_are_parsed_fast(rules: ParsingRules) -> None:
    """R-9.2 (audit 2026-12-30): 6000 ``:CLIENTE`` lines before the RUC line do not stall the parse."""
    ruc = _with_check_digit("2000000000")
    text = _ocr(*[":CLIENTE"] * 6_000, *["gracias"] * 10, f"RUC {ruc}")
    started = time.perf_counter()
    parse_ocr(text, rules)
    assert time.perf_counter() - started < TIME_BUDGET_S
