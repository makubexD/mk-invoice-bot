"""R-G2, R-G10: the read-only Drive walker, on a mock transport."""

from __future__ import annotations

from collections.abc import Callable

import httpx
import pytest

from invoicebot.erp_google.drive_walk import WalkedFile, walk
from invoicebot.sinks.google_api import GoogleError
from invoicebot.sinks.google_drive import FOLDER_MIME

pytestmark = pytest.mark.asyncio

Respond = Callable[[httpx.Request], httpx.Response]


class _Tokens:
    async def token(self) -> str:
        return "synthetic-token"


async def _walk(respond: Respond) -> list[WalkedFile]:
    """Collect the walker's files into a list."""
    http = httpx.AsyncClient(transport=httpx.MockTransport(respond))
    return [found async for found in walk(http, _Tokens(), "synthetic-google", "root")]


async def test_walk_follows_the_next_page() -> None:
    """R-G2: every file of a folder counts, however many pages Drive uses."""

    def respond(request: httpx.Request) -> httpx.Response:
        assert request.url.params["q"] == "'root' in parents and trashed = false"
        assert request.url.params["fields"] == "nextPageToken,files(id,name,mimeType,modifiedTime,size)"
        if "pageToken" not in request.url.params:
            return httpx.Response(
                200,
                json={
                    "files": [
                        {
                            "id": "synthetic-f1",
                            "name": "Factura_F005-3500.pdf",
                            "mimeType": "application/pdf",
                            "modifiedTime": "2024-01-02T03:04:05.000Z",
                            "size": "1234",
                        }
                    ],
                    "nextPageToken": "2",
                },
            )
        return httpx.Response(
            200,
            json={
                "files": [
                    {
                        "id": "synthetic-f2",
                        "name": "scan 001.pdf",
                        "mimeType": "application/pdf",
                        "modifiedTime": "2024-01-03T00:00:00.000Z",
                        "size": "99",
                    }
                ]
            },
        )

    assert await _walk(respond) == [
        WalkedFile("synthetic-f1", "Factura_F005-3500.pdf", "", "2024-01-02T03:04:05.000Z", 1234),
        WalkedFile("synthetic-f2", "scan 001.pdf", "", "2024-01-03T00:00:00.000Z", 99),
    ]


async def test_walk_recurses_into_subfolders() -> None:
    """R-G2: a file inside a subfolder carries the path from the root to its folder."""

    def respond(request: httpx.Request) -> httpx.Response:
        parent = request.url.params["q"].split("'")[1]
        if parent == "root":
            return httpx.Response(
                200,
                json={
                    "files": [
                        {"id": "synthetic-dir", "name": "2024", "mimeType": FOLDER_MIME},
                        {
                            "id": "synthetic-top",
                            "name": "top.pdf",
                            "mimeType": "application/pdf",
                            "modifiedTime": "2024-01-01T00:00:00.000Z",
                            "size": "10",
                        },
                    ]
                },
            )
        assert parent == "synthetic-dir"
        return httpx.Response(
            200,
            json={
                "files": [
                    {
                        "id": "synthetic-inner",
                        "name": "inner.pdf",
                        "mimeType": "application/pdf",
                        "modifiedTime": "2024-02-01T00:00:00.000Z",
                        "size": "20",
                    }
                ]
            },
        )

    assert await _walk(respond) == [
        WalkedFile("synthetic-inner", "inner.pdf", "2024", "2024-02-01T00:00:00.000Z", 20),
        WalkedFile("synthetic-top", "top.pdf", "", "2024-01-01T00:00:00.000Z", 10),
    ]


async def test_walk_stores_none_for_a_missing_size_or_date() -> None:
    """R-G2: a file without size keeps its date; a missing modifiedTime is stored as None."""

    def respond(_: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "files": [
                    {
                        "id": "synthetic-doc",
                        "name": "nota",
                        "mimeType": "application/vnd.google-apps.document",
                        "modifiedTime": "2024-03-01T00:00:00.000Z",
                    },
                    {"id": "synthetic-old", "name": "viejo.pdf", "mimeType": "application/pdf", "size": "5"},
                ]
            },
        )

    assert await _walk(respond) == [
        WalkedFile("synthetic-doc", "nota", "", "2024-03-01T00:00:00.000Z", None),
        WalkedFile("synthetic-old", "viejo.pdf", "", None, 5),
    ]


async def test_walk_sends_only_get_requests() -> None:
    """R-G10: the walk never changes anything in Drive."""
    methods: list[str] = []

    def respond(request: httpx.Request) -> httpx.Response:
        methods.append(request.method)
        if "root" in request.url.params["q"]:
            return httpx.Response(
                200, json={"files": [{"id": "synthetic-dir", "name": "EECC", "mimeType": FOLDER_MIME}]}
            )
        return httpx.Response(
            200,
            json={
                "files": [
                    {
                        "id": "synthetic-f1",
                        "name": "a.pdf",
                        "mimeType": "application/pdf",
                        "size": "1",
                    }
                ]
            },
        )

    walked = await _walk(respond)

    assert len(walked) == 1
    assert methods == ["GET", "GET"]


async def test_walk_records_every_entered_folder() -> None:
    """R-G2: the entered set holds the root and every folder the walk descends into."""

    def respond(request: httpx.Request) -> httpx.Response:
        parent = request.url.params["q"].split("'")[1]
        if parent == "root":
            return httpx.Response(
                200,
                json={"files": [{"id": "synthetic-sub", "name": "2024", "mimeType": FOLDER_MIME}]},
            )
        if parent == "synthetic-sub":
            return httpx.Response(
                200,
                json={"files": [{"id": "synthetic-subsub", "name": "enero", "mimeType": FOLDER_MIME}]},
            )
        assert parent == "synthetic-subsub"
        return httpx.Response(200, json={"files": []})

    http = httpx.AsyncClient(transport=httpx.MockTransport(respond))
    entered: set[str] = set()
    assert [found async for found in walk(http, _Tokens(), "synthetic-google", "root", entered=entered)] == []
    assert entered == {"root", "synthetic-sub", "synthetic-subsub"}


async def test_walk_stops_on_a_repeated_next_page_token() -> None:
    """R-G2: a nextPageToken seen before is a GoogleError, not an endless loop."""

    def respond(_: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "files": [
                    {
                        "id": "synthetic-f1",
                        "name": "a.pdf",
                        "mimeType": "application/pdf",
                        "size": "1",
                    }
                ],
                "nextPageToken": "same-token",
            },
        )

    with pytest.raises(GoogleError):
        await _walk(respond)
