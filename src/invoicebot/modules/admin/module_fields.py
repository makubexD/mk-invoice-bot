"""Admin → Módulos → "Datos": the settings a module needs before it can start (R-A33).

A value is picked or pasted, checked as R-A20 says, previewed and stored as a ``setup/`` choice
(E-D520). Which keys each module needs is declared here once; the module's own model still decides
at switch-on whether they are enough.
"""

from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass
from functools import partial
from typing import Any
from zoneinfo import ZoneInfo

from invoicebot.channels.base import Button, InboundMessage
from invoicebot.kernel.config import ErpConfig
from invoicebot.kernel.drive_links import folder_id, folder_url, spreadsheet_id
from invoicebot.kernel.google_token_state import token_state
from invoicebot.kernel.module_control import ModuleControl
from invoicebot.kernel.module_setup import SETUP
from invoicebot.kernel.registry import ModuleContext, TaskContext
from invoicebot.kernel.setting_store import (
    StoredSetting,
    delete_setting,
    lock_settings,
    save_setting,
    stored_settings,
)
from invoicebot.kernel.storage import SignInNeeded, StorageRefused, StorageUnavailable
from invoicebot.modules.admin import NAME, history
from invoicebot.modules.admin import settings_screens as screens
from invoicebot.modules.admin import texts_es as texts
from invoicebot.modules.admin.file_checks import shown_name, unusable
from invoicebot.modules.admin.limits import PAGE_ROWS

#: A module's card, where "Datos" is and where its list goes back to.
CARD_PREFIX = "ad_mod_card_"
PREFIX = "ad_mod_data_"
LIST_PREFIX = f"{PREFIX}list_"
_FIELD = f"{PREFIX}field_"
_OPTION = f"{PREFIX}option_"
_SAVE = f"{PREFIX}save"
#: "Original" of a stored value and the buttons that follow it (R-A36).
ORIGINAL_PREFIX = "ad_mod_orig_val_"
ASK_ORIGINAL = f"{ORIGINAL_PREFIX}ask_"
#: "Original" of the bank's list: the accounts added in the chat.
ADDED_ACCOUNTS = f"{ORIGINAL_PREFIX}accounts"
#: The key of an account added in the chat, before its code (E-D523).
ADDED_ACCOUNT = f"{SETUP}modules.bank.accounts."
#: "Nueva cuenta" of the bank's list and the buttons that follow it (R-A34).
ACCOUNT_PREFIX = "ad_mod_acc_"
NEW_ACCOUNT = f"{ACCOUNT_PREFIX}new"
_ASK_STEP = "mod_ask"
_PICK_STEP = "mod_pick"
_CONFIRM_STEP = "mod_value"
#: The steps where typed text is the answer.
TEXT_STEPS = frozenset({_ASK_STEP, _PICK_STEP})
#: The account the ERP's Drive and Sheets work is done with.
_DRIVE = "modules.expenses.account"


@dataclass(frozen=True)
class Field:
    """One needed setting: its label, its path in ``erp.yaml`` and what kind of value it takes.

    ``kind`` is ``account``, ``folder`` or ``sheet``. A file is opened with the ERP's Drive
    account. A sheet stores its file at ``path`` and its tab at ``tab_path``; ``overwritten``
    says the bot rewrites that tab.
    """

    label: str
    path: str
    kind: str
    tab_path: str = ""
    overwritten: bool = False


def _sheet(label: str, section: str, **extra: Any) -> Field:
    return Field(label, f"{section}.spreadsheet_id", "sheet", tab_path=f"{section}.tab", **extra)


_DRIVE_ACCOUNT = Field(texts.GOOGLE_ACCOUNT, _DRIVE, "account")
_OPERATIONS = Field(texts.OPERATIONS_FOLDER, "operations_folder_id", "folder")
_MAIL = Field(texts.COMPANY_MAIL, "mail.account", "account")

#: What each module needs; a module that is not here needs nothing.
FIELDS: Mapping[str, tuple[Field, ...]] = {
    "expenses": (
        _DRIVE_ACCOUNT,
        Field(texts.MAILBOX_ACCOUNT, "modules.expenses.mailbox_account", "account"),
        Field(texts.INVOICES_FOLDER, "modules.expenses.facturas_folder_id", "folder"),
        _sheet(texts.EXPENSE_BOOK, "modules.expenses.book"),
        _sheet(texts.ACCOUNTANTS_COPY, "modules.expenses.accountants_copy", overwritten=True),
    ),
    "bank": (
        _DRIVE_ACCOUNT,
        Field(texts.STATEMENTS_FOLDER, "modules.bank.statements_folder_id", "folder"),
    ),
    "sales": (
        _DRIVE_ACCOUNT,
        _OPERATIONS,
        _MAIL,
        Field(
            texts.PROFORMA_TEMPLATE,
            "modules.sales.proforma_templates.es",
            "sheet",
            tab_path="modules.sales.proforma_tab",
        ),
    ),
    "purchases": (_DRIVE_ACCOUNT, _OPERATIONS, _MAIL),
    "exports": (_DRIVE_ACCOUNT, _OPERATIONS),
    "inbox": (_MAIL,),
    "tax": (Field(texts.TAX_FOLDER, "modules.tax.folder_id", "folder"),),
}


def button(ctx: ModuleContext, module: str) -> Button | None:
    """The "Datos" button of ``module``'s card, or None when it needs nothing."""
    if module not in FIELDS:
        return None
    return Button(id=f"{LIST_PREFIX}{module}", title=ctx.texts[texts.MODULE_DATA])


def _value(erp: ErpConfig, path: str) -> Any:  # JSON
    found: Any = erp.model_dump()
    for part in path.split("."):
        found = found.get(part) if isinstance(found, Mapping) else None
    return found


async def _in_use(ctx: ModuleContext, control: ModuleControl) -> ErpConfig:
    return control.in_use(await stored_settings(ctx.conn)) or ErpConfig()


def cancel(ctx: ModuleContext, module: str) -> Button:
    """The "Cancelar" button, back to ``module``'s list."""
    return Button(id=f"{LIST_PREFIX}{module}", title=ctx.texts["AD-113"])


def list_back(ctx: ModuleContext, module: str) -> Button:
    """The "Volver" button to ``module``'s list."""
    return screens.back(ctx, f"{LIST_PREFIX}{module}")


def restart_after_commit(ctx: ModuleContext, control: ModuleControl) -> None:
    """Restart the bot once this message's choices are committed."""

    async def job(_task: TaskContext) -> None:
        control.restart()

    ctx.after_commit(job)


async def _show_fields(ctx: ModuleContext, module: str, control: ModuleControl) -> None:
    await ctx.set_focus(screens.VIEW_STEP, {})
    erp = await _in_use(ctx, control)
    rows = tuple(
        [
            Button(
                id=f"{_FIELD}{number}_{module}",
                title=ctx.texts[field.label],
                description=await _description(ctx, field, _value(erp, field.path)),
            )
            for number, field in enumerate(FIELDS[module])
        ]
    )
    if module == "bank" and ctx.role == "owner":
        rows = (*rows, Button(id=NEW_ACCOUNT, title=ctx.texts[texts.NEW_ACCOUNT]))
        if any(row.key.startswith(ADDED_ACCOUNT) for row in await stored_settings(ctx.conn)):
            rows = (*rows, Button(id=ADDED_ACCOUNTS, title=ctx.texts["AD-111"]))
    name = ctx.texts[texts.MODULE_TITLES[module]]
    text_id = "AD-623" if ctx.role == "owner" else "AD-651"
    await ctx.reply(text_id, buttons=(*rows, screens.back(ctx, f"{CARD_PREFIX}{module}")), module=name)


async def _description(ctx: ModuleContext, field: Field, value: Any) -> str:  # JSON
    """Say whether ``field`` is set; a Google account adds what the daily token check found (R-A38)."""
    if not value:
        return ctx.texts[texts.VALUE_MISSING]
    word = ctx.texts[texts.VALUE_SET]
    if field.kind != "account":
        return word
    state = await token_state(ctx.conn, str(value))
    if state.needs_reauthorization:
        return f"{word} · {ctx.texts[texts.GRANT_REFUSED]}"
    if state.checked_ok_at is None:
        return word
    day = state.checked_ok_at.astimezone(ZoneInfo(ctx.timezone)).strftime("%d-%m")
    return f"{word} · {ctx.texts[texts.GRANT_OK].format(date=day)}"


async def readiness(ctx: ModuleContext, module: str, control: ModuleControl) -> str | None:
    """``module``'s "Datos" settings as "listo" or "falta", a line each; None if it has none (R-A39)."""
    if module not in FIELDS:
        return None
    erp = await _in_use(ctx, control)
    lines = []
    for field in FIELDS[module]:
        value = _value(erp, field.path)
        ready = bool(value) and (not field.tab_path or bool(_value(erp, field.tab_path)))
        if ready and field.kind == "account":
            ready = not (await token_state(ctx.conn, str(value))).needs_reauthorization
        word = texts.READY if ready else texts.VALUE_MISSING
        lines.append(f"• {ctx.texts[field.label]}: {ctx.texts[word]}")
    return "\n".join(lines)


async def _ask(ctx: ModuleContext, module: str, number: int, control: ModuleControl) -> None:
    """Offer the accounts, or ask for the link of a file; a stored value also offers "Original"."""
    field = FIELDS[module][number]
    state = {"module": module, "field": number}
    label = ctx.texts[field.label]
    original: tuple[Button, ...] = ()
    if any(row.key == f"{SETUP}{field.path}" for row in await stored_settings(ctx.conn)):
        original = (Button(id=f"{ASK_ORIGINAL}{number}_{module}", title=ctx.texts["AD-111"]),)
    if field.kind == "account":
        names = list(control.accounts())[: PAGE_ROWS - len(original)]
        await _offer(ctx, {**state, "titles": names}, "AD-626", original, setting=label)
        return
    if not _value(await _in_use(ctx, control), _DRIVE):
        await ctx.set_focus(screens.VIEW_STEP, {})
        await ctx.reply("AD-627", buttons=(*original, cancel(ctx, module)))
        return
    await ctx.set_focus(_ASK_STEP, state)
    text_id = "AD-624" if field.kind == "folder" else "AD-625"
    await ctx.reply(text_id, buttons=(*original, cancel(ctx, module)), setting=label)


async def _offer(
    ctx: ModuleContext,
    state: dict[str, Any],
    text_id: str,
    extra: tuple[Button, ...] = (),
    **words: str,
) -> None:
    """Show ``state``'s titles to pick from."""
    await ctx.set_focus(_PICK_STEP, state)
    rows = tuple(
        Button(id=f"{_OPTION}{row}", title=title) for row, title in enumerate(state["titles"][:PAGE_ROWS])
    )
    await ctx.reply(text_id, buttons=(*rows, *extra, cancel(ctx, state["module"])), **words)


async def _preview(ctx: ModuleContext, state: Mapping[str, Any], values: dict[str, str], shown: str) -> None:
    field = FIELDS[state["module"]][state["field"]]
    await ctx.set_focus(_CONFIRM_STEP, {"module": state["module"], "field": state["field"], "values": values})
    save = Button(id=_SAVE, title=ctx.texts["AD-112"])
    await ctx.reply(
        "AD-076",
        buttons=(save, cancel(ctx, state["module"])),
        setting=ctx.texts[field.label],
        value=shown,
    )


async def _picked(ctx: ModuleContext, title: str, msg: InboundMessage, control: ModuleControl) -> None:
    """Take the account or tab chosen from the offered titles."""
    if ctx.focus is None:
        return
    state = ctx.focus.state
    field = FIELDS[state["module"]][state["field"]]
    if title not in state["titles"]:
        await ctx.reply("AD-075", buttons=(cancel(ctx, state["module"]),), tab=title)
        return
    if field.kind == "account":
        await _preview(ctx, state, {field.path: title}, title)
        return
    values = {field.path: state["id"], field.tab_path: title}
    shown = f"{state['name']} — {title}"
    if not field.overwritten:
        await _preview(ctx, state, values, shown)
        return
    check = partial(_check_tab, control, dict(state), values, shown)
    await _check_later(ctx, msg, _PICK_STEP, dict(state), check)


type _Answer = Callable[[ModuleContext], Awaitable[None]]
#: Looks at a file, with no transaction open, and returns how to answer.
type _Check = Callable[[TaskContext], Awaitable[_Answer]]


async def _check_later(
    ctx: ModuleContext, msg: InboundMessage, at: str, state: dict[str, Any], check: _Check
) -> None:
    """Run ``check`` after the commit, and answer only if the person still waits for this message."""
    await ctx.set_focus(at, {**state, "check": msg.external_id})

    async def job(task: TaskContext) -> None:
        answer = await check(task)
        async with task.transaction() as conn:
            later = await task.message_context(conn, msg)
            focus = later.focus
            if focus is None or focus.step != at or focus.state.get("check") != msg.external_id:
                return
            if NAME not in later.areas:  # taken away while the check ran
                return
            await answer(later)

    ctx.after_commit(job)


def _ask_again(state: Mapping[str, Any], text_id: str, **words: str) -> _Answer:
    """Say why the file is not taken and wait for another address; nothing is saved."""

    async def answer(ctx: ModuleContext) -> None:
        await ctx.set_focus(_ASK_STEP, {"module": state["module"], "field": state["field"]})
        await ctx.reply(text_id, buttons=(cancel(ctx, state["module"]),), **words)

    return answer


def _cannot_open(state: Mapping[str, Any], error: StorageUnavailable) -> _Answer:
    if isinstance(error, SignInNeeded):
        return _ask_again(state, "AD-628")
    return _ask_again(state, "AD-072" if isinstance(error, StorageRefused) else "AD-073")


async def _check_file(
    control: ModuleControl, account: str, state: dict[str, Any], new: str, _task: TaskContext
) -> _Answer:
    folder = FIELDS[state["module"]][state["field"]].kind == "folder"
    tabs: list[str] = []
    try:
        facts = await control.look(account, new)
        if facts is None or (folder and not facts.is_folder):
            return _ask_again(state, "AD-070" if folder else "AD-071")
        name = shown_name(facts)
        if refused := unusable(facts):
            return _ask_again(state, refused, name=name)
        if not folder:
            tabs = list(await control.tabs(account, new))
    except StorageUnavailable as error:
        return _cannot_open(state, error)

    async def answer(ctx: ModuleContext) -> None:
        if folder:
            field = FIELDS[state["module"]][state["field"]]
            await _preview(ctx, state, {field.path: new}, f"{name}\n{folder_url(new)}")
            return
        await _offer(ctx, {**state, "id": new, "name": name, "titles": tabs}, "AD-074")

    return answer


async def _check_tab(
    control: ModuleControl,
    state: dict[str, Any],
    values: dict[str, str],
    shown: str,
    task: TaskContext,
) -> _Answer:
    """Refuse a tab the bot would overwrite while it holds someone's data (R-A20)."""
    field = FIELDS[state["module"]][state["field"]]
    tab = values[field.tab_path]
    async with task.transaction() as conn:
        erp = control.in_use(await stored_settings(conn)) or ErpConfig()
    try:
        refused = await control.copy_tab_refusal(
            str(_value(erp, _DRIVE)), task.transaction, values[field.path], tab
        )
    except StorageUnavailable as error:
        return _cannot_open(state, error)
    if refused:
        return _ask_again(state, refused, tab=tab)

    async def answer(ctx: ModuleContext) -> None:
        await _preview(ctx, state, values, shown)

    return answer


async def typed(ctx: ModuleContext, text: str, msg: InboundMessage, control: ModuleControl) -> None:
    """Take a pasted link, or a tab's name."""
    if ctx.focus is None:
        return
    if ctx.focus.step == _PICK_STEP:
        await _picked(ctx, text.strip(), msg, control)
        return
    state = {"module": ctx.focus.state["module"], "field": ctx.focus.state["field"]}
    field = FIELDS[state["module"]][state["field"]]
    folder = field.kind == "folder"
    new = folder_id(text) if folder else spreadsheet_id(text)
    if new is None:
        await ctx.reply("AD-070" if folder else "AD-071", buttons=(cancel(ctx, state["module"]),))
        return
    account = str(_value(await _in_use(ctx, control), _DRIVE))
    check = partial(_check_file, control, account, state, new)
    await _check_later(ctx, msg, _ASK_STEP, state, check)


def ajustes_keys(field: Field) -> tuple[str, ...]:
    """The Ajustes changes that would stay on top of ``field``'s value (E-D520)."""
    paths = [path.removeprefix("modules.") for path in (field.path, field.tab_path) if path]
    return (*paths, paths[0].removesuffix(".spreadsheet_id"))


async def _save(ctx: ModuleContext, control: ModuleControl) -> bool:
    """Store the previewed value with its audit row; restart when a module would run differently."""
    focus = ctx.focus
    if focus is None or focus.step != _CONFIRM_STEP:
        return False
    module, number, values = focus.state["module"], focus.state["field"], focus.state["values"]
    field = FIELDS[module][number]
    await lock_settings(ctx.conn)
    before = {path: await history.stored(ctx, f"{SETUP}{path}") for path in values}
    # What Ajustes had put on top of the value goes with this save (E-D520): it is part of the old value.
    for key in ajustes_keys(field):
        if (kept := await history.stored(ctx, key)) is not None:
            before[key] = kept
    for path, value in values.items():
        await save_setting(ctx.conn, StoredSetting(f"{SETUP}{path}", value, ctx.person, ctx.now))
    for key in ajustes_keys(field):
        await delete_setting(ctx.conn, key)
    await history.record(
        ctx, "module_setting_changed", f"{SETUP}{field.path}", {"before": before, "after": values}
    )
    await ctx.set_focus(screens.VIEW_STEP, {})
    restart = changes_what_runs(ctx, module, field, control.would_be_off(await stored_settings(ctx.conn)))
    back = list_back(ctx, module)
    await ctx.reply("AD-630" if restart else "AD-629", buttons=(back,), setting=ctx.texts[field.label])
    if restart:
        restart_after_commit(ctx, control)
    return True


def changes_what_runs(ctx: ModuleContext, module: str, field: Field, off_after: Mapping[str, object]) -> bool:
    """Whether a running module reads the value, or one with an error would now start."""
    own = field.path.startswith(f"modules.{module}.") and field.path != _DRIVE
    states = ctx.module_states()
    readers = [module] if own else [name for name, needs in FIELDS.items() if field in needs]
    return any(
        states.get(name) == "on" or (states.get(name) != "off" and name not in off_after) for name in readers
    )


def numbered(rest: str) -> tuple[str, int] | None:
    """Return the module and field of ``<number>_<module>``, None for a forged one."""
    number, _, module = rest.partition("_")
    fields = FIELDS.get(module, ())
    if not (number.isascii() and number.isdigit()) or int(number) >= len(fields):
        return None
    return module, int(number)


async def press(ctx: ModuleContext, msg: InboundMessage, control: ModuleControl) -> bool:
    """Answer a "Datos" button; False when it is not one that can still be used."""
    pressed = msg.button_id or ""
    if pressed.startswith(LIST_PREFIX) and (module := pressed.removeprefix(LIST_PREFIX)) in FIELDS:
        await _show_fields(ctx, module, control)
        return True
    if pressed.startswith(_FIELD) and (found := numbered(pressed.removeprefix(_FIELD))):
        await _ask(ctx, *found, control)
        return True
    if pressed == _SAVE:
        return await _save(ctx, control)
    row = pressed.removeprefix(_OPTION)
    focus = ctx.focus
    if pressed.startswith(_OPTION) and row.isascii() and row.isdigit() and focus and focus.step == _PICK_STEP:
        titles = focus.state["titles"]
        if int(row) < len(titles):
            await _picked(ctx, titles[int(row)], msg, control)
            return True
    return False
