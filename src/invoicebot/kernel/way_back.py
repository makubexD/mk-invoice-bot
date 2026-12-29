"""Where an idle focus was and how to pick it up again (R-K47): a module's port and the fallback."""

from __future__ import annotations

import logging
from collections.abc import Awaitable, Callable, Mapping
from typing import Any

from psycopg import AsyncConnection

from invoicebot.kernel.registry import AREA_TITLES, Focus, Module, WayBack, WayBackFn
from invoicebot.kernel.texts_es import BACK_COMMAND, BACK_MENU
from invoicebot.logging import error_where

logger = logging.getLogger(__name__)

#: The most buttons a message carries on a channel.
MAX_BUTTONS = 3


def fallback(module: Module, texts: Mapping[str, str]) -> WayBack:
    """The module's title and its first command: all the kernel knows of a step nobody described."""
    title = AREA_TITLES.get(module.area, module.title)
    command = module.commands[0].name if module.commands else None
    back = texts[BACK_COMMAND].format(command=command) if command else texts[BACK_MENU]
    return WayBack(place=title, back=back)


async def way_back(
    conn: AsyncConnection[Any], module: Module, focus: Focus, texts: Mapping[str, str]
) -> WayBack:
    """Ask the module for the way back; the fallback when it says nothing or fails (R-K14).

    A failing module costs the person a plainer message, never the warning or the close, and its half
    transaction is rolled back.
    """
    if module.way_back is None:
        return fallback(module, texts)
    try:
        async with conn.transaction():
            given = await module.way_back(conn, focus, texts)
    except Exception as exc:  # R-K14: a module failure is contained here
        logger.error(
            "ERP module %s failed to give its way back",
            module.name,
            extra={"erp_module": module.name, "error_type": type(exc).__name__, "where": error_where(exc)},
        )
        return fallback(module, texts)
    if given is None:
        return fallback(module, texts)
    return WayBack(given.place, given.back, given.buttons[:MAX_BUTTONS])


def by_step(places: Mapping[str, str], default: str, command: str | None) -> WayBackFn:
    """A module's port from a table: the text id of the place for each step, ``default`` for any other.

    ``command`` reopens the module's home; None (a module with no command) says to open the Menú.
    Texts are the module's catalog ids, so the owner can reword them (R-A6).
    """

    async def give(_conn: AsyncConnection[Any], focus: Focus, texts: Mapping[str, str]) -> WayBack | None:
        place = texts[places.get(focus.step, default)]
        back = texts[BACK_COMMAND].format(command=command) if command else texts[BACK_MENU]
        return WayBack(place=place, back=back)

    return give


#: What a module adds to a step's table way back when the step has a record: None keeps the table's.
type RecordFn = Callable[[AsyncConnection[Any], Focus, Mapping[str, str], WayBack], Awaitable[WayBack | None]]


def with_record(table: WayBackFn, record: RecordFn) -> WayBackFn:
    """A module's port: ``table``'s way back, replaced by ``record``'s when the focus names a record (R-K47).

    ``record`` is read only and gets the table's answer to build on; a record that is gone, or a step
    with none, gives None and the table stands.
    """

    async def give(conn: AsyncConnection[Any], focus: Focus, texts: Mapping[str, str]) -> WayBack | None:
        plain = await table(conn, focus, texts)
        if plain is None:
            return None
        return await record(conn, focus, texts, plain) or plain

    return give
