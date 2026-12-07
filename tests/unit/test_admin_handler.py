"""Unit tests for the admin handler's date and list helpers (R-K20, E-D013)."""

from __future__ import annotations

from datetime import UTC, date, datetime

import pytest

from invoicebot.kernel.registry import area_list
from invoicebot.kernel.texts_es import KERNEL
from invoicebot.modules.admin.handler import cover_date, cover_end

TODAY = date(2026, 11, 30)


@pytest.mark.parametrize(
    ("typed", "expected"),
    [
        ("15/12", date(2026, 12, 15)),
        ("30/11", TODAY),
        ("10/01", date(2027, 1, 10)),
        (" 5/1 ", date(2027, 1, 5)),
        ("15/12/2026", date(2026, 12, 15)),
        ("29/11", None),
        ("29/11/2026", None),
        ("01/06/2027", date(2027, 6, 1)),
        ("02/06/2027", None),
        ("31/02", None),
        ("mañana", None),
    ],
)
def test_cover_date_reads_the_next_date_within_six_months(typed: str, expected: date | None) -> None:
    """R-K20 AD-022 a cover date is dd/mm or dd/mm/aaaa, from today up to 183 days ahead."""
    assert cover_date(typed, TODAY) == expected


def test_cover_end_is_midnight_local_after_the_chosen_day() -> None:
    """E-D013 a cover ends at 00:00 owner time the day after the chosen date."""
    assert cover_end(date(2026, 12, 15), "America/Lima") == datetime(2026, 12, 16, 5, 0, tzinfo=UTC)


@pytest.mark.parametrize(
    ("areas", "expected"),
    [
        (frozenset(), "sin áreas"),
        (frozenset({"compras"}), "Compras"),
        (frozenset({"embarques", "ventas"}), "Ventas y Embarques"),
        (frozenset({"compras", "embarques", "ventas"}), "Ventas, Compras y Embarques"),
    ],
)
def test_area_list_joins_titles_in_order_with_y(areas: frozenset[str], expected: str) -> None:
    """R-K20 area lists read "Ventas, Compras y Embarques"."""
    assert area_list(areas, KERNEL.entries) == expected
