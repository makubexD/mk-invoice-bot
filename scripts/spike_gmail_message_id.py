#!/usr/bin/env python3
"""Spike of E5a Step 1: does Gmail keep the bot's ``Message-ID``? Deleted once §6 records the answer.

``--mock`` runs every call against a fake Gmail and checks the request shapes. ``--send --to ADDRESS``
sends three real mails from the ``mail.account`` of ``erp.yaml``: a new one, a reply in its thread and
one to a domain that cannot exist. It prints header names and shapes only, never an address, an id
or a body, so its output may be pasted anywhere.
"""

from __future__ import annotations

import argparse
import asyncio
import base64
import json
import re
import sys
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from email import message_from_bytes
from email.message import EmailMessage, Message
from email.policy import default
from email.utils import make_msgid
from typing import Any

import httpx

from invoicebot.auth.google_oauth import GOOGLE_CLIENT_SECRET, GoogleTokens, google_secrets
from invoicebot.auth.providers import google_token_path
from invoicebot.config.loader import load_config
from invoicebot.kernel.config import load_erp_config
from invoicebot.secrets import SecretStore, load_identity
from invoicebot.settings import Settings

API = "https://gmail.googleapis.com/gmail/v1/users/me"
SEND_HEADER = "X-Invoicebot-Send"
BOT_DOMAIN = "invoicebot.invalid"
BOUNCE_TO = "nobody@no-such-domain.invalid"
SUBJECT = "Prueba tecnica del bot"
BODY = "Mensaje de prueba. No requiere respuesta.\n"
#: Search lags behind a send, and a delivery report takes its time.
POLLS, WAIT_S = 24, 10.0
#: Headers worth naming; their values are shown only as shapes.
WATCHED = ("Message-ID", SEND_HEADER, "In-Reply-To", "References", "X-Failed-Recipients")


class SpikeFailedError(Exception):
    """Gmail refused a call; the text names the call and the status, nothing else."""


@dataclass(frozen=True)
class Gmail:
    """The Gmail calls the spike makes, with a token and a pause passed in."""

    http: httpx.AsyncClient
    token: Callable[[], Awaitable[str]]
    pause: Callable[[float], Awaitable[None]]

    async def call(self, method: str, path: str, **kwargs: Any) -> dict[str, Any]:
        """Return one answer's JSON."""
        headers = {"Authorization": f"Bearer {await self.token()}"}
        response = await self.http.request(method, f"{API}/{path}", headers=headers, **kwargs)
        if response.status_code != httpx.codes.OK:
            route = path.split("/")[0]
            raise SpikeFailedError(f"{method} {route} answered {response.status_code}")
        answer: dict[str, Any] = response.json()
        return answer

    async def search(self, query: str) -> list[str]:
        """Return the ids of the messages ``query`` finds."""
        answer = await self.call("GET", "messages", params={"q": query})
        return [message["id"] for message in answer.get("messages", [])]

    async def raw(self, message_id: str) -> tuple[dict[str, Any], Message]:
        """Return one message's resource and its parsed MIME."""
        answer = await self.call("GET", f"messages/{message_id}", params={"format": "raw"})
        data = base64.urlsafe_b64decode(answer["raw"])
        return answer, message_from_bytes(data, policy=default)


def mime(sender: str, to: str, bot_id: str, reply_to: str | None = None) -> str:
    """Return one test mail as the ``raw`` field of a draft."""
    mail = EmailMessage()
    mail["From"], mail["To"] = sender, to
    mail["Subject"] = f"Re: {SUBJECT}" if reply_to else SUBJECT
    mail["Message-ID"], mail[SEND_HEADER] = bot_id, bot_id
    if reply_to:
        mail["In-Reply-To"], mail["References"] = reply_to, reply_to
    mail.set_content(BODY)
    return base64.urlsafe_b64encode(bytes(mail)).decode("ascii")


def shape(value: str, bot_id: str) -> str:
    """Return a header value as words about it: the bot's own value, or its masked form."""
    if bot_id in value:
        return "holds the bot's value" if value.strip() != bot_id else "is the bot's value"
    local, at, domain = value.strip().strip("<>").partition("@")
    known = domain if domain.endswith(("gmail.com", "google.com", "googlemail.com")) else "other-domain"
    masked = re.sub(r"[A-Za-z0-9]+", "x", local)
    return f"differs, shaped <{masked}@{known}>" if at else "differs, not an address"


def headers_of(part: Message, bot_id: str) -> list[str]:
    """Return a line for each watched header ``part`` carries."""
    return [f"    {name}: {shape(str(part[name]), bot_id)}" for name in WATCHED if part[name] is not None]


async def lookups(gmail: Gmail, bot_id: str, label: str) -> None:
    """Print what R-Q9's two searches find for ``bot_id``."""
    bare = bot_id.strip("<>")
    for query, name in ((f"rfc822msgid:{bare}", "rfc822msgid"), (f"in:sent rfc822msgid:{bare}", "in:sent")):
        print(f"  {label}: {name} finds {len(await gmail.search(query))}")


async def history(gmail: Gmail, start: str, draft_message: str, sent_message: str) -> None:
    """Print which history records a send produced."""
    answer = await gmail.call("GET", "history", params={"startHistoryId": start})
    names = {draft_message: "draft message", sent_message: "sent message"}
    if draft_message == sent_message:
        names = {sent_message: "draft and sent message"}
    seen: set[str] = set()
    for record in answer.get("history", []):
        for kind in ("messagesAdded", "messagesDeleted", "labelsAdded", "labelsRemoved"):
            for item in record.get(kind, []):
                who = names.get(item["message"]["id"])
                if who is None:
                    continue
                labels = item.get("labelIds") or item["message"].get("labelIds", [])
                seen.add(f"  history: {kind} {sorted(labels)} on the {who}")
    print("\n".join(sorted(seen)) or "  history: nothing about these messages")


async def send(gmail: Gmail, raw: str, bot_id: str, thread_id: str | None = None) -> dict[str, Any]:
    """Save a draft, look for it while unsent, send it and print what changed."""
    message: dict[str, Any] = {"raw": raw}
    if thread_id:
        message["threadId"] = thread_id
    start = (await gmail.call("GET", "profile"))["historyId"]
    draft = await gmail.call("POST", "drafts", json={"message": message})
    saved, _ = await gmail.raw(draft["message"]["id"])
    print(f"  draft labels: {sorted(saved.get('labelIds', []))}")
    await lookups(gmail, bot_id, "unsent")
    sent = await gmail.call("POST", "drafts/send", json={"id": draft["id"]})
    stored, parsed = await gmail.raw(sent["id"])
    print(f"  sent labels: {sorted(stored.get('labelIds', []))}")
    print(f"  message id kept at drafts.send: {sent['id'] == draft['message']['id']}")
    print(f"  thread kept at drafts.send: {sent['threadId'] == draft['message']['threadId']}")
    if thread_id:
        print(f"  reply is in the first mail's thread: {sent['threadId'] == thread_id}")
    print("\n".join(headers_of(parsed, bot_id)))
    await gmail.pause(WAIT_S)
    await lookups(gmail, bot_id, "sent")
    await history(gmail, start, draft["message"]["id"], sent["id"])
    return {**sent, "message_id_header": str(parsed["Message-ID"]), "in_reply_to": str(parsed["In-Reply-To"])}


async def report(gmail: Gmail, original: dict[str, Any], bot_id: str) -> None:
    """Wait for the delivery report of ``original`` and print where it names it."""
    for _ in range(POLLS):
        found = await gmail.search("from:mailer-daemon newer_than:1d")
        for message_id in found:
            resource, parsed = await gmail.raw(message_id)
            if int(resource.get("internalDate", "0")) < int(original["internalDate"]):
                continue
            describe_report(resource, parsed, original["threadId"], bot_id)
            return
        await gmail.pause(WAIT_S)
    print("  no delivery report arrived; look in the mailbox")


def describe_report(resource: dict[str, Any], parsed: Message, thread_id: str, bot_id: str) -> None:
    """Print a delivery report's sender, type, thread and parts."""
    sender = str(parsed["From"])
    local = re.search(r"([\w.-]+)@([\w.-]+)", sender)
    system = local.group(0) if local and local.group(1).lower() == "mailer-daemon" else "another sender"
    print(f"  report from: {system}")
    kind = parsed.get_param("report-type")
    print(f"  report type: {parsed.get_content_type()}, report-type={kind}")
    print(f"  report labels: {sorted(resource.get('labelIds', []))}")
    print(f"  report is in the original's thread: {resource['threadId'] == thread_id}")
    for part in parsed.walk():
        print(f"  part {part.get_content_type()}")
        print("\n".join(headers_of(part, bot_id)) or "    no watched header")
        if part.get_content_type() == "message/delivery-status":
            for block in part.get_payload():
                names = sorted(str(name) for name in block)
                action = block["Action"] if isinstance(block, Message) else None
                print(f"    fields: {names}; Action: {action}")


async def spike(gmail: Gmail, to: str) -> None:
    """Send the three mails and print what Gmail did with each."""
    sender = (await gmail.call("GET", "profile"))["emailAddress"]
    first_id = make_msgid(domain=BOT_DOMAIN)
    print("mail 1, new thread")
    first = await send(gmail, mime(sender, to, first_id), first_id)
    second_id = make_msgid(domain=BOT_DOMAIN)
    print("mail 2, reply")
    raw = mime(sender, to, second_id, reply_to=first["message_id_header"])
    second = await send(gmail, raw, second_id, first["threadId"])
    kept = second["in_reply_to"].strip() == first["message_id_header"].strip()
    print(f"  In-Reply-To still names mail 1: {kept}")
    third_id = make_msgid(domain=BOT_DOMAIN)
    print("mail 3, to a domain that does not exist")
    third = await send(gmail, mime(sender, BOUNCE_TO, third_id), third_id)
    stored, _ = await gmail.raw(third["id"])
    await report(gmail, stored, third_id)


class FakeGmail:
    """A Gmail that keeps what it is given, to prove the request shapes."""

    def __init__(self) -> None:
        self.calls: list[tuple[str, str]] = []
        self.drafts: dict[str, str] = {}
        self.messages: dict[str, tuple[str, str, list[str]]] = {}

    def __call__(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path.removeprefix("/gmail/v1/users/me/")
        self.calls.append((request.method, re.sub(r"messages/.+", "messages/{id}", path)))
        body = json.loads(request.content) if request.content else {}
        if request.method == "POST":
            return self._post(path, body)
        return self._get(path, request.url.params)

    def _post(self, path: str, body: dict[str, Any]) -> httpx.Response:
        if path == "drafts":
            number = len(self.messages) + 1
            thread = body["message"].get("threadId", f"t{number}")
            self.messages[f"m{number}"] = (body["message"]["raw"], thread, ["DRAFT"])
            self.drafts[f"d{number}"] = f"m{number}"
            return httpx.Response(
                200, json={"id": f"d{number}", "message": {"id": f"m{number}", "threadId": thread}}
            )
        message_id = self.drafts.pop(body["id"])
        raw, thread, _ = self.messages[message_id]
        self.messages[message_id] = (raw, thread, ["SENT"])
        return httpx.Response(200, json={"id": message_id, "threadId": thread})

    def _get(self, path: str, params: httpx.QueryParams) -> httpx.Response:
        if path == "profile":
            return httpx.Response(200, json={"emailAddress": "company@example.com", "historyId": "1"})
        if path == "history":
            records = [
                {"labelsAdded": [{"message": {"id": key}, "labelIds": ["SENT"]}]} for key in self.messages
            ]
            return httpx.Response(200, json={"history": records})
        if path == "messages":
            bounced = "mailer-daemon" in params["q"]
            return httpx.Response(200, json={"messages": [{"id": "bounce"}] if bounced else []})
        return httpx.Response(200, json=self._message(path.removeprefix("messages/")))

    def _message(self, message_id: str) -> dict[str, Any]:
        if message_id != "bounce":
            raw, thread, labels = self.messages[message_id]
            return {"raw": raw, "threadId": thread, "labelIds": labels, "internalDate": "1"}
        report_mail = (
            "From: Mail Delivery Subsystem <mailer-daemon@googlemail.com>\n"
            'Content-Type: multipart/report; report-type=delivery-status; boundary="b"\n\n'
            "--b\nContent-Type: message/delivery-status\n\n"
            "Reporting-MTA: dns; googlemail.com\n\nAction: failed\nStatus: 5.1.2\n\n--b--\n"
        )
        raw = base64.urlsafe_b64encode(report_mail.encode()).decode()
        return {"raw": raw, "threadId": "t3", "labelIds": ["INBOX"], "internalDate": "2"}


async def run_mock() -> None:
    """Run the spike against :class:`FakeGmail` and check the calls it made."""
    fake = FakeGmail()

    async def token() -> str:
        return "fake-token"

    async def no_pause(_seconds: float) -> None:
        return None

    async with httpx.AsyncClient(transport=httpx.MockTransport(fake)) as http:
        await spike(Gmail(http, token, no_pause), "someone@example.com")
    writes = [path for method, path in fake.calls if method == "POST"]
    if writes != ["drafts", "drafts/send"] * 3:
        raise SpikeFailedError(f"unexpected writes: {writes}")
    print("mock run: request shapes as expected")


async def run_real(to: str) -> None:
    """Run the spike on the configured company mailbox."""
    settings = Settings()
    cfg = load_config(settings.config_path)
    mail = load_erp_config(settings.config_path.parent).mail
    if mail is None or cfg.google is None:
        raise SpikeFailedError("erp.yaml needs mail.account and config.yaml needs google")
    if settings.secrets_path is None or settings.age_identity_path is None:
        raise SpikeFailedError("SECRETS_PATH and AGE_IDENTITY_PATH must be set")
    store = SecretStore.load(settings.secrets_path, settings.age_identity_path)
    google = cfg.google
    async with httpx.AsyncClient(timeout=google.timeout_s) as http:
        tokens = GoogleTokens(
            http,
            google.client_id,
            google_secrets(store).get(GOOGLE_CLIENT_SECRET),
            mail.account,
            google_token_path(settings.data_dir, mail.account),
            load_identity(settings.age_identity_path),
            google.timeout_s,
        )
        await spike(Gmail(http, tokens.token, asyncio.sleep), to)


def main() -> int:
    """Run the mock, or the real spike when both ``--send`` and ``--to`` are given."""
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--mock", action="store_true", help="check the request shapes, send nothing")
    mode.add_argument("--send", action="store_true", help="send the three real mails")
    parser.add_argument("--to", help="the address mails 1 and 2 go to")
    args = parser.parse_args()
    if args.send and not args.to:
        parser.error("--send needs --to")
    asyncio.run(run_mock() if args.mock else run_real(args.to))
    return 0


if __name__ == "__main__":
    sys.exit(main())
