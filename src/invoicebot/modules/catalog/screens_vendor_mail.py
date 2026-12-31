"""The admin lists, changes or removes the address a Gastos vendor's mailed invoices come from (E-D888).

A vendor has no card in the catalog (E-D048), so this is its own short path from the home: the vendors,
one of them with its address, then the address typed. The address is kept in the party's ``emails``; mail
from it registers that vendor's invoices by itself (R-I22), so every step is the admin's alone.
"""

from __future__ import annotations

from typing import Any, Final

from invoicebot.channels.base import BUTTONS_LABEL_MAX_CHARS, Button, InboundMessage
from invoicebot.modules.catalog import ids, parties, texts_es
from invoicebot.modules.catalog.back import REASK, ask_at, back_row
from invoicebot.modules.catalog.handler import CatalogContext, focus_state, screen, step
from invoicebot.modules.catalog.rights import require
from invoicebot.modules.catalog.screens_suppliers import email_of
from invoicebot.modules.catalog.vendor_mail import set_email
from invoicebot.modules.catalog.view import back, button, page_number, show

_ROWS: Final = 6
_STEP: Final = "vmail_set"
_NEEDS: Final = "edit_vendor_email"


async def _vendor(ctx: CatalogContext, raw: object) -> parties.Party | None:
    """The visible vendor ``raw`` names, or None for a bad, gone, hidden or other-kind record."""
    if isinstance(raw, str) and raw.isdecimal() and len(raw) <= 18:
        raw = int(raw)
    if not isinstance(raw, int):
        return None
    party = await parties.get_party(ctx.conn, raw)
    return party if party is not None and party.kind == "vendor" and party.hidden_at is None else None


@screen("vmails", _NEEDS)
async def _list(ctx: CatalogContext, _msg: InboundMessage, arg: str) -> None:
    """List the vendors a page at a time; the address each holds is on its own screen."""
    await ctx.close_focus()
    page = page_number(arg.partition("_")[2])
    found = await parties.list_parties(ctx.conn, "vendor", offset=page * _ROWS, limit=_ROWS + 1)
    rows = [
        button(ids.button_id("vmail", record=vendor.id), vendor.short_name[:BUTTONS_LABEL_MAX_CHARS])
        for vendor in found[:_ROWS]
    ]
    if len(found) > _ROWS:
        rows.append(button(ids.button_id("vmails", "page", page + 1), ctx.texts[texts_es.MORE]))
    rows.append(back(ctx, ids.HOME_BUTTON))
    await show(ctx, "CA-243" if rows[:-1] else "CA-249", rows)


@screen("vmail", _NEEDS)
async def _card(ctx: CatalogContext, _msg: InboundMessage, arg: str) -> None:
    """Show a vendor with its address and what can be done with it."""
    vendor = await _vendor(ctx, arg)
    if vendor is None:
        await _list(ctx, _msg, "")
        return
    await ctx.close_focus()
    back_to_list = back(ctx, ids.button_id("vmails"))
    if not vendor.ruc:
        await show(ctx, "CA-245", [back_to_list], short_name=vendor.short_name)
        return
    address = vendor.emails[0] if vendor.emails else texts_es.FORMATS["empty"]
    rows: list[Button] = [
        button(
            ids.button_id("vmailset", record=vendor.id), ctx.texts["CA-251" if vendor.emails else "CA-250"]
        )
    ]
    if vendor.emails:
        rows.append(button(ids.button_id("vmaildel", record=vendor.id), ctx.texts["CA-252"]))
    await show(
        ctx, "CA-244", [*rows, back_to_list], short_name=vendor.short_name, ruc=vendor.ruc, email=address
    )


async def _ask(ctx: CatalogContext, vendor: parties.Party, text_id: str, draft: dict[str, Any]) -> None:
    state = {**focus_state("vendor", record=vendor.id, draft=draft), "target": ["vmail", vendor.id]}
    await ask_at(ctx, _STEP, state)
    await show(ctx, text_id, [back_row(ctx)], record=vendor.short_name)


@screen("vmailset", _NEEDS)
async def _open_question(ctx: CatalogContext, msg: InboundMessage, arg: str) -> None:
    """Ask for the address to type; a vendor without a RUC is never asked (R-I22 matches by RUC)."""
    vendor = await _vendor(ctx, arg)
    if vendor is None or not vendor.ruc:
        await _card(ctx, msg, arg)
        return
    await _ask(ctx, vendor, "CA-246", {})


@step(_STEP, _NEEDS)
async def _typed(ctx: CatalogContext, msg: InboundMessage, text: str) -> None:
    """Take the typed address: exactly one valid address, kept in lower case and shown back."""
    focus = ctx.focus
    vendor = await _vendor(ctx, None if focus is None else focus.state.get("record"))
    if focus is None or vendor is None or not vendor.ruc:
        await _list(ctx, msg, "")
        return
    address = email_of(text.strip())
    if address is None:
        await _ask(ctx, vendor, "CA-123", dict(focus.state.get("draft") or {}))
        return
    try:
        await set_email(ctx.conn, ctx.areas, vendor.id, address, actor=ctx.person, now=ctx.now)
    except ValueError:  # the vendor was hidden or lost its RUC since the question was asked
        await _list(ctx, msg, "")
        return
    await ctx.close_focus()
    await show(ctx, "CA-247", short_name=vendor.short_name, email=address.lower())
    await _card(ctx, msg, str(vendor.id))


@screen("vmaildel", _NEEDS)
async def _remove(ctx: CatalogContext, msg: InboundMessage, arg: str) -> None:
    """Take the address off the vendor; its mail registers nothing from then on."""
    vendor = await _vendor(ctx, arg)
    if vendor is None:
        await _list(ctx, msg, "")
        return
    if vendor.emails:
        try:
            await set_email(ctx.conn, ctx.areas, vendor.id, None, actor=ctx.person, now=ctx.now)
        except ValueError:
            await _list(ctx, msg, "")
            return
        await show(ctx, "CA-248", short_name=vendor.short_name)
    await _card(ctx, msg, arg)


async def _reask(ctx: CatalogContext, msg: InboundMessage, state: dict[str, Any]) -> None:
    """Ask the address again for "Volver" (R-K46)."""
    require(ctx.areas, _NEEDS)
    vendor = await _vendor(ctx, state.get("record"))
    if vendor is None or not vendor.ruc:
        await _list(ctx, msg, "")
        return
    draft = state.get("draft")
    await _ask(ctx, vendor, "CA-246", dict(draft) if isinstance(draft, dict) else {})


REASK[_STEP] = _reask
