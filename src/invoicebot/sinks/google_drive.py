"""Google Drive REST client for flow A delivery (R-6.1, R-6.3, R-6.4, D129).

The client is plain ``httpx``; tokens come from an injected :class:`TokenSource`
and are fetched per call. Every request has the configured timeout and a bearer
header. Folders and files are found by name before anything is created, so a
retried delivery reuses what it already uploaded (R-6.3). Ids that come back
from Google are checked against :data:`GOOGLE_ID_PATTERN` before they are used.
Errors carry the HTTP status only, never a URL, a path or a body (R-9.16).
"""

from __future__ import annotations

import hashlib
import json
import secrets
from collections.abc import Mapping
from urllib.parse import quote

import httpx

from invoicebot.config.models import GOOGLE_ID_PATTERN
from invoicebot.sinks.base import DriveFile, TokenSource
from invoicebot.sinks.google_api import (
    GoogleError,
    auth_headers,
    json_object,
    raise_google_error,
)

#: The Drive v3 endpoint; the only host this client talks to.
DRIVE_URL = "https://www.googleapis.com/drive/v3"

#: The upload endpoint that takes a multipart body.
UPLOAD_URL = "https://www.googleapis.com/upload/drive/v3/files"

#: The MIME type of a Drive folder.
FOLDER_MIME = "application/vnd.google-apps.folder"

#: The fields a lookup needs: the id to reuse and the link to report.
_LOOKUP_FIELDS = "files(id,webViewLink)"

#: The same, with the md5 Drive keeps of each file's bytes (D265).
_BYTES_FIELDS = "files(id,webViewLink,md5Checksum)"

#: How many files of one name in one folder are compared; more than a few is not expected.
_SAME_NAME_PAGE = "100"

#: The HTTP status of a file that does not exist.
_NOT_FOUND = 404

#: The number of random bytes in a multipart boundary.
_BOUNDARY_BYTES = 16


def escape_query(value: str) -> str:
    """Return ``value`` as a Drive query literal (R-6.1).

    The backslash is escaped first, then the single quote, so the quote's own
    backslash is not doubled a second time.
    """
    return value.replace("\\", "\\\\").replace("'", "\\'")


def read_id(item: Mapping[str, object]) -> str:
    """Return the item's id, refusing one Google should never have sent."""
    value = item.get("id")
    if not isinstance(value, str) or GOOGLE_ID_PATTERN.fullmatch(value) is None:
        raise GoogleError()
    return value


def _read_file(item: Mapping[str, object]) -> DriveFile:
    """Return the item as a :class:`DriveFile`, requiring both id and link."""
    file_id = read_id(item)
    link = item.get("webViewLink")
    if not isinstance(link, str) or not link:
        raise GoogleError()
    return DriveFile(id=file_id, link=link)


def _multipart_body(boundary: str, name: str, folder_id: str, data: bytes, mime: str) -> bytes:
    """Build the ``multipart/related`` body: JSON metadata, then the media (R-6.1)."""
    metadata = json.dumps({"name": name, "parents": [folder_id]}).encode()
    metadata_head = f"--{boundary}\r\nContent-Type: application/json; charset=UTF-8\r\n\r\n".encode()
    media_head = f"\r\n--{boundary}\r\nContent-Type: {mime}\r\n\r\n".encode()
    tail = f"\r\n--{boundary}--\r\n".encode()
    return metadata_head + metadata + media_head + data + tail


class GoogleDrive:
    """One Google account's drive, over an injected HTTP client (D129).

    Long-lived: one instance per signed-in account.
    """

    def __init__(
        self,
        http: httpx.AsyncClient,
        tokens: TokenSource,
        timeout_s: float,
        *,
        account: str,
    ) -> None:
        self._http = http
        self._tokens = tokens
        self._timeout_s = timeout_s
        self._account = account

    async def ensure_folder(self, parent_id: str, name: str) -> str:
        """Return the id of the folder ``name`` under ``parent_id`` (R-6.1).

        An existing folder is reused; only when the lookup finds nothing is one
        created.
        """
        query = (
            f"'{escape_query(parent_id)}' in parents and name = '{escape_query(name)}' "
            f"and mimeType = '{FOLDER_MIME}' and trashed = false"
        )
        found = await self._find(query)
        if found is not None:
            return read_id(found)
        response = await self._http.post(
            f"{DRIVE_URL}/files",
            params={"fields": "id"},
            json={"name": name, "parents": [parent_id], "mimeType": FOLDER_MIME},
            headers=await self._headers(),
            timeout=self._timeout_s,
        )
        raise_google_error(response, self._account)
        return read_id(json_object(response))

    async def put_file(self, folder_id: str, name: str, data: bytes, mime: str) -> DriveFile:
        """Upload ``data`` as ``name`` under ``folder_id`` (R-6.1, R-6.3).

        A file with that name is reused and nothing is uploaded; otherwise one
        ``multipart/related`` request carries the metadata and the bytes.
        """
        query = (
            f"'{escape_query(folder_id)}' in parents and name = '{escape_query(name)}' and trashed = false"
        )
        found = await self._find(query)
        if found is not None:
            return _read_file(found)
        return await self._create(folder_id, name, data, mime)

    async def put_same_file(self, folder_id: str, name: str, data: bytes, mime: str) -> DriveFile:
        """Upload ``data`` as ``name`` under ``folder_id`` unless a file there holds it already (D265).

        Only a file of that name with the same bytes is reused, which is what a repeated
        upload leaves. One with other bytes is not this upload: it is left as it is and a
        second file of the name is created beside it.
        """
        query = (
            f"'{escape_query(folder_id)}' in parents and name = '{escape_query(name)}' and trashed = false"
        )
        checksum = hashlib.md5(data, usedforsecurity=False).hexdigest()  # what Drive reports
        for item in await self._list(query, _BYTES_FIELDS, _SAME_NAME_PAGE):
            if item.get("md5Checksum") == checksum:
                return _read_file(item)
        return await self._create(folder_id, name, data, mime)

    async def copy_file(self, file_id: str, folder_id: str, name: str) -> str:
        """Copy ``file_id`` into ``folder_id`` as ``name`` and return the copy's id (R-Q13).

        A file with that name is reused and nothing is copied, as ``put_file`` does.
        """
        query = (
            f"'{escape_query(folder_id)}' in parents and name = '{escape_query(name)}' and trashed = false"
        )
        found = await self._find(query)
        if found is not None:
            return read_id(found)
        response = await self._http.post(
            f"{DRIVE_URL}/files/{quote(file_id, safe='')}/copy",
            params={"fields": "id"},
            json={"name": name, "parents": [folder_id]},
            headers=await self._headers(),
            timeout=self._timeout_s,
        )
        raise_google_error(response, self._account)
        return read_id(json_object(response))

    async def replace_content(self, file_id: str, data: bytes, mime: str) -> None:
        """Replace the bytes of the file ``file_id``, keeping its id and name (R-Q30)."""
        response = await self._http.patch(
            f"{UPLOAD_URL}/{quote(file_id, safe='')}",
            params={"uploadType": "media", "fields": "id"},
            content=data,
            headers={**await self._headers(), "Content-Type": mime},
            timeout=self._timeout_s,
        )
        raise_google_error(response, self._account)

    async def rename(self, file_id: str, name: str) -> None:
        """Give the folder or file ``file_id`` the name ``name`` (R-Q13)."""
        response = await self._http.patch(
            f"{DRIVE_URL}/files/{quote(file_id, safe='')}",
            params={"fields": "id"},
            json={"name": name},
            headers=await self._headers(),
            timeout=self._timeout_s,
        )
        raise_google_error(response, self._account)

    async def trash(self, file_id: str) -> None:
        """Move the file ``file_id`` to the bin; it can still be restored."""
        response = await self._http.patch(
            f"{DRIVE_URL}/files/{quote(file_id, safe='')}",
            params={"fields": "id"},
            json={"trashed": True},
            headers=await self._headers(),
            timeout=self._timeout_s,
        )
        raise_google_error(response, self._account)

    async def get_file(self, file_id: str) -> DriveFile | None:
        """Return the file ``file_id``, or None when it is gone (404) or in the bin (D265).

        Any other failure raises as the client does.
        """
        response = await self._http.get(
            f"{DRIVE_URL}/files/{quote(file_id, safe='')}",
            params={"fields": "id,webViewLink,trashed"},
            headers=await self._headers(),
            timeout=self._timeout_s,
        )
        if response.status_code == _NOT_FOUND:
            return None
        raise_google_error(response, self._account)
        item = json_object(response)
        if item.get("trashed") is True:
            return None
        return _read_file(item)

    def folder_link(self, folder_id: str) -> str:
        """Return the browser link of a Drive folder (R-6.1)."""
        return f"https://drive.google.com/drive/folders/{folder_id}"

    async def _headers(self) -> dict[str, str]:
        return auth_headers(await self._tokens.token())

    async def _create(self, folder_id: str, name: str, data: bytes, mime: str) -> DriveFile:
        """Upload a new file: one ``multipart/related`` request with the metadata and the bytes."""
        boundary = secrets.token_hex(_BOUNDARY_BYTES)
        response = await self._http.post(
            UPLOAD_URL,
            params={"uploadType": "multipart", "fields": "id,webViewLink"},
            content=_multipart_body(boundary, name, folder_id, data, mime),
            headers={
                **await self._headers(),
                "Content-Type": f'multipart/related; boundary="{boundary}"',
            },
            timeout=self._timeout_s,
        )
        raise_google_error(response, self._account)
        return _read_file(json_object(response))

    async def _find(self, query: str) -> dict[str, object] | None:
        """Return the first file matching ``query``, or None when there is none."""
        files = await self._list(query, _LOOKUP_FIELDS, "1")
        return files[0] if files else None

    async def _list(self, query: str, fields: str, page_size: str) -> list[dict[str, object]]:
        """Return the first page of the files matching ``query``, each with a checked id."""
        response = await self._http.get(
            f"{DRIVE_URL}/files",
            params={
                "q": query,
                "fields": fields,
                "pageSize": page_size,
                "spaces": "drive",
            },
            headers=await self._headers(),
            timeout=self._timeout_s,
        )
        raise_google_error(response, self._account)
        files = json_object(response).get("files")
        if not isinstance(files, list):
            return []
        for item in files:
            if not isinstance(item, dict):
                raise GoogleError()
            read_id(item)
        return files
