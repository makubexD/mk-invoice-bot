"""Integration tests for raising gaps, their alerts and the issue callback (R-11.2, R-11.5, R-11.8)."""

import asyncio
import logging
import re
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest
import pytest_asyncio
from psycopg import AsyncConnection
from psycopg_pool import AsyncConnectionPool

from invoicebot.config.digest import config_digest
from invoicebot.config.loader import load_config
from invoicebot.config.models import Portal, Profile
from invoicebot.fetchers.base import FetchReason
from invoicebot.gaps.kinds import GAP_KINDS, fingerprint
from invoicebot.github.issue_text import IssueFields
from invoicebot.pipeline.gaps import (
    PORTAL_ISSUE_HOLD,
    GapContext,
    GapSighting,
    close_if_fixed,
    close_open,
    close_served,
    daily_digest,
    issue_opened,
    raise_gap,
    writes_today,
)
from invoicebot.queue import outbox
from invoicebot.store import portal_probes, taught_links
from invoicebot.store.gaps import upsert_gap
from invoicebot.store.invoices import create_invoice

pytestmark = pytest.mark.asyncio(loop_scope="session")

EXAMPLE = Path(__file__).resolve().parents[2] / "config" / "example.yaml"
#: From tests/synthetic_rucs.txt; no real RUC may appear here.
ISSUER_RUC = "20000000001"
ISSUER_RUC_INT = 20000000001
SUBJECT = f"RUC {ISSUER_RUC}"
GAP_FINGERPRINT = f"portal_missing:{ISSUER_RUC}"
PARSER_FINGERPRINT = f"parser_miss:{ISSUER_RUC}"
BROKEN_PORTAL_KEY = "synthetic_portal"
BROKEN_FINGERPRINT = f"portal_broken:{BROKEN_PORTAL_KEY}"
ISSUE_URL = "https://github.com/owner/mk-invoice-bot-ops/issues/7"
HINT_URL = "https://portal.example.pe/consulta"
#: The fingerprint parts each config-fixable kind names its gap with (D157).
KIND_PARTS: dict[str, tuple[str, ...]] = {
    "PORTAL_MISSING": (ISSUER_RUC,),
    "PORTAL_BROKEN": (BROKEN_PORTAL_KEY,),
    "TEMPLATE_INVALID": ("work_microsoft", "excel_template"),
}


@pytest_asyncio.fixture(autouse=True, loop_scope="session")
async def clean_gap_tables(db_pool: AsyncConnectionPool[AsyncConnection[Any]]) -> AsyncIterator[None]:
    """Start each test from empty gaps, links and outbox rows."""
    async with db_pool.connection() as conn:
        await conn.execute("DELETE FROM invoice_gaps")
        await conn.execute("DELETE FROM gaps")
        await conn.execute("DELETE FROM outbox")
        await conn.execute("DELETE FROM portal_probes")
        await conn.execute("DELETE FROM taught_links")
    yield


def _context(github_enabled: bool) -> GapContext:
    """Return a context with two admin profiles and one non-admin."""
    cfg = load_config(EXAMPLE)
    owner = cfg.profiles["yo"]
    profiles: dict[str, Profile] = {
        "yo": owner,
        "segundo": owner.model_copy(update={"name": "Segundo", "whatsapp": "51977777777"}),
        "asistente": cfg.profiles["asistente"],
    }
    github = cfg.gaps.github.model_copy(update={"enabled": github_enabled})
    return GapContext(profiles=profiles, gaps_cfg=cfg.gaps.model_copy(update={"github": github}))


def _fields(kind: str, kind_fingerprint: str) -> IssueFields:
    """Return the typed issue facts of a portal gap."""
    return IssueFields(
        kind=kind,
        fingerprint=kind_fingerprint,
        ruc_emisor=ISSUER_RUC_INT,
        razon_social="Tienda Example",
        tipo="01",
        reasons=(FetchReason.NO_PORTAL,),
        portal_key=None,
        hint_url=None,
    )


def _portal_sighting() -> GapSighting:
    """Return one PORTAL_MISSING sighting for the synthetic issuer."""
    return GapSighting(
        kind="PORTAL_MISSING",
        parts=(ISSUER_RUC,),
        subject=SUBJECT,
        invoice_id=None,
        fields=_fields("PORTAL_MISSING", GAP_FINGERPRINT),
    )


def _parser_sighting() -> GapSighting:
    """Return one PARSER_MISS sighting for the synthetic issuer."""
    return GapSighting(
        kind="PARSER_MISS",
        parts=(ISSUER_RUC,),
        subject=SUBJECT,
        invoice_id=None,
        fields=_fields("PARSER_MISS", PARSER_FINGERPRINT),
    )


async def _outbox_rows(conn: AsyncConnection[Any], channel: str) -> list[tuple[str, Any]]:
    """Return the recipient and payload text of a channel's outbox rows."""
    cur = await conn.execute(
        """SELECT "to", payload_json->>'text' FROM outbox WHERE channel = %s ORDER BY id""",
        (channel,),
    )
    return [(str(row[0]), row[1]) for row in await cur.fetchall()]


async def _rule_rows(conn: AsyncConnection[Any], rule_id: str) -> list[tuple[str, str]]:
    """Return the recipient and text of one rule's outbox rows."""
    cur = await conn.execute(
        """SELECT "to", payload_json->>'text' FROM outbox
           WHERE payload_json->>'rule_id' = %s ORDER BY "to" """,
        (rule_id,),
    )
    return [(str(row[0]), str(row[1])) for row in await cur.fetchall()]


async def _insert_raised_gap(
    conn: AsyncConnection[Any], kind: str, gap_fingerprint: str, subject: str
) -> None:
    """Insert an already-raised gap for the digest tests."""
    await conn.execute(
        """
        INSERT INTO gaps (fingerprint, kind, subject, state, raised_at)
        VALUES (%s, %s, %s, 'open', now())
        """,
        (gap_fingerprint, kind, subject),
    )


async def _github_ops(conn: AsyncConnection[Any]) -> list[str]:
    """Return the github outbox rows' ``op`` values, oldest first."""
    cur = await conn.execute("SELECT payload_json->>'op' FROM outbox WHERE channel = 'github' ORDER BY id")
    return [str(op) for (op,) in await cur.fetchall()]


async def _create_issue_payload(conn: AsyncConnection[Any]) -> dict[str, Any]:
    """Return the only github ``create_issue`` row's payload."""
    cur = await conn.execute(
        """
        SELECT payload_json FROM outbox
        WHERE channel = 'github' AND payload_json->>'op' = 'create_issue'
        """
    )
    row = await cur.fetchone()
    assert row is not None
    return dict(row[0])


async def _invoice_id(pool: AsyncConnectionPool[AsyncConnection[Any]]) -> int:
    """Create an invoice a gap can link to and return its id."""
    async with pool.connection() as conn, conn.transaction():
        return await create_invoice(conn, f"gaps-{uuid4().hex}", "whatsapp")


async def _linked_gap(
    conn: AsyncConnection[Any],
    invoice_id: int,
    kind: str,
    *,
    state: str,
    issue_url: str | None = None,
) -> None:
    """Insert a gap of ``kind`` in ``state`` linked to ``invoice_id``."""
    gap_fingerprint = fingerprint(kind, *KIND_PARTS[kind])
    await conn.execute(
        """
        INSERT INTO gaps (fingerprint, kind, subject, state, raised_at, issue_url)
        VALUES (%s, %s, %s, %s, now(), %s)
        """,
        (gap_fingerprint, kind, SUBJECT, state, issue_url),
    )
    await conn.execute(
        "INSERT INTO invoice_gaps (invoice_id, fingerprint) VALUES (%s, %s)",
        (invoice_id, gap_fingerprint),
    )


async def _gap_state(conn: AsyncConnection[Any], kind: str) -> str:
    """Return the state of the gap of ``kind``."""
    cur = await conn.execute(
        "SELECT state FROM gaps WHERE fingerprint = %s",
        (fingerprint(kind, *KIND_PARTS[kind]),),
    )
    row = await cur.fetchone()
    assert row is not None
    return str(row[0])


async def _github_payloads(conn: AsyncConnection[Any]) -> list[tuple[str, dict[str, Any]]]:
    """Return each github outbox row's recipient and payload, oldest first."""
    cur = await conn.execute("""SELECT "to", payload_json FROM outbox WHERE channel = 'github' ORDER BY id""")
    return [(str(to), dict(payload)) for to, payload in await cur.fetchall()]


async def test_close_if_fixed_closes_a_fixed_gap_and_queues_its_close_issue(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """R-11.9: a fixed PORTAL_MISSING gap with an issue closes and queues one close_issue row."""
    repo = load_config(EXAMPLE).gaps.github.repo
    invoice_id = await _invoice_id(db_pool)

    async with db_pool.connection() as conn, conn.transaction():
        await _linked_gap(conn, invoice_id, "PORTAL_MISSING", state="fixed", issue_url=ISSUE_URL)
        await close_if_fixed(conn, invoice_id, "PORTAL_MISSING", repo)

    async with db_pool.connection() as conn:
        state = await _gap_state(conn, "PORTAL_MISSING")
        rows = await _github_payloads(conn)
    assert state == "closed"
    assert rows == [(repo, {"op": "close_issue", "issue_url": ISSUE_URL})]


@pytest.mark.parametrize("kind", sorted(KIND_PARTS))
async def test_close_if_fixed_closes_a_fixed_gap_without_an_issue(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], kind: str
) -> None:
    """R-11.9: a fixed gap with no issue closes without queuing a GitHub row."""
    repo = load_config(EXAMPLE).gaps.github.repo
    invoice_id = await _invoice_id(db_pool)

    async with db_pool.connection() as conn, conn.transaction():
        await _linked_gap(conn, invoice_id, kind, state="fixed")
        await close_if_fixed(conn, invoice_id, kind, repo)

    async with db_pool.connection() as conn:
        state = await _gap_state(conn, kind)
        rows = await _github_payloads(conn)
    assert state == "closed"
    assert rows == []


@pytest.mark.parametrize("kind", sorted(KIND_PARTS))
async def test_close_if_fixed_leaves_a_reported_gap_unclosed(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], kind: str
) -> None:
    """R-11.9: a reported gap is not closed by the invoice getting past the step."""
    repo = load_config(EXAMPLE).gaps.github.repo
    invoice_id = await _invoice_id(db_pool)

    async with db_pool.connection() as conn, conn.transaction():
        await _linked_gap(conn, invoice_id, kind, state="reported", issue_url=ISSUE_URL)
        await close_if_fixed(conn, invoice_id, kind, repo)

    async with db_pool.connection() as conn:
        state = await _gap_state(conn, kind)
        rows = await _github_payloads(conn)
    assert state == "reported"
    assert rows == []


async def test_raising_twice_queues_one_github_row(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """R-11.2: two raises of one fingerprint queue a single github create_issue row."""
    ctx = _context(github_enabled=True)
    async with db_pool.connection() as conn:
        await raise_gap(conn, ctx, _portal_sighting())
        second = await raise_gap(conn, ctx, _portal_sighting())
        cur = await conn.execute(
            "SELECT count(*) FROM outbox WHERE channel = 'github' AND payload_json->>'fingerprint' = %s",
            (GAP_FINGERPRINT,),
        )
        count_row = await cur.fetchone()

    assert second.count == 2
    assert count_row == (1,)


async def test_a_portal_broken_sighting_stores_the_portal_digest(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """D157: raising a PORTAL_BROKEN gap stores the portal's digest in gaps.raised_with."""
    portal = Portal(key=BROKEN_PORTAL_KEY, adapter="generic_form", status="active")
    ctx = _context(github_enabled=True)
    sighting = GapSighting(
        kind="PORTAL_BROKEN",
        parts=(BROKEN_PORTAL_KEY,),
        subject=f"Portal {BROKEN_PORTAL_KEY}",
        invoice_id=None,
        fields=_fields("PORTAL_BROKEN", BROKEN_FINGERPRINT),
        raised_with=config_digest(portal),
    )

    async with db_pool.connection() as conn:
        await raise_gap(conn, ctx, sighting)
        cur = await conn.execute("SELECT raised_with FROM gaps WHERE fingerprint = %s", (BROKEN_FINGERPRINT,))
        stored = await cur.fetchone()

    assert stored == (config_digest(portal),)


async def test_a_pending_comment_does_not_block_a_new_create_issue(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """D118: a pending comment row for the fingerprint still lets a new sighting queue create_issue."""
    ctx = _context(github_enabled=True)
    async with db_pool.connection() as conn:
        await outbox.add(
            conn,
            "github",
            str(ctx.gaps_cfg.github.repo),
            {
                "op": "comment",
                "fingerprint": GAP_FINGERPRINT,
                "issue_url": ISSUE_URL,
                "hint_url": HINT_URL,
            },
        )
        await raise_gap(conn, ctx, _portal_sighting())
        ops = await _github_ops(conn)

    assert ops == ["comment", "create_issue"]


async def test_a_new_create_issue_carries_the_gaps_stored_hint(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """D118: a gap that already has a hint_url puts it in the new create_issue fields."""
    ctx = _context(github_enabled=True)
    async with db_pool.connection() as conn:
        await _insert_raised_gap(conn, "PORTAL_MISSING", GAP_FINGERPRINT, SUBJECT)
        await conn.execute(
            "UPDATE gaps SET hint_url = %s WHERE fingerprint = %s",
            (HINT_URL, GAP_FINGERPRINT),
        )
        await raise_gap(conn, ctx, _portal_sighting())
        payload = await _create_issue_payload(conn)

    assert payload["fields"]["hint_url"] == HINT_URL


async def test_github_disabled_alerts_each_admin_once(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """R-11.8: GitHub disabled sends one GAP_admin per admin, and the second raise adds none."""
    ctx = _context(github_enabled=False)
    async with db_pool.connection() as conn:
        await raise_gap(conn, ctx, _portal_sighting())
        await raise_gap(conn, ctx, _portal_sighting())
        cur = await conn.execute(
            """SELECT "to" FROM outbox WHERE payload_json->>'rule_id' = 'GAP_admin' ORDER BY "to" """
        )
        recipients = [str(row[0]) for row in await cur.fetchall()]

    assert recipients == ["segundo", "yo"]


async def test_digest_only_parser_miss_queues_no_alert(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """R-11.8: a raised digest-only PARSER_MISS gap queues no owner alert."""
    ctx = _context(github_enabled=False)
    async with db_pool.connection() as conn:
        await raise_gap(conn, ctx, _parser_sighting())
        second = await raise_gap(conn, ctx, _parser_sighting())
        cur = await conn.execute("SELECT count(*) FROM outbox")
        count_row = await cur.fetchone()

    assert second.raised_now is True
    assert count_row == (0,)


async def test_daily_digest_lists_each_due_gap_once_per_admin(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """R-11.8: two PARSER_MISS and one UNROUTED_BUYER gap make one three-line digest per admin, once."""
    ctx = _context(github_enabled=False)
    async with db_pool.connection() as conn:
        await _insert_raised_gap(conn, "PARSER_MISS", "parser_miss:issuer-a", "Emisor A")
        await _insert_raised_gap(conn, "PARSER_MISS", "parser_miss:issuer-b", "Emisor B")
        await _insert_raised_gap(conn, "UNROUTED_BUYER", "unrouted:buyer-a", "Comprador A")

    await daily_digest(db_pool, ctx.profiles, ctx.gaps_cfg)
    async with db_pool.connection() as conn:
        first = await _rule_rows(conn, "GAP_DIGEST_admin")
    await daily_digest(db_pool, ctx.profiles, ctx.gaps_cfg)
    async with db_pool.connection() as conn:
        second = await _rule_rows(conn, "GAP_DIGEST_admin")

    assert [recipient for recipient, _ in first] == ["segundo", "yo"]
    assert all(text.count("•") == 3 for _, text in first)
    assert second == first


async def test_daily_digest_alerts_an_overdue_gap_without_a_link_once(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """R-11.11: a PORTAL_MISSING gap raised 25 h ago alerts each admin once, without a link."""
    ctx = _context(github_enabled=False)
    async with db_pool.connection() as conn:
        await _insert_raised_gap(conn, "PORTAL_MISSING", GAP_FINGERPRINT, SUBJECT)
        await conn.execute(
            "UPDATE gaps SET raised_at = now() - interval '25 hours' WHERE fingerprint = %s",
            (GAP_FINGERPRINT,),
        )

    await daily_digest(db_pool, ctx.profiles, ctx.gaps_cfg)
    async with db_pool.connection() as conn:
        first = await _rule_rows(conn, "GAP_admin")
        cur = await conn.execute(
            "SELECT last_alert_at IS NOT NULL FROM gaps WHERE fingerprint = %s",
            (GAP_FINGERPRINT,),
        )
        alerted = await cur.fetchone()
    await daily_digest(db_pool, ctx.profiles, ctx.gaps_cfg)
    async with db_pool.connection() as conn:
        second = await _rule_rows(conn, "GAP_admin")

    assert [recipient for recipient, _ in first] == ["segundo", "yo"]
    assert all("Issue:" not in text for _, text in first)
    assert alerted == (True,)
    assert second == first


async def test_issue_opened_reports_and_alerts_with_the_link(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """R-11.5: issue_opened stores the URL, sets reported and alerts with the link."""
    ctx = _context(github_enabled=True)
    async with db_pool.connection() as conn:
        await raise_gap(conn, ctx, _portal_sighting())

    await issue_opened(db_pool, ctx.profiles, ctx.gaps_cfg, GAP_FINGERPRINT, ISSUE_URL)

    async with db_pool.connection() as conn:
        cur = await conn.execute(
            "SELECT state, issue_url FROM gaps WHERE fingerprint = %s",
            (GAP_FINGERPRINT,),
        )
        gap_row = await cur.fetchone()
        alerts = await _outbox_rows(conn, "whatsapp")

    assert gap_row == ("reported", ISSUE_URL)
    assert sorted(recipient for recipient, _ in alerts) == ["segundo", "yo"]
    assert all(ISSUE_URL in text for _, text in alerts)


async def test_issue_opened_on_an_ignored_gap_stores_the_url_without_alerting(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """D139: an ignored gap with a queued issue keeps its state, stores the URL and alerts nobody."""
    ctx = _context(github_enabled=True)
    async with db_pool.connection() as conn:
        await raise_gap(conn, ctx, _portal_sighting())
        await conn.execute(
            "UPDATE gaps SET state = 'ignored' WHERE fingerprint = %s",
            (GAP_FINGERPRINT,),
        )

    await issue_opened(db_pool, ctx.profiles, ctx.gaps_cfg, GAP_FINGERPRINT, ISSUE_URL)

    async with db_pool.connection() as conn:
        cur = await conn.execute(
            "SELECT state, issue_url FROM gaps WHERE fingerprint = %s",
            (GAP_FINGERPRINT,),
        )
        gap_row = await cur.fetchone()
        alerts = await _rule_rows(conn, "GAP_admin")

    assert gap_row == ("ignored", ISSUE_URL)
    assert alerts == []


async def test_a_realdert_after_the_window_alerts_again(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """R-11.8: a raise 8 days after the last alert alerts again when realert_days is 7."""
    ctx = _context(github_enabled=False)
    assert ctx.gaps_cfg.realert_days == 7
    async with db_pool.connection() as conn:
        await raise_gap(conn, ctx, _portal_sighting())
        await conn.execute(
            "UPDATE gaps SET last_alert_at = now() - interval '8 days' WHERE fingerprint = %s",
            (GAP_FINGERPRINT,),
        )
        await raise_gap(conn, ctx, _portal_sighting())
        cur = await conn.execute(
            """
            SELECT "to", count(*) FROM outbox
            WHERE payload_json->>'rule_id' = 'GAP_admin'
            GROUP BY "to"
            """
        )
        counts = {str(row[0]): int(row[1]) for row in await cur.fetchall()}

    assert counts == {"segundo": 2, "yo": 2}


async def test_a_realert_with_github_enabled_carries_the_issue_link(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """R-11.8: with an open issue, a raise 8 days after the last alert alerts again with its link."""
    ctx = _context(github_enabled=True)
    async with db_pool.connection() as conn:
        await raise_gap(conn, ctx, _portal_sighting())
    await issue_opened(db_pool, ctx.profiles, ctx.gaps_cfg, GAP_FINGERPRINT, ISSUE_URL)
    async with db_pool.connection() as conn:
        await conn.execute(
            "UPDATE gaps SET last_alert_at = now() - interval '8 days' WHERE fingerprint = %s",
            (GAP_FINGERPRINT,),
        )
        await raise_gap(conn, ctx, _portal_sighting())
        alerts = await _rule_rows(conn, "GAP_admin")
        github_rows = await _outbox_rows(conn, "github")

    assert [recipient for recipient, _ in alerts] == ["segundo", "segundo", "yo", "yo"]
    assert all(ISSUE_URL in text for _, text in alerts)
    assert len(github_rows) == 1


async def test_a_repeated_issue_callback_alerts_once(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """R-11.5: issue_opened called again with the stored URL queues no second alert."""
    ctx = _context(github_enabled=True)
    async with db_pool.connection() as conn:
        await raise_gap(conn, ctx, _portal_sighting())

    await issue_opened(db_pool, ctx.profiles, ctx.gaps_cfg, GAP_FINGERPRINT, ISSUE_URL)
    await issue_opened(db_pool, ctx.profiles, ctx.gaps_cfg, GAP_FINGERPRINT, ISSUE_URL)

    async with db_pool.connection() as conn:
        alerts = await _rule_rows(conn, "GAP_admin")

    assert [recipient for recipient, _ in alerts] == ["segundo", "yo"]


async def test_ignored_gap_is_counted_but_queues_nothing(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """R-11.2: an ignored gap still counts the sighting and queues no alert."""
    ctx = _context(github_enabled=False)
    async with db_pool.connection() as conn:
        await upsert_gap(conn, GAP_KINDS["PORTAL_MISSING"], GAP_FINGERPRINT, SUBJECT, None)
        await conn.execute("UPDATE gaps SET state = 'ignored' WHERE fingerprint = %s", (GAP_FINGERPRINT,))
        gap = await raise_gap(conn, ctx, _portal_sighting())
        cur = await conn.execute("SELECT count(*) FROM outbox")
        count_row = await cur.fetchone()

    assert gap.state == "ignored"
    assert gap.count == 2
    assert count_row == (0,)


async def test_writes_today_counts_only_github_rows_since_local_midnight(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """R-11.10: writes_today counts sent github rows since local midnight, not older or other channels."""
    async with db_pool.connection() as conn:
        await conn.execute(
            """
            INSERT INTO outbox (channel, "to", payload_json, state, sent_at)
            VALUES ('github', 'owner/repo', '{}'::jsonb, 'sent', now()),
                   ('github', 'owner/repo', '{}'::jsonb, 'sent', now() - interval '2 days'),
                   ('whatsapp', 'yo', '{}'::jsonb, 'sent', now())
            """
        )

    assert await writes_today(db_pool, "America/Lima") == 1


async def _create_issue_hold_seconds(conn: AsyncConnection[Any]) -> float:
    """Return how many seconds ahead of now the one ``create_issue`` row is due."""
    cur = await conn.execute(
        """
        SELECT extract(epoch FROM run_after - now()) FROM outbox
        WHERE payload_json->>'op' = 'create_issue'
        """
    )
    rows = await cur.fetchall()
    assert len(rows) == 1
    return float(rows[0][0])


async def _probe_report_rows(conn: AsyncConnection[Any]) -> list[dict[str, Any]]:
    """Return the payloads of every ``probe_report`` outbox row."""
    cur = await conn.execute("SELECT payload_json FROM outbox WHERE payload_json->>'op' = 'probe_report'")
    return [row[0] for row in await cur.fetchall()]


def _teach_context(teach: bool) -> GapContext:
    """Return a GitHub-enabled context with ``gaps.teach_via_chat`` set to ``teach``."""
    ctx = _context(True)
    return GapContext(
        profiles=ctx.profiles,
        gaps_cfg=ctx.gaps_cfg.model_copy(update={"teach_via_chat": teach}),
    )


async def test_a_first_portal_missing_issue_is_held_while_teaching_is_on(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """R-11.5, D193: the issue row of a PORTAL_MISSING gap waits 12 h for a probe."""
    async with db_pool.connection() as conn:
        await raise_gap(conn, _teach_context(True), _portal_sighting())
        hold = await _create_issue_hold_seconds(conn)
    assert abs(hold - PORTAL_ISSUE_HOLD.total_seconds()) < 60


async def test_a_portal_missing_issue_is_immediate_with_teaching_off(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """R-11.5, D193: with teach_via_chat off nothing waits for a probe."""
    async with db_pool.connection() as conn:
        await raise_gap(conn, _teach_context(False), _portal_sighting())
        assert abs(await _create_issue_hold_seconds(conn)) < 60


async def test_a_done_probe_opens_the_issue_now_and_queues_its_report(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """R-11.5, D193: a done probe means no hold, and one probe_report row follows the issue row."""
    report = {"fields": [], "note": "synthetic"}
    async with db_pool.connection() as conn:
        version = await taught_links.propose(conn, ISSUER_RUC_INT, HINT_URL, "yo")
        assert version is not None
        assert await taught_links.decide(conn, ISSUER_RUC_INT, version, approved=True) is not None
        await portal_probes.start(conn, ISSUER_RUC_INT, version, None)
        assert await portal_probes.finish(conn, ISSUER_RUC_INT, version, "ok", report)
        await raise_gap(conn, _teach_context(True), _portal_sighting())
        hold = await _create_issue_hold_seconds(conn)
        reports = await _probe_report_rows(conn)
    assert abs(hold) < 60
    assert len(reports) == 1
    assert reports[0]["op"] == "probe_report"
    assert reports[0]["fingerprint"] == GAP_FINGERPRINT
    assert reports[0]["url"] == HINT_URL
    assert reports[0]["report"] == report


async def test_a_done_probe_of_an_unapproved_link_queues_no_report(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """R-11.4, D193: a link not approved at the probe's version never reaches the issue."""
    async with db_pool.connection() as conn:
        version = await taught_links.propose(conn, ISSUER_RUC_INT, HINT_URL, "yo")
        assert version is not None
        await portal_probes.start(conn, ISSUER_RUC_INT, version, None)
        assert await portal_probes.finish(conn, ISSUER_RUC_INT, version, "ok", {"fields": []})
        await raise_gap(conn, _teach_context(True), _portal_sighting())
        reports = await _probe_report_rows(conn)
    assert reports == []


async def test_a_queued_probe_still_holds_the_issue(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """R-11.5, D193: only a done probe lifts the hold; a queued one keeps it."""
    async with db_pool.connection() as conn:
        await portal_probes.start(conn, ISSUER_RUC_INT, 1, None)
        await raise_gap(conn, _teach_context(True), _portal_sighting())
        hold = await _create_issue_hold_seconds(conn)
        reports = await _probe_report_rows(conn)
    assert abs(hold - PORTAL_ISSUE_HOLD.total_seconds()) < 60
    assert reports == []


async def test_a_portal_broken_issue_is_never_held(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """R-11.5, D193: only PORTAL_MISSING waits; PORTAL_BROKEN opens at once."""
    sighting = GapSighting(
        kind="PORTAL_BROKEN",
        parts=(BROKEN_PORTAL_KEY,),
        subject=f"{BROKEN_PORTAL_KEY}",
        invoice_id=None,
        fields=_fields("PORTAL_BROKEN", BROKEN_FINGERPRINT),
    )
    async with db_pool.connection() as conn:
        await raise_gap(conn, _teach_context(True), sighting)
        assert abs(await _create_issue_hold_seconds(conn)) < 60


async def test_a_queued_issue_row_carries_its_own_ref(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """D236: each create_issue row has a random ref, which names no one."""
    async with db_pool.connection() as conn:
        await raise_gap(conn, _context(github_enabled=True), _portal_sighting())
        payload = await _create_issue_payload(conn)

    assert re.fullmatch(r"[a-p]{32}", payload["ref"])


async def test_daily_digest_logs_how_many_alerts_it_queued_and_no_subject(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], caplog: pytest.LogCaptureFixture
) -> None:
    ctx = _context(github_enabled=False)
    async with db_pool.connection() as conn:
        await _insert_raised_gap(conn, "PARSER_MISS", "parser_miss:issuer-a", "20100000001")
        await _insert_raised_gap(conn, "PORTAL_MISSING", GAP_FINGERPRINT, "20100000002")
        await conn.execute(
            "UPDATE gaps SET raised_at = now() - interval '25 hours' WHERE fingerprint = %s",
            (GAP_FINGERPRINT,),
        )
    caplog.set_level(logging.INFO, logger="invoicebot.pipeline.gaps")

    await daily_digest(db_pool, ctx.profiles, ctx.gaps_cfg)
    await daily_digest(db_pool, ctx.profiles, ctx.gaps_cfg)

    counts = [(record.__dict__["digests"], record.__dict__["overdue"]) for record in caplog.records]
    assert counts == [(1, 1), (0, 0)]
    assert "2010000000" not in str([record.__dict__ for record in caplog.records])


@pytest.mark.parametrize("padron_name", [None, "ACME S.A.C."])
async def test_the_issue_carries_only_the_padron_business_name(
    padron_name: str | None, db_pool: AsyncConnectionPool[AsyncConnection[Any]]
) -> None:
    """R-11.12: the sighting's read name never reaches GitHub; only the padrón's does."""
    async with db_pool.connection() as conn:
        await conn.execute("DELETE FROM padron WHERE ruc = %s", (ISSUER_RUC_INT,))
        if padron_name is not None:
            await conn.execute(
                "INSERT INTO padron (ruc, razon_social, estado, condicion) VALUES (%s, %s, %s, %s)",
                (ISSUER_RUC_INT, padron_name, "ACTIVO", "HABIDO"),
            )
        await raise_gap(conn, _teach_context(False), _portal_sighting())
        payload = await _create_issue_payload(conn)
        await conn.execute("DELETE FROM padron WHERE ruc = %s", (ISSUER_RUC_INT,))

    assert payload["fields"]["razon_social"] == padron_name


async def test_writes_today_counts_a_close_as_two_writes(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """R-11.10: a close_issue row patches the issue and comments on it, so it spends two."""
    async with db_pool.connection() as conn:
        await conn.execute(
            """
            INSERT INTO outbox (channel, "to", payload_json, state, sent_at)
            VALUES ('github', 'owner/repo', '{"op": "close_issue"}'::jsonb, 'sent', now()),
                   ('github', 'owner/repo', '{"op": "comment"}'::jsonb, 'sent', now())
            """
        )

    assert await writes_today(db_pool, "America/Lima") == 3


REPO = "owner/mk-invoice-bot-ops"
BROKEN_FP = "portal_broken:synthetic_portal"
OTHER_FP = "portal_missing:20000000002"


async def _gap_with(
    conn: AsyncConnection[Any],
    kind: str,
    gap_fingerprint: str,
    *,
    state: str = "reported",
    alerted_days_ago: int | None = 8,
    raised_hours_ago: int = 1,
) -> None:
    """Insert a raised gap in ``state``; one that was alerted has an issue too (reminder tests)."""
    subject = f"RUC {gap_fingerprint.split(':')[1]}"
    await conn.execute(
        """
        INSERT INTO gaps (fingerprint, kind, subject, state, raised_at, last_alert_at, issue_url)
        VALUES (%s, %s, %s, %s, now() - make_interval(hours => %s),
                CASE WHEN %s::int IS NULL THEN NULL ELSE now() - make_interval(days => %s::int) END, %s)
        """,
        (
            gap_fingerprint,
            kind,
            subject,
            state,
            raised_hours_ago,
            alerted_days_ago,
            alerted_days_ago,
            ISSUE_URL if alerted_days_ago is not None else None,
        ),
    )


async def _state_of(conn: AsyncConnection[Any], gap_fingerprint: str) -> str:
    """Return a gap's state."""
    cur = await conn.execute("SELECT state FROM gaps WHERE fingerprint = %s", (gap_fingerprint,))
    row = await cur.fetchone()
    assert row is not None
    return str(row[0])


async def _digest_texts(conn: AsyncConnection[Any]) -> list[tuple[str, str]]:
    """Return the digest rows' recipients and texts."""
    return await _rule_rows(conn, "GAP_DIGEST_admin")


async def test_digest_names_a_reported_portal_gap_again_after_the_window(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """R-11.8, D257: a reported portal gap alerted 8 days ago is in the digest; a second run adds none."""
    ctx = _context(github_enabled=False)
    async with db_pool.connection() as conn:
        await _gap_with(conn, "PORTAL_MISSING", GAP_FINGERPRINT)

    await daily_digest(db_pool, ctx.profiles, ctx.gaps_cfg)
    async with db_pool.connection() as conn:
        first = await _digest_texts(conn)
        cur = await conn.execute(
            "SELECT last_alert_at > now() - interval '1 minute' FROM gaps WHERE fingerprint = %s",
            (GAP_FINGERPRINT,),
        )
        stamped = await cur.fetchone()
    await daily_digest(db_pool, ctx.profiles, ctx.gaps_cfg)
    async with db_pool.connection() as conn:
        second = await _digest_texts(conn)

    assert [recipient for recipient, _ in first] == ["segundo", "yo"]
    assert all(f"portal de descarga desconocido — {SUBJECT}" in text for _, text in first)
    assert stamped == (True,)
    assert second == first


async def test_digest_skips_a_gap_alerted_two_days_ago(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """R-11.8, D257: a reported gap alerted 2 days ago is not named."""
    ctx = _context(github_enabled=False)
    async with db_pool.connection() as conn:
        await _gap_with(conn, "PORTAL_MISSING", GAP_FINGERPRINT, alerted_days_ago=2)

    await daily_digest(db_pool, ctx.profiles, ctx.gaps_cfg)

    async with db_pool.connection() as conn:
        assert await _digest_texts(conn) == []


async def test_a_never_alerted_portal_gap_is_no_reminder_and_no_overdue_alert(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """R-11.8, D257: a gap raised 1 h ago and never alerted gets no digest, no overdue alert, no stamp."""
    ctx = _context(github_enabled=False)
    async with db_pool.connection() as conn:
        await _gap_with(conn, "PORTAL_MISSING", GAP_FINGERPRINT, state="open", alerted_days_ago=None)

    await daily_digest(db_pool, ctx.profiles, ctx.gaps_cfg)

    async with db_pool.connection() as conn:
        assert await _digest_texts(conn) == []
        assert await _rule_rows(conn, "GAP_admin") == []
        cur = await conn.execute("SELECT last_alert_at FROM gaps WHERE fingerprint = %s", (GAP_FINGERPRINT,))
        assert await cur.fetchone() == (None,)


@pytest.mark.parametrize("state", ["closed", "ignored"])
async def test_digest_skips_a_closed_or_ignored_gap(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], state: str
) -> None:
    """R-11.8, D257: a closed or ignored gap last alerted 8 days ago is not named."""
    ctx = _context(github_enabled=False)
    async with db_pool.connection() as conn:
        await _gap_with(conn, "PORTAL_MISSING", GAP_FINGERPRINT, state=state)
        await _gap_with(conn, "PORTAL_BROKEN", BROKEN_FP, state=state)

    await daily_digest(db_pool, ctx.profiles, ctx.gaps_cfg)

    async with db_pool.connection() as conn:
        assert await _digest_texts(conn) == []


async def test_a_closed_gap_with_no_issue_and_no_alert_raises_no_overdue_alert(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """R-11.11, D257: a closed PORTAL_MISSING gap raised 25 h ago without alert gets nothing."""
    ctx = _context(github_enabled=False)
    async with db_pool.connection() as conn:
        await _gap_with(
            conn,
            "PORTAL_MISSING",
            GAP_FINGERPRINT,
            state="closed",
            alerted_days_ago=None,
            raised_hours_ago=25,
        )

    await daily_digest(db_pool, ctx.profiles, ctx.gaps_cfg)

    async with db_pool.connection() as conn:
        assert await _digest_texts(conn) == []
        assert await _rule_rows(conn, "GAP_admin") == []


async def test_digest_lists_digest_kinds_before_reminders_and_stamps_both(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """R-11.8, D257: one message per admin, the PARSER_MISS line first, then the reminder; both stamped."""
    ctx = _context(github_enabled=False)
    async with db_pool.connection() as conn:
        await _gap_with(conn, "PORTAL_MISSING", GAP_FINGERPRINT)
        await _gap_with(
            conn,
            "PARSER_MISS",
            "parser_miss:20000000005",
            state="open",
            alerted_days_ago=None,
        )

    await daily_digest(db_pool, ctx.profiles, ctx.gaps_cfg)

    async with db_pool.connection() as conn:
        rows = await _digest_texts(conn)
        cur = await conn.execute(
            "SELECT count(*) FROM gaps WHERE last_alert_at > now() - interval '1 minute'"
        )
        stamped = await cur.fetchone()
    assert [recipient for recipient, _ in rows] == ["segundo", "yo"]
    for _, text in rows:
        assert text.index("RUC 20000000005") < text.index("RUC 20000000001")
    assert stamped == (2,)


async def test_close_open_closes_a_reported_gap_and_its_issue(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """D257: close_open closes a reported gap and queues one close_issue row with its URL."""
    async with db_pool.connection() as conn:
        await _gap_with(conn, "PORTAL_MISSING", GAP_FINGERPRINT)
        await close_open(conn, GAP_FINGERPRINT, REPO)
        await close_open(conn, GAP_FINGERPRINT, REPO)
        state = await _state_of(conn, GAP_FINGERPRINT)
        payloads = await _github_payloads(conn)

    assert state == "closed"
    assert payloads == [(REPO, {"op": "close_issue", "issue_url": ISSUE_URL})]


async def test_close_open_logs_a_gap_that_ends_by_itself(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], caplog: pytest.LogCaptureFixture
) -> None:
    """D257: a gap closed by close_open leaves one log line; a second call and an unknown gap leave none."""
    caplog.set_level(logging.INFO, logger="invoicebot.pipeline.gaps")
    async with db_pool.connection() as conn:
        await _gap_with(conn, "PORTAL_MISSING", GAP_FINGERPRINT)
        await close_open(conn, GAP_FINGERPRINT, REPO)
        await close_open(conn, GAP_FINGERPRINT, REPO)
        await close_open(conn, "unknown:0", REPO)

    records = [r for r in caplog.records if r.message == "gap_closed_by_itself"]
    assert len(records) == 1
    assert (records[0].fingerprint, records[0].kind, records[0].had_issue) == (  # type: ignore[attr-defined]
        GAP_FINGERPRINT,
        "PORTAL_MISSING",
        True,
    )


async def test_issue_opened_for_a_closed_gap_logs_the_close(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], caplog: pytest.LogCaptureFixture
) -> None:
    """D257: an issue closed at once because its gap already closed leaves a log line."""
    caplog.set_level(logging.INFO, logger="invoicebot.pipeline.gaps")
    ctx = _context(github_enabled=True)
    async with db_pool.connection() as conn:
        await _gap_with(conn, "PORTAL_MISSING", GAP_FINGERPRINT, state="closed", alerted_days_ago=None)

    await issue_opened(db_pool, ctx.profiles, ctx.gaps_cfg, GAP_FINGERPRINT, ISSUE_URL)

    assert [r.message for r in caplog.records if r.message == "gap_issue_closed_on_open"] == [
        "gap_issue_closed_on_open"
    ]


async def test_close_open_closes_an_open_gap_without_an_issue_row(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """D257: an open gap with no issue closes and queues no github row."""
    async with db_pool.connection() as conn:
        await _gap_with(conn, "PORTAL_MISSING", GAP_FINGERPRINT, state="open", alerted_days_ago=None)
        await close_open(conn, GAP_FINGERPRINT, REPO)
        state = await _state_of(conn, GAP_FINGERPRINT)
        ops = await _github_ops(conn)

    assert (state, ops) == ("closed", [])


async def test_close_open_on_an_unknown_fingerprint_does_nothing(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """D257: close_open on a fingerprint with no row changes nothing and does not fail."""
    async with db_pool.connection() as conn:
        await close_open(conn, GAP_FINGERPRINT, REPO)
        assert await _github_ops(conn) == []


@pytest.mark.parametrize("state", ["ignored", "fixed"])
async def test_close_open_leaves_an_ignored_or_fixed_gap(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], state: str
) -> None:
    """D257: close_open keeps an ignored or fixed gap and queues no row."""
    async with db_pool.connection() as conn:
        await _gap_with(conn, "PORTAL_MISSING", GAP_FINGERPRINT, state=state)
        await close_open(conn, GAP_FINGERPRINT, REPO)
        after = await _state_of(conn, GAP_FINGERPRINT)
        ops = await _github_ops(conn)

    assert (after, ops) == (state, [])


@pytest.mark.parametrize(
    ("link_state", "closes"), [("approved", True), ("worked", False), ("rejected", False), (None, False)]
)
async def test_close_served_closes_the_portal_gap_only_for_an_approved_link(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], link_state: str | None, closes: bool
) -> None:
    """D257: close_served closes the issuer's PORTAL_MISSING gap only when its link is approved."""
    async with db_pool.connection() as conn:
        await conn.execute("DELETE FROM learned_links WHERE ruc_emisor = %s", (ISSUER_RUC_INT,))
        if link_state is not None:
            await conn.execute(
                "INSERT INTO learned_links (ruc_emisor, template, state) VALUES (%s, '{}'::jsonb, %s)",
                (ISSUER_RUC_INT, link_state),
            )
        await _gap_with(conn, "PORTAL_MISSING", GAP_FINGERPRINT)
        await close_served(conn, ISSUER_RUC_INT, REPO)
        state = await _state_of(conn, GAP_FINGERPRINT)
        ops = await _github_ops(conn)
        await conn.execute("DELETE FROM learned_links WHERE ruc_emisor = %s", (ISSUER_RUC_INT,))

    assert (state, ops) == (("closed", ["close_issue"]) if closes else ("reported", []))


async def test_close_served_with_an_approved_link_and_no_gap_does_nothing(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """D257: an approved link and no gap changes nothing and does not fail."""
    async with db_pool.connection() as conn:
        await conn.execute("DELETE FROM learned_links WHERE ruc_emisor = %s", (ISSUER_RUC_INT,))
        await conn.execute(
            "INSERT INTO learned_links (ruc_emisor, template, state) VALUES (%s, '{}'::jsonb, 'approved')",
            (ISSUER_RUC_INT,),
        )
        await close_served(conn, ISSUER_RUC_INT, REPO)
        ops = await _github_ops(conn)
        await conn.execute("DELETE FROM learned_links WHERE ruc_emisor = %s", (ISSUER_RUC_INT,))

    assert ops == []


@pytest.mark.parametrize("kind", ["PORTAL_MISSING", "PARSER_MISS"])
async def test_issue_opened_for_a_closed_gap_closes_the_new_issue_at_once(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], kind: str
) -> None:
    """R-11.5, D257: an issue that opens for a closed gap is closed, with no alert, even when retried."""
    ctx = _context(github_enabled=True)
    gap_fp = GAP_FINGERPRINT if kind == "PORTAL_MISSING" else PARSER_FINGERPRINT
    async with db_pool.connection() as conn:
        await _gap_with(conn, kind, gap_fp, state="closed", alerted_days_ago=None)

    await issue_opened(db_pool, ctx.profiles, ctx.gaps_cfg, gap_fp, ISSUE_URL)
    await issue_opened(db_pool, ctx.profiles, ctx.gaps_cfg, gap_fp, ISSUE_URL)

    async with db_pool.connection() as conn:
        cur = await conn.execute(
            "SELECT state, issue_url, last_alert_at FROM gaps WHERE fingerprint = %s", (gap_fp,)
        )
        row = await cur.fetchone()
        payloads = await _github_payloads(conn)
        alerts = await _rule_rows(conn, "GAP_admin")

    assert row == ("closed", ISSUE_URL, None)
    assert payloads == [(REPO, {"op": "close_issue", "issue_url": ISSUE_URL})]
    assert alerts == []


async def test_issue_opened_for_an_open_portal_gap_still_alerts(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """R-11.5, D257: an open gap goes to reported, alerts and queues no close_issue row."""
    ctx = _context(github_enabled=True)
    async with db_pool.connection() as conn:
        await raise_gap(conn, ctx, _portal_sighting())
        # the create_issue row stays; only close_issue rows matter here

    await issue_opened(db_pool, ctx.profiles, ctx.gaps_cfg, GAP_FINGERPRINT, ISSUE_URL)

    async with db_pool.connection() as conn:
        state = await _state_of(conn, GAP_FINGERPRINT)
        ops = await _github_ops(conn)
        alerts = await _rule_rows(conn, "GAP_admin")

    assert state == "reported"
    assert "close_issue" not in ops
    assert len(alerts) == 2


async def test_an_issue_that_opens_while_the_gap_closes_is_closed_at_once(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """R-11.5, D257: issue_opened waits for a close in flight and acts on the state after its own update."""
    ctx = _context(github_enabled=True)
    async with db_pool.connection() as conn:
        await _gap_with(conn, "PORTAL_MISSING", GAP_FINGERPRINT, state="open", alerted_days_ago=None)
    async with db_pool.connection() as closer, closer.transaction():
        await close_open(closer, GAP_FINGERPRINT, REPO)
        opened = asyncio.create_task(
            issue_opened(db_pool, ctx.profiles, ctx.gaps_cfg, GAP_FINGERPRINT, ISSUE_URL)
        )
        try:
            for _ in range(100):
                await closer.execute("SELECT pg_stat_clear_snapshot()")
                cur = await closer.execute(
                    "SELECT count(*) FROM pg_stat_activity "
                    "WHERE wait_event_type = 'Lock' AND datname = current_database()"
                )
                if (await cur.fetchone()) != (0,):
                    break
                await asyncio.sleep(0.05)
            else:
                raise AssertionError("issue_opened never waited on the closing transaction")
            assert not opened.done()
        except BaseException:
            opened.cancel()
            raise
    await opened

    async with db_pool.connection() as conn:
        cur = await conn.execute(
            "SELECT state, issue_url, last_alert_at FROM gaps WHERE fingerprint = %s", (GAP_FINGERPRINT,)
        )
        row = await cur.fetchone()
        payloads = await _github_payloads(conn)
        alerts = await _rule_rows(conn, "GAP_admin")
    assert row == ("closed", ISSUE_URL, None)
    assert payloads == [(REPO, {"op": "close_issue", "issue_url": ISSUE_URL})]
    assert alerts == []
