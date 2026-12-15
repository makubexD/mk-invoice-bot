"""Queue a portal probe's report as an issue comment; each caller checks the link is approved (§3)."""

from __future__ import annotations

from typing import Any

from psycopg import AsyncConnection

from invoicebot.net.taught_url import without_session
from invoicebot.queue import outbox


async def add_probe_report(
    conn: AsyncConnection[Any], repo: str, fingerprint: str, url: str, report: dict[str, Any]
) -> None:
    """Add the ``probe_report`` row for the approved ``url`` (D193, R-11.12); does not commit.

    The transport finds the issue by ``fingerprint``, waiting while it is still being created.
    """
    payload = {
        "op": "probe_report",
        "fingerprint": fingerprint,
        "url": without_session(url),
        "report": report,
    }
    await outbox.add(conn, "github", repo, payload)
