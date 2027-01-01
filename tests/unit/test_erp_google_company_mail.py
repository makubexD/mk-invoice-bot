"""The company mailbox over Gmail, with Gmail faked at the transport."""

import base64
import json
from collections.abc import AsyncIterator
from datetime import UTC, date, datetime
from email import message_from_bytes
from email.message import EmailMessage
from email.policy import default
from typing import Any

import httpx
import pytest

from invoicebot.erp_google import company_mail
from invoicebot.erp_google.company_mail import GmailCompanyMail, _from_terms
from invoicebot.kernel.files import MediaFile
from invoicebot.kernel.mail import (
    DraftGone,
    HistoryGone,
    MailDraft,
    NewMail,
    ReadMail,
    SavedDraft,
    SentMail,
)
from invoicebot.kernel.storage import StorageRefused, StorageUnavailable
from invoicebot.mime import MAX_ONE_HEADER_BYTES

SINCE = datetime(2026, 12, 8, 10, 0, tzinfo=UTC)
CAP = 20_000


class _Tokens:
    async def token(self) -> str:
        return "token"


class FakeGmail:
    """Answers by ``METHOD path``; a value that is a status int is an error."""

    def __init__(self) -> None:
        self.answers: dict[str, Any] = {}
        self.requests: list[httpx.Request] = []

    def handle(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        path = request.url.path.removeprefix("/gmail/v1/users/me/")
        key = f"{request.method} {path}"
        if key == "GET messages/m1" and request.url.params.get("format") == "metadata":
            key += " metadata"
        answer = self.answers.get(key, 404)
        if isinstance(answer, int):
            return httpx.Response(answer, json={"error": {}})
        return httpx.Response(200, json=answer)

    def raw_of(self, index: int = -1) -> EmailMessage:
        body = json.loads(self.requests[index].content)
        return message_from_bytes(base64.urlsafe_b64decode(body["message"]["raw"]), policy=default)


@pytest.fixture
def gmail() -> FakeGmail:
    return FakeGmail()


@pytest.fixture
async def mail(gmail: FakeGmail) -> AsyncIterator[GmailCompanyMail]:
    async with httpx.AsyncClient(transport=httpx.MockTransport(gmail.handle)) as http:
        yield GmailCompanyMail(http, _Tokens(), "company", timeout_s=5, max_message_bytes=CAP)


def meta(message_id: str, labels: list[str], **headers: str) -> dict[str, Any]:
    named = [{"name": name.replace("_", "-"), "value": value} for name, value in headers.items()]
    return {
        "id": message_id,
        "threadId": "t1",
        "labelIds": labels,
        "internalDate": "1796724000000",
        "payload": {"headers": named},
    }


def raw(text: str, labels: list[str]) -> dict[str, Any]:
    data = base64.urlsafe_b64encode(text.replace("\n", "\r\n").encode()).decode()
    return {"id": "m1", "threadId": "t1", "labelIds": labels, "internalDate": "1796724000000", "raw": data}


#: What Gmail writes on its own delivery report, with invented signature values.
VERDICT = (
    'mx.google.com;\n dkim=pass header.i=@googlemail.com header.s=s1 header.b="abc;def";\n'
    " spf=none (google.com: postmaster@mail.example.com is not permitted) smtp.helo=mail.example.com;\n"
    " dmarc=pass (p=QUARANTINE sp=QUARANTINE dis=NONE) header.from=googlemail.com"
)


def report(sender: str, action: str, *verdicts: str, status: str = "") -> str:
    stamped = "".join(f"Authentication-Results: {v}\n" for v in verdicts or (VERDICT,))
    return (
        stamped + f"From: Mail Delivery Subsystem <{sender}>\n"
        "In-Reply-To: <abc@mail.example.com>\n"
        'Content-Type: multipart/report; report-type=delivery-status; boundary="b"\n\n'
        "--b\nContent-Type: text/plain\n\nNo llego.\n"
        "--b\nContent-Type: message/delivery-status\n\n"
        "Reporting-MTA: dns; example.com\n\n"
        f"Final-Recipient: rfc822; nobody@example.invalid\nAction: {action}\nStatus: {status}\n\n"
        "--b--\n"
    )


async def test_new_draft_carries_the_send_header_and_its_files(
    gmail: FakeGmail, mail: GmailCompanyMail
) -> None:
    """R-Q9: a new draft holds the addresses, the subject, the files and the bot's send id."""
    gmail.answers["POST drafts"] = {"id": "r1", "message": {"id": "m9", "threadId": "t1"}}
    draft = MailDraft(
        ("buyer@example.com",),
        "Hola",
        subject="Cotizacion 1",
        cc=("seller@example.com",),
        files=(MediaFile(b"%PDF", "application/pdf", "COT-1.pdf"),),
    )

    assert await mail.save_draft(draft, "send-1") == SavedDraft("r1", "t1")

    sent = gmail.raw_of()
    assert (sent["To"], sent["Cc"], sent["Subject"]) == (
        "buyer@example.com",
        "seller@example.com",
        "Cotizacion 1",
    )
    assert sent["X-Invoicebot-Send"] == "send-1"
    assert [part.get_filename() for part in sent.iter_attachments()] == ["COT-1.pdf"]


async def test_reply_answers_the_threads_last_real_message_id(
    gmail: FakeGmail, mail: GmailCompanyMail
) -> None:
    """R-Q9: a reply takes In-Reply-To and References from the Message-IDs Gmail holds, drafts left out."""
    gmail.answers["GET threads/t1"] = {
        "messages": [
            meta("a", ["INBOX"], Message_ID="<one@example.com>", Subject="Pedido"),
            meta("b", ["SENT"], Message_ID="<two@mail.example.com>", Subject="Re: Pedido"),
            meta("c", ["DRAFT"], Message_ID="<draft@example.com>"),
        ]
    }
    gmail.answers["PUT drafts/r1"] = {"id": "r1", "message": {"threadId": "t1"}}
    draft = MailDraft(("buyer@example.com",), "Va", thread_id="t1")

    await mail.save_draft(draft, "send-2", "r1")

    sent = gmail.raw_of()
    assert sent["Subject"] == "Re: Pedido"
    assert sent["In-Reply-To"] == "<two@mail.example.com>"
    assert sent["References"] == "<one@example.com> <two@mail.example.com>"
    assert json.loads(gmail.requests[-1].content)["message"]["threadId"] == "t1"


@pytest.mark.parametrize(
    "draft",
    [
        MailDraft(("a@example.com\nBcc: x@example.com",), "b", subject="s"),
        MailDraft(("a@example.com,x@example.com",), "b", subject="s"),
        MailDraft((), "b", subject="s"),
        MailDraft(("a@example.com",), "b", subject="s\r\nBcc: x@example.com"),
        MailDraft(("a@example.com",), "b", files=(MediaFile(b"x", "text/plain", "a\nb"),)),
    ],
)
async def test_header_injection_is_refused_before_any_call(
    gmail: FakeGmail, mail: GmailCompanyMail, draft: MailDraft
) -> None:
    """R-Q9: no line break or second address reaches a header."""
    with pytest.raises(ValueError, match=r"plain mail addresses|line break"):
        await mail.save_draft(draft, "send-1")
    assert gmail.requests == []


async def test_send_and_a_draft_that_is_gone(gmail: FakeGmail, mail: GmailCompanyMail) -> None:
    """R-Q9: sending gives the sent message's id; a missing draft is its own error."""
    gmail.answers["POST drafts/send"] = {"id": "m2", "threadId": "t1"}
    assert await mail.send_draft("r1") == SentMail("m2", "t1")

    del gmail.answers["POST drafts/send"]
    with pytest.raises(DraftGone):
        await mail.send_draft("r1")
    with pytest.raises(DraftGone):
        await mail.save_draft(MailDraft(("a@example.com",), "b", subject="s"), "send-1", "r1")


async def test_find_sent_looks_in_the_thread_then_in_sent(gmail: FakeGmail, mail: GmailCompanyMail) -> None:
    """R-Q9, E-D352: a send is found by its header, first in its thread."""
    gmail.answers["GET threads/t1"] = {"messages": [meta("a", ["SENT"], X_Invoicebot_Send="send-1")]}
    assert await mail.find_sent("send-1", SINCE, "t1") == SentMail("a", "t1")

    gmail.answers["GET messages"] = {"messages": [{"id": "m1"}]}
    gmail.answers["GET messages/m1 metadata"] = meta("m1", ["SENT"], X_Invoicebot_Send="send-2")
    assert await mail.find_sent("send-2", SINCE, None) == SentMail("m1", "t1")
    assert gmail.requests[-2].url.params["q"].startswith("in:sent after:")
    assert await mail.find_sent("send-3", SINCE, None) is None


async def test_a_saved_draft_or_a_copied_header_is_not_a_send(
    gmail: FakeGmail, mail: GmailCompanyMail
) -> None:
    """E-D352: only a message labelled SENT counts."""
    gmail.answers["GET threads/t1"] = {
        "messages": [
            meta("d", ["DRAFT"], X_Invoicebot_Send="send-1"),
            meta("i", ["INBOX"], X_Invoicebot_Send="send-1"),
        ]
    }
    gmail.answers["GET messages"] = {}

    assert await mail.find_sent("send-1", SINCE, "t1") is None


async def test_find_sent_never_says_no_after_reading_only_part(
    gmail: FakeGmail, mail: GmailCompanyMail
) -> None:
    """R-Q9: a Sent list too long to check is not "not there", so nothing is sent again."""
    gmail.answers["GET messages"] = {"nextPageToken": "more"}

    with pytest.raises(StorageUnavailable):
        await mail.find_sent("send-1", SINCE, None)


async def test_send_id_of_the_message_a_report_names(gmail: FakeGmail, mail: GmailCompanyMail) -> None:
    """R-Q10: the report's Message-ID leads to the bot's send id, in the thread."""
    gmail.answers["GET threads/t1"] = {
        "messages": [meta("a", ["SENT"], Message_Id="<abc@mail.example.com>", X_Invoicebot_Send="send-1")]
    }

    assert await mail.send_id_of("t1", "<abc@mail.example.com>") == "send-1"
    assert await mail.send_id_of("t1", "<other@mail.example.com>") == ""


async def test_read_a_customer_mail(gmail: FakeGmail, mail: GmailCompanyMail) -> None:
    """R-Q10: sender, subject, labels and attachment names of one message."""
    text = (
        "From: Buyer <Buyer@Example.com>\nSubject: Re: Pedido\n"
        'Content-Type: multipart/mixed; boundary="b"\n\n'
        "--b\nContent-Type: text/plain\n\nSi\n"
        '--b\nContent-Type: application/pdf\nContent-Disposition: attachment; filename="pago.pdf"\n\nx\n'
        "--b--\n"
    )
    gmail.answers["GET messages/m1"] = raw(text, ["INBOX"])

    read = await mail.read("m1")

    assert read is not None
    assert (read.sender, read.subject, read.attachment_names) == (
        "buyer@example.com",
        "Re: Pedido",
        ("pago.pdf",),
    )
    assert (read.sent, read.report, read.bounced_id, read.send_id) == (False, False, "", "")


@pytest.mark.parametrize(
    ("sender", "action", "bounced"),
    [
        ("mailer-daemon@googlemail.com", "failed", "<abc@mail.example.com>"),
        ("mailer-daemon@googlemail.com", "delayed", ""),
        ("mailer-daemon@example.com", "failed", ""),
    ],
)
async def test_only_gmails_failed_report_is_a_bounce(
    gmail: FakeGmail, mail: GmailCompanyMail, sender: str, action: str, bounced: str
) -> None:
    """R-Q10, E-D352: a delayed report or one from elsewhere is a report but not a bounce."""
    gmail.answers["GET messages/m1"] = raw(report(sender, action), ["INBOX"])

    read = await mail.read("m1")

    assert read is not None
    assert (read.report, read.bounced_id) == (True, bounced)


@pytest.mark.parametrize(
    "verdicts",
    [
        ("",),
        ("mx.google.com; dmarc=fail (p=QUARANTINE) header.from=googlemail.com",),
        ("mx.google.com; dmarc=pass header.from=example.com",),
        ("mx.example.com; dmarc=pass header.from=googlemail.com",),
        ('mx.google.com; spf=pass (domain of "a; dmarc=pass header.from=googlemail.com"@example.com)',),
        ("mx.google.com; dkim=pass header.i=@googlemail.com",),
        # The sender's own header sits under the one Gmail adds.
        ("mx.google.com; dmarc=fail header.from=googlemail.com", VERDICT),
    ],
)
async def test_a_report_gmail_does_not_vouch_for_is_no_bounce(
    gmail: FakeGmail, mail: GmailCompanyMail, verdicts: tuple[str, ...]
) -> None:
    """R-Q10, E-D357: a report written in Gmail's name but not passing its checks changes nothing."""
    text = report("mailer-daemon@googlemail.com", "failed", *verdicts)
    gmail.answers["GET messages/m1"] = raw(text, ["INBOX"])

    read = await mail.read("m1")

    assert read is not None
    assert (read.report, read.bounced_id) == (True, "")


async def test_a_message_over_the_cap_comes_with_its_headers_only(
    gmail: FakeGmail, mail: GmailCompanyMail
) -> None:
    """R-Q10: a large mail is still routed by its thread, without reading its body."""
    gmail.answers["GET messages/m1"] = raw("From: a@example.com\n\n" + "x" * CAP, ["INBOX"])
    gmail.answers["GET messages/m1 metadata"] = meta("m1", ["INBOX"], From="a@example.com", Subject="Fotos")

    read = await mail.read("m1")

    assert read is not None
    assert (read.sender, read.subject, read.attachment_names) == ("a@example.com", "Fotos", ())
    assert read.oversized


async def test_a_deleted_message_reads_as_none(mail: GmailCompanyMail) -> None:
    """R-Q10: a draft that history named and that is gone is nothing."""
    assert await mail.read("m1") is None


async def test_new_since_reports_added_and_newly_sent(gmail: FakeGmail, mail: GmailCompanyMail) -> None:
    """R-Q10: added messages and messages that gain SENT, each once."""
    gmail.answers["GET history"] = {
        "historyId": "9",
        "history": [
            {"id": "7", "messagesAdded": [{"message": {"id": "a"}}]},
            {"id": "8", "labelsAdded": [{"message": {"id": "b"}, "labelIds": ["SENT"]}]},
            {"id": "9", "labelsAdded": [{"message": {"id": "c"}, "labelIds": ["IMPORTANT"]}]},
        ],
    }

    assert await mail.new_since("5") == NewMail(("a", "b"), "9")


async def test_new_since_reports_a_message_moved_from_spam_to_inbox(
    gmail: FakeGmail, mail: GmailCompanyMail
) -> None:
    """A message that gains INBOX (out of Spam) is read, once, though it was never added since."""
    gmail.answers["GET history"] = {
        "historyId": "9",
        "history": [
            {"id": "8", "labelsAdded": [{"message": {"id": "s"}, "labelIds": ["INBOX"]}]},
            {"id": "9", "messagesAdded": [{"message": {"id": "s"}}]},
        ],
    }

    assert await mail.new_since("5") == NewMail(("s",), "9")


async def test_new_since_stops_at_its_page_limit_after_the_last_record(
    gmail: FakeGmail, mail: GmailCompanyMail
) -> None:
    """R-Q10: what is left is read at the next check."""
    gmail.answers["GET history"] = {"historyId": "99", "history": [{"id": "7"}], "nextPageToken": "n"}

    assert await mail.new_since("5") == NewMail((), "7")


async def test_history_gone_and_the_search_that_replaces_it(gmail: FakeGmail, mail: GmailCompanyMail) -> None:
    """R-Q10: a refused cursor is its own error; the search leaves drafts out, oldest first."""
    with pytest.raises(HistoryGone):
        await mail.new_since("1")

    gmail.answers["GET messages"] = {"messages": [{"id": "new"}, {"id": "old"}]}
    gmail.answers["GET profile"] = {"historyId": "12"}
    assert await mail.search_since(date(2026, 12, 8)) == ("old", "new")
    assert gmail.requests[-1].url.params["q"] == "-in:draft after:2026/12/07"
    assert await mail.cursor_now() == "12"


@pytest.mark.parametrize(
    ("status", "reason", "error"),
    [
        (403, "forbidden", StorageRefused),
        (403, "rateLimitExceeded", StorageUnavailable),
        (503, "backendError", StorageUnavailable),
    ],
)
async def test_gmail_failures_become_the_port_errors(
    status: int, reason: str, error: type[Exception]
) -> None:
    """R-Q9: a refusal and a failure worth retrying are told apart."""

    def handle(_: httpx.Request) -> httpx.Response:
        return httpx.Response(status, json={"error": {"errors": [{"reason": reason}]}})

    async with httpx.AsyncClient(transport=httpx.MockTransport(handle)) as http:
        mail = GmailCompanyMail(http, _Tokens(), "company", timeout_s=5, max_message_bytes=CAP)
        with pytest.raises(error) as caught:
            await mail.send_draft("r1")
    assert type(caught.value) is error


async def test_a_message_of_too_many_parts_comes_with_its_headers_only(
    gmail: FakeGmail, mail: GmailCompanyMail
) -> None:
    """R-Q10: parsing costs by the part, so a mail of very many parts is not parsed to its end."""
    text = 'From: a@example.com\nContent-Type: multipart/mixed; boundary="b"\n\n' + "--b\n\n" * 250
    gmail.answers["GET messages/m1"] = raw(text + "--b--\n", ["INBOX"])
    gmail.answers["GET messages/m1 metadata"] = meta("m1", ["INBOX"], From="a@example.com", Subject="Partes")

    read = await mail.read("m1")

    assert read is not None
    assert (read.subject, read.attachment_names) == ("Partes", ())


async def test_direction_and_control_characters_are_dropped(gmail: FakeGmail, mail: GmailCompanyMail) -> None:
    """R-Q10: a received subject cannot reorder or hide what the chat shows."""
    gmail.answers["GET messages/m1"] = raw("From: a@example.com\nSubject: pago‮fdp.exe​\n\nx", [])

    read = await mail.read("m1")

    assert read is not None
    assert read.subject == "pagofdp.exe"


async def test_without_a_start_time_only_the_thread_is_searched(
    gmail: FakeGmail, mail: GmailCompanyMail
) -> None:
    """E-D180: an old failed send is looked for in its thread, never through all of Sent."""
    gmail.answers["GET threads/t1"] = {"messages": []}

    assert await mail.find_sent("send-1", None, "t1") is None
    assert [request.url.path.rsplit("/", 2)[1] for request in gmail.requests] == ["threads"]


async def test_a_draft_with_html_carries_both_parts(gmail: FakeGmail, mail: GmailCompanyMail) -> None:
    """R-Q56: the mail leaves as plain text and as HTML."""
    gmail.answers["POST drafts"] = {"id": "r1", "message": {"id": "m9", "threadId": "t1"}}

    await mail.save_draft(MailDraft(("a@example.com",), "Hola", "S", html="<p>Hola</p>"), "send-1")

    sent = gmail.raw_of()
    assert sent.get_content_type() == "multipart/alternative"
    parts = [(part.get_content_type(), part.get_content().strip()) for part in sent.iter_parts()]
    assert parts == [("text/plain", "Hola"), ("text/html", "<p>Hola</p>")]


async def test_read_gives_the_snippet_as_one_line(gmail: FakeGmail, mail: GmailCompanyMail) -> None:
    """R-Q57: Gmail's snippet, unescaped and without line breaks."""
    body = raw("From: a@example.com\nSubject: S\n\nHola\n", ["INBOX"])
    gmail.answers["GET messages/m1"] = {**body, "snippet": "Precio &amp; plazo\r\nmanana"}

    read = await mail.read("m1")

    assert read is not None
    assert read.snippet.split() == ["Precio", "&", "plazo", "manana"]
    assert "\n" not in read.snippet


@pytest.mark.parametrize(
    ("text", "body"),
    [
        (
            'Content-Type: multipart/mixed; boundary="b"\n\n'
            '--b\nContent-Type: text/plain\nContent-Disposition: attachment; filename="a.txt"\n\n9 falso\n'
            "--b\nContent-Type: text/plain; charset=latin-1\nContent-Transfer-Encoding: quoted-printable\n\n"
            "Se=F1ores\n5 agua=00 ejemplo\n--b--\n",
            "Señores\n5 agua ejemplo",
        ),
        ("Content-Type: text/plain; charset=no-such\n\n2 pan\u202e\n", "2 pan"),
        ("Content-Type: text/html\n\n<p>5 agua</p>\n", ""),
    ],
    ids=["text part, not the file", "unknown charset", "html only"],
)
async def test_read_gives_the_plain_text_cleaned(
    gmail: FakeGmail, mail: GmailCompanyMail, text: str, body: str
) -> None:
    """R-Q24: the lines come from the mail's own plain text, without control or direction characters."""
    gmail.answers["GET messages/m1"] = raw(f"From: buyer@example.com\n{text}", ["INBOX"])

    read = await mail.read("m1")

    assert read is not None
    assert read.body == body


async def test_a_report_names_only_the_addresses_that_failed(
    gmail: FakeGmail, mail: GmailCompanyMail
) -> None:
    """R-Q10: a delivered address is not a failed one."""
    delivered = "\nFinal-Recipient: rfc822; ok@example.com\nAction: delivered\n\n--b--\n"
    text = report("mailer-daemon@googlemail.com", "failed").replace("\n--b--\n", delivered)
    gmail.answers["GET messages/m1"] = raw(text, ["INBOX"])

    read = await mail.read("m1")

    assert read is not None
    assert read.failed_to == ("nobody@example.invalid",)


@pytest.mark.parametrize(
    ("status", "unknown"),
    [
        ("5.1.1", True),
        ("5.1.2 (bad destination system)", True),
        ("5.1.10", True),
        ("5.7.1", False),
        ("5.2.2", False),
        ("", False),
    ],
)
async def test_a_report_says_whether_the_address_exists(
    gmail: FakeGmail, mail: GmailCompanyMail, status: str, unknown: bool
) -> None:
    """R-Q46: VE-512 is for an address that does not exist, read from the report's status."""
    text = report("mailer-daemon@googlemail.com", "failed", status=status)
    gmail.answers["GET messages/m1"] = raw(text, ["INBOX"])

    read = await mail.read("m1")

    assert read is not None
    assert read.address_unknown is unknown


async def test_one_address_refused_for_another_reason_is_not_an_unknown_address(
    gmail: FakeGmail, mail: GmailCompanyMail
) -> None:
    """R-Q46: VE-512 needs every failed address to be one that does not exist."""
    other = "\nFinal-Recipient: rfc822; full@example.com\nAction: failed\nStatus: 5.2.2\n\n--b--\n"
    text = report("mailer-daemon@googlemail.com", "failed", status="5.1.1")
    gmail.answers["GET messages/m1"] = raw(text.replace("\n--b--\n", other), ["INBOX"])

    read = await mail.read("m1")

    assert read is not None
    assert len(read.failed_to) == 2
    assert read.address_unknown is False


@pytest.mark.parametrize("charset", ["punycode", "idna", "no-such"])
async def test_a_text_in_an_unusual_charset_is_read_as_utf8(
    gmail: FakeGmail, mail: GmailCompanyMail, charset: str
) -> None:
    """R-Q24: the sender's charset never picks a slow or failing codec."""
    text = f'From: a@example.com\nContent-Type: text/plain; charset="{charset}"\n\n-aaaa\n'
    gmail.answers["GET messages/m1"] = raw(text, ["INBOX"])

    read = await mail.read("m1")

    assert read is not None
    assert read.body == "-aaaa"


async def _read(gmail: FakeGmail, mail: GmailCompanyMail, text: str, labels: str = "INBOX") -> ReadMail:
    gmail.answers["GET messages/m1"] = raw(text, [labels])
    read = await mail.read("m1")
    assert read is not None
    return read


async def test_an_html_table_gives_label_value_lines(gmail: FakeGmail, mail: GmailCompanyMail) -> None:
    """R-E34: unit data written as the rows of a table is read as lines, a quoted block marked."""
    html = (
        "<html><head><style>p {color: red}</style></head><body><div>Datos de\n la unidad:</div>"
        "<table><tbody><tr><td><p>Placa:</p></td><td><p>ABC-123</p></td></tr>\n"
        "<tr><th>Chofer</th>\n<td>Ana&nbsp;Perez</td></tr></tbody></table>"
        "<table><tr><td><p>Hola</p><p>Saludos</p></td></tr></table>"
        "<script>alert(1)</script><blockquote><p>Fecha anterior</p></blockquote></body></html>"
    )

    read = await _read(gmail, mail, f"From: a@example.com\nContent-Type: text/html\n\n{html}\n")

    assert read.body == ""
    assert read.html_text.split("\n") == [
        "Datos de la unidad:",
        "Placa: ABC-123",
        "Chofer: Ana Perez",
        "Hola",
        "Saludos",
        "> Fecha anterior",
    ]


@pytest.mark.parametrize("html", ["<![x", "<!-- sin fin", "<p " * 3000], ids=["decl", "comment", "tags"])
async def test_broken_html_is_read_without_failing(
    gmail: FakeGmail, mail: GmailCompanyMail, html: str
) -> None:
    """R-E34: the sender's markup never stops the read."""
    read = await _read(gmail, mail, f"From: a@example.com\nContent-Type: text/html\n\nHola\n{html}\n")

    assert read.html_text.startswith("Hola")


@pytest.mark.parametrize("content_type", ["text/plain", "text/html"])
async def test_an_oversized_text_is_cut(
    gmail: FakeGmail, mail: GmailCompanyMail, monkeypatch: pytest.MonkeyPatch, content_type: str
) -> None:
    """R-E34: the text kept has a limit."""
    monkeypatch.setattr(company_mail, "_MAX_BODY_CHARS", 10)

    read = await _read(gmail, mail, f"From: a@example.com\nContent-Type: {content_type}\n\n{'abc ' * 100}\n")

    assert len(read.body or read.html_text) == 10


async def test_the_recipients_are_every_address_of_to_and_cc(
    gmail: FakeGmail, mail: GmailCompanyMail
) -> None:
    """R-E32: display names, commas inside them and repeats do not change who received it."""
    text = (
        "From: a@example.com\n"
        'To: "Perez, Ana" <Ana@example.com>, =?utf-8?q?Jos=C3=A9?= <jose@example.org>,\n'
        " not-an-address\n"
        "Cc: ana@example.com, carga@example.net;\n\nHola\n"
    )

    read = await _read(gmail, mail, text)

    assert read.recipients == ("ana@example.com", "jose@example.org", "carga@example.net")


async def test_hostile_address_headers_give_none(gmail: FakeGmail, mail: GmailCompanyMail) -> None:
    """R-E31: nesting past the parser's depth is no address, not a failed read."""
    deep = "(" * 3000

    read = await _read(gmail, mail, f"From: {deep}\nTo: {':' * 3000}\n\nHola\n")

    assert (read.sender, read.recipients, read.verified) == ("", (), False)


async def test_a_message_over_the_cap_still_names_its_recipients(
    gmail: FakeGmail, mail: GmailCompanyMail
) -> None:
    """R-E32: the headers alone give who received it; nobody vouches for the sender."""
    gmail.answers["GET messages/m1"] = raw("x" * CAP, ["INBOX"])
    gmail.answers["GET messages/m1 metadata"] = meta(
        "m1", ["INBOX"], From="a@example.com", To="b@example.com", Cc="c@example.com"
    )

    read = await mail.read("m1")

    assert read is not None
    assert (read.recipients, read.verified) == (("b@example.com", "c@example.com"), False)


_DKIM_OK = "mx.google.com; dkim=pass header.i=@example.com"
_VOUCHED = "mx.google.com; dkim=pass header.i=@example.com; dmarc=pass header.from=example.com"
_REFUSED = "mx.google.com; dkim=pass header.i=@example.com; dmarc=fail header.from=example.com"


@pytest.mark.parametrize(
    ("verdicts", "verified"),
    [
        ((_VOUCHED,), True),
        (("mx.google.com; dkim=pass header.i=@Example.com header.s=a",), True),
        (("mx.google.com; dkim=pass header.d=example.com; dmarc=none header.from=example.com",), True),
        ((_REFUSED,), False),
        ((_REFUSED, _VOUCHED), False),
        (("mail.example.com; dmarc=pass header.from=example.com",), False),
        (("mx.google.com; dkim=pass header.i=@other.example",), False),
        (("mx.google.com; dkim=pass header.i=@mail.example.com",), False),
        (("mx.google.com; dkim=fail header.i=@example.com",), False),
        (("mx.google.com; spf=pass (x; dkim=pass header.i=@example.com )",), False),
        (
            (f"{_DKIM_OK}; dmarc=fail header.from=example.com; dmarc=pass header.from=example.com",),
            False,
        ),
        (
            (f"{_DKIM_OK}; dmarc=pass header.from=example.com; dmarc=fail header.from=example.com",),
            False,
        ),
        (
            ("mx.google.com; dkim=pass header.i=@example.com; dmarc=none; dmarc=pass header.from=x.test",),
            False,
        ),
        ((), False),
    ],
    ids=[
        "dmarc",
        "dkim of the domain",
        "dkim, no dmarc policy",
        "dmarc fail",
        "the sender's own header below",
        "only the sender's own header",
        "dkim of another domain",
        "dkim of a subdomain",
        "dkim fail",
        "inside a comment",
        "dmarc fail then pass in one verdict",
        "dmarc pass then fail in one verdict",
        "two dmarc results, a dkim pass",
        "no verdict",
    ],
)
async def test_a_sender_is_verified_only_by_gmails_verdict(
    gmail: FakeGmail, mail: GmailCompanyMail, verdicts: tuple[str, ...], verified: bool
) -> None:
    """R-E31: DMARC pass, or DKIM pass for the sender's domain, as the mailbox itself found."""
    stamped = "".join(f"Authentication-Results: {v}\n" for v in verdicts)

    read = await _read(gmail, mail, f"{stamped}From: Ana <ana@example.com>\n\nHola\n")

    assert read.verified is verified


async def test_two_from_headers_are_not_verified(gmail: FakeGmail, mail: GmailCompanyMail) -> None:
    """R-E31: which sender the verdict was for cannot be told."""
    text = f"Authentication-Results: {_VOUCHED}\nFrom: a@example.com\nFrom: b@other.example\n\nHola\n"

    assert (await _read(gmail, mail, text)).verified is False


async def test_an_oversized_attachment_is_refused(gmail: FakeGmail, mail: GmailCompanyMail) -> None:
    """R-E34: the download stops at the cap, so no byte of the file is handed over."""
    text = (
        f'Content-Type: application/pdf\nContent-Disposition: attachment; filename="a.pdf"\n\n{"x" * CAP}\n'
    )
    gmail.answers["GET messages/m1"] = raw(text, ["INBOX"])

    assert await mail.attachments("m1") == ()


def _with_logos(*, html: str, size: int = 20, disposition: str = "inline", cid: bool = True) -> EmailMessage:
    """A mail with an HTML body, a logo, then a PDF."""
    note = EmailMessage()
    note["From"] = "a@example.com"
    note.set_content("Hola")
    note.add_alternative(html, subtype="html")
    note.get_payload()[1].add_related(
        b"\x89PNG" + b"x" * size,
        maintype="image",
        subtype="png",
        filename="logo.png",
        disposition=disposition,
        cid="<logo>" if cid else None,
    )
    note.add_attachment(b"%PDF-1.4 x", maintype="application", subtype="pdf", filename="b.pdf")
    return note


_SHOWN = '<p>Hola</p><img src="cid:logo">'


@pytest.mark.parametrize(
    ("note", "names"),
    [
        (_with_logos(html=_SHOWN), ["b.pdf"]),
        (_with_logos(html=_SHOWN, size=46), ["b.pdf"]),
        (_with_logos(html=_SHOWN, size=47), ["logo.png", "b.pdf"]),
        (_with_logos(html="<p>Hola</p>"), ["logo.png", "b.pdf"]),
        (_with_logos(html=_SHOWN, disposition="attachment"), ["logo.png", "b.pdf"]),
    ],
    ids=["logo dropped", "at the size cap", "over the size cap", "not shown in the body", "an attachment"],
)
async def test_only_small_images_the_body_shows_are_not_files(
    gmail: FakeGmail,
    mail: GmailCompanyMail,
    monkeypatch: pytest.MonkeyPatch,
    note: EmailMessage,
    names: list[str],
) -> None:
    """R-E34: a footer logo takes no place in the file cap; any other file stays, and names match files."""
    monkeypatch.setattr("invoicebot.erp_google.company_mail._SIGNATURE_IMAGE_MAX_BYTES", 50)
    gmail.answers["GET messages/m1"] = raw(note.as_string(), ["INBOX"])

    assert [file.name for file in await mail.attachments("m1")] == names
    assert list((await mail.read("m1")).attachment_names) == names


async def test_inline_keeps_the_small_images_the_body_shows(gmail: FakeGmail, mail: GmailCompanyMail) -> None:
    """R-G79: a screenshot pasted into a reply is a small inline image; ``inline`` returns it."""
    gmail.answers["GET messages/m1"] = raw(_with_logos(html=_SHOWN).as_string(), ["INBOX"])

    assert [file.name for file in await mail.attachments("m1")] == ["b.pdf"]
    assert [file.name for file in await mail.attachments("m1", inline=True)] == ["logo.png", "b.pdf"]


async def test_a_file_name_with_a_lone_surrogate_is_cleaned(gmail: FakeGmail, mail: GmailCompanyMail) -> None:
    """R-G79: ``filename*=raw_unicode_escape''%5Cud800.png`` must not leave a name that cannot be stored."""
    note = _crafted(
        "Content-Type: image/png\nContent-Disposition: attachment; filename*=raw_unicode_escape''%5Cud800.png"
    )
    gmail.answers["GET messages/m1"] = raw(note, ["INBOX"])

    assert await mail.attachments("m1") == ()
    assert (await mail.read("m1")).attachment_names == ()


async def test_inline_leaves_out_the_files_of_an_attached_message(
    gmail: FakeGmail, mail: GmailCompanyMail
) -> None:
    """R-G79: a forwarded message's files are not the reply's own; other callers still get them."""
    inner = EmailMessage()
    inner["From"] = "v@example.com"
    inner.set_content("factura")
    inner.add_attachment(b"%PDF-1.4 inner", maintype="application", subtype="pdf", filename="inner.pdf")
    note = EmailMessage()
    note["From"] = "a@example.com"
    note.set_content("Hola")
    note.add_attachment(b"%PDF-1.4 own", maintype="application", subtype="pdf", filename="own.pdf")
    note.add_attachment(inner)
    gmail.answers["GET messages/m1"] = raw(note.as_string(), ["INBOX"])

    assert [f.name for f in await mail.attachments("m1", inline=True)] == ["own.pdf"]
    assert "inner.pdf" in [f.name for f in await mail.attachments("m1")]


def _crafted(header: str) -> str:
    """A mail whose one part carries ``header`` (a crafted value for the parser to chew on)."""
    return f"From: a@example.com\nContent-Type: multipart/mixed; boundary=x\n\n--x\n{header}\n\nhi\n--x--\n"


@pytest.mark.parametrize(
    "header",
    [
        'Content-Type: text/plain; name="' + " =?utf-8?q?a?=\n" * 2000 + '"',
        "Content-Disposition: attachment; filename=" + "(" * 6000 + ")" * 6000,
    ],
    ids=["a header of encoded words too long to parse", "comments nested past the stack"],
)
async def test_a_crafted_mime_header_is_refused_fast(
    gmail: FakeGmail, mail: GmailCompanyMail, header: str
) -> None:
    """R-E34: a header that costs the parser time or stack is an oversized mail, not a stuck one."""
    gmail.answers["GET messages/m1"] = raw(_crafted(header), ["INBOX"])

    assert await mail.attachments("m1") == ()


async def test_a_crafted_header_makes_the_mail_oversized_on_read(
    gmail: FakeGmail, mail: GmailCompanyMail
) -> None:
    """R-E34: read() gives such a mail up as it does a big one: headers only, flagged oversized."""
    crafted = _crafted('Content-Type: text/plain; name="' + " =?utf-8?q?a?=\n" * 2000 + '"')
    gmail.answers["GET messages/m1"] = raw(crafted, ["INBOX"])
    gmail.answers["GET messages/m1 metadata"] = meta("m1", ["INBOX"], From="a@example.com")

    assert (await mail.read("m1")).oversized is True


async def test_long_headers_nobody_parses_do_not_refuse_a_mail(
    gmail: FakeGmail, mail: GmailCompanyMail
) -> None:
    """R-E34: a To of 900 recipients, and a Content-Type under the cap, are read in full."""
    many = ", ".join(f"p{n}@x.io" for n in range(900))
    near = 'Content-Type: text/plain; name="' + "a" * 4000 + '"'
    gmail.answers["GET messages/m1"] = raw(f"To: {many}\n" + _crafted(near), ["INBOX"])

    read = await mail.read("m1")

    assert read is not None
    assert read.oversized is False


async def test_many_parts_with_long_headers_are_refused_together(
    gmail: FakeGmail, mail: GmailCompanyMail
) -> None:
    """R-E34: each header is under the cap, but together they cost too much to parse."""
    part = 'Content-Type: text/plain; name="' + "a" * (MAX_ONE_HEADER_BYTES - 100) + '"\n\nhi\n--x\n'
    text = "From: a@example.com\nContent-Type: multipart/mixed; boundary=x\n\n--x\n" + part * 6 + "--x--\n"
    gmail.answers["GET messages/m1"] = raw(text, ["INBOX"])

    assert await mail.attachments("m1") == ()


async def test_signature_images_do_not_fill_the_cap(gmail: FakeGmail, mail: GmailCompanyMail) -> None:
    """R-E34: 25 footer logos before a PDF leave the PDF in the first 20 files."""
    html = "".join(f'<img src="cid:l{n}">' for n in range(25))
    note = EmailMessage()
    note["From"] = "a@example.com"
    note.set_content("Hola")
    note.add_alternative(html, subtype="html")
    for n in range(25):
        note.get_payload()[1].add_related(
            b"\x89PNG" + b"x" * 10,
            maintype="image",
            subtype="png",
            filename=f"i{n}.png",
            cid=f"<l{n}>",
            disposition="inline",
        )
    note.add_attachment(b"%PDF-1.4 x", maintype="application", subtype="pdf", filename="b.pdf")
    gmail.answers["GET messages/m1"] = raw(note.as_string(), ["INBOX"])

    assert [file.name for file in await mail.attachments("m1")] == ["b.pdf"]


async def test_a_threads_headers_come_in_one_request(gmail: FakeGmail, mail: GmailCompanyMail) -> None:
    """R-E32: a reply's addresses need no message downloaded."""
    from_agency = meta(
        "m1",
        ["INBOX"],
        Authentication_Results=_VOUCHED,
        From="a@example.com",
        To="us@example.com, b@example.com",
    )
    draft = meta("m2", ["DRAFT"], From="us@example.com")
    report = meta(
        "m3", ["INBOX"], Content_Type='multipart/report; report-type="delivery-status"; boundary="x"'
    )
    gmail.answers["GET threads/t1"] = {"messages": [from_agency, draft, report]}

    first, second = await mail.thread_headers("t1")

    assert (first.sender, first.recipients) == ("a@example.com", ("us@example.com", "b@example.com"))
    assert (first.verified, first.report) == (True, False)
    assert (second.id, second.report, second.verified) == ("m3", True, False)
    assert len(gmail.requests) == 1
    assert "Authentication-Results" in gmail.requests[0].url.params.get_list("metadataHeaders")


@pytest.mark.parametrize(
    "headers",
    [
        # The verdict under Gmail's own is the sender's to write.
        [("Authentication-Results", "mx.google.com; dmarc=fail"), ("Authentication-Results", _VOUCHED)],
        [("Authentication-Results", _VOUCHED), ("From", "b@other.example")],
    ],
)
async def test_a_threads_forged_headers_verify_nothing(
    gmail: FakeGmail, mail: GmailCompanyMail, headers: list[tuple[str, str]]
) -> None:
    """R-E31, R-E32: only the topmost verdict counts, and one From."""
    message = meta("m1", ["INBOX"], From="a@example.com")
    message["payload"]["headers"][:0] = [{"name": n, "value": v} for n, v in headers]
    gmail.answers["GET threads/t1"] = {"messages": [message]}

    [read] = await mail.thread_headers("t1")

    assert read.verified is False


async def test_a_message_over_the_cap_keeps_its_verified_sender(
    gmail: FakeGmail, mail: GmailCompanyMail
) -> None:
    """R-E31: a big mail of a vouched sender links by itself like any other."""
    gmail.answers["GET messages/m1"] = raw("From: a@example.com\n\n" + "x" * CAP, ["INBOX"])
    gmail.answers["GET messages/m1 metadata"] = meta(
        "m1", ["INBOX"], Authentication_Results=_VOUCHED, From="a@example.com"
    )

    read = await mail.read("m1")

    assert read is not None
    assert (read.verified, read.oversized) == (True, True)


@pytest.mark.parametrize(
    "from_line",
    [
        "cliente@example.com <attacker@example.com>",
        "ana@example.com, attacker@example.com",
        "<ana@example.com> <attacker@example.com>",
    ],
    ids=["address as display name", "two addresses", "two bracketed"],
)
async def test_a_from_with_more_than_one_address_has_no_sender(
    gmail: FakeGmail, mail: GmailCompanyMail, from_line: str
) -> None:
    """R-E31: a display name that looks like an address must not pass for the sender the verdict covered."""
    text = f"Authentication-Results: {_VOUCHED}\nFrom: {from_line}\n\nHola\n"

    read = await _read(gmail, mail, text)

    assert (read.sender, read.verified) == ("", False)


async def test_a_quoted_display_name_that_looks_like_an_address_keeps_the_real_sender(
    gmail: FakeGmail, mail: GmailCompanyMail
) -> None:
    text = f'Authentication-Results: {_VOUCHED}\nFrom: "cliente@example.com" <ana@example.com>\n\nHola\n'

    read = await _read(gmail, mail, text)

    assert (read.sender, read.verified) == ("ana@example.com", True)


@pytest.mark.parametrize(
    "from_line",
    [
        "cliente@example.com" + " ()" * 3400 + " <attacker@example.com>",
        "(" * 1500 + ")" * 1500 + "ana@example.com",
    ],
    ids=["padded past the cap", "balanced deep nesting"],
)
async def test_a_from_too_long_or_too_deep_has_no_sender(
    gmail: FakeGmail, mail: GmailCompanyMail, from_line: str
) -> None:
    """R-E31: cutting the header could drop the real address; nesting past the parser gives no sender."""
    text = f"Authentication-Results: {_VOUCHED}\nFrom: {from_line}\n\nHola\n"

    read = await _read(gmail, mail, text)

    assert (read.sender, read.verified) == ("", False)


@pytest.mark.parametrize(
    ("verdicts", "froms", "reason"),
    [
        (("mx.google.com; spf=none; dkim=none",), 1, "no_dmarc"),
        (("mx.google.com; dkim=pass header.i=@example-com.20230601.gappssmtp.com",), 1, "dkim_other_domain"),
        (("mx.google.com; dkim=none; dmarc=none header.from=example.com",), 1, "dmarc_none"),
        (("mx.google.com; dkim=none; dmarc=temperror header.from=example.com",), 1, ""),
        (("mx.google.com; dkim=none; dmarc=permerror header.from=example.com",), 1, ""),
        ((_REFUSED,), 1, ""),
        (("mx.google.com; dkim=none; dmarc=none; dmarc=none",), 1, ""),
        (("mx.google.com; dkim=fail header.i=@example.com",), 1, ""),
        (("mx.google.com; dkim=neutral header.i=@example.com",), 1, ""),
        (("mx.google.com; spf=softfail smtp.mailfrom=example.com; dkim=none",), 1, ""),
        (("mx.google.com; dmarc=pass header.from=other.example",), 1, ""),
        (("mx.google.com; dmarc=none header.from=other.example",), 1, ""),
        (("mail.example.com; dmarc=pass header.from=example.com",), 1, ""),
        ((), 1, ""),
        (("mx.google.com; dkim=none",), 2, ""),
        ((_VOUCHED,), 1, ""),
    ],
    ids=[
        "no authentication at all",
        "dkim of another domain",
        "dmarc none",
        "dmarc temperror",
        "dmarc permerror",
        "dmarc fail",
        "two dmarc results",
        "own dkim fails",
        "own dkim doubtful",
        "spf softfail",
        "dmarc pass for another domain",
        "dmarc none for another domain",
        "a verdict of another server",
        "no verdict",
        "two From headers",
        "verified already",
    ],
)
async def test_an_unverified_mail_is_proposable_only_without_evidence_against_it(
    gmail: FakeGmail, mail: GmailCompanyMail, verdicts: tuple[str, ...], froms: int, reason: str
) -> None:
    """R-TX13: ReadMail.unproven says why an unverified mail may be proposed, "" when it must not."""
    stamped = "".join(f"Authentication-Results: {v}\n" for v in verdicts)
    senders = "From: Ana <ana@example.com>\n" * froms

    read = await _read(gmail, mail, f"{stamped}{senders}\nHola\n")

    assert read.unproven == reason


def test_from_terms_keep_plain_senders_and_drop_query_operators() -> None:
    """R-TX18: typed senders reach the mailbox query only when they are an address or @domain."""
    assert _from_terms(("a@b.com", " @c.org ", "x OR in:anywhere", "from:z@y.com", "", "o'neil@e.pe")) == [
        'from:"a@b.com"',
        "from:c.org",
        'from:"o\'neil@e.pe"',
    ]


async def test_search_from_asks_gmail_for_the_senders_and_skips_the_call_with_none(
    gmail: FakeGmail, mail: GmailCompanyMail
) -> None:
    """R-TX18: the query holds the date and the grouped senders; no sender left means no request."""
    gmail.answers["GET messages"] = {"messages": [{"id": "new"}, {"id": "old"}]}

    assert await mail.search_from(("a@b.com", "@c.org"), date(2026, 12, 8)) == ("old", "new")
    assert gmail.requests[-1].url.params["q"] == '-in:draft after:2026/12/07 (from:"a@b.com" OR from:c.org)'

    count = len(gmail.requests)
    assert await mail.search_from(("not an address",), date(2026, 12, 8)) == ()
    assert len(gmail.requests) == count


def _forward_with_inner_png(subtype_message: str = "rfc822") -> str:
    """A reply that carries its own PDF and an attached message holding a PNG with no file name suffix."""
    inner = EmailMessage()
    inner["From"] = "v@example.com"
    inner.set_content("hola")
    inner.add_attachment(b"\x89PNG\r\n\x1a\nxx", maintype="image", subtype="png", filename="scan")
    note = EmailMessage()
    note["From"] = "a@example.com"
    note.set_content("Hola")
    note.add_attachment(b"%PDF-1.4 own", maintype="application", subtype="pdf", filename="own.pdf")
    note.add_attachment(inner, subtype=subtype_message)
    return note.as_string()


async def test_every_file_reads_the_nested_message_and_names_with_no_suffix(
    gmail: FakeGmail, mail: GmailCompanyMail
) -> None:
    """R-G79: the other side's files are all of them: a nested message's too, whatever their names."""
    gmail.answers["GET messages/m1"] = raw(_forward_with_inner_png(), ["INBOX"])

    found = await mail.every_file("m1")

    assert [f.name for f in found.files] == ["own.pdf", "scan"]
    assert found.complete


async def test_every_file_says_incomplete_when_the_message_is_gone_or_too_large(
    gmail: FakeGmail, mail: GmailCompanyMail
) -> None:
    """R-G79: a message that cannot be read to its end is never taken for one with no files."""

    gone = await mail.every_file("m1")

    assert (gone.files, gone.complete) == ((), False)


async def test_every_file_says_incomplete_when_cut_at_the_limit(
    gmail: FakeGmail, mail: GmailCompanyMail, monkeypatch: pytest.MonkeyPatch
) -> None:
    """R-G79: more files than the cap: the ones kept are returned and the answer is not complete."""
    monkeypatch.setattr("invoicebot.erp_google.company_mail._MAX_NAMES", 1)
    note = EmailMessage()
    note["From"] = "a@example.com"
    note.set_content("Hola")
    for name in ("a.pdf", "b.pdf"):
        note.add_attachment(b"%PDF-1.4 x", maintype="application", subtype="pdf", filename=name)
    gmail.answers["GET messages/m1"] = raw(note.as_string(), ["INBOX"])

    found = await mail.every_file("m1")

    assert [f.name for f in found.files] == ["a.pdf"]
    assert not found.complete


async def test_inline_leaves_out_any_attached_message_type(gmail: FakeGmail, mail: GmailCompanyMail) -> None:
    """R-G79: ``message/global`` is an attached message as much as ``message/rfc822`` is."""
    text = _forward_with_inner_png().replace("Content-Type: message/rfc822", "Content-Type: message/global")
    gmail.answers["GET messages/m1"] = raw(text, ["INBOX"])

    assert [f.name for f in await mail.attachments("m1", inline=True)] == ["own.pdf"]


def _with_part(*headers: str, body: bytes) -> str:
    """A message with a text body and one base64 part with the given headers."""
    lines = [
        "From: a@example.com",
        "MIME-Version: 1.0",
        'Content-Type: multipart/mixed; boundary="b"',
        "",
        "--b",
        "Content-Type: text/plain",
        "",
        "Hola",
        "--b",
        *headers,
        "Content-Transfer-Encoding: base64",
        "",
        base64.b64encode(body).decode(),
        "--b--",
        "",
    ]
    return "\n".join(lines)


@pytest.mark.parametrize(
    ("headers", "body", "complete"),
    [
        (('Content-Type: application/zip; name="d.zip"',), b"PK\x03\x04 x", False),
        (('Content-Type: application/octet-stream; name="m.eml"',), b"From: a@example.com\r\n\r\nx", False),
        (("Content-Type: message/rfc822",), b"From: a@example.com\r\n\r\nx", False),
        (("Content-Type: application/ms-tnef",), b"\x78\x9f\x3e\x22", False),
        (("Content-Type: text/pdf",), b"%PDF-1.4 x", True),
        (('Content-Type: application/octet-stream; name="boleta"',), b"%PDF-1.4 x", True),
        (('Content-Type: text/xml; name="f.xml"',), b"\xef\xbb\xbf<?xml version='1.0'?><a/>", True),
        (('Content-Type: image/png; name="l.png"',), b"\x89PNG\r\n\x1a\nx", True),
        (('Content-Type: image/png; name="l.png"',), b"PK\x03\x04 x", False),
        (('Content-Type: image/webp; name="l.webp"',), b"RIFF\x00\x00\x00\x00WEBPx", True),
        (('Content-Type: image/png; name="l.png"',), b"BZh91AY&SY", False),
        (('Content-Type: image/png; name="l.png"',), b"\x78\x9f\x3e\x22x", False),
        (('Content-Type: image/gif; name="l.gif"',), b"GIF89a x", True),
        (('Content-Type: image/heic; name="l.heic"',), b"\x00\x00\x00\x18ftypheic", True),
        (('Content-Type: image/tiff; name="l.tif"',), b"II*\x00x", True),
        (('Content-Type: image/bmp; name="l.bmp"',), b"BMx", True),
        (('Content-Type: image/svg+xml; name="l.svg"',), b"<svg xmlns='x'/>", True),
        (("Content-Type: text/plain",), b"%PDF-1.4 x", True),
        (("Content-Type: text/plain",), b"PK\x03\x04 x", False),
    ],
    ids=[
        "zip",
        "eml-as-bytes",
        "encoded-message",
        "winmail",
        "text-pdf",
        "no-suffix",
        "xml",
        "png",
        "zip-as-png",
        "webp",
        "bzip2-as-png",
        "tnef-as-png",
        "gif",
        "heic",
        "tiff",
        "bmp",
        "svg",
        "pdf-as-unnamed-text",
        "zip-as-unnamed-text",
    ],
)
async def test_every_file_is_incomplete_when_a_part_may_hold_others(
    gmail: FakeGmail, mail: GmailCompanyMail, headers: tuple[str, ...], body: bytes, complete: bool
) -> None:
    """R-G79: what is inside a zip or a saved message was not seen, so the message was not read whole."""
    gmail.answers["GET messages/m1"] = raw(_with_part(*headers, body=body), ["INBOX"])

    found = await mail.every_file("m1")

    assert found.complete is complete
    if complete:
        assert [f.data for f in found.files] == [body]


@pytest.mark.parametrize(
    ("headers", "plain"),
    [
        ("To: ana@example.com\nCc: b@example.org\n", ("ana@example.com", "b@example.org")),
        ("To: ventas@empresa.example <x@cliente.example>\n", ()),
        ("To: <ventas@empresa.example>x@cliente.example\n", ()),
        ("To: x@cliente.example\nTo: ventas@empresa.example\n", ()),
        ("To: x@cliente.example\nCc: a@example.com\nCc: ventas@empresa.example\n", ()),
    ],
)
async def test_plain_recipients_fail_closed_on_spoofed_or_repeated_headers(
    gmail: FakeGmail, mail: GmailCompanyMail, headers: str, plain: tuple[str, ...]
) -> None:
    """R-G81: an address-like display name, or a repeated To or Cc, leaves no trusted recipient."""
    read = await _read(gmail, mail, f"From: a@example.com\n{headers}\nHola\n")

    assert read.plain_recipients == plain
