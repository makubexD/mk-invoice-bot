"""Edge review 6 of exports: a typed block never wipes a noted fact with one that failed its check."""

from __future__ import annotations

from decimal import Decimal

from invoicebot.modules.exports import screens_unit


def test_a_typed_block_drops_a_fact_that_fails_its_check() -> None:
    read = screens_unit.typed_facts("Placa: AB-12\nContenedor: MSKU1234567\nTara: 3.800")
    assert read == {"container": "MSKU1234567"}


def test_a_typed_block_of_only_bad_values_is_empty() -> None:
    assert screens_unit.typed_facts("Placa: zz\nRUC transportista: 123") == {}


def test_a_typed_block_keeps_what_passes() -> None:
    read = screens_unit.typed_facts("Placa: ABC-123\nTara: 3900")
    assert read == {"plate_tractor": "ABC-123", "tare_kg": Decimal("3900")}
