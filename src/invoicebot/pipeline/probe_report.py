"""Queue a portal probe's report as an issue comment, only for an approved link (§3)."""

from __future__ import annotations

from typing import Any

from psycopg import AsyncConnection

from invoicebot.gaps.kinds import portal_gap_fingerprint
from invoicebot.net.taught_url import without_session
from invoicebot.queue import outbox
from invoicebot.store import taught_links


async def add_probe_report(
    conn: AsyncConnection[Any], repo: str, ruc_emisor: int, link_version: int, report: dict[str, Any]
) -> bool:
    """Add the ``probe_report`` row if the link at ``link_version`` is approved, and say so; no commit.

    The one place that writes the row, so no caller can send an unapproved URL (D193, D219,
    R-11.12). The transport finds the issue by fingerprint, waiting while it is being created.
    """
    url = await taught_links.approved_url(conn, ruc_emisor, link_version)
    if url is None:
        return False
    payload = {
        "op": "probe_report",
        "fingerprint": portal_gap_fingerprint(ruc_emisor),
        "url": without_session(url),
        "report": report,
    }
    await outbox.add(conn, "github", repo, payload)
    return True
