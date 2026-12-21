"""H-1221: the pure history planner, its helpers and its report."""

from __future__ import annotations

from datetime import UTC, date, datetime

from invoicebot.ops.reconcile_history import (
    DUPLICATE_NUMBER,
    NO_SHIPMENT_FOLDER,
    Conflict,
    Counts,
    HistoricRow,
    HistoryPlan,
    QuoteRecord,
    ShipmentRecord,
    plan_history,
    render_report,
)

EARLIER = datetime(2026, 2, 1, 12, 0, tzinfo=UTC)
LATER = datetime(2026, 2, 10, 12, 0, tzinfo=UTC)
MIDDLE = datetime(2026, 2, 5, 12, 0, tzinfo=UTC)


def _row(
    drive_id: str,
    *,
    folder_path: str = "Empresa/Exportaciones/2026/Cliente A",
    name: str = "documento.pdf",
    modified_at: datetime = EARLIER,
    historic: bool = True,
) -> HistoricRow:
    """Return an inventory row with the defaults of a historic shipment file."""
    return HistoricRow(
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
    row = _row("a", folder_path="Empresa/Facturas/2026", name="Prof 12.pdf")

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
            folder_path="Empresa/Exportaciones/2026/Cliente A",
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
    """H-1221: a file in Empresa/Exportaciones/2026/Cliente A/ gives one shipment with file_count 1."""
    row = _row("a", folder_path="Empresa/Exportaciones/2026/Cliente A/")

    plan = plan_history([row])

    assert plan.shipments == (
        ShipmentRecord(
            source_folder="Empresa/Exportaciones/2026/Cliente A",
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
            source_folder="Empresa/Exportaciones/2026/Cliente A",
            year="2026",
            file_count=3,
            first_date=date(2026, 2, 1),
            last_date=date(2026, 2, 10),
        ),
    )


def test_file_directly_in_year_folder_is_no_shipment_folder_conflict() -> None:
    """H-1221: a file directly in Empresa/Exportaciones/2026 is a conflict `no shipment folder`."""
    row = _row("a", folder_path="Empresa/Exportaciones/2026")

    plan = plan_history([row])

    assert plan.shipments == ()
    assert plan.conflicts == (Conflict(drive_id="a", reason=NO_SHIPMENT_FOLDER),)


def test_quotation_directly_in_year_folder_is_quote_with_no_conflict_or_shipment() -> None:
    """H-1221: a quotation in Empresa/Exportaciones/2026 is a quote with no conflict and no shipment."""
    row = _row("a", folder_path="Empresa/Exportaciones/2026", name="Prof 7.pdf")

    plan = plan_history([row])

    assert [quote.number for quote in plan.quotes] == ["Prof7"]
    assert plan.shipments == ()
    assert plan.conflicts == ()


def test_quotation_in_shipment_folder_is_quote_and_shipment_file() -> None:
    """H-1221: a quotation file inside a shipment folder gives one quote and counts for the shipment."""
    row = _row("a", folder_path="Empresa/Exportaciones/2026/Cliente A", name="Prof 7.pdf")

    plan = plan_history([row])

    assert [quote.number for quote in plan.quotes] == ["Prof7"]
    assert plan.shipments == (
        ShipmentRecord(
            source_folder="Empresa/Exportaciones/2026/Cliente A",
            year="2026",
            file_count=1,
            first_date=date(2026, 2, 1),
            last_date=date(2026, 2, 1),
        ),
    )


def test_duplicate_quotation_still_counts_for_shipment() -> None:
    """H-1221: three files with two sharing a quote number give one quote, one conflict, file_count 3."""
    rows = [
        _row("a", name="Prof 7.pdf"),
        _row("b", name="prof-007.pdf"),
        _row("c", name="documento.pdf"),
    ]

    plan = plan_history(rows)

    assert [quote.number for quote in plan.quotes] == ["Prof7"]
    assert plan.conflicts == (Conflict(drive_id="b", reason=DUPLICATE_NUMBER),)
    assert plan.shipments == (
        ShipmentRecord(
            source_folder="Empresa/Exportaciones/2026/Cliente A",
            year="2026",
            file_count=3,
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


def test_report_shows_counts_only() -> None:
    """H-1221: the report holds counts only, with no names or paths."""
    rows = [
        HistoricRow("a", "Empresa/Exportaciones/2026/Cliente A", "Prof 7.pdf", EARLIER, True),
        HistoricRow("b", "Empresa/Exportaciones/2026/Cliente A", "prof-007.pdf", LATER, True),
    ]
    plan = plan_history(rows)
    assert plan == HistoryPlan(
        quotes=(
            QuoteRecord(
                number="Prof7",
                source_drive_id="a",
                folder_path="Empresa/Exportaciones/2026/Cliente A",
                file_name="Prof 7.pdf",
                document_date=EARLIER.date(),
            ),
        ),
        shipments=(
            ShipmentRecord(
                source_folder="Empresa/Exportaciones/2026/Cliente A",
                year="2026",
                file_count=2,
                first_date=EARLIER.date(),
                last_date=LATER.date(),
            ),
        ),
        conflicts=(Conflict(drive_id="b", reason=DUPLICATE_NUMBER),),
    )

    report = render_report(plan, Counts(quotes=1, shipments=0))

    assert report == (
        "quotes: 1\n"
        "shipments: 1\n"
        "quotes already exist: 1\n"
        "shipments already exist: 0\n"
        "conflicts: 1\n"
        "  duplicate number: 1"
    )
    assert "Prof" not in report
    assert "Exportaciones" not in report
    assert "Cliente" not in report
    assert "pdf" not in report
