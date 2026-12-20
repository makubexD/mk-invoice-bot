"""R-G42, R-G48: movement lines and summary totals are read from invented statement text."""

from __future__ import annotations

import time
from datetime import date
from decimal import Decimal

import pytest

from invoicebot.modules.bank.lines import Line, Mismatch, Read, Unreadable, read

SUMMARY_A = "1,000.00 10.00 0.00 0.00 0.00 0.00 0.00 1,010.00 0.00\n"
ZERO_A = "0.00 0.00 0.00 0.00 0.00 0.00 0.00 0.00 0.00\n"
ZERO_B = "0.00 0.00 0.00 0.00 0.00 0.00 0.00 0.00 0.00 0.00\n"


def test_layout_a_reads_lines_and_checks_totals() -> None:
    """R-G42: layout A reads credits and debits in order and checks the summary columns."""
    text = (
        "ESTADO DE CUENTA\n"
        "01-11 Ingreso por venta 1,200.00 5,200.00\n"
        "05-11 Compra de insumos 300.50- 4,899.50\n"
        "\n"
        "10-11 Devolucion recibida 50.49 4,950.00-\n"
        "12-11 Pago de servicio .99- 4,949.01-\n"
        "4,000.00 1,000.00 200.00 200.50 100.00 50.49 0.99 4,949.00 0.00\n"
    )
    result = read(text, 2026, 11)
    assert result == Read(
        lines=(
            Line(date(2026, 11, 1), "Ingreso por venta", "in", Decimal("1200.00")),
            Line(date(2026, 11, 5), "Compra de insumos", "out", Decimal("300.50")),
            Line(date(2026, 11, 10), "Devolucion recibida", "in", Decimal("50.49")),
            Line(date(2026, 11, 12), "Pago de servicio", "out", Decimal("0.99")),
        ),
        total_in=Decimal("1250.49"),
        total_out=Decimal("301.49"),
        closing=Decimal("4949.00"),
    )


def test_layout_a_mismatch_when_credit_columns_differ() -> None:
    """R-G42: credit columns that do not add up to the credit lines give an ``in`` mismatch."""
    text = "03-11 Venta local 100.00 1,100.00\n1,000.00 100.01 0.00 0.00 0.00 0.00 0.00 1,100.01 0.00\n"
    assert read(text, 2026, 11) == Mismatch("in", Decimal("100.00"), Decimal("100.01"))


def test_layout_a_mismatch_when_debit_columns_differ() -> None:
    """R-G42: debit columns that do not add up to the debit lines give an ``out`` mismatch."""
    text = "04-11 Gasto menor 50.00- 950.00\n1,000.00 0.00 0.00 50.01 0.00 0.00 0.00 950.00 0.00\n"
    assert read(text, 2026, 11) == Mismatch("out", Decimal("50.00"), Decimal("50.01"))


def test_layout_a_closing_keeps_its_dash_sign() -> None:
    """R-G42: layout A uses absolute movement columns and a signed closing balance."""
    text = "02-11 Cobro menor 10.00 1,010.00\n1,010.00 10.00- 0.00 0.00 0.00 0.00 0.00 1,000.00- 0.00\n"
    result = read(text, 2026, 11)
    assert isinstance(result, Read)
    assert result.total_in == Decimal("10.00")
    assert result.closing == Decimal("-1000.00")


def test_layout_b_reads_lines_from_its_own_pattern() -> None:
    """R-G42: layout B reads the first date, leading-dash debits and checks both totals."""
    text = (
        "02/11 02/11 Venta de prueba 500.00 2,500.00\n"
        "05/11 06/11 Pago a proveedor -125.50 2,374.50\n"
        "2,000.00 500.00 125.50 0.00 0.00 0.00 0.00 0.00 0.00 2,374.50\n"
    )
    result = read(text, 2026, 11)
    assert result == Read(
        lines=(
            Line(date(2026, 11, 2), "Venta de prueba", "in", Decimal("500.00")),
            Line(date(2026, 11, 5), "Pago a proveedor", "out", Decimal("125.50")),
        ),
        total_in=Decimal("500.00"),
        total_out=Decimal("125.50"),
        closing=Decimal("2374.50"),
    )


def test_layout_b_mismatch_when_opening_and_net_differ_from_closing() -> None:
    """R-G42: layout B checks opening plus net against the closing balance first."""
    text = "02/11 02/11 Venta 500.00 2,500.00\n-2,000.00 500.00 0.00 0.00 0.00 0.00 0.00 0.00 0.00 2,600.00\n"
    assert read(text, 2026, 11) == Mismatch("closing", Decimal("-1500.00"), Decimal("2600.00"))


def test_layout_b_mismatch_when_movement_columns_differ() -> None:
    """R-G42: layout B checks the absolute column sum against the lines' total."""
    text = "02/11 02/11 Venta 500.00 2,500.00\n2,000.00 400.00 50.00 0.00 0.00 0.00 0.00 0.00 0.00 2,500.00\n"
    assert read(text, 2026, 11) == Mismatch("movements", Decimal("500.00"), Decimal("450.00"))


@pytest.mark.parametrize(
    "text",
    [
        "01-11 Ingreso 10.00 110.00\n",
        "",
        "\x00\x01\x02 8f3a \u2588\u2591 random bytes",
    ],
)
def test_no_summary_line_is_unreadable(text: str) -> None:
    """R-G42: movement lines without a summary, empty text and binary-like text are unreadable."""
    assert read(text, 2026, 11) == Unreadable()


def test_movement_two_months_before_is_unreadable() -> None:
    """R-G42: a movement whose month is not the statement's or the previous one is unreadable."""
    assert read(f"05-09 Ingreso 10.00 110.00\n{ZERO_A}", 2026, 11) == Unreadable()


def test_two_different_summary_lines_are_unreadable() -> None:
    """R-G42: two summary lines with different figures are unreadable."""
    text = f"{ZERO_A}1.00 0.00 0.00 0.00 0.00 0.00 0.00 0.00 0.00\n"
    assert read(text, 2026, 11) == Unreadable()


def test_repeated_summary_line_is_read() -> None:
    """R-G42: the same summary line repeated on a second page is read once."""
    text = f"01-11 Ingreso 10.00 110.00\n{SUMMARY_A}{SUMMARY_A}"
    result = read(text, 2026, 11)
    assert isinstance(result, Read)
    assert len(result.lines) == 1


def test_summary_lines_of_both_layouts_are_unreadable() -> None:
    """R-G42: a summary of layout A and one of layout B in the same text are unreadable."""
    assert read(f"{ZERO_A}{ZERO_B}", 2026, 11) == Unreadable()


def test_impossible_date_is_unreadable() -> None:
    """R-G42: a movement dated 31-02 makes the text unreadable."""
    assert read(f"31-02 Ingreso 10.00 110.00\n{SUMMARY_A}", 2026, 11) == Unreadable()


def test_december_line_of_january_statement_belongs_to_previous_year() -> None:
    """R-G42: a December line in a January statement takes the previous year."""
    text = f"31-12 Cierre de ano 10.00 1,010.00\n{SUMMARY_A}"
    result = read(text, 2027, 1)
    assert isinstance(result, Read)
    assert result.lines[0].day == date(2026, 12, 31)


@pytest.mark.parametrize("summary", [ZERO_A, ZERO_B])
def test_zero_summary_with_no_movements_is_read(summary: str) -> None:
    """R-G42: a zero summary with no movement lines is a read with no lines."""
    assert read(summary, 2026, 11) == Read((), Decimal("0"), Decimal("0"), Decimal("0"))


def test_long_description_is_cut_and_squeezed() -> None:
    """R-G42: a description has its runs of spaces squeezed and is cut to 200 characters."""
    raw = "Nota   interna   " + "dato " * 60
    expected = " ".join(raw.split())[:200]
    result = read(f"01-11 {raw} 10.00 110.00\n{SUMMARY_A}", 2026, 11)
    assert isinstance(result, Read)
    assert result.lines[0].description == expected
    assert len(result.lines[0].description) == 200
    assert "  " not in result.lines[0].description


def test_amounts_without_thousands_separators_are_read() -> None:
    """R-G48: invented figures written without thousands separators are read as amounts."""
    text = "01-11 Compra menor 1234.56 5000.00\n0.00 1234.56 0.00 0.00 0.00 0.00 0.00 5000.00 0.00\n"
    result = read(text, 2026, 11)
    assert isinstance(result, Read)
    assert result.total_in == Decimal("1234.56")
    assert result.lines[0].amount == Decimal("1234.56")


def test_lines_over_500_characters_are_skipped() -> None:
    """R-G42: lines over 500 characters are skipped before any pattern is tried."""
    long_movement = "31-02 " + "x" * 500 + " 10.00 110.00\n"
    long_summary = " " * 500 + "0.00 0.00 0.00 0.00 0.00 0.00 0.00 0.00 0.00\n"
    text = f"01-11 Ingreso 10.00 110.00\n{SUMMARY_A}{long_movement}{long_summary}"
    result = read(text, 2026, 11)
    assert isinstance(result, Read)
    assert len(result.lines) == 1


def test_more_than_5000_movement_lines_is_unreadable() -> None:
    """R-G42: up to 5000 movement lines are read, and more than 5000 are unreadable."""
    line = "01-11 Ingreso 0.00 0.00\n"
    at_limit = read(f"{line * 5000}{ZERO_A}", 2026, 11)
    assert isinstance(at_limit, Read)
    assert len(at_limit.lines) == 5000
    assert read(f"{line * 5001}{ZERO_A}", 2026, 11) == Unreadable()


def test_non_printable_characters_are_dropped_from_description() -> None:
    """R-G42: a description keeps only printable characters and turns tabs into spaces."""
    result = read(f"01-11 Ingr\x00eso\tpor venta 10.00 110.00\n{SUMMARY_A}", 2026, 11)
    assert isinstance(result, Read)
    assert result.lines[0].description == "Ingreso por venta"


def test_line_amount_of_13_digits_is_unreadable() -> None:
    """R-G42: a line amount that cannot fit numeric(14,2) makes the text unreadable."""
    text = f"01-11 Ingreso 1000000000000.00 0.00\n{ZERO_A}"
    assert read(text, 2026, 11) == Unreadable()


def test_summary_figure_of_13_digits_is_unreadable() -> None:
    """R-G42: a summary figure that cannot fit numeric(14,2) makes the text unreadable."""
    text = "1000000000000.00 0.00 0.00 0.00 0.00 0.00 0.00 0.00 0.00\n"
    assert read(text, 2026, 11) == Unreadable()


def test_summary_columns_adding_up_to_13_digits_are_unreadable() -> None:
    """R-G42: figures that each fit but add up to more than numeric(14,2) make the text unreadable."""
    figure = "400000000000.00"
    text = f"0.00 {figure} {figure} 0.00 0.00 {figure} 0.00 0.00 0.00\n"
    assert read(text, 2026, 11) == Unreadable()


def test_long_space_runs_in_a_non_movement_line_are_read_fast() -> None:
    """R-G42: the movement patterns stay linear on lines with long space runs that do not match."""
    slow = "01-11" + " " * 240 + "x" + " " * 240 + "x"
    text = f"{slow}\n" * 2000 + ZERO_A
    started = time.monotonic()
    result = read(text, 2026, 11)
    elapsed = time.monotonic() - started
    assert result == Read((), Decimal("0"), Decimal("0"), Decimal("0"))
    assert elapsed < 5
