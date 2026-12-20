"""Closing months without a statement: the "Confirmar" screens and their writes (R-G46, R-G47)."""

from __future__ import annotations

from invoicebot.channels.base import Button
from invoicebot.kernel.registry import ModuleContext
from invoicebot.kernel.storage import Folders
from invoicebot.modules.bank import coverage, ids, intake, store
from invoicebot.modules.bank.names import account_list_label, account_title, month_runs
from invoicebot.modules.bank.settings import BankSettings

_QUESTION = "BA-020"
_DETAIL = "BA-021"
_CLOSED = "BA-022"
_YES = "BA-105"
_BACK = "BA-106"
_MAX_PICKS = 9
_STAMP_LEN = 6
_MONTHS_IN_YEAR = 12


def _back(ctx: ModuleContext) -> Button:
    return Button(id=ids.BACK, title=ctx.texts[_BACK])


async def confirm(ctx: ModuleContext, settings: BankSettings, folders: Folders) -> bool:
    """Ask which active account missing months should be closed without a statement (R-G46).

    Returns:
        ``True`` when the question was sent; ``False`` when nothing is missing and the status is wanted.
    """
    last = coverage.last_closed(ctx.now, ctx.timezone)
    gaps = await coverage.missing(ctx.conn, folders, settings, last)
    accounts = [account for account in settings.active_accounts if account.code in gaps][:_MAX_PICKS]
    if not accounts:
        return False
    picks = (Button(id=ids.PICK + account.code, title=account_title(account)) for account in accounts)
    await ctx.reply(_QUESTION, buttons=(*picks, _back(ctx)), record=ids.RECORD)
    return True


async def pick(ctx: ModuleContext, settings: BankSettings, folders: Folders, code: str) -> bool:
    """Ask before closing one account's missing months, stamped at the newest one (R-G46).

    Returns:
        ``True`` when the question was sent; ``False`` when the code is unknown or nothing is missing.
    """
    account = next((a for a in settings.active_accounts if a.code == code), None)
    if account is None:
        return False
    last = coverage.last_closed(ctx.now, ctx.timezone)
    gaps = await coverage.missing(ctx.conn, folders, settings, last)
    months = gaps.get(code)
    if not months:
        return False
    year, month = max(months)
    buttons = (
        Button(id=ids.YES + f"{code}_{year}{month:02d}", title=ctx.texts[_YES]),
        _back(ctx),
    )
    await ctx.reply(
        _DETAIL,
        buttons=buttons,
        record=ids.RECORD,
        account=account_list_label(ctx.texts, account),
        months=month_runs(months, last[0]),
    )
    return True


def _parse_yes(button_id: str) -> tuple[str, tuple[int, int]] | None:
    """Read the code and the ``(year, month)`` stamp of a ``YES`` button id; ``None`` when malformed."""
    parts = button_id.rsplit("_", 1)
    if len(parts) != 2:
        return None
    head, stamp = parts
    if not head.startswith(ids.YES):
        return None
    code = head.removeprefix(ids.YES)
    if len(stamp) != _STAMP_LEN or not (stamp.isascii() and stamp.isdigit()):
        return None
    month = int(stamp[4:])
    if not 1 <= month <= _MONTHS_IN_YEAR:
        return None
    return code, (int(stamp[:4]), month)


async def yes(ctx: ModuleContext, settings: BankSettings, folders: Folders, button_id: str) -> bool:
    """Close the missing months up to the button's stamp, then stop waiting when nothing is left (R-G46).

    Returns:
        ``True`` when the months were closed and answered with BA-022; ``False`` when the tap is stale,
        bad or unknown, in which case nothing is written and the status is wanted.
    """
    parsed = _parse_yes(button_id)
    if parsed is None:
        return False
    code, stamp = parsed
    account = next((a for a in settings.active_accounts if a.code == code), None)
    if account is None:
        return False
    last = coverage.last_closed(ctx.now, ctx.timezone)
    gaps = await coverage.missing(ctx.conn, folders, settings, last)
    months = [month for month in gaps.get(code, []) if month <= stamp]
    if not months:
        return False
    await store.close_months(ctx.conn, code, months, ctx.person)
    await ctx.reply(
        _CLOSED,
        record=ids.RECORD,
        account=account_list_label(ctx.texts, account),
        months=month_runs(months, last[0]),
    )
    left = await coverage.missing(ctx.conn, folders, settings, last)
    unrecorded = await coverage.unrecorded(ctx.conn, settings, last)
    if not left and not unrecorded:
        await intake.close_own_focus(ctx)
    return True
