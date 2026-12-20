"""The monthly statements reminder: what is missing, said as a BA text and a daily task (R-G32, D5)."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from zoneinfo import ZoneInfo

from invoicebot.channels.base import Button
from invoicebot.kernel.live_settings import LiveSection
from invoicebot.kernel.registry import ModuleTask, TaskContext
from invoicebot.kernel.storage import Folders
from invoicebot.modules.bank import coverage, ids
from invoicebot.modules.bank.names import account_list_label, capped, month_name, month_runs
from invoicebot.modules.bank.settings import BankSettings
from invoicebot.modules.bank.texts_es import ALSO_LAST, FOLDER, LATER, SEND

_ALL_FILED = "BA-004"
_LAST_MONTH_MISSING = "BA-001"
_OLDER_MISSING = "BA-003"
_NO_TOTALS = "BA-018"
_CONFIRM = "BA-104"


@dataclass(frozen=True)
class Status:
    """The text to send for the current coverage: its id, the values it takes and its heading record."""

    text_id: str
    values: dict[str, object]
    record: str


def status_message(
    texts: Mapping[str, str],
    missing: dict[str, list[tuple[int, int]]],
    last: tuple[int, int],
    settings: BankSettings,
    unrecorded: Mapping[str, list[tuple[int, int]]] | None = None,
) -> Status:
    """Pick the BA text for ``missing`` (per account code) given the last closed month ``last`` (D3).

    ``unrecorded`` names the accounts whose last month is only in Drive, with no totals (E-D670).
    """
    month = month_name(last[1])
    if not missing and unrecorded:
        lines = [account_list_label(texts, a) for a in settings.active_accounts if a.code in unrecorded]
        return Status(_NO_TOTALS, {"month": month, "lines": "\n".join(capped(texts, lines))}, ids.RECORD)
    if not missing:
        return Status(_ALL_FILED, {"month": month}, ids.RECORD)
    if unrecorded:
        merged = {code: list(months) for code, months in missing.items()}
        for code, months in unrecorded.items():
            merged[code] = sorted({*merged.get(code, []), *months})
        missing = merged
    accounts = [account for account in settings.active_accounts if account.code in missing]
    older = {account.code: [m for m in missing[account.code] if m < last] for account in accounts}
    if any(older.values()):
        gap_lines: list[str] = []
        for account in accounts:
            if older[account.code]:
                gap_lines.append(
                    f"{account_list_label(texts, account)}: {month_runs(older[account.code], last[0])}"
                )
            elif last in missing[account.code]:
                gap_lines.append(f"{account_list_label(texts, account)}: {month}")
        count = sum(len(months) for months in older.values())
        also = f" {texts[ALSO_LAST].format(month=month)}" if any(last in m for m in missing.values()) else ""
        values: dict[str, object] = {"n": count, "also": also, "lines": "\n".join(capped(texts, gap_lines))}
        return Status(_OLDER_MISSING, values, ids.RECORD)
    lines = [account_list_label(texts, account) for account in accounts]
    values = {"n": len(lines), "lines": "\n".join(capped(texts, lines))}
    return Status(_LAST_MONTH_MISSING, values, f"{ids.RECORD} · {month}")


def reminder_tasks(live: LiveSection[BankSettings], folders: Folders) -> tuple[ModuleTask, ModuleTask]:
    """The two daily tasks that remind the owner from ``reminder_day`` on, twice a day (R-G46, D5)."""

    async def run(ctx: TaskContext, *, second: bool) -> None:
        settings = live.current  # E-D204: one run, one set of values
        now = ctx.now()
        local = now.astimezone(ZoneInfo(ctx.timezone))
        own = settings.reminder_at_2 if second else settings.reminder_at
        other = settings.reminder_at if second else settings.reminder_at_2
        if (other > own and local.time() >= other) or (second and other == own):
            return
        if local.day < settings.reminder_day:
            return
        last = coverage.last_closed(now, ctx.timezone)
        async with ctx.transaction() as conn:
            gaps = await coverage.missing(conn, folders, settings, last)
        if not gaps:
            return
        status = status_message(ctx.texts, gaps, last, settings)
        confirm = Button(id=ids.CONFIRM, title=ctx.texts[_CONFIRM])
        later = Button(id=ids.LATER, title=ctx.texts[LATER])
        folder = Button(id=ids.FOLDER, title=ctx.texts[FOLDER])
        async with ctx.transaction() as conn:
            opened = await ctx.open_focus(conn, ctx.owner, ids.WAITING, {})
            send = Button(id=ids.SEND, title=ctx.texts[SEND])
            buttons = (confirm, later, folder) if opened else (send, confirm, later, folder)
            await ctx.notify(
                conn, ctx.owner, status.text_id, record=status.record, buttons=buttons, **status.values
            )

    return (
        ModuleTask(ids.TASK, lambda: live.current.reminder_at, lambda ctx: run(ctx, second=False)),
        ModuleTask(ids.TASK_SECOND, lambda: live.current.reminder_at_2, lambda ctx: run(ctx, second=True)),
    )
