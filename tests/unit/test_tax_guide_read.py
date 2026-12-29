"""R-TX14: month and amount are read from a mail subject and a guide, and only when unambiguous."""

from __future__ import annotations

import time
from decimal import Decimal

import pytest

from invoicebot.modules.tax.guide_read import (
    amount_of_text,
    month_in_numbers,
    month_of_subject,
    month_of_text,
)


@pytest.mark.parametrize(
    ("subject", "expected"),
    [
        ("Impuesto Octubre 2026", (2026, 10)),
        ("RE: Impuesto SETIEMBRE 2026", (2026, 9)),
        ("Impuesto septiembre 2026", (2026, 9)),
        ("Impuesto enero 2027", (2027, 1)),
        ("Impuesto Diciembre del 2026", (2026, 12)),
        ("Impuesto octubre", None),
        ("Impuesto 2026", None),
        ("Impuesto octubre 2026 y noviembre 2026", None),
        ("Impuesto octubre 2026 octubre 2026", (2026, 10)),
    ],
)
def test_the_subject_month(subject: str, expected: tuple[int, int] | None) -> None:
    """R-TX14: a month word with a year; none or two different ones give None."""
    assert month_of_subject(subject) == expected


def test_the_text_and_the_file_name() -> None:
    """R-TX14: the guide's own text or file name names the month the subject is checked against."""
    assert month_of_text("Periodo: octubre 2026", "guia.pdf") == (2026, 10)
    assert month_of_text("sin mes", "guia octubre 2026.pdf") == (2026, 10)
    assert month_of_text("octubre 2026", "guia noviembre 2026.pdf") is None
    assert month_of_text("nada", "nada.pdf") is None


def test_the_numeric_file_name() -> None:
    """R-TX14: a name like ``IGV 102026`` is month then year."""
    assert month_in_numbers("RK IGV 102026 nps.pdf") == (2026, 10)
    assert month_in_numbers("IGV 132026.pdf") is None
    assert month_in_numbers("guia.pdf") is None


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("Total a pagar: S/ 1,723.00", Decimal("1723.00")),
        ("IMPORTE A PAGAR  1723.00", Decimal("1723.00")),
        ("Total 12.50", Decimal("12.50")),
        ("Total a pagar 100.00\nTotal 100.00", Decimal("100.00")),
        ("Total 100.00\nTotal a pagar 150.00", None),
        ("Total a pagar", None),
        ("Total a pagar 1.723,00", None),
        ("Total a pagar S/ 0.00", None),
        ("Subtotal 10.00", None),
        ("Total a pagar 1723", None),
        ("Total a pagar 1,723.005", None),
    ],
)
def test_the_amount(text: str, expected: Decimal | None) -> None:
    """R-TX14: exactly one distinct amount after a total label; never a sum or a guess."""
    assert amount_of_text(text) == expected


def test_a_long_run_of_blanks_after_a_label_is_read_quickly() -> None:
    """R-TX14 (R-I5): 200k blanks after a label give no amount, fast."""
    start = time.monotonic()
    assert amount_of_text("total" + " " * 200_000 + "x") is None
    assert time.monotonic() - start < 1


def test_an_amount_too_large_for_the_column_is_not_taken() -> None:
    """R-TX14: a value above numeric(14,2) is no amount the bot can store; the admin is asked."""
    assert amount_of_text("Total a pagar 99999999999999999999.00") is None


@pytest.mark.parametrize(
    "subject",
    ["IGV Octubre y Noviembre 2026", "Impuesto Octubre/Noviembre 2026", "Impuesto enero marzo 2026"],
)
def test_a_subject_naming_two_months_with_one_year_names_none(subject: str) -> None:
    """R-TX14: a range of months in the subject is not one month; the admin is asked."""
    assert month_of_subject(subject) is None


def test_a_subject_with_one_month_and_year_still_names_it() -> None:
    """R-TX14: one month with its year is read as before."""
    assert month_of_subject("Impuesto Septiembre del 2026") == (2026, 9)
