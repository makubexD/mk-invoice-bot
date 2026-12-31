"""Every ERP text says tú with paired ¿? ¡!, and every button title the code names is a fitting label.

What is proven (R-K5 and spec mvp0 §4, R-9.8, R-A6, R-K16): each catalog text outside the mail kinds
has no usted imperative opening a sentence and pairs its marks; each button title in ``kernel`` and
``modules`` whose text id can be read from the code is a LABEL or LIST_TITLE of at most 20 characters
with its samples; no title is a literal; and every other title is on one of three lists below, each with
its reason. Titles picked at run time are not checked for length here.
"""

import ast
import importlib
import pkgutil
import re
from collections.abc import Iterator, Mapping
from pathlib import Path
from types import ModuleType
from typing import NamedTuple

import pytest

from invoicebot import kernel, modules
from invoicebot.channels.base import BUTTON_DESCRIPTION_MAX, BUTTONS_LABEL_MAX_CHARS
from invoicebot.channels.whatsapp.payloads import LIST_ROW_TITLE_MAX_CHARS
from invoicebot.kernel.text_check import (
    EMAIL_BODY,
    EMAIL_SUBJECT,
    LABEL,
    LIST_TITLE,
    MENU_DESCRIPTION,
    ROW_DESCRIPTION,
    SIGNATURE,
    fields,
)
from invoicebot.kernel.texts import Catalog, LiveTexts
from invoicebot.kernel.texts_es import KERNEL

SRC = Path(kernel.__file__).parents[1]
#: Calls whose title is their second argument: ``button(action, title, ...)`` and the cross-module buttons.
_TITLE_SECOND = frozenset({"button", "open_expense", "payment_button"})
#: The title sites the scan must find; fewer means the scan broke, not that the code got better.
_LEAST_TITLES = 250
#: Usted imperatives that open a sentence; inside one they are a subjunctive ("que lo revise").
_USTED = re.compile(
    r"(?:^|[.:;!?¿¡(]\s*)(envíe|escriba|revise|elija|toque|pulse|presione|seleccione|ingrese|intente|"
    r"verifique|confirme|responda|espere|vuelva|adjunte|indique|use|pegue|agregue|cambie|abra)\b",
    re.IGNORECASE | re.MULTILINE,
)
#: Mails go to a supplier or a customer, not to the person in the chat: they say usted on purpose.
_MAIL_KINDS = (EMAIL_BODY, EMAIL_SUBJECT, SIGNATURE)


def _catalogs() -> list[Catalog]:
    found = [KERNEL]
    for module in pkgutil.iter_modules(modules.__path__):
        texts = importlib.import_module(f"{modules.__name__}.{module.name}.texts_es")
        found.extend(value for value in vars(texts).values() if isinstance(value, Catalog))
    return list({catalog.prefix: catalog for catalog in found}.values())


_TEXTS = LiveTexts(_catalogs())


def _sources() -> Iterator[tuple[ModuleType, ast.Module]]:
    """Every module of ``kernel`` and ``modules`` with its syntax tree."""
    for package in (kernel, modules):
        for info in pkgutil.walk_packages(package.__path__, f"{package.__name__}."):
            module = importlib.import_module(info.name)
            if module.__file__ and module.__file__.endswith(".py"):
                yield module, ast.parse(Path(module.__file__).read_text(encoding="utf-8"))


def _value(node: ast.expr, names: Mapping[str, object]) -> object:
    """The value of a constant, a module-level name, an attribute or a lookup with a constant key."""
    if isinstance(node, ast.Constant):
        return node.value
    if isinstance(node, ast.Name):
        return names[node.id]
    if isinstance(node, ast.Attribute):
        return getattr(_value(node.value, names), node.attr)
    if isinstance(node, ast.Subscript):
        container = _value(node.value, names)
        if not isinstance(container, Mapping):
            raise LookupError(ast.dump(node))
        return container[_value(node.slice, names)]
    raise LookupError(ast.dump(node))


class _Title(NamedTuple):
    """One title a button gets: where, and a text id, a ``literal`` or an ``unresolved`` expression."""

    where: str
    kind: str
    value: str


def _ids(key: ast.expr, names: Mapping[str, object]) -> list[str] | None:
    """The text ids a ``texts[key]`` can read; None when the key is only known at run time."""
    if isinstance(key, ast.IfExp):
        body, orelse = _ids(key.body, names), _ids(key.orelse, names)
        return None if body is None or orelse is None else body + orelse
    try:
        value = _value(key, names)
    except (LookupError, AttributeError, TypeError):
        return None
    return [value] if isinstance(value, str) else None


def _is_texts(node: ast.expr) -> bool:
    """``texts``, ``texts_now`` or ``<anything>.texts``: the mapping of effective texts."""
    if isinstance(node, ast.Name):
        return node.id == "texts" or node.id.startswith("texts_")
    return isinstance(node, ast.Attribute) and node.attr == "texts"


def _texts_key(node: ast.expr) -> ast.expr | None:
    """The key of a lookup in the texts or of a literal text id, also under ``.format(...)``."""
    if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr == "format":
        return _texts_key(node.func.value)
    if not isinstance(node, ast.Subscript):
        return None
    named = isinstance(node.slice, ast.Constant) and node.slice.value in _TEXTS
    return node.slice if named or _is_texts(node.value) else _texts_key(node.value)


def _title_args(call: ast.Call) -> list[ast.expr]:
    func = call.func
    name = func.attr if isinstance(func, ast.Attribute) else func.id if isinstance(func, ast.Name) else ""
    if name == "Button":
        return [keyword.value for keyword in call.keywords if keyword.arg == "title"]
    # ``button(ctx, module)`` of admin's module_fields builds its own title: its second argument is not one.
    first_is_ctx = bool(call.args) and isinstance(call.args[0], ast.Name) and call.args[0].id == "ctx"
    if name in _TITLE_SECOND and len(call.args) > 1 and not first_is_ctx:
        return [call.args[1]]
    return []


def _title(where: str, arg: ast.expr, names: Mapping[str, object]) -> Iterator[_Title]:
    if isinstance(arg, ast.IfExp):
        yield from _title(where, arg.body, names)
        yield from _title(where, arg.orelse, names)
    elif isinstance(arg, ast.Constant):
        yield _Title(where, "literal", repr(arg.value))
    elif (key := _texts_key(arg)) is not None and (ids := _ids(key, names)) is not None:
        yield from (_Title(where, "id", text_id) for text_id in ids)
    elif (ids := _ids(arg, names)) is not None:  # a constant: a text id a helper looks up, or a fixed word
        yield from (_Title(where, "id" if value in _TEXTS else "constant", value) for value in ids)
    else:
        yield _Title(where, "unresolved", ast.unparse(arg))


def _titles() -> Iterator[_Title]:
    """Every title argument of every button in ``kernel`` and ``modules``, each as one or more ``_Title``."""
    for module, tree in _sources():
        for call in (node for node in ast.walk(tree) if isinstance(node, ast.Call)):
            for arg in _title_args(call):
                yield from _title(f"{module.__name__}:{call.lineno}", arg, vars(module))


_TITLES = list(_titles())

#: E-D201: area and channel names and stored units are not texts, so these titles are fixed words.
_NAMES = frozenset(
    {
        "modules.admin.handler: Telegram",
        "modules.admin.handler: WhatsApp",
        "modules.admin.sunat_screen: SUNAT",
        "modules.bank.api: Estados de cuenta",
        "modules.catalog.api: Catálogo",
        "modules.catalog.screens_categories: title",
        "modules.catalog.screens_customers: email",
        "modules.catalog.screens_products: Caja master",
    }
)
#: Titles read from the texts with an id picked at run time: not checked here; the bot cuts them (R-K16).
_RUN_TIME_IDS = frozenset(
    {
        # The held file's module offer picks the yes and capture titles at run time (R-G54).
        "kernel.held_files: texts[offer.yes]",
        "kernel.held_files: texts[offer.capture_button or BUTTON_IS_INVOICE]",
        "modules.admin.handler: ctx.texts[text_id]",
        "modules.admin.messages: ctx.texts[label_id]",
        "modules.admin.module_fields: ctx.texts[field.label]",
        "modules.admin.module_screens: ctx.texts[label]",
        "modules.admin.capture_screen: ctx.texts[_CHOICE_TEXTS[wanted]]",
        "modules.admin.notices: ctx.texts[ROUTE_LABELS[route]]",
        "modules.admin.notices: ctx.texts[notice.label]",
        "modules.admin.settings_screens: ctx.texts[label]",
        "modules.admin.sunat_screen: ctx.texts[label]",
        # The idle button names the person in a catalog text, cut to a label (R-K47, AD-902).
        "modules.admin.way: title",
        "modules.catalog.row_edit: kind.title(ctx.texts, row)",
        "modules.catalog.screens_contacts: texts_es.MARKED.format(name=line)",
        "modules.catalog.screens_customers: ctx.texts[title]",
        "modules.catalog.screens_doubts: ctx.texts[title]",
        "modules.catalog.screens_home: ctx.texts[listed.new_title]",
        "modules.catalog.view: ctx.texts[title]",
        # The cash button's piece: one title for a known currency, else one for each (R-G62).
        "modules.expenses.capture_task: texts[PIECES[piece]]",
        "modules.expenses.screens_card: ctx.texts[PIECES[title]]",
        # The remembered answer's piece, already cut (R-G45).
        "modules.expenses.unknown: title",
        "modules.expenses.unknown: texts[PIECES[piece]]",
        "modules.exports.reminders: task.texts[do[1]]",
        "modules.exports.screens_card: ctx.texts[found[1]]",
        "modules.exports.screens_files: ctx.texts[label]",
        "modules.exports.screens_load: ctx.texts[label]",
        # The text the caller read (exports' EM-565, "Resultado").
        "modules.results.api: title",
        # The idle button's title is a catalog text the caller read, cut to a label (R-K47).
        "modules.partner.way: title[:BUTTONS_LABEL_MAX_CHARS]",
        "modules.sales.screens_attach: ctx.texts[label]",
        "modules.sales.approval: texts[text_id]",
        "modules.sales.screens_send: ctx.texts[title]",
    }
)
#: Titles that are data (names, numbers, documents) or a helper's parameter whose callers are scanned.
_DATA_TITLES = frozenset(
    {
        # The month a parked tax mail may be of, named from the closed months (R-TX14).
        "modules.tax.mail: f'{bank_api.month_name(month).capitalize()} {year}'",
        # The account's name cut to 14 characters and its currency (at most 20).
        "modules.bank.closing: account_title(account)",
        # The bank account's name cut to the button limit: the person's own name for it (R-G76).
        "modules.expenses.screens_captured_charge: cut(account.name)",
        # A book row's day and concept, cut to the button limit (E-D824).
        "modules.expenses.unknown: cut(f'{names.date_text(row.day)} {book.concept}')",
        "modules.admin.join: "
        "(one.name or one.contact or ctx.texts[join_requests.NO_CONTACT])[:TITLE_MAX_CHARS]",
        "kernel.module_control: label",
        "modules.admin.capture_screen: flow.label[:BUTTONS_LABEL_MAX_CHARS]",
        "kernel.screens: title",
        "kernel.summary: item.title",
        "modules.admin.handler: AREA_TITLES[area]",
        # A bank line's day and amount; at most 20 up to USD 999,999.99.
        "modules.expenses.capture_task: cut(f'{day:%d/%m} {names.money(amount, account.currency)}')",
        # A month's name and its count of open lines, cut to fit a button.
        "modules.expenses.screens_unknown: cut(f'{bank_api.month_name(month).capitalize()} ({count})')",
        # A hand row's day and amount, its concept, and a Drive file's name, cut to the button limit (R-G70).
        "modules.expenses.screens_hand: _title(row)",
        "modules.expenses.screens_hand: cut(name)",
        "modules.expenses.screens_hand: file_title(item.name)",
        # The phone number itself, to choose among a card's numbers.
        "modules.admin.invite_number: f'+{c.number}'",
        "modules.admin.handler: names.get(c.covered, c.covered)[:TITLE_MAX_CHARS]",
        "modules.admin.handler: person.display_name[:TITLE_MAX_CHARS]",
        # A partner company name, cut to fit a button title.
        "modules.admin.handler: name[:TITLE_MAX_CHARS]",
        "modules.admin.messages: c.title",
        "modules.admin.messages: title.rstrip()",
        "modules.admin.module_accounts: title",
        "modules.admin.module_fields: title",
        "modules.admin.module_original: code",
        "modules.admin.module_screens: _name(ctx, name)",
        "modules.admin.settings_change: titles[index]",
        "modules.admin.settings_pairs: line",
        "modules.admin.settings_pairs: title",
        "modules.admin.settings_records: anexo['code']",
        "modules.admin.settings_screens: f'✓ {name}'",
        "modules.admin.settings_screens: name",
        "modules.admin.settings_screens: title(ctx, setting)",
        "modules.catalog.screens_categories: category.name",
        "modules.catalog.screens_categories: group.name",
        "modules.catalog.screens_categories: name",
        "modules.catalog.screens_contacts: line",
        "modules.catalog.screens_contacts: new_title",
        "modules.catalog.screens_contacts: role",
        "modules.catalog.screens_contacts: title",
        "modules.catalog.screens_customers: code",
        "modules.catalog.screens_customers: title",
        "modules.catalog.screens_hidden: record.name",
        "modules.catalog.screens_history: f'{_when(ctx, version)} {_word(ctx, version.action)}'",
        "modules.catalog.screens_history: f'{_word(ctx, version.action)} {_name(version)}'",
        "modules.catalog.screens_home: name",
        "modules.catalog.screens_home: title",
        "modules.catalog.screens_names: name",
        "modules.catalog.screens_prices: name",
        "modules.catalog.screens_prices: title",
        "modules.catalog.screens_products: category.name",
        "modules.catalog.screens_products: hit.title",
        "modules.catalog.screens_products: searched",
        "modules.catalog.screens_products: unit",
        "modules.catalog.screens_suppliers: item.name",
        "modules.catalog.screens_suppliers: ruc",
        "modules.catalog.screens_suppliers: suggestion",
        "modules.catalog.screens_suppliers: title",
        "modules.catalog.screens_suppliers: w[:1].upper() + w[1:]",
        "modules.catalog.view: row_title(title)",
        "modules.catalog.view: title",
        "modules.expenses.api: new",
        "modules.expenses.api: title",
        "modules.expenses.daily: row.number",
        "modules.expenses.invoices: c.doc",
        "modules.expenses.month_message: title",
        "modules.expenses.screens: title",
        "modules.expenses.screens_card: row.number",
        "modules.expenses.container_question: number",
        "modules.exports.mail_in: o.number",
        "modules.exports.mail_in: s.number",
        "modules.exports.screens_card: names.get(p, p)",
        "modules.exports.screens_close: unit.label(name)",
        "modules.exports.screens_gate: person.display_name",
        "modules.exports.screens_home: title",
        "modules.exports.screens_load: usual",
        "modules.exports.screens_place: branch.name",
        "modules.exports.screens_place: contact.name",
        "modules.inbox.screens: str(n)",
        "modules.inbox.screens: title",
        "modules.inbox.screens_link: number",
        "modules.inbox.screens_link: str(n)",
        "modules.inbox.screens_tax: one.title",
        "modules.tax.screens: label",
        "modules.tax.screens_pay: str(n)",
        "modules.tax.screens_refunds: month_label(month)",
        "modules.tax.screens_refunds: str(n)",
        "modules.tax.summary: _title(one)",
        # The button label the caller hands to the shared button helper.
        "modules.partner.screens_owner: title",
        "modules.partner.approve: title",
        "modules.partner.screens_build: one.number",
        "modules.purchases.api: title",
        "modules.purchases.changes: await supplier_name(ctx, other.supplier_id)",
        "modules.purchases.compare: name",
        "modules.purchases.screens_cancel: title",
        "modules.purchases.screens: title",
        "modules.purchases.screens_card: request.number",
        "modules.purchases.screens_new: c.name[:BUTTONS_LABEL_MAX_CHARS]",
        "modules.purchases.screens_new: p.name[:BUTTONS_LABEL_MAX_CHARS]",
        "modules.purchases.screens_new: request.number",
        "modules.purchases.screens_owed: order.number",
        "modules.purchases.screens_pay: title[:BUTTONS_LABEL_MAX_CHARS]",
        "modules.purchases.screens_place: place.name[:BUTTONS_LABEL_MAX_CHARS]",
        "modules.purchases.screens_prices: product.name[:BUTTONS_LABEL_MAX_CHARS]",
        "modules.purchases.screens_prices: title",
        "modules.receipts.approval: name[:_ROW_TITLE_MAX]",
        "modules.receipts.listing: document_of(claim)",
        "modules.receipts.listing: document_of(claim)[:_ROW_TITLE_MAX]",
        "modules.results.screens_costs: str(n)",
        "modules.results.screens_list: one.number.rsplit('-', 1)[-1]",
        "modules.sales.api: title",
        "modules.sales.screens_cancel: title",
        "modules.sales.screens_card: quote.number[:BUTTONS_LABEL_MAX_CHARS]",
        "modules.sales.screens_lines: category.name[:BUTTONS_LABEL_MAX_CHARS]",
        "modules.sales.screens_lines: found.name[:BUTTONS_LABEL_MAX_CHARS]",
        "modules.sales.screens_new: hit.title[:BUTTONS_LABEL_MAX_CHARS]",
        "modules.sales.screens_owed: quote.number[:BUTTONS_LABEL_MAX_CHARS]",
        "modules.sales.screens_pay: account.name[:BUTTONS_LABEL_MAX_CHARS]",
        "modules.sales.screens_pay: file['name'][:BUTTONS_LABEL_MAX_CHARS]",
        "modules.sales.screens_send: _language_title(ctx, code)",
        "modules.sales.summary: number",
        "modules.catalog.screens_home: marked_name(hit.title, hit.sunat_estado, hit.sunat_condicion)",
        "modules.purchases.screens_new: "
        "catalog_api.marked_name(s.short_name, s.sunat_estado, s.sunat_condicion)[:BUTTONS_LABEL_MAX_CHARS]",
        # A vendor's name as the person typed it, one button each (E-D888).
        "modules.catalog.screens_vendor_mail: vendor.short_name[:BUTTONS_LABEL_MAX_CHARS]",
        # One button per listed address, numbered as in the question above it (E-D890).
        "modules.catalog.screens_vendor_mail: f'Quitar {n}'",
        "modules.purchases.screens_supplier: _marked(party)",
        "modules.purchases.screens_supplier: _marked(s.party)",
        "modules.purchases.screens_supplier: _marked(seller.party)",
        "modules.purchases.screens_supplier: "
        "catalog_api.marked_name(hit.title, hit.sunat_estado, hit.sunat_condicion)",
    }
)


def _filled(text_id: str) -> str:
    text = _TEXTS.default(text_id)
    return text.format(**{name: _TEXTS.sample(text_id, name)[1] for name in fields(text)})


def test_the_label_kinds_fit_the_whatsapp_limits() -> None:
    """R-A6, R-K16: the kinds stay within the WhatsApp limits.

    LABEL and ROW_DESCRIPTION are built from those constants, so only the list title against
    ``LIST_ROW_TITLE_MAX_CHARS`` and the one-line flags can fail; the rest guards a later edit of the kinds.
    """
    assert LABEL.max_chars <= BUTTONS_LABEL_MAX_CHARS
    assert LIST_TITLE.max_chars <= min(BUTTONS_LABEL_MAX_CHARS, LIST_ROW_TITLE_MAX_CHARS)
    assert max(ROW_DESCRIPTION.max_chars, MENU_DESCRIPTION.max_chars) <= BUTTON_DESCRIPTION_MAX
    assert all(kind.one_line for kind in (LABEL, LIST_TITLE, ROW_DESCRIPTION, MENU_DESCRIPTION))


def test_the_scan_finds_the_button_titles() -> None:
    """R-K16: the title scan below reads the code; finding few titles means it no longer does."""
    assert len({title.value for title in _TITLES if title.kind == "id"}) >= _LEAST_TITLES


def test_no_button_title_is_written_in_code() -> None:
    """R-A3: a title the admin cannot change in "Mensajes" is not a text of the catalog."""
    assert [title for title in _TITLES if title.kind == "literal"] == []


def test_every_title_the_scan_cannot_check_is_listed() -> None:
    """R-A3, R-K16: a title that is not a text id the scan reads is a known name, run-time id or data.

    A new one fails here until it is made a text or added to the list with its reason; a list entry the
    code no longer has fails too.
    """
    found = {
        f"{t.where.split(':')[0].removeprefix('invoicebot.')}: {t.value}" for t in _TITLES if t.kind != "id"
    }
    allowed = _NAMES | _RUN_TIME_IDS | _DATA_TITLES
    assert found - allowed == set()
    assert allowed - found == set()


def test_every_button_title_is_a_label_that_fits() -> None:
    """R-A6, R-K16: a title is a label or list title, so neither its default nor an edit outgrows a button."""
    ids = {title.value for title in _TITLES if title.kind == "id" and title.value in _TEXTS}
    assert {text_id for text_id in ids if _TEXTS.kind(text_id) not in (LABEL, LIST_TITLE)} == set()
    assert {text_id for text_id in ids if len(_filled(text_id)) > BUTTONS_LABEL_MAX_CHARS} == set()


def test_every_button_title_id_is_in_a_catalog() -> None:
    """R-K5: a title read from the texts names an id that exists."""
    assert [title for title in _TITLES if title.kind == "id" and title.value not in _TEXTS] == []


@pytest.mark.parametrize("text_id", list(_TEXTS))
def test_a_text_speaks_tu_and_pairs_its_marks(text_id: str) -> None:
    """R-K5, spec mvp0 §4, R-9.8: the bot says tú to the person, and every ? and ! has its ¿ and ¡."""
    text = re.sub(r"\{\w+\}|https?://\S+", "", _TEXTS.default(text_id))
    if _TEXTS.kind(text_id) not in _MAIL_KINDS:
        assert _USTED.search(text) is None
    assert text.count("¿") == text.count("?")
    assert text.count("¡") == text.count("!")
