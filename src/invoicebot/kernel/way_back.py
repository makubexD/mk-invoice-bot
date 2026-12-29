"""Where an idle focus was and how to pick it up again (R-K47): a module's port and the fallback."""

from __future__ import annotations

import logging
from collections.abc import Mapping
from typing import Any

from psycopg import AsyncConnection

from invoicebot.kernel.registry import AREA_TITLES, Focus, Module, WayBack
from invoicebot.logging import error_where

logger = logging.getLogger(__name__)

#: The most buttons a message carries on a channel.
MAX_BUTTONS = 3


def fallback(module: Module) -> WayBack:
    """The module's title and its first command: all the kernel knows of a step nobody described."""
    title = AREA_TITLES.get(module.area, module.title)
    command = module.commands[0].name if module.commands else None
    return WayBack(place=title, back=f"escribe /{command}" if command else "abre el Menú")


async def way_back(
    conn: AsyncConnection[Any], module: Module, focus: Focus, texts: Mapping[str, str]
) -> WayBack:
    """Ask the module for the way back; the fallback when it says nothing or fails (R-K14).

    A failing module costs the person a plainer message, never the warning or the close, and its half
    transaction is rolled back.
    """
    if module.way_back is None:
        return fallback(module)
    try:
        async with conn.transaction():
            given = await module.way_back(conn, focus, texts)
    except Exception as exc:  # R-K14: a module failure is contained here
        logger.error(
            "ERP module %s failed to give its way back",
            module.name,
            extra={"erp_module": module.name, "error_type": type(exc).__name__, "where": error_where(exc)},
        )
        return fallback(module)
    if given is None:
        return fallback(module)
    return WayBack(given.place, given.back, given.buttons[:MAX_BUTTONS])
