"""Admin → Ajustes → Historial: who changed what, from the audit rows of this module (R-A40).

Every change made in /admin is written through :func:`record`, which adds the channel and masks
secrets; the owner reads the last 50 here, and the rows older than 12 months are pruned
(``store.retention``). Reading is owner only.
"""

import re
from typing import Any
from zoneinfo import ZoneInfo

from invoicebot.channels.base import Button
from invoicebot.kernel import store
from invoicebot.kernel.registry import ModuleContext
from invoicebot.modules.admin import texts_es as texts

PREFIX = "ad_s_hist_"
#: How many changes the screen reaches, and how many one message lists.
KEPT_ROWS = 50
PAGE_ROWS = 10
#: Characters of a value shown on a line.
_VALUE_CHARS = 40
MASK = "••••"
_SECRET = re.compile(r"pass|secret|token|clave|contrase|key|credential", re.IGNORECASE)
_NONE = "—"

_ROWS_SQL = """
    SELECT at, actor_profile_id, action, subject, detail
    FROM k_audit
    WHERE module = 'admin' AND at > now() - interval '12 months'
    ORDER BY at DESC, id DESC
    LIMIT %s
"""


def masked(subject: str, detail: Any) -> Any:  # JSON
    """``detail`` with every secret value replaced by :data:`MASK`.

    A value is a secret when its key names one, or when the subject (the setting or text) does.
    """
    if _SECRET.search(subject):
        return _hide(detail)
    return _mask(detail)


def _hide(value: Any) -> Any:  # JSON
    if isinstance(value, dict):
        return {key: _hide(item) for key, item in value.items()}
    return MASK if value not in (None, "", [], {}) else value


def _mask(value: Any) -> Any:  # JSON
    if isinstance(value, dict):
        return {key: _hide(item) if _SECRET.search(str(key)) else _mask(item) for key, item in value.items()}
    if isinstance(value, list):
        return [_mask(item) for item in value]
    return value


async def record(ctx: ModuleContext, action: str, subject: str, detail: dict[str, Any] | None = None) -> None:
    """Write the audit row of a change, with the channel; secrets are masked."""
    safe = masked(subject, detail or {})
    await ctx.audit(action, subject, {**safe, "channel": ctx.channel})


async def stored(ctx: ModuleContext, key: str) -> Any:  # JSON
    """The value an admin stored for ``key``, None when there is none: the "before" of a change."""
    cur = await ctx.conn.execute("SELECT value FROM k_settings WHERE key = %s", (key,))
    row = await cur.fetchone()
    return None if row is None else row[0]


def _short(value: Any) -> str:  # JSON
    if value is None:
        return _NONE
    if isinstance(value, bool):
        return "sí" if value else "no"
    text = (
        value
        if isinstance(value, str)
        else ", ".join(map(str, value))
        if isinstance(value, list)
        else str(value)
    )
    text = " ".join(text.split())
    return text if len(text) <= _VALUE_CHARS else f"{text[: _VALUE_CHARS - 1]}…"


def _change(detail: dict[str, Any]) -> str:
    """The old and the new value of a row: ``before → after``, ``—`` for a side the row does not have."""
    new_keys = [key for key in ("after", "on", "area", "areas", "covered", "field") if key in detail]
    if "before" not in detail and not new_keys:
        return ""
    after = detail[new_keys[0]] if new_keys else None
    return f"{_short(detail.get('before'))} → {_short(after)}"


def line(ctx: ModuleContext, row: tuple[Any, ...], names: dict[str, str]) -> str:
    """One change as a line: when, who, what, on which setting, the values and the channel."""
    at, actor, action, subject, detail = row
    when = at.astimezone(ZoneInfo(ctx.timezone)).strftime("%d/%m %H:%M")
    label = ctx.texts[texts.HISTORY_ACTIONS[action]] if action in texts.HISTORY_ACTIONS else action
    channel = detail.get("channel", _NONE)
    change = _change(detail)
    who = names.get(actor, actor)
    return f"{when} · {who} · {label}\n   {_short(subject)}{': ' + change if change else ''} · {channel}"


async def rows(ctx: ModuleContext) -> list[tuple[Any, ...]]:
    """The last :data:`KEPT_ROWS` changes, the newest first."""
    cur = await ctx.conn.execute(_ROWS_SQL, (KEPT_ROWS,))
    return list(await cur.fetchall())


async def show(ctx: ModuleContext, page: int, back: Button) -> None:
    """List one page of the history (AD-691); a person who is not the owner is refused (AD-693)."""
    if ctx.role != "owner":
        await ctx.reply("AD-693", buttons=(back,))
        return
    found = await rows(ctx)
    if not found:
        await ctx.reply("AD-692", buttons=(back,))
        return
    page = min(max(page, 0), (len(found) - 1) // PAGE_ROWS)
    names = await store.person_names(ctx.conn)
    shown = found[page * PAGE_ROWS : (page + 1) * PAGE_ROWS]
    more = (
        (Button(id=f"{PREFIX}{page + 1}", title=ctx.texts[texts.MORE]),)
        if (page + 1) * PAGE_ROWS < len(found)
        else ()
    )
    await ctx.reply(
        "AD-691",
        buttons=(*more, back),
        n=len(found),
        lines="\n".join(line(ctx, row, names) for row in shown),
    )


def button(ctx: ModuleContext) -> Button | None:
    """The "Historial" row of Ajustes, only for the owner."""
    return Button(id=f"{PREFIX}0", title=ctx.texts[texts.HISTORY]) if ctx.role == "owner" else None


def page_of(button_id: str) -> int:
    """The page a ``Historial`` button asks for; a number that is not one shows the first."""
    number = button_id.removeprefix(PREFIX)
    return int(number) if number.isdecimal() else 0
