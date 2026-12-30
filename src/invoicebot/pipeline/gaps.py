"""Raise a gap, alert the owner and report an opened issue (R-11.2, R-11.5, R-11.8, D116).

:func:`raise_gap` counts one sighting of a gap, then alerts once: with GitHub
enabled it queues a ``create_issue`` outbox row, and the issue callback
:func:`issue_opened` later stores the URL and alerts with it. With GitHub
disabled the owner alert goes out when the gap is raised. Kinds in
``gaps.digest_kinds`` never alert one by one. The daily digest also names again, every
``gaps.realert_days``, an open gap of another kind that was alerted before (D257).
Every function takes the caller's connection or pool and
never opens a transaction of its own except :func:`issue_opened`, the outbox
transport's callback.
"""

from __future__ import annotations

import logging
from collections.abc import Mapping
from dataclasses import asdict, dataclass, replace
from datetime import timedelta
from typing import Any
from uuid import uuid4

from psycopg import AsyncConnection

from invoicebot.channels.base import Button
from invoicebot.config.models import Gaps, Profile
from invoicebot.gaps.kinds import GAP_KINDS, fingerprint, portal_gap_fingerprint
from invoicebot.github.issue_text import IssueFields
from invoicebot.pipeline.gap_teach_button import teach_button
from invoicebot.pipeline.outgoing import queue_admin_alert
from invoicebot.pipeline.probe_report import add_probe_report
from invoicebot.queue import outbox
from invoicebot.rules.messages_es import GAP_DIGEST_LINE, KIND_DESC, MESSAGES
from invoicebot.store import learned_links, padron, portal_probes
from invoicebot.store.db import Pool
from invoicebot.store.gaps import (
    GapRow,
    alert_due,
    close_open_gap,
    get_gap,
    linked_gap,
    mark_alerted,
    mark_closed,
    mark_reported,
    unreported_overdue,
    upsert_gap,
)

logger = logging.getLogger(__name__)

#: The message key and rule id of one gap's owner alert (spec 06 §3).
RULE_GAP_ADMIN = "GAP_admin"

#: The message key and rule id of the daily digest of the digest kinds (spec 06 §3).
RULE_GAP_DIGEST = "GAP_DIGEST_admin"

#: A ref goes to GitHub as it is, so it has no digit that could read as a RUC (D236).
_NO_DIGITS = str.maketrans("0123456789", "ghijklmnop")


#: How long a new PORTAL_MISSING issue waits for a portal probe before it opens (D193).
PORTAL_ISSUE_HOLD = timedelta(hours=12)


@dataclass(frozen=True)
class GapContext:
    """Who receives a gap alert and how the gaps feature is configured."""

    profiles: Mapping[str, Profile]
    gaps_cfg: Gaps


@dataclass(frozen=True)
class GapSighting:
    """One occurrence of a gap: its identity, subject and typed issue facts."""

    kind: str
    parts: tuple[str, ...]
    subject: str
    invoice_id: int | None
    fields: IssueFields
    raised_with: str | None = None


async def raise_gap(
    conn: AsyncConnection[Any],
    ctx: GapContext,
    sighting: GapSighting,
) -> GapRow:
    """Count one sighting and queue its alert, in the caller's transaction (R-11.2, R-11.8).

    A first raise, or a re-alert due after ``gaps.realert_days``, queues the
    issue row (GitHub enabled) or the owner alert (GitHub disabled, non-digest
    kind). An ignored gap is still counted and linked but never alerted.
    """
    kind = GAP_KINDS[sighting.kind]
    gap_fingerprint = fingerprint(sighting.kind, *sighting.parts)
    gap = await upsert_gap(
        conn,
        kind,
        gap_fingerprint,
        sighting.subject,
        sighting.invoice_id,
        raised_with=sighting.raised_with,
    )
    if gap.state == "ignored":
        return gap
    if not gap.raised_now and not await _alert_is_due(conn, ctx, gap):
        return gap
    await _queue_alert(conn, ctx, sighting, gap, gap_fingerprint)
    return gap


async def issue_opened(
    pool: Pool,
    profiles: Mapping[str, Profile],
    gaps_cfg: Gaps,
    gap_fingerprint: str,
    issue_url: str,
) -> None:
    """Report the issue, store its URL and alert the owner with the link (R-11.5, D116).

    Called by the GitHub transport after it creates or reuses an issue. A kind
    in ``gaps.digest_kinds`` is reported but never alerted one by one. A repeated
    call for a URL already stored, as when the outbox row is retried after this
    commit, alerts nothing. An ignored gap gets its URL but no alert (D139). A gap that closed
    before its issue opened keeps its state and the new issue is closed at once, with no alert (D257).
    """
    async with pool.connection() as conn, conn.transaction():
        gap = await get_gap(conn, gap_fingerprint)
        state = await mark_reported(conn, gap_fingerprint, issue_url)
        if state == "closed" and gap is not None and gap.issue_url != issue_url:
            await _queue_close(conn, issue_url, gaps_cfg.github.repo)
            logger.info("gap_issue_closed_on_open", extra={"kind": gap.kind})
            return
        if (
            gap is None
            or gap.state == "ignored"
            or gap.issue_url == issue_url
            or gap.kind in gaps_cfg.digest_kinds
        ):
            return
        await queue_admin_alert(
            conn,
            profiles,
            RULE_GAP_ADMIN,
            _gap_admin_text(gap.kind, gap.subject, issue_url),
            buttons=_alert_buttons(gaps_cfg, gap.kind, gap_fingerprint),
        )
        await mark_alerted(conn, [gap_fingerprint])


async def daily_digest(pool: Pool, profiles: Mapping[str, Profile], gaps_cfg: Gaps) -> None:
    """Send the digest and the overdue-gap alerts in one transaction (R-11.8, R-11.11).

    The digest lists every due gap of ``gaps.digest_kinds``, then stamps their
    alert time. A non-digest gap raised over a day ago that has neither a link
    nor an alert is alerted on its own, without a link. An open gap of another kind that
    was alerted before is listed again once its window passes (D257).
    """
    async with pool.connection() as conn, conn.transaction():
        digests = await _queue_digest(conn, profiles, gaps_cfg)
        overdue = await _queue_overdue(conn, profiles, gaps_cfg)
    logger.info("gap_alerts_queued", extra={"digests": digests, "overdue": overdue})


async def close_gap(conn: AsyncConnection[Any], gap: GapRow, repo: str) -> None:
    """Close a fixed gap and queue the row that closes its issue, if any (D157).

    Does not commit; the caller owns the transaction.
    """
    await mark_closed(conn, gap.fingerprint)
    if gap.issue_url is not None:
        await _queue_close(conn, gap.issue_url, repo)


async def _queue_close(conn: AsyncConnection[Any], issue_url: str, repo: str) -> None:
    """Queue the outbox row that closes one issue (D157)."""
    await outbox.add(conn, "github", repo, {"op": "close_issue", "issue_url": issue_url})


async def close_if_fixed(conn: AsyncConnection[Any], invoice_id: int, kind: str, repo: str) -> None:
    """Close the invoice's linked gap of ``kind`` when it is fixed (R-11.9, D157).

    Called once the invoice gets past the step that failed: a gap
    ``reevaluate`` marked fixed closes, while an open or reported one stays.
    Does not commit; the caller owns the transaction.
    """
    gap = await linked_gap(conn, invoice_id, kind)
    if gap is not None and gap.state == "fixed":
        await close_gap(conn, gap, repo)


async def close_open(conn: AsyncConnection[Any], gap_fingerprint: str, repo: str | None) -> None:
    """Close the gap when it is open or reported, and its issue with it (D257).

    With no ``repo`` (GitHub is off) the gap closes and no close row is queued.

    Does not commit; the caller owns the transaction.
    """
    gap = await close_open_gap(conn, gap_fingerprint)
    if gap is None:
        return
    logger.info(
        "gap_closed_by_itself",
        extra={"kind": gap.kind, "had_issue": gap.issue_url is not None},
    )
    if gap.issue_url is not None and repo is not None:
        await _queue_close(conn, gap.issue_url, repo)


async def close_served(conn: AsyncConnection[Any], ruc_emisor: int, repo: str) -> None:
    """Close the issuer's PORTAL_MISSING gap when its learned link is approved (D257).

    Does not commit; the caller owns the transaction.
    """
    link = await learned_links.get(conn, ruc_emisor)
    if link is None or link.state != learned_links.APPROVED:
        return
    await close_open(conn, portal_gap_fingerprint(ruc_emisor), repo)


async def _queue_digest(conn: AsyncConnection[Any], profiles: Mapping[str, Profile], gaps_cfg: Gaps) -> int:
    """Queue one digest per admin: due digest gaps, then reminders, all stamped (R-11.8, D257).

    Return the number of digests queued per admin, 0 or 1.
    """
    due = await alert_due(conn, gaps_cfg.realert_days, gaps_cfg.digest_kinds)
    other_kinds = [kind for kind in GAP_KINDS if kind not in gaps_cfg.digest_kinds]
    reminders = [
        gap
        for gap in await alert_due(conn, gaps_cfg.realert_days, other_kinds)
        if gap.last_alert_at is not None
    ]
    listed = [*due, *reminders]
    if not listed:
        return 0
    lines = "\n".join(
        GAP_DIGEST_LINE.format(kind_desc=KIND_DESC[gap.kind], subject=gap.subject) for gap in listed
    )
    text = MESSAGES[RULE_GAP_DIGEST].format(gap_lines=lines)
    await queue_admin_alert(conn, profiles, RULE_GAP_DIGEST, text)
    await mark_alerted(conn, [gap.fingerprint for gap in listed])
    return 1


async def _queue_overdue(conn: AsyncConnection[Any], profiles: Mapping[str, Profile], gaps_cfg: Gaps) -> int:
    """Queue an alert for each overdue non-digest gap never alerted; return how many (R-11.11)."""
    overdue = [gap for gap in await unreported_overdue(conn) if gap.kind not in gaps_cfg.digest_kinds]
    if not overdue:
        return 0
    for gap in overdue:
        await queue_admin_alert(
            conn,
            profiles,
            RULE_GAP_ADMIN,
            _gap_admin_text(gap.kind, gap.subject, None),
            buttons=_alert_buttons(gaps_cfg, gap.kind, gap.fingerprint),
        )
    await mark_alerted(conn, [gap.fingerprint for gap in overdue])
    return len(overdue)


async def writes_today(pool: Pool, tz: str) -> int:
    """Return the GitHub writes sent since local midnight on the database clock (R-11.10).

    A ``close_issue`` row counts two: it closes the issue and then comments on it.
    """
    async with pool.connection() as conn:
        cur = await conn.execute(
            """
            SELECT count(*) + count(*) FILTER (WHERE payload_json->>'op' = 'close_issue')
            FROM outbox
            WHERE channel = 'github' AND state = 'sent'
              AND sent_at >= date_trunc('day', now() AT TIME ZONE %(tz)s) AT TIME ZONE %(tz)s
            """,
            {"tz": tz},
        )
        row = await cur.fetchone()
    if row is None:
        raise RuntimeError("SELECT count(*) FROM outbox yielded no row")
    return int(row[0])


async def _alert_is_due(conn: AsyncConnection[Any], ctx: GapContext, gap: GapRow) -> bool:
    """Return whether ``gap`` may be re-alerted now under ``gaps.realert_days`` (D116)."""
    due = await alert_due(conn, ctx.gaps_cfg.realert_days, [gap.kind])
    return any(candidate.fingerprint == gap.fingerprint for candidate in due)


async def _queue_alert(
    conn: AsyncConnection[Any],
    ctx: GapContext,
    sighting: GapSighting,
    gap: GapRow,
    gap_fingerprint: str,
) -> None:
    """Queue the issue row or the owner alert for one raised gap (R-11.5, R-11.8, D116).

    With GitHub enabled and no issue yet, only the issue row is queued: its
    callback alerts with the link. Once the issue exists, a due re-alert
    carries that link.
    """
    if ctx.gaps_cfg.github.enabled and gap.issue_url is None:
        if not await _issue_queued(conn, gap_fingerprint):
            await _queue_issue(conn, ctx, sighting, gap, gap_fingerprint)
        return
    if sighting.kind in ctx.gaps_cfg.digest_kinds:
        return
    await queue_admin_alert(
        conn,
        ctx.profiles,
        RULE_GAP_ADMIN,
        _gap_admin_text(sighting.kind, sighting.subject, gap.issue_url),
        buttons=_alert_buttons(ctx.gaps_cfg, sighting.kind, gap_fingerprint),
    )
    await mark_alerted(conn, [gap_fingerprint])


async def _queue_issue(
    conn: AsyncConnection[Any],
    ctx: GapContext,
    sighting: GapSighting,
    gap: GapRow,
    gap_fingerprint: str,
) -> None:
    """Queue the ``create_issue`` row, held for a probe if due, plus the probe's report (D193)."""
    fields = sighting.fields
    if fields.hint_url is None and gap.hint_url is not None:
        fields = replace(fields, hint_url=gap.hint_url)
    fields = replace(fields, razon_social=await _padron_name(conn, fields.ruc_emisor))
    probe = await _done_probe(conn, sighting)
    held = sighting.kind == "PORTAL_MISSING" and ctx.gaps_cfg.teach_via_chat and probe is None
    repo = ctx.gaps_cfg.github.repo
    issue_id = await outbox.add(
        conn,
        "github",
        repo,
        {
            "op": "create_issue",
            "fingerprint": gap_fingerprint,
            "fields": _issue_payload(fields),
            # Random, so it names no one: a retry finds a person's issue by it (D236).
            "ref": uuid4().hex.translate(_NO_DIGITS),
        },
    )
    if held:
        await outbox.hold(conn, issue_id, PORTAL_ISSUE_HOLD)
    if probe is not None and probe.report is not None:
        # Only an approved link's report goes in the issue (R-11.4).
        await add_probe_report(conn, repo, probe.ruc_emisor, probe.link_version, probe.report)


async def _padron_name(conn: AsyncConnection[Any], ruc_emisor: int | None) -> str | None:
    """Return the padrón's business name, the only one an issue may carry (R-11.12)."""
    row = None if ruc_emisor is None else await padron.lookup(conn, str(ruc_emisor))
    return None if row is None else row.razon_social


async def _done_probe(conn: AsyncConnection[Any], sighting: GapSighting) -> portal_probes.PortalProbe | None:
    """Return the finished probe of a PORTAL_MISSING sighting's issuer, or None (D193)."""
    if sighting.kind != "PORTAL_MISSING":
        return None
    probe = await portal_probes.get(conn, int(sighting.parts[0]))
    return probe if probe is not None and probe.state == "done" else None


async def _issue_queued(conn: AsyncConnection[Any], gap_fingerprint: str) -> bool:
    """Return whether a pending ``create_issue`` row already covers this fingerprint (D117)."""
    cur = await conn.execute(
        """
        SELECT 1
        FROM outbox
        WHERE channel = 'github' AND state = 'pending'
          AND payload_json->>'op' = 'create_issue'
          AND payload_json->>'fingerprint' = %s
        LIMIT 1
        """,
        (gap_fingerprint,),
    )
    return await cur.fetchone() is not None


def _alert_buttons(gaps_cfg: Gaps, kind: str, gap_fingerprint: str) -> list[Button]:
    """Return the alert's [Enseñar portal] button for a PORTAL_MISSING gap when chat teaching is on (D275)."""
    ruc = gap_fingerprint.rsplit(":", 1)[-1]
    if kind != "PORTAL_MISSING" or not gaps_cfg.teach_via_chat or not ruc.isdigit():
        return []
    return [teach_button(int(ruc))]


def _gap_admin_text(kind: str, subject: str, issue_url: str | None) -> str:
    """Render ``GAP_admin`` with the kind's description and its issue link, if any (D116)."""
    issue_line = f" Issue: {issue_url}" if issue_url else ""
    return MESSAGES[RULE_GAP_ADMIN].format(
        kind_desc=KIND_DESC[kind],
        subject=subject,
        issue_line=issue_line,
    )


def _issue_payload(fields: IssueFields) -> dict[str, Any]:
    """Return the JSON payload the GitHub transport reads: typed fields and reason values (D117)."""
    payload = asdict(fields)
    payload["reasons"] = [reason.value for reason in fields.reasons]
    return payload
