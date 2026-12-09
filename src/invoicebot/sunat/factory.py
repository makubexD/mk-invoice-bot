"""Builds the SunatPort that config picks (R-S4), always wrapped in a ``RecordingPort``."""

from invoicebot.config.models import PERUNIO_FETCHER, Config
from invoicebot.secrets import SecretMissing, SecretStore
from invoicebot.store.db import Pool
from invoicebot.sunat.credits import RecordingPort
from invoicebot.sunat.fake import FakeSunat
from invoicebot.sunat.mk_adapter import ADAPTER, PERUNIO_KEY, SECRETS, MkSunatPort
from invoicebot.sunat.perunio_state import PerunioNotices
from invoicebot.sunat.port import SunatPort


def key_downloads(cfg: Config, store: SecretStore) -> bool:
    """Whether a document can be downloaded by its key: not on ``mk_sunat`` without its key (E-D660)."""
    return cfg.sunat.port != "mk_sunat" or PERUNIO_KEY in store.names(PERUNIO_KEY)


def build_port(
    cfg: Config, store: SecretStore, pool: Pool, notices: PerunioNotices | None = None
) -> RecordingPort:
    """Return the port ``cfg.sunat.port`` names, recording credits through ``pool`` (R-S4).

    ``notices``, when given, is where the recording port sends Perunio events (R-S13).

    ``mk_sunat`` starts without a Perunio key and then only looks taxpayers up (E-D660).

    Raises:
        SecretMissing: a flow lists the ``perunio`` fetcher and ``mk_sunat`` has no key for it.
    """
    if cfg.sunat.port == "mk_sunat":
        wants_files = any(PERUNIO_FETCHER in flow.fetchers for flow in cfg.flows.values())
        if wants_files and not key_downloads(cfg, store):
            raise SecretMissing(f"a flow lists {PERUNIO_FETCHER}, which needs the secret {PERUNIO_KEY!r}")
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
