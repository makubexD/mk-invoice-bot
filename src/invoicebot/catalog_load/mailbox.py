"""The invoice XMLs of a Gmail search, as files for the catalog's first load (R-C23, E-D067).

Only GET requests are sent. A failure carries the HTTP status and nothing else: never the query, a message
id or a file name (R-9.16). An ``.xml`` attachment, or each ``.xml`` member of a ``.zip`` attachment, is
read as an invoice; a file that cannot be read becomes a ``LoadFile`` with a problem, so one bad
attachment does not stop the load.
"""

from __future__ import annotations

import asyncio
import io
import tempfile
import zipfile
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Final

import httpx

from invoicebot.catalog_load.invoice_xml import NotAnInvoice, invoice_rows
from invoicebot.channels.media_limits import MediaRejected, check_zip
from invoicebot.extract.ubl import MAX_XML_BYTES, XmlRejected
from invoicebot.fetchers.gmail import GMAIL_URL, GmailMailbox
from invoicebot.modules.catalog.load import LoadFile
from invoicebot.sinks.base import TokenSource
from invoicebot.sinks.google_api import GoogleError, auth_headers, json_object, raise_google_error

SOURCE: Final = "correo"
#: Gmail lists at most this many messages per page.
_PAGE_SIZE: Final = 100
_MAX_ATTACHMENT_BYTES: Final = 10 * 1024 * 1024
_MAX_MESSAGE_BYTES: Final = 40 * 1024 * 1024
_MAX_ZIP_ENTRIES: Final = 100
_MAX_ZIP_RATIO: Final = 100
_NOT_AN_INVOICE: Final = "not an invoice"
_XML: Final = ".xml"
_ZIP: Final = ".zip"


async def mail_files(
    http: httpx.AsyncClient,
    tokens: TokenSource,
    timeout_s: float,
    account: str,
    query: str,
    limit: int,
) -> AsyncIterator[LoadFile]:
    """Yield a ``LoadFile`` per invoice XML found in the first ``limit`` messages of ``query``.

    A message without an XML (or zipped XML) attachment yields nothing.

    Raises:
        GoogleError: Gmail refused a request or answered with something unusable.
        MailboxError: a message could not be read.
    """
    mailbox = GmailMailbox(http, tokens, account, timeout_s, _MAX_MESSAGE_BYTES)
    async for message_id in _message_ids(http, tokens, timeout_s, account, query, limit):
        for attachment in await mailbox.attachments(message_id):
            name = attachment.name
            if not name.lower().endswith((_XML, _ZIP)):
                continue
            ref = f"{message_id}/{name}"
            try:
                data = await mailbox.download(message_id, attachment.id, _MAX_ATTACHMENT_BYTES)
            except ValueError as err:
                yield LoadFile(SOURCE, ref, name, (), problem=type(err).__name__)
                continue
            for loaded in await _files(data, name, ref):
                yield loaded


async def _message_ids(
    http: httpx.AsyncClient,
    tokens: TokenSource,
    timeout_s: float,
    account: str,
    query: str,
    limit: int,
) -> AsyncIterator[str]:
    """Yield the ids of the first ``limit`` messages of ``query``, following the pages."""
    page: str | None = None
    taken = 0
    while taken < limit:
        params = {"q": query, "maxResults": str(min(_PAGE_SIZE, limit - taken))}
        if page is not None:
            params["pageToken"] = page
        response = await http.get(
            f"{GMAIL_URL}/messages",
            params=params,
            headers=auth_headers(await tokens.token()),
            timeout=timeout_s,
        )
        raise_google_error(response, account)
        body = json_object(response)
        hits = body.get("messages", [])
        if not isinstance(hits, list):
            raise GoogleError()
        for hit in hits[: limit - taken]:
            message_id = hit.get("id") if isinstance(hit, dict) else None
            if not isinstance(message_id, str):
                raise GoogleError()
            taken += 1
            yield message_id
        token = body.get("nextPageToken")
        if not isinstance(token, str):
            return
        page = token


async def _files(data: bytes, name: str, ref: str) -> list[LoadFile]:
    """Return one ``LoadFile`` per XML of the attachment; a bad zip is one problem file."""
    if not name.lower().endswith(_ZIP):
        return [_load_file(data, ref, name)]
    try:
        members = await asyncio.to_thread(_unzip, data)
    except (MediaRejected, zipfile.BadZipFile, ValueError, RuntimeError) as err:
        return [LoadFile(SOURCE, ref, name, (), problem=type(err).__name__)]
    return [_load_file(content, f"{ref}/{member}", name) for member, content in members]


def _unzip(data: bytes) -> list[tuple[str, bytes]]:
    """Return the ``.xml`` members of a zip, after the entry-count and ratio checks.

    Raises:
        MediaRejected: too many entries or too much compression.
        ValueError: an XML member is over the size cap.
    """
    with tempfile.TemporaryDirectory() as folder:
        path = Path(folder) / "attachment.zip"
        path.write_bytes(data)
        check_zip(path, _MAX_ZIP_ENTRIES, _MAX_ZIP_RATIO)
        found: list[tuple[str, bytes]] = []
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            for entry in archive.infolist():
                if not entry.filename.lower().endswith(_XML):
                    continue
                with archive.open(entry) as member:
                    content = member.read(MAX_XML_BYTES + 1)
                if len(content) > MAX_XML_BYTES:
                    raise ValueError("a zipped XML is too big")
                found.append((entry.filename, content))
        return found


def _load_file(content: bytes, ref: str, name: str) -> LoadFile:
    """Return the file's rows, or the reason it has none."""
    try:
        rows = invoice_rows(content, source=SOURCE, file_ref=ref, file_name=name)
    except NotAnInvoice:
        return LoadFile(SOURCE, ref, name, (), ignored=_NOT_AN_INVOICE)
    except XmlRejected as err:
        return LoadFile(SOURCE, ref, name, (), problem=type(err).__name__)
    return LoadFile(SOURCE, ref, name, rows)
