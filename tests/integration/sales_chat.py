"""What the sales chat tests share: the modules, their seams and the host settings."""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from integration.catalog_chat import OWNER, CatalogChat, Channel
from integration.catalog_db import COMPANY_RUC, catalog_fake_sunat
from integration.expenses_fakes import FakeFolders, FakeMedia, FakeSheet
from integration.mail_rig import FakeMail
from invoicebot.kernel.config import ErpConfig
from invoicebot.kernel.wiring import ModuleDeps
from invoicebot.modules import AVAILABLE
from invoicebot.modules.catalog import api as catalog_api
from invoicebot.modules.catalog import parties
from invoicebot.modules.sales import module
from invoicebot.store.db import Pool

OPERATIONS = "root"
SALES_SECTION = {"proforma_templates": {"es": "example-template-es-id"}, "proforma_tab": "Cliente"}
FACTORIES = {name: AVAILABLE[name] for name in ("admin", "catalog")} | {module.NAME: module.build}


def sales_deps(
    folders: FakeFolders | None = None, sheet: FakeSheet | None = None, mail: FakeMail | None = None
) -> ModuleDeps:
    """The seams the modules of a sales chat need, all fakes."""
    return ModuleDeps(
        sunat=catalog_fake_sunat(),
        company_ruc=COMPANY_RUC,
        folders=folders or FakeFolders(OPERATIONS),
        sheets=sheet or FakeSheet(),
        media=FakeMedia(),
        company_mail=mail or FakeMail(),
    )


def with_data_dir(deps: ModuleDeps, tmp_path: Path) -> ModuleDeps:
    """The deps with a folder of the test's own for what is staged, unless it names one."""
    return deps if deps.data_dir is not None else replace(deps, data_dir=tmp_path / "data")


def sales_chat(
    pool: Any, tmp_path: Path, channel: Channel, sender: str = OWNER, deps: ModuleDeps | None = None
) -> CatalogChat:
    """One person chatting with admin, the catalog and sales."""
    deps = with_data_dir(deps or sales_deps(), tmp_path)
    chat = CatalogChat(pool, tmp_path, channel, factories=FACTORIES, deps=deps, sender=sender)
    chat.erp_modules = {"sales": SALES_SECTION}
    chat.erp_keys = {
        "operations_folder_id": "example-operations-folder-id",
        "mail": {"account": "ejemplo", "send_enabled": True},
    }
    return chat


async def add_category(pool: Pool, name: str = "Bebidas") -> int:
    """A catalog category a new product can take."""
    async with pool.connection() as conn:
        group = (await parties.groups(conn))[0]
        return (await parties.add_category(conn, group.id, name, actor=OWNER, now=datetime.now(UTC))).id


async def add_product(pool: Pool, name: str, category_id: int, factor: int = 1) -> int:
    """A product the matcher knows by ``name``, sold by the box."""
    matching = catalog_api.load_matching(ErpConfig.model_construct(modules={}))
    request = catalog_api.ProductRequest(name, category_id, "caja", "caja", factor, "typed", None)
    async with pool.connection() as conn:
        product, _ = await catalog_api.create_product(
            conn, frozenset({"admin"}), request, matching=matching, actor=OWNER, now=datetime.now(UTC)
        )
    return product.id
