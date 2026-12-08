"""What the sales chat tests share: the modules, their seams and the host settings."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from integration.catalog_chat import OWNER, CatalogChat, Channel
from integration.catalog_db import COMPANY_RUC, catalog_fake_sunat
from integration.expenses_fakes import FakeFolders, FakeMedia, FakeSheet
from invoicebot.kernel.wiring import ModuleDeps
from invoicebot.modules import AVAILABLE
from invoicebot.modules.sales import module

OPERATIONS = "root"
SALES_SECTION = {"proforma_templates": {"es": "example-template-es-id"}, "proforma_tab": "Cliente"}
FACTORIES = {name: AVAILABLE[name] for name in ("admin", "catalog")} | {module.NAME: module.build}


def sales_deps(folders: FakeFolders | None = None, sheet: FakeSheet | None = None) -> ModuleDeps:
    """The seams the modules of a sales chat need, all fakes."""
    return ModuleDeps(
        sunat=catalog_fake_sunat(),
        company_ruc=COMPANY_RUC,
        folders=folders or FakeFolders(OPERATIONS),
        sheets=sheet or FakeSheet(),
        media=FakeMedia(),
    )


def sales_chat(
    pool: Any, tmp_path: Path, channel: Channel, sender: str = OWNER, deps: ModuleDeps | None = None
) -> CatalogChat:
    """One person chatting with admin, the catalog and sales."""
    chat = CatalogChat(pool, tmp_path, channel, factories=FACTORIES, deps=deps or sales_deps(), sender=sender)
    chat.erp_modules = {"sales": SALES_SECTION}
    chat.erp_keys = {"operations_folder_id": "example-operations-folder-id", "mail": {"account": "ejemplo"}}
    return chat
