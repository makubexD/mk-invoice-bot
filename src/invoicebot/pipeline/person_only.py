"""Read a store's person-only verdict from its finished portal probe (D270).

The probe's outcome is saved in ``portal_probes`` for the link version it ran on. A store is
person-only when its link is approved, the probe of that same version is done, and
:func:`~invoicebot.fetchers.browser.probe_protocol.person_only` says so. Nothing is added to the
store: no fetcher or table reads more than that row.
"""

from __future__ import annotations

import logging
from typing import Any

from psycopg import AsyncConnection
from pydantic import ValidationError

from invoicebot.fetchers.browser.probe_protocol import PersonOnly, ProbeReport, person_only
from invoicebot.gaps.kinds import portal_gap_fingerprint
from invoicebot.pipeline.gaps import close_open
from invoicebot.store import portal_probes
from invoicebot.store.taught_links import TaughtLink

logger = logging.getLogger(__name__)

#: The taught link's state once the owner approved it (BR-S06).
_APPROVED = "approved"


async def person_only_reason(conn: AsyncConnection[Any], link: TaughtLink | None) -> PersonOnly | None:
    """Return why the approved ``link``'s page needs a person, or None (D270).

    None for no link, a link not approved, a probe not done, a probe of another link version or a
    report that does not read. Does not commit.
    """
    if link is None or link.state != _APPROVED:
        return None
    probe = await portal_probes.get(conn, link.ruc_emisor)
    if probe is None or probe.state != "done" or probe.link_version != link.version or probe.report is None:
        return None
    try:
        return person_only(ProbeReport.model_validate(probe.report))
    except ValidationError:
        logger.warning("portal probe report does not read; treated as not person-only")
        return None


async def close_gap_if_person_only(conn: AsyncConnection[Any], link: TaughtLink, repo: str | None) -> None:
    """Close the issuer's open PORTAL_MISSING gap and its issue when its approved link is person-only (D270).

    ``repo`` is None when GitHub is off: the gap closes and no issue row is queued.
    Nobody can add this portal to the bot, so the gap has nothing left to ask for (amends D257).
    Does not commit; the caller owns the transaction.
    """
    if await person_only_reason(conn, link) is not None:
        await close_open(conn, portal_gap_fingerprint(link.ruc_emisor), repo)
