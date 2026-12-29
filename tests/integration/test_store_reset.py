"""Integration tests for wiping the invoice data (D229)."""

import asyncio
from typing import Any

import pytest
from psycopg import AsyncConnection, sql
from psycopg.types.json import Jsonb
from psycopg_pool import AsyncConnectionPool

from invoicebot.store import reset as store_reset
from invoicebot.store.forget import DETACHED_TABLES, NULLED_TABLES, PURGED_TABLES
from invoicebot.store.reset import ResetBusy, count, wipe

pytestmark = pytest.mark.asyncio(loop_scope="session")

WIPED_TABLES = (*PURGED_TABLES, "invoices", "payment_proposals", "payments", "batches")
#: The wiped tables that keep their rows with no invoice.
ONLY_WITH_INVOICE = ("outbox", "events", "messages")
#: A lock timeout short enough to keep the busy-lock test fast.
TEST_LOCK_TIMEOUT = "200ms"
#: How long the busy-lock test lets wipe take before failing.
BUSY_DEADLINE_S = 3.0
#: Clears committed leases (other tests commit jobs) inside the test's rolled-back transaction.
RELEASE_LEASES = "UPDATE jobs SET lease_until = NULL"
FOLDER_A = "Facturas/2026-11/F001-1"
FOLDER_B = "Facturas/2026-11/F001-2"


async def _scalar(conn: AsyncConnection[Any], query: str | sql.Composable) -> int:
    """Run a single-value query and return it as an int."""
    cur = await conn.execute(query)
    row = await cur.fetchone()
    assert row is not None
    return int(row[0])


async def _rows(conn: AsyncConnection[Any], table: str, where: str = "true") -> int:
    """Count the rows of a table matching ``where`` (both test constants)."""
    query = sql.SQL("SELECT count(*) FROM {} WHERE ").format(sql.Identifier(table)) + sql.SQL(where)
    return await _scalar(conn, query)


async def _insert_invoice(
    conn: AsyncConnection[Any],
    serie_numero: str,
    folder: str,
    *,
    batch_id: int | None,
    payment_id: int | None,
    imported: bool = False,
) -> int:
    """Insert a synthetic DONE invoice (an imported claim when asked) and return its id."""
    flow_data: dict[str, object] = {"folder_path": folder}
    if imported:
        flow_data["imported"] = True
    cur = await conn.execute(
        """
        INSERT INTO invoices (profile_id, origin_channel, state, flow_id, serie, numero, batch_id,
                              payment_id, flow_data_json)
        VALUES ('profile-reset', 'whatsapp', 'DONE', 'flow-x', 'F001', %s, %s, %s, %s)
        RETURNING id
        """,
        (serie_numero, batch_id, payment_id, Jsonb(flow_data)),
    )
    row = await cur.fetchone()
    assert row is not None
    return int(row[0])


async def _insert_children(conn: AsyncConnection[Any], invoice_id: int, tag: str) -> None:
    """Insert one row for the invoice in every referencing table (``tag`` keeps unique keys apart)."""
    await conn.execute(
        "INSERT INTO llm_usage (invoice_id, provider, model, tokens_in, tokens_out, cost_usd) "
        "VALUES (%s, 'p', 'm', 10, 5, 0.25)",
        (invoice_id,),
    )
    await conn.execute(
        "INSERT INTO files (invoice_id, kind, local_path, sha256, size) "
        "VALUES (%s, 'photo', 'tmp/a.jpg', 'ab', 1)",
        (invoice_id,),
    )
    await conn.execute("INSERT INTO jobs (invoice_id, step) VALUES (%s, 'extract')", (invoice_id,))
    await conn.execute(
        "INSERT INTO fetch_attempts (invoice_id, fetcher, ok, ms) VALUES (%s, 'f', true, 1)", (invoice_id,)
    )
    await conn.execute(
        "INSERT INTO gaps (fingerprint, kind, subject, state) VALUES ('g-reset', 'k', 's', 'open') "
        "ON CONFLICT DO NOTHING"
    )
    await conn.execute(
        "INSERT INTO invoice_gaps (invoice_id, fingerprint) VALUES (%s, 'g-reset')", (invoice_id,)
    )
    await conn.execute(
        "INSERT INTO upload_rejections (invoice_id, media_ref, rule_id) VALUES (%s, 'm', 'BR-S01')",
        (invoice_id,),
    )
    await conn.execute(
        "INSERT INTO pending_actions (kind, invoice_id, requested_by, state) "
        "VALUES ('cancel', %s, 'u', 'pending')",
        (invoice_id,),
    )
    await conn.execute(
        "INSERT INTO events (type, version, invoice_id, payload_json) VALUES ('invoice.created', 1, %s, %s)",
        (invoice_id, Jsonb({})),
    )
    await conn.execute(
        "INSERT INTO messages (channel, external_id, profile_id, kind, invoice_id) "
        "VALUES ('whatsapp', %s, 'profile-reset', 'text', %s)",
        (f"ext-reset-{tag}", invoice_id),
    )
    await conn.execute(
        'INSERT INTO outbox (channel, "to", payload_json, state, invoice_id) '
        "VALUES ('whatsapp', '51900000000', %s, 'pending', %s)",
        (Jsonb({}), invoice_id),
    )
    await conn.execute(
        "INSERT INTO mail_jobs (job_id, invoice_id) VALUES (%s, %s)", (f"job-reset-{tag}", invoice_id)
    )
    await conn.execute(
        "INSERT INTO portal_candidates (invoice_id, url) VALUES (%s, 'https://example.invalid/x')",
        (invoice_id,),
    )
    await conn.execute(
        "INSERT INTO capture_drive_files "
        "(invoice_id, kind, position, account, file_id, name, sha256, folder_id) "
        "VALUES (%s, 'pdf', 0, 'invoices_a', 'f1', 'n', 'abc', 'dir')",
        (invoice_id,),
    )
    await conn.execute(
        "INSERT INTO portal_captchas (invoice_id, portal_key, form_json, image_path, expires_at) "
        "VALUES (%s, 'synthetic_portal', %s, 'captcha.png', now())",
        (invoice_id, Jsonb({})),
    )


async def _seed(conn: AsyncConnection[Any]) -> tuple[int, int]:
    """Seed two invoices (one batched, one paid) with children, plus the rows that must survive."""
    batch = await _scalar(conn, "INSERT INTO batches (flow_id, state) VALUES ('flow-x', 'open') RETURNING id")
    payment = await _scalar(
        conn,
        "INSERT INTO payments (flow_id, profile_id, paid_on, amount) "
        "VALUES ('flow-x', 'profile-reset', current_date, 10) RETURNING id",
    )
    await conn.execute(
        "INSERT INTO payment_proposals (profile_id, flow_id, paid_on, amount, sets_json) "
        "VALUES ('profile-reset', 'flow-x', current_date, 10, %s)",
        (Jsonb([]),),
    )
    first = await _insert_invoice(conn, "1", FOLDER_A, batch_id=batch, payment_id=None)
    second = await _insert_invoice(conn, "2", FOLDER_B, batch_id=None, payment_id=payment)
    await _insert_children(conn, first, "a")
    await _insert_children(conn, second, "b")
    return first, second


async def _seed_survivors(conn: AsyncConnection[Any], invoice_id: int) -> None:
    """Insert the definition, learned and invoice-less rows a reset keeps."""
    await conn.execute(
        "INSERT INTO taught_links (ruc_emisor, url, profile_id, state) "
        "VALUES (20000000001, 'https://example.invalid/t', 'profile-reset', 'approved') "
        "ON CONFLICT DO NOTHING"
    )
    await conn.execute(
        "INSERT INTO learned_portals (ruc_emisor, link_version, entry, state) "
        "VALUES (20000000002, 1, %s, 'worked') ON CONFLICT DO NOTHING",
        (Jsonb({}),),
    )
    await conn.execute(
        "INSERT INTO padron (ruc, razon_social, estado, condicion) "
        "VALUES (20000000003, 'Synthetic SAC', 'ACTIVO', 'HABIDO') ON CONFLICT DO NOTHING"
    )
    await conn.execute(
        "INSERT INTO events (type, version, payload_json) VALUES ('system.note', 1, %s)", (Jsonb({}),)
    )
    await conn.execute(
        'INSERT INTO outbox (channel, "to", payload_json, state) '
        "VALUES ('whatsapp', '51900000000', %s, 'pending')",
        (Jsonb({}),),
    )
    await conn.execute(
        "INSERT INTO portal_probes (ruc_emisor, link_version, invoice_id, state) "
        "VALUES (20000000004, 1, %s, 'queued') "
        "ON CONFLICT DO NOTHING",
        (invoice_id,),
    )


async def test_wipe_empties_every_wiped_table(db_pool: AsyncConnectionPool[AsyncConnection[Any]]) -> None:
    """D229: after wipe every invoice-owned table is empty and count reports 0 invoices."""
    async with db_pool.connection() as conn:
        try:
            await conn.execute(RELEASE_LEASES)
            await _seed(conn)
            await wipe(conn)
            for table in WIPED_TABLES:
                where = "invoice_id IS NOT NULL" if table in ONLY_WITH_INVOICE else "true"
                assert await _rows(conn, table, where) == 0, table
            assert (await count(conn)).invoices == 0
        finally:
            await conn.rollback()


async def test_wipe_keeps_definitions_and_learned_data(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """D229: taught links, learned portals, padron, gaps and invoice-less outbox/events survive."""
    async with db_pool.connection() as conn:
        try:
            await conn.execute(RELEASE_LEASES)
            first, _ = await _seed(conn)
            await _seed_survivors(conn, first)
            await wipe(conn)
            assert await _rows(conn, "taught_links", "ruc_emisor = 20000000001") == 1
            assert await _rows(conn, "learned_portals", "ruc_emisor = 20000000002") == 1
            assert await _rows(conn, "padron", "ruc = 20000000003") == 1
            assert await _rows(conn, "gaps", "fingerprint = 'g-reset'") == 1
            assert await _rows(conn, "outbox", "invoice_id IS NULL AND \"to\" = '51900000000'") == 1
            assert await _rows(conn, "events", "type = 'system.note'") == 1
            assert await _rows(conn, "portal_probes", "ruc_emisor = 20000000004 AND invoice_id IS NULL") == 1
        finally:
            await conn.rollback()


async def test_wipe_returns_counts_and_sorted_distinct_folders(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """D229: wipe returns the invoice count and the folder paths, sorted, without duplicates."""
    async with db_pool.connection() as conn:
        try:
            # Other tests commit invoices to the shared database; clear them in this rolled-back transaction.
            await conn.execute(RELEASE_LEASES)
            await wipe(conn)
            first, _ = await _seed(conn)
            await _insert_invoice(conn, "3", FOLDER_A, batch_id=None, payment_id=None)
            before = await count(conn)
            assert before.invoices == 3
            result = await wipe(conn)
            assert result == before
            assert result.folders == (FOLDER_A, FOLDER_B)
            assert first > 0
        finally:
            await conn.rollback()


async def test_wipe_with_a_leased_job_raises_busy_and_deletes_nothing(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """D229: a job whose lease has not expired refuses the wipe and leaves every row."""
    async with db_pool.connection() as conn:
        try:
            await conn.execute(RELEASE_LEASES)
            first, _ = await _seed(conn)
            await conn.execute(
                "UPDATE jobs SET lease_until = now() + interval '1 hour' WHERE invoice_id = %s", (first,)
            )
            with pytest.raises(ResetBusy):
                await wipe(conn)
            for table in WIPED_TABLES:
                assert await _rows(conn, table) > 0, table
        finally:
            await conn.rollback()


async def test_every_invoice_id_table_is_wiped_or_detached(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """D229: a table with an invoice_id column is wiped or detached by wipe (drift guard)."""
    async with db_pool.connection() as conn:
        cur = await conn.execute(
            "SELECT table_name FROM information_schema.columns "
            "WHERE table_schema = 'public' AND column_name = 'invoice_id'"
        )
        tables = {row[0] for row in await cur.fetchall()}
    assert tables <= {*PURGED_TABLES, *NULLED_TABLES, *DETACHED_TABLES}


async def test_wipe_keeps_a_message_with_no_invoice(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """D229: a messages row with no invoice (a command's dedup row) survives; an invoice's row goes."""
    async with db_pool.connection() as conn:
        try:
            await conn.execute(RELEASE_LEASES)
            await _seed(conn)
            await conn.execute(
                "INSERT INTO messages (channel, external_id, profile_id, kind) "
                "VALUES ('whatsapp', 'ext-reset-command', 'profile-reset', 'text')"
            )
            await wipe(conn)
            assert await _rows(conn, "messages", "external_id = 'ext-reset-command'") == 1
            assert await _rows(conn, "messages", "external_id IN ('ext-reset-a', 'ext-reset-b')") == 0
        finally:
            await conn.rollback()


async def test_wipe_deletes_an_imported_claim_but_never_lists_its_folder(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """D229: an imported claim's row goes, but its pre-bot folder is in neither count nor wipe's result."""
    async with db_pool.connection() as conn:
        try:
            await conn.execute(RELEASE_LEASES)
            await wipe(conn)
            await _insert_invoice(conn, "1", FOLDER_A, batch_id=None, payment_id=None)
            await _insert_invoice(conn, "2", FOLDER_B, batch_id=None, payment_id=None, imported=True)
            assert (await count(conn)).folders == (FOLDER_A,)
            result = await wipe(conn)
            assert result.invoices == 2
            assert result.folders == (FOLDER_A,)
            assert await _rows(conn, "invoices") == 0
        finally:
            await conn.rollback()


async def test_wipe_while_another_transaction_writes_raises_busy_and_deletes_nothing(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], monkeypatch: pytest.MonkeyPatch
) -> None:
    """D229: an open transaction holding outbox makes wipe raise ResetBusy within the lock timeout."""
    monkeypatch.setattr(store_reset, "LOCK_TIMEOUT", TEST_LOCK_TIMEOUT)
    async with db_pool.connection() as holder, db_pool.connection() as conn:
        try:
            await holder.execute(
                'INSERT INTO outbox (channel, "to", payload_json, state) '
                "VALUES ('whatsapp', '51900000000', %s, 'pending')",
                (Jsonb({}),),
            )
            await conn.execute(RELEASE_LEASES)
            await _seed(conn)
            with pytest.raises(ResetBusy):
                async with asyncio.timeout(BUSY_DEADLINE_S), conn.transaction():
                    await wipe(conn)
            for table in WIPED_TABLES:
                assert await _rows(conn, table) > 0, table
        finally:
            await conn.rollback()
            await holder.rollback()


async def test_every_foreign_key_into_a_wiped_table_comes_from_a_wiped_table(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """D229: every foreign key into a wiped table starts in a wiped table, or is portal_probes.invoice_id."""
    async with db_pool.connection() as conn:
        cur = await conn.execute(
            """
            SELECT src.relname, dst.relname, a.attname
            FROM pg_constraint AS c
            JOIN pg_class AS src ON src.oid = c.conrelid
            JOIN pg_class AS dst ON dst.oid = c.confrelid
            JOIN pg_attribute AS a ON a.attrelid = c.conrelid AND a.attnum = ANY (c.conkey)
            WHERE c.contype = 'f' AND c.connamespace = 'public'::regnamespace
            """
        )
        keys = await cur.fetchall()
    into_wiped = {(src, column) for src, dst, column in keys if dst in WIPED_TABLES}
    assert into_wiped
    assert {key for key in into_wiped if key[0] not in WIPED_TABLES} <= {("portal_probes", "invoice_id")}
