"""Unit tests for the app wiring (R-7.12, R-7.14, R-11.10)."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable, Mapping, Sequence
from decimal import Decimal
from pathlib import Path
from typing import Any, cast

import httpx
import pyrage
import pytest
import yaml

from invoicebot.app import (
    GITHUB_ADAPTER,
    GITHUB_APP_PRIVATE_KEY,
    LAPTOP_AGENT_KEY,
    _bounce_readers,
    _deliver_handlers,
    _drained,
    _email_inbox_fetcher,
    _github_app,
    _github_transports,
    _InboxDeps,
    _intake_deps,
    _laptop_root_and_key,
    _portal_handlers,
)
from invoicebot.auth.google_oauth import GoogleTokens
from invoicebot.config.loader import load_config
from invoicebot.config.models import Config, InboxAccount
from invoicebot.fetchers.email_inbox import NamedMailbox
from invoicebot.ops.reset import BackgroundReset
from invoicebot.pipeline.commands import PaymentFlow
from invoicebot.pipeline.intake_config import intake_settings, payment_flow, teach_setup
from invoicebot.pipeline.outgoing import Addressee
from invoicebot.pipeline.portal_probe import ProbeDeps
from invoicebot.pipeline.steps import PORTAL_CHECK_STEP, PORTAL_PROBE_STEP
from invoicebot.secrets import SecretMissing, Secrets, SecretStore
from invoicebot.settings import Settings
from invoicebot.store.db import Pool

ROOT = Path(__file__).resolve().parents[2]
EXAMPLE = ROOT / "config" / "example.yaml"
#: The example flow that carries reimbursement settings.
REIMBURSING_FLOW = "work_microsoft"


def _config(tmp_path: Path, *, track_payments: bool) -> Config:
    """Load the example config with payment tracking set on its reimbursing flow."""
    document: dict[str, Any] = yaml.safe_load(EXAMPLE.read_text(encoding="utf-8"))
    document["flows"][REIMBURSING_FLOW]["reimbursement"]["track_payments"] = track_payments
    path = tmp_path / "example.yaml"
    path.write_text(yaml.safe_dump(document, sort_keys=False), encoding="utf-8")
    return load_config(path)


def _mail_config(tmp_path: Path, mode: str | None) -> Config:
    """Load the example config, listing ``mode`` on the reimbursing flow's mailer when given."""
    document: dict[str, Any] = yaml.safe_load(EXAMPLE.read_text(encoding="utf-8"))
    if mode is not None:
        for sink in document["flows"][REIMBURSING_FLOW]["sinks"]:
            if sink.get("kind") == "mailer":
                sink["modes"] = [mode]
    path = tmp_path / "laptop.yaml"
    path.write_text(yaml.safe_dump(document, sort_keys=False), encoding="utf-8")
    return load_config(path)


def _loaded(tmp_path: Path, values: dict[str, str]) -> SecretStore:
    """Encrypt ``values`` into a test age store and load it back (R-9.9)."""
    identity = pyrage.x25519.Identity.generate()
    identity_path = tmp_path / "identity.key"
    identity_path.write_text(str(identity) + "\n", encoding="utf-8")
    store_path = tmp_path / "secrets.age"
    store_path.write_bytes(pyrage.encrypt(yaml.safe_dump(values).encode("utf-8"), [identity.to_public()]))
    return SecretStore.load(store_path, identity_path)


def _github_config(tmp_path: Path, *, enabled: bool) -> Config:
    """Load the example config with the GitHub gap transport switched on or off (R-11.10)."""
    document: dict[str, Any] = yaml.safe_load(EXAMPLE.read_text(encoding="utf-8"))
    document["gaps"]["github"]["enabled"] = enabled
    path = tmp_path / f"github-{enabled}.yaml"
    path.write_text(yaml.safe_dump(document, sort_keys=False), encoding="utf-8")
    return load_config(path)


class _RecordingStore(SecretStore):
    """A secret store that records every scoped view it hands out (R-9.10)."""

    def __init__(self, values: Mapping[str, str]) -> None:
        super().__init__(values)
        self.scoped_calls: list[tuple[str, frozenset[str]]] = []

    def scoped(self, adapter_name: str, declared: set[str]) -> Secrets:
        """Record the adapter and its declared keys, then return the real view."""
        self.scoped_calls.append((adapter_name, frozenset(declared)))
        return super().scoped(adapter_name, declared)


def test_payment_flow_tracking_flow_gives_its_id_and_cap(tmp_path: Path) -> None:
    """R-7.12: the flow that tracks payments supplies its id and cap to commands."""
    cfg = _config(tmp_path, track_payments=True)

    assert payment_flow(cfg) == PaymentFlow(flow_id=REIMBURSING_FLOW, cap=Decimal("50.00"))


def test_payment_flow_with_no_tracking_flow_is_none(tmp_path: Path) -> None:
    """R-7.12: with no flow tracking payments, payment commands stay off."""
    cfg = _config(tmp_path, track_payments=False)

    assert payment_flow(cfg) is None


def test_teach_setup_with_chat_teaching_off_is_none() -> None:
    """R-11.4: with gaps.teach_via_chat false there is no teaching setup."""
    cfg = load_config(EXAMPLE)
    off = cfg.model_copy(update={"gaps": cfg.gaps.model_copy(update={"teach_via_chat": False})})

    assert teach_setup(off) is None


def test_teach_setup_with_chat_teaching_on_carries_the_config_profiles() -> None:
    """R-11.4: with gaps.teach_via_chat true the setup carries the config profiles."""
    cfg = load_config(EXAMPLE)

    setup = teach_setup(cfg)

    assert setup is not None
    assert setup.profiles == cfg.profiles


def test_laptop_mode_without_the_agent_key_raises_secret_missing(tmp_path: Path) -> None:
    """R-7.14: a flow listing laptop_outlook without the agent key stops startup."""
    cfg = _mail_config(tmp_path, "laptop_outlook")
    store = _loaded(tmp_path, {"other_key": "synthetic-other-value"})

    with pytest.raises(SecretMissing):
        _laptop_root_and_key(cfg, store)


def test_laptop_mode_with_the_agent_key_returns_its_root_and_key(tmp_path: Path) -> None:
    """R-7.14: a flow listing laptop_outlook gets its OneDrive root and the agent key."""
    cfg = _mail_config(tmp_path, "laptop_outlook")
    store = _loaded(tmp_path, {LAPTOP_AGENT_KEY: "test-key"})

    found = _laptop_root_and_key(cfg, store)

    assert found is not None
    root, key = found
    assert root
    assert key == b"test-key"


def test_laptop_mode_without_a_listing_flow_is_none(tmp_path: Path) -> None:
    """R-7.14: with no flow listing laptop_outlook there is no laptop mode."""
    cfg = _mail_config(tmp_path, None)
    store = _loaded(tmp_path, {LAPTOP_AGENT_KEY: "test-key"})

    assert _laptop_root_and_key(cfg, store) is None


def test_github_disabled_registers_no_transport_and_reads_no_secret(tmp_path: Path) -> None:
    """R-11.10: with GitHub disabled there is no transport and the store is never scoped."""
    cfg = _github_config(tmp_path, enabled=False)
    store = _RecordingStore({"other_key": "synthetic-other-value"})

    app = _github_app(cfg, store, cast(Any, None))
    transports = _github_transports(cfg, app, cast(Any, None), cast(Any, None))

    assert app is None
    assert transports == {}
    assert store.scoped_calls == []


async def test_github_enabled_missing_key_fails_startup_naming_the_key(tmp_path: Path) -> None:
    """R-11.10: with GitHub enabled and the App key missing, startup fails naming the key."""
    cfg = _github_config(tmp_path, enabled=True)
    store = _loaded(tmp_path, {"other_key": "synthetic-other-value"})

    async with httpx.AsyncClient() as http:
        with pytest.raises(SecretMissing) as excinfo:
            _github_app(cfg, store, http)

    assert GITHUB_APP_PRIVATE_KEY in str(excinfo.value)
    assert "synthetic-other-value" not in str(excinfo.value)


async def test_github_enabled_with_key_registers_only_the_github_transport(tmp_path: Path) -> None:
    """R-11.10: with GitHub enabled and the key present, the github transport is registered."""
    cfg = _github_config(tmp_path, enabled=True)
    store = _loaded(tmp_path, {GITHUB_APP_PRIVATE_KEY: "test-key"})

    async with httpx.AsyncClient() as http:
        transports = _github_transports(cfg, _github_app(cfg, store, http), http, cast(Any, None))

    assert set(transports) == {GITHUB_ADAPTER}


def test_portal_handlers_hold_the_check_and_the_probe_steps(tmp_path: Path) -> None:
    """BR-F14, D193: the portal wiring registers both the check and the probe job steps."""
    probe = ProbeDeps(
        pool=cast(Pool, None),
        cfg=_config(tmp_path, track_payments=False),
        prober=cast(Any, None),
        pdf_reader=cast(Any, None),
        data_dir=tmp_path,
    )

    handlers = _portal_handlers(cast(Pool, None), cast(httpx.AsyncClient, None), probe)

    assert set(handlers) == {PORTAL_CHECK_STEP, PORTAL_PROBE_STEP}


def test_portal_handlers_hand_the_probe_client_to_the_check(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """D192, D228: the portal check gets the guarded client the wiring is given."""
    clients: list[object] = []

    def _recorder(_pool: object, client: object) -> object:
        clients.append(client)
        return object()

    monkeypatch.setattr("invoicebot.app.make_portal_check_handler", _recorder)
    probe = ProbeDeps(
        pool=cast(Pool, None),
        cfg=_config(tmp_path, track_payments=False),
        prober=cast(Any, None),
        pdf_reader=cast(Any, None),
        data_dir=tmp_path,
    )
    sentinel = cast(httpx.AsyncClient, object())

    _portal_handlers(cast(Pool, None), sentinel, probe)

    assert clients == [sentinel]


async def test_deliver_handlers_hand_the_graph_client_to_drive_and_mailers(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """D228: flow B's GraphDrive and GraphMailer get the client the builder is given."""
    cfg = _mail_config(tmp_path, "graph")
    identity_path = tmp_path / "identity.key"
    identity_path.write_text(str(pyrage.x25519.Identity.generate()) + "\n", encoding="utf-8")
    settings = Settings(age_identity_path=identity_path, data_dir=tmp_path)
    clients: list[object] = []

    class _Recorder:
        def __init__(self, client: object, *_: object, **__: object) -> None:
            clients.append(client)

    monkeypatch.setattr("invoicebot.app.GraphDrive", _Recorder)
    monkeypatch.setattr("invoicebot.app.GraphMailer", _Recorder)
    sentinel = cast(httpx.AsyncClient, object())

    _deliver_handlers(settings, cfg, cast(Any, None), sentinel, cast(Any, None), _RecordingStore({}))

    assert clients
    assert all(client is sentinel for client in clients)


def test_bounce_readers_hand_the_graph_client_to_each_reader(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """D228: the bounce readers get the Graph client the wiring is given."""
    cfg = _mail_config(tmp_path, "smtp")
    monkeypatch.setattr("invoicebot.app.build_token_provider", lambda *_, **__: object())
    sentinel = cast(httpx.AsyncClient, object())

    readers = _bounce_readers(Settings(data_dir=tmp_path), cfg, sentinel)

    assert readers
    assert all(cast(Any, reader).graph_http is sentinel for reader in readers.values())


def test_graph_mailbox_gets_the_graph_client_not_the_plain_one(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """D228: a Graph email_inbox fetcher's mailbox uses ``graph_http``, not ``http``."""
    cfg = _mail_config(tmp_path, None)
    clients: list[object] = []

    class _Recorder:
        def __init__(self, client: object, *_: object, **__: object) -> None:
            clients.append(client)

    monkeypatch.setattr("invoicebot.app.GraphMailbox", _Recorder)
    monkeypatch.setattr("invoicebot.app.EmailInboxFetcher", _Recorder)
    monkeypatch.setattr("invoicebot.app.build_token_provider", lambda *_, **__: object())
    identity_path = tmp_path / "identity.key"
    identity_path.write_text(str(pyrage.x25519.Identity.generate()) + "\n", encoding="utf-8")
    settings = Settings(age_identity_path=identity_path, data_dir=tmp_path)
    plain = cast(httpx.AsyncClient, object())
    graph = cast(httpx.AsyncClient, object())

    _email_inbox_fetcher(
        REIMBURSING_FLOW, cfg.flows[REIMBURSING_FLOW], settings, cfg, _InboxDeps(plain, graph, {})
    )

    assert clients[0] is graph


@pytest.mark.parametrize("second_runs", [True, False])
def test_email_inbox_fetcher_gets_every_mailbox_that_can_run(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture, second_runs: bool
) -> None:
    """D278: a mailbox that cannot run is logged and left out, and the flow's other one still runs."""
    cfg = _mail_config(tmp_path, None)
    flow = cfg.flows[REIMBURSING_FLOW]
    assert flow.email_inbox is not None
    second = InboxAccount(provider="gmail", account="invoices_a")
    flow = flow.model_copy(update={"email_inbox": flow.email_inbox.model_copy(update={"also": (second,)})})
    given: list[Sequence[NamedMailbox]] = []
    monkeypatch.setattr("invoicebot.app.EmailInboxFetcher", lambda mailboxes, *_: given.append(mailboxes))
    monkeypatch.setattr("invoicebot.app.build_token_provider", lambda *_, **__: object())
    identity_path = tmp_path / "identity.key"
    identity_path.write_text(str(pyrage.x25519.Identity.generate()) + "\n", encoding="utf-8")
    settings = Settings(age_identity_path=identity_path, data_dir=tmp_path)
    client = cast(httpx.AsyncClient, object())
    tokens = {"invoices_a": cast(GoogleTokens, object())} if second_runs else {}

    _email_inbox_fetcher(REIMBURSING_FLOW, flow, settings, cfg, _InboxDeps(client, client, tokens))

    main = InboxAccount(provider="graph", account="bot")
    assert [named.inbox for named in given[0]] == ([main, second] if second_runs else [main])
    left_out = [record for record in caplog.records if record.getMessage() == "email_inbox mailbox left out"]
    assert len(left_out) == (0 if second_runs else 1)
    assert all("gmail invoices_a" in record.__dict__["reason"] for record in left_out)


class _FakeResetter:
    """A reset that is never run: the test only checks where it ends up."""

    async def preview(self) -> int:
        return 0

    def start(self, addressee: Addressee) -> bool:
        raise AssertionError("not started in this test")


def test_intake_deps_put_the_reset_in_the_command_roles() -> None:
    """D229: the intake the app builds carries the reset /reiniciar runs, and the rest of its roles stay."""
    cfg = load_config(EXAMPLE)
    reset = _FakeResetter()
    looping: Callable[[], list[str]] = list
    deps = _intake_deps(cast(Pool, object()), cfg, reset, None, key_downloads=True, looping=looping)
    assert deps.intake.roles.reset is reset
    assert deps.intake.roles.looping is looping
    assert deps.intake.roles.admins == intake_settings(cfg).roles.admins


class _QuickReset:
    """A reset whose wait ends at once and records that it was awaited."""

    def __init__(self) -> None:
        self.waited = False

    async def wait(self) -> None:
        self.waited = True


class _StuckReset:
    """A reset whose wait never ends."""

    async def wait(self) -> None:
        await asyncio.Event().wait()


async def test_drained_waits_for_the_running_reset_on_exit() -> None:
    """D229: leaving the app's lifespan waits for a running reset before the clients close."""
    reset = _QuickReset()
    async with _drained(cast(BackgroundReset, reset)):
        assert not reset.waited
    assert reset.waited


async def test_drained_gives_up_on_a_stuck_reset_with_a_warning(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """D229: a reset still running after RESET_DRAIN_S is logged and shutdown goes on."""
    monkeypatch.setattr("invoicebot.app.RESET_DRAIN_S", 0.01)
    with caplog.at_level(logging.WARNING, logger="invoicebot.app"):
        async with _drained(cast(BackgroundReset, _StuckReset())):
            pass
    messages = [record.getMessage() for record in caplog.records if record.levelno == logging.WARNING]
    assert len(messages) == 1
    assert messages[0].startswith("reset still running at shutdown")
