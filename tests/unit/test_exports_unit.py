"""The unit data parser (R-E13)."""

from __future__ import annotations

from decimal import Decimal

import pytest

from invoicebot.modules.exports import unit
from invoicebot.modules.exports.screens_guide import _answered

_BLOCK = """Estimados, estos son los datos:
DAM: 118-2027-40-012345
*Contenedor:* abcu 123456-7
Tara: 3,900 kg
Transportista: Transportes Ejemplo SAC
RUC: 20000000001
MTC: 1500001CNG
- Chofer: Juan Ejemplo
D.N.I.: 00000001
Brevete: q-00000001
Placa: abc123
TUC: 150000001
Carreta: XYZ-987
TUC carreta: 150000002
Precinto aduana: A100
Precinto línea: L200
Otro precinto: X300
Terminal: Terminal Ejemplo
RUC: 20000000001
Dirección: Av. Ejemplo 123: km 5
"""


def test_a_full_block_is_read() -> None:
    """R-E13: every field, by its label or a synonym; codes are normalized."""
    read = unit.parse(_BLOCK)

    assert read == {
        "dam": "118-2027-40-012345",
        "container": "ABCU1234567",
        "tare_kg": Decimal("3900"),
        "carrier_name": "Transportes Ejemplo SAC",
        "carrier_ruc": "20000000001",
        "mtc": "1500001CNG",
        "driver_name": "Juan Ejemplo",
        "driver_dni": "00000001",
        "driver_licence": "Q00000001",
        "plate_tractor": "ABC-123",
        "tuc_tractor": "150000001",
        "plate_trailer": "XYZ-987",
        "tuc_trailer": "150000002",
        "seal_customs": "A100",
        "seal_line": "L200",
        "seal_extra": "X300",
        "terminal_name": "Terminal Ejemplo",
        "terminal_ruc": "20000000001",
        "terminal_address": "Av. Ejemplo 123: km 5",
    }
    assert set(read) == set(unit.names())


def test_unknown_lines_and_empty_values_are_ignored() -> None:
    """R-E13: what names no field says nothing."""
    assert unit.parse("Hola\nBuque: Ejemplo\nPlaca:\nContenedor ABCU1234567\n\n") == {}


@pytest.mark.parametrize(
    ("line", "field"),
    [
        ("Contenedor: ABC1234567", "container"),
        ("RUC transportista: 20000000000", "carrier_ruc"),
        ("Placa: AB-1234", "plate_tractor"),
        ("Carreta: ninguna", "plate_trailer"),
        ("DAM: 40-012345", "dam"),
        ("Tara: mucha", "tare_kg"),
        ("Tara: 0", "tare_kg"),
        ("Tara: 38", "tare_kg"),
        ("Tara: 999", "tare_kg"),
        ("Conductor: " + "x" * 61, "driver_name"),
    ],
)
def test_a_value_that_fails_its_check_is_missing(line: str, field: str) -> None:
    """R-E13: a bad format, or a value over its length cap, is read as missing."""
    assert unit.parse(line) == {field: None}


def test_a_repeated_label_keeps_the_last() -> None:
    """R-E13: the last line of a field wins."""
    assert unit.parse("Placa: AAA-111\nPlaca tracto: BBB-222") == {"plate_tractor": "BBB-222"}


def test_only_the_first_lines_are_read() -> None:
    """R-E13: the block is capped."""
    assert unit.parse("x\n" * 60 + "Placa: AAA-111") == {}


def test_the_dash_the_block_shows_for_a_missing_fact_is_not_read_back_as_a_value() -> None:
    """R-E13: pasting the bot's own block back leaves the blank facts blank, not "—"."""
    shown = "\n".join(unit.line(name, None) for name in unit.names())

    assert all(value is None for value in unit.parse(shown).values())
    assert unit.read_seals("— —") == {}


@pytest.mark.parametrize(
    "name", ["driver_dni", "seal_line", "seal_customs", "driver_licence", "mtc", "terminal_address"]
)
@pytest.mark.parametrize(
    "value", ["https://evil.example/x", "www.evil.example/a", "evil.com/login", "a@evil.com"]
)
def test_a_text_fact_holding_a_link_is_not_read(name: str, value: str) -> None:
    """EM-019: a link in any fact a stranger's mail fills is refused, so none reaches chat or the unit."""
    assert unit.read(name, value) is None


def test_a_text_fact_with_dots_and_numbers_is_read() -> None:
    assert unit.read("carrier_name", "Transportes S.A.C. 3.800") == "Transportes S.A.C. 3.800"


@pytest.mark.parametrize(
    "label",
    [
        "N° Contenedor",
        "Nº Contenedor",
        "N°Contenedor",
        "No. Contenedor",
        "Nro. contenedor",
        "NRO CONTENEDOR",
        "No.Contenedor",
        "Nro.contenedor",
    ],
)
def test_a_label_with_a_number_mark_is_read(label: str) -> None:
    """R-E13: "N°", "Nº" and "No." before a label are not part of its name."""
    assert unit.parse(f"{label}: ABCU 123456-7") == {"container": "ABCU1234567"}


def test_a_seal_in_full_width_digits_is_read_as_plain_digits() -> None:
    """R-E13: the seal is kept in ASCII, so it can be compared with a document."""
    assert unit.parse("Precinto aduana: １２３４５６") == {"seal_customs": "123456"}
    assert unit.read_seals("１２３４５６ XY99887") == {"seal_customs": "123456", "seal_line": "XY99887"}


def test_a_seal_in_other_non_ascii_digits_is_refused_not_kept() -> None:
    """R-E13: such a seal fails its check (None), so it never replaces the saved one."""
    assert unit.parse("Precinto aduana: ١٢٣٤٥٦") == {"seal_customs": None}
    assert unit.read_seals("١٢٣٤٥٦ XY99887") == {}


@pytest.mark.parametrize("typed", ["N° 123456", "Nº 123456", "No. 123456", "123456"])
def test_a_seal_typed_with_a_number_mark_is_kept_without_it(typed: str) -> None:
    """R-E13: the mark is not part of the seal, so it compares with a document's."""
    assert unit.parse(f"Precinto aduana: {typed}") == {"seal_customs": "123456"}


def test_a_seal_is_kept_in_capitals() -> None:
    """R-E29: a seal retyped in lowercase is the same seal, not a change."""
    assert unit.parse("Precinto aduana: ab12345") == {"seal_customs": "AB12345"}
    assert unit.read_seals("ab12345 xy99887") == {"seal_customs": "AB12345", "seal_line": "XY99887"}


@pytest.mark.parametrize(("line", "kg"), [("Tara: 1000", "1000"), ("Tara: 3,900 kg", "3900")])
def test_a_tare_from_the_floor_up_is_taken(line: str, kg: str) -> None:
    """R-E13: an empty container weighs at least TARE_MIN_KG."""
    assert unit.parse(line) == {"tare_kg": Decimal(kg)}


@pytest.mark.parametrize("plate", ["123456", "123-456", "123 456"])
def test_an_all_digit_plate_is_left_out(plate: str) -> None:
    """R-E13: the guide check wants a letter in the first three, so entry leaves it out."""
    assert unit.parse(f"Placa: {plate}") == {"plate_tractor": None}
    assert unit.parse(f"Carreta: {plate}") == {"plate_trailer": None}


@pytest.mark.parametrize(
    ("typed", "saved"),
    [("1A2345", "1A2-345"), ("12A-345", "12A-345"), ("a12 345", "A12-345")],
)
def test_a_plate_with_a_letter_in_the_first_three_is_kept(typed: str, saved: str) -> None:
    """R-E13: a letter anywhere in the first three keeps the plate."""
    assert unit.parse(f"Placa: {typed}") == {"plate_tractor": saved}


@pytest.mark.parametrize("word", ["cancelar", "OK", "N/A", "s/n", "pendiente", "TBA"])
def test_a_seal_needs_a_digit(word: str) -> None:
    """R-E13: a word typed where a seal is asked is no seal."""
    assert unit.read("seal_line", word) is None


def test_two_words_are_no_seals() -> None:
    """R-E13: "not yet" is an answer, not a customs and a line seal."""
    assert unit.read_seals("not yet") == {}


@pytest.mark.parametrize(
    ("name", "value"),
    [
        ("driver_dni", "pendiente"),
        ("driver_dni", "no tengo"),
        ("driver_dni", "1234"),
        ("driver_licence", "no tiene"),
        ("mtc", "pendiente"),
        ("tuc_tractor", "no tiene"),
    ],
)
def test_a_placeholder_is_not_a_driver_or_permit_number(name: str, value: str) -> None:
    """Edge review e3-2: "no tiene" was saved as a licence and copied onto another driver's guía."""
    assert unit.read(name, value) is None


def test_driver_and_permit_numbers_are_read() -> None:
    assert unit.read("driver_dni", "4567 8901") == "45678901"
    assert unit.read("driver_licence", "q-12345678") == "Q12345678"
    assert unit.read("mtc", "1500001CNG") == "1500001CNG"


@pytest.mark.parametrize(
    ("line", "fact"),
    [
        ("Contenedor N°: MSCU1234567", "container"),
        ("Precinto N°: 123456", "seal_line"),
        ("DAM Nº: 118-2024-10-123456", "dam"),
        ("Placa N°: ABC-123", "plate_tractor"),
        ("Número de contenedor: MSCU1234567", "container"),
        ("Nombre del conductor: Juan Perez", "driver_name"),
        ("Placa del tracto: ABC-123", "plate_tractor"),
        ("Remolque: ABC-124", "plate_trailer"),
        ("Precinto aduanero: 123456", "seal_customs"),
        ("Precinto naviero: 654321", "seal_line"),
    ],
)
def test_the_usual_peruvian_label_forms_name_their_fact(line: str, fact: str) -> None:
    """R-E13: a label is read with its number mark or filler words anywhere in it."""
    assert fact in unit.parse(line)


def test_one_seal_slot_refuses_two_seals_written_as_one_value() -> None:
    """R-E13: two seals are two facts; a slot for one never keeps "123456 / 654321"."""
    assert unit.read("seal_customs", "123456 / 654321") is None
    assert unit.read("seal_line", "123456 y 654321") is None
    assert unit.read("seal_line", "123456") == "123456"


def test_a_third_guide_seal_is_kept_and_two_still_answer() -> None:
    """EM-022: three seals at the guide prompt fill both slots and the extra is kept; two fill both slots."""
    three = _answered("seals", "A12345 / HL12345 / Z99999")
    assert {"seal_customs", "seal_line", "seal_extra"} <= set(three)
    assert {"seal_customs", "seal_line"} <= set(_answered("seals", "A12345 / HL12345"))
