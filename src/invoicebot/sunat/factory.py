"""Builds the SunatPort that config picks (R-S4), always wrapped in a ``RecordingPort``."""

from invoicebot.config.models import Config
from invoicebot.secrets import SecretStore
from invoicebot.store.db import Pool
from invoicebot.sunat.credits import RecordingPort
from invoicebot.sunat.fake import FakeSunat
from invoicebot.sunat.mk_adapter import ADAPTER, SECRETS, MkSunatPort
from invoicebot.sunat.perunio_state import PerunioNotices
from invoicebot.sunat.port import SunatPort


def build_port(
    cfg: Config, store: SecretStore, pool: Pool, notices: PerunioNotices | None = None
) -> RecordingPort:
    """Return the port ``cfg.sunat.port`` names, recording credits through ``pool`` (R-S4).

    ``notices``, when given, is where the recording port sends Perunio events (R-S13).


    ``mk_sunat`` reads its Perunio key from ``store`` now, so a missing key raises ``SecretMissing``.
    """
    if cfg.sunat.port == "mk_sunat":
        secrets = store.scoped(ADAPTER, set(SECRETS))
        inner: SunatPort = MkSunatPort(
            secrets,
            timeout_seconds=cfg.sunat.timeout_seconds,
            lookup_timeout_seconds=cfg.sunat.lookup_timeout_seconds,
            pool=pool,
        )
        return RecordingPort(inner, pool, notices)
    data = cfg.sunat.fake_data
    fake = FakeSunat({}, {}) if data is None else FakeSunat.from_yaml(data)
    return RecordingPort(fake, pool, notices)
