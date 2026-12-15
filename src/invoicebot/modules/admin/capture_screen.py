"""Ajustes, Captura: what the bot downloads of each invoice, one choice per flow (Q48).

The choice is one ``k_settings`` row per flow over the file's ``required_docs``. Capture reads it at
each fetch, so a change applies at once and nothing restarts. Only the owner changes it (R-A35).
"""

from invoicebot.channels.base import BUTTON_DESCRIPTION_MAX, BUTTONS_LABEL_MAX_CHARS, Button
from invoicebot.kernel.capture_docs import (
    CHOICES,
    CaptureFlow,
    choice_of,
    docs_key,
    dropped_by,
    stored_choice,
)
from invoicebot.kernel.module_control import ModuleControl
from invoicebot.kernel.registry import ModuleContext
from invoicebot.kernel.setting_store import (
    StoredSetting,
    delete_setting,
    lock_settings,
    save_setting,
    stored_settings,
)
from invoicebot.modules.admin import history
from invoicebot.modules.admin import settings_screens as screens
from invoicebot.modules.admin import texts_es as texts
from invoicebot.modules.admin.origin import origin

PREFIX = "ad_c_"
HOME = f"{PREFIX}home"
_FLOW = f"{PREFIX}flow_"
_SET = f"{PREFIX}set_"
_ORIGINAL = f"{PREFIX}orig_"
#: The words of each choice, on its button and on the card.
_CHOICE_TEXTS = {"pdf": texts.DOCS_PDF, "xml": texts.DOCS_XML, "both": texts.DOCS_BOTH}
#: The Ajustes list the "Volver" of the first screen goes back to.
_BACK_TO = screens.HOME


def _row(rows: list[StoredSetting], flow: CaptureFlow) -> StoredSetting | None:
    return next((row for row in rows if row.key == docs_key(flow.name)), None)


def _code(flow: CaptureFlow, saved: StoredSetting | None) -> str | None:
    """The choice in use: the saved one when it is a known code, else what the file's list reads as."""
    if saved is not None and saved.value in CHOICES:
        return str(saved.value)
    return choice_of(flow)


def _word(ctx: ModuleContext, code: str | None) -> str:
    return ctx.texts[texts.DOCS_UNSET if code is None else _CHOICE_TEXTS[code]]


def _kinds(kinds: frozenset[str]) -> str:
    return " y ".join(kind.upper() for kind in sorted(kinds))


def _flow_named(control: ModuleControl, name: str) -> CaptureFlow | None:
    return next((flow for flow in control.capture_flows() if flow.name == name), None)


async def _home(ctx: ModuleContext, control: ModuleControl) -> None:
    """List the flows that download documents, each with what it downloads now."""
    await ctx.set_focus(screens.VIEW_STEP, {})
    saved = await stored_settings(ctx.conn)
    rows = [
        Button(
            id=f"{_FLOW}{flow.name}",
            title=flow.label[:BUTTONS_LABEL_MAX_CHARS],
            description=_word(ctx, _code(flow, _row(saved, flow)))[:BUTTON_DESCRIPTION_MAX],
        )
        for flow in control.capture_flows()
    ]
    await ctx.reply("AD-871", buttons=(*rows, screens.back(ctx, _BACK_TO)))


async def _card(ctx: ModuleContext, flow: CaptureFlow) -> None:
    """Show one flow: what it downloads, whether that is the file's, and the choices left."""
    await ctx.set_focus(screens.VIEW_STEP, {})
    saved = _row(await stored_settings(ctx.conn), flow)
    code = _code(flow, saved)
    state = ctx.texts["AD-501"] if saved is None else await origin(ctx, saved.changed_by, saved.changed_at)
    notes = ""
    if code is None:
        notes += "\n" + ctx.texts[texts.DOCS_SERVER_ASKS].format(kinds=_kinds(frozenset(flow.file_docs)))
    else:
        for kind in sorted(dropped_by(flow, code)):
            notes += "\n" + ctx.texts[texts.DOCS_SINK_WARNING].format(kinds=_kinds(frozenset({kind})))
    offered = [
        Button(id=f"{_SET}{wanted}_{flow.name}", title=ctx.texts[_CHOICE_TEXTS[wanted]])
        for wanted in CHOICES
        if wanted != code
    ]
    if saved is not None:
        offered.append(Button(id=f"{_ORIGINAL}{flow.name}", title=ctx.texts["AD-111"]))
    await ctx.reply(
        "AD-872",
        buttons=(*offered, screens.back(ctx, HOME)),
        flow=flow.label,
        docs=_word(ctx, code),
        state=state,
        flow_notes=notes,
    )


async def _save(ctx: ModuleContext, flow: CaptureFlow, wanted: str) -> None:
    """Store the choice with its audit row; capture reads it at its next fetch."""
    await lock_settings(ctx.conn)
    before = await stored_choice(ctx.conn, flow.name)
    if before == wanted:  # done since the card was shown
        await _card(ctx, flow)
        return
    await save_setting(ctx.conn, StoredSetting(docs_key(flow.name), wanted, ctx.person, ctx.now))
    await history.record(
        ctx, "capture_docs_changed", docs_key(flow.name), {"before": before, "after": wanted}
    )
    await ctx.set_focus(screens.VIEW_STEP, {})
    await ctx.reply("AD-878", buttons=(screens.back(ctx, HOME),), flow=flow.label, docs=_word(ctx, wanted))


async def _restore(ctx: ModuleContext, flow: CaptureFlow) -> None:
    """Remove the saved choice, so the file's list applies again."""
    await lock_settings(ctx.conn)
    before = await stored_choice(ctx.conn, flow.name)
    if before is None:  # done since the card was shown
        await _card(ctx, flow)
        return
    await delete_setting(ctx.conn, docs_key(flow.name))
    await history.record(ctx, "capture_docs_removed", docs_key(flow.name), {"before": before})
    await ctx.set_focus(screens.VIEW_STEP, {})
    await ctx.reply("AD-653", buttons=(screens.back(ctx, HOME),), module=flow.label)


async def press(ctx: ModuleContext, button: str, control: ModuleControl) -> None:
    """Answer a Captura button; an old one shows the list. Only the owner changes a choice (R-A35)."""
    if button != HOME and not button.startswith(_FLOW) and ctx.role != "owner":
        await ctx.set_focus(screens.VIEW_STEP, {})
        await ctx.reply("AD-156", buttons=(screens.back(ctx, HOME),), setting=ctx.texts[texts.CAPTURE])
        return
    if button.startswith(_FLOW):
        flow = _flow_named(control, button.removeprefix(_FLOW))
    elif button.startswith(_SET):
        wanted, _, name = button.removeprefix(_SET).partition("_")
        flow = _flow_named(control, name)
        if flow is not None and wanted in CHOICES:
            await _save(ctx, flow, wanted)
            return
    elif button.startswith(_ORIGINAL):
        flow = _flow_named(control, button.removeprefix(_ORIGINAL))
        if flow is not None:
            await _restore(ctx, flow)
            return
    else:
        flow = None
    if flow is None:
        await _home(ctx, control)
    else:
        await _card(ctx, flow)
