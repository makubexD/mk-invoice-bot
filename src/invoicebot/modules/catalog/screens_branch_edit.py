"""Editing and removing one of a supplier's branches (R-C9).

Editing runs the add flow again; the draft starts with the branch's id, services and anexo.
"""

from __future__ import annotations

from typing import Final

from invoicebot.channels.base import InboundMessage
from invoicebot.modules.catalog import parties, row_edit
from invoicebot.modules.catalog.choices import stamped
from invoicebot.modules.catalog.handler import CatalogContext, screen, step
from invoicebot.modules.catalog.screens_contacts import ask, branch_line, show_branches
from invoicebot.modules.catalog.screens_suppliers import branch_title

_BRANCHES: Final[row_edit.RowKind[parties.Branch]] = row_edit.RowKind(
    sublist="branches",
    pick_list="brlist",
    one="brone",
    edit="bredit",
    remove="brdel",
    confirmed="bryes",
    confirm_step="br_confirm",
    pick_text="CA-215",
    confirm_text="CA-216",
    removed_text="CA-217",
    rows=parties.branches,
    title=branch_title,
    line=branch_line,
    hide=parties.hide_branch,
    show_sublist=show_branches,
)


@screen(_BRANCHES.pick_list, "view_suppliers")
async def _pick(ctx: CatalogContext, msg: InboundMessage, arg: str) -> None:
    await row_edit.pick(ctx, msg, _BRANCHES, arg)


@screen(_BRANCHES.one, "view_suppliers")
async def _one(ctx: CatalogContext, msg: InboundMessage, arg: str) -> None:
    await row_edit.show_one(ctx, msg, _BRANCHES, arg)


@screen(_BRANCHES.edit, "edit_supplier")
async def _edit(ctx: CatalogContext, msg: InboundMessage, arg: str) -> None:
    pressed = await row_edit.pressed_row(ctx, msg, _BRANCHES, arg)
    if pressed is not None:
        party, branch = pressed
        draft = stamped(
            {
                "branch_id": branch.id,
                "services": list(branch.services),
                "anexo": branch.anexo_code,
                "current": branch.address,
            }
        )
        await ask(ctx, "br_name", "CA-138", party, draft)


@screen(_BRANCHES.remove, "hide")
async def _ask_to_remove(ctx: CatalogContext, msg: InboundMessage, arg: str) -> None:
    await row_edit.ask_to_remove(ctx, msg, _BRANCHES, arg)


@screen(_BRANCHES.confirmed, "hide")
async def _remove(ctx: CatalogContext, msg: InboundMessage, arg: str) -> None:
    await row_edit.remove(ctx, msg, _BRANCHES, arg)


@step(_BRANCHES.confirm_step, "hide")
async def _typed_on_confirm(ctx: CatalogContext, msg: InboundMessage, _text: str) -> None:
    await row_edit.typed_on_confirm(ctx, msg, _BRANCHES)
