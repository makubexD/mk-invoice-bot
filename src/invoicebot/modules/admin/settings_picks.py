"""Admin → Ajustes, a set of picks: one press adds or removes one (R-W5, E-D461).

The button says which of the two it does, so a repeated or old press changes nothing more. The set
is read again under the settings' lock before it is written.
"""

from invoicebot.kernel.live_settings import PicksKind
from invoicebot.kernel.registry import ModuleContext
from invoicebot.kernel.setting_store import StoredSetting, lock_settings, stored_settings
from invoicebot.modules.admin import settings_screens as screens
from invoicebot.modules.admin import settings_step as step

_ADD = "pin"
_REMOVE = "pout"
_PAGE_ROWS = 8


async def press(ctx: ModuleContext, verb: str, key: str) -> bool:
    """Answer an add or remove button; False when ``verb`` is neither or ``key`` is no set of picks."""
    adding = verb.startswith(_ADD)
    picked = verb.removeprefix(_ADD if adding else _REMOVE)
    pair = screens.found(ctx, key)
    if pair is None or not isinstance(pair[1].kind, PicksKind) or not picked.isdecimal():
        return False
    section, setting = pair
    if await screens.owner_only_refused(ctx, setting):
        return True
    kind = pair[1].kind
    await lock_settings(ctx.conn)
    stored = await stored_settings(ctx.conn)
    value = section.value(key, section.candidate(stored, key, _stored(stored, key)))
    before = set(await kind.defaults(ctx.conn) if value is None else value)
    options = [found for found, _name in await kind.options(ctx.conn)]
    chosen = int(picked)
    after = before | {chosen} if adding else before - {chosen}
    page = options.index(chosen) // _PAGE_ROWS if chosen in options else 0
    saved = None
    if after != before and chosen in options:
        rows = sorted(after.intersection(options))
        try:
            section.candidate(stored, key, rows)
        except ValueError:
            await ctx.reply(setting.refusal or "AD-088", buttons=(step.cancel(ctx, key),))
            return True
        change = {"added" if adding else "removed": chosen}
        saved = StoredSetting(key, rows, ctx.person, ctx.now)
        await step.store(ctx, key, saved, "setting_changed", change)
    await screens.card(ctx, key, page, saved)
    return True


def _stored(rows: list[StoredSetting], key: str) -> object:
    return next((row.value for row in rows if row.key == key), None)
