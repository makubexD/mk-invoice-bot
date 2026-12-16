"""Edge review 8 of the exports module (second half): full-width input in the unit block and the series."""

from __future__ import annotations

from decimal import Decimal

import pytest
from pydantic import ValidationError

from invoicebot.modules.exports import invoice, packing, screens_guide, ticket, unit
from invoicebot.modules.exports.settings import ExportsSettings


def test_a_full_width_colon_does_not_drop_the_line() -> None:
    """R-E13: a phone's keyboard may type a full-width colon; the line is read, not ignored."""
    found = unit.parse("Contenedor\uff1a MSKU1234567\nTara\uff1a3800 kg")
    assert found == {"container": "MSKU1234567", "tare_kg": Decimal(3800)}


@pytest.mark.parametrize(
    ("name", "text", "expected"),
    [
        ("plate_tractor", "ABC-１２３", "ABC-123"),
        ("container", "ＭＳＫＵ１２３４５６７", "MSKU1234567"),
        ("tare_kg", "３８００", Decimal(3800)),
        ("driver_dni", "４５６７８９０１", "45678901"),
        ("dam", "１２３-2026-10-45", "123-2026-10-000045"),
    ],
)
def test_full_width_codes_are_kept_as_plain_ones(name: str, text: str, expected: object) -> None:
    """R-E13: what is saved is ASCII, so the guide and the Sheet never hold full-width digits."""
    assert unit.read(name, text) == expected


def test_a_name_keeps_its_own_characters() -> None:
    """R-E13: only the codes are normalized; "Nº 5" in a company name stays as typed."""
    assert unit.read("carrier_name", "Transportes Nº 5") == "Transportes Nº 5"


@pytest.mark.parametrize("series", ["T００１", "ｔ001"])
def test_a_guide_series_in_full_width_is_plain(series: str) -> None:
    """R-E40: SUNAT gets "T001", never full-width characters."""
    assert ExportsSettings.model_validate({"issuing_series_guide": series}).issuing_series_guide == "T001"


def test_a_series_with_other_digits_is_refused() -> None:
    """R-E40: Arabic-Indic digits are not a series."""
    with pytest.raises(ValidationError):
        ExportsSettings.model_validate({"issuing_series_guide": "T٠٠١"})


def test_a_full_width_dash_is_blank() -> None:
    """R-E13: a full-width dash is a dash like "-", so a code fact typed as one is not filled in."""
    assert unit.read("driver_dni", "－") is None


def test_full_width_typed_numbers_are_read_as_plain_ones() -> None:
    """Edge review e3-2: a total, a weight and a count typed full-width are the same numbers."""
    assert invoice.typed_total("３,０００.００") == invoice.typed_total("3,000.00")
    assert ticket.typed_weight("１８５００") == ticket.typed_weight("18500")
    assert packing.typed_net_weight("１２") == packing.typed_net_weight("12")
    assert screens_guide._count("１２", 50) == 12
