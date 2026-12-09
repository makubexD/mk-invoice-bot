"""Admin → Módulos → Estados de cuenta → "Nueva cuenta": a bank account, asked field by field (R-A34).

Each answer is checked by the bank's model as it comes, and the whole list again before the account
is stored as a ``setup/`` choice (E-D520). The names of the old files and the statement's password
stay on the server: only the password's secret name is picked here (E-D523).
"""

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from invoicebot.channels.base import Button, InboundMessage
from invoicebot.kernel.config import ErpConfig
from invoicebot.kernel.module_control import ModuleControl
from invoicebot.kernel.registry import ModuleContext
from invoicebot.kernel.setting_store import (
    StoredSetting,
    delete_setting,
    lock_settings,
    save_setting,
    stored_settings,
)
from invoicebot.modules.admin import history, module_fields
from invoicebot.modules.admin import settings_screens as screens
from invoicebot.modules.admin import texts_es as texts
from invoicebot.modules.admin.limits import PAGE_ROWS
from invoicebot.modules.bank import api as bank_api

PREFIX = module_fields.ACCOUNT_PREFIX
_OPTION = f"{PREFIX}option_"
_SAVE = f"{PREFIX}save"
_ASK_STEP = "mod_account"
_CONFIRM_STEP = "mod_account_ok"
#: The steps where typed text is the answer.
TEXT_STEPS = frozenset({_ASK_STEP})
#: No typed answer is longer, whatever the model would take.
_ANSWER_MAX_CHARS = 40
#: The modules that read the accounts.
_READERS = (bank_api.NAME, "expenses")


@dataclass(frozen=True)
class _Question:
    """One field of an account: what is asked and, for a pick, the values with their text ids.

    A value with no text id is shown as it is.
    """

    field: str
    asks: str
    options: tuple[tuple[str, str | None], ...] = ()


_QUESTIONS = (
    _Question("code", "AD-631"),
    _Question("name", "AD-632"),
    _Question("currency", "AD-633", (("PEN", None), ("USD", None))),
    _Question("last4", "AD-634"),
    _Question("bank_folder", "AD-635"),
    _Question("currency_folder", "AD-636"),
    _Question("format", "AD-637", (("range", texts.FORMAT_RANGE), ("month", texts.FORMAT_MONTH))),
    _Question("first_month", "AD-638"),
    _Question("sheet_code", "AD-639"),
    _Question("password_secret", "AD-640"),
)


def _options(ctx: ModuleContext, question: _Question, control: ModuleControl) -> list[tuple[str, str]]:
    """The values to pick from, each with its title; none for a typed field."""
    if question.field == "password_secret":
        names = (n for n in control.password_names() if bank_api.account_value_fits("password_secret", n))
        secrets = [(name, name) for name in names][: PAGE_ROWS - 1]
        return [("", ctx.texts[texts.OPENS_WITHOUT]), *secrets]
    return [(value, ctx.texts[text_id] if text_id else value) for value, text_id in question.options]


def _next(answers: Mapping[str, str]) -> _Question | None:
    return next((question for question in _QUESTIONS if question.field not in answers), None)


def _cancel(ctx: ModuleContext) -> Button:
    return module_fields.cancel(ctx, bank_api.NAME)


async def _ask(ctx: ModuleContext, answers: Mapping[str, str], control: ModuleControl) -> None:
    """Ask the first field with no answer, or show the account to confirm."""
    question = _next(answers)
    if question is None:
        await _preview(ctx, answers, control)
        return
    await ctx.set_focus(_ASK_STEP, {"answers": dict(answers)})
    rows = tuple(
        Button(id=f"{_OPTION}{row}_{question.field}", title=title)
        for row, (_, title) in enumerate(_options(ctx, question, control))
    )
    await ctx.reply(question.asks, buttons=(*rows, _cancel(ctx)))


async def _preview(ctx: ModuleContext, answers: Mapping[str, str], control: ModuleControl) -> None:
    if await _refused(ctx, answers, control):
        return
    await ctx.set_focus(_CONFIRM_STEP, {"answers": dict(answers)})
    [kind] = [question for question in _QUESTIONS if question.field == "format"]
    save = Button(id=_SAVE, title=ctx.texts["AD-112"])
    await ctx.reply(
        "AD-643",
        buttons=(save, _cancel(ctx)),
        account=answers["code"],
        name=answers["name"],
        currency=answers["currency"],
        digits=answers["last4"],
        folders=f"{answers['bank_folder']}/{answers['currency_folder']}",
        kind=dict(_options(ctx, kind, control))[answers["format"]],
        month=answers["first_month"],
        sheet=answers["sheet_code"],
        password=answers["password_secret"] or ctx.texts[texts.OPENS_WITHOUT],
    )


def _row(ctx: ModuleContext, answers: Mapping[str, str]) -> StoredSetting:
    account = {field: value for field, value in answers.items() if value}
    key = f"{module_fields.ADDED_ACCOUNT}{answers['code']}"
    return StoredSetting(key, account, ctx.person, ctx.now)


async def _accounts(ctx: ModuleContext, control: ModuleControl) -> list[Mapping[str, Any]]:  # YAML
    erp = control.in_use(await stored_settings(ctx.conn)) or ErpConfig()
    return list(bank_api.host_accounts(erp))


async def _taken(ctx: ModuleContext, code: str, control: ModuleControl) -> bool:
    """Whether the server's file already has ``code``; one added here can be written again."""
    key = f"{module_fields.ADDED_ACCOUNT}{code}"
    if any(row.key == key for row in await stored_settings(ctx.conn)):
        return False
    return any(account.get("code") == code for account in await _accounts(ctx, control))


async def _refused(ctx: ModuleContext, answers: Mapping[str, str], control: ModuleControl) -> bool:
    """Say that the account does not fit with the others, if it does not (R-A27, BA-016)."""
    stored = await stored_settings(ctx.conn)
    row = _row(ctx, answers)
    after = [*(kept for kept in stored if kept.key != row.key), row]
    others = [a for a in await _accounts(ctx, control) if a.get("code") != answers["code"]]
    broken = set(control.would_be_off(after)) - set(control.would_be_off(stored))
    if bank_api.accounts_fit([*others, row.value]) and not broken & set(_READERS):
        return False
    await ctx.set_focus(screens.VIEW_STEP, {})
    await ctx.reply("AD-644", buttons=(_cancel(ctx),))
    return True


async def _answer(ctx: ModuleContext, value: str, control: ModuleControl) -> None:
    """Take ``value`` for the field that was asked, or say why not and ask it again."""
    if ctx.focus is None:
        return
    answers = dict(ctx.focus.state["answers"])
    question = _next(answers)
    if question is None:
        return
    options = _options(ctx, question, control)
    if options:
        picked = next((v for v, title in options if value.casefold() == title.casefold()), None)
    else:
        picked = value.upper() if question.field == "code" else value
        fits = len(picked) <= _ANSWER_MAX_CHARS and bank_api.account_value_fits(question.field, picked)
        picked = picked if fits else None
    if picked is None:
        await ctx.reply("AD-641", buttons=(_cancel(ctx),))
        return
    if question.field == "code" and await _taken(ctx, picked, control):
        await ctx.reply("AD-642", buttons=(_cancel(ctx),), account=picked)
        return
    await _ask(ctx, {**answers, question.field: picked}, control)


async def typed(ctx: ModuleContext, text: str, control: ModuleControl) -> None:
    """Take typed text as the answer of the open question."""
    await _answer(ctx, text.strip(), control)


async def _save(ctx: ModuleContext, control: ModuleControl) -> bool:
    """Store the confirmed account with its audit row; restart when a module would run differently."""
    if ctx.focus is None or ctx.focus.step != _CONFIRM_STEP:
        return False
    answers = ctx.focus.state["answers"]
    await lock_settings(ctx.conn)
    if await _refused(ctx, answers, control):  # another change may have come since the preview
        return True
    row = _row(ctx, answers)
    before = await history.stored(ctx, row.key)
    ajustes = await history.stored(ctx, f"{bank_api.ACCOUNT_KEYS}{answers['code']}")  # on top of it (E-D520)
    await save_setting(ctx.conn, row)
    # A change made in Ajustes would stay on top of this one (E-D520).
    await delete_setting(ctx.conn, f"{bank_api.ACCOUNT_KEYS}{answers['code']}")
    await history.record(
        ctx,
        "module_setting_changed",
        row.key,
        {"before": before if ajustes is None else ajustes, "after": row.value},
    )
    await ctx.set_focus(screens.VIEW_STEP, {})
    restart = changes_what_runs(ctx, control.would_be_off(await stored_settings(ctx.conn)))
    back = module_fields.list_back(ctx, bank_api.NAME)
    await ctx.reply("AD-630" if restart else "AD-629", buttons=(back,), setting=answers["code"])
    if restart:
        module_fields.restart_after_commit(ctx, control)
    return True


def changes_what_runs(ctx: ModuleContext, off_after: Mapping[str, object]) -> bool:
    """Whether a running module reads the accounts, or the bank with an error would now start."""
    states = ctx.module_states()
    bank = states.get(bank_api.NAME)
    starts = bank not in ("on", "off") and bank_api.NAME not in off_after
    return starts or any(states.get(name) == "on" for name in _READERS)


async def press(ctx: ModuleContext, msg: InboundMessage, control: ModuleControl) -> bool:
    """Answer a "Nueva cuenta" button; False when it is not one that can still be used."""
    pressed = msg.button_id or ""
    if pressed == module_fields.NEW_ACCOUNT:
        await _ask(ctx, {}, control)
        return True
    if pressed == _SAVE:
        return await _save(ctx, control)
    row, _, field = pressed.removeprefix(_OPTION).partition("_")
    if not (row.isascii() and row.isdigit()) or ctx.focus is None or ctx.focus.step != _ASK_STEP:
        return False
    question = _next(ctx.focus.state["answers"])
    if question is None or question.field != field:
        return False  # the button of a question already answered
    options = _options(ctx, question, control)
    if int(row) >= len(options):
        return False
    await _answer(ctx, options[int(row)][1], control)
    return True
