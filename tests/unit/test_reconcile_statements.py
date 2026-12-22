"""R-9.16: statement bank, period parsing and missing months."""

from __future__ import annotations

import pytest

from invoicebot.modules.expenses.reconcile_statements import bank_of, missing_months, period_of


@pytest.mark.parametrize(
    ("folder_path", "name", "expected"),
    [
        ("EECC/BCP", "x.pdf", "bcp"),
        ("EECC", "IBK_2025-03.pdf", "ibk"),
        ("EECC", "Interbank marzo 2025.pdf", "ibk"),
        ("EECC", "x.pdf", None),
        ("EECC/BCP IBK", "x.pdf", None),
        ("EECC", "bcp interbank.pdf", None),
    ],
)
def test_bank_of(folder_path: str, name: str, expected: str | None) -> None:
    """R-9.16: the bank is recognised from folder path or name, and both banks give None."""
    assert bank_of(folder_path, name) == expected


@pytest.mark.parametrize(
    ("name", "expected"),
    [
        ("BCP_2025-03.pdf", (2025, 3)),
        ("2025_11 estado.pdf", (2025, 11)),
        ("03-2025.pdf", (2025, 3)),
        ("Estado marzo 2025.pdf", (2025, 3)),
        ("EECC Set 2024.pdf", (2024, 9)),
        ("Estado setiembre 2024.pdf", (2024, 9)),
        ("BCP_2019_03-2025.pdf", None),
        ("Estado septiembre 2024.pdf", (2024, 9)),
        ("Estado MARZO 2025.pdf", (2025, 3)),
        ("Estado febrero 2025.pdf", (2025, 2)),
        ("Estado diciembre 2025.pdf", (2025, 12)),
        ("2025-13.pdf", None),
        ("abc.pdf", None),
        ("estado 12345.pdf", None),
        ("2025.pdf", None),
        ("2025_EECC_BCP_01_SOL.pdf", (2025, 1)),
        ("2026_EECC_BCP_11_SOL.pdf", (2026, 11)),
        ("2025_EC_IBK_1234_01_012025_SOL.pdf", (2025, 1)),
        ("2025_EC_IBK_1234_11_112025_SOL.pdf", (2025, 11)),
        ("2026_EC_IBK_2050_04_042026_SOL.pdf", (2026, 4)),
        ("2025_EECC_XYZ_01_SOL.pdf", None),
        ("2025_EECC_BCP_13_SOL.pdf", None),
    ],
)
def test_period_of(name: str, expected: tuple[int, int] | None) -> None:
    """R-9.16: the period is parsed from the file name only, with range checks."""
    assert period_of(name) == expected


def test_missing_months_skips_present() -> None:
    """R-9.16: absent months between bounds are listed in order."""
    present = {(2025, 1), (2025, 3)}
    assert missing_months("2025-01", "2025-04", present) == ["2025-02", "2025-04"]


def test_missing_months_across_year_end() -> None:
    """R-9.16: the month range crosses a year boundary."""
    assert missing_months("2024-12", "2025-01", set()) == ["2024-12", "2025-01"]


def test_missing_months_rejects_reversed_bounds() -> None:
    """R-9.16: first after last raises ValueError."""
    with pytest.raises(ValueError, match="after"):
        missing_months("2025-04", "2025-01", set())


def test_missing_months_rejects_bad_format() -> None:
    """R-9.16: a bound not in YYYY-MM raises ValueError."""
    with pytest.raises(ValueError, match="YYYY-MM"):
        missing_months("2025-1", "2025-04", set())
