"""Tests for the WhatsApp app callback calls (D237, R-9.16)."""

from __future__ import annotations

import logging
from urllib.parse import parse_qs, unquote

import httpx
import pytest

from invoicebot.channels.whatsapp import setup
from invoicebot.channels.whatsapp.client import WhatsAppError

TOKEN = "synthetic-wa-token"  # noqa: S105  # a synthetic test value
APP_SECRET = "synthetic-app-secret"  # noqa: S105  # a synthetic test value
VERIFY_TOKEN = "synthetic-verify-token"  # noqa: S105  # a synthetic test value
APP_ID = "1000000000000001"
OLD_URL = "https://old.example/webhook/whatsapp"
NEW_URL = "https://new.example/webhook/whatsapp"
VERIFY_FAILED = 2200


class Graph:
    """A fake Graph API: the token's app and its subscriptions (D237)."""

    def __init__(
        self,
        *,
        subscriptions: object = None,
        post_failures: int = 0,
        failure: tuple[int, int] = (400, VERIFY_FAILED),
        app_id: object = APP_ID,
    ) -> None:
        self.subscriptions = [] if subscriptions is None else subscriptions
        self.post_failures = post_failures
        self.failure = failure
        self.app_id = app_id
        self.requests: list[httpx.Request] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        if request.url.path == "/v1.0/app":
            return httpx.Response(200, json={"id": self.app_id})
        assert request.url.path == f"/v1.0/{APP_ID}/subscriptions"
        if request.method == "GET":
            return httpx.Response(200, json={"data": self.subscriptions})
        if self.post_failures:
            self.post_failures -= 1
            echo = f"verification failed {TOKEN} {APP_SECRET} {VERIFY_TOKEN}"
            status, code = self.failure
            return httpx.Response(status, json={"error": {"code": code, "message": echo}})
        return httpx.Response(200, json={"success": True})

    def posts(self) -> list[dict[str, list[str]]]:
        return [parse_qs(r.content.decode()) for r in self.requests if r.method == "POST"]


def _subscription(*fields: str) -> dict[str, object]:
    return {
        "object": setup.SUBSCRIPTION_OBJECT,
        "callback_url": OLD_URL,
        "active": True,
        "fields": [{"name": name, "version": "v1.0"} for name in fields],
    }


def _api(graph: Graph) -> setup.CallbackApi:
    http = httpx.AsyncClient(transport=httpx.MockTransport(graph))
    return setup.CallbackApi(http, graph_api_version="v1.0", token=TOKEN, app_secret=APP_SECRET)


class Sleeps(list[float]):
    async def __call__(self, seconds: float) -> None:
        self.append(seconds)


async def test_callback_url_is_the_whatsapp_object_one() -> None:
    """D237: only the whatsapp_business_account subscription is read, with the app token."""
    graph = Graph(subscriptions=[{"object": "page", "callback_url": NEW_URL}, _subscription("messages")])

    assert await _api(graph).callback_url() == OLD_URL
    assert graph.requests[0].headers["Authorization"] == f"Bearer {TOKEN}"
    assert graph.requests[1].headers["Authorization"] == f"Bearer {APP_ID}|{APP_SECRET}"


async def test_callback_url_without_a_subscription_is_empty() -> None:
    """D237: an app with no WhatsApp subscription has no URL."""
    assert await _api(Graph()).callback_url() == ""


async def test_register_keeps_the_fields_and_adds_messages() -> None:
    """D237: subscribed fields stay, messages is added, and nothing secret is in the URL."""
    graph = Graph(subscriptions=[_subscription("account_update", "security")])

    await _api(graph).register(NEW_URL, VERIFY_TOKEN, sleep=Sleeps())

    assert graph.posts() == [
        {
            "object": [setup.SUBSCRIPTION_OBJECT],
            "callback_url": [NEW_URL],
            "verify_token": [VERIFY_TOKEN],
            "fields": ["account_update,messages,security"],
        }
    ]
    assert not graph.requests[-1].url.query


async def test_register_retries_until_meta_verifies() -> None:
    """D237: a tunnel that does not resolve yet is tried again after a wait."""
    graph, sleeps = Graph(post_failures=2), Sleeps()

    await _api(graph).register(NEW_URL, VERIFY_TOKEN, sleep=sleeps)

    assert len(graph.posts()) == 3
    assert sleeps == [setup.REGISTER_RETRY_SECONDS] * 2


async def test_register_gives_up_without_naming_a_secret() -> None:
    """R-9.16: the last error is raised with every credential blanked."""
    graph, sleeps = Graph(post_failures=setup.REGISTER_ATTEMPTS), Sleeps()

    with pytest.raises(WhatsAppError) as raised:
        await _api(graph).register(NEW_URL, VERIFY_TOKEN, sleep=sleeps)

    assert len(graph.posts()) == setup.REGISTER_ATTEMPTS
    assert len(sleeps) == setup.REGISTER_ATTEMPTS - 1
    assert raised.value.code == VERIFY_FAILED
    for secret in (TOKEN, APP_SECRET, VERIFY_TOKEN):
        assert secret not in str(raised.value)


@pytest.mark.parametrize(("status", "code"), [(400, 100), (401, 190), (403, 10), (403, 200)])
async def test_register_does_not_repeat_a_permanent_error(status: int, code: int) -> None:
    """D237: a bad request, token or permission fails at once."""
    graph, sleeps = Graph(post_failures=1, failure=(status, code)), Sleeps()

    with pytest.raises(WhatsAppError) as raised:
        await _api(graph).register(NEW_URL, VERIFY_TOKEN, sleep=sleeps)

    assert (raised.value.status, raised.value.code) == (status, code)
    assert len(graph.posts()) == 1
    assert sleeps == []


@pytest.mark.parametrize(("status", "code"), [(500, 100), (429, 100), (400, 2), (400, 4)])
async def test_register_repeats_a_temporary_error(status: int, code: int) -> None:
    """D237: a server error or a limit is tried again."""
    graph, sleeps = Graph(post_failures=1, failure=(status, code)), Sleeps()

    await _api(graph).register(NEW_URL, VERIFY_TOKEN, sleep=sleeps)

    assert len(graph.posts()) == 2
    assert sleeps == [setup.REGISTER_RETRY_SECONDS]


async def test_register_repeats_a_network_failure() -> None:
    """D237: a POST that got no answer is tried again."""
    graph, sleeps = Graph(), Sleeps()
    failures = [httpx.ConnectError("down")]

    def flaky(request: httpx.Request) -> httpx.Response:
        if request.method == "POST" and failures:
            raise failures.pop()
        return graph(request)

    http = httpx.AsyncClient(transport=httpx.MockTransport(flaky))
    api = setup.CallbackApi(http, graph_api_version="v1.0", token=TOKEN, app_secret=APP_SECRET)

    await api.register(NEW_URL, VERIFY_TOKEN, sleep=sleeps)

    assert sleeps == [setup.REGISTER_RETRY_SECONDS]


async def test_register_does_not_repeat_an_unconfirmed_answer() -> None:
    """D237: an answer without success is not a temporary error."""
    graph, sleeps = Graph(), Sleeps()

    def unconfirmed(request: httpx.Request) -> httpx.Response:
        if request.method == "POST":
            graph.requests.append(request)
            return httpx.Response(200, json={})
        return graph(request)

    http = httpx.AsyncClient(transport=httpx.MockTransport(unconfirmed))
    api = setup.CallbackApi(http, graph_api_version="v1.0", token=TOKEN, app_secret=APP_SECRET)

    with pytest.raises(WhatsAppError):
        await api.register(NEW_URL, VERIFY_TOKEN, sleep=sleeps)
    assert len(graph.posts()) == 1
    assert sleeps == []


@pytest.mark.parametrize("app_id", [None, "", "me/accounts", 12])
async def test_a_bad_app_id_never_reaches_a_path(app_id: object) -> None:
    """D237: only a digit string from /app is used."""
    graph = Graph(app_id=app_id)

    with pytest.raises(WhatsAppError):
        await _api(graph).callback_url()
    assert len(graph.requests) == 1


async def test_an_unreadable_subscription_list_stops_the_register() -> None:
    """D237: without the current fields nothing is posted, so none are dropped."""
    graph = Graph(subscriptions="nope")

    with pytest.raises(WhatsAppError):
        await _api(graph).register(NEW_URL, VERIFY_TOKEN, sleep=Sleeps())
    assert graph.posts() == []


async def test_no_credential_reaches_a_url_or_a_log(caplog: pytest.LogCaptureFixture) -> None:
    """R-9.16: every credential travels in a header or the body, so no URL log can show one."""
    caplog.set_level(logging.DEBUG)
    graph = Graph(post_failures=1)
    api = _api(graph)

    await api.callback_url()
    await api.register(NEW_URL, VERIFY_TOKEN, sleep=Sleeps())

    urls = " ".join(unquote(str(request.url)) for request in graph.requests)
    assert "/v1.0/app" in caplog.text  # the HTTP log is captured
    for secret in (TOKEN, APP_SECRET, VERIFY_TOKEN):
        assert secret not in urls
        assert secret not in unquote(caplog.text)


async def test_a_transport_error_does_not_carry_the_url() -> None:
    """R-9.16: the httpx text can hold the request URL, so it is dropped."""

    def broken(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError(f"cannot reach {request.url}")

    http = httpx.AsyncClient(transport=httpx.MockTransport(broken))
    api = setup.CallbackApi(http, graph_api_version="v1.0", token=TOKEN, app_secret=APP_SECRET)

    with pytest.raises(WhatsAppError) as raised:
        await api.callback_url()
    assert TOKEN not in str(raised.value)
    assert raised.value.__suppress_context__


def test_only_the_exact_callback_url_is_accepted() -> None:
    """D237: https, a bare host and the WhatsApp path, nothing else."""
    assert setup.is_callback_url("https://a-b.trycloudflare.com/webhook/whatsapp")
    for url in (
        "http://h.example/webhook/whatsapp",
        "https://h.example/webhook/whatsapp/",
        "https://h.example/webhook/telegram",
        "https://h.example/webhook/whatsapp?x=1",
        "https://h.example/webhook/whatsapp#x",
        "https://u@h.example/webhook/whatsapp",
        "https://h.example:8443/webhook/whatsapp",
        "https:///webhook/whatsapp",
        "https://h.example/webhook/whatsapp\n",
        "https://h.exa mple/webhook/whatsapp",
    ):
        assert not setup.is_callback_url(url), url


async def test_register_refuses_another_url_before_any_call() -> None:
    """D237: every message would go to that host, so register checks the URL itself."""
    graph = Graph()

    with pytest.raises(ValueError, match="callback URL"):
        await _api(graph).register("https://h.example/elsewhere", VERIFY_TOKEN, sleep=Sleeps())
    assert graph.requests == []


async def test_odd_field_names_are_not_sent_back() -> None:
    """D237: a field name is untrusted, so one with a comma or no name is dropped."""
    subscription = _subscription("security", "a,b", "")
    graph = Graph(subscriptions=[subscription])

    await _api(graph).register(NEW_URL, VERIFY_TOKEN, sleep=Sleeps())

    assert graph.posts()[0]["fields"] == ["messages,security"]


async def test_an_unprintable_callback_url_reads_as_none() -> None:
    """D237: the URL is untrusted and is printed for the watch to read."""
    subscription = {**_subscription(), "callback_url": "https://h.example\nurl: x", "fields": None}

    assert await _api(Graph(subscriptions=[subscription])).callback_url() == ""


@pytest.mark.parametrize(
    ("response", "message"),
    [
        (httpx.Response(200, json=[]), "not a JSON object"),
        (httpx.Response(400, json={"error": {"message": "a\nb\x1b" + "c" * 999}}), "400: a b cc"),
    ],
)
async def test_meta_text_stays_one_short_line(response: httpx.Response, message: str) -> None:
    """R-9.16: Meta's answer cannot forge journal lines."""
    http = httpx.AsyncClient(transport=httpx.MockTransport(lambda _: response))
    api = setup.CallbackApi(http, graph_api_version="v1.0", token=TOKEN, app_secret=APP_SECRET)

    with pytest.raises(WhatsAppError) as raised:
        await api.callback_url()

    assert message in str(raised.value)
    assert str(raised.value).isprintable()
    assert len(str(raised.value)) < setup.ERROR_TEXT_MAX_CHARS + 100


async def test_a_post_without_success_is_a_failure() -> None:
    """D237: only Meta's success counts as registered."""

    def refuse(request: httpx.Request) -> httpx.Response:
        if request.method == "POST":
            return httpx.Response(200, json={"success": False})
        return Graph()(request)

    http = httpx.AsyncClient(transport=httpx.MockTransport(refuse))
    api = setup.CallbackApi(http, graph_api_version="v1.0", token=TOKEN, app_secret=APP_SECRET)

    with pytest.raises(WhatsAppError, match="did not confirm"):
        await api.register(NEW_URL, VERIFY_TOKEN, sleep=Sleeps())
