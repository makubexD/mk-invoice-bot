"""R-K41: the how-to cards name only commands and buttons that exist, and every guide is wired."""

import importlib
import re
from pathlib import Path
from typing import Any, cast

import pytest

from invoicebot.kernel import guides
from invoicebot.kernel.access import Roles
from invoicebot.kernel.config import ErpConfig
from invoicebot.kernel.menu import module_entries, with_receipt_entries
from invoicebot.kernel.registry import Registry
from invoicebot.kernel.texts import Catalog, LiveTexts
from invoicebot.kernel.texts_es import KERNEL
from invoicebot.kernel.wiring import ModuleDeps
from invoicebot.modules.admin import handler as admin_handler
from invoicebot.modules.catalog import ids as catalog_ids
from invoicebot.modules.expenses import handler as expenses_handler
from invoicebot.modules.exports import ids as exports_ids
from invoicebot.modules.purchases import ids as purchases_ids
from invoicebot.modules.receipts import api as receipts_api
from invoicebot.modules.sales import ids as sales_ids
from invoicebot.modules.sales.texts_es import SALES
from invoicebot.pipeline.commands import COMMANDS

#: The commands a card may name: capture's and each module's own.
_COMMANDS = {
    *COMMANDS,
    admin_handler.COMMAND,
    catalog_ids.COMMAND,
    purchases_ids.COMMAND,
    exports_ids.COMMAND,
    receipts_api.COMMAND,
    expenses_handler.COMMAND,
    sales_ids.COMMAND,
}
_COUNT = re.compile(r"\s*\(\{n\}\)$")


#: The modules each card describes: a quoted name must be a text of one of them.
_DESCRIBED = {
    "guia_admin": ("admin",),
    "guia_compras": ("purchases", "catalog"),
    "guia_embarques": ("exports",),
    "guia_recibos": ("receipts",),
    "guia_gastos": ("expenses",),
    "guia_ventas": ("sales",),
}


def _titles(guide: guides.Guide) -> set[str]:
    """Every text of the modules ``guide`` describes and of the kernel, a count left off."""
    catalogs = [KERNEL]
    for name in _DESCRIBED[guide.command]:
        texts = importlib.import_module(f"invoicebot.modules.{name}.texts_es")
        catalogs += [value for value in vars(texts).values() if isinstance(value, Catalog)]
    return {_COUNT.sub("", text) for catalog in catalogs for text in catalog.entries.values()}


@pytest.mark.parametrize("guide", guides.GUIDES, ids=lambda guide: guide.command)
def test_a_card_names_only_commands_that_exist(guide: guides.Guide) -> None:
    """R-K41: a documented command that disappears fails here."""
    card = KERNEL.entries[guide.card]

    named = set(re.findall(r"(?<![\w/])/(\w+)", card))

    assert named
    assert named <= _COMMANDS, named - _COMMANDS


@pytest.mark.parametrize("guide", guides.GUIDES, ids=lambda guide: guide.command)
def test_a_card_names_only_buttons_that_exist(guide: guides.Guide) -> None:
    """R-K41: a quoted name is a button title, a state word or a text that exists."""
    titles = _titles(guide)

    quoted = set(re.findall(r'"([^"]+)"', KERNEL.entries[guide.card]))

    assert quoted
    assert quoted <= titles, quoted - titles


def test_each_guide_has_a_card_a_menu_line_and_its_own_command() -> None:
    """R-K41: the ids are there and no two guides share a command."""
    for guide in guides.GUIDES:
        assert guide.card in KERNEL.entries
        assert guide.menu in KERNEL.entries
    assert len({guide.command for guide in guides.GUIDES}) == len(guides.GUIDES)


class _Context:
    def __init__(self) -> None:
        self.replies: list[str] = []

    async def reply(self, text_id: str) -> None:
        self.replies.append(text_id)


class _Message:
    def __init__(self, text: str, button_id: str | None = None) -> None:
        self.text = text
        self.button_id = button_id
        self.attachments: list[str] = []


@pytest.mark.parametrize(
    ("text", "button", "answered", "files"),
    [
        ("/guia_compras", None, True, []),
        ("/GUIA_COMPRAS@mi_bot", None, True, []),
        ("/compras", None, False, []),
        ("/guia_compras", "cp_x", False, []),
        ("/guia_compras", None, False, ["photo"]),
    ],
    ids=["command", "case_and_bot_name", "module_command", "button", "file_with_caption"],
)
async def test_the_wrapper_answers_only_its_command(
    text: str, button: str | None, answered: bool, files: list[str]
) -> None:
    """R-K41: the guide's command gets its card; anything else goes to the module's handler."""
    handled: list[str] = []

    async def handle(ctx: object, msg: object) -> None:
        handled.append("module")

    ctx = _Context()
    wrapped = guides.WithGuide(handle, guides.PURCHASES)

    message = _Message(text, button)
    message.attachments = files

    await wrapped(ctx, message)  # type: ignore[arg-type]  # a stand-in for the real context

    assert ctx.replies == ([guides.PURCHASES.card] if answered else [])
    assert handled == ([] if answered else ["module"])


async def _release(conn: object, invoice_id: int) -> None:
    """A stand-in for capture's release; the card never reaches it."""


async def test_the_receipts_module_answers_its_card_and_lists_it_in_the_menu(tmp_path: Path) -> None:
    """R-K41: /guia_recibos is a Menú line of Recibos and answers K-027 before any screen."""
    erp = ErpConfig(enabled=("expenses", "receipts"))
    deps = ModuleDeps(cast(Any, object()), "20000000001", data_dir=tmp_path, receipt_release=_release)

    module = receipts_api.build(erp, Roles("owner", frozenset()), deps)

    assert guides.RECEIPTS.command in {entry.name for entry in module.commands}
    ctx = _Context()
    await module.handle(cast(Any, ctx), cast(Any, _Message("/guia_recibos")))
    assert ctx.replies == ["K-027"]


async def test_a_receipt_users_menu_is_pinned_in_order(tmp_path: Path) -> None:
    """R-U8, R-K41: the real module's /reembolsos and guide, then capture's receipt commands in its order."""
    erp = ErpConfig(enabled=("expenses", "receipts"))
    deps = ModuleDeps(cast(Any, object()), "20000000001", data_dir=tmp_path, receipt_release=_release)
    registry = Registry.build([receipts_api.build(erp, Roles("owner", frozenset()), deps)], frozenset())
    areas = frozenset({"recibos"})

    entries = with_receipt_entries(registry, areas, module_entries(registry, areas))

    assert [name for name, _ in entries] == [
        "reembolsos",
        "guia_recibos",
        "estado",
        "cancelar",
        "reprocesar",
        "pendientes",
    ]


def test_the_sales_card_names_the_list_as_each_role_sees_it() -> None:
    """R-K41: the home titles the list VE-102 for a seller and VE-103 for an administrator."""
    titles = LiveTexts([SALES])
    assert all(f'"{titles[text_id]}"' in KERNEL.entries["K-029"] for text_id in ("VE-102", "VE-103"))
