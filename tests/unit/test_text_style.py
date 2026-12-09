"""Every ERP text keeps the house style and every button title fits WhatsApp (R-K5, R-A6, R-K16)."""

import ast
import importlib
import pkgutil
import re
from collections.abc import Iterator, Mapping
from pathlib import Path
from types import ModuleType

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


def _ids(key: ast.expr, names: Mapping[str, object]) -> list[str]:
    """The text ids a ``texts[key]`` can read; none when the key is only known at run time."""
    if isinstance(key, ast.IfExp):
        return _ids(key.body, names) + _ids(key.orelse, names)
    try:
        value = _value(key, names)
    except (LookupError, AttributeError, TypeError):
        return []
    return [value] if isinstance(value, str) else []


def _texts_key(node: ast.expr) -> ast.expr | None:
    """The key of ``texts[key]`` or ``ctx.texts[key]``, also under ``.format(...)`` and a slice."""
    if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr == "format":
        return _texts_key(node.func.value)
    if not isinstance(node, ast.Subscript):
        return None
    owner = node.value
    if isinstance(owner, ast.Name) and owner.id == "texts":
        return node.slice
    if isinstance(owner, ast.Attribute) and owner.attr == "texts":
        return node.slice
    return _texts_key(owner)


def _title_args(call: ast.Call) -> list[ast.expr]:
    func = call.func
    name = func.attr if isinstance(func, ast.Attribute) else func.id if isinstance(func, ast.Name) else ""
    if name == "Button":
        return [keyword.value for keyword in call.keywords if keyword.arg == "title"]
    if name in _TITLE_SECOND and len(call.args) > 1:
        return [call.args[1]]
    return []


def _titles() -> Iterator[tuple[str, str]]:
    """Each place a button gets its title, as ``file:line``, and what it is: a text id or a literal."""
    for module, tree in _sources():
        names = vars(module)
        for call in (node for node in ast.walk(tree) if isinstance(node, ast.Call)):
            for arg in _title_args(call):
                where = f"{module.__name__}:{call.lineno}"
                if isinstance(arg, ast.Constant):
                    yield where, f"literal {arg.value!r}"
                elif (key := _texts_key(arg)) is not None:
                    yield from ((where, text_id) for text_id in _ids(key, names))


_TITLES = list(_titles())


def _filled(text_id: str) -> str:
    text = _TEXTS.default(text_id)
    return text.format(**{name: _TEXTS.sample(text_id, name)[1] for name in fields(text)})


def test_the_label_kinds_fit_the_whatsapp_limits() -> None:
    """R-A6, R-K16: a label fits a reply button, a list title a list row and a description its row."""
    assert LABEL.max_chars <= BUTTONS_LABEL_MAX_CHARS
    assert LIST_TITLE.max_chars <= min(BUTTONS_LABEL_MAX_CHARS, LIST_ROW_TITLE_MAX_CHARS)
    assert max(ROW_DESCRIPTION.max_chars, MENU_DESCRIPTION.max_chars) <= BUTTON_DESCRIPTION_MAX
    assert all(kind.one_line for kind in (LABEL, LIST_TITLE, ROW_DESCRIPTION, MENU_DESCRIPTION))


def test_the_scan_finds_the_button_titles() -> None:
    """R-K16: the title scan below reads the code; finding few titles means it no longer does."""
    assert len({text_id for _, text_id in _TITLES}) >= _LEAST_TITLES


def test_no_button_title_is_written_in_code() -> None:
    """R-A3: a title the admin cannot change in "Mensajes" is not a text of the catalog."""
    assert [(where, title) for where, title in _TITLES if title.startswith("literal ")] == []


def test_every_button_title_is_a_label_that_fits() -> None:
    """R-A6, R-K16: a title is a label or list title, so neither its default nor an edit outgrows a button."""
    wrong = [
        (where, text_id)
        for where, text_id in _TITLES
        if text_id in _TEXTS and _TEXTS.kind(text_id) not in (LABEL, LIST_TITLE)
    ]
    assert wrong == []
    long = {text_id for _, text_id in _TITLES if len(_filled(text_id)) > BUTTONS_LABEL_MAX_CHARS}
    assert long == set()


def test_every_button_title_id_is_in_a_catalog() -> None:
    """R-K5: a title read from the texts names an id that exists."""
    assert [(where, text_id) for where, text_id in _TITLES if text_id not in _TEXTS] == []


@pytest.mark.parametrize("text_id", list(_TEXTS))
def test_a_text_speaks_tu_and_pairs_its_marks(text_id: str) -> None:
    """R-K5: the bot says tú to the person, and every ? and ! has its ¿ and ¡."""
    text = re.sub(r"\{\w+\}|https?://\S+", "", _TEXTS.default(text_id))
    if _TEXTS.kind(text_id) not in _MAIL_KINDS:
        assert _USTED.search(text) is None
    assert text.count("¿") == text.count("?")
    assert text.count("¡") == text.count("!")
