"""R-S4: config picks the SunatPort implementation."""

from datetime import date
from pathlib import Path
from typing import Any, cast

import pytest

from invoicebot.config.loader import load_config
from invoicebot.config.models import Config
from invoicebot.secrets import SecretMissing, SecretStore
from invoicebot.store.db import Pool
from invoicebot.sunat.credits import RecordingPort
from invoicebot.sunat.factory import build_port, file_starts, key_downloads
from invoicebot.sunat.mk_adapter import MkSunatPort
from invoicebot.sunat.perunio_state import PerunioEvent, PerunioNotices
from invoicebot.sunat.port import DocKey, SunatDownloadsOff, SunatNotFound, SunatUnavailable

ROOT = Path(__file__).resolve().parents[2]
EXAMPLE = ROOT / "config" / "example.yaml"
FAKE_DATA = ROOT / "tests" / "fixtures" / "sunat_fake.yaml"
RUC = "20000000001"


def _config(port: str, fake_data: Path | None) -> Config:
    """Return the example config with its ``sunat`` section replaced."""
    cfg = load_config(EXAMPLE)
    sunat = cfg.sunat.model_copy(update={"port": port, "fake_data": fake_data})
    return cfg.model_copy(update={"sunat": sunat})


def _build(cfg: Config, secrets: dict[str, str] | None = None, notices: PerunioNotices | None = None) -> Any:
    """Build the port with a dummy pool: these tests never reach a credit write."""
    return build_port(cfg, SecretStore(secrets or {}), cast(Pool, object()), notices)


async def test_fake_port_answers_from_its_data_file() -> None:
    """R-S4: ``port: fake`` with ``fake_data`` builds a recording port that answers from the file."""
    port = _build(_config("fake", FAKE_DATA))

    assert isinstance(port, RecordingPort)
    assert (await port.lookup_ruc(RUC)).razon_social == "EJEMPLO SAC"


async def test_fake_port_without_data_knows_no_taxpayer() -> None:
    """R-S4: ``port: fake`` with no ``fake_data`` builds an empty fake."""
    port = _build(_config("fake", None))

    with pytest.raises(SunatNotFound):
        await port.lookup_ruc(RUC)


def test_mk_sunat_port_builds_the_adapter() -> None:
    """R-S4: ``port: mk_sunat`` with its secret builds a recording port over MkSunatPort."""
    port = _build(_config("mk_sunat", None), {"perunio_api_key": "test-key"})

    assert isinstance(port, RecordingPort)
    assert isinstance(port._inner, MkSunatPort)


def _without_perunio_fetcher(cfg: Config) -> Config:
    """Return ``cfg`` with no flow listing the paid fetcher."""
    flows = {
        name: flow.model_copy(update={"fetchers": [f for f in flow.fetchers if f != "perunio"]})
        for name, flow in cfg.flows.items()
    }
    return cfg.model_copy(update={"flows": flows})


@pytest.mark.parametrize("secrets", [{}, {"perunio_api_key": ""}])
def test_mk_sunat_port_starts_without_a_key(secrets: dict[str, str]) -> None:
    """R-S4, E-D660: with no key, or an empty one, the real port still builds."""
    port = _build(_without_perunio_fetcher(_config("mk_sunat", None)), secrets)

    assert isinstance(port._inner, MkSunatPort)


def test_mk_sunat_port_without_a_key_refuses_a_flow_that_lists_perunio() -> None:
    """R-S4, E-D660: a flow that asks for paid files cannot start without the key."""
    with pytest.raises(SecretMissing, match="perunio_api_key"):
        _build(_config("mk_sunat", None))


@pytest.mark.parametrize(
    ("port_name", "secrets", "expected"),
    [
        ("fake", {}, True),
        ("mk_sunat", {"perunio_api_key": "test-key"}, True),
        ("mk_sunat", {}, False),
        ("mk_sunat", {"perunio_api_key": ""}, False),
        ("mk_sunat", {"perunio_api_key_old": "test-key"}, False),
    ],
)
def test_key_downloads_needs_the_key_only_on_the_real_port(
    port_name: str, secrets: dict[str, str], expected: bool
) -> None:
    """E-D660: only the real port without its key cannot download by key."""
    assert key_downloads(_config(port_name, None), SecretStore(secrets)) is expected


async def _no_notify(conn: object, event: PerunioEvent) -> None:
    """A notice sink that drops everything."""


@pytest.mark.parametrize(
    ("port_name", "secrets"), [("fake", {}), ("mk_sunat", {"perunio_api_key": "test-key"})]
)
def test_build_port_hands_the_notices_to_the_recording_port(port_name: str, secrets: dict[str, str]) -> None:
    """R-S13: with notices the recording port carries them; without, None."""
    notices = PerunioNotices(_no_notify)

    assert _build(_config(port_name, None), secrets, notices)._notices is notices
    assert _build(_config(port_name, None), secrets)._notices is None


def _switched(port: str, lookups: bool, secrets: dict[str, str] | None = None) -> Any:
    cfg = _config(port, FAKE_DATA)
    return build_port(cfg, SecretStore(secrets or {}), cast(Pool, object()), lookups=lookups)


@pytest.mark.parametrize("configured", ["fake", "mk_sunat"])
async def test_switched_off_asks_nothing_and_invents_nothing(configured: str) -> None:
    """R-A37: off, no taxpayer, rate or download, not even the fake's data, and no key is needed."""
    port = _switched(configured, False)

    with pytest.raises(SunatUnavailable):
        await port.lookup_ruc(RUC)
    with pytest.raises(SunatUnavailable):
        await port.exchange_rate(date(2026, 12, 8))
    with pytest.raises(SunatDownloadsOff):
        await port._inner.fetch_document(DocKey(RUC, "01", "E001", 1, "recibido"), frozenset({"pdf"}))
    assert not key_downloads(_config(configured, None), SecretStore({"perunio_api_key": "k"}), False)


@pytest.mark.parametrize("configured", ["fake", "mk_sunat"])
@pytest.mark.parametrize("secrets", [{}, {"perunio_api_key": "test-key"}], ids=["no-key", "key"])
async def test_switched_on_never_downloads(configured: str, secrets: dict[str, str]) -> None:
    """R-A37: real lookups without the Perunio key, even when it is stored and a flow lists perunio."""
    port = _switched(configured, True, secrets)

    assert isinstance(port._inner, MkSunatPort)
    with pytest.raises(SunatDownloadsOff):
        await port._inner.fetch_document(DocKey(RUC, "01", "E001", 1, "recibido"), frozenset({"pdf"}))
    assert not key_downloads(_config(configured, None), SecretStore(secrets), True)


@pytest.mark.parametrize(
    ("configured", "secrets", "starts"),
    [
        ("mk_sunat", {}, False),
        ("mk_sunat", {"perunio_api_key": "test-key"}, True),
        ("fake", {}, True),
    ],
)
def test_file_starts_says_whether_the_switch_can_be_removed(
    configured: str, secrets: dict[str, str], starts: bool
) -> None:
    """R-A37: the file alone cannot start with a perunio flow on ``mk_sunat`` and no key."""
    assert file_starts(_config(configured, None), SecretStore(secrets)) is starts
