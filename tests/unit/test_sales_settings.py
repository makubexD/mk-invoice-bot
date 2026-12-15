"""The sales module's host config and settings (R-Q2, R-Q21, mvp2b spec §3)."""

from __future__ import annotations

import logging
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest
import yaml
from pydantic import ValidationError

from invoicebot.config.loader import load_config
from invoicebot.kernel.config import ErpConfig
from invoicebot.kernel.igv import IGV_KEY, igv_pct
from invoicebot.kernel.registry import ModuleOff, Registry
from invoicebot.kernel.wiring import ModuleDeps, erp_registry
from invoicebot.modules import AVAILABLE
from invoicebot.modules.sales import module
from invoicebot.modules.sales.settings import SalesSettings, missing_keys, sales_section

_EXAMPLE_CONFIG = Path(__file__).resolve().parents[2] / "config" / "example.yaml"
TEMPLATES = {"es": "example-template-es-id", "en": "example-template-en-id"}
SECTION = {"proforma_templates": TEMPLATES, "proforma_tab": "Cliente"}


def _account(code: str, currency: str, *, active: bool = True) -> dict[str, Any]:
    return {"code": code, "name": f"Banco {code}", "currency": currency, "sheet_code": code, "active": active}


def _erp(section: dict[str, Any] | None = None, **top: Any) -> ErpConfig:
    document = {
        "enabled": ["sales"],
        "mail": {"account": "ejemplo"},
        "operations_folder_id": "example-operations-folder-id",
        "modules": {"sales": SECTION if section is None else section},
        **top,
    }
    return ErpConfig.model_validate(document)


def _deps() -> ModuleDeps:
    seam: Any = object()  # the factory only keeps the seams
    return ModuleDeps(
        sunat=seam,
        company_ruc="20000000001",
        folders=seam,
        sheets=seam,
        media=seam,
        data_dir=Path("data"),
        company_mail=seam,
    )


def test_sales_settings_read_the_host_keys_and_defaults() -> None:
    """R-Q2: the templates and tab come from ``modules.sales``; §3's settings have their defaults."""
    settings = SalesSettings.model_validate(sales_section(_erp()))

    assert settings.proforma_templates == TEMPLATES
    assert settings.proforma_tab == "Cliente"
    assert (settings.number_prefix, settings.validity_days, settings.margin_pct) == ("COT", 2, Decimal(10))


@pytest.mark.parametrize(
    ("section", "reason"),
    [({**SECTION, "colour": "red"}, "colour"), ({**SECTION, "accounts": []}, "modules.bank")],
)
def test_sales_section_with_an_unknown_key_is_refused(section: dict[str, Any], reason: str) -> None:
    """R-Q2: a key the module does not know is refused, accounts of its own included."""
    with pytest.raises(ValueError, match=reason):
        module.build(_erp(section), None, _deps())  # type: ignore[arg-type]  # roles are not read


@pytest.mark.parametrize(
    ("erp", "key"),
    [
        (_erp(operations_folder_id=None), "operations_folder_id"),
        (_erp(mail=None), "mail"),
        (_erp({"proforma_tab": "Cliente"}), "modules.sales.proforma_templates.es"),
        (_erp({**SECTION, "proforma_templates": {"en": "example-template-en-id"}}), "templates.es"),
        (_erp({"proforma_templates": TEMPLATES}), "modules.sales.proforma_tab"),
    ],
)
def test_sales_missing_a_key_says_which(erp: ErpConfig, key: str) -> None:
    """R-Q2: without any key it needs, the module is not built and the reason names the key."""
    assert missing_keys(erp)
    with pytest.raises(ModuleOff, match=key):
        module.build(erp, None, _deps())  # type: ignore[arg-type]  # roles are not read


def test_sales_missing_a_key_turns_only_sales_off(tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    """R-Q2: the other enabled modules still start."""
    (tmp_path / "erp.yaml").write_text(yaml.safe_dump({"enabled": ["admin", "sales"]}), encoding="utf-8")
    with caplog.at_level(logging.ERROR):
        built = erp_registry(tmp_path, load_config(_EXAMPLE_CONFIG), AVAILABLE, deps=_deps())

    assert built is not None
    assert [m.name for m in built[0].modules] == ["admin"]
    assert "ERP module sales stays off" in caplog.text


@pytest.mark.parametrize(
    ("accounts", "chosen", "expected"),
    [
        ([_account("A", "PEN"), _account("B", "USD"), _account("C", "USD")], None, "B"),
        ([_account("A", "PEN"), _account("B", "USD")], "A", "A"),
        ([_account("A", "PEN", active=False), _account("B", "USD")], "A", "B"),
        ([_account("A", "PEN")], None, None),
    ],
)
def test_sales_usual_account_is_the_chosen_active_one_else_first_usd(
    accounts: list[dict[str, Any]], chosen: str | None, expected: str | None
) -> None:
    """§3 ``sales.default_account``: an inactive choice falls back to the first active USD account."""
    settings = SalesSettings.model_validate({**SECTION, "accounts": accounts, "default_account": chosen})

    account = settings.usual_account()
    assert (None if account is None else account.code) == expected


def test_sales_brings_the_igv_setting() -> None:
    """R-Q26, E-D268: the kernel declares the IGV rate while a module that works with it is on."""
    built = module.build(_erp(), None, _deps())  # type: ignore[arg-type]  # roles are not read
    settings = Registry.build([built], frozenset()).settings

    assert settings.section(IGV_KEY) is not None
    assert igv_pct(settings) == Decimal(18)
    with pytest.raises(ValidationError):
        settings.candidate((), IGV_KEY, "100")


def test_the_proforma_name_defaults_to_today_and_takes_only_number_and_version() -> None:
    """R-Q30: the file name pattern keeps today's name, and a bad pattern fails at load."""
    assert SalesSettings.model_validate({**SECTION}).proforma_name == "{number}_proforma_v{version}"
    ok = SalesSettings.model_validate({**SECTION, "proforma_name": "{number}-v{version}"})
    assert ok.proforma_name == "{number}-v{version}"
    for bad in (
        "{number}",
        "{version}_x",
        "{number}_{other}_{version}",
        "{number}{version}{",
        "{{number}}_{{version}}",
        "{number}/{version}",
        "{number}\n{version}",
        "{number!r}{version}",
        "{number}{version:>9}",
        "{number}{number}{version}",
    ):
        with pytest.raises(ValidationError):
            SalesSettings.model_validate({**SECTION, "proforma_name": bad})
