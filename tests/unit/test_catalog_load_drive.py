"""The read-only Drive reader of the catalog's first load (R-C23)."""

from __future__ import annotations

import json
from collections.abc import Callable

import httpx
import pytest

from invoicebot.catalog_load.drive import (
    FOLDER_MIME,
    MAX_DEPTH,
    RETRIES,
    XLSX_MIME,
    DriveReader,
    TooLarge,
)
from invoicebot.sinks.google_api import GoogleError, GoogleTransient

ROOT = "root-folder-id"
PRIVATE_FILE = "Facturas de Cliente Secreto"
MIB = 1024 * 1024


class _Tokens:
    async def token(self) -> str:
        return "tok-demo"


def _folder(drive_id: str, name: str) -> dict[str, str]:
    return {"id": drive_id, "name": name, "mimeType": FOLDER_MIME}


def _file(drive_id: str, name: str, size: int | None = 10) -> dict[str, str]:
    found = {"id": drive_id, "name": name, "mimeType": "application/xml"}
    return found if size is None else {**found, "size": str(size)}


class _Drive:
    """A scripted Drive: children by folder id, with every request kept."""

    def __init__(self, tree: dict[str, list[dict[str, str]]] | None = None) -> None:
        self.tree = tree or {}
        self.requests: list[httpx.Request] = []
        self.slept: list[float] = []

    def handler(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        query = request.url.params.get("q", "")
        parent = query.split("'")[1] if query else ""
        return httpx.Response(200, json={"files": self.tree.get(parent, [])})

    def reader(self, handler: Callable[[httpx.Request], httpx.Response] | None = None) -> DriveReader:
        client = httpx.AsyncClient(transport=httpx.MockTransport(handler or self.handler))

        async def sleep(seconds: float) -> None:
            self.slept.append(seconds)

        return DriveReader(client, _Tokens(), 5.0, account="demo", sleep=sleep)


async def test_two_pages_of_a_listing_are_joined() -> None:
    """R-C23: a listing follows nextPageToken until there is none."""
    drive = _Drive()

    def handler(request: httpx.Request) -> httpx.Response:
        drive.requests.append(request)
        if request.url.params.get("pageToken") is None:
            return httpx.Response(
                200, json={"files": [_file("file-id-0001", "a.xml")], "nextPageToken": "p2"}
            )
        return httpx.Response(200, json={"files": [_file("file-id-0002", "b.xml", None)]})

    found = await drive.reader(handler).children(ROOT)

    assert [(entry.name, entry.size) for entry in found] == [("a.xml", 10), ("b.xml", None)]
    assert drive.requests[1].url.params["pageToken"] == "p2"


async def test_a_listing_asks_for_shared_drives_and_untrashed_children() -> None:
    """R-C23: the query names the parent, skips the trash and covers shared drives."""
    drive = _Drive()

    await drive.reader().children(ROOT)

    params = drive.requests[0].url.params
    assert params["q"] == f"'{ROOT}' in parents and trashed=false"
    assert (params["supportsAllDrives"], params["includeItemsFromAllDrives"]) == ("true", "true")


async def test_a_nested_path_is_resolved_by_names() -> None:
    """R-C23: resolve walks the names, one listing per level."""
    drive = _Drive(
        {
            ROOT: [_folder("folder-id-2023", "2023"), _folder("folder-id-2024", "2024")],
            "folder-id-2024": [_folder("folder-id-xml1", "XML")],
        }
    )

    assert await drive.reader().resolve(ROOT, ["2024", "XML"]) == "folder-id-xml1"


async def test_a_missing_name_resolves_to_none() -> None:
    """R-C23: a path that is not there is None, not an error."""
    drive = _Drive({ROOT: [_folder("folder-id-2024", "2024")]})

    assert await drive.reader().resolve(ROOT, ["2025"]) is None


async def test_walk_yields_files_depth_first_by_name() -> None:
    """R-C23: files come in name order, a folder's files where the folder sorts."""
    drive = _Drive(
        {
            ROOT: [
                _file("file-id-0003", "c.xml"),
                _folder("folder-id-b", "b"),
                _file("file-id-0001", "a.xml"),
            ],
            "folder-id-b": [_file("file-id-0002", "z.xml")],
        }
    )

    names = [entry.name async for entry in drive.reader().walk(ROOT)]

    assert names == ["a.xml", "z.xml", "c.xml"]


async def test_walk_stops_at_the_depth_limit() -> None:
    """R-C23: a tree deeper than MAX_DEPTH levels is not followed past it."""
    tree = {
        f"folder-id-{n:03}": [_folder(f"folder-id-{n + 1:03}", "d"), _file(f"file-id-{n:04}", "f")]
        for n in range(20)
    }
    drive = _Drive(tree)

    found = [entry async for entry in drive.reader().walk("folder-id-000")]

    assert len(found) == MAX_DEPTH


@pytest.mark.parametrize("bad", ["", "short", "has space in it", "x'; drop", "a" * 201, "id/../../etc"])
async def test_a_bad_id_is_refused_with_no_request(bad: str) -> None:
    """R-9.16: an id outside the Drive alphabet never reaches a query or a path."""
    drive = _Drive()

    with pytest.raises(ValueError, match="not a Drive id") as caught:
        await drive.reader().children(bad)

    assert str(caught.value) == "not a Drive id"
    assert drive.requests == []


@pytest.mark.parametrize("call", ["download", "export_xlsx"])
async def test_a_bad_file_id_is_refused_with_no_request(call: str) -> None:
    """R-9.16: the same check guards a download and an export."""
    drive = _Drive()

    with pytest.raises(ValueError, match="not a Drive id"):
        await getattr(drive.reader(), call)("../bad", MIB)

    assert drive.requests == []


async def test_a_403_is_a_google_error_with_the_status_and_no_name() -> None:
    """R-9.16: the error text holds the status only."""
    drive = _Drive()

    def refuse(request: httpx.Request) -> httpx.Response:
        return httpx.Response(403, json={"error": {"message": PRIVATE_FILE}})

    with pytest.raises(GoogleError, match="403") as caught:
        await drive.reader(refuse).children(ROOT)

    assert PRIVATE_FILE not in str(caught.value)
    assert not isinstance(caught.value, GoogleTransient)


async def test_a_download_over_the_cap_is_too_large() -> None:
    """R-C23: a file over the cap raises TooLarge and the name is not in it."""
    drive = _Drive()

    def big(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, content=b"x" * (MIB + 1))

    with pytest.raises(TooLarge) as caught:
        await drive.reader(big).download("file-id-0001", MIB)

    assert PRIVATE_FILE not in str(caught.value)


async def test_a_download_within_the_cap_returns_its_bytes() -> None:
    """R-C23: alt=media, shared drives on, the bytes as sent."""
    drive = _Drive()

    def small(request: httpx.Request) -> httpx.Response:
        drive.requests.append(request)
        return httpx.Response(200, content=b"<xml/>")

    data = await drive.reader(small).download("file-id-0001", MIB)

    assert data == b"<xml/>"
    assert drive.requests[0].url.path.endswith("/files/file-id-0001")
    assert drive.requests[0].url.params["alt"] == "media"


async def test_the_export_asks_for_the_xlsx_mime_type() -> None:
    """R-C23: a Google Sheet is exported as xlsx."""
    drive = _Drive()

    def sheet(request: httpx.Request) -> httpx.Response:
        drive.requests.append(request)
        return httpx.Response(200, content=b"PK")

    await drive.reader(sheet).export_xlsx("file-id-0001", MIB)

    assert drive.requests[0].url.path.endswith("/files/file-id-0001/export")
    assert drive.requests[0].url.params["mimeType"] == XLSX_MIME


async def test_every_request_is_a_get_with_the_bearer_token() -> None:
    """R-C23: the reader holds no write path; each call carries the token."""
    drive = _Drive({ROOT: [_file("file-id-0001", "a.xml")]})
    reader = drive.reader()

    await reader.children(ROOT)
    await reader.download("file-id-0001", MIB)

    assert {request.method for request in drive.requests} == {"GET"}
    assert {request.headers["Authorization"] for request in drive.requests} == {"Bearer tok-demo"}


async def test_a_503_is_retried_with_a_growing_wait_then_succeeds() -> None:
    """R-6.4: a 5xx is tried again, the wait doubling as queue/retry.py does."""
    drive = _Drive()
    answers = iter([503, 429, 200])

    def flaky(request: httpx.Request) -> httpx.Response:
        status = next(answers)
        return httpx.Response(status, json={"files": []})

    assert await drive.reader(flaky).children(ROOT) == []
    assert drive.slept == [120.0, 240.0]


async def test_a_5xx_that_never_clears_raises_after_the_retries() -> None:
    """R-6.4: after RETRIES more tries the transient error is raised."""
    drive = _Drive()
    calls: list[int] = []

    def down(request: httpx.Request) -> httpx.Response:
        calls.append(1)
        return httpx.Response(500, content=json.dumps({"error": PRIVATE_FILE}).encode())

    with pytest.raises(GoogleTransient, match="500") as caught:
        await drive.reader(down).children(ROOT)

    assert len(calls) == RETRIES + 1
    assert PRIVATE_FILE not in str(caught.value)


async def test_an_unusable_listing_is_a_google_error() -> None:
    """R-6.4: a listing that is not a files list raises, with no status."""
    drive = _Drive()

    def odd(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"files": "nope"})

    with pytest.raises(GoogleError, match="unusable"):
        await drive.reader(odd).children(ROOT)
