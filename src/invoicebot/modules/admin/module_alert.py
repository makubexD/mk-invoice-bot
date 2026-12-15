"""What the admins are told at start: a module that did not start (R-A29), options that do nothing."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any, Final

from psycopg import AsyncConnection

from invoicebot.kernel.registry import ModuleProblem
from invoicebot.kernel.text_store import stored_texts
from invoicebot.kernel.texts import LiveTexts
from invoicebot.modules.admin.module_screens import why_text
from invoicebot.modules.admin.texts_es import ADMIN_CATALOG

#: Config options that are accepted and have no effect.
CONFIG_UNUSED_TEXT: Final = "AD-816"


async def _texts(conn: AsyncConnection[Any]) -> LiveTexts:
    """The admin texts, in the words changed under Mensajes."""
    texts = LiveTexts((ADMIN_CATALOG,))
    texts.load([row for row in await stored_texts(conn) if row.text_id in texts])
    return texts


async def config_unused_line(conn: AsyncConnection[Any], paths: str) -> str:
    """Return AD-816 naming the config keys in ``paths``."""
    return (await _texts(conn))[CONFIG_UNUSED_TEXT].format(options=paths)


async def off_lines(
    conn: AsyncConnection[Any], off: Mapping[str, ModuleProblem]
) -> dict[str, tuple[str, str]]:
    """Return each module of ``off`` with its card's text id and line, in the words changed under Mensajes."""
    texts = await _texts(conn)
    lines: dict[str, tuple[str, str]] = {}
    for name, problem in off.items():
        text_id, values = why_text(texts, name, problem)
        lines[name] = (text_id, texts[text_id].format(**values))
    return lines
