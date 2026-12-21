"""The slots partner and sales use to hand each other their callables (R-PD13)."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from integration.catalog_db import COMPANY_RUC, catalog_fake_sunat
from integration.expenses_fakes import FakeFolders, FakeMedia, FakeSheet
from integration.mail_rig import FakeMail
from invoicebot.config.loader import load_config
from invoicebot.kernel.registry import Registry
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


def _build(tmp_path: Path, document: dict[str, Any]) -> tuple[ModuleDeps, Registry | None]:
    """Build the modules of ``document`` and return the deps and their registry, or None."""
    (tmp_path / "erp.yaml").write_text(json.dumps(document), encoding="utf-8")
    deps = _deps(tmp_path)
    built = erp_registry(tmp_path, load_config(_EXAMPLE_CONFIG), AVAILABLE, deps=deps)
    return deps, None if built is None else built[0]


def _sales_document(*enabled: str) -> dict[str, Any]:
    """An ``erp.yaml`` that builds the given modules with everything sales needs."""
    return {
        "enabled": list(enabled),
        "mail": {"account": "ejemplo"},
        "operations_folder_id": _OPERATIONS,
        "modules": {"sales": _SALES},
    }


def test_building_with_sales_on_fills_the_draft_slot(tmp_path: Path) -> None:
    """R-PD13: with sales built, partner finds the approved-draft writer in its slot."""
    deps, registry = _build(tmp_path, _sales_document("sales"))

    assert registry is not None
    assert callable(deps.partner_draft.held)


def test_building_with_sales_off_leaves_the_draft_slot_none(tmp_path: Path) -> None:
    """R-PD13: with sales off, the approved-draft slot stays empty."""
    deps, registry = _build(tmp_path, {"enabled": ["admin"]})

    assert registry is not None
    assert deps.partner_draft.held is None


def test_admin_handler_built_by_the_module_build_holds_the_draft_slot(tmp_path: Path) -> None:
    """R-PD10: the admin handler built through the real build holds the same slot object as ModuleDeps."""
    deps, registry = _build(tmp_path, {"enabled": ["admin"]})

    assert registry is not None
    handler = registry.by_name("admin").handle._handle
    assert handler._draft_writer is deps.partner_draft
    assert deps.partner_draft.held is None


def test_admin_built_before_sales_sees_the_draft_slot_filled(tmp_path: Path) -> None:
    """R-PD10: admin built before sales keeps the slot, so reading it after the build finds the writer."""
    deps, registry = _build(tmp_path, _sales_document("admin", "sales"))

    assert registry is not None
    handler = registry.by_name("admin").handle._handle
    assert handler._draft_writer is deps.partner_draft
    assert callable(handler._draft_writer.held)


def test_the_partner_mail_slot_is_empty_by_default(tmp_path: Path) -> None:
    """R-PD13: only partner fills the incoming-mail slot, so sales leaves it empty."""
    deps = _deps(tmp_path)

    assert deps.partner_mail.held is None
