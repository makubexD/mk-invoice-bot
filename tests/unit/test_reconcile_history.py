"""H-1221: the pure history planner and its helpers."""

from __future__ import annotations

from datetime import UTC, date, datetime

from invoicebot.ops.reconcile_history import (
    DUPLICATE_NUMBER,
    NO_SHIPMENT_FOLDER,
    Conflict,
    HistoryPlan,
    InventoryRow,
    QuoteRecord,
    ShipmentRecord,
    plan_history,
)

EARLIER = datetime(2026, 2, 1, 12, 0, tzinfo=UTC)
LATER = datetime(2026, 2, 10, 12, 0, tzinfo=UTC)
MIDDLE = datetime(2026, 2, 5, 12, 0, tzinfo=UTC)


def _row(
    drive_id: str,
    *,
    folder_path: str = "Exportaciones/2026/Cliente A",
    name: str = "documento.pdf",
    modified_at: datetime = EARLIER,
    historic: bool = True,
) -> InventoryRow:
    """Return an inventory row with the defaults of a historic shipment file."""
    return InventoryRow(
        drive_id=drive_id,
        folder_path=folder_path,
        name=name,
        modified_at=modified_at,
        historic=historic,
    )


def test_non_historic_row_is_ignored() -> None:
    """H-1221: a non-historic row is ignored."""
    row = _row("a", historic=False)

    assert plan_history([row]) == HistoryPlan(quotes=(), shipments=(), conflicts=())


def test_row_outside_exportaciones_is_ignored() -> None:
    """H-1221: a row outside Exportaciones is ignored."""
    row = _row("a", folder_path="Facturas/2026", name="Prof 12.pdf")

    assert plan_history([row]) == HistoryPlan(quotes=(), shipments=(), conflicts=())


def test_quotation_names_normalise_and_duplicates_conflict() -> None:
    """H-1221: Prof 12.pdf, PROF_12.xlsx and prof-012.pdf all give number Prof12 (first wins)."""
    rows = [
        _row("b", name="PROF_12.xlsx"),
        _row("a", name="Prof 12.pdf"),
        _row("c", name="prof-012.pdf"),
    ]

    plan = plan_history(rows)

    assert plan.quotes == (
        QuoteRecord(
            number="Prof12",
            source_drive_id="a",
            folder_path="Exportaciones/2026/Cliente A",
            file_name="Prof 12.pdf",
            document_date=date(2026, 2, 1),
        ),
    )
    assert plan.conflicts == (
        Conflict(drive_id="b", reason=DUPLICATE_NUMBER),
        Conflict(drive_id="c", reason=DUPLICATE_NUMBER),
    )


def test_two_quotation_numbers_give_two_quotes() -> None:
    """H-1221: Prof7 and Prof8 give two quotes."""
    rows = [_row("a", name="Prof7.pdf"), _row("b", name="Prof8.pdf")]

    plan = plan_history(rows)

    assert [quote.number for quote in plan.quotes] == ["Prof7", "Prof8"]


def test_one_file_in_shipment_folder_gives_one_shipment() -> None:
    """H-1221: a file in Exportaciones/2026/Cliente A/ gives one shipment with file_count 1."""
    row = _row("a", folder_path="Exportaciones/2026/Cliente A/")

    plan = plan_history([row])

    assert plan.shipments == (
        ShipmentRecord(
            source_folder="Exportaciones/2026/Cliente A",
            year="2026",
            file_count=1,
            first_date=date(2026, 2, 1),
            last_date=date(2026, 2, 1),
        ),
    )


def test_three_files_in_shipment_folder_count_and_date_range() -> None:
    """H-1221: three files in that folder give file_count 3 and the right first and last date."""
    rows = [
        _row("a", modified_at=MIDDLE),
        _row("b", modified_at=LATER),
        _row("c", modified_at=EARLIER),
    ]

    plan = plan_history(rows)

    assert plan.shipments == (
        ShipmentRecord(
            source_folder="Exportaciones/2026/Cliente A",
            year="2026",
            file_count=3,
            first_date=date(2026, 2, 1),
            last_date=date(2026, 2, 10),
        ),
    )


def test_file_directly_in_year_folder_is_no_shipment_folder_conflict() -> None:
    """H-1221: a file directly in Exportaciones/2026 is a conflict `no shipment folder`."""
    row = _row("a", folder_path="Exportaciones/2026")

    plan = plan_history([row])

    assert plan.shipments == ()
    assert plan.conflicts == (Conflict(drive_id="a", reason=NO_SHIPMENT_FOLDER),)


def test_quotation_in_shipment_folder_is_quote_and_shipment_file() -> None:
    """H-1221: a quotation file inside a shipment folder gives one quote and counts for the shipment."""
    row = _row("a", folder_path="Exportaciones/2026/Cliente A", name="Prof 7.pdf")

    plan = plan_history([row])

    assert [quote.number for quote in plan.quotes] == ["Prof7"]
    assert plan.shipments == (
        ShipmentRecord(
            source_folder="Exportaciones/2026/Cliente A",
            year="2026",
            file_count=1,
            first_date=date(2026, 2, 1),
            last_date=date(2026, 2, 1),
        ),
    )


def test_document_date_uses_lima_time() -> None:
    """H-1221: the Lima date is used (2026-03-01 03:00 UTC is 2026-02-28)."""
    row = _row("a", name="Prof 12.pdf", modified_at=datetime(2026, 3, 1, 3, 0, tzinfo=UTC))

    plan = plan_history([row])

    assert plan.quotes[0].document_date == date(2026, 2, 28)


def test_empty_rows_give_empty_plan() -> None:
    """H-1221: an empty list gives an empty plan."""
    assert plan_history([]) == HistoryPlan(quotes=(), shipments=(), conflicts=())
