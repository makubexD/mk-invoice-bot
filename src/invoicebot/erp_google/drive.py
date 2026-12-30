"""Drive folders and files for the ERP modules, over flow A's Drive client (R-G2, R-G9, R-G10).

Nothing here deletes; a move is only of a file the reader saved (R-G10, E-D882).
The one rename is for a folder the bot created (R-G10, R-Q13).
``trash_file`` has two uses: the mailbox filing tool's undo, only for files that tool made, and the
reader's file left in the tray whose bytes an expense's invoice file already holds (E-D882), and
the page of a refused tax refund resolution that no record holds (E-D884).
"""

from __future__ import annotations

import asyncio
from urllib.parse import quote

import httpx

from invoicebot.erp_google import TIMEOUT_S, storage_errors
from invoicebot.kernel.storage import DriveItem, FileFacts, FileGone
from invoicebot.sinks.base import TokenSource
from invoicebot.sinks.google_api import GoogleError, auth_headers, json_object, raise_google_error
from invoicebot.sinks.google_drive import DRIVE_URL, FOLDER_MIME, GoogleDrive, escape_query, read_id

#: Drive's largest page.
_PAGE_SIZE = "1000"
#: The whole of one download; the client's own timeout only bounds the gap between two chunks.
_DOWNLOAD_DEADLINE_S = 120.0
_SPREADSHEET_MIME = "application/vnd.google-apps.spreadsheet"
#: What a move reads first: where the file is, its name, and whether it is in the bin.
_PLACE_FIELDS = "parents,name,trashed"
_NOT_FOUND = 404
_FACT_FIELDS = (
    "name,mimeType,trashed,ownedByMe,capabilities(canEdit,canModifyContent,canAddChildren),"
    "contentRestrictions(readOnly)"
)


def _item(raw: object) -> DriveItem:
    """Return one listed entry, refusing a shape or an id Google should never send."""
    if not isinstance(raw, dict) or not isinstance(name := raw.get("name"), str):
        raise GoogleError()
    md5 = raw.get("md5Checksum")
    return DriveItem(
        read_id(raw),
        name,
        is_folder=raw.get("mimeType") == FOLDER_MIME,
        md5=md5 if isinstance(md5, str) else None,
    )


def _writable(body: dict[str, object], *, is_folder: bool) -> bool:
    """Whether the account may add to the folder, or change the file's content; a locked one is not."""
    allowed = body.get("capabilities")
    locks = body.get("contentRestrictions", [])
    if not isinstance(allowed, dict) or not isinstance(locks, list):
        return False
    if any(not isinstance(lock, dict) or lock.get("readOnly") is True for lock in locks):
        return False
    rights = ("canAddChildren",) if is_folder else ("canEdit", "canModifyContent")
    return all(allowed.get(right) is True for right in rights)


class GoogleFolders:
    """One Google account's Drive as the ``Folders`` port."""

    def __init__(self, http: httpx.AsyncClient, tokens: TokenSource, *, account: str) -> None:
        self._http = http
        self._tokens = tokens
        self._account = account
        self._drive = GoogleDrive(http, tokens, TIMEOUT_S, account=account)

    async def child(self, parent_id: str, name: str) -> DriveItem | None:
        """Return the non-trashed entry of ``parent_id`` called exactly ``name``, or None."""
        found = await self._list(parent_id, f" and name = '{escape_query(name)}'")
        return next((item for item in found if item.name == name), None)

    async def children(self, parent_id: str) -> list[DriveItem]:
        """Return every non-trashed entry of ``parent_id``."""
        return await self._list(parent_id, "")

    async def ensure_folder(self, parent_id: str, name: str) -> str:
        """Return the id of the folder ``name`` in ``parent_id``, creating it when missing."""
        async with storage_errors():
            return await self._drive.ensure_folder(parent_id, name)

    async def create_spreadsheet(self, folder_id: str, name: str) -> str:
        """Create the empty spreadsheet ``name``; an entry of that name is returned (R-E37)."""
        if (found := await self.child(folder_id, name)) is not None:
            return found.id
        async with storage_errors():
            response = await self._http.post(
                f"{DRIVE_URL}/files",
                params={"fields": "id"},
                json={"name": name, "parents": [folder_id], "mimeType": _SPREADSHEET_MIME},
                headers=auth_headers(await self._tokens.token()),
                timeout=TIMEOUT_S,
            )
            raise_google_error(response, self._account)
            return read_id(json_object(response))

    async def put_file(self, folder_id: str, name: str, data: bytes, mime: str) -> str:
        """Create the file ``name`` in ``folder_id`` and return its id; one already there is kept."""
        async with storage_errors():
            return (await self._drive.put_file(folder_id, name, data, mime)).id

    async def read_file(self, file_id: str, max_bytes: int) -> bytes:
        """Return the file's bytes, at most one past ``max_bytes`` (R-W19)."""
        body = bytearray()
        async with (
            storage_errors(),
            asyncio.timeout(_DOWNLOAD_DEADLINE_S),
            self._http.stream(
                "GET",
                f"{DRIVE_URL}/files/{quote(file_id, safe='')}",
                params={"alt": "media", "supportsAllDrives": "true"},
                headers=auth_headers(await self._tokens.token()),
                timeout=TIMEOUT_S,
            ) as response,
        ):
            if not response.is_success:
                await response.aread()
                raise_google_error(response, self._account)
                raise GoogleError(response.status_code)
            async for chunk in response.aiter_bytes():
                body += chunk
                if len(body) > max_bytes:
                    break
        return bytes(body[: max_bytes + 1])

    async def copy_file(self, file_id: str, folder_id: str, name: str) -> str:
        """Copy the file into ``folder_id`` as ``name``; one already there is kept (R-Q13)."""
        async with storage_errors():
            return await self._drive.copy_file(file_id, folder_id, name)

    async def replace_file(self, file_id: str, data: bytes, mime: str) -> None:
        """Replace the content. The caller passes only a file the bot created (R-G10, R-Q30)."""
        async with storage_errors():
            await self._drive.replace_content(file_id, data, mime)

    async def rename_folder(self, folder_id: str, name: str) -> None:
        """Rename a folder. The caller passes only a folder the bot created (R-G10, R-Q13)."""
        async with storage_errors():
            await self._drive.rename(folder_id, name)

    async def move_file(self, file_id: str, folder_id: str, name: str) -> str:
        """Move a file the bot saved into ``folder_id`` as ``name``; return the name it has there (E-D882).

        One already in ``folder_id`` is left alone, so a repeated call sends no second change.
        """
        url = f"{DRIVE_URL}/files/{quote(file_id, safe='')}"
        async with storage_errors():
            found = await self._http.get(
                url,
                params={"fields": _PLACE_FIELDS, "supportsAllDrives": "true"},
                headers=auth_headers(await self._tokens.token()),
                timeout=TIMEOUT_S,
            )
            if found.status_code == _NOT_FOUND:
                raise FileGone(file_id)
            raise_google_error(found, self._account)
            place = json_object(found)
            parents, current = place.get("parents", []), place.get("name")
            if not isinstance(parents, list) or not isinstance(current, str):
                raise GoogleError()
            if place.get("trashed") is True:
                raise FileGone(file_id)
            if folder_id in parents:
                return current
            moved = await self._http.patch(
                url,
                params={
                    "addParents": folder_id,
                    "removeParents": ",".join(str(parent) for parent in parents),
                    "fields": "id",
                    "supportsAllDrives": "true",
                },
                json={"name": name},
                headers=auth_headers(await self._tokens.token()),
                timeout=TIMEOUT_S,
            )
            if moved.status_code == _NOT_FOUND:
                raise FileGone(file_id)
            raise_google_error(moved, self._account)
        return name

    async def trash_file(self, file_id: str) -> None:
        """Move a file to the bin (R-G10, E-D882).

        Only for a file the mailbox filing tool made, or the reader's file an expense already holds a
        copy of.
        """
        async with storage_errors():
            await self._drive.trash(file_id)

    async def look(self, file_id: str) -> FileFacts | None:
        """Return the facts of the folder or file, or None when it is in the bin.

        Anything Google does not state as true counts as not owned and not writable.
        """
        async with storage_errors():
            response = await self._http.get(
                f"{DRIVE_URL}/files/{quote(file_id, safe='')}",
                # Without it a shared drive's file is a 404, and the answer would be "cannot open".
                params={"fields": _FACT_FIELDS, "supportsAllDrives": "true"},
                headers=auth_headers(await self._tokens.token()),
                timeout=TIMEOUT_S,
            )
            raise_google_error(response, self._account)
            body = json_object(response)
            if body.get("trashed") is True:
                return None
            if not isinstance(name := body.get("name"), str):
                raise GoogleError()
        is_folder = body.get("mimeType") == FOLDER_MIME
        return FileFacts(
            name,
            is_folder=is_folder,
            owned=body.get("ownedByMe") is True,
            writable=_writable(body, is_folder=is_folder),
        )

    async def _list(self, parent_id: str, condition: str) -> list[DriveItem]:
        params = {
            "q": f"'{escape_query(parent_id)}' in parents and trashed = false{condition}",
            "fields": "nextPageToken,files(id,name,mimeType,md5Checksum)",
            "pageSize": _PAGE_SIZE,
            "spaces": "drive",
        }
        items: list[DriveItem] = []
        async with storage_errors():
            while True:
                response = await self._http.get(
                    f"{DRIVE_URL}/files",
                    params=params,
                    headers=auth_headers(await self._tokens.token()),
                    timeout=TIMEOUT_S,
                )
                raise_google_error(response, self._account)
                body = json_object(response)
                files = body.get("files")
                if not isinstance(files, list):
                    raise GoogleError()
                items.extend(_item(raw) for raw in files)
                token = body.get("nextPageToken")
                if not isinstance(token, str) or not token:
                    return items
                params["pageToken"] = token
