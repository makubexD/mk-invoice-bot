"""Builds the SunatPort that config picks (R-S4), always wrapped in a ``RecordingPort``."""

from invoicebot.config.models import PERUNIO_FETCHER, Config
from invoicebot.secrets import SecretMissing, SecretStore
from invoicebot.store.db import Pool
from invoicebot.sunat.credits import RecordingPort
from invoicebot.sunat.fake import FakeSunat
from invoicebot.sunat.mk_adapter import ADAPTER, PERUNIO_KEY, SECRETS, MkSunatPort
from invoicebot.sunat.off import OffPort
from invoicebot.sunat.perunio_state import PerunioNotices
from invoicebot.sunat.port import SunatPort


def key_downloads(cfg: Config, store: SecretStore, lookups: bool | None = None) -> bool:
    """Whether a document can be downloaded by its key: not on ``mk_sunat`` without its key (E-D660).

    ``lookups`` is the owner's switch (R-A37): off, or on over a file that does not name
    ``mk_sunat``, downloads nothing.
    """
    if lookups is False or (lookups and cfg.sunat.port != "mk_sunat"):
        return False
    return cfg.sunat.port != "mk_sunat" or PERUNIO_KEY in store.names(PERUNIO_KEY)


def build_port(
    cfg: Config,
    store: SecretStore,
    pool: Pool,
    notices: PerunioNotices | None = None,
    *,
    lookups: bool | None = None,
) -> RecordingPort:
    """Return the port ``cfg.sunat.port`` names, recording credits through ``pool`` (R-S4).

    ``notices``, when given, is where the recording port sends Perunio events (R-S13).

    ``mk_sunat`` starts without a Perunio key and then only looks taxpayers up (E-D660).

    ``lookups`` is the owner's switch (R-A37): False reaches nothing; True over a file that
    does not name ``mk_sunat`` looks taxpayers up and never reads the Perunio key.

    Raises:
        SecretMissing: a flow lists the ``perunio`` fetcher and ``mk_sunat`` has no key for it.
    """
    return RecordingPort(_inner(cfg, store, pool, lookups), pool, notices)


def _inner(cfg: Config, store: SecretStore, pool: Pool, lookups: bool | None) -> SunatPort:
    if lookups is False:
        return OffPort()
    configured = cfg.sunat.port == "mk_sunat"
    if configured or lookups:
        wants_files = any(PERUNIO_FETCHER in flow.fetchers for flow in cfg.flows.values())
        if configured and wants_files and not key_downloads(cfg, store):
            raise SecretMissing(f"a flow lists {PERUNIO_FETCHER}, which needs the secret {PERUNIO_KEY!r}")
        return MkSunatPort(
            store.scoped(ADAPTER, set(SECRETS)) if configured else None,
            timeout_seconds=cfg.sunat.timeout_seconds,
            lookup_timeout_seconds=cfg.sunat.lookup_timeout_seconds,
            pool=pool,
        )
    data = cfg.sunat.fake_data
    return FakeSunat({}, {}) if data is None else FakeSunat.from_yaml(data)
