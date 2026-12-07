"""Perunio's state in ``kv``: the skip flag after a block and the low-credit marker (R-S13, E-D020).

Each is set once per event: ``skip`` and ``put_new`` say whether the caller was the one that set it,
so only that caller sends the admin notice. This module depends on ``store.kv`` and ``sunat.port`` only.
"""

from __future__ import annotations

import json
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any, Literal, cast, get_args

from psycopg import AsyncConnection

from invoicebot.store import kv
from invoicebot.sunat.port import BlockKind

#: The ``kv`` key of the skip flag, holding ``{"kind", "at"}`` (R-S13).
SKIP_KEY = "perunio.skipped"
#: The ``kv`` key of the low-credit marker: the reading that sent the notice (R-S13).
LOW_KEY = "perunio.low_notice"
#: The default ``sunat.perunio_low_credits`` (R-S13).
DEFAULT_LOW_CREDITS = 20

type Notify = Callable[[AsyncConnection[Any], PerunioEvent], Awaitable[None]]


@dataclass(frozen=True)
class PerunioEvent:
    """One thing the admin is told about Perunio (R-S13)."""

    kind: Literal["low_credits", "quota", "auth", "changed"]
    credits: int | None = None
    threshold: int | None = None


@dataclass(frozen=True)
class PerunioNotices:
    """Where Perunio events go, and the credit level that raises the low-credit one (R-S13)."""

    notify: Notify
    low_credits: int = DEFAULT_LOW_CREDITS


async def skipped(conn: AsyncConnection[Any]) -> BlockKind | None:
    """Return the block that stops Perunio calls, or None when none does.

    Raises:
        ValueError: the stored value is not a skip record the module wrote.
    """
    raw = await kv.get(conn, SKIP_KEY)
    if raw is None:
        return None
    data = json.loads(raw)
    kind = data.get("kind") if isinstance(data, dict) else None
    if kind not in get_args(BlockKind):
        raise ValueError(f"malformed {SKIP_KEY} value")
    return cast(BlockKind, kind)


async def skip(conn: AsyncConnection[Any], kind: BlockKind) -> bool:
    """Stop Perunio calls because of ``kind``; True only for the call that set the flag (R-S13)."""
    cur = await conn.execute("SELECT now()")
    row = await cur.fetchone()
    if row is None:
        raise RuntimeError("SELECT now() returned no row")
    value = json.dumps({"kind": kind, "at": row[0].isoformat()})
    return await kv.put_new(conn, SKIP_KEY, value, None)


async def unskip(conn: AsyncConnection[Any]) -> bool:
    """Allow Perunio calls again; True when a flag was set (R-S13)."""
    cur = await conn.execute("DELETE FROM kv WHERE key = %s", (SKIP_KEY,))
    return cur.rowcount == 1


async def low_notice(conn: AsyncConnection[Any]) -> int | None:
    """Return the credit reading that sent the low-credit notice, or None when none is pending."""
    raw = await kv.get(conn, LOW_KEY)
    return None if raw is None else int(raw)


async def set_low_notice(conn: AsyncConnection[Any], credits_left: int) -> None:
    """Remember the reading that sent the low-credit notice (R-S13)."""
    await kv.put(conn, LOW_KEY, str(credits_left), None)


async def clear_low_notice(conn: AsyncConnection[Any]) -> None:
    """Forget the low-credit notice, so the next low reading sends it again (R-S13)."""
    await kv.delete(conn, LOW_KEY)
