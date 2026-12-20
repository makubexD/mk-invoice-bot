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
from invoicebot.modules.bank.settings import BankAccount, BankSettings
from invoicebot.modules.bank.texts_es import ALSO_LAST, FOLDER, LATER, SEND

_ALL_FILED = "BA-004"
_LAST_MONTH_MISSING = "BA-001"
_LAST_MONTH_WITH_MAIL = "BA-043"
_OLDER_MISSING = "BA-003"
_NO_TOTALS = "BA-018"
_CONFIRM = "BA-104"
_ASK_IN_APP = "BA-517"
_SEND_BY_HAND = "BA-518"
_MAIL_NOTE = "BA-519"


@dataclass(frozen=True)
class Status:
    """The text to send for the current coverage: its id, the values it takes and its heading record."""

    text_id: str
    values: dict[str, object]
    record: str


def _action(texts: Mapping[str, str], account: BankAccount, mail_on: bool) -> str:
    """What to do for ``account`` when the mail is on (R-G53), or empty when it is off."""
    if not mail_on:
        return ""
    return texts[_ASK_IN_APP if account.by_mail else _SEND_BY_HAND]


def _last_month_line(texts: Mapping[str, str], account: BankAccount, mail_on: bool) -> str:
    """The last-month line for ``account``: its label, and what to do when the mail is on (R-G53)."""
    label = account_list_label(texts, account)
    action = _action(texts, account, mail_on)
    return f"{label}: {action}" if action else label


def _with_mail_note(
    texts: Mapping[str, str], lines: list[str], mail_on: bool, accounts: list[BankAccount]
) -> str:
    """The capped list, plus BA-519 as its last line when a missing account is ``by_mail`` (R-G53)."""
    joined = capped(texts, lines)
    if mail_on and any(account.by_mail for account in accounts):
        joined.append(texts[_MAIL_NOTE])
    return "\n".join(joined)


def status_message(
    texts: Mapping[str, str],
    missing: dict[str, list[tuple[int, int]]],
    last: tuple[int, int],
    settings: BankSettings,
    unrecorded: Mapping[str, list[tuple[int, int]]] | None = None,
    *,
    mail_wired: bool,
) -> Status:
    """Pick the BA text for ``missing`` (per account code) given the last closed month ``last`` (D3).

    ``unrecorded`` names the accounts whose last month is only in Drive, with no totals (E-D670).
    ``mail_wired`` says whether the mailbox is connected; the mail counts as on only then.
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
    mail_on = mail_wired and bool(settings.mail_sender)
    older = {account.code: [m for m in missing[account.code] if m < last] for account in accounts}
    if any(older.values()):
        gap_lines: list[str] = []
        for account in accounts:
            action = _action(texts, account, mail_on)
            suffix = f" · {action}" if action else ""
            if older[account.code]:
                line = f"{account_list_label(texts, account)}: {month_runs(older[account.code], last[0])}"
                gap_lines.append(line + suffix)
            elif last in missing[account.code]:
                gap_lines.append(f"{account_list_label(texts, account)}: {month}{suffix}")
        count = sum(len(months) for months in older.values())
        also = f" {texts[ALSO_LAST].format(month=month)}" if any(last in m for m in missing.values()) else ""
        values: dict[str, object] = {
            "n": count,
            "also": also,
            "lines": _with_mail_note(texts, gap_lines, mail_on, accounts),
        }
        return Status(_OLDER_MISSING, values, ids.RECORD)
    lines = [_last_month_line(texts, account, mail_on) for account in accounts]
    values = {"n": len(lines), "lines": _with_mail_note(texts, lines, mail_on, accounts)}
    # With the mail note, BA-001's "send them as PDF" would contradict the lines above it (R-G53).
    by_mail = mail_on and any(account.by_mail for account in accounts)
    text_id = _LAST_MONTH_WITH_MAIL if by_mail else _LAST_MONTH_MISSING
    return Status(text_id, values, f"{ids.RECORD} · {month}")


def reminder_tasks(
    live: LiveSection[BankSettings], folders: Folders, mail_wired: bool
) -> tuple[ModuleTask, ModuleTask]:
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
        status = status_message(ctx.texts, gaps, last, settings, mail_wired=mail_wired)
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
