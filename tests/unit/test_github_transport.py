"""Tests for the GitHub outbox transport (R-11.5, R-11.10, BR-D05, R-11.12)."""

from __future__ import annotations

import json
from collections.abc import Callable
from datetime import timedelta
from typing import Any

import httpx
import pytest

from invoicebot.fetchers.link_template import LinkFormat, LinkParam, LinkTemplate
from invoicebot.github.app_token import GitHubTokenError
from invoicebot.github.issue_text import CLOSE_COMMENT
from invoicebot.github.learned_link_file import LinkFile, file_text, render_link_issue
from invoicebot.github.transport import GitHubHooks, make_github_transport
from invoicebot.queue.outbox import OutboxRow, PermanentSendError, SendLater

REPO = "maku/ops"
ISSUES_URL = f"https://api.github.com/repos/{REPO}/issues"
ISSUE_URL = f"https://github.com/{REPO}/issues"
FINGERPRINT = "portal_missing:20100000001"
BUDGET = 10
ROW_ID = 1
HINT_URL = "https://user:pass@portal.example.pe/x?token=1#top"
REDUCED_HINT_URL = "https://portal.example.pe/x"

Handler = Callable[[httpx.Request], httpx.Response]


class FakeTokenSource:
    """A token source that records invalidate calls and can fail like the App does."""

    def __init__(self, error: GitHubTokenError | None = None) -> None:
        self.error = error
        self.calls = 0
        self.invalidated = 0

    async def token(self) -> str:
        self.calls += 1
        if self.error is not None:
            raise self.error
        return "token-1"

    def invalidate(self) -> None:
        self.invalidated += 1


class Recorder:
    """Records the hooks the transport calls and the budget the caller reports."""

    def __init__(self, writes_today: int = 0, issue_url: str | None = None) -> None:
        self.writes_today = writes_today
        self.issue_url = issue_url
        self.issues: list[tuple[str, str]] = []
        self.token_errors: list[str] = []
        self.issue_url_calls: list[str] = []

    async def budget(self) -> int:
        return self.writes_today

    async def on_issue(self, fingerprint: str, issue_url: str) -> None:
        self.issues.append((fingerprint, issue_url))

    async def on_token_error(self, reason: str) -> None:
        self.token_errors.append(reason)

    async def gap_issue_url(self, fingerprint: str) -> str | None:
        self.issue_url_calls.append(fingerprint)
        return self.issue_url

    def hooks(self) -> GitHubHooks:
        return GitHubHooks(
            writes_today=self.budget,
            on_issue=self.on_issue,
            on_token_error=self.on_token_error,
            issue_url=self.gap_issue_url,
        )


def _row(payload: dict[str, Any]) -> OutboxRow:
    """Build the github outbox row a transport receives."""
    return OutboxRow(
        id=ROW_ID,
        channel="github",
        to="ops",
        payload=payload,
        template=None,
        attempts=0,
        state="pending",
    )


def _fields(hint_url: str | None = None) -> dict[str, Any]:
    """Return the JSON issue fields of a PORTAL_MISSING gap."""
    return {
        "kind": "PORTAL_MISSING",
        "fingerprint": FINGERPRINT,
        "ruc_emisor": 20100000001,
        "razon_social": "Tienda Example",
        "tipo": "01",
        "reasons": ["no_portal"],
        "portal_key": None,
        "hint_url": hint_url,
    }


def _create_payload() -> dict[str, Any]:
    return {"op": "create_issue", "fingerprint": FINGERPRINT, "fields": _fields()}


async def _run(
    handler: Handler,
    payload: dict[str, Any],
    recorder: Recorder,
    *,
    tokens: FakeTokenSource | None = None,
    budget: int = BUDGET,
) -> str | None:
    """Run one row through a transport backed by a MockTransport handler."""
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
        transport = make_github_transport(
            tokens or FakeTokenSource(),
            http,
            REPO,
            ["gap"],
            budget,
            recorder.hooks(),
        )
        return await transport(_row(payload))


async def test_new_gap_creates_one_issue_with_both_labels_and_reports_it() -> None:
    """R-11.5: a new gap creates one issue with the gap and kind labels and calls on_issue."""
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        if request.method == "GET":
            return httpx.Response(200, json=[])
        return httpx.Response(201, json={"html_url": f"{ISSUE_URL}/7", "number": 7})

    recorder = Recorder()
    tokens = FakeTokenSource()
    result = await _run(handler, _create_payload(), recorder, tokens=tokens)

    assert result == "7"
    assert [request.method for request in requests] == ["GET", "POST"]
    created = json.loads(requests[1].content)
    assert created["labels"] == ["gap", "gap:PORTAL_MISSING"]
    assert created["title"] == "gap: PORTAL_MISSING RUC 20100000001"
    assert f"<!-- gap:{FINGERPRINT} -->" in created["body"]
    assert recorder.issues == [(FINGERPRINT, f"{ISSUE_URL}/7")]
    assert tokens.calls == 1


async def test_existing_issue_with_the_marker_is_reused_without_a_write() -> None:
    """R-11.5: a lost DB row reuses the issue whose body holds the fingerprint marker."""
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(
            200,
            json=[
                {
                    "html_url": f"{ISSUE_URL}/9",
                    "body": f"texto\n\n<!-- gap:{FINGERPRINT} -->",
                }
            ],
        )

    recorder = Recorder()
    result = await _run(handler, _create_payload(), recorder)

    assert result == "9"
    assert [request.method for request in requests] == ["GET"]
    assert recorder.issues == [(FINGERPRINT, f"{ISSUE_URL}/9")]


async def test_a_person_ruc_gap_creates_its_own_issue_without_a_marker_search() -> None:
    """R-11.12, D235: a hidden marker is shared by every person, so no issue is reused by it."""
    person = "portal_missing:10000000001"
    payload = _create_payload() | {"fingerprint": person}
    payload["fields"] |= {"fingerprint": person, "ruc_emisor": 10000000001}
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(201, json={"html_url": f"{ISSUE_URL}/7", "number": 7})

    recorder = Recorder()
    await _run(handler, payload, recorder)

    assert [request.method for request in requests] == ["POST"]
    assert b"10000000001" not in requests[0].content
    assert recorder.issues == [(person, f"{ISSUE_URL}/7")]


@pytest.mark.parametrize(("found_ref", "methods"), [("a1b2", ["GET"]), ("a1b2c3", ["GET", "POST"])])
async def test_a_person_ruc_retry_reuses_only_the_issue_of_its_own_row(
    found_ref: str, methods: list[str]
) -> None:
    """R-11.5, D236: the retry of a lost answer finds the row's ref; another row's issue is not it."""
    person = "portal_missing:10000000001"
    payload = _create_payload() | {"fingerprint": person, "ref": "a1b2"}
    payload["fields"] |= {"fingerprint": person, "ruc_emisor": 10000000001}
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        if request.method == "POST":
            return httpx.Response(201, json={"html_url": f"{ISSUE_URL}/7"})
        body = f"texto\n\n<!-- gap-ref:{found_ref} -->"
        return httpx.Response(200, json=[{"html_url": f"{ISSUE_URL}/7", "body": body}])

    recorder = Recorder()
    result = await _run(handler, payload, recorder)

    assert result == "7"
    assert [request.method for request in requests] == methods
    assert recorder.issues == [(person, f"{ISSUE_URL}/7")]
    if "POST" in methods:
        sent = json.loads(requests[-1].content)["body"]
        assert sent.endswith("<!-- gap-ref:a1b2 -->")
        assert "10000000001" not in sent


async def test_budget_reached_reschedules_without_a_request() -> None:
    """R-11.10: a row over the daily budget raises SendLater before any request is sent."""

    def handler(request: httpx.Request) -> httpx.Response:
        raise AssertionError("no request may be sent over budget")

    recorder = Recorder(writes_today=BUDGET)
    tokens = FakeTokenSource()
    with pytest.raises(SendLater) as raised:
        await _run(handler, _create_payload(), recorder, tokens=tokens)

    assert raised.value.delay == timedelta(hours=1)
    assert raised.value.reason == "budget"
    assert tokens.calls == 0


async def test_a_close_waits_when_only_one_write_is_left() -> None:
    """R-11.10: a close spends two writes, so it does not start on the last one."""

    def handler(request: httpx.Request) -> httpx.Response:
        raise AssertionError("no request may be sent over budget")

    with pytest.raises(SendLater):
        await _run(handler, {"op": "close_issue"}, Recorder(writes_today=BUDGET - 1))


async def test_token_error_calls_the_hook_and_reschedules() -> None:
    """BR-D05: a token failure calls on_token_error and raises SendLater for an hour."""

    def handler(request: httpx.Request) -> httpx.Response:
        raise AssertionError("no request may be sent without a token")

    recorder = Recorder()
    tokens = FakeTokenSource(error=GitHubTokenError("bad_key"))
    with pytest.raises(SendLater) as raised:
        await _run(handler, _create_payload(), recorder, tokens=tokens)

    assert recorder.token_errors == ["bad_key"]
    assert raised.value.delay == timedelta(hours=1)
    assert raised.value.reason == "BR-D05:bad_key"


async def test_server_error_reschedules_for_fifteen_minutes() -> None:
    """R-11.10: a 502 reschedules the row without counting an attempt."""

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(502, json={})

    with pytest.raises(SendLater) as raised:
        await _run(handler, _create_payload(), Recorder())

    assert raised.value.delay == timedelta(minutes=15)
    assert raised.value.reason == "github 502"


async def test_comment_posts_to_the_issue_number_of_the_url() -> None:
    """R-11.5: a comment row posts the reduced hint URL in a code fence to its issue number."""
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(201, json={})

    payload = {
        "op": "comment",
        "fingerprint": FINGERPRINT,
        "issue_url": f"{ISSUE_URL}/42",
        "hint_url": HINT_URL,
    }
    result = await _run(handler, payload, Recorder())

    assert result is None
    assert len(requests) == 1
    assert requests[0].method == "POST"
    assert str(requests[0].url) == f"{ISSUES_URL}/42/comments"
    assert json.loads(requests[0].content) == {"body": f"```\n{REDUCED_HINT_URL}\n```"}


async def test_comment_without_an_issue_url_posts_to_the_issue_the_hook_returns() -> None:
    """D118: a comment row with no issue_url posts to the issue number the hook resolves."""
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(201, json={})

    payload = {"op": "comment", "fingerprint": FINGERPRINT, "hint_url": HINT_URL}
    recorder = Recorder(issue_url=f"{ISSUE_URL}/77")
    result = await _run(handler, payload, recorder)

    assert result is None
    assert len(requests) == 1
    assert str(requests[0].url) == f"{ISSUES_URL}/77/comments"
    assert recorder.issue_url_calls == [FINGERPRINT]


async def test_comment_without_an_issue_yet_waits_without_a_request() -> None:
    """D118: a comment row whose issue is not created yet reschedules before fetching a token."""

    def handler(request: httpx.Request) -> httpx.Response:
        raise AssertionError("a pending issue makes no request")

    payload = {"op": "comment", "fingerprint": FINGERPRINT, "hint_url": HINT_URL}
    recorder = Recorder(issue_url=None)
    tokens = FakeTokenSource()
    with pytest.raises(SendLater) as raised:
        await _run(handler, payload, recorder, tokens=tokens)

    assert raised.value.delay == timedelta(hours=1)
    assert raised.value.reason == "issue pending"
    assert tokens.calls == 0
    assert recorder.issue_url_calls == [FINGERPRINT]


async def test_comment_with_an_issue_url_does_not_ask_the_hook() -> None:
    """D118: a comment row that carries issue_url never calls the issue_url hook."""
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(201, json={})

    payload = {
        "op": "comment",
        "fingerprint": FINGERPRINT,
        "issue_url": f"{ISSUE_URL}/42",
        "hint_url": HINT_URL,
    }
    recorder = Recorder(issue_url=f"{ISSUE_URL}/99")
    await _run(handler, payload, recorder)

    assert recorder.issue_url_calls == []
    assert len(requests) == 1
    assert str(requests[0].url) == f"{ISSUES_URL}/42/comments"


async def test_a_malformed_issue_url_is_permanent() -> None:
    """R-11.5: an issue URL without a trailing issue number is never retried."""

    def handler(request: httpx.Request) -> httpx.Response:
        raise AssertionError("a malformed issue URL makes no request")

    payload = {
        "op": "comment",
        "fingerprint": FINGERPRINT,
        "issue_url": f"https://github.com/{REPO}/pull/42",
        "hint_url": REDUCED_HINT_URL,
    }
    with pytest.raises(PermanentSendError):
        await _run(handler, payload, Recorder())


async def test_a_rejected_token_drops_the_cache() -> None:
    """R-11.10: a 401 on a write invalidates the cached token and waits fifteen minutes."""

    def handler(request: httpx.Request) -> httpx.Response:
        if request.method == "GET":
            return httpx.Response(200, json=[])
        return httpx.Response(401, json={})

    tokens = FakeTokenSource()
    with pytest.raises(SendLater) as raised:
        await _run(handler, _create_payload(), Recorder(), tokens=tokens)

    assert tokens.invalidated == 1
    assert raised.value.delay == timedelta(minutes=15)


async def test_a_token_rejected_on_the_issue_search_drops_the_cache() -> None:
    """R-11.10: a 401 on the marker search GET also invalidates the cached token."""

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.method == "GET", "a rejected search makes no write"
        return httpx.Response(401, json={})

    tokens = FakeTokenSource()
    with pytest.raises(SendLater) as raised:
        await _run(handler, _create_payload(), Recorder(), tokens=tokens)

    assert tokens.invalidated == 1
    assert raised.value.delay == timedelta(minutes=15)


async def test_close_issue_closes_the_issue_then_posts_the_close_comment() -> None:
    """R-11.9: an open issue is patched closed first and then gets the close comment."""
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        if request.method == "GET":
            return httpx.Response(200, json={"state": "open"})
        return httpx.Response(201, json={})

    payload = {"op": "close_issue", "issue_url": f"{ISSUE_URL}/42"}
    result = await _run(handler, payload, Recorder())

    assert result is None
    assert [request.method for request in requests] == ["GET", "PATCH", "POST"]
    assert str(requests[1].url) == f"{ISSUES_URL}/42"
    assert json.loads(requests[1].content) == {"state": "closed"}
    assert str(requests[2].url) == f"{ISSUES_URL}/42/comments"
    assert json.loads(requests[2].content) == {"body": CLOSE_COMMENT}


async def test_close_issue_already_closed_writes_nothing() -> None:
    """R-11.9: an issue already closed makes no write, so a retried close is idempotent."""
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(200, json={"state": "closed"})

    payload = {"op": "close_issue", "issue_url": f"{ISSUE_URL}/42"}
    result = await _run(handler, payload, Recorder())

    assert result is None
    assert [request.method for request in requests] == ["GET"]


@pytest.mark.parametrize(
    "issue_url",
    [
        "https://github.com/other/repo/issues/42",
        f"{ISSUE_URL}/1/../../x/y/issues/9",
        f"{ISSUE_URL}/42?state=open",
        "https://github.com/maku/ops-other/issues/42",
    ],
)
async def test_close_issue_outside_the_configured_repo_is_permanent(issue_url: str) -> None:
    """R-11.9: an issue URL that is not exactly one of the repo's issues makes no request."""

    def handler(request: httpx.Request) -> httpx.Response:
        raise AssertionError("an issue in another repo makes no request")

    tokens = FakeTokenSource()
    payload = {"op": "close_issue", "issue_url": issue_url}
    with pytest.raises(PermanentSendError, match="not in the configured repo"):
        await _run(handler, payload, Recorder(), tokens=tokens)

    assert tokens.calls == 0


async def test_close_issue_matches_the_repo_ignoring_case() -> None:
    """R-11.9: GitHub's canonical casing of the repo still closes the configured repo's issue."""
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(200, json={"state": "closed"})

    payload = {"op": "close_issue", "issue_url": f"https://github.com/{REPO.upper()}/issues/42"}
    await _run(handler, payload, Recorder())

    assert [str(request.url) for request in requests] == [f"{ISSUES_URL}/42"]


async def test_close_issue_with_a_non_numeric_last_segment_is_permanent() -> None:
    """R-11.9: an issue_url whose last path segment is not digits is never retried."""

    def handler(request: httpx.Request) -> httpx.Response:
        raise AssertionError("a malformed issue URL makes no request")

    tokens = FakeTokenSource()
    payload = {"op": "close_issue", "issue_url": f"{ISSUE_URL}/not-a-number"}
    with pytest.raises(PermanentSendError):
        await _run(handler, payload, Recorder(), tokens=tokens)

    assert tokens.calls == 0


async def test_close_issue_server_error_on_the_patch_reschedules() -> None:
    """R-11.9: a 5xx on the closing PATCH reschedules the row and posts no comment."""
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        if request.method == "PATCH":
            return httpx.Response(502, json={})
        return httpx.Response(200, json={"state": "open"})

    payload = {"op": "close_issue", "issue_url": f"{ISSUE_URL}/42"}
    with pytest.raises(SendLater) as raised:
        await _run(handler, payload, Recorder())

    assert raised.value.delay == timedelta(minutes=15)
    assert raised.value.reason == "github 502"
    assert [request.method for request in requests] == ["GET", "PATCH"]


def _probe_payload(**overrides: Any) -> dict[str, Any]:
    """Return a probe_report row payload with a minimal valid report, with ``overrides`` applied."""
    payload: dict[str, Any] = {
        "op": "probe_report",
        "fingerprint": FINGERPRINT,
        "url": "https://portal.example.pe/consulta?x=1",
        "report": {"outcome": "no_form"},
    }
    return {**payload, **overrides}


async def test_probe_report_posts_one_comment() -> None:
    """R-11.12, D193: a probe_report row posts the rendered text to its issue."""
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(201, json={})

    payload = _probe_payload(issue_url=f"{ISSUE_URL}/42")
    result = await _run(handler, payload, Recorder())

    assert result is None
    assert len(requests) == 1
    assert str(requests[0].url) == f"{ISSUES_URL}/42/comments"
    body = json.loads(requests[0].content)["body"]
    assert body.startswith("**Sonda del portal:** no_form")
    assert "url: https://portal.example.pe/consulta\n" in body
    assert "x=1" not in body


async def test_probe_report_without_an_issue_yet_waits_without_a_request() -> None:
    """R-11.12, D193: a probe_report row whose issue is still being created reschedules as a comment does."""

    def handler(request: httpx.Request) -> httpx.Response:
        raise AssertionError("a pending issue makes no request")

    recorder = Recorder(issue_url=None)
    with pytest.raises(SendLater) as raised:
        await _run(handler, _probe_payload(), recorder)

    assert raised.value.reason == "issue pending"
    assert recorder.issue_url_calls == [FINGERPRINT]


@pytest.mark.parametrize(
    "payload",
    [
        _probe_payload(report={"outcome": "nonsense"}),
        _probe_payload(report={"outcome": "ok", "submit": "not a selector"}),
        _probe_payload(report="not an object"),
        _probe_payload(url="http://portal.example.pe/x"),
    ],
)
async def test_probe_report_that_can_never_be_sent_is_permanent(payload: dict[str, Any]) -> None:
    """R-11.12, D193: an invalid report, or a URL the text refuses, is permanent."""

    def handler(request: httpx.Request) -> httpx.Response:
        raise AssertionError("an invalid report makes no request")

    with pytest.raises(PermanentSendError):
        await _run(handler, payload, Recorder(issue_url=f"{ISSUE_URL}/42"))


def _link() -> LinkFile:
    """Return an approved learned link of a synthetic issuer (tests/synthetic_rucs.txt)."""
    template = LinkTemplate(
        base="https://portal.example.pe/doc",
        params=(LinkParam(name="s", fmt=LinkFormat.SERIE), LinkParam(name="n", fmt=LinkFormat.NUMERO)),
    )
    return LinkFile(
        format=1,
        ruc="20000000001",
        state="approved",
        proofs=2,
        last_receipt="01-F001-119",
        changed_at="2026-12-24T22:20:00.123456Z",
        template=template,
    )


def _link_payload() -> dict[str, Any]:
    return {"op": "learned_link", "file": file_text(_link())}


async def test_learned_link_opens_one_issue_with_its_own_label() -> None:
    """R-5.11: a learned_link row opens one issue with the file and its own label, and tells no gap."""
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(201, json={"html_url": f"{ISSUE_URL}/9", "number": 9})

    recorder = Recorder()
    result = await _run(handler, _link_payload(), recorder)

    title, body = render_link_issue(_link())
    assert result == "9"
    assert [(request.method, str(request.url)) for request in requests] == [("POST", ISSUES_URL)]
    assert json.loads(requests[0].content) == {"title": title, "body": body, "labels": ["learned-link"]}
    assert recorder.issues == []


@pytest.mark.parametrize(
    "payload",
    [{"op": "learned_link", "file": "{}"}, {"op": "learned_link"}],
    ids=["invalid-file", "no-file"],
)
async def test_learned_link_that_can_never_be_sent_is_permanent(payload: dict[str, Any]) -> None:
    """R-5.11: a file the rules refuse, or no file, is permanent before any token or request."""

    def handler(request: httpx.Request) -> httpx.Response:
        raise AssertionError("an invalid file makes no request")

    tokens = FakeTokenSource()
    with pytest.raises(PermanentSendError):
        await _run(handler, payload, Recorder(), tokens=tokens)

    assert tokens.calls == 0


async def test_learned_link_over_the_budget_waits_without_a_request() -> None:
    """R-5.11, R-11.10: a learned link's issue counts in the daily budget and waits when it is spent."""

    def handler(request: httpx.Request) -> httpx.Response:
        raise AssertionError("no request may be sent over budget")

    with pytest.raises(SendLater) as raised:
        await _run(handler, _link_payload(), Recorder(writes_today=BUDGET))

    assert raised.value.reason == "budget"


async def test_learned_link_issue_without_an_html_url_waits_for_a_retry() -> None:
    """R-5.11: an answer that names no issue reschedules the row."""

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(201, json={})

    with pytest.raises(SendLater) as raised:
        await _run(handler, _link_payload(), Recorder())

    assert raised.value.reason == "github issue created without html_url"
