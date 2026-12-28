"""Tests for the SUNAT QR payload parser (R-2.2, R-2.8)."""

from __future__ import annotations

from collections.abc import Mapping

import pytest

from invoicebot.extract.fields import Field, Reading
from invoicebot.extract.qr_payload import parse_qr_payload, with_url_trust

# Both values come from tests/synthetic_rucs.txt. The third is deliberately invalid.
SYNTHETIC_RUC = "20000000001"
SYNTHETIC_RUC_OTHER = "51900000000"
WRONG_CHECK_DIGIT_RUC = "20000000002"
DNI = "12345678"
FULL = 1.0
INFERRED = 0.9

FieldSpec = tuple[str, float] | str | None

BASE_FIELDS: dict[str, tuple[str, float]] = {
    "ruc_emisor": (SYNTHETIC_RUC, FULL),
    "tipo": ("01", FULL),
    "serie": ("F001", FULL),
    "numero": ("15160", FULL),
    "igv": ("7.36", FULL),
    "total": ("49.90", FULL),
    "fecha_emision": ("2026-11-13", FULL),
    "tipo_doc_adq": ("6", FULL),
    "num_doc_adq": (SYNTHETIC_RUC, FULL),
}


def _fields(changes: Mapping[str, FieldSpec] | None = None) -> dict[str, tuple[str, float]]:
    """Return the expected ``(value, confidence)`` per field, applying ``changes``.

    A change holds ``(value, confidence)``, a bare value at full confidence, or ``None`` to
    drop the field from the expected reading.
    """
    expected = dict(BASE_FIELDS)
    for name, change in (changes or {}).items():
        if change is None:
            expected.pop(name, None)
        elif isinstance(change, tuple):
            expected[name] = change
        else:
            expected[name] = (change, FULL)
    return expected


VALID_PAYLOADS = [
    pytest.param(
        f"{SYNTHETIC_RUC}|01|F001|15160|7.36|49.90|2026-11-13|6|{SYNTHETIC_RUC}|abc123|",
        _fields(),
        id="standard-with-hash-and-trailing-pipe",
    ),
    pytest.param(
        f"{SYNTHETIC_RUC}|01|F001|15160|7.36|49.90|2026-11-13",
        _fields({"tipo_doc_adq": None, "num_doc_adq": None}),
        id="seven-parts-no-buyer",
    ),
    pytest.param(
        f"{SYNTHETIC_RUC}|01|F001|15160|7.36|49.90|13/11/2026|6|{SYNTHETIC_RUC}",
        _fields(),
        id="dmy-date-becomes-iso",
    ),
    pytest.param(
        f"{SYNTHETIC_RUC}|01|F001|15160|7,36|49,90|2026-11-13|6|{SYNTHETIC_RUC}",
        _fields(),
        id="comma-decimals",
    ),
    pytest.param(
        f" {SYNTHETIC_RUC} | 01 | F001 | 15160 | 7.36 | 49.90 | 2026-11-13 | 6 | {SYNTHETIC_RUC} ",
        _fields(),
        id="spaces-around-parts",
    ),
    pytest.param(
        f"{SYNTHETIC_RUC}|01|F001|00000123|7.36|49.90|2026-11-13|6|{SYNTHETIC_RUC}",
        _fields({"numero": "123"}),
        id="zero-padded-numero-stripped",
    ),
    pytest.param(
        f"{SYNTHETIC_RUC}|03|B001|15160|7.36|49.90|2026-11-13|1|{DNI}",
        _fields({"tipo": ("03", FULL), "serie": "B001", "tipo_doc_adq": ("1", FULL), "num_doc_adq": DNI}),
        id="dni-buyer",
    ),
    pytest.param(
        f"{SYNTHETIC_RUC}|01|F001|15160|7.36|49.90|2026-11-13|-|-",
        _fields({"tipo_doc_adq": None, "num_doc_adq": None}),
        id="dash-buyer-dropped",
    ),
    pytest.param(
        f"{SYNTHETIC_RUC}|01|F001|15160|7.36|49.90|2026-11-13|",
        _fields({"tipo_doc_adq": None, "num_doc_adq": None}),
        id="empty-buyer-trailing-pipe",
    ),
    pytest.param(
        f"{SYNTHETIC_RUC}|01|F001|15160|7.36|49.90|2026-11-13||",
        _fields({"tipo_doc_adq": None, "num_doc_adq": None}),
        id="empty-buyer-two-empty-parts",
    ),
    pytest.param(
        f"{SYNTHETIC_RUC}|01|F001|15160|7.36|49.90|2026-11-13|6|{SYNTHETIC_RUC}|hash",
        _fields(),
        id="ten-parts",
    ),
    pytest.param(
        f"{SYNTHETIC_RUC}|01|F001|15160|7.36|49.90|2026-11-13|6|{SYNTHETIC_RUC}|hash|extra",
        _fields(),
        id="eleven-parts-extra-ignored",
    ),
    pytest.param(
        f"{SYNTHETIC_RUC}|6|F001|15160|7.36|49.90|2026-11-13||{SYNTHETIC_RUC}",
        _fields({"tipo": ("01", INFERRED), "tipo_doc_adq": ("6", INFERRED)}),
        id="nine-parts-tipo-and-buyer-type-inferred",
    ),
    pytest.param(
        f"{SYNTHETIC_RUC}|6|E001|15160|7.36|49.90|2026-11-13||{SYNTHETIC_RUC}",
        _fields({"serie": "E001", "tipo": None, "tipo_doc_adq": ("6", INFERRED)}),
        id="nine-parts-e-serie-leaves-tipo-missing",
    ),
    pytest.param(
        f"{SYNTHETIC_RUC}|6|F001|15160|7.36|49.90|2026-11-13||{DNI}",
        _fields({"tipo": ("01", INFERRED), "tipo_doc_adq": ("1", INFERRED), "num_doc_adq": DNI}),
        id="nine-parts-dni-buyer-type-inferred",
    ),
    pytest.param(
        f"{SYNTHETIC_RUC}|6|B001|15160|7.36|49.90|2026-11-13|6|{SYNTHETIC_RUC}",
        _fields({"tipo": ("03", INFERRED), "serie": "B001"}),
        id="b-serie-infers-boleta",
    ),
    pytest.param(
        f"{WRONG_CHECK_DIGIT_RUC}|01|F001|15160|7.36|49.90|2026-11-13|6|{SYNTHETIC_RUC}",
        _fields({"ruc_emisor": WRONG_CHECK_DIGIT_RUC}),
        id="issuer-wrong-check-digit-kept-for-br-e02",
    ),
    pytest.param(
        f"{SYNTHETIC_RUC}|01|F001|15160|7.36|49.90|2026-11-13||{WRONG_CHECK_DIGIT_RUC}",
        _fields({"tipo_doc_adq": None, "num_doc_adq": WRONG_CHECK_DIGIT_RUC}),
        id="invalid-ruc-buyer-does-not-infer-type",
    ),
    pytest.param(
        f"{SYNTHETIC_RUC}|01|F001|15160|0|49|2026-11-13|6|{SYNTHETIC_RUC}",
        _fields({"igv": "0", "total": "49"}),
        id="integer-amounts",
    ),
    pytest.param(
        f"{SYNTHETIC_RUC}|01|F001|15160|0.00|0.00|2026-11-13|6|{SYNTHETIC_RUC}",
        _fields({"igv": "0.00", "total": "0.00"}),
        id="zero-amounts",
    ),
    pytest.param(
        f"{SYNTHETIC_RUC_OTHER}|07|F123|1|4.74|45.16|2026-11-13|6|{SYNTHETIC_RUC}",
        _fields(
            {
                "ruc_emisor": SYNTHETIC_RUC_OTHER,
                "tipo": "07",
                "serie": "F123",
                "numero": "1",
                "igv": "4.74",
                "total": "45.16",
            }
        ),
        id="credit-note",
    ),
    pytest.param(
        f"{SYNTHETIC_RUC}|03|F001|15160|7.36|49.90|2026-11-13|6|{SYNTHETIC_RUC}",
        _fields({"tipo": "03"}),
        id="explicit-two-digit-tipo-kept",
    ),
    pytest.param(
        f"{SYNTHETIC_RUC}|01|F001|15160|7,36|49,90|13/11/2026|6|{SYNTHETIC_RUC}",
        _fields(),
        id="dmy-date-and-comma-decimals",
    ),
    pytest.param(
        f"{SYNTHETIC_RUC}|01|F001|15160|7.36|1234567890.99|2026-11-13|6|{SYNTHETIC_RUC}",
        _fields({"total": "1234567890.99"}),
        id="ten-integer-digit-total",
    ),
    pytest.param(
        f"{SYNTHETIC_RUC}|01|F001|15160|7.36|12,50|2026-11-13|6|{SYNTHETIC_RUC}",
        _fields({"total": "12.50"}),
        id="comma-total-becomes-dot",
    ),
    pytest.param(
        f"{SYNTHETIC_RUC}|01|F001|15160|7.36|49.90|2026-11-13|DNI|{DNI}",
        _fields({"tipo_doc_adq": ("1", INFERRED), "num_doc_adq": DNI}),
        id="invalid-buyer-type-inferred-from-dni",
    ),
    pytest.param(
        f"{SYNTHETIC_RUC}|01|F001|15160|7.36|49.90|2026-11-13|6|1234567\n8",
        _fields({"num_doc_adq": None}),
        id="buyer-number-with-newline-dropped",
    ),
    pytest.param(
        f"{SYNTHETIC_RUC}|01|F001|15160|7.36|49.90|2026-11-13|6|1234567890123456",
        _fields({"num_doc_adq": None}),
        id="sixteen-char-buyer-number-dropped",
    ),
]


@pytest.mark.parametrize(("payload", "expected"), VALID_PAYLOADS)
def test_parse_qr_payload_maps_parts_by_position(
    payload: str, expected: dict[str, tuple[str, float]]
) -> None:
    """R-2.2: a SUNAT payload maps by position, and every field is QR-sourced."""
    reading = parse_qr_payload(payload)

    assert reading is not None
    assert reading.document_url is None
    actual = {name: (field.value, field.confidence) for name, field in reading.fields.items()}
    assert actual == expected
    assert all(field.source == "qr" for field in reading.fields.values())


def test_inferred_tipo_carries_the_inferred_flag() -> None:
    """D79: a tipo inferred from the serie letter is flagged inferred."""
    reading = parse_qr_payload(f"{SYNTHETIC_RUC}|6|F001|15160|7.36|49.90|2026-11-13")

    assert reading is not None
    assert reading.fields["tipo"].flag == "inferred"


def test_parse_qr_payload_reads_a_payload_with_no_document_type_part() -> None:
    """D79: ``ruc|serie|numero|igv|total|fecha|RUC|doc`` (seen on a restaurant ticket) reads whole."""
    reading = parse_qr_payload(
        f"{SYNTHETIC_RUC}|F001|00001464|3.69|38.80|2026-11-20|RUC|{SYNTHETIC_RUC_OTHER}"
    )

    assert reading is not None
    values = {name: field.value for name, field in reading.fields.items()}
    assert values == {
        "ruc_emisor": SYNTHETIC_RUC,
        "tipo": "01",
        "serie": "F001",
        "numero": "1464",
        "igv": "3.69",
        "total": "38.80",
        "fecha_emision": "2026-11-20",
        "tipo_doc_adq": "6",
        "num_doc_adq": SYNTHETIC_RUC_OTHER,
    }
    assert reading.fields["tipo"].flag == "inferred"


def test_parse_qr_payload_reads_a_six_part_payload_with_no_document_type_part() -> None:
    """D79: the shortest no-tipo payload reads, the tipo inferred and no buyer fields."""
    reading = parse_qr_payload(f"{SYNTHETIC_RUC}|F001|1464|3.69|38.80|2026-11-20")

    assert reading is not None
    assert reading.fields["tipo"].value == "01"
    assert "num_doc_adq" not in reading.fields


def test_parse_qr_payload_keeps_a_word_type_with_a_numeric_serie() -> None:
    """D79: a standard read that works is never shifted by the missing-tipo repair."""
    reading = parse_qr_payload(f"{SYNTHETIC_RUC}|BV|0001|1464|3.69|38.80|2026-11-20|1|{DNI}")

    assert reading is not None
    assert (reading.fields["serie"].value, reading.fields["numero"].value) == ("0001", "1464")


def test_parse_qr_payload_still_refuses_a_payload_with_a_bad_amount_and_no_document_type() -> None:
    """D79: the missing-tipo repair keeps the other shape checks."""
    assert parse_qr_payload(f"{SYNTHETIC_RUC}|F001|00001464|abc|38.80|2026-11-20") is None


def test_parse_qr_payload_drops_the_time_from_the_date() -> None:
    """D79: a date part followed by a time keeps only the date."""
    reading = parse_qr_payload(
        f"{SYNTHETIC_RUC}|01|F001|15160|7.36|49.90|2026-01-05 13:45:00|6|{SYNTHETIC_RUC}"
    )

    assert reading is not None
    assert reading.fields["fecha_emision"].value == "2026-01-05"


def test_parse_qr_payload_reads_a_ruc_after_a_label() -> None:
    """D79: a short non-numeric label and `` - `` before the issuer RUC are dropped."""
    reading = parse_qr_payload(f"XXX - {SYNTHETIC_RUC}|01|F001|15160|7.36|49.90|2026-11-13|6|{SYNTHETIC_RUC}")

    assert reading is not None
    assert reading.fields["ruc_emisor"].value == SYNTHETIC_RUC
    assert reading.fields["ruc_emisor"].confidence == FULL


@pytest.mark.parametrize(
    ("word", "number", "code"),
    [
        ("RUC", DNI, "6"),
        ("DNI", SYNTHETIC_RUC, "1"),
    ],
)
def test_parse_qr_payload_infers_buyer_type_from_a_word(word: str, number: str, code: str) -> None:
    """D79: a buyer type written as ``RUC`` or ``DNI`` becomes its code, flagged inferred."""
    reading = parse_qr_payload(f"{SYNTHETIC_RUC}|01|F001|15160|7.36|49.90|2026-11-13|{word}|{number}")

    assert reading is not None
    field = reading.fields["tipo_doc_adq"]
    assert (field.value, field.confidence, field.flag) == (code, INFERRED, "inferred")


def test_parse_qr_payload_keeps_a_digit_buyer_type_unflagged() -> None:
    """D79: a buyer type given as digits stays unflagged."""
    reading = parse_qr_payload(f"{SYNTHETIC_RUC}|01|F001|15160|7.36|49.90|2026-11-13|6|{SYNTHETIC_RUC}")

    assert reading is not None
    assert reading.fields["tipo_doc_adq"].flag is None


@pytest.mark.parametrize(
    ("payload", "expected_url"),
    [
        ("http://example.com/invoice/1", "http://example.com/invoice/1"),
        ("https://example.com/cpe?serie=F001", "https://example.com/cpe?serie=F001"),
    ],
)
def test_parse_qr_payload_url_becomes_document_url(payload: str, expected_url: str) -> None:
    """R-2.8: a URL payload becomes ``document_url`` and carries no fields."""
    reading = parse_qr_payload(f"  {payload}  ")

    assert reading is not None
    assert reading.fields == {}
    assert reading.document_url == expected_url


URL_BASE = "https://example.com/cpe"
URL_QUERY = "doc_type=01&doc_serie=F001&doc_number=00015160&issue_date=2026-11-13&total=49.90"


def test_parse_qr_payload_url_query_yields_fields() -> None:
    """D216: a URL query gives its fields at full confidence and the URL is kept."""
    url = f"{URL_BASE}?{URL_QUERY}&client_number={SYNTHETIC_RUC}"
    reading = parse_qr_payload(url)

    assert reading is not None
    assert reading.document_url == url
    values = {name: (field.value, field.confidence, field.source) for name, field in reading.fields.items()}
    assert values == {
        "tipo": ("01", FULL, "qr"),
        "serie": ("F001", FULL, "qr"),
        "numero": ("15160", FULL, "qr"),
        "fecha_emision": ("2026-11-13", FULL, "qr"),
        "total": ("49.90", FULL, "qr"),
        "tipo_doc_adq": ("6", INFERRED, "qr"),
        "num_doc_adq": (SYNTHETIC_RUC, FULL, "qr"),
    }


def test_parse_qr_payload_url_query_reads_a_comma_decimal() -> None:
    """D216: ``total=112,8`` reads ``112.8``."""
    reading = parse_qr_payload(f"{URL_BASE}?total=112,8")

    assert reading is not None
    assert reading.fields["total"].value == "112.8"


def test_parse_qr_payload_url_query_drops_only_the_bad_field() -> None:
    """D216: a bad ``doc_number`` drops ``numero`` alone."""
    reading = parse_qr_payload(f"{URL_BASE}?{URL_QUERY.replace('00015160', '12x')}")

    assert reading is not None
    assert "numero" not in reading.fields
    assert set(reading.fields) == {"tipo", "serie", "fecha_emision", "total"}


def test_parse_qr_payload_url_without_query_keeps_only_the_url() -> None:
    """D216: a URL with no query keeps only ``document_url``."""
    reading = parse_qr_payload(URL_BASE)

    assert reading is not None
    assert reading.fields == {}
    assert reading.document_url == URL_BASE


def test_parse_qr_payload_pipe_payload_has_no_document_url() -> None:
    """D216: a pipe payload is unchanged by the URL query reading."""
    reading = parse_qr_payload(f"{SYNTHETIC_RUC}|01|F001|15160|7.36|49.90|2026-11-13")

    assert reading is not None
    assert reading.document_url is None
    assert reading.fields["ruc_emisor"].value == SYNTHETIC_RUC


BROKEN_PAYLOADS = [
    pytest.param("", id="empty-string"),
    pytest.param("   ", id="whitespace-only"),
    pytest.param("hello", id="no-pipes"),
    pytest.param("see https://example.com/cpe", id="url-not-at-start"),
    pytest.param(f"{SYNTHETIC_RUC}|01|F001|15160|7.36", id="five-parts"),
    pytest.param(f"{SYNTHETIC_RUC}|01|F001|15160|7.36|49.90", id="six-parts"),
    pytest.param("2000000000A|01|F001|15160|7.36|49.90|2026-11-13", id="letters-in-ruc"),
    pytest.param("2000000000|01|F001|15160|7.36|49.90|2026-11-13", id="short-ruc"),
    pytest.param(
        f"{'X' * 20} - {SYNTHETIC_RUC}|01|F001|15160|7.36|49.90|2026-11-13",
        id="long-label-before-ruc",
    ),
    pytest.param(
        f"XX1 - {SYNTHETIC_RUC}|01|F001|15160|7.36|49.90|2026-11-13",
        id="digit-in-label-before-ruc",
    ),
    pytest.param(f"{SYNTHETIC_RUC}|01||15160|7.36|49.90|2026-11-13", id="empty-serie"),
    pytest.param(f"{SYNTHETIC_RUC}|01|F001||7.36|49.90|2026-11-13", id="empty-numero"),
    pytest.param(f"{SYNTHETIC_RUC}|01|F001|15160||49.90|2026-11-13", id="empty-igv"),
    pytest.param(f"{SYNTHETIC_RUC}|01|F001|15160|7.36||2026-11-13", id="empty-total"),
    pytest.param(f"{SYNTHETIC_RUC}|01|F001|15160|abc|49.90|2026-11-13", id="letters-in-igv"),
    pytest.param(f"{SYNTHETIC_RUC}|01|F001|15160|7.36|NaN|2026-11-13", id="nan-total"),
    pytest.param(f"{SYNTHETIC_RUC}|01|F001|15160|Infinity|49.90|2026-11-13", id="infinite-igv"),
    pytest.param(f"{SYNTHETIC_RUC}|01|F001|15160|7.36|-Infinity|2026-11-13", id="negative-infinite-total"),
    pytest.param(f"{SYNTHETIC_RUC}|01|F001|15160|7.36|49,9,0|2026-11-13", id="double-comma-amount"),
    pytest.param(f"{SYNTHETIC_RUC}|01|F001|15160|7.36|49.90|32/13/2026", id="impossible-dmy-date"),
    pytest.param(f"{SYNTHETIC_RUC}|01|F001|15160|7.36|49.90|2026-13-01", id="impossible-iso-date"),
    pytest.param(f"{SYNTHETIC_RUC}|01|F001|15160|7.36|49.90|13/11/26", id="two-digit-year"),
    pytest.param(f"{SYNTHETIC_RUC}|01|F001|15160|7.36|49.90|not-a-date", id="letters-as-date"),
    pytest.param(f"{SYNTHETIC_RUC}|01|F001|15160|1e13|49.90|2026-11-13", id="exponent-igv"),
    pytest.param(f"{SYNTHETIC_RUC}|01|F001|15160|7.36|99999999999.99|2026-11-13", id="overflowing-total"),
    pytest.param(f"{SYNTHETIC_RUC}|01|F001|15160|7.36|-5|2026-11-13", id="negative-total"),
    pytest.param(f"{SYNTHETIC_RUC}|01|F001|15160|7.36|1_000|2026-11-13", id="underscore-total"),
    pytest.param(f"{SYNTHETIC_RUC}|01|F001|15160|7.36|12.345|2026-11-13", id="three-decimal-total"),
    pytest.param(f"{SYNTHETIC_RUC}|01|F001|15160|7.36|49.90\x00|2026-11-13", id="nul-in-total"),
    pytest.param(f"{SYNTHETIC_RUC}|01|F0001|15160|7.36|49.90|2026-11-13", id="five-char-serie"),
    pytest.param(f"{SYNTHETIC_RUC}|01|F00\n1|15160|7.36|49.90|2026-11-13", id="newline-in-serie"),
    pytest.param(f"{SYNTHETIC_RUC}|01|F001|123456789|7.36|49.90|2026-11-13", id="nine-digit-numero"),
    pytest.param(f"{SYNTHETIC_RUC}|01|F001|12a|7.36|49.90|2026-11-13", id="letters-in-numero"),
]


@pytest.mark.parametrize("payload", BROKEN_PAYLOADS)
def test_parse_qr_payload_returns_none_for_broken_payloads(payload: str) -> None:
    """R-2.2: a short or unparseable payload returns ``None`` instead of raising."""
    assert parse_qr_payload(payload) is None


TRUSTED_HOSTS = ("sy.ecomprobantes.pe",)
TRUST_QUERY = (
    "consulta?doc_type=01&doc_serie=F001&doc_number=123&issue_date=2026-11-20"
    f"&total=112,80&client_number={SYNTHETIC_RUC_OTHER}"
)


def _parsed(url: str) -> Reading:
    reading = parse_qr_payload(url)
    assert reading is not None
    assert reading.fields
    return reading


def test_with_url_trust_keeps_a_listed_host() -> None:
    """D217: a URL on a listed host comes back as the same reading."""
    reading = _parsed(f"https://sy.ecomprobantes.pe/{TRUST_QUERY}")
    assert with_url_trust(reading, TRUSTED_HOSTS) is reading


def test_with_url_trust_marks_an_unlisted_host_inferred() -> None:
    """D217: a URL on an unlisted host caps every field at 0.9, flags it inferred and keeps the URL."""
    reading = _parsed(f"https://example.com/{TRUST_QUERY}")
    result = with_url_trust(reading, TRUSTED_HOSTS)
    assert result is not reading
    assert result.document_url == reading.document_url
    assert result.fields.keys() == reading.fields.keys()
    for name, field in result.fields.items():
        assert field.flag == "inferred"
        assert field.confidence <= INFERRED
        if reading.fields[name].confidence == FULL:
            assert field.confidence == INFERRED


def test_with_url_trust_ignores_host_case() -> None:
    """D217: the host match does not depend on the case written in the URL."""
    reading = _parsed(f"https://SY.ECOMPROBANTES.PE/{TRUST_QUERY}")
    assert with_url_trust(reading, TRUSTED_HOSTS) is reading


def test_with_url_trust_leaves_a_pipe_payload_alone() -> None:
    """D217: a reading with no URL is returned unchanged."""
    reading = parse_qr_payload(f"{SYNTHETIC_RUC}|01|F001|15160|7.36|49.90|2026-11-13")
    assert reading is not None
    assert with_url_trust(reading, TRUSTED_HOSTS) is reading


def test_with_url_trust_treats_a_url_without_host_as_untrusted() -> None:
    """D217: a URL with no host is unknown, so its fields are marked inferred."""
    fields = {"serie": Field(value="F001", source="qr", confidence=FULL, flag=None)}
    reading = Reading(fields=fields, document_url="https:///x?doc_serie=F001")
    result = with_url_trust(reading, TRUSTED_HOSTS)
    assert result.fields["serie"].flag == "inferred"
    assert result.fields["serie"].confidence == INFERRED


@pytest.mark.parametrize(
    "url",
    [
        pytest.param("https://x@sy.ecomprobantes.pe/?doc_serie=F001", id="userinfo"),
        pytest.param("https://evil.com\\@sy.ecomprobantes.pe/?doc_serie=F001", id="backslash"),
        pytest.param("http://sy.ecomprobantes.pe/?doc_serie=F001", id="plain-http"),
        pytest.param("https://sy.ecomprobantes.pe:abc/?doc_serie=F001", id="bad-port"),
    ],
)
def test_with_url_trust_marks_an_ambiguous_or_insecure_url_inferred(url: str) -> None:
    """D217: a listed host is not trusted with credentials, a backslash, a bad port or a non-https scheme."""
    fields = {"serie": Field(value="F001", source="qr", confidence=FULL, flag=None)}
    result = with_url_trust(Reading(fields=fields, document_url=url), TRUSTED_HOSTS)
    assert result.fields["serie"].flag == "inferred"
    assert result.fields["serie"].confidence == INFERRED


def test_with_url_trust_keeps_a_listed_host_with_an_explicit_port() -> None:
    """D217: a valid port on a listed https host does not make the URL untrusted."""
    reading = _parsed(f"https://sy.ecomprobantes.pe:443/{TRUST_QUERY}")
    assert with_url_trust(reading, TRUSTED_HOSTS) is reading
