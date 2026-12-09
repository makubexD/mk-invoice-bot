"""A read-only reader of a Google Drive folder tree, for the catalog's first load (R-C23).

It only sends GET requests and holds no write scope. Every failure carries the HTTP status and nothing
else: never a URL, a file name or a body (R-9.16). The folder and file ids it is given are checked before
they reach a query or a path.
"""

from __future__ import annotations

import asyncio
import re
from collections.abc import AsyncIterator, Awaitable, Callable, Sequence
from dataclasses import dataclass
from typing import Final

import httpx

from invoicebot.queue.retry import backoff_minutes
from invoicebot.sinks.base import TokenSource
from invoicebot.sinks.google_api import (
    GoogleError,
    GoogleTransient,
    auth_headers,
    json_object,
    raise_google_error,
)

DRIVE_URL: Final = "https://www.googleapis.com/drive/v3"
FOLDER_MIME: Final = "application/vnd.google-apps.folder"
XLSX_MIME: Final = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
MAX_DEPTH: Final = 8
#: How many times a 429 or 5xx is tried again before it raises.
RETRIES: Final = 3
_SECONDS_PER_MINUTE: Final = 60
_PAGE_SIZE: Final = 1000
#: A folder page is a small JSON document; anything bigger is not Drive talking.
_LISTING_MAX_BYTES: Final = 4 * 1024 * 1024
_ID = re.compile(r"[A-Za-z0-9_-]{10,200}")
_FIELDS: Final = "nextPageToken,files(id,name,mimeType,size)"


class TooLarge(Exception):
    """A file is over the byte cap; it is not read (R-9.16: no name)."""


@dataclass(frozen=True)
class DriveEntry:
    """One file or folder of a listing; ``size`` is None for a Google Sheet or a folder."""

    id: str
    name: str
    mime_type: str
    size: int | None

    @property
    def is_folder(self) -> bool:
        """Whether the entry is a folder."""
        return self.mime_type == FOLDER_MIME


def _checked(drive_id: str) -> str:
    """Return ``drive_id`` if it is shaped like a Drive id; it then holds nothing that could alter a query.

    Raises:
        ValueError: it is not.
    """
    if not _ID.fullmatch(drive_id):
        raise ValueError("not a Drive id")
    return drive_id


def _entry(item: object) -> DriveEntry:
    if not isinstance(item, dict):
        raise GoogleError()
    drive_id, name, mime, size = item.get("id"), item.get("name"), item.get("mimeType"), item.get("size")
    if not (isinstance(drive_id, str) and isinstance(name, str) and isinstance(mime, str)):
        raise GoogleError()
    if size is not None and not (isinstance(size, str) and size.isdecimal()):
        raise GoogleError()
    return DriveEntry(drive_id, name, mime, None if size is None else int(size))


class DriveReader:
    """One Google account's Drive, read through an injected HTTP client.

    ``sleep`` waits between retries; a test passes one that returns at once.
    """

    def __init__(
        self,
        http: httpx.AsyncClient,
        tokens: TokenSource,
        timeout_s: float,
        *,
        account: str,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    ) -> None:
        self._http = http
        self._tokens = tokens
        self._timeout_s = timeout_s
        self._account = account
        self._sleep = sleep

    async def children(self, folder_id: str) -> list[DriveEntry]:
        """Return everything directly in the folder, following every page of the listing.

        Raises:
            ValueError: ``folder_id`` is not a Drive id.
            GoogleError: Drive refused, or answered with something unusable.
        """
        query = f"'{_checked(folder_id)}' in parents and trashed=false"
        entries: list[DriveEntry] = []
        page: str | None = None
        while True:
            params = {
                "q": query,
                "fields": _FIELDS,
                "pageSize": str(_PAGE_SIZE),
                "supportsAllDrives": "true",
                "includeItemsFromAllDrives": "true",
            }
            if page is not None:
                params["pageToken"] = page
            data = await self._fetch(f"{DRIVE_URL}/files", params, _LISTING_MAX_BYTES)
            # The bytes are Drive's own answer; wrapping them reuses the shared JSON check.
            body = json_object(httpx.Response(httpx.codes.OK, content=data))
            items = body.get("files")
            if not isinstance(items, list):
                raise GoogleError()
            entries.extend(_entry(item) for item in items)
            token = body.get("nextPageToken")
            if not isinstance(token, str):
                return entries
            page = token

    async def resolve(self, root_id: str, path: Sequence[str]) -> str | None:
        """Return the id of the folder at ``path`` under ``root_id``, or None when a name is not there."""
        current = root_id
        for name in path:
            folders = [
                entry for entry in await self.children(current) if entry.is_folder and entry.name == name
            ]
            if not folders:
                return None
            current = folders[0].id
        return current

    async def walk(
        self,
        folder_id: str,
        *,
        skip: frozenset[str] = frozenset(),
        on_skip: Callable[[DriveEntry], None] = lambda _entry: None,
        depth: int = 1,
    ) -> AsyncIterator[DriveEntry]:
        """Yield the files under the folder, depth first and by name, down to ``MAX_DEPTH`` levels.

        A folder whose name (trimmed, case-folded) is in ``skip`` is not entered; ``on_skip`` is told.
        """
        for entry in sorted(await self.children(folder_id), key=lambda found: found.name):
            if not entry.is_folder:
                yield entry
            elif entry.name.strip().casefold() in skip:
                on_skip(entry)
            elif depth < MAX_DEPTH:
                async for inner in self.walk(entry.id, skip=skip, on_skip=on_skip, depth=depth + 1):
                    yield inner

    async def download(self, file_id: str, max_bytes: int) -> bytes:
        """Return a binary file's bytes.

        Raises:
            ValueError: ``file_id`` is not a Drive id.
            TooLarge: the file is over ``max_bytes``.
            GoogleError: Drive refused.
        """
        params = {"alt": "media", "supportsAllDrives": "true"}
        return await self._fetch(f"{DRIVE_URL}/files/{_checked(file_id)}", params, max_bytes)

    async def export_xlsx(self, file_id: str, max_bytes: int) -> bytes:
        """Return a Google Sheet as an xlsx file.

        Raises:
            ValueError: ``file_id`` is not a Drive id.
            TooLarge: the export is over ``max_bytes``.
            GoogleError: Drive refused.
        """
        return await self._fetch(
            f"{DRIVE_URL}/files/{_checked(file_id)}/export", {"mimeType": XLSX_MIME}, max_bytes
        )

    async def _fetch(self, url: str, params: dict[str, str], max_bytes: int) -> bytes:
        """GET ``url``, trying again after a 429 or 5xx, and return at most ``max_bytes`` of body."""
        for attempt in range(1, RETRIES + 2):
            try:
                return await self._get_once(url, params, max_bytes)
            except GoogleTransient:
                if attempt > RETRIES:
                    raise
                await self._sleep(backoff_minutes(attempt) * _SECONDS_PER_MINUTE)
        raise AssertionError("unreachable: the last attempt returns or raises")

    async def _get_once(self, url: str, params: dict[str, str], max_bytes: int) -> bytes:
        headers = auth_headers(await self._tokens.token())
        async with self._http.stream(
            "GET", url, params=params, headers=headers, timeout=self._timeout_s
        ) as response:
            if not response.is_success:
                await response.aread()
                raise_google_error(response, self._account)
                raise GoogleError(response.status_code)
            body = bytearray()
            async for chunk in response.aiter_bytes():
                body.extend(chunk)
                if len(body) > max_bytes:
                    raise TooLarge(f"a file is over {max_bytes} bytes")
            return bytes(body)
