"""Logs each outbound Microsoft Graph call's duration, with no ids or tokens (D228)."""

from __future__ import annotations

import logging
import time
from collections.abc import Awaitable, Callable

import httpx

logger = logging.getLogger(__name__)

GRAPH_HOST = "graph.microsoft.com"
_STARTED_KEY = "graph_started"
_KEPT_SEGMENTS = frozenset({"", "v1.0", "beta"})


def path_template(path: str) -> str:
    """Replace every id-like segment of a URL path with ``{id}``.

    Args:
        path: The URL path, without the query string.

    Returns:
        The path with only empty, version and purely alphabetic segments kept.
    """
    return "/".join(
        segment if segment in _KEPT_SEGMENTS or (segment.isascii() and segment.isalpha()) else "{id}"
        for segment in path.split("/")
    )


async def _start(request: httpx.Request) -> None:
    """Remember when the request left."""
    request.extensions[_STARTED_KEY] = time.perf_counter()


async def _log(response: httpx.Response) -> None:
    """Log the call's duration, at INFO for Graph and DEBUG for any other host."""
    request = response.request
    started = request.extensions.get(_STARTED_KEY)
    if started is None:
        return
    is_graph = request.url.host == GRAPH_HOST
    logger.log(
        logging.INFO if is_graph else logging.DEBUG,
        "graph call",
        extra={
            "method": request.method,
            "host": request.url.host,
            "path": path_template(request.url.path) if is_graph else "-",
            "status": response.status_code,
            "duration_ms": int((time.perf_counter() - started) * 1000),
        },
    )


def timing_hooks() -> dict[str, list[Callable[..., Awaitable[None]]]]:
    """Return httpx ``event_hooks`` that time each call."""
    return {"request": [_start], "response": [_log]}
