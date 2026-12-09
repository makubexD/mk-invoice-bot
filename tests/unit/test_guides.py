"""R-K41: the how-to cards name only commands and buttons that exist, and every guide is wired."""

import importlib
import pkgutil
import re
from collections.abc import Iterator

import pytest

import invoicebot.modules as modules_package
from invoicebot.kernel import guides
from invoicebot.kernel.texts import Catalog
from invoicebot.kernel.texts_es import KERNEL
from invoicebot.modules.admin import handler as admin_handler
from invoicebot.modules.catalog import ids as catalog_ids
from invoicebot.modules.exports import ids as exports_ids
from invoicebot.modules.purchases import ids as purchases_ids
from invoicebot.pipeline.commands import COMMANDS

#: The commands a card may name: capture's and each module's own.
_COMMANDS = {
    *COMMANDS,
    admin_handler.COMMAND,
    catalog_ids.COMMAND,
    purchases_ids.COMMAND,
    exports_ids.COMMAND,
}
_COUNT = re.compile(r"\s*\(\{n\}\)$")


def _catalogs() -> Iterator[Catalog]:
    yield KERNEL
    for info in pkgutil.iter_modules(modules_package.__path__):
        try:
            texts = importlib.import_module(f"invoicebot.modules.{info.name}.texts_es")
        except ModuleNotFoundError:
            continue
        for value in vars(texts).values():
            if isinstance(value, Catalog):
                yield value


def _titles() -> set[str]:
    """Every text of every catalog: a button's title is one of them (a count is left off)."""
    return {_COUNT.sub("", text) for catalog in _catalogs() for text in catalog.entries.values()}


@pytest.mark.parametrize("guide", guides.GUIDES, ids=lambda guide: guide.command)
def test_a_card_names_only_commands_that_exist(guide: guides.Guide) -> None:
    """R-K41: a documented command that disappears fails here."""
    card = KERNEL.entries[guide.card]

    named = set(re.findall(r"(?<![\w/])/(\w+)", card))

    assert named
    assert named <= _COMMANDS, named - _COMMANDS


@pytest.mark.parametrize("guide", guides.GUIDES, ids=lambda guide: guide.command)
def test_a_card_names_only_buttons_that_exist(guide: guides.Guide) -> None:
    """R-K41: a quoted name is a button title, a state word or a text that exists."""
    titles = _titles()

    quoted = set(re.findall(r'"([^"]+)"', KERNEL.entries[guide.card]))

    assert quoted
    assert quoted <= titles, quoted - titles


def test_each_guide_has_a_card_a_menu_line_and_its_own_command() -> None:
    """R-K41: the ids are there and no two guides share a command."""
    for guide in guides.GUIDES:
        assert guide.card in KERNEL.entries
        assert guide.menu in KERNEL.entries
    assert len({guide.command for guide in guides.GUIDES}) == len(guides.GUIDES)


class _Context:
    def __init__(self) -> None:
        self.replies: list[str] = []

    async def reply(self, text_id: str) -> None:
        self.replies.append(text_id)


class _Message:
    def __init__(self, text: str, button_id: str | None = None) -> None:
        self.text = text
        self.button_id = button_id


@pytest.mark.parametrize(
    ("text", "button", "answered"),
    [
        ("/guia_compras", None, True),
        ("/GUIA_COMPRAS@mi_bot", None, True),
        ("/compras", None, False),
        ("/guia_compras", "cp_x", False),
    ],
    ids=["command", "case_and_bot_name", "module_command", "button"],
)
async def test_the_wrapper_answers_only_its_command(text: str, button: str | None, answered: bool) -> None:
    """R-K41: the guide's command gets its card; anything else goes to the module's handler."""
    handled: list[str] = []

    async def handle(ctx: object, msg: object) -> None:
        handled.append("module")

    ctx = _Context()
    wrapped = guides.WithGuide(handle, guides.PURCHASES)

    await wrapped(ctx, _Message(text, button))  # type: ignore[arg-type]  # a stand-in for the real context

    assert ctx.replies == ([guides.PURCHASES.card] if answered else [])
    assert handled == ([] if answered else ["module"])
