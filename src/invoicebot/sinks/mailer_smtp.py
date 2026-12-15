"""Send mail through Outlook.com's SMTP submission with XOAUTH2 (D205).

Graph ``sendMail`` from a personal account bounces with 5.7.501, so flow B
connects to ``smtp-mail.outlook.com:587``, upgrades with STARTTLS (certificate
verified) and authenticates with the ``SMTP.Send`` token. The token never
reaches a log or an exception, and errors carry the SMTP reply code and the
server's text with addresses masked (D232, R-9.16).
"""

from __future__ import annotations

import asyncio
import base64
import logging
import re
import smtplib
import ssl
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from email.utils import make_msgid
from typing import Protocol

from invoicebot.auth.msal_cache import AuthRequired
from invoicebot.auth.providers import SMTP_SEND_SCOPE
from invoicebot.sinks.base import OutgoingMail
from invoicebot.sinks.eml import build_eml

logger = logging.getLogger(__name__)

#: The reply code of a successful AUTH.
_AUTH_OK = 235

#: The reply code of a rejected credential: the account needs a new sign-in.
_AUTH_REJECTED = 535


#: The most characters of the server's text an error keeps (D232).
MAX_SMTP_REASON_CHARS = 200

_ADDRESS = re.compile(r"[^\s<>@]+@[^\s<>@]+")


def _server_reason(raw: bytes | str) -> str:
    """Return the server's reply text with addresses masked, spaces collapsed and cut short (D232, R-9.16)."""
    text = raw.decode("utf-8", errors="replace") if isinstance(raw, bytes) else raw
    masked = _ADDRESS.sub("<address>", text)
    return " ".join(masked.split())[:MAX_SMTP_REASON_CHARS]


class SmtpError(Exception):
    """An SMTP failure: the reply code (0: no connection) and the server's masked text (D232, R-9.16)."""

    def __init__(self, code: int, reason: str = "") -> None:
        super().__init__(f"smtp error {code}: {reason}" if reason else f"smtp error {code}")
        self.code = code
        self.reason = reason


@dataclass(frozen=True)
class SmtpEndpoint:
    """Where to connect: host, port and the connect and read timeout (D205)."""

    host: str
    port: int
    timeout_s: float


class ScopedTokenSource(Protocol):
    """The token provider's one method the SMTP mailer uses (D205)."""

    async def token_for(self, scopes: Sequence[str]) -> str:
        """Return an access token for ``scopes``."""
        ...


def _xoauth2(sender: str, token: str) -> str:
    """Return the base64 XOAUTH2 initial response for ``sender`` and ``token`` (D205)."""
    return base64.b64encode(f"user={sender}\x01auth=Bearer {token}\x01\x01".encode()).decode("ascii")


def _open(host: str, port: int, timeout_s: float) -> smtplib.SMTP:
    """Open a plain connection; ``smtplib.SMTP`` takes the timeout by keyword only."""
    return smtplib.SMTP(host, port, timeout=timeout_s)


class SmtpMailer:
    """One account's mailbox over SMTP submission and XOAUTH2 (D205).

    Long-lived: one instance per signed-in account. ``connect`` opens the
    connection and is injected so tests need no network.
    """

    def __init__(
        self,
        tokens: ScopedTokenSource,
        endpoint: SmtpEndpoint,
        *,
        sender: str,
        account: str,
        connect: Callable[[str, int, float], smtplib.SMTP] = _open,
    ) -> None:
        self._tokens = tokens
        self._endpoint = endpoint
        self._sender = sender
        self._account = account
        self._connect = connect

    async def send(self, mail: OutgoingMail) -> str:
        """Send ``mail`` and return its ``Message-ID`` once the server accepts it (D205, D207).

        The id lets the bounce watch find the report. Outlook.com rewrites the
        header and keeps ours as ``X-Microsoft-Original-Message-ID``.

        The token never reaches a log or an exception.

        Raises:
            AuthRequired: the server rejected the token (535); sign in again.
            SmtpError: any other failure, with its reply code (0: no connection).
        """
        token = await self._tokens.token_for((SMTP_SEND_SCOPE,))
        message_id = make_msgid(domain=self._sender.rpartition("@")[2])
        data = build_eml(mail, sender=self._sender, html=True, message_id=message_id)
        # shortcut: a job cut at its lease leaves this thread sending, and the retry sends again.
        await asyncio.to_thread(self._deliver, token, data, [*mail.to, *mail.cc])
        return message_id

    def _deliver(self, token: str, data: bytes, recipients: list[str]) -> None:
        """Run one SMTP session: STARTTLS, XOAUTH2, send, then close (D205)."""
        endpoint = self._endpoint
        try:
            smtp = self._connect(endpoint.host, endpoint.port, endpoint.timeout_s)
        except OSError as exc:
            raise SmtpError(0) from exc
        try:
            self._session(smtp, token, data, recipients)
        finally:
            _close(smtp)

    def _session(self, smtp: smtplib.SMTP, token: str, data: bytes, recipients: list[str]) -> None:
        """Authenticate and send; errors carry the server's text with addresses masked (D232, R-9.16)."""
        try:
            smtp.ehlo()
            smtp.starttls(context=ssl.create_default_context())
            smtp.ehlo()
            code, reply = smtp.docmd("AUTH", "XOAUTH2 " + _xoauth2(self._sender, token))
            if code == _AUTH_REJECTED:
                raise AuthRequired(self._account)
            if code != _AUTH_OK:
                raise SmtpError(code, _server_reason(reply))
            refused = smtp.sendmail(self._sender, recipients, data)
        except smtplib.SMTPRecipientsRefused as exc:
            # `from None`: the cause would carry the raw addresses and text into the log.
            for code, reply in exc.recipients.values():
                raise SmtpError(code, _server_reason(reply)) from None
            raise SmtpError(0) from None
        except smtplib.SMTPResponseException as exc:
            raise SmtpError(exc.smtp_code, _server_reason(exc.smtp_error)) from None
        except OSError as exc:  # includes SMTPServerDisconnected and TLS errors
            raise SmtpError(0) from exc
        if refused:
            # The others got the mail, so raising would send it twice on the retry; log the codes only.
            codes = sorted(code for code, _ in refused.values())
            logger.warning("smtp recipients refused", extra={"refused": len(refused), "codes": codes})


def _close(smtp: smtplib.SMTP) -> None:
    """Say QUIT, or drop the socket; the send's outcome is already decided (D205)."""
    try:
        smtp.quit()
    except OSError:  # SMTPException is an OSError; a failed QUIT changes nothing that was sent
        smtp.close()
