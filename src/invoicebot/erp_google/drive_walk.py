"""Read-only walk of a Google Drive tree: every file under a folder, with its date and size.

Only GET requests are sent; nothing here creates, changes or deletes an entry (R-G10).
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from dataclasses import dataclass

import httpx

from invoicebot.erp_google import TIMEOUT_S, storage_errors
from invoicebot.sinks.base import TokenSource
from invoicebot.sinks.google_api import GoogleError, auth_headers, json_object, raise_google_error
from invoicebot.sinks.google_drive import DRIVE_URL, FOLDER_MIME, escape_query, read_id

#: Drive's largest page.
_PAGE_SIZE = "1000"
_FIELDS = "nextPageToken,files(id,name,mimeType,modifiedTime,size)"


@dataclass(frozen=True)
class WalkedFile:
    """One file under the walked root; ``folder_path`` is its folder relative to the root."""

    drive_id: str
    name: str
    folder_path: str
    modified_at: str | None
    size_bytes: int | None


@dataclass(frozen=True)
class _Listed:
    """One validated entry of a folder: a file or a subfolder."""

    drive_id: str
    name: str
    is_folder: bool
    modified_at: str | None
    size_bytes: int | None


def _size(raw: dict[str, object]) -> int | None:
    """Return the size in bytes, or None when Drive states none (R-G2)."""
    value = raw.get("size")
    if value is None:
        return None
    if isinstance(value, str) and value.isdecimal():
        return int(value)
    raise GoogleError()


def _listed(raw: object) -> _Listed:
    """Return one listed entry, refusing a shape Google should never send.

    shortcut: a missing ``modifiedTime`` is stored as None and shortcuts are listed as plain
    files, because the walk does not resolve them.
    """
    if not isinstance(raw, dict) or not isinstance(name := raw.get("name"), str):
        raise GoogleError()
    modified = raw.get("modifiedTime")
    if modified is not None and not isinstance(modified, str):
        raise GoogleError()
    return _Listed(
        drive_id=read_id(raw),
        name=name,
        is_folder=raw.get("mimeType") == FOLDER_MIME,
        modified_at=modified if isinstance(modified, str) and modified else None,
        size_bytes=_size(raw),
    )


async def _list(http: httpx.AsyncClient, tokens: TokenSource, account: str, parent_id: str) -> list[_Listed]:
    """Return every non-trashed entry of ``parent_id``, following ``nextPageToken``."""
    params = {
        "q": f"'{escape_query(parent_id)}' in parents and trashed = false",
        "fields": _FIELDS,
        "pageSize": _PAGE_SIZE,
        "spaces": "drive",
    }
    entries: list[_Listed] = []
    seen_tokens: set[str] = set()
    while True:
        async with storage_errors():
            response = await http.get(
                f"{DRIVE_URL}/files",
                params=params,
                headers=auth_headers(await tokens.token()),
                timeout=TIMEOUT_S,
            )
            raise_google_error(response, account)
            body = json_object(response)
            files = body.get("files")
            if not isinstance(files, list):
                raise GoogleError()
            entries.extend(_listed(raw) for raw in files)
        token = body.get("nextPageToken")
        if not isinstance(token, str) or not token:
            return entries
        if token in seen_tokens:
            raise GoogleError()
        seen_tokens.add(token)
        params["pageToken"] = token


async def _walk_folder(
    http: httpx.AsyncClient,
    tokens: TokenSource,
    account: str,
    folder_id: str,
    folder_path: str,
    *,
    entered: set[str] | None = None,
) -> AsyncIterator[WalkedFile]:
    """Yield the files of ``folder_id`` and its subfolders, depth first; records entered ids."""
    for entry in await _list(http, tokens, account, folder_id):
        if entry.is_folder:
            if entered is not None:
                entered.add(entry.drive_id)
            child_path = f"{folder_path}/{entry.name}" if folder_path else entry.name
            async for found in _walk_folder(
                http, tokens, account, entry.drive_id, child_path, entered=entered
            ):
                yield found
        else:
            yield WalkedFile(
                entry.drive_id,
                entry.name,
                folder_path,
                entry.modified_at,
                entry.size_bytes,
            )


async def walk(
    http: httpx.AsyncClient,
    tokens: TokenSource,
    account: str,
    root_id: str,
    *,
    entered: set[str] | None = None,
) -> AsyncIterator[WalkedFile]:
    """Yield every non-trashed file under ``root_id``, recursing into folders (R-G2), recording entered ids.

    ``folder_path`` is the containing folder's path relative to ``root_id``, segments joined with
    ``/`` and empty for the root itself. A missing ``modifiedTime`` or ``size`` is None. Only
    GET requests are sent (R-G10).
    """
    if entered is not None:
        entered.add(root_id)
    async for found in _walk_folder(http, tokens, account, root_id, "", entered=entered):
        yield found
