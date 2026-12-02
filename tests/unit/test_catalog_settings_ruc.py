"""Tests for the catalog's settings and RUC checks."""

from __future__ import annotations

from datetime import time
from pathlib import Path
from typing import Any

import pytest
from pydantic import ValidationError

from invoicebot.extract import validate
from invoicebot.kernel.config import ErpConfig
from invoicebot.modules.catalog.ruc import is_valid_ruc, ruc_problem, rucs_in_text
from invoicebot.modules.catalog.settings import CatalogSettings

ALLOWLIST = Path(__file__).resolve().parents[1] / "synthetic_rucs.txt"
BAD_CHECK_DIGIT_RUC = "20000000002"
SUPPLIER_RUC = "20000000001"
OTHER_SUPPLIER_RUC = "20000000044"
COMPANY_RUC = "20999999990"


def _allowlisted_rucs() -> list[str]:
    lines = ALLOWLIST.read_text(encoding="utf-8").splitlines()
    return [value for line in lines if (value := line.split("#", 1)[0].strip())]


def _settings(section: dict[str, Any]) -> CatalogSettings:
    return CatalogSettings.from_erp(ErpConfig(modules={"catalog": section}))


def _anexo(code: str, address: str = "AV. EJEMPLO 100, LIMA") -> dict[str, str]:
    return {"code": code, "address": address}


def test_company_anexos_default_to_empty() -> None:
    """R-C9 without a setting the company has no anexos."""
    assert _settings({}).company_anexos == ()


def test_company_anexos_load_in_order() -> None:
    """R-C9 two valid entries load in the order given."""
    settings = _settings({"company_anexos": [_anexo("0002"), _anexo("0001", "  JR. EJEMPLO 200  ")]})

    assert [(a.code, a.address) for a in settings.company_anexos] == [
        ("0002", "AV. EJEMPLO 100, LIMA"),
        ("0001", "JR. EJEMPLO 200"),
    ]


def test_company_anexos_accept_an_empty_list() -> None:
    """R-C9 an empty list is the same as none."""
    assert _settings({"company_anexos": []}).company_anexos == ()


@pytest.mark.parametrize(
    "entries",
    [
        [_anexo("001")],
        [_anexo("00001")],
        [_anexo("00a1")],
        [_anexo("٠٠٠١")],
        [_anexo("0001", "   ")],
        [_anexo("0001", "x" * 121)],
        [_anexo(f"{n:04d}") for n in range(9)],
        [_anexo("0001"), _anexo("0001", "OTRA")],
    ],
)
def test_company_anexos_reject_bad_entries(entries: list[dict[str, str]]) -> None:
    """R-C9 a bad code, a blank or long address, nine entries or a repeated code are refused."""
    with pytest.raises(ValidationError, match="company_anexos"):
        _settings({"company_anexos": entries})


@pytest.mark.parametrize("erp", [ErpConfig(), ErpConfig(modules={"catalog": {}})])
def test_settings_defaults(erp: ErpConfig) -> None:
    """R-C14 without settings the thresholds are 0.9 and 0.7, with no dictionary, at 07:00."""
    settings = CatalogSettings.from_erp(erp)

    assert settings.alias_threshold == 0.9
    assert settings.doubt_threshold == 0.7
    assert settings.word_threshold == 0.9
    assert settings.dictionary is None
    assert settings.recheck_at == time(7, 0)


def test_settings_thresholds_come_from_erp_yaml() -> None:
    """R-C14 the matcher thresholds are read from the catalog's section."""
    settings = _settings({"alias_threshold": 0.95, "doubt_threshold": 0.6})

    assert (settings.alias_threshold, settings.doubt_threshold) == (0.95, 0.6)


@pytest.mark.parametrize(("value", "expected"), [(0.85, 0.85), (1, 1)])
def test_settings_word_threshold_is_read_from_erp_yaml(value: float, expected: float) -> None:
    """E-D058 word_threshold is read from the catalog's section; 1 is accepted."""
    assert _settings({"word_threshold": value}).word_threshold == expected


@pytest.mark.parametrize("value", [0, -0.1, 1.1])
def test_settings_reject_a_word_threshold_out_of_range(value: float) -> None:
    """E-D058 word_threshold must be above 0 and at most 1."""
    with pytest.raises(ValidationError, match="word_threshold"):
        _settings({"word_threshold": value})


@pytest.mark.parametrize(
    ("section", "message"),
    [
        ({"doubt_threshold": 0.9}, "doubt_threshold < alias_threshold"),
        ({"alias_threshold": 1.1}, "doubt_threshold < alias_threshold"),
        ({"other": 1}, "Extra inputs are not permitted"),
    ],
)
def test_settings_reject_a_bad_section(section: dict[str, Any], message: str) -> None:
    """R-C14 unordered or out-of-range thresholds and unknown keys are rejected."""
    with pytest.raises(ValidationError, match=message):
        _settings(section)


@pytest.mark.parametrize("ruc", [*_allowlisted_rucs(), BAD_CHECK_DIGIT_RUC])
def test_is_valid_ruc_agrees_with_extract(ruc: str) -> None:
    """R-C2 the catalog's own check digit gives the same answer as capture's."""
    assert is_valid_ruc(ruc) is validate.is_valid_ruc(ruc)


@pytest.mark.parametrize(
    ("text", "problem"),
    [
        ("2000000001", "tiene 10 dígitos; debe tener 11"),
        (BAD_CHECK_DIGIT_RUC, "el dígito verificador no cuadra"),
        ("2000000000A", "solo debe tener números"),
        (SUPPLIER_RUC, None),
        ("200-0000-0001", None),
    ],
)
def test_ruc_problem(text: str, problem: str | None) -> None:
    """R-C5 the RUC's characters, length and check digit are checked, each with its reason."""
    assert ruc_problem(text) == problem


@pytest.mark.parametrize(
    ("text", "found"),
    [
        (
            f"RUC {SUPPLIER_RUC} ... cliente {COMPANY_RUC} ... RUC {SUPPLIER_RUC}",
            [SUPPLIER_RUC],
        ),
        (f"{OTHER_SUPPLIER_RUC} y {SUPPLIER_RUC}", [OTHER_SUPPLIER_RUC, SUPPLIER_RUC]),
        (BAD_CHECK_DIGIT_RUC, []),
        (f"{SUPPLIER_RUC}0", []),
    ],
)
def test_rucs_in_text(text: str, found: list[str]) -> None:
    """R-C5 a forwarded email gives its valid RUCs, once each and without the company's."""
    assert rucs_in_text(text, exclude=COMPANY_RUC) == found
