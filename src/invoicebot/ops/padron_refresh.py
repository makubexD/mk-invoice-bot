"""The weekly padrón refresh: download SUNAT's ZIP and import it (S12.4, D159).

The download is capped by ``padron.max_mb`` and by ``padron.download_timeout_s``
as a whole; the unzip and COPY by ``padron.import_timeout_s``, the swap after it.
The ZIP is deleted whatever the outcome, so a failed refresh leaves neither a
partial file nor a stale one. A non-200 answer, an oversized body, a download or
import that runs past its deadline and a padrón that shrank by half raise
:class:`PadronRefreshError` whose ``reason`` says which; the daily task logs it
and fails, so BR-O06 tells the admins, and the owner retries by hand.
"""

from __future__ import annotations

import asyncio
import logging
from datetime import datetime, time, timedelta
from pathlib import Path
from typing import Literal
from zoneinfo import ZoneInfo

import httpx

from invoicebot.config.models import Padron
from invoicebot.padron import ImportResult, PadronShrankError, PadronSwapBusy, load_staging, swap_staging
from invoicebot.store import padron as padron_store
from invoicebot.store.db import Pool

logger = logging.getLogger(__name__)

#: The folder under ``data_dir`` the padrón ZIP is downloaded to (D159).
PADRON_DIRECTORY = "padron"

#: The name SUNAT's padrón ZIP is saved under (D159).
ZIP_NAME = "padron_reducido_ruc.zip"

#: The stage that failed; the daily loop logs it as the warning's reason.
PadronReason = Literal["status", "size", "timeout", "import_timeout", "rows", "swap_busy"]


class PadronRefreshError(Exception):
    """The padrón refresh failed; ``reason`` says whether the status, size, a deadline or the rows did."""

    def __init__(self, reason: PadronReason) -> None:
        super().__init__(f"padron refresh failed: {reason}")
        self.reason = reason


def refresh_due(loaded_at: datetime | None, local_now: datetime, weekday: int, at: time) -> bool:
    """Whether the weekly refresh is due: loaded before the latest weekly slot (BR-O10).

    A padrón never loaded is due only on ``weekday``, as before. Otherwise the
    slot is the latest ``weekday`` at ``at`` in ``local_now``'s zone that is not
    after ``local_now`` (today before ``at`` means the slot was seven days ago).
    """
    if loaded_at is None:
        return local_now.weekday() == weekday
    days_back = (local_now.weekday() - weekday) % 7
    day = local_now.date() - timedelta(days=days_back)
    slot = datetime.combine(day, at, tzinfo=local_now.tzinfo)
    if slot > local_now:
        slot = datetime.combine(day - timedelta(days=7), at, tzinfo=local_now.tzinfo)
    if loaded_at.tzinfo is None:
        loaded_at = loaded_at.replace(tzinfo=local_now.tzinfo)
    return loaded_at < slot


async def refresh_is_due(pool: Pool, padron_cfg: Padron, timezone: str) -> bool:
    """Whether the padrón refresh is due, on the database clock in ``timezone`` (BR-O10)."""
    async with pool.connection() as conn:
        loaded = await padron_store.loaded_at(conn)
        db_now = (await (await conn.execute("SELECT now()")).fetchone() or (None,))[0]
    if db_now is None:
        raise RuntimeError("the database returned no time")
    local_now = db_now.astimezone(ZoneInfo(timezone))
    return refresh_due(loaded, local_now, padron_cfg.weekday, padron_cfg.at)


async def refresh_padron(
    pool: Pool, http: httpx.AsyncClient, padron_cfg: Padron, data_dir: Path
) -> ImportResult:
    """Download ``padron_cfg.url`` and import it, deleting the ZIP whatever happens (S12.4, D159).

    The ZIP streams to ``<data_dir>/padron/padron_reducido_ruc.zip`` and is
    removed in ``finally``. The whole download, not one read, is bounded by
    ``padron_cfg.download_timeout_s``, and the unzip and COPY into the staging
    table by ``padron_cfg.import_timeout_s``. The swap runs after that deadline,
    so a deadline never fires mid-swap: a late import swaps nothing and the old
    padrón stays. The import runs on an autocommit connection, as the script
    does, because the COPY batches commit on their own. Logs one INFO line with
    the imported and skipped row counts.
    """
    zip_path = data_dir / PADRON_DIRECTORY / ZIP_NAME
    zip_path.parent.mkdir(parents=True, exist_ok=True)
    try:
        download_deadline = asyncio.timeout(padron_cfg.download_timeout_s)
        try:
            async with download_deadline:
                await _download(http, str(padron_cfg.url), zip_path, padron_cfg.max_mb)
        except TimeoutError as err:
            if not download_deadline.expired():
                raise
            raise PadronRefreshError("timeout") from err
        result = await _import(pool, zip_path, padron_cfg.import_timeout_s)
    finally:
        zip_path.unlink(missing_ok=True)
    logger.info("padron refreshed", extra={"rows": result.rows, "skipped": result.skipped})
    return result


async def _download(http: httpx.AsyncClient, url: str, zip_path: Path, max_mb: int) -> None:
    """Stream ``url`` into ``zip_path``, refusing a non-200 answer or more than ``max_mb`` (D159)."""
    max_bytes = max_mb * 1024 * 1024
    async with http.stream("GET", url) as response:
        if response.status_code != httpx.codes.OK:
            raise PadronRefreshError("status")
        written = 0
        with zip_path.open("wb") as zip_file:
            async for chunk in response.aiter_bytes():
                written += len(chunk)
                if written > max_bytes:
                    raise PadronRefreshError("size")
                zip_file.write(chunk)


async def _import(pool: Pool, zip_path: Path, timeout_s: float) -> ImportResult:
    """Load the staging table within ``timeout_s``, then swap it in, in autocommit (S12.4).

    A connection a cancelled COPY left broken goes back to the pool as it is; the
    pool discards it.
    """
    async with pool.connection() as conn:
        await conn.set_autocommit(True)
        try:
            deadline = asyncio.timeout(timeout_s)
            try:
                async with deadline:
                    result = await load_staging(conn, zip_path)
            except TimeoutError as err:
                if not deadline.expired():
                    raise
                raise PadronRefreshError("import_timeout") from err
            await swap_staging(conn)
            return result
        except PadronShrankError as err:
            raise PadronRefreshError("rows") from err
        except PadronSwapBusy as err:
            raise PadronRefreshError("swap_busy") from err
        finally:
            if not conn.broken:
                await conn.set_autocommit(False)
