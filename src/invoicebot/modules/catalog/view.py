"""What every catalog screen sends: its rows, its heading and names cut to the channel limits (R-C22)."""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from datetime import datetime
from typing import Final

from invoicebot.channels.base import Button
from invoicebot.modules.catalog import ids, texts_es
from invoicebot.modules.catalog.format import row_title
from invoicebot.modules.catalog.handler import NEEDS, CatalogContext
from invoicebot.modules.catalog.rights import allowed

#: A name inside a message is cut here, so a page of them stays under 1024 characters.
_LINE_MAX_CHARS: Final = 100
#: A page number has at most this many digits; a longer one in a button id is forged.
_PAGE_DIGITS_MAX: Final = 4


async def show(
    ctx: CatalogContext,
    text_id: str,
    rows: Sequence[Button] = (),
    *,
    record: str | None = None,
    **values: object,
) -> None:
    """Reply with a catalog text under ``Catálogo``, or ``Catálogo · {record}``."""
    await ctx.reply(text_id, buttons=tuple(rows), record=record, **values)


def page_number(text: str) -> int:
    """Read a page number from a button id; the first page (0) unless it is 1 to 4 ASCII digits."""
    if text.isascii() and text.isdecimal() and len(text) <= _PAGE_DIGITS_MAX:
        return int(text)
    return 0


def button(button_id: str, title: str) -> Button:
    """Return a button or list row, its title cut to fit."""
    return Button(id=button_id, title=row_title(title))


def pressable(ctx: CatalogContext, screen: str) -> bool:
    """Return whether the viewer's areas allow pressing ``cat_<screen>``, as the press checks (R-C18)."""
    needs = NEEDS.get(("screen", screen))
    return needs is None or allowed(ctx.areas, needs)


def card_rows(ctx: CatalogContext, record: int, rows: Iterable[tuple[str, str]]) -> list[Button]:
    """Return a card's ``(screen, title)`` rows, leaving out those the viewer's areas refuse (R-C18)."""
    return [
        button(ids.button_id(name, record=record), ctx.texts[title])
        for name, title in rows
        if pressable(ctx, name)
    ]


def hide_row(
    ctx: CatalogContext, screen: str, record: int, title: str, hidden_at: datetime | None
) -> Button | None:
    """Return a card's hide row, or "Mostrar" when hidden (R-C16); None if the viewer may not hide."""
    if not pressable(ctx, screen):
        return None
    if hidden_at is None:
        return button(ids.button_id(screen, record=record), title)
    return button(ids.button_id(screen, "show", record), ctx.texts[texts_es.SHOW])


def back(ctx: CatalogContext, target: str) -> Button:
    """Return the "Volver" row to ``target``."""
    return button(target, ctx.texts[texts_es.BACK])


def clip(text: str) -> str:
    """Return ``text`` short enough to sit in a message line."""
    return text if len(text) <= _LINE_MAX_CHARS else text[: _LINE_MAX_CHARS - 1] + "…"
