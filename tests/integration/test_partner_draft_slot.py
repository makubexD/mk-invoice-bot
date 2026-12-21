"""The slots partner and sales use to hand each other their callables (R-PD13)."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from integration.catalog_db import COMPANY_RUC, catalog_fake_sunat
from integration.expenses_fakes import FakeFolders, FakeMedia, FakeSheet
from integration.mail_rig import FakeMail
from invoicebot.config.loader import load_config
from invoicebot.kernel.wiring import ModuleDeps, erp_registry
from invoicebot.modules import AVAILABLE

_EXAMPLE_CONFIG = Path(__file__).resolve().parents[2] / "config" / "example.yaml"
_OPERATIONS = "example-operations-folder-id"
_SALES = {"proforma_templates": {"es": "example-template-es-id"}, "proforma_tab": "Cliente"}


def _deps(tmp_path: Path) -> ModuleDeps:
    """Every seam sales needs, all fakes."""
    return ModuleDeps(
        sunat=catalog_fake_sunat(),
        company_ruc=COMPANY_RUC,
        folders=FakeFolders(_OPERATIONS),
        sheets=FakeSheet(),
        media=FakeMedia(),
        data_dir=tmp_path / "data",
        company_mail=FakeMail(),
    )


def _build(tmp_path: Path, document: dict[str, Any]) -> tuple[ModuleDeps, bool]:
    """Build the modules of ``document`` and return the deps and whether they were accepted."""
    (tmp_path / "erp.yaml").write_text(json.dumps(document), encoding="utf-8")
    deps = _deps(tmp_path)
    built = erp_registry(tmp_path, load_config(_EXAMPLE_CONFIG), AVAILABLE, deps=deps)
    return deps, built is not None


def test_building_with_sales_on_fills_the_draft_slot(tmp_path: Path) -> None:
    """R-PD13: with sales built, partner finds the approved-draft writer in its slot."""
    document = {
        "enabled": ["sales"],
        "mail": {"account": "ejemplo"},
        "operations_folder_id": _OPERATIONS,
        "modules": {"sales": _SALES},
    }

    deps, built = _build(tmp_path, document)

    assert built
    assert callable(deps.partner_draft.held)


def test_building_with_sales_off_leaves_the_draft_slot_none(tmp_path: Path) -> None:
    """R-PD13: with sales off, the approved-draft slot stays empty."""
    deps, built = _build(tmp_path, {"enabled": ["admin"]})

    assert built
    assert deps.partner_draft.held is None


def test_the_partner_mail_slot_is_empty_by_default(tmp_path: Path) -> None:
    """R-PD13: only partner fills the incoming-mail slot, so sales leaves it empty."""
    deps = _deps(tmp_path)

    assert deps.partner_mail.held is None
