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

    Never with the owner's switch set, either way (``lookups``, R-A37).
    """
    if lookups is not None:
        return False
    return cfg.sunat.port != "mk_sunat" or PERUNIO_KEY in store.names(PERUNIO_KEY)


def file_starts(cfg: Config, store: SecretStore) -> bool:
    """Whether the port of ``config.yaml`` alone can be built: no flow wants files it cannot get."""
    wants_files = any(PERUNIO_FETCHER in flow.fetchers for flow in cfg.flows.values())
    return not wants_files or key_downloads(cfg, store)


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

    ``lookups`` is the owner's switch (R-A37): False reaches nothing; True looks taxpayers up
    and never reads the Perunio key; None leaves it to the file.

    Raises:
        SecretMissing: the file decides, a flow lists the ``perunio`` fetcher and ``mk_sunat``
            has no key for it.
    """
    return RecordingPort(
        _inner(cfg, store, pool, lookups),
        pool,
        notices,
        downloads=key_downloads(cfg, store, lookups),
    )


def _inner(cfg: Config, store: SecretStore, pool: Pool, lookups: bool | None) -> SunatPort:
    if lookups is False:
        return OffPort()
    if lookups is None and cfg.sunat.port != "mk_sunat":
        data = cfg.sunat.fake_data
        return FakeSunat({}, {}) if data is None else FakeSunat.from_yaml(data)
    if lookups is None and not file_starts(cfg, store):
        raise SecretMissing(f"a flow lists {PERUNIO_FETCHER}, which needs the secret {PERUNIO_KEY!r}")
    return MkSunatPort(
        store.scoped(ADAPTER, set(SECRETS)) if lookups is None else None,
        timeout_seconds=cfg.sunat.timeout_seconds,
        lookup_timeout_seconds=cfg.sunat.lookup_timeout_seconds,
        pool=pool,
    )
