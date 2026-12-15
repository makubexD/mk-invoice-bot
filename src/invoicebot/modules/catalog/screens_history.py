"""A record's "Historial" and "Restaurar versión": look back and put a record as it was (R-C27)."""

from __future__ import annotations

from typing import Final
from zoneinfo import ZoneInfo

from psycopg.errors import UniqueViolation

from invoicebot.channels.base import Button, InboundMessage
from invoicebot.modules.catalog import history, ids, restore, texts_es
from invoicebot.modules.catalog.handler import CatalogContext, focus_state, screen
from invoicebot.modules.catalog.rights import allowed
from invoicebot.modules.catalog.view import back, button, clip, page_number, show

#: With "Más" and "Volver" a page of the home's recent changes fills the list's 10 rows.
_RECENT_ROWS: Final = 8
#: With "Volver" the versions of one record fill the list's 10 rows.
_HISTORY_ROWS: Final = 9
_CONFIRM_STEP: Final = "restore_confirm"
_STAMP: Final = "%d/%m %H:%M"
#: The word of the actions that are not an edit of the record; anything else reads as an edit.
_ACTION_WORDS: Final = {
    **{f"{kind}_added": "created" for kind in ("supplier", "vendor", "customer", "product", "category")},
    "product_merged": "merged",
    "product_unmerged": "unmerged",
    "hidden": "hidden",
    "shown": "shown",
    "restored": "restored",
    "baseline": "baseline",
}


def history_row(ctx: CatalogContext, kind: str, record_id: int) -> Button | None:
    """Return a card's "Historial" row, or None for a person who may not restore (R-C27)."""
    if not allowed(ctx.areas, "restore"):
        return None
    return button(ids.button_id("history", kind, record_id), ctx.texts[texts_es.HISTORY])


def home_row(ctx: CatalogContext) -> Button | None:
    """Return the home's "Historial" row, or None for a person who may not restore."""
    if not allowed(ctx.areas, "restore"):
        return None
    return button(ids.button_id("recent"), ctx.texts[texts_es.HISTORY])


def _word(ctx: CatalogContext, action: str) -> str:
    """Return what a change was, in one word."""
    return ctx.texts[texts_es.CHANGE_WORDS[_ACTION_WORDS.get(action, "edited")]]


def _when(ctx: CatalogContext, version: history.Version) -> str:
    return version.at.astimezone(ZoneInfo(ctx.timezone)).strftime(_STAMP)


def _name(version: history.Version) -> str:
    """Return the record's name as the version had it."""
    name = version.after.get("short_name") or version.after.get("name")
    return clip(str(name))


@screen("history", "restore")
async def _history(ctx: CatalogContext, msg: InboundMessage, arg: str) -> None:
    kind, _, record = arg.partition("_")
    if not record.isdecimal():
        await ctx.open(ids.HOME, msg)
        return
    # A payee's history is for those who may see payees (R-C18), as ``_found`` checks for one version.
    if kind == "vendor" and not allowed(ctx.areas, "view_payees"):
        await ctx.open(ids.HOME, msg)
        return
    versions = await history.latest(ctx.conn, kind, int(record), _HISTORY_ROWS)
    if not versions:
        await show(ctx, "CA-560", [back(ctx, ids.HOME_BUTTON)])
        return
    rows = [
        button(
            ids.button_id("version", record=version.id), f"{_when(ctx, version)} {_word(ctx, version.action)}"
        )
        for version in versions
    ]
    await show(
        ctx, "CA-556", [*rows, back(ctx, ids.HOME_BUTTON)], record=_name(versions[0]), name=_name(versions[0])
    )


@screen("recent", "restore")
async def _recent(ctx: CatalogContext, _msg: InboundMessage, arg: str) -> None:
    page = page_number(arg)
    found = await history.recent(
        ctx.conn, _RECENT_ROWS + 1, page * _RECENT_ROWS, payees=allowed(ctx.areas, "view_payees")
    )
    if not found:
        await show(ctx, "CA-560", [back(ctx, ids.HOME_BUTTON)])
        return
    rows = [
        button(ids.button_id("version", record=version.id), f"{_word(ctx, version.action)} {_name(version)}")
        for version in found[:_RECENT_ROWS]
    ]
    if len(found) > _RECENT_ROWS:
        rows.append(button(ids.button_id("recent", record=page + 1), ctx.texts[texts_es.MORE]))
    await show(ctx, "CA-562", [*rows, back(ctx, ids.HOME_BUTTON)])


@screen("version", "restore")
async def _version(ctx: CatalogContext, msg: InboundMessage, arg: str) -> None:
    version = await _found(ctx, msg, arg)
    if version is None:
        return
    rows = [
        button(ids.button_id("restore", record=version.id), ctx.texts[texts_es.RESTORE]),
        back(ctx, ids.button_id("history", version.kind, version.record_id)),
    ]
    await show(
        ctx,
        "CA-557",
        rows,
        record=_name(version),
        name=_name(version),
        when=_when(ctx, version),
        who=clip(version.actor),
        what=_word(ctx, version.action),
        count=len(history.changed_fields(version)),
    )


@screen("restore", "restore")
async def _confirm(ctx: CatalogContext, msg: InboundMessage, arg: str) -> None:
    version = await _found(ctx, msg, arg)
    if version is None:
        return
    await ctx.set_focus(_CONFIRM_STEP, focus_state(_CONFIRM_STEP, record=version.id))
    rows = [
        button(ids.button_id("restoreok", record=version.id), ctx.texts[texts_es.RESTORE_YES]),
        back(ctx, ids.button_id("version", record=version.id)),
    ]
    await show(ctx, "CA-558", rows, record=_name(version), name=_name(version), when=_when(ctx, version))


@screen("restoreok", "restore")
async def _restore(ctx: CatalogContext, msg: InboundMessage, arg: str) -> None:
    version = await _found(ctx, msg, arg)
    if version is None:
        return
    # A "Sí" of an earlier question asks again, and writes nothing.
    if ctx.focus is None or ctx.focus.step != _CONFIRM_STEP or ctx.focus.state.get("record") != version.id:
        await _confirm(ctx, msg, arg)
        return
    try:
        # A savepoint, so a refused restore leaves nothing it half wrote.
        async with ctx.conn.transaction():
            await restore.restore_version(
                ctx.conn, version, actor=ctx.person, now=ctx.now, with_bank=allowed(ctx.areas, "edit_bank")
            )
    except UniqueViolation:
        await show(ctx, "CA-561", [back(ctx, ids.button_id("version", record=version.id))])
        return
    except LookupError:
        await ctx.open(ids.HOME, msg)
        return
    # The question is answered: a second "Sí" asks again and does not write the version a second time.
    await ctx.set_focus(ids.HOME, focus_state(ids.HOME))
    rows = [button(ids.button_id("history", version.kind, version.record_id), ctx.texts[texts_es.HISTORY])]
    await show(
        ctx,
        "CA-559",
        [*rows, back(ctx, ids.HOME_BUTTON)],
        record=_name(version),
        name=_name(version),
        when=_when(ctx, version),
    )


async def _found(ctx: CatalogContext, msg: InboundMessage, arg: str) -> history.Version | None:
    """Return the version a pressed id names, or open the home when there is none."""
    version = await history.get(ctx.conn, int(arg)) if arg.isdecimal() else None
    # A payee's history is for those who may see payees (R-C18).
    if version is not None and version.kind == "vendor" and not allowed(ctx.areas, "view_payees"):
        version = None
    if version is None:
        await ctx.open(ids.HOME, msg)
    return version
