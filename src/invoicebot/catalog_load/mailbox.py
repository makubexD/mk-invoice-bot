"""The invoice XMLs of a Gmail search, as files for the catalog's first load (R-C23, E-D067).

Only GET requests are sent. A failure carries the HTTP status and nothing else: never the query, a message
id or a file name (R-9.16). An ``.xml`` attachment, or each ``.xml`` member of a ``.zip`` attachment, is
read as an invoice; a message or file that cannot be read becomes a ``LoadFile`` with a problem, so one
bad attachment does not stop the load. A listing that fails ends the mailbox with one more such
``LoadFile``; only a 401 is raised.

A message with an XML or zip attachment whose sender did not pass DMARC, or DKIM for its own domain, is
skipped and reported as a ``LoadFile`` with a problem: ``from:`` in a Gmail search matches a header anyone
can forge. This proves the From domain is authentic, not that it is a known supplier.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from typing import Final

import httpx

from invoicebot.catalog_load.xml_files import XML_SUFFIX, ZIP_SUFFIX, xml_files
from invoicebot.erp_google.company_mail import headers_verified
from invoicebot.fetchers.base import MailboxError
from invoicebot.fetchers.gmail import GMAIL_URL, GmailMailbox
from invoicebot.modules.catalog.api import LoadFile
from invoicebot.sinks.base import TokenSource
from invoicebot.sinks.google_api import GoogleError, auth_headers, json_object, raise_google_error

SOURCE: Final = "correo"
#: The name of a message whose attachments could not be listed; its id is not shown.
_UNREAD_MESSAGE: Final = "mensaje del correo"
#: The name of the mailbox when its search cannot be listed.
_UNREAD_MAILBOX: Final = "búsqueda del correo"
#: Why a message was skipped: its sender passed neither DMARC nor DKIM (no sender text is shown).
UNVERIFIED_SENDER: Final = "remitente sin DMARC ni DKIM"
#: Gmail lists at most this many messages per page.
_PAGE_SIZE: Final = 100
_MAX_ATTACHMENT_BYTES: Final = 10 * 1024 * 1024
_MAX_MESSAGE_BYTES: Final = 40 * 1024 * 1024


async def mail_files(
    http: httpx.AsyncClient,
    tokens: TokenSource,
    timeout_s: float,
    account: str,
    query: str,
    limit: int,
) -> AsyncIterator[LoadFile]:
    """Yield a ``LoadFile`` per invoice XML found in the first ``limit`` messages of ``query``.

    A message without an XML (or zipped XML) attachment yields nothing. A listing that fails gives one
    last ``LoadFile`` with a problem, after the files of the pages already read.

    Raises:
        AuthRequired: the account's sign-in was refused.
    """
    mailbox = GmailMailbox(http, tokens, account, timeout_s, _MAX_MESSAGE_BYTES)
    try:
        async for message_id in _message_ids(http, tokens, timeout_s, account, query, limit):
            async for loaded in _message_files(mailbox, message_id):
                yield loaded
    except (GoogleError, httpx.HTTPError) as err:
        yield LoadFile(SOURCE, SOURCE, _UNREAD_MAILBOX, (), problem=type(err).__name__)


async def _message_files(mailbox: GmailMailbox, message_id: str) -> AsyncIterator[LoadFile]:
    """Yield the files of one message's XML and zip attachments."""
    try:
        attachments, header_lines = await mailbox.attachments_and_headers(message_id)
    except (MailboxError, httpx.HTTPError) as err:
        yield LoadFile(SOURCE, message_id, _UNREAD_MESSAGE, (), problem=type(err).__name__)
        return
    candidates = [a for a in attachments if a.name.lower().endswith((XML_SUFFIX, ZIP_SUFFIX))]
    if not candidates:
        return
    if not headers_verified(header_lines):
        yield LoadFile(SOURCE, message_id, _UNREAD_MESSAGE, (), problem=UNVERIFIED_SENDER)
        return
    for attachment in candidates:
        name = attachment.name
        ref = f"{message_id}/{name}"
        try:
            data = await mailbox.download(message_id, attachment.id, _MAX_ATTACHMENT_BYTES)
        except (ValueError, MailboxError, httpx.HTTPError) as err:
            yield LoadFile(SOURCE, ref, name, (), problem=type(err).__name__)
            continue
        for loaded in await xml_files(data, name, source=SOURCE, ref=ref, name_is_claimed=True):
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
