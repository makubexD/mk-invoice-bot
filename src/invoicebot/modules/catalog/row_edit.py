"""Picking one of a supplier's rows, a contact or a branch, and removing it (R-C9).

Every id names the supplier and the row, so an older button still means the same row; only the
confirmation on screen removes it. Each kind's own module registers the screens.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Final, Protocol

from psycopg import AsyncConnection

from invoicebot.channels.base import InboundMessage
from invoicebot.modules.catalog import ids, parties, texts_es
from invoicebot.modules.catalog.handler import CatalogContext, focus_state
from invoicebot.modules.catalog.rights import allowed
from invoicebot.modules.catalog.screens_contacts import pressed_supplier
from invoicebot.modules.catalog.screens_suppliers import supplier_of
from invoicebot.modules.catalog.view import back, button, show

#: With "Más" and "Volver" a page of rows fills the list's 10 rows (R-C22).
_PAGE_ROWS: Final = 8


class Row(Protocol):
    """A contact or a branch: what the shared screens read of one."""

    @property
    def id(self) -> int:
        """The row's own id, the second half of its buttons."""
        ...

    @property
    def name(self) -> str:
        """What the question and the farewell call it."""
        ...


class Hide(Protocol):
    """Remove one of a party's visible rows, with its audit row."""

    async def __call__(
        self, conn: AsyncConnection[Any], party_id: int, row_id: int, /, *, actor: str, now: datetime
    ) -> None:
        """Raise LookupError when the party has no such visible row."""
        ...


@dataclass(frozen=True)
class RowKind[R: Row]:
    """What contacts and branches differ in. ``sublist``, ``one`` and the rest are screen names."""

    sublist: str
    pick_list: str
    one: str
    edit: str
    remove: str
    confirmed: str
    confirm_step: str
    pick_text: str
    confirm_text: str
    removed_text: str
    rows: Callable[[AsyncConnection[Any], int], Awaitable[Sequence[R]]]
    title: Callable[[Mapping[str, str], R], str]
    line: Callable[[Mapping[str, str], R], str]
    hide: Hide
    show_sublist: Callable[[CatalogContext, parties.Party], Awaitable[None]]


async def pressed_row[R: Row](
    ctx: CatalogContext, msg: InboundMessage, kind: RowKind[R], arg: str
) -> tuple[parties.Party, R] | None:
    """Return the supplier and row of ``<party>_<row>``; else show what is left and return None."""
    party_id, _, number = arg.partition("_")
    party = await pressed_supplier(ctx, msg, party_id)
    if party is None:
        return None
    row = next((row for row in await kind.rows(ctx.conn, party.id) if str(row.id) == number), None)
    if row is None:
        # Removed since the button was sent.
        await kind.show_sublist(ctx, party)
        return None
    return party, row


async def pick[R: Row](ctx: CatalogContext, msg: InboundMessage, kind: RowKind[R], arg: str) -> None:
    """Show a page of rows to choose from: ``<party>``, or ``p<page>_<party>``."""
    first, _, party_id = arg.rpartition("_")
    party = await pressed_supplier(ctx, msg, party_id)
    if party is None:
        return
    found = await kind.rows(ctx.conn, party.id)
    if not found:
        await kind.show_sublist(ctx, party)
        return
    page = int(first[1:]) if first[1:].isdecimal() else 0
    if page * _PAGE_ROWS >= len(found):
        page = 0
    rows = [
        button(ids.button_id(kind.one, str(party.id), row.id), kind.title(ctx.texts, row))
        for row in found[page * _PAGE_ROWS : (page + 1) * _PAGE_ROWS]
    ]
    if len(found) > _PAGE_ROWS:
        # "Más" goes round, back to the first page after the last.
        rows.append(button(ids.button_id(kind.pick_list, f"p{page + 1}", party.id), ctx.texts[texts_es.MORE]))
    rows.append(back(ctx, ids.button_id(kind.sublist, record=party.id)))
    # Typing here goes back to the card, as on the sub-list.
    await ctx.set_focus("sup_card", focus_state("supplier", record=party.id))
    await show(ctx, kind.pick_text, rows, record=party.short_name)


async def show_one[R: Row](ctx: CatalogContext, msg: InboundMessage, kind: RowKind[R], arg: str) -> None:
    """Show one row with what the caller may do with it."""
    pressed = await pressed_row(ctx, msg, kind, arg)
    if pressed is None:
        return
    party, row = pressed
    rows = []
    if allowed(ctx.areas, "edit_supplier"):
        rows.append(button(ids.button_id(kind.edit, str(party.id), row.id), ctx.texts[texts_es.CARD_EDIT]))
    if allowed(ctx.areas, "hide"):
        rows.append(button(ids.button_id(kind.remove, str(party.id), row.id), ctx.texts[texts_es.REMOVE]))
    rows.append(back(ctx, ids.button_id(kind.pick_list, record=party.id)))
    await ctx.set_focus("sup_card", focus_state("supplier", record=party.id))
    await show(ctx, "CA-212", rows, record=party.short_name, line=kind.line(ctx.texts, row))


async def ask_to_remove[R: Row](ctx: CatalogContext, msg: InboundMessage, kind: RowKind[R], arg: str) -> None:
    """Ask before removing a row."""
    pressed = await pressed_row(ctx, msg, kind, arg)
    if pressed is not None:
        await _confirm(ctx, kind, *pressed)


async def _confirm[R: Row](ctx: CatalogContext, kind: RowKind[R], party: parties.Party, row: R) -> None:
    state = focus_state("supplier", record=party.id, draft={"row_id": row.id})
    await ctx.set_focus(kind.confirm_step, state)
    rows = [
        button(ids.button_id(kind.confirmed, str(party.id), row.id), ctx.texts[texts_es.REMOVE]),
        button(ids.button_id(kind.sublist, record=party.id), ctx.texts[texts_es.CANCEL]),
    ]
    await show(ctx, kind.confirm_text, rows, record=party.short_name, name=row.name)


async def remove[R: Row](ctx: CatalogContext, msg: InboundMessage, kind: RowKind[R], arg: str) -> None:
    """Remove the row the question on screen is about; any other "Quitar" asks again."""
    pressed = await pressed_row(ctx, msg, kind, arg)
    if pressed is None:
        return
    party, row = pressed
    focus = ctx.focus
    asked = None if focus is None or focus.step != kind.confirm_step else focus.state
    if asked is None or (asked["record"], asked["draft"]["row_id"]) != (party.id, row.id):
        await _confirm(ctx, kind, party, row)
        return
    try:
        await kind.hide(ctx.conn, party.id, row.id, actor=ctx.person, now=ctx.now)
    except LookupError:
        # Removed from another chat at the same moment.
        await kind.show_sublist(ctx, party)
        return
    await show(ctx, kind.removed_text, record=party.short_name, name=row.name)
    await kind.show_sublist(ctx, party)


async def typed_on_confirm[R: Row](ctx: CatalogContext, msg: InboundMessage, kind: RowKind[R]) -> None:
    """Ask again when something is typed instead of pressing."""
    focus = ctx.focus
    if focus is None:
        return
    party = await supplier_of(ctx, focus.state["record"])
    if party is None:
        await ctx.open("suppliers", msg)
        return
    await ask_to_remove(ctx, msg, kind, f"{party.id}_{focus.state['draft']['row_id']}")
