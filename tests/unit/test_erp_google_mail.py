"""R-G2, R-G9: the ERP's mail search over a fake mailbox."""

from __future__ import annotations

from datetime import UTC, date, datetime

import pytest

from invoicebot.erp_google.mail import GmailSearch
from invoicebot.fetchers.base import MailboxError
from invoicebot.fetchers.graph_mail import MailAttachment, MailMessage
from invoicebot.kernel.storage import StorageRefused, StorageUnavailable
from invoicebot.sinks.google_api import GoogleError, GoogleTransient

_SINCE = date(2026, 3, 10)
_MAX_BYTES = 100


class _Mailbox:
    """One mail per entry of ``mails``, each a day of March 2026 and its attachments."""

    def __init__(
        self,
        *mails: tuple[int, list[MailAttachment]],
        search_cause: Exception | None = None,
        attachments_cause: Exception | None = None,
    ) -> None:
        self.mails = {f"m{n}": mail for n, mail in enumerate(mails)}
        self.search_cause = search_cause
        self.attachments_cause = attachments_cause
        self.downloads: list[str] = []

    async def search(self, term: str, top: int) -> list[MailMessage]:
        if self.search_cause is not None:
            raise MailboxError("search failed") from self.search_cause
        return [
            MailMessage(key, datetime(2026, 3, day, 12, tzinfo=UTC)) for key, (day, _) in self.mails.items()
        ]

    async def attachments(self, message_id: str) -> list[MailAttachment]:
        if self.attachments_cause is not None and message_id == "m0":
            raise MailboxError("no attachments") from self.attachments_cause
        return self.mails[message_id][1]

    async def download(self, message_id: str, attachment_id: str, max_bytes: int) -> bytes:
        self.downloads.append(attachment_id)
        if attachment_id.startswith("lying"):
            raise ValueError("attachment exceeds the cap")
        return b"data"


def _file(name: str, size: int = 4) -> MailAttachment:
    return MailAttachment(id=name.replace(".", "-"), name=name, size=size)


async def test_a_message_before_since_is_dropped() -> None:
    """R-G2: only mail from ``since`` on is returned, and older mail is not downloaded."""
    mailbox = _Mailbox((9, [_file("old.pdf")]), (10, [_file("new.PDF"), _file("new.xml")]))

    [found] = await GmailSearch(mailbox, _MAX_BYTES).find("F001-1", _SINCE)

    assert found.received == date(2026, 3, 10)
    assert [(f.name, f.mime, f.data) for f in found.files] == [
        ("new.PDF", "application/pdf", b"data"),
        ("new.xml", "application/xml", b"data"),
    ]
    assert mailbox.downloads == ["new-PDF", "new-xml"]


async def test_other_types_a_fifth_file_and_oversized_files_are_skipped() -> None:
    """R-G2: only PDF and XML, at most 4 a message, none over the size limit."""
    attachments = [
        _file("a.zip"),
        _file("big.pdf", size=_MAX_BYTES + 1),
        _file("lying.pdf"),
        _file("1.pdf"),
        _file("2.pdf"),
        _file("5th.pdf"),
    ]
    mailbox = _Mailbox((11, attachments))

    [found] = await GmailSearch(mailbox, _MAX_BYTES).find("F001-1", _SINCE)

    assert [f.name for f in found.files] == ["1.pdf", "2.pdf"]
    assert mailbox.downloads == ["lying-pdf", "1-pdf", "2-pdf"]


async def test_a_message_left_with_no_file_is_not_returned() -> None:
    """R-G2: a message with nothing usable is left out."""
    mailbox = _Mailbox((11, [_file("a.zip"), _file("big.pdf", size=_MAX_BYTES + 1)]))

    assert await GmailSearch(mailbox, _MAX_BYTES).find("F001-1", _SINCE) == []


async def test_a_message_over_the_mailbox_cap_is_skipped() -> None:
    """R-G2: one oversized mail does not fail the search."""
    mailbox = _Mailbox(
        (11, [_file("a.pdf")]), (12, [_file("b.pdf")]), attachments_cause=ValueError("too large")
    )

    [found] = await GmailSearch(mailbox, _MAX_BYTES).find("F001-1", _SINCE)

    assert [f.name for f in found.files] == ["b.pdf"]


@pytest.mark.parametrize(
    ("cause", "expected"),
    [(GoogleTransient(), StorageUnavailable), (GoogleError(), StorageRefused)],
)
@pytest.mark.parametrize("where", ["search_cause", "attachments_cause"])
async def test_a_mailbox_error_becomes_a_storage_error(
    where: str, cause: Exception, expected: type[Exception]
) -> None:
    """R-G9: a transient failure may be retried; a refusal may not."""
    mailbox = _Mailbox((11, [_file("a.pdf")]), **{where: cause})

    with pytest.raises(StorageUnavailable) as raised:
        await GmailSearch(mailbox, _MAX_BYTES).find("F001-1", _SINCE)

    assert type(raised.value) is expected
