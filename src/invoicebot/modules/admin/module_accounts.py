"""Admin → Módulos → Estados de cuenta → "Nueva cuenta": a bank account from four answers (R-A34).

The bank, currency, last four digits and first month are asked; the bank's own derivation (E-D748)
builds the code, name, book code, folders and password. The whole list is checked again before the
account is stored as a ``setup/`` choice (E-D520). The names of the old files stay on the server.
"""

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any, Literal, cast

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
    _Question("bank", "AD-518"),
    _Question("currency", "AD-633", (("PEN", texts.CURRENCY_PEN), ("USD", texts.CURRENCY_USD))),
    _Question("last4", "AD-634"),
    _Question("first_month", "AD-638"),
)


def _options(ctx: ModuleContext, question: _Question) -> list[tuple[str, str]]:
    """The values to pick from, each with its title; none for a typed field."""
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
        for row, (_, title) in enumerate(_options(ctx, question))
    )
    await ctx.reply(question.asks, buttons=(*rows, _cancel(ctx)))


async def _preview(ctx: ModuleContext, answers: Mapping[str, str], control: ModuleControl) -> None:
    account = await _derived(ctx, answers, control)
    if await _refused(ctx, account, control):
        return
    await ctx.set_focus(_CONFIRM_STEP, {"answers": dict(answers), "account": account})
    save = Button(id=_SAVE, title=ctx.texts["AD-112"])
    folders = f"{account['bank_folder']}/{account['currency_folder']}"
    await ctx.reply(
        "AD-643",
        buttons=(save, _cancel(ctx)),
        name=account["name"],
        folders=folders,
        file=bank_api.example_file_name(account, await _erp(ctx, control)),
    )


def _row(ctx: ModuleContext, account: Mapping[str, str]) -> StoredSetting:
    key = f"{module_fields.ADDED_ACCOUNT}{account['code']}"
    return StoredSetting(key, dict(account), ctx.person, ctx.now)


async def _erp(ctx: ModuleContext, control: ModuleControl) -> ErpConfig:
    return control.in_use(await stored_settings(ctx.conn)) or ErpConfig()


async def _accounts(ctx: ModuleContext, control: ModuleControl) -> list[Mapping[str, Any]]:  # YAML
    return list(bank_api.host_accounts(await _erp(ctx, control)))


def _added_codes(stored: list[StoredSetting]) -> set[str]:
    """The codes of the accounts added in the chat."""
    prefix = module_fields.ADDED_ACCOUNT
    return {row.key.removeprefix(prefix) for row in stored if row.key.startswith(prefix)}


async def _derived(ctx: ModuleContext, answers: Mapping[str, str], control: ModuleControl) -> dict[str, str]:
    """Build the account from the answers and the accounts and passwords in use now (E-D748)."""
    stored = await stored_settings(ctx.conn)
    return bank_api.new_account(
        bank=answers["bank"],
        currency=cast(Literal["PEN", "USD"], answers["currency"]),
        last4=answers["last4"],
        first_month=answers["first_month"],
        others=await _accounts(ctx, control),
        taken_codes=_added_codes(stored),
        passwords=control.password_names(),
    )


async def _refused(ctx: ModuleContext, account: Mapping[str, str], control: ModuleControl) -> bool:
    """Say that the account does not fit with the others, if it does not (R-A27, BA-016)."""
    stored = await stored_settings(ctx.conn)
    row = _row(ctx, account)
    after = [*(kept for kept in stored if kept.key != row.key), row]
    others = [a for a in await _accounts(ctx, control) if a.get("code") != account["code"]]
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
    options = _options(ctx, question)
    if options:
        wanted = bank_api.fold(value)
        picked = next(
            (option for option, title in options if wanted in (bank_api.fold(option), bank_api.fold(title))),
            None,
        )
    elif question.field == "bank":
        picked = value if bank_api.bank_name_fits(value) else None
    else:
        fits = len(value) <= _ANSWER_MAX_CHARS and bank_api.account_value_fits(question.field, value)
        picked = value if fits else None
    if picked is None:
        await ctx.reply("AD-641", buttons=(_cancel(ctx),))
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
    if _next(answers) is not None:
        return False  # an old focus without every answer, from before "Nueva cuenta" asked all four
    await lock_settings(ctx.conn)
    account = await _derived(ctx, answers, control)
    if account != ctx.focus.state.get("account"):
        await _preview(ctx, answers, control)
        return True
    if await _refused(ctx, account, control):  # another change may have come since the preview
        return True
    row = _row(ctx, account)
    before = await history.stored(ctx, row.key)
    ajustes = await history.stored(ctx, f"{bank_api.ACCOUNT_KEYS}{account['code']}")  # on top of it (E-D520)
    await save_setting(ctx.conn, row)
    # A change made in Ajustes would stay on top of this one (E-D520).
    await delete_setting(ctx.conn, f"{bank_api.ACCOUNT_KEYS}{account['code']}")
    await history.record(
        ctx,
        "module_setting_changed",
        row.key,
        {"before": before if ajustes is None else ajustes, "after": row.value},
    )
    await ctx.set_focus(screens.VIEW_STEP, {})
    restart = changes_what_runs(ctx, control.would_be_off(await stored_settings(ctx.conn)))
    back = module_fields.list_back(ctx, bank_api.NAME)
    await ctx.reply("AD-630" if restart else "AD-629", buttons=(back,), setting=account["code"])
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
    options = _options(ctx, question)
    if int(row) >= len(options):
        return False
    await _answer(ctx, options[int(row)][1], control)
    return True
