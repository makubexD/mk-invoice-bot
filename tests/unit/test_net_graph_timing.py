"""Tests for the Graph call timing hook (D228)."""

from __future__ import annotations

import logging

import httpx
import pytest

from invoicebot.net.graph_timing import path_template, timing_hooks

LOGGER_NAME = "invoicebot.net.graph_timing"


def _records(caplog: pytest.LogCaptureFixture) -> list[logging.LogRecord]:
    return [r for r in caplog.records if r.name == LOGGER_NAME]


async def _call(method: str, url: str, status: int) -> None:
    transport = httpx.MockTransport(lambda request: httpx.Response(status))
    async with httpx.AsyncClient(event_hooks=timing_hooks(), transport=transport) as client:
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
        == "/v1.0/me/drive/{id}/Facturas/{id}/children"
    )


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
