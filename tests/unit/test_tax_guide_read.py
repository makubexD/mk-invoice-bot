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
        ("Total S/ 557 S/ 557 S/ 557", Decimal("557.00")),
        ("Total S/ 1,240", Decimal("1240.00")),
        ("Total a pagar: S/. 80", Decimal("80.00")),
        ("Total S/ 557 S/ 558 S/ 559", None),
        ("Total S/ 557.00 S/ 558.00", None),
        ("Total S/ 557.00 S/ 557.00", Decimal("557.00")),
        ("Total 2026", None),
        ("Total 3 días", None),
        ("Total S/ 1,24", None),
        ("Total S/ 557.5", None),
        ("Total a pagar S/ 1.723,00", None),
        ("Total a pagar S/ 0", None),
        ("Monto Proyectado S/ 557 S/ 557", None),
        ("Total S/557", Decimal("557.00")),
        ("Total S/ 557. El NPS vence", Decimal("557.00")),
        ("Total S/ 1'723.00", None),
        ("Total S/ 1\u2019723.00", None),
        ("Total S/ 1 723", None),
        ("Total S/ 12 500", None),
        ("Total S/ 557 .50", None),
        ("Total S/ 18%", None),
        ("Total S/ 18/12/2026", None),
        ("Total S/ 557 S/ 558,00", None),
        ("Total S/ 557 S/ 1,24", None),
        ("Total S/ 557.00 S/ 558,00", None),
        ("Total S/ 0 S/ 557", Decimal("557.00")),
        ("Total S/ 1\u2018723", None),
        ("Total S/ 1-723", None),
        ("Total S/ 1 ,723", None),
        ("Total S/ 557 ,50", None),
        ("Total S/ 557 - S/ 558", None),
        ("Total S/ 557\n15 días", None),
        ("Total a pagar S/ 1'723.00 Total S/ 100", None),
        ("Total a pagar S/ 1'723.00\nTotal 100.00", None),
    ],
)
def test_the_amount(text: str, expected: Decimal | None) -> None:
    """R-TX14: exactly one distinct amount after a total label; never a sum or a guess."""
    assert amount_of_text(text) == expected


def test_a_whole_amount_is_stored_with_cents() -> None:
    """R-TX14: whole soles after S/ are an amount with two decimals, as ``tax_months.amount`` holds it."""
    assert str(amount_of_text("Total S/ 557")) == "557.00"


def test_the_payment_slip_with_one_column_per_pay_day() -> None:
    """R-TX14: SUNAT's payment slip repeats one whole amount per pay day; that is one amount."""
    slip = (
        "Fecha de Pago 18/12/2026 19/12/2026 20/12/2026\r\n"
        "Monto Proyectado S/ 557 S/ 557 S/ 557\r\n"
        "202611 3121-RENTA - REGIMEN MYPE TRIBUTARIO - S/ 557 S/ 557 S/ 557\r\n"
        "Total S/ 557 S/ 557 S/ 557\r\n"
        "El NPS tendrá vigencia durante 15 días calendario."
    )
    assert amount_of_text(slip) == Decimal("557.00")


def test_a_number_split_by_the_text_cut_is_not_an_amount() -> None:
    """R-TX14 (R-I5): the first digits of a number cut at 200,000 characters are never read as the amount."""
    lead = "x" * (200_000 - len(" Total S/ 17")) + " "
    assert amount_of_text(lead + "Total S/ 1723") is None
    assert amount_of_text(lead + "Total S/ 17") == Decimal("17.00")
    assert amount_of_text(lead[:-4] + "Total S/ 12 500") is None
    assert amount_of_text(lead[:-5] + "Total S/ 557 S/ 558") is None
    assert amount_of_text(lead[:-9] + "Total 557.00 558.00") is None


def test_many_distinct_amounts_are_refused_quickly() -> None:
    """R-TX14 (R-I5): values chosen to collide in a set end at the second distinct one, fast."""
    hostile = "total" + "".join(f" s/ {k * (2**61 - 1)}" for k in range(1, 9000))
    start = time.monotonic()
    assert amount_of_text(hostile[:200_000]) is None
    assert time.monotonic() - start < 1


def test_long_runs_of_digits_and_amounts_are_read_quickly() -> None:
    """R-TX14 (R-I5): a label before 200k digits, or before 20k amounts in a row, is answered fast."""
    start = time.monotonic()
    assert amount_of_text("total s/ " + "9" * 190_000) is None
    assert amount_of_text("total" + " s/ 5" * 20_000) == Decimal("5.00")
    assert amount_of_text("total s/ 1" * 20_000) == Decimal("1.00")
    assert time.monotonic() - start < 1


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
