"""R-S4: config picks the SunatPort implementation."""

from pathlib import Path
from typing import Any, cast

import pytest

from invoicebot.config.loader import load_config
from invoicebot.config.models import Config
from invoicebot.secrets import SecretMissing, SecretStore
from invoicebot.store.db import Pool
from invoicebot.sunat.credits import RecordingPort
from invoicebot.sunat.factory import build_port
from invoicebot.sunat.mk_adapter import MkSunatPort
from invoicebot.sunat.perunio_state import PerunioEvent, PerunioNotices
from invoicebot.sunat.port import SunatNotFound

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


def test_mk_sunat_port_without_its_secret_fails_at_startup() -> None:
    """R-S4: ``port: mk_sunat`` without perunio_api_key raises SecretMissing."""
    with pytest.raises(SecretMissing):
        _build(_config("mk_sunat", None))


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
