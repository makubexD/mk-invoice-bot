"""The admin lists or removes the addresses a Gastos vendor's mailed invoices come from (E-D888, E-D890).

A vendor has no card in the catalog (E-D048), so this is its own short path from the home: the vendors,
one of them with its addresses, then an address typed to add, or one picked to remove. The addresses are
kept in the party's ``emails``; mail from any of them registers that vendor's invoices by itself (R-I22),
so every step is the admin's alone.
"""

from __future__ import annotations

import hashlib
from typing import Any, Final

from invoicebot.channels.base import BUTTONS_LABEL_MAX_CHARS, Button, InboundMessage
from invoicebot.modules.catalog import ids, parties, texts_es
from invoicebot.modules.catalog.back import REASK, ask_at, back_row
from invoicebot.modules.catalog.handler import CatalogContext, focus_state, screen, step
from invoicebot.modules.catalog.rights import require
from invoicebot.modules.catalog.screens_suppliers import email_of
from invoicebot.modules.catalog.vendor_mail import MAX_ADDRESSES, TooManyAddresses, add_email, remove_email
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
    if not vendor.ruc and not vendor.emails:
        await show(ctx, "CA-245", [back_to_list], short_name=vendor.short_name)
        return
    address = ", ".join(vendor.emails) if vendor.emails else texts_es.FORMATS["empty"]
    rows: list[Button] = []
    if vendor.ruc:  # an address on a vendor with no RUC is only ever listed by a receipt from abroad (E-D894)
        rows.append(
            button(
                ids.button_id("vmailset", record=vendor.id),
                ctx.texts["CA-251" if vendor.emails else "CA-250"],
            )
        )
    if vendor.emails:
        # One address: its own tag, so a stale button never removes another. Several: ask which.
        only = _tag(vendor.emails[0]) if len(vendor.emails) == 1 else None
        action = None if only is None else f"x{only}"
        rows.append(button(ids.button_id("vmaildel", action, vendor.id), ctx.texts["CA-252"]))
    if not vendor.ruc:
        await show(ctx, "CA-257", [*rows, back_to_list], short_name=vendor.short_name, email=address)
        return
    await show(
        ctx, "CA-244", [*rows, back_to_list], short_name=vendor.short_name, ruc=vendor.ruc, email=address
    )


async def _ask(ctx: CatalogContext, vendor: parties.Party, text_id: str, draft: dict[str, Any]) -> None:
    state = {**focus_state("vendor", record=vendor.id, draft=draft), "target": ["vmail", vendor.id]}
    await ask_at(ctx, _STEP, state)
    await show(ctx, text_id, [back_row(ctx)], record=vendor.short_name)


@screen("vmailset", _NEEDS)
async def _open_question(ctx: CatalogContext, msg: InboundMessage, arg: str) -> None:
    """Ask for the address to add; a vendor without a RUC is never asked (R-I22 matches by RUC)."""
    vendor = await _vendor(ctx, arg)
    if vendor is None or not vendor.ruc:
        await _card(ctx, msg, arg)
        return
    if len(vendor.emails) >= MAX_ADDRESSES:
        await show(ctx, "CA-254", short_name=vendor.short_name, limit=MAX_ADDRESSES)
        await _card(ctx, msg, arg)
        return
    await _ask(ctx, vendor, "CA-246", {})


@step(_STEP, _NEEDS)
async def _typed(ctx: CatalogContext, msg: InboundMessage, text: str) -> None:
    """Take the typed address: exactly one valid address, added in lower case and shown back."""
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
        added = await add_email(ctx.conn, ctx.areas, vendor.id, address, actor=ctx.person, now=ctx.now)
    except TooManyAddresses:
        await ctx.close_focus()
        await show(ctx, "CA-254", short_name=vendor.short_name, limit=MAX_ADDRESSES)
        await _card(ctx, msg, str(vendor.id))
        return
    except ValueError:  # the vendor was hidden or lost its RUC since the question was asked
        await _list(ctx, msg, "")
        return
    await ctx.close_focus()
    await show(ctx, "CA-247" if added else "CA-255", short_name=vendor.short_name, email=address.lower())
    await _card(ctx, msg, str(vendor.id))


def _tag(address: str) -> str:
    """A short lower-case word naming ``address`` in a button id, which cannot hold the address itself."""
    return hashlib.sha256(address.lower().encode()).hexdigest()[:10]


@screen("vmaildel", _NEEDS)
async def _remove(ctx: CatalogContext, msg: InboundMessage, arg: str) -> None:
    """Take an address off the vendor; with several, ask which first. Its mail registers nothing after."""
    tag, _, raw = arg.rpartition("_")
    vendor = await _vendor(ctx, raw)
    if vendor is None:
        await _list(ctx, msg, "")
        return
    if not tag:
        shown = vendor.emails[:MAX_ADDRESSES]  # a seed load may list more; the rest follow once these go
        rows = [
            button(ids.button_id("vmaildel", f"x{_tag(address)}", vendor.id), f"Quitar {n}")
            for n, address in enumerate(shown, 1)
        ]
        numbered = "\n".join(f"{n}. {address}" for n, address in enumerate(shown, 1))
        await show(
            ctx,
            "CA-256",
            [*rows, back(ctx, ids.button_id("vmail", record=vendor.id))],
            short_name=vendor.short_name,
            email=numbered,
        )
        return
    chosen = next((a for a in vendor.emails if tag == f"x{_tag(a)}"), None)
    if chosen is not None:
        try:
            removed = await remove_email(
                ctx.conn, ctx.areas, vendor.id, chosen, actor=ctx.person, now=ctx.now
            )
        except ValueError:
            await _list(ctx, msg, "")
            return
        if removed:
            await show(ctx, "CA-248", short_name=vendor.short_name, email=chosen)
    await _card(ctx, msg, raw)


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
