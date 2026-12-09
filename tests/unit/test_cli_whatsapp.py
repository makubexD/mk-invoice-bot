"""Tests for ``invoicebot whatsapp webhook`` (D237, R-9.16)."""

from __future__ import annotations

import json
import logging
from pathlib import Path
from typing import Any

import httpx
import pyrage
import pytest
import yaml

from invoicebot.channels.whatsapp import setup
from invoicebot.cli import CHANNEL_OFF_EXIT, main
from invoicebot.settings import Settings

REPO_ROOT = Path(__file__).resolve().parents[2]
EXAMPLE_CONFIG = REPO_ROOT / "config" / "example.yaml"
SECRETS = {
    "whatsapp_token": "synthetic-wa-token",
    "whatsapp_app_secret": "synthetic-app-secret",
    "whatsapp_verify_token": "synthetic-verify-token",
}
APP_ID = "1000000000000001"
URL = "https://h.example.ts.net/webhook/whatsapp"


class Graph:
    """Answer the three Graph calls; ``post_status`` fails the first POST (D237)."""

    def __init__(self, *, status: int = 200, post_status: int = 200) -> None:
        self.status = status
        self.post_status = post_status
        self.requests: list[httpx.Request] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        echo = " ".join(SECRETS.values())
        if self.status != 200:
            return httpx.Response(self.status, json={"error": {"code": 190, "message": echo}})
        if request.url.path.endswith("/app"):
            return httpx.Response(200, json={"id": APP_ID})
        if request.method == "GET":
            subscription = {"object": "whatsapp_business_account", "callback_url": URL, "fields": []}
            return httpx.Response(200, json={"data": [subscription]})
        status, self.post_status = self.post_status, 200
        return httpx.Response(status, json={"success": True})


def _run(
    tmp_path: Path,
    argv: list[str],
    graph: Graph,
    *,
    channel: bool = True,
    stored: dict[str, str] = SECRETS,
) -> tuple[int, list[str]]:
    """Run the command over the example config and a throwaway age store (D237)."""
    document: dict[str, Any] = yaml.safe_load(EXAMPLE_CONFIG.read_text(encoding="utf-8"))
    if not channel:
        document["channels"] = [c for c in document["channels"] if c["kind"] != "whatsapp_cloud"]
        for profile in document["profiles"].values():
            profile.pop("preferred_channel", None)
    config_path = tmp_path / "config.yaml"
    config_path.write_text(yaml.safe_dump(document, sort_keys=False), encoding="utf-8")
    identity = pyrage.x25519.Identity.generate()
    identity_path = tmp_path / "identity.txt"
    identity_path.write_text(str(identity), encoding="utf-8")
    secrets_path = tmp_path / "secrets.age"
    secrets_path.write_bytes(pyrage.encrypt(json.dumps(stored).encode(), [identity.to_public()]))
    shown: list[str] = []
    code = main(
        ["whatsapp", "webhook", *argv],
        settings=Settings(
            config_path=config_path, secrets_path=secrets_path, age_identity_path=identity_path
        ),
        show=shown.append,
        http_transport=httpx.MockTransport(graph),
    )
    return code, shown


def test_info_prints_the_registered_url(tmp_path: Path) -> None:
    """D237: --info prints the callback in the form the watch reads."""
    code, shown = _run(tmp_path, ["--info"], Graph())

    assert (code, shown) == (0, [f"url: {URL}"])


def test_url_registers_and_retries(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """D237, R-9.16: the URL is posted again after a server error, and nothing secret is shown or logged."""
    monkeypatch.setattr(setup, "REGISTER_RETRY_SECONDS", 0)
    caplog.set_level(logging.DEBUG, logger="httpx")  # httpx logs each URL
    graph = Graph(post_status=500)

    code, shown = _run(tmp_path, ["--url", URL], graph)

    assert (code, shown) == (0, ["webhook set"])
    assert [r.method for r in graph.requests].count("POST") == 2
    assert "/subscriptions" in caplog.text
    for secret in SECRETS.values():
        assert secret not in caplog.text


def test_a_graph_failure_exits_1_without_a_secret(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """R-9.16: Meta's echoed credentials are blanked."""
    code, shown = _run(tmp_path, ["--info"], Graph(status=401))

    output = capsys.readouterr()
    assert (code, shown) == (1, [])
    assert "code 190" in output.err
    for name in ("whatsapp_token", "whatsapp_app_secret"):
        assert SECRETS[name] not in output.out + output.err


def test_no_whatsapp_channel_has_its_own_exit(tmp_path: Path) -> None:
    """D237: the watch tells "off" from a failure by the exit code."""
    graph = Graph()

    code, _ = _run(tmp_path, ["--info"], graph, channel=False)

    assert code == CHANNEL_OFF_EXIT
    assert graph.requests == []


@pytest.mark.parametrize(
    ("argv", "stored", "message"),
    [
        (["--url", "https://h.example/webhook/telegram"], SECRETS, "--url must be exactly"),
        (["--info"], {}, "lacks whatsapp_app_secret, whatsapp_token"),
        (["--url", URL], {k: v for k, v in SECRETS.items() if "verify" not in k}, "lacks whatsapp_verify"),
    ],
)
def test_usage_errors_exit_2_before_any_call(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    argv: list[str],
    stored: dict[str, str],
    message: str,
) -> None:
    """D237: a wrong URL or a missing secret stops before Meta is called."""
    graph = Graph()

    with pytest.raises(SystemExit) as raised:
        _run(tmp_path, argv, graph, stored=stored)

    assert raised.value.code == 2
    assert message in capsys.readouterr().err
    assert graph.requests == []


def test_the_whatsapp_client_gets_the_configured_timeout(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """R-9.16: the Graph client of the webhook command has a timeout from config, not httpx's default."""
    timeouts: list[object] = []
    real = httpx.AsyncClient

    def make(*args: Any, **kwargs: Any) -> httpx.AsyncClient:
        timeouts.append(kwargs.get("timeout", "unset"))
        return real(*args, **kwargs)

    monkeypatch.setattr("invoicebot.cli.httpx.AsyncClient", make)

    code, _shown = _run(tmp_path, ["--info"], Graph())

    assert (code, timeouts) == (0, [20.0])
