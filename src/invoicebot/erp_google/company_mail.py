"""The company mailbox over Gmail (R-Q9, R-Q10).

Gmail gives a sent mail its own id and ``Message-ID`` and keeps the bot's header, so the bot's sends are
recognised by :data:`SEND_HEADER` (E-D352). Everything read here is untrusted.
"""

from __future__ import annotations

import asyncio
import base64
import codecs
import json
import logging
import re
import unicodedata
from collections.abc import AsyncIterator, Iterator, Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import UTC, date, datetime, timedelta
from email.message import EmailMessage, Message
from email.utils import getaddresses
from functools import partial
from html import unescape
from itertools import islice
from typing import Any

import httpx

from invoicebot.erp_google import storage_errors
from invoicebot.erp_google.html_text import lines_of
from invoicebot.kernel.files import MediaFile, kind_of
from invoicebot.kernel.mail import (
    DraftGone,
    EveryFile,
    HistoryGone,
    MailDraft,
    NewMail,
    ReadMail,
    SavedDraft,
    SentMail,
)
from invoicebot.kernel.mail_address import is_mail_address
from invoicebot.kernel.storage import StorageUnavailable
from invoicebot.mime import TooManyParts, bounded_message
from invoicebot.sinks.base import TokenSource
from invoicebot.sinks.google_api import GoogleError, auth_headers, raise_google_error

logger = logging.getLogger(__name__)

API = "https://gmail.googleapis.com/gmail/v1/users/me"
SEND_HEADER = "X-Invoicebot-Send"
#: Who writes the delivery report of a mail Gmail could not deliver (E-D352).
_MAIL_SYSTEM = "mailer-daemon@googlemail.com"
#: The delivery report codes (RFC 3463) that say the address itself does not exist.
_NO_SUCH_ADDRESS = frozenset({"5.1.1", "5.1.2", "5.1.3", "5.1.10"})
#: Gmail's name in the verdict it writes on top of a received message, and the domain its own
#: reports pass DMARC for (E-D357).
_AUTHSERV = "mx.google.com"
_MAIL_DOMAIN = _MAIL_SYSTEM.rpartition("@")[2]
#: Where a verdict can repeat text the sender chose.
_COMMENT_OR_QUOTE = re.compile(r'"(?:[^"\\]|\\.)*"|\([^()]*\)')
_ID = re.compile(r"[A-Za-z0-9_-]+")
_MESSAGE_ID = re.compile(r"<[^<>\s]+>")
_METADATA = (
    "From",
    "To",
    "Cc",
    "Subject",
    "Message-ID",
    SEND_HEADER,
    "Content-Type",
    "Authentication-Results",
)
_ERROR_MAX_BYTES = 64 * 1024
#: Pages of 100 read from one listing; a longer one is not read to its end.
_MAX_PAGES = 5
#: More for the catch-up after an outage: what it leaves out is never read.
_CATCH_UP_PAGES = 50
_PAGE_SIZE = "100"
_MAX_NAMES = 20
#: An inline image up to here, shown in the body by its Content-ID, is a signature or logo, not a file.
_SIGNATURE_IMAGE_MAX_BYTES = 64 * 1024
_MAX_REFERENCES = 20
_MAX_TEXT_CHARS = 500
#: How much of a mail's text is kept: a request's lines are near its start.
_MAX_BODY_CHARS = 20_000
#: How much HTML is parsed for that text: markup is most of it.
_MAX_HTML_BYTES = 200_000
#: Header characters parsed for addresses, and addresses kept.
_MAX_ADDRESS_CHARS = 10_000
_MAX_RECIPIENTS = 50
#: Search compares a send's time with Gmail's own, which may differ by a little.
_CLOCK_SLACK = timedelta(minutes=1)


class _TooLarge(GoogleError):
    """A response passed the byte cap."""


@dataclass(frozen=True)
class _Meta:
    """A message's id, labels and the headers asked for.

    ``headers`` is one value a lower-case name; ``lines`` keeps every one, in the message's order.
    """

    id: str
    thread_id: str
    labels: frozenset[str]
    received: datetime
    headers: Mapping[str, str]
    lines: tuple[tuple[str, str], ...]

    @property
    def sent(self) -> bool:
        return "SENT" in self.labels and "DRAFT" not in self.labels


def _text(value: object) -> str:
    if not isinstance(value, str) or not value:
        raise GoogleError()
    return value


#: An ``@domain`` sender, as the settings accept it.
_DOMAIN = re.compile(r"@[A-Za-z0-9.-]+")


def _from_terms(senders: tuple[str, ...]) -> list[str]:
    """The ``from:`` terms for ``senders``, an address quoted; one that is neither is logged and left out.

    The senders are typed in /admin, so none is put in a query unless it is a valid address or ``@domain``
    (the same check the settings use) with no quote or backslash.
    """
    terms: list[str] = []
    for one in (item.strip() for item in senders):
        if _DOMAIN.fullmatch(one):
            terms.append(f"from:{one[1:]}")
        elif is_mail_address(one) and '"' not in one and "\\" not in one:
            terms.append(f'from:"{one}"')
        else:
            logger.warning("mail search: a configured sender is not a plain address and is left out")
    return terms


def _path_id(value: str) -> str:
    """Return ``value`` when it can be part of a URL path."""
    if not _ID.fullmatch(value):
        raise GoogleError()
    return value


def _items(body: Mapping[str, object], key: str) -> list[dict[str, Any]]:
    value = body.get(key, [])
    if not isinstance(value, list) or not all(isinstance(item, dict) for item in value):
        raise GoogleError()
    return value


def _object(value: object) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise GoogleError()
    return value


def _meta(body: Mapping[str, Any]) -> _Meta:
    payload = body.get("payload")
    headers = _items(payload, "headers") if isinstance(payload, dict) else []
    labels = body.get("labelIds", [])
    try:
        received = datetime.fromtimestamp(int(body.get("internalDate", "0")) / 1000, UTC)
    except (TypeError, ValueError, OverflowError) as err:
        raise GoogleError() from err
    lines = tuple((str(h.get("name", "")), str(h.get("value", ""))) for h in headers)
    return _Meta(
        _text(body.get("id")),
        _text(body.get("threadId")),
        frozenset(str(label) for label in labels),
        received,
        {name.lower(): value for name, value in lines},
        lines,
    )


def _line(value: object) -> str:
    """Return a header as one line of bounded length, without control or direction characters."""
    words = " ".join(str(value or "").split())
    return "".join(c for c in words if unicodedata.category(c) not in {"Cc", "Cf", "Cs"})[:_MAX_TEXT_CHARS]


_CID_REFERENCE = re.compile(r"cid:([^\"'\s>)]+)", re.IGNORECASE)


def _files(message: Message, *, inline: bool = False) -> list[Message]:
    """The named parts of a message that are files; a footer logo is not one, so it takes no place in the cap.

    ``attachment_names`` and ``attachments()`` both come from here, so their indexes stay the same. With
    ``inline`` the small images the body shows by Content-ID are kept too (a screenshot pasted into a reply
    is one, R-G79; its caller tells a logo from a proof) and the files of an attached message are left out.
    """
    shown = (
        set()
        if inline
        else {m.lower() for m in _CID_REFERENCE.findall(_part_text(message, "text/html", _MAX_HTML_BYTES))}
    )
    parts = _own_parts(message) if inline else message.walk()
    named = (part for part in parts if _filename(part) and not _is_signature_image(part, shown))
    return list(islice(named, _MAX_NAMES))


def _filename(part: Message) -> str | None:
    """The file name a part declares; one the header parser cannot take (a lone surrogate) is none."""
    try:
        return part.get_filename()
    except UnicodeError:
        return None


def _own_parts(message: Message) -> Iterator[Message]:
    """The parts of a message itself: those of a message attached to it (a forward) are not its own."""
    yield message
    if message.is_multipart() and message.get_content_maintype() != "message":
        for part in message.get_payload():
            if isinstance(part, Message):
                yield from _own_parts(part)


def _is_signature_image(part: Message, shown: set[str]) -> bool:
    """Whether ``part`` is a small image the HTML body shows by Content-ID, as a footer logo is (R-E34)."""
    disposition = str(part.get_content_disposition() or "")
    cid = str(part["Content-ID"] or "").strip().strip("<>").lower()
    if part.get_content_maintype() != "image" or disposition == "attachment" or cid not in shown or not cid:
        return False
    payload = part.get_payload(decode=True)
    return isinstance(payload, bytes) and len(payload) <= _SIGNATURE_IMAGE_MAX_BYTES


def _file(part: Message) -> MediaFile:
    payload = part.get_payload(decode=True)
    data = payload if isinstance(payload, bytes) else b""
    return MediaFile(data, part.get_content_type(), _line(_filename(part)))


_CHARSETS = ("utf-8", "utf-16", "ascii", "iso8859", "cp125")


def _codec(charset: str | None) -> str:
    """The codec to read a text with: the sender names it, and some codecs are slow or fail."""
    try:
        name = codecs.lookup(charset or "utf-8").name
    except LookupError:
        return "utf-8"
    return name if name.startswith(_CHARSETS) else "utf-8"


def _part_text(message: Message, content_type: str, max_bytes: int) -> str:
    """Return the first part of that type that is not a file, reading at most ``max_bytes``."""
    for part in message.walk():
        if part.get_content_type() != content_type or _filename(part):
            continue
        payload = part.get_payload(decode=True)
        if isinstance(payload, bytes):
            return payload[:max_bytes].decode(_codec(part.get_content_charset()), "replace")
    return ""


def _cleaned(lines: list[str]) -> str:
    """Return the lines cleaned as headers are, cut to the text kept."""
    return "\n".join(_line(line) for line in lines)[:_MAX_BODY_CHARS]


def _body(message: Message) -> str:
    # Only as much as can be kept is decoded.
    text = _part_text(message, "text/plain", _MAX_BODY_CHARS * 4)
    return _cleaned(text[:_MAX_BODY_CHARS].splitlines())


def _html_text(message: Message) -> str:
    return _cleaned(lines_of(_part_text(message, "text/html", _MAX_HTML_BYTES)))


def _addresses(values: list[str]) -> tuple[str, ...]:
    """Return the mail addresses of header values, lower-cased, each once."""
    try:
        found = getaddresses([_line_of_addresses(v) for v in values], strict=False)
    except RecursionError:
        # Brackets or colons nested past the parser: no address can be told.
        return ()
    addresses = dict.fromkeys(a.lower() for _, a in found if is_mail_address(a))
    return tuple(addresses)[:_MAX_RECIPIENTS]


def _line_of_addresses(value: str) -> str:
    return " ".join(value.split())[:_MAX_ADDRESS_CHARS]


def _raw_headers(message: Message, name: str) -> list[str]:
    """Return a header's values unparsed: the structured parser fails on some of them."""
    return [str(value) for key, value in message.raw_items() if key.lower() == name]


def _sender(values: list[str]) -> str:
    """Return the From address, or "" unless the first From value holds exactly one (strict parser).

    The lax parser reads ``cliente@x.com <attacker@x.com>`` as two addresses, the first a display name,
    while the verdict covers the real mailbox: the same domain passes, so a forged sender looked verified."""
    if not values:
        return ""
    line = " ".join(values[0].split())
    if len(line) > _MAX_ADDRESS_CHARS:
        return ""  # a cut could land before the real address and leave the display name as the only one
    try:
        found = getaddresses([line], strict=True)
    except RecursionError:
        return ""
    if len(found) != 1 or not is_mail_address(found[0][1]):
        return ""
    return found[0][1].lower()


def _bounded_parse(raw: bytes) -> Message:
    """Parse the message; too many parts is the same refusal as too many bytes."""
    try:
        return bounded_message(raw)
    except TooManyParts as err:
        raise _TooLarge() from err


def _failures(message: Message) -> list[Message]:
    """The recipients' blocks of a delivery report that say delivery failed, not only that it waits."""
    found: list[Message] = []
    for part in message.walk():
        if part.get_content_type() != "message/delivery-status":
            continue
        blocks = part.get_payload()
        if isinstance(blocks, list):
            found += [
                block
                for block in blocks
                if isinstance(block, Message) and _line(block.get("Action")).lower() == "failed"
            ]
    return found


def _no_such_address(block: Message) -> bool:
    """Whether a failed recipient's ``Status`` says there is no such address."""
    return _line(block.get("Status")).partition(" ")[0] in _NO_SUCH_ADDRESS


def _recipient(block: Message) -> str:
    """The address of a ``Final-Recipient: rfc822; a@b`` line, lower-cased."""
    return _line(block.get("Final-Recipient")).rpartition(";")[2].strip().lower()


def _verdict(message: Message) -> list[list[str]]:
    """Return the results of Gmail's own authentication header, each as lower-case words (E-D357).

    ``From`` is whatever the sender wrote. Only the topmost verdict counts: Gmail adds its own above
    the headers a message arrives with.
    """
    verdicts = _raw_headers(message, "authentication-results")
    if not verdicts:
        return []
    authserv, *results = _COMMENT_OR_QUOTE.sub(" ", verdicts[0]).split(";")
    if authserv.strip().lower() != _AUTHSERV:
        return []
    return [words for result in results if (words := result.lower().split())]


def _dmarc_results(results: list[list[str]]) -> list[list[str]]:
    """Return the DMARC results of a verdict."""
    return [words for words in results if words[0].startswith("dmarc=")]


def _dmarc(results: list[list[str]]) -> list[str]:
    """Return the one DMARC result, or nothing when there is none or more than one."""
    found = _dmarc_results(results)
    return found[0] if len(found) == 1 else []


def _dmarc_pass(results: list[list[str]], domain: str) -> bool:
    words = _dmarc(results)
    return words[:1] == ["dmarc=pass"] and f"header.from={domain}" in words


#: DKIM outcomes for the sender's own domain, and SPF results, that are evidence against a mail (R-TX13).
_DKIM_AGAINST = frozenset({"fail", "neutral", "permerror", "policy"})
_SPF_AGAINST = frozenset({"spf=fail", "spf=softfail"})


def _dkim_signed_by(results: list[list[str]], domain: str, outcomes: frozenset[str]) -> bool:
    """Whether a signature of exactly ``domain`` has one of the DKIM ``outcomes``."""
    return any(
        word.startswith(("header.i=", "header.d=")) and word.partition("=")[2].rpartition("@")[2] == domain
        for words in results
        if words[0].partition("=")[0] == "dkim" and words[0].partition("=")[2] in outcomes
        for word in words[1:]
    )


def _dkim_pass(results: list[list[str]], domain: str) -> bool:
    """Whether a signature of exactly ``domain`` passed."""
    return _dkim_signed_by(results, domain, frozenset({"pass"}))


def _verified(message: Message, sender: str) -> bool:
    """Whether DMARC, or DKIM for the sender's domain, passed (R-E31).

    A DMARC fail, or more than one DMARC result, never verifies.
    """
    domain = sender.rpartition("@")[2]
    if not domain or len(_raw_headers(message, "from")) != 1:
        return False
    results = _verdict(message)
    dmarc_results = _dmarc_results(results)
    # Fail closed: a failed DMARC, or more than one DMARC result, never lets a DKIM pass vouch.
    if len(dmarc_results) > 1 or any(words[0] == "dmarc=fail" for words in dmarc_results):
        return False
    return _dmarc_pass(results, domain) or _dkim_pass(results, domain)


def _unproven(message: Message, sender: str) -> str:
    """Why an unverified mail may be shown to the admin to vouch for, or "" when it must not be (R-TX13).

    A mail may be proposed only when the mailbox's own verdict is there and holds no evidence against the
    sender: one From, no DMARC fail and at most one DMARC result (about the sender's own domain), no
    failed or doubtful signature of the sender's own domain, no SPF fail.
    The reason is a short code for the log: it never holds an address or a domain.
    """
    domain = sender.rpartition("@")[2]
    if not domain or len(_raw_headers(message, "from")) != 1 or _verified(message, sender):
        return ""
    results = _verdict(message)
    dmarc_results = _dmarc_results(results)
    if not results or len(dmarc_results) > 1 or any(words[0] == "dmarc=fail" for words in dmarc_results):
        return ""
    if _dkim_signed_by(results, domain, _DKIM_AGAINST) or any(words[0] in _SPF_AGAINST for words in results):
        return ""
    if dmarc_results:
        # Only "none", about the sender's own domain, is no evidence: Gmail may have judged another From, and
        # temperror and permerror prove nothing for the sender either.
        own = f"header.from={domain}" in dmarc_results[0] and dmarc_results[0][0] == "dmarc=none"
        return "dmarc_none" if own else ""
    return "dkim_other_domain" if any(words[0] == "dkim=pass" for words in results) else "no_dmarc"


def headers_verified(lines: Sequence[tuple[str, str]]) -> bool:
    """Whether the single From's domain has Gmail's topmost verdict with DMARC pass, or DKIM pass for exactly
    that domain, and no DMARC fail. ``lines`` are the message's (name, value) headers in message order."""
    message = Message()
    for name, value in lines:
        message.set_raw(name, value)  # appended: the topmost verdict stays first
    return _verified(message, _sender(_raw_headers(message, "from")))


#: The text parts that are the message itself when they have no name.
_BODY_TYPES = frozenset({"text/plain", "text/html", "text/calendar"})


#: The first bytes of a file that holds others inside (zip and its kin, 7z, rar, gzip, an old Office file).
_CONTAINERS = (
    b"PK\x03\x04",
    b"PK\x05\x06",
    b"7z\xbc\xaf",
    b"Rar!",
    b"\x1f\x8b",
    b"\xd0\xcf\x11\xe0",
    b"\x78\x9f\x3e\x22",
)


def _container(data: bytes) -> bool:
    return data.startswith(_CONTAINERS)


_PICTURES = (b"GIF87a", b"GIF89a", b"II*\x00", b"MM\x00*", b"BM", b"\xd7\xcd\xc6\x9a", b"\x00\x00\x01\x00")


def _picture(data: bytes) -> bool:
    """Whether the first bytes are those of a photo format (JPEG and PNG are told by ``kind_of`` already)."""
    return (
        data.startswith(
            (b"GIF87a", b"GIF89a", b"II*\x00", b"MM\x00*", b"BM", b"\xd7\xcd\xc6\x9a", b"\x00\x00\x01\x00")
        )
        or data[40:44] == b" EMF"
        or data.lstrip().startswith((b"<svg", b"<?xml"))
        or (data[:4] == b"RIFF" and data[8:12] == b"WEBP")
        or data[4:8] == b"ftyp"
    )


def _opaque(file: MediaFile) -> bool:
    """Whether a file may hold others inside (a zip, a saved message): only PDFs, images and XML do not.

    The first bytes decide, not the declared type: a zip sent as image/png is still a zip."""
    if kind_of(file.data) is not None:
        return False
    if file.mime.startswith("image/"):
        return not _picture(file.data)
    return not file.data.lstrip(b"\xef\xbb\xbf \t\r\n").startswith(b"<?xml")


def _disguised(part: Message) -> bool:
    """Whether an unnamed text part is a file in disguise: its first bytes tell a PDF, a photo or a zip."""
    payload = part.get_payload(decode=True)
    data = payload if isinstance(payload, bytes) else b""
    return kind_of(data) is not None or _container(data)


def _encoded_message(part: Message) -> bool:
    """Whether an attached message was sent encoded: the parser does not open it."""
    encoding = str(part["Content-Transfer-Encoding"] or "").strip().lower()
    return part.get_content_maintype() == "message" and (
        not part.is_multipart() or encoding in {"base64", "quoted-printable"}
    )


def _everything(raw: bytes) -> EveryFile:
    """Every file part of a message, those of attached messages too, and whether none was left out.

    A file that may hold others inside leaves it incomplete: what is in there was not seen.
    """
    message = _bounded_parse(raw)
    files: list[MediaFile] = []
    complete = True
    for part in message.walk():
        if part.is_multipart() or part.get_content_maintype() == "message":
            complete = complete and not _encoded_message(part)
            continue
        try:
            name = part.get_filename()
        except UnicodeError:
            complete = False
            continue
        if not name and part.get_content_type() in _BODY_TYPES and not _disguised(part):
            continue
        if len(files) >= _MAX_NAMES:
            return EveryFile(tuple(files), False)
        file = _file(part)
        complete = complete and not _opaque(file)
        files.append(file)
    return EveryFile(tuple(files), complete)


def _attached(raw: bytes, *, inline: bool = False) -> tuple[MediaFile, ...]:
    return tuple(_file(part) for part in _files(_bounded_parse(raw), inline=inline))


def _is_report(message: Message) -> bool:
    return message.get_content_type() == "multipart/report" and (
        str(message.get_param("report-type", "")).lower() == "delivery-status"
    )


def _addressed_to(message: Message) -> tuple[str, ...]:
    return _addresses(_raw_headers(message, "to") + _raw_headers(message, "cc"))


def _plain_addressed_to(message: Message) -> tuple[str, ...]:
    """Return the To and Cc addresses only when both headers are plain, else none (R-G81).

    The automatic receipt trusts these, and DKIM covers only some headers: a repeated To or Cc may have been
    added by a relay, and the lax parser reads ``ventas@x.com <other@y.com>`` as two addresses. Either case
    answers none, so the mail asks.
    """
    to, cc = _raw_headers(message, "to"), _raw_headers(message, "cc")
    if len(to) > 1 or len(cc) > 1:
        return ()
    try:
        strict = getaddresses([_line_of_addresses(v) for v in to + cc], strict=True)
    except RecursionError:
        return ()
    if any(not address for _, address in strict):
        return ()
    return _addresses(to + cc)


def _of_headers(meta: _Meta) -> ReadMail:
    """What a message's headers say about who is in it, read as :func:`_parsed` reads them."""
    message = Message()
    for name, value in meta.lines:
        message.set_raw(name, value)  # appended: the topmost verdict stays first
    sender = _sender(_raw_headers(message, "from"))
    return ReadMail(
        meta.id,
        meta.thread_id,
        meta.labels,
        meta.received,
        sender=sender,
        report=_is_report(message),
        recipients=_addressed_to(message),
        plain_recipients=_plain_addressed_to(message),
        verified=not meta.sent and _verified(message, sender),
        unproven="" if meta.sent else _unproven(message, sender),
    )


def _parsed(meta: _Meta, raw: bytes) -> ReadMail:
    message = _bounded_parse(raw)
    sender = _sender(_raw_headers(message, "from"))
    report = _is_report(message)
    bounced = ""
    ours = sender == _MAIL_SYSTEM and not meta.sent and _dmarc_pass(_verdict(message), _MAIL_DOMAIN)
    failures = _failures(message) if report and ours else []
    failed_to: tuple[str, ...] = ()
    if failures:
        failed_to = tuple(filter(None, map(_recipient, failures)))[:_MAX_NAMES]
        found = _MESSAGE_ID.search(str(message.get("In-Reply-To", "")))
        bounced = found.group(0) if found else ""
    names = (_line(_filename(part)) for part in _files(message))
    return ReadMail(
        meta.id,
        meta.thread_id,
        meta.labels,
        meta.received,
        sender=sender,
        subject=_line(message.get("Subject")),
        attachment_names=tuple(names),
        send_id=_line(message.get(SEND_HEADER)),
        report=report,
        bounced_id=bounced,
        failed_to=failed_to,
        address_unknown=bool(failures) and all(map(_no_such_address, failures)),
        body=_body(message),
        html_text=_html_text(message),
        recipients=_addressed_to(message),
        plain_recipients=_plain_addressed_to(message),
        verified=not meta.sent and _verified(message, sender),
        unproven="" if meta.sent else _unproven(message, sender),
    )


def _mime(draft: MailDraft, send_id: str, thread: list[_Meta]) -> EmailMessage:
    """Return the mail as MIME; ``thread`` is the messages a reply answers."""
    addresses = (*draft.to, *draft.cc)
    if not draft.to or not all(is_mail_address(address) for address in addresses):
        raise ValueError("a draft needs plain mail addresses")
    message = EmailMessage()
    message["To"] = ", ".join(draft.to)
    if draft.cc:
        message["Cc"] = ", ".join(draft.cc)
    subject = draft.subject
    # A thread holding only drafts has nothing to reply to: it keeps the subject given.
    if draft.thread_id is not None and thread:
        ids = [m.group(0) for e in thread if (m := _MESSAGE_ID.search(e.headers.get("message-id", "")))]
        first = _line(thread[0].headers.get("subject"))
        subject = first if first.lower().startswith("re:") else f"Re: {first}"
        if ids:
            message["In-Reply-To"] = ids[-1]
            message["References"] = " ".join(ids[-_MAX_REFERENCES:])
    names = [file.name for file in draft.files]
    if any("\r" in value or "\n" in value for value in (subject, send_id, *names)):
        raise ValueError("a header value holds a line break")
    message["Subject"] = subject
    message[SEND_HEADER] = send_id
    message.set_content(draft.body)
    if draft.html:
        message.add_alternative(draft.html, subtype="html")
    for file in draft.files:
        maintype, _, subtype = file.mime.partition("/")
        message.add_attachment(file.data, maintype=maintype, subtype=subtype, filename=file.name)
    return message


class GmailCompanyMail:
    """One Google account's mailbox as the ``CompanyMail`` port. Long-lived."""

    def __init__(
        self,
        http: httpx.AsyncClient,
        tokens: TokenSource,
        account: str,
        *,
        timeout_s: float,
        max_message_bytes: int,
    ) -> None:
        self._http = http
        self._tokens = tokens
        self._account = account
        self._timeout_s = timeout_s
        self._max_bytes = max_message_bytes

    async def save_draft(self, draft: MailDraft, send_id: str, draft_id: str | None = None) -> SavedDraft:
        """Create or replace a draft (R-Q9)."""
        async with storage_errors():
            thread = [] if draft.thread_id is None else await self._thread(draft.thread_id)
            mime = _mime(draft, send_id, [m for m in thread if "DRAFT" not in m.labels])
            message: dict[str, str] = {"raw": base64.urlsafe_b64encode(mime.as_bytes()).decode()}
            if draft.thread_id is not None:
                message["threadId"] = draft.thread_id
            method, path = ("POST", "drafts") if draft_id is None else ("PUT", f"drafts/{_path_id(draft_id)}")
            try:
                body = await self._request(method, path, json_body={"message": message})
            except GoogleError as err:
                if err.status == httpx.codes.NOT_FOUND and draft_id is not None:
                    raise DraftGone() from err
                raise
            return SavedDraft(_text(body.get("id")), _text(_object(body.get("message")).get("threadId")))

    async def send_draft(self, draft_id: str) -> SentMail:
        """Send a saved draft (R-Q9)."""
        async with storage_errors():
            try:
                body = await self._request("POST", "drafts/send", json_body={"id": draft_id})
            except GoogleError as err:
                if err.status == httpx.codes.NOT_FOUND:
                    raise DraftGone() from err
                raise
            return SentMail(_text(body.get("id")), _text(body.get("threadId")))

    async def find_sent(self, send_id: str, since: datetime | None, thread_id: str | None) -> SentMail | None:
        """Look for the bot's header among the sent messages (E-D352).

        Raises:
            StorageUnavailable: Sent holds more than can be checked, so "not there" cannot be said.
        """
        async with storage_errors():
            for meta in [] if thread_id is None else await self._thread(thread_id):
                if meta.sent and meta.headers.get(SEND_HEADER.lower()) == send_id:
                    return SentMail(meta.id, meta.thread_id)
            if since is None:
                return None
            query = f"in:sent after:{int((since - _CLOCK_SLACK).timestamp())}"
            async for message_id in self._listed(query, strict=True):
                found = await self._metadata(message_id)
                if found is not None and found.sent and found.headers.get(SEND_HEADER.lower()) == send_id:
                    return SentMail(found.id, found.thread_id)
            return None

    async def send_id_of(self, thread_id: str, message_id_header: str) -> str:
        """Return the ``send_id`` of the sent message a delivery report names (R-Q10)."""
        async with storage_errors():
            for meta in await self._thread(thread_id):
                if meta.sent and meta.headers.get("message-id", "").strip() == message_id_header:
                    return meta.headers.get(SEND_HEADER.lower(), "")
            return ""

    async def thread_messages(self, thread_id: str) -> tuple[str, ...]:
        """Return the thread's messages that are not drafts (R-Q11)."""
        async with storage_errors():
            return tuple(m.id for m in await self._thread(thread_id) if "DRAFT" not in m.labels)

    async def thread_headers(self, thread_id: str) -> tuple[ReadMail, ...]:
        """Return the thread's messages, drafts left out, from one request of their headers."""
        async with storage_errors():
            found = await self._thread(thread_id)
            return tuple(_of_headers(m) for m in found if "DRAFT" not in m.labels)

    async def read(self, message_id: str) -> ReadMail | None:
        """Return one message; one over the byte or part cap comes with its headers only."""
        async with storage_errors():
            try:
                body = await self._request("GET", f"messages/{_path_id(message_id)}", {"format": "raw"})
                raw = base64.urlsafe_b64decode(_text(body.get("raw")))
                snippet = _line(unescape(str(body.get("snippet", ""))))
                parsed = await asyncio.to_thread(_parsed, _meta(body), raw)
                return replace(parsed, snippet=snippet)
            except (_TooLarge, RecursionError):
                return await self._headers_only(message_id)
            except ValueError as err:
                raise GoogleError() from err
            except GoogleError as err:
                if err.status == httpx.codes.NOT_FOUND:
                    return None
                raise

    async def attachments(self, message_id: str, *, inline: bool = False) -> tuple[MediaFile, ...]:
        """Return a message's files (R-Q38); ``inline`` keeps the small images its body shows."""
        async with storage_errors():
            try:
                body = await self._request("GET", f"messages/{_path_id(message_id)}", {"format": "raw"})
                raw = base64.urlsafe_b64decode(_text(body.get("raw")))
                return await asyncio.to_thread(partial(_attached, inline=inline), raw)
            except (_TooLarge, RecursionError):
                return ()
            except ValueError as err:
                raise GoogleError() from err
            except GoogleError as err:
                if err.status == httpx.codes.NOT_FOUND:
                    return ()
                raise

    async def every_file(self, message_id: str) -> EveryFile:
        """Return every file of a message (R-G79); one unreadable, too large or cut is not complete."""
        async with storage_errors():
            try:
                body = await self._request("GET", f"messages/{_path_id(message_id)}", {"format": "raw"})
                raw = base64.urlsafe_b64decode(_text(body.get("raw")))
                return await asyncio.to_thread(_everything, raw)
            except (_TooLarge, RecursionError):
                return EveryFile((), False)
            except ValueError as err:
                raise GoogleError() from err
            except GoogleError as err:
                if err.status == httpx.codes.NOT_FOUND:
                    return EveryFile((), False)
                raise

    async def cursor_now(self) -> str:
        """Return the mailbox's history id."""
        async with storage_errors():
            return _text((await self._request("GET", "profile")).get("historyId"))

    async def new_since(self, cursor: str) -> NewMail:
        """Return the messages added, or given the ``SENT`` or ``INBOX`` label, since ``cursor`` (R-Q10)."""
        async with storage_errors():
            params: dict[str, Any] = {
                "startHistoryId": cursor,
                "historyTypes": ["messageAdded", "labelAdded"],
                "maxResults": _PAGE_SIZE,
            }
            ids: dict[str, None] = {}
            after = cursor
            for _ in range(_MAX_PAGES):
                try:
                    body = await self._request("GET", "history", params)
                except GoogleError as err:
                    if err.status == httpx.codes.NOT_FOUND:
                        raise HistoryGone() from err
                    raise
                for record in _items(body, "history"):
                    after = _text(record.get("id"))
                    # A message moved from Spam to the Inbox gains INBOX and was never routed.
                    relabelled = [
                        e
                        for e in _items(record, "labelsAdded")
                        if {"SENT", "INBOX"} & set(e.get("labelIds", []))
                    ]
                    for entry in (*_items(record, "messagesAdded"), *relabelled):
                        ids[_text(_object(entry.get("message")).get("id"))] = None
                if not (token := body.get("nextPageToken")):
                    return NewMail(tuple(ids), _text(body.get("historyId")))
                params["pageToken"] = token
            # More is waiting: the next call starts after the last record read.
            return NewMail(tuple(ids), after)

    async def search_since(self, day: date) -> tuple[str, ...]:
        """Return the messages from ``day``, oldest first, for a cursor that is gone (R-Q10)."""
        async with storage_errors():
            # Gmail's ``after:`` counts days in the mailbox's own zone: start one day earlier.
            query = f"-in:draft after:{day - timedelta(days=1):%Y/%m/%d}"
            listed = self._listed(query, strict=False, pages=_CATCH_UP_PAGES)
            return tuple(reversed([message_id async for message_id in listed]))

    async def search_from(self, senders: tuple[str, ...], day: date) -> tuple[str, ...]:
        """Return the messages from ``day`` the mailbox finds from ``senders``, oldest first (R-TX18)."""
        terms = _from_terms(senders)
        if not terms:
            return ()
        async with storage_errors():
            query = f"-in:draft after:{day - timedelta(days=1):%Y/%m/%d} ({' OR '.join(terms)})"
            listed = self._listed(query, strict=False, pages=_CATCH_UP_PAGES)
            return tuple(reversed([message_id async for message_id in listed]))

    async def _listed(self, query: str, *, strict: bool, pages: int = _MAX_PAGES) -> AsyncIterator[str]:
        """Yield the ids a search finds, newest first; ``strict`` refuses to stop short."""
        params: dict[str, Any] = {"q": query, "maxResults": _PAGE_SIZE}
        for _ in range(pages):
            body = await self._request("GET", "messages", params)
            for item in _items(body, "messages"):
                yield _text(item.get("id"))
            if not (token := body.get("nextPageToken")):
                return
            params["pageToken"] = token
        if strict:
            raise StorageUnavailable("too many messages to check")
        logger.warning("mail search cut at %s pages: older messages are left unread", pages)

    async def _headers_only(self, message_id: str) -> ReadMail | None:
        meta = await self._metadata(message_id)
        if meta is None:
            return None
        return replace(
            _of_headers(meta),
            subject=_line(meta.headers.get("subject")),
            send_id=_line(meta.headers.get(SEND_HEADER.lower())),
            oversized=True,
        )

    async def _metadata(self, message_id: str) -> _Meta | None:
        params = {"format": "metadata", "metadataHeaders": list(_METADATA)}
        try:
            return _meta(await self._request("GET", f"messages/{_path_id(message_id)}", params))
        except GoogleError as err:
            if err.status == httpx.codes.NOT_FOUND:
                return None
            raise

    async def _thread(self, thread_id: str) -> list[_Meta]:
        """Return the thread's messages, oldest first; none when it is gone."""
        params = {"format": "metadata", "metadataHeaders": list(_METADATA)}
        try:
            body = await self._request("GET", f"threads/{_path_id(thread_id)}", params)
        except GoogleError as err:
            if err.status == httpx.codes.NOT_FOUND:
                return []
            raise
        return [_meta(item) for item in _items(body, "messages")]

    async def _request(
        self,
        method: str,
        path: str,
        params: Mapping[str, Any] | None = None,
        *,
        json_body: Mapping[str, object] | None = None,
    ) -> dict[str, Any]:
        """Return the answer's JSON object, reading no more than the byte cap.

        Raises:
            GoogleError: Gmail answers with an error or a malformed body.
            _TooLarge: the body passed the cap.
        """
        headers = auth_headers(await self._tokens.token())
        async with self._http.stream(
            method,
            f"{API}/{path}",
            params=params,
            json=json_body,
            headers=headers,
            timeout=self._timeout_s,
        ) as response:
            cap = self._max_bytes if response.is_success else _ERROR_MAX_BYTES
            data = bytearray()
            async for chunk in response.aiter_bytes():
                data += chunk
                if len(data) > cap:
                    if response.is_success:
                        raise _TooLarge()
                    break
            if not response.is_success:
                # Read, so a 403 that names a rate limit is told apart from a refusal.
                raise_google_error(httpx.Response(response.status_code, content=bytes(data)), self._account)
        try:
            return _object(json.loads(bytes(data)))
        except ValueError as err:
            raise GoogleError() from err
