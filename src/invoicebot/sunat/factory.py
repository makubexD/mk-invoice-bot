"""Builds the SunatPort that config picks (R-S4), always wrapped in a ``RecordingPort``."""

from collections.abc import Callable
from datetime import datetime

from invoicebot.config.models import Config
from invoicebot.secrets import SecretStore
from invoicebot.store.db import Pool
from invoicebot.sunat.credits import RecordingPort
from invoicebot.sunat.fake import FakeSunat
from invoicebot.sunat.port import SunatPort


class SunatConfigError(Exception):
    """The config asks for a SunatPort this build cannot make."""


def build_port(cfg: Config, store: SecretStore, pool: Pool, now: Callable[[], datetime]) -> SunatPort:
    """Return the port ``cfg.sunat.port`` names, recording credits through ``pool`` (R-S4).

    ``store`` is read by the real adapter once it exists (adapter plan Step 2); the fake needs no secrets.
    """
    del store  # shortcut: unused until the mk_sunat adapter exists (adapter plan Step 2)
    if cfg.sunat.port == "fake":
        data = cfg.sunat.fake_data
        inner = FakeSunat({}, {}) if data is None else FakeSunat.from_yaml(data)
        return RecordingPort(inner, pool, now)
    raise SunatConfigError(f"sunat.port {cfg.sunat.port} needs the adapter (adapter plan Step 2)")
