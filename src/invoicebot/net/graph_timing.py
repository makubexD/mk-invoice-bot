"""Logs each outbound Microsoft Graph call's duration, with no ids or tokens (D228)."""

from __future__ import annotations

import logging
import time
from collections.abc import AsyncIterator
from typing import cast

import httpx

logger = logging.getLogger(__name__)

GRAPH_HOST = "graph.microsoft.com"
_KEPT_SEGMENTS = frozenset({"", "v1.0", "beta"})
_DRIVE_ROOT = "root:"


def path_template(path: str) -> str:
    """Replace every id-like segment of a URL path with ``{id}``.

    A drive path (``root:/A/B/x.pdf:``) is user data, so every segment after ``root:``
    up to and including the one that closes it with ``:`` becomes ``{id}``.

    Args:
        path: The URL path, without the query string.

    Returns:
        The path with only empty, version and purely alphabetic segments kept.
    """
    parts: list[str] = []
    in_drive_path = False
    for segment in path.split("/"):
        if in_drive_path:
            parts.append("{id}")
            in_drive_path = not segment.endswith(":")
        elif segment in _KEPT_SEGMENTS or (segment.isascii() and segment.isalpha()):
            parts.append(segment)
        elif segment == _DRIVE_ROOT:
            parts.append(segment)
            in_drive_path = True
        else:
            parts.append("{id}")
    return "/".join(parts)


class _TimedStream(httpx.AsyncByteStream):
    """A response stream that logs the call once, when it is closed."""

    def __init__(
        self, stream: httpx.AsyncByteStream, request: httpx.Request, status: int, started: float
    ) -> None:
        self._stream = stream
        self._request = request
        self._status = status
        self._started = started
        self._logged = False

    async def __aiter__(self) -> AsyncIterator[bytes]:
        async for chunk in self._stream:
            yield chunk

    async def aclose(self) -> None:
        """Close the wrapped stream, then log the full call's duration once."""
        try:
            await self._stream.aclose()
        finally:
            if not self._logged:
                self._logged = True
                _log(self._request, self._status, self._started)


def _log(request: httpx.Request, status: int, started: float) -> None:
    """Log the call's duration, at INFO for Graph and DEBUG for any other host."""
    is_graph = request.url.host == GRAPH_HOST
    logger.log(
        logging.INFO if is_graph else logging.DEBUG,
        "graph call",
        extra={
            "method": request.method,
            "host": request.url.host,
            "path": path_template(request.url.path) if is_graph else "-",
            "status": status,
            "duration_ms": int((time.perf_counter() - started) * 1000),
        },
    )


class TimingTransport(httpx.AsyncBaseTransport):
    """Wraps a transport and logs each call's duration, body included (D228)."""

    def __init__(self, inner: httpx.AsyncBaseTransport) -> None:
        self._inner = inner

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        """Send the request; the call is logged when the response stream closes."""
        started = time.perf_counter()
        response = await self._inner.handle_async_request(request)
        stream = cast(httpx.AsyncByteStream, response.stream)  # an async transport returns an async stream
        response.stream = _TimedStream(stream, request, response.status_code, started)
        return response

    async def aclose(self) -> None:
        """Close the wrapped transport."""
        await self._inner.aclose()
