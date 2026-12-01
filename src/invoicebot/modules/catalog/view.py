"""What every catalog screen sends: its rows, its heading and names cut to the channel limits (R-C22)."""

from __future__ import annotations

from collections.abc import Sequence
from typing import Final

from invoicebot.channels.base import Button
from invoicebot.modules.catalog import texts_es
from invoicebot.modules.catalog.format import row_title
from invoicebot.modules.catalog.handler import CatalogContext

#: A name inside a message is cut here, so a page of them stays under 1024 characters.
_LINE_MAX_CHARS: Final = 100


async def show(
    ctx: CatalogContext,
    text_id: str,
    rows: Sequence[Button] = (),
    *,
    record: str = texts_es.TITLE,
    **values: object,
) -> None:
    """Reply with a catalog text under ``Admin · {record}``."""
    await ctx.reply(text_id, buttons=tuple(rows), record=record, **values)


def button(button_id: str, title: str) -> Button:
    """Return a button or list row, its title cut to fit."""
    return Button(id=button_id, title=row_title(title))


def back(target: str) -> Button:
    """Return the "Volver" row to ``target``."""
    return button(target, texts_es.BACK)


def clip(text: str) -> str:
    """Return ``text`` short enough to sit in a message line."""
    return text if len(text) <= _LINE_MAX_CHARS else text[: _LINE_MAX_CHARS - 1] + "…"
