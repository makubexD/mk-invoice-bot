"""R-TX22: reading a refund resolution from its page's text (synthetic page, no real data)."""

from __future__ import annotations

from datetime import date
from decimal import Decimal

import pytest

from invoicebot.modules.tax.refund_read import Resolution, read_resolution

TODAY = date(2026, 12, 29)
PAGE = (
    "RESOLUCION DE INTENDENCIA\n"
    "Formulario 1649 Nro. 12345678 presentado el 21/10/2026\n"
    "Periodo: SETIEMBRE 2026   Tributo: 1011\n"
    "Se declara procedente la devolucion por S/ 78,526.00\n"
    "Lima, 05/11/2026\n"
)


def test_a_clear_page_is_read_in_full() -> None:
    assert read_resolution(PAGE, TODAY) == Resolution(
        2026, 9, Decimal("78526.00"), date(2026, 10, 21), date(2026, 11, 5)
    )


@pytest.mark.parametrize(
    "page",
    [
        PAGE + "Total S/ 100.00\n",  # two amounts
        PAGE.replace("S/ 78,526.00", "importe"),  # no amount
        PAGE.replace("SETIEMBRE 2026", ""),  # no period
        PAGE + "Impreso 07/11/2026\n",  # a third day
        PAGE.replace("05/11/2026", "31/02/2026"),  # an impossible day
        PAGE.replace("05/11/2026", "30/12/2026"),  # resolved after today
        PAGE.replace("21/10/2026", "21/08/2026"),  # filed before its period
        PAGE.replace("SETIEMBRE 2026", "SETIEMBRE 2026 Periodo: OCTUBRE 2026"),  # two period labels
        "",
    ],
)
def test_a_doubtful_page_gives_none(page: str) -> None:
    assert read_resolution(page, TODAY) is None


def test_a_date_in_words_is_not_the_period() -> None:
    page = PAGE.replace("SETIEMBRE 2026", "202609") + "Lima, 25 de noviembre de 2026\n"
    got = read_resolution(page, TODAY)
    assert got is not None
    assert (got.year, got.month) == (2026, 9)


def test_a_date_in_words_without_a_period_label_gives_none() -> None:
    page = PAGE.replace("Periodo: SETIEMBRE 2026", "Lima, 25 de noviembre de 2026")
    assert read_resolution(page, TODAY) is None


def test_a_slash_period_is_read() -> None:
    got = read_resolution(PAGE.replace("SETIEMBRE 2026", "09/2026"), TODAY)
    assert got is not None
    assert (got.year, got.month) == (2026, 9)


def test_a_period_in_words_wins_over_a_date_in_words() -> None:
    page = PAGE + "Lima, 25 de noviembre de 2026\n"
    got = read_resolution(page, TODAY)
    assert got is not None
    assert (got.year, got.month) == (2026, 9)


@pytest.mark.parametrize(
    "tail",
    ["Lima, junio 2026 bla", "Lima, 3 junio 2026", "Lima, octubre 2026"],
)
def test_a_month_after_the_periods_year_is_not_read(tail: str) -> None:
    page = PAGE.replace("SETIEMBRE 2026   Tributo", f"SETIEMBRE 2026 {tail}   Tributo")
    got = read_resolution(page, TODAY)
    assert got is not None
    assert (got.year, got.month) == (2026, 9)
