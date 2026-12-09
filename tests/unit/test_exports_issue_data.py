"""R-E41, R-E42: the data an issued document carries, from the facts of EM-024 and EM-047. Synthetic data."""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, date, datetime
from decimal import Decimal

from invoicebot.modules.exports import issue_data, records
from invoicebot.modules.exports.issue_data import GuideFacts, InvoiceFacts, Missing, ProformaLine
from invoicebot.sunat.issue_port import CreditNote, Guide, Invoice

_DAY = date(2026, 12, 9)
_NOW = datetime(2026, 12, 9, 10, 0, tzinfo=UTC)
_UNIT = records.Unit(
    operation_id=1,
    dam="118-2026-40-123456",
    container="MSKU1234567",
    tare_kg=None,
    carrier_name="Transportes Demo",
    carrier_ruc="20100000001",
    driver_name="Juan Perez",
    driver_dni="12345678",
    driver_licence="Q12345678",
    plate_tractor="ABC123",
    plate_trailer="XYZ789",
    seal_customs="C1",
    seal_line="L1",
    seal_extra=None,
    terminal_name="Terminal Demo",
    terminal_ruc="20100000002",
    terminal_address="Av. Puerto 1",
    confirmed_at=None,
    pallets=20,
    gross_kg=None,
    guide_doc=None,
    guide_done_at=None,
)
_GUIDE = GuideFacts(
    unit=_UNIT,
    mtc="MTC-1",
    tuc_tractor="TUC-A",
    tuc_trailer="TUC-B",
    origin_address="Calle Demo 1",
    origin_annex="0001",
    gross_kg=Decimal("22000"),
    cases=Decimal(1200),
)
_INVOICE = InvoiceFacts(
    customer_name="Buyer Inc",
    tax_id="12-3456789",
    address="1 Main St",
    country="US",
    currency="USD",
    total=Decimal("3000.00"),
    lines=(
        ProformaLine("Agua 625ml", Decimal(400), "CAJA", Decimal("2.50")),
        ProformaLine("Gaseosa", Decimal(800), "CAJA", Decimal("2.50")),
    ),
    incoterm="FOB",
    loading_port="CALLAO",
    payment_terms="Contado",
)


def _invoice() -> Invoice:
    built = issue_data.build_invoice(_INVOICE, "E001", 7, _DAY)
    assert isinstance(built, Invoice)
    return built


def test_a_complete_operation_gives_an_invoice_line_by_line() -> None:
    """R-E24: one line per proforma line, IGV none, the observation of the proforma."""
    invoice = _invoice()
    assert [line.description for line in invoice.lines] == ["Agua 625ml", "Gaseosa"]
    assert [line.amount for line in invoice.lines] == [Decimal("1000.00"), Decimal("2000.00")]
    assert invoice.total == Decimal("3000.00")
    assert invoice.observation == "1,200 CAJAS -- FOB CALLAO"
    assert (invoice.series, invoice.number, invoice.issued_on) == ("E001", 7, _DAY)
    assert "IGV 0.00" in "\n".join(issue_data.render(invoice))


def test_a_customer_without_tax_id_or_address_is_missing() -> None:
    """R-E41: EM-099 names each value the bot does not hold."""
    facts = replace(_INVOICE, tax_id=None, address="", country=None)
    built = issue_data.build_invoice(facts, "E001", 7, _DAY)
    assert built == Missing(("Identificación", "Dirección", "País"))


def test_a_line_without_price_is_missing() -> None:
    """R-E41: the line is named by its position."""
    lines = (_INVOICE.lines[0], replace(_INVOICE.lines[1], price=None))
    built = issue_data.build_invoice(replace(_INVOICE, lines=lines), "E001", 7, _DAY)
    assert built == Missing(("Precio de la línea 2",))


def test_a_complete_guide_is_built_from_the_unit_facts() -> None:
    """R-E41: the guide repeats what EM-024 shows."""
    built = issue_data.build_guide(_GUIDE, "T001", 3, _NOW)
    assert isinstance(built, Guide)
    assert (built.dam, built.container, built.seals) == ("118-2026-40-123456", "MSKU1234567", ("C1", "L1"))
    assert (built.pallets, built.cases, built.carrier_mtc) == (20, 1200, "MTC-1")
    assert [(p.plate, p.tuc) for p in built.plates] == [("ABC123", "TUC-A"), ("XYZ789", "TUC-B")]
    assert "Carreta: XYZ789 (TUC TUC-B)" in issue_data.render(built)


def test_a_guide_with_no_dam_is_missing() -> None:
    """R-E41: the DAM is named; nothing else is."""
    facts = replace(_GUIDE, unit=replace(_UNIT, dam=None))
    assert issue_data.build_guide(facts, "T001", 3, _NOW) == Missing(("DAM",))


def test_a_guide_with_no_unit_names_everything_the_unit_holds() -> None:
    """R-E41: no unit noted yet gives a list, not an error."""
    built = issue_data.build_guide(replace(_GUIDE, unit=None, mtc=None), "T001", 3, _NOW)
    assert isinstance(built, Missing)
    assert {"DAM", "MTC", "Pallets", "Contenedor"} <= set(built.names)


def test_a_credit_note_carries_the_original_lines_and_total() -> None:
    """R-E41: the whole of the invoice is reversed."""
    original = _invoice()
    note = issue_data.build_credit_note(original, "E001-7", "EC01", 2, _DAY)
    assert isinstance(note, CreditNote)
    assert note.invoice.lines == original.lines
    assert note.invoice.total == original.total
    shown = issue_data.render(note)
    assert shown[:3] == ["Nota de crédito · serie EC01", "Anula: E001-7", "Motivo: Anulación de la operación"]
    assert "Total: USD 3,000.00 · IGV 0.00" in shown


def test_the_text_shows_the_series_and_not_the_number_or_date() -> None:
    """R-E42: EM-090 lists the kind, the series and the values."""
    shown = "\n".join(issue_data.render(_invoice()))
    assert "serie E001" in shown
    assert "2026" not in shown


def _digest(
    facts: InvoiceFacts = _INVOICE, environment: str = "prod", series: str = "E001", kind: str = "invoice"
) -> str:
    return issue_data.digest(kind, environment, series, facts)


def test_the_digest_changes_with_the_data_the_environment_and_the_series() -> None:
    """R-E42: a button confirms once; any of these changes it."""
    first = _digest()
    lines = (replace(_INVOICE.lines[0], quantity=Decimal(401)), _INVOICE.lines[1])
    changed = [
        _digest(replace(_INVOICE, lines=lines)),
        _digest(replace(_INVOICE, payment_terms="Crédito 30 días")),
        _digest(environment="test"),
        _digest(series="E002"),
        _digest(kind="credit_note"),
    ]
    assert first not in changed
    assert len(set(changed)) == len(changed)


def test_the_digest_changes_with_a_seal_and_not_with_the_day() -> None:
    """R-E42: a seal is data; the number and the day are not."""
    first = issue_data.digest("guide", "prod", "T001", _GUIDE)
    resealed = replace(_GUIDE, unit=replace(_UNIT, seal_line="L2"))
    assert issue_data.digest("guide", "prod", "T001", resealed) != first
    assert issue_data.digest("guide", "prod", "T001", _GUIDE) == first
    other_day = issue_data.build_invoice(_INVOICE, "E001", 8, date(2026, 12, 10))
    assert isinstance(other_day, Invoice)
    assert issue_data.digest("invoice", "prod", "E001", _INVOICE) == _digest()
