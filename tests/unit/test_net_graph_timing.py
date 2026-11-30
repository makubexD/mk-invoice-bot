"""Tests for the Graph call timing hook (D228)."""

from __future__ import annotations

import logging
from collections.abc import AsyncIterator

import httpx
import pytest

from invoicebot.net.graph_timing import TimingTransport, path_template

LOGGER_NAME = "invoicebot.net.graph_timing"


def _records(caplog: pytest.LogCaptureFixture) -> list[logging.LogRecord]:
    return [r for r in caplog.records if r.name == LOGGER_NAME]


async def _body() -> AsyncIterator[bytes]:
    yield b"abc"
    yield b"def"


def _unread(status: int) -> httpx.Response:
    """A response whose body is still on the wire, as a real transport returns it."""
    return httpx.Response(status, content=_body())


async def _call(method: str, url: str, status: int) -> None:
    inner = httpx.MockTransport(lambda request: _unread(status))
    async with httpx.AsyncClient(transport=TimingTransport(inner)) as client:
        await client.request(method, url)


def test_path_template_replaces_item_id() -> None:
    """D228: an item id segment becomes ``{id}``."""
    assert (
        path_template("/v1.0/me/drive/items/01ABCDEF2GHIJ/children") == "/v1.0/me/drive/items/{id}/children"
    )


def test_path_template_replaces_path_addressed_segments() -> None:
    """D228: folder names and colon segments become ``{id}``."""
    assert (
        path_template("/v1.0/me/drive/root:/Facturas/2026:/children")
        == "/v1.0/me/drive/root:/{id}/{id}/children"
    )


def test_path_template_hides_drive_folder_and_file_names() -> None:
    """D228: every segment from ``root:`` to the closing ``:`` becomes ``{id}``."""
    assert (
        path_template("/v1.0/me/drive/root:/Reembolsos/Acme/x.pdf:/content")
        == "/v1.0/me/drive/root:/{id}/{id}/{id}/content"
    )
    assert path_template("/v1.0/me/drive/root:/A:/children") == "/v1.0/me/drive/root:/{id}/children"


def test_path_template_keeps_plain_path() -> None:
    """D228: a path of letters and the version is unchanged."""
    assert path_template("/v1.0/me/sendMail") == "/v1.0/me/sendMail"


async def test_graph_call_logged_at_info_without_ids(caplog: pytest.LogCaptureFixture) -> None:
    """D228: a Graph call logs one INFO record with a templated path and no query or id."""
    caplog.set_level(logging.DEBUG, logger=LOGGER_NAME)
    await _call("GET", "https://graph.microsoft.com/v1.0/me/drive/items/01X9?select=id", 201)
    records = _records(caplog)
    assert len(records) == 1
    record = records[0]
    assert record.levelno == logging.INFO
    assert record.getMessage() == "graph call"
    assert record.__dict__["method"] == "GET"
    assert record.__dict__["host"] == "graph.microsoft.com"
    assert record.__dict__["path"] == "/v1.0/me/drive/items/{id}"
    assert record.__dict__["status"] == 201
    duration = record.__dict__["duration_ms"]
    assert isinstance(duration, int)
    assert duration >= 0
    fields = [
        record.getMessage(),
        *(str(record.__dict__[k]) for k in ("method", "host", "path", "status", "duration_ms")),
    ]
    for text in fields:
        assert "select=" not in text
        assert "01X9" not in text


async def test_other_host_logged_at_debug_without_path(caplog: pytest.LogCaptureFixture) -> None:
    """D228: a non-Graph host logs one DEBUG record with path ``-``."""
    caplog.set_level(logging.DEBUG, logger=LOGGER_NAME)
    await _call("PUT", "https://api.onedrive.com/up/abc", 200)
    records = _records(caplog)
    assert len(records) == 1
    assert records[0].levelno == logging.DEBUG
    assert records[0].__dict__["path"] == "-"


async def test_call_is_logged_once_after_the_body_is_read(caplog: pytest.LogCaptureFixture) -> None:
    """D228: the duration covers the body, and the line has the status."""
    caplog.set_level(logging.DEBUG, logger=LOGGER_NAME)
    await _call("GET", "https://graph.microsoft.com/v1.0/me/drive/items/01X9/content", 200)
    records = _records(caplog)
    assert len(records) == 1
    assert records[0].__dict__["status"] == 200
    assert records[0].__dict__["path"] == "/v1.0/me/drive/items/{id}/content"


async def test_streamed_call_is_logged_when_the_stream_closes(caplog: pytest.LogCaptureFixture) -> None:
    """D228: a streamed download logs on close, not before, and only once."""
    caplog.set_level(logging.DEBUG, logger=LOGGER_NAME)
    inner = httpx.MockTransport(lambda request: _unread(200))
    async with (
        httpx.AsyncClient(transport=TimingTransport(inner)) as client,
        client.stream("GET", "https://graph.microsoft.com/v1.0/me/drive/items/01X9/content") as resp,
    ):
        assert _records(caplog) == []
        async for _chunk in resp.aiter_bytes():
            break
        assert _records(caplog) == []
    records = _records(caplog)
    assert len(records) == 1
    assert records[0].__dict__["status"] == 200
