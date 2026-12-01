"""R-S4: config picks the SunatPort implementation."""

from pathlib import Path
from typing import Any, cast

import pytest

from invoicebot.config.loader import load_config
from invoicebot.config.models import Config
from invoicebot.secrets import SecretStore
from invoicebot.store.db import Pool
from invoicebot.sunat.credits import RecordingPort
from invoicebot.sunat.factory import SunatConfigError, build_port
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


def _build(cfg: Config) -> Any:
    """Build the port with a dummy pool: these tests never reach a credit write."""
    return build_port(cfg, SecretStore({}), cast(Pool, object()), lambda: cast(Any, None))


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


def test_mk_sunat_port_is_refused_until_the_adapter_exists() -> None:
    """R-S4: ``port: mk_sunat`` raises SunatConfigError in this build."""
    with pytest.raises(SunatConfigError, match="mk_sunat"):
        _build(_config("mk_sunat", None))
