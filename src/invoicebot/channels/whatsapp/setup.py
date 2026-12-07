"""The Meta app's WhatsApp webhook callback: read it and point it at a new URL (D237).

One callback serves every number and account of the app. The app id is read from
the WhatsApp token, so no config key names it. Errors carry Meta's status, code
and message with every credential blanked, never the request URL.
"""

from __future__ import annotations

import asyncio
import re
from collections.abc import Awaitable, Callable

import httpx

from invoicebot.channels.whatsapp.client import (
    GRAPH_API_BASE_URL,
    NOT_SENT_STATUS,
    REQUEST_TIMEOUT_SECONDS,
    WhatsAppError,
    json_body,
    meta_error,
)

SUBSCRIPTION_OBJECT = "whatsapp_business_account"
#: The field that carries the people's messages; it is always subscribed.
MESSAGES_FIELD = "messages"
#: Meta checks a new URL at once, and a fresh quick tunnel takes seconds to resolve.
REGISTER_ATTEMPTS = 6
REGISTER_RETRY_SECONDS = 10.0
#: Meta's code for a callback it could not verify: a new tunnel that does not answer yet.
CALLBACK_UNVERIFIED_CODE = 2200
#: Meta's temporary codes (unknown, unavailable, the three limits) and the one above.
RETRYABLE_META_CODES = frozenset({1, 2, 4, 17, 341, CALLBACK_UNVERIFIED_CODE})
#: Longest part of Meta's error text that is printed or logged.
ERROR_TEXT_MAX_CHARS = 300
_CALLBACK_URL_RE = re.compile(r"https://[A-Za-z0-9](?:[A-Za-z0-9.-]*[A-Za-z0-9])?/webhook/whatsapp")

Sleep = Callable[[float], Awaitable[None]]


class _Unreachable(WhatsAppError):
    """A Graph request that got no answer."""


def is_callback_url(url: str) -> bool:
    """Return whether ``url`` is exactly ``https://<host>/webhook/whatsapp``."""
    return _CALLBACK_URL_RE.fullmatch(url) is not None


class CallbackApi:
    """The app's ``/subscriptions`` edge, reached with the channel's token and app secret."""

    def __init__(
        self, http: httpx.AsyncClient, *, graph_api_version: str, token: str, app_secret: str
    ) -> None:
        self._http = http
        self._base_url = f"{GRAPH_API_BASE_URL}/{graph_api_version}"
        self._token = token
        self._app_secret = app_secret

    async def callback_url(self) -> str:
        """Return the registered callback URL, or ``""`` when there is none."""
        url = (await self._subscription(await self._app_id())).get("callback_url")
        return url if isinstance(url, str) and url.isprintable() else ""

    async def register(self, url: str, verify_token: str, *, sleep: Sleep = asyncio.sleep) -> None:
        """Point the app's callback at ``url``, keeping the subscribed fields.

        A POST that a later try can fix (no answer, a limit, a server error, a callback
        Meta could not verify) is repeated, up to ``REGISTER_ATTEMPTS`` times.

        Raises:
            ValueError: ``url`` is not a callback URL; Meta would send it every message.
            WhatsAppError: The app could not be read, Meta refused the POST for good,
                or every attempt failed.
        """
        if not is_callback_url(url):
            raise ValueError("not a WhatsApp callback URL")
        app_id = await self._app_id()
        fields = _field_names((await self._subscription(app_id)).get("fields"))
        form = {
            "object": SUBSCRIPTION_OBJECT,
            "callback_url": url,
            "verify_token": verify_token,
            "fields": ",".join(sorted(fields | {MESSAGES_FIELD})),
        }
        for attempt in range(1, REGISTER_ATTEMPTS + 1):
            try:
                await self._subscribe(app_id, form)
                return
            except WhatsAppError as error:
                if attempt == REGISTER_ATTEMPTS or not _retryable(error):
                    raise
            await sleep(REGISTER_RETRY_SECONDS)

    async def _app_id(self) -> str:
        """Return the id of the app the WhatsApp token belongs to."""
        body = await self._call("GET", "debug_token", self._token, params={"input_token": self._token})
        data = body.get("data")
        app_id = data.get("app_id") if isinstance(data, dict) else None
        # It goes into a request path, so only digits are accepted.
        if not isinstance(app_id, str) or not re.fullmatch(r"[0-9]{1,32}", app_id):
            raise _unexpected("debug_token gave no app id: check the WhatsApp token")
        return app_id

    async def _subscription(self, app_id: str) -> dict[str, object]:
        """Return the app's WhatsApp subscription, or ``{}`` when it has none."""
        body = await self._call("GET", f"{app_id}/subscriptions", self._app_token(app_id))
        data = body.get("data")
        if not isinstance(data, list):
            raise _unexpected("the subscriptions answer has no list")
        return next(
            (item for item in data if isinstance(item, dict) and item.get("object") == SUBSCRIPTION_OBJECT),
            {},
        )

    async def _subscribe(self, app_id: str, form: dict[str, str]) -> None:
        """POST one subscription and require Meta's ``success``."""
        body = await self._call("POST", f"{app_id}/subscriptions", self._app_token(app_id), form=form)
        if body.get("success") not in (True, "true"):
            raise _unexpected("Meta did not confirm the subscription")

    def _app_token(self, app_id: str) -> str:
        return f"{app_id}|{self._app_secret}"

    async def _call(
        self,
        method: str,
        path: str,
        access_token: str,
        *,
        params: dict[str, str] | None = None,
        form: dict[str, str] | None = None,
    ) -> dict[str, object]:
        """Make one Graph call and return its JSON object."""
        try:
            response = await self._http.request(
                method,
                f"{self._base_url}/{path}",
                params=params,
                data=form,
                headers={"Authorization": f"Bearer {access_token}"},
                timeout=REQUEST_TIMEOUT_SECONDS,
            )
        except httpx.HTTPError as error:
            # Only the type: the httpx text can hold the request URL.
            raise _Unreachable(
                status=NOT_SENT_STATUS, message=f"request failed ({type(error).__name__})"
            ) from None
        if not response.is_success:
            code, message = meta_error(response)
            secrets = [self._token, self._app_secret, (form or {}).get("verify_token", "")]
            raise WhatsAppError(status=response.status_code, code=code, message=_safe_text(message, secrets))
        body = json_body(response)
        if not isinstance(body, dict):
            raise _unexpected("the answer is not a JSON object")
        return body


def _retryable(error: WhatsAppError) -> bool:
    """Return whether the same POST can succeed later; a bad token or request cannot."""
    return (
        isinstance(error, _Unreachable)
        or error.status == httpx.codes.TOO_MANY_REQUESTS
        or error.status >= httpx.codes.INTERNAL_SERVER_ERROR
        or error.code in RETRYABLE_META_CODES
    )


def _field_names(fields: object) -> set[str]:
    """Return the field names of a subscription: Meta sends ``{name, version}`` objects."""
    if not isinstance(fields, list):
        return set()
    names = (field.get("name") if isinstance(field, dict) else field for field in fields)
    # A name with a comma would subscribe more than itself, so only plain names pass.
    return {name for name in names if isinstance(name, str) and re.fullmatch(r"[a-z0-9_]+", name)}


def _safe_text(message: str | None, secrets: list[str]) -> str | None:
    """Blank every credential in Meta's message and make it one short printable line."""
    if message is None:
        return None
    for secret in secrets:
        if secret:
            message = message.replace(secret, "***")
    printable = "".join(char if char.isprintable() else " " for char in message)
    return printable[:ERROR_TEXT_MAX_CHARS]


def _unexpected(message: str) -> WhatsAppError:
    return WhatsAppError(status=NOT_SENT_STATUS, message=message)
