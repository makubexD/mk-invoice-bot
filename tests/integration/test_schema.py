"""Integration tests for the schema migrations (specs/03-design.md section 3)."""

import asyncio
import os
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any

import pytest
from alembic import command
from alembic.config import Config
from psycopg import AsyncConnection
from psycopg.errors import CheckViolation, UniqueViolation
from psycopg.types.json import Jsonb
from psycopg_pool import AsyncConnectionPool

pytestmark = pytest.mark.asyncio(loop_scope="session")

REPO_ROOT = Path(__file__).resolve().parents[2]

EXPECTED_TABLES = {
    "capture_drive_files",
    "expenses_foreign_moved",
    "tax_files",
    "tax_mail_files",
    "tax_proposals",
    "tax_refund_proposals",
    "tax_searched",
    "tax_links",
    "tax_months",
    "tax_refunds",
    "catalog_aliases",
    "catalog_branches",
    "catalog_categories",
    "catalog_contacts",
    "catalog_customer_reps",
    "catalog_doubts",
    "catalog_groups",
    "catalog_parties",
    "catalog_party_categories",
    "catalog_prices",
    "catalog_products",
    "catalog_versions",
    "catalog_vendor_mail_listed",
    "bank_statements",
    "bank_closed_months",
    "bank_mail_files",
    "bank_lines",
    "expenses_containers",
    "exports_asked",
    "exports_documents",
    "exports_files",
    "exports_images",
    "exports_issues",
    "exports_mail",
    "exports_operations",
    "exports_remembered",
    "exports_reminders",
    "exports_representatives",
    "exports_series",
    "exports_units",
    "exports_weights",
    "expenses_book_rows",
    "expenses_captured",
    "expenses_captured_dropped",
    "expenses_captured_start",
    "expenses_checks",
    "expenses_documents",
    "expenses_expenses",
    "expenses_mail_looks",
    "expenses_mail_offers",
    "expenses_mail_proofs",
    "expenses_joins",
    "expenses_months",
    "expenses_payments",
    "expenses_tips",
    "receipts_claims",
    "k_audit",
    "k_focus",
    "k_grants",
    "k_held_messages",
    "k_held_template",
    "k_invites",
    "k_line_holds",
    "k_link_codes",
    "k_mail_cursor",
    "k_mail_failures",
    "k_mail_seen",
    "k_mail_sends",
    "k_mail_threads",
    "k_notice_holds",
    "k_notice_sent",
    "k_numbers",
    "results_rates",
    "inbox_mail",
    "inbox_ignored",
    "inbox_invoice_reads",
    "inbox_scan_attempts",
    "whatsapp_user_ids",
    "k_join_requests",
    "k_answered_presses",
    "k_join_approved",
    "k_code_failures",
    "k_people",
    "k_settings",
    "k_texts",
    "api_tokens",
    "batches",
    "channel_windows",
    "event_subscribers",
    "events",
    "fetch_attempts",
    "files",
    "gaps",
    "google_signin",
    "held_files",
    "invoice_gaps",
    "invoices",
    "jobs",
    "kv",
    "llm_usage",
    "mail_jobs",
    "messages",
    "ops_state",
    "learned_links",
    "learned_portals",
    "outbox",
    "payment_proposals",
    "payments",
    "padron",
    "pending_actions",
    "portal_candidates",
    "portal_proposals",
    "portal_captchas",
    "portal_probes",
    "portal_teach_asks",
    "taught_links",
    "upload_rejections",
    "purchases_credit_notes",
    "purchases_events",
    "purchases_fetched",
    "purchases_lines",
    "purchases_merma",
    "purchases_payments",
    "purchases_requests",
    "purchases_versions",
    "reconcile_inventory",
    "reconcile_compare",
    "history_quotes",
    "history_shipments",
    "mailbox_dry_run",
    "mailbox_filing_log",
    "sales_events",
    "sales_lines",
    "sales_mail_requests",
    "sales_quotes",
    "sales_receipts",
    "sales_shares",
    "sales_versions",
    "partner_companies",
    "partner_emails",
    "partner_mail",
    "partner_operation_counters",
    "partner_operations",
}

INSERT_MESSAGE = """
    INSERT INTO messages (channel, external_id, profile_id, kind, received_at, payload_json)
    VALUES (%s, %s, %s, %s, %s, %s)
"""

INSERT_INVOICE = """
    INSERT INTO invoices (profile_id, origin_channel, state)
    VALUES (%s, %s, %s)
    RETURNING id, flow_data_json
"""

INSERT_BATCH = "INSERT INTO batches (flow_id, state) VALUES (%s, %s)"

INSERT_OUTBOX = """
    INSERT INTO outbox (channel, "to", payload_json, state)
    VALUES (%s, %s, %s, %s)
    RETURNING id
"""


def _run_alembic(url: str, revision: str, *, downgrade: bool = False) -> None:
    """Run Alembic against url; call it through asyncio.to_thread like conftest does."""
    config = Config(str(REPO_ROOT / "alembic.ini"))
    previous = os.environ.get("DATABASE_URL")
    os.environ["DATABASE_URL"] = url
    try:
        if downgrade:
            command.downgrade(config, revision)
        else:
            command.upgrade(config, revision)
    finally:
        if previous is None:
            del os.environ["DATABASE_URL"]
        else:
            os.environ["DATABASE_URL"] = previous


async def _tables(pool: AsyncConnectionPool[AsyncConnection[Any]]) -> set[str]:
    """Return the table names in the public schema, excluding alembic_version."""
    async with pool.connection() as conn, conn.cursor() as cur:
        await cur.execute(
            "SELECT tablename FROM pg_tables WHERE schemaname = 'public' AND tablename <> 'alembic_version'"
        )
        rows = await cur.fetchall()
    return {row[0] for row in rows}


async def _version(pool: AsyncConnectionPool[AsyncConnection[Any]]) -> str | None:
    """Return the current Alembic revision, or None when the database is at base."""
    async with pool.connection() as conn, conn.cursor() as cur:
        await cur.execute("SELECT version_num FROM alembic_version")
        row = await cur.fetchone()
    return None if row is None else row[0]


async def _columns(pool: AsyncConnectionPool[AsyncConnection[Any]], table: str) -> set[str]:
    """Return the column names of a public table."""
    async with pool.connection() as conn, conn.cursor() as cur:
        await cur.execute(
            "SELECT column_name FROM information_schema.columns "
            "WHERE table_schema = 'public' AND table_name = %s",
            (table,),
        )
        rows = await cur.fetchall()
    return {row[0] for row in rows}


async def test_schema_has_every_section_3_table(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """R-9.4: every table of specs/03-design.md section 3 exists after upgrade head."""
    assert await _tables(db_pool) == EXPECTED_TABLES


async def test_mailbox_filing_log_holds_one_live_row_per_file(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """R-9.16: a live row blocks a duplicate; an undone one allows a new row, and checks hold."""
    insert = (
        "INSERT INTO mailbox_filing_log "
        "(batch_id, run_id, message_id, kind, name, state) "
        "VALUES (%s, %s, %s, %s, %s, %s)"
    )
    batch = "00000000-0000-0000-0000-000000000082"
    run = "00000000-0000-0000-0000-000000000083"
    async with db_pool.connection() as conn:
        await conn.execute(insert, (batch, run, "msg-1", "file", "a.pdf", "intent"))
        with pytest.raises(UniqueViolation):
            async with conn.transaction():
                await conn.execute(insert, (batch, run, "msg-1", "file", "a.pdf", "done"))
        for kind, state in (("bogus", "done"), ("file", "bogus")):
            with pytest.raises(CheckViolation):
                async with conn.transaction():
                    await conn.execute(insert, (batch, run, "msg-2", kind, "b.pdf", state))
        await conn.execute("UPDATE mailbox_filing_log SET state = 'undone' WHERE message_id = 'msg-1'")
        await conn.execute(insert, (batch, run, "msg-1", "file", "a.pdf", "done"))
        await conn.rollback()


async def test_second_upgrade_head_is_a_noop(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """R-9.4: a second upgrade head leaves the schema and revision unchanged."""
    tables_before = await _tables(db_pool)
    version_before = await _version(db_pool)
    await asyncio.to_thread(_run_alembic, db_pool.conninfo, "head")
    assert await _tables(db_pool) == tables_before
    assert await _version(db_pool) == version_before


async def test_downgrade_then_upgrade_restores_schema(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """R-9.4: downgrading to base drops the schema and upgrade head recreates the same tables."""
    before = await _tables(db_pool)
    try:
        await asyncio.to_thread(_run_alembic, db_pool.conninfo, "base", downgrade=True)
        downgraded = await _tables(db_pool)
    finally:
        # Leave the database at head even if an assertion below fails.
        await asyncio.to_thread(_run_alembic, db_pool.conninfo, "head")
    assert downgraded == set()
    assert await _tables(db_pool) == before == EXPECTED_TABLES


async def test_messages_pk_is_unique_per_channel(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """R-1.8: the same (channel, external_id) is rejected, the same id on two channels is not."""
    received_at = datetime.now(UTC)
    whatsapp = ("whatsapp", "external-1", "owner", "text", received_at, None)
    telegram = ("telegram", "external-1", "owner", "text", received_at, None)

    with pytest.raises(UniqueViolation):
        async with db_pool.connection() as conn:
            await conn.execute(INSERT_MESSAGE, whatsapp)
            await conn.execute(INSERT_MESSAGE, whatsapp)

    async with db_pool.connection() as conn:
        await conn.execute(INSERT_MESSAGE, whatsapp)
        await conn.execute(INSERT_MESSAGE, telegram)
        cur = await conn.execute("SELECT count(*) FROM messages WHERE external_id = %s", ("external-1",))
        row = await cur.fetchone()
    assert row is not None
    assert row[0] == 2


async def test_invoice_flow_data_json_defaults_to_empty_object(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """R-7.2: an invoice inserted without flow_data_json gets an empty JSON object."""
    async with db_pool.connection() as conn:
        cur = await conn.execute(INSERT_INVOICE, ("owner", "whatsapp", "parsed"))
        row = await cur.fetchone()
    assert row is not None
    assert row[1] == {}


async def test_invoice_accepts_console_origin_channel(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """D165: an invoice with origin_channel console inserts."""
    async with db_pool.connection() as conn:
        cur = await conn.execute(INSERT_INVOICE, ("owner", "console", "parsed"))
        row = await cur.fetchone()
        assert row is not None
        # Remove it again so a later downgrade past 0013 can restore the old CHECK.
        await conn.execute("DELETE FROM invoices WHERE id = %s", (row[0],))


async def test_outbox_accepts_console_channel(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """D165: an outbox row with channel console inserts."""
    async with db_pool.connection() as conn:
        cur = await conn.execute(INSERT_OUTBOX, ("console", "owner", Jsonb({}), "pending"))
        row = await cur.fetchone()
        assert row is not None
        # Remove it again so a later downgrade past 0013 can restore the old CHECK.
        await conn.execute("DELETE FROM outbox WHERE id = %s", (row[0],))


async def test_invoice_still_refuses_unknown_origin_channel(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """D165: an invoice with origin_channel sms is still refused."""
    with pytest.raises(CheckViolation):
        async with db_pool.connection() as conn:
            await conn.execute(INSERT_INVOICE, ("owner", "sms", "parsed"))


async def test_batch_accepts_prepared_and_rejects_unknown_states(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """R-7.8: a batch accepts prepared and still rejects a state outside the check."""
    async with db_pool.connection() as conn:
        await conn.execute(INSERT_BATCH, ("file-b", "prepared"))

    with pytest.raises(CheckViolation):
        async with db_pool.connection() as conn:
            await conn.execute(INSERT_BATCH, ("file-b", "bogus"))


async def test_batch_accepts_review_and_rejects_paused(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """D194: a batch accepts review and still rejects a state outside the check."""
    async with db_pool.connection() as conn:
        await conn.execute(INSERT_BATCH, ("file-b", "review"))

    with pytest.raises(CheckViolation):
        async with db_pool.connection() as conn:
            await conn.execute(INSERT_BATCH, ("file-b", "paused"))


async def test_batch_accepts_bounced(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """D207: a batch accepts bounced."""
    async with db_pool.connection() as conn:
        await conn.execute(INSERT_BATCH, ("file-b", "bounced"))


async def test_file_accepts_eml_and_manifest_and_rejects_unknown_kinds(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """R-7.2: a file row accepts eml and manifest and still rejects a kind outside the check."""
    async with db_pool.connection() as conn:
        cur = await conn.execute(INSERT_INVOICE, ("owner", "whatsapp", "parsed"))
        row = await cur.fetchone()
        assert row is not None
        invoice_id = row[0]
        await conn.execute(
            "INSERT INTO files (invoice_id, kind, sha256, size) VALUES (%s, %s, %s, %s)",
            (invoice_id, "eml", "synthetic-sha256", 1),
        )
        await conn.execute(
            "INSERT INTO files (invoice_id, kind, sha256, size) VALUES (%s, %s, %s, %s)",
            (invoice_id, "manifest", "synthetic-sha256", 1),
        )

    with pytest.raises(CheckViolation):
        async with db_pool.connection() as conn:
            await conn.execute(
                "INSERT INTO files (invoice_id, kind, sha256, size) VALUES (%s, %s, %s, %s)",
                (invoice_id, "bogus", "synthetic-sha256", 1),
            )


@pytest.mark.parametrize(
    ("table", "expected_columns"),
    [
        (
            "payments",
            {"id", "flow_id", "profile_id", "paid_on", "amount", "created_at"},
        ),
        (
            "payment_proposals",
            {
                "id",
                "profile_id",
                "flow_id",
                "paid_on",
                "amount",
                "sets_json",
                "state",
                "created_at",
            },
        ),
        (
            "mail_jobs",
            {
                "job_id",
                "invoice_id",
                "created_at",
                "receipt_at",
                "receipt_error",
                "stale_alerted_at",
                "overdue_alerted_at",
            },
        ),
    ],
)
async def test_payment_and_mail_tables_have_their_columns(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
    table: str,
    expected_columns: set[str],
) -> None:
    """R-7.12: the payment and mail job tables have their columns after upgrade head."""
    assert await _columns(db_pool, table) == expected_columns


async def test_invoices_gains_payment_id(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """R-7.12: invoices has the payment_id column after upgrade head."""
    assert "payment_id" in await _columns(db_pool, "invoices")


async def test_payment_with_zero_amount_is_rejected(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """R-7.12: a payment with amount 0 is refused and nothing is stored."""
    # Other tests on this session database may store payments first, so compare counts.
    async with db_pool.connection() as conn:
        cur = await conn.execute("SELECT count(*) FROM payments")
        before = await cur.fetchone()
    assert before is not None
    with pytest.raises(CheckViolation):
        async with db_pool.connection() as conn:
            await conn.execute(
                "INSERT INTO payments (flow_id, profile_id, paid_on, amount) VALUES (%s, %s, %s, %s)",
                ("file-b", "owner", date(2026, 11, 15), 0),
            )
    async with db_pool.connection() as conn:
        cur = await conn.execute("SELECT count(*) FROM payments")
        row = await cur.fetchone()
    assert row is not None
    assert row[0] == before[0]


async def test_job_without_created_at_gets_now(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """R-9.12: a job inserted without created_at gets the database clock's now()."""
    async with db_pool.connection() as conn:
        cur = await conn.execute(INSERT_INVOICE, ("owner", "whatsapp", "RECEIVED"))
        invoice = await cur.fetchone()
        assert invoice is not None
        cur = await conn.execute(
            "INSERT INTO jobs (invoice_id, step) VALUES (%s, %s) RETURNING created_at, now()",
            (invoice[0], "extract"),
        )
        row = await cur.fetchone()
    assert row is not None
    assert row[0] == row[1]


async def test_gaps_gains_raised_at(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """R-11.2: gaps has the raised_at column after upgrade head (D115)."""
    assert "raised_at" in await _columns(db_pool, "gaps")


async def test_taught_link_gains_version(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """D137: a taught link inserted at revision 0010 has version 1 after upgrading to 0011."""
    ruc_emisor = 20000000911
    try:
        await asyncio.to_thread(_run_alembic, db_pool.conninfo, "0010", downgrade=True)
        async with db_pool.connection() as conn:
            await conn.execute(
                "INSERT INTO taught_links (ruc_emisor, url, profile_id, state) VALUES (%s, %s, %s, %s)",
                (ruc_emisor, "https://example.test/facturas", "owner", "approved"),
            )
        await asyncio.to_thread(_run_alembic, db_pool.conninfo, "0011")
        async with db_pool.connection() as conn:
            cur = await conn.execute("SELECT version FROM taught_links WHERE ruc_emisor = %s", (ruc_emisor,))
            row = await cur.fetchone()
    finally:
        # Leave the database at head even if an assertion below fails.
        await asyncio.to_thread(_run_alembic, db_pool.conninfo, "head")
    assert row is not None
    assert row[0] == 1


async def test_padron_has_the_address_columns(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """R-S16: padron has the eleven address columns after upgrade head."""
    expected = {
        "ubigeo",
        "tipo_via",
        "nombre_via",
        "codigo_zona",
        "tipo_zona",
        "numero",
        "interior",
        "lote",
        "departamento",
        "manzana",
        "kilometro",
    }
    assert expected <= await _columns(db_pool, "padron")


@pytest.mark.parametrize(
    ("table", "column"),
    [
        ("expenses_expenses", "folder_suffixed"),
        ("expenses_payments", "direction"),
        ("expenses_book_rows", "kind"),
        ("expenses_book_rows", "ref"),
        ("k_held_messages", "outbox_id"),
        ("k_mail_sends", "next_try_at"),
        ("k_mail_sends", "thread_id"),
        ("k_mail_sends", "mail"),
    ],
)
async def test_the_quotations_seams_add_their_columns(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], table: str, column: str
) -> None:
    """R-Q8, R-Q9, R-Q16, E-D213: the columns of the quotations seams exist after upgrade head."""
    assert column in await _columns(db_pool, table)


INSERT_BOT_ROW = """
    INSERT INTO expenses_book_rows (origin, idem_key, sheet_code, date_text, concept, state, kind)
    VALUES ('bot', %s, 'DEMO', '07/12', 'invented', 'pending', %s)
"""


async def test_a_bot_book_row_without_a_payment_must_be_income(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """R-Q16: an income row has no payment; an expense row of the bot still needs one."""
    async with db_pool.connection() as conn:
        await conn.execute(INSERT_BOT_ROW, ("income-1", "income"))
        with pytest.raises(CheckViolation):
            await conn.execute(INSERT_BOT_ROW, ("expense-1", "expense"))
        await conn.rollback()


async def test_an_outbox_row_is_held_once(db_pool: AsyncConnectionPool[AsyncConnection[Any]]) -> None:
    """R-Q8, E-D213: a retried outbox row cannot be held a second time."""
    held = (
        "INSERT INTO k_held_messages (outbox_id, profile_id, body, rule_id) "
        "VALUES (1, 'tester', 'invented', 'K-012')"
    )
    async with db_pool.connection() as conn:
        await conn.execute(held)
        with pytest.raises(UniqueViolation):
            await conn.execute(held)
        await conn.rollback()


async def test_a_record_has_one_live_send(db_pool: AsyncConnectionPool[AsyncConnection[Any]]) -> None:
    """R-Q9, E-D213: a second ``sending`` row for one record is refused; a finished one is not live."""
    send = (
        "INSERT INTO k_mail_sends (rfc_message_id, module, record, sent_by, state) "
        "VALUES (%s, 'demo', '1', 'tester', %s)"
    )
    async with db_pool.connection() as conn:
        await conn.execute(send, ("a@example.invalid", "failed"))
        await conn.execute(send, ("b@example.invalid", "sending"))
        with pytest.raises(UniqueViolation):
            await conn.execute(send, ("c@example.invalid", "sending"))
        await conn.rollback()


async def test_sales_tables_have_their_added_columns(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """R-Q31, R-Q37, E-D267: the columns §4 gains for E5b exist."""
    assert {"file_digest", "send_started_at"} <= await _columns(db_pool, "sales_versions")
    assert {"accepted_at", "lapsed_at"} <= await _columns(db_pool, "sales_quotes")
    assert "attachments" in await _columns(db_pool, "sales_events")
    assert "asked_to" in await _columns(db_pool, "sales_mail_requests")


async def test_sales_refuses_a_second_number_version_or_share(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """R-Q22, R-Q36, R-Q42: one quote per number, one version per number, one share per receipt."""
    quote = (
        "INSERT INTO sales_quotes (number, customer_id, currency, created_by) "
        "VALUES (%s, 1, 'USD', 'tester') RETURNING id"
    )
    version = (
        "INSERT INTO sales_versions (quote_id, version, language, terms, validity_days) "
        "VALUES (%s, 1, 'es', 'invented', 2)"
    )
    receipt = (
        "INSERT INTO sales_receipts (customer_id, arrived_on, account_code, currency, amount, "
        "account_amount, created_by) VALUES (1, '2027-01-14', 'CASH', 'USD', 1, 1, 'tester') "
        "RETURNING id"
    )
    share = "INSERT INTO sales_shares (receipt_id, quote_id, amount) VALUES (%s, %s, 1)"
    async with db_pool.connection() as conn:
        quote_id = (await (await conn.execute(quote, ("COT-2027-007",))).fetchone())[0]
        receipt_id = (await (await conn.execute(receipt)).fetchone())[0]
        await conn.execute(version, (quote_id,))
        await conn.execute(share, (receipt_id, quote_id))
        for statement, args in (
            (quote, ("COT-2027-007",)),
            (version, (quote_id,)),
            (share, (receipt_id, quote_id)),
        ):
            with pytest.raises(UniqueViolation):
                async with conn.transaction():
                    await conn.execute(statement, args)
        await conn.rollback()


async def test_purchases_tables_have_their_added_columns(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """R-Q64, R-Q73, E-D281: the columns §4 gains for E5c exist."""
    assert {"currency", "send_started_at", "bounced_at", "sent_at"} <= await _columns(
        db_pool, "purchases_requests"
    )
    assert {"source_message_id", "source_attachment", "expense_filed_at"} <= await _columns(
        db_pool, "purchases_versions"
    )
    assert "attachments" in await _columns(db_pool, "purchases_events")


async def test_purchases_refuses_a_second_version_or_an_unknown_value(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """R-Q58, R-Q59: one version per number, and only the states, directions and replacements of §4."""
    request = (
        "INSERT INTO purchases_requests (number, supplier_id, currency, state, created_by) "
        "VALUES ('COT-2027-007', 1, 'PEN', %s, 'tester') RETURNING id"
    )
    version = (
        "INSERT INTO purchases_versions (request_id, version, created_by) "
        "VALUES (%s, 0, 'tester') RETURNING id"
    )
    line = (
        "INSERT INTO purchases_lines (version_id, asked_product_id, product_id, quantity, replacement) "
        "VALUES (%s, 1, 1, 1, %s)"
    )
    payment = (
        "INSERT INTO purchases_payments (request_id, direction, amount, currency, paid_on, account_code, "
        "account_amount, created_by) VALUES (%s, %s, 1, 'PEN', '2027-01-14', 'CASH', 1, 'tester')"
    )
    async with db_pool.connection() as conn:
        request_id = (await (await conn.execute(request, ("draft",))).fetchone())[0]
        version_id = (await (await conn.execute(version, (request_id,))).fetchone())[0]
        with pytest.raises(UniqueViolation):
            async with conn.transaction():
                await conn.execute(version, (request_id,))
        for statement, args in (
            (request, ("paid",)),
            (line, (version_id, "maybe")),
            (payment, (request_id, "sideways")),
        ):
            with pytest.raises(CheckViolation):
                async with conn.transaction():
                    await conn.execute(statement, args)
        await conn.rollback()


async def test_exports_upgrade_from_the_previous_head(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """R-E1, R-E3: from 0038 the upgrade adds the E6a tables and sales' columns."""
    try:
        await asyncio.to_thread(_run_alembic, db_pool.conninfo, "0038", downgrade=True)
        assert not {table for table in await _tables(db_pool) if table.startswith("exports_")}
        assert "held_at" not in await _columns(db_pool, "sales_quotes")
    finally:
        await asyncio.to_thread(_run_alembic, db_pool.conninfo, "head")
    assert await _tables(db_pool) == EXPECTED_TABLES
    assert {"held_at", "agreed_version", "versions_closed_at"} <= await _columns(db_pool, "sales_quotes")
    assert {"frozen_at", "discarded_at"} <= await _columns(db_pool, "sales_versions")


async def test_a_quotation_has_one_operation_not_cancelled(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """R-E3: a second not-cancelled operation is refused; a cancelled one allows another."""
    operation = (
        "INSERT INTO exports_operations (quote_id, number, customer_id, state, confirmed_by) "
        "VALUES (1, 'COT-2027-007', 1, %s, 'tester')"
    )
    async with db_pool.connection() as conn:
        await conn.execute(operation, ("open",))
        for state in ("open", "closed"):
            with pytest.raises(UniqueViolation):
                async with conn.transaction():
                    await conn.execute(operation, (state,))
        await conn.execute("UPDATE exports_operations SET state = 'cancelled' WHERE quote_id = 1")
        await conn.execute(operation, ("open",))
        await conn.rollback()


async def test_unknown_lines_downgrade_keeps_answered_differences_gone(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """R-G45, R-9.4: downgrading 0072 unlinks movement lines, keeping an answered difference gone."""
    account = "BA-DOWN"
    async with db_pool.connection() as conn:
        cur = await conn.execute(
            "INSERT INTO expenses_book_rows (origin, idem_key, sheet_code, date_text, concept, state, kind) "
            "VALUES ('owner', 'down-0072', 'BA', '14/11', 'Prestamo', 'pending', 'movement') RETURNING id"
        )
        row = await cur.fetchone()
        assert row is not None
        row_id = int(row[0])
        for nn, asked_row_id in ((1, None), (2, row_id)):
            await conn.execute(
                "INSERT INTO bank_lines (account_code, year, month, nn, day, description, direction, "
                "amount, answer, asked_row_id, book_row_id, asked_at, counterpart) "
                "VALUES (%s, 2026, 11, %s, '2026-11-14', 'TRANSFERENCIA', 'out', 100, 'other', %s, %s, "
                "now(), 'X')",
                (account, nn, asked_row_id, row_id),
            )
    try:
        await asyncio.to_thread(_run_alembic, db_pool.conninfo, "0071", downgrade=True)
        async with db_pool.connection() as conn:
            cur = await conn.execute(
                "SELECT nn, answer, book_row_id, asked_row_id FROM bank_lines "
                "WHERE account_code = %s ORDER BY nn",
                (account,),
            )
            answers = await cur.fetchall()
            cur = await conn.execute("SELECT count(*) FROM expenses_book_rows WHERE id = %s", (row_id,))
            found = await cur.fetchone()
            assert found is not None
            rows_left = found[0]
    finally:
        await asyncio.to_thread(_run_alembic, db_pool.conninfo, "head")
        async with db_pool.connection() as conn:
            await conn.execute("DELETE FROM bank_lines WHERE account_code = %s", (account,))
            await conn.execute("DELETE FROM expenses_book_rows WHERE id = %s", (row_id,))
            await conn.commit()
    assert answers == [(1, None, None, None), (2, "gone", None, row_id)]
    assert rows_left == 0


async def test_contenedor_is_accepted_as_an_area(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """R-E5, E-D404: ``contenedor`` can be granted and invited, like ``recibos``."""
    async with db_pool.connection() as conn:
        await conn.execute(
            "INSERT INTO k_grants (profile_id, area, granted_by) VALUES ('rep', 'contenedor', 'tester')"
        )
        await conn.execute(
            "INSERT INTO k_invites (code_hash, display_name, areas, created_by, expires_at) "
            "VALUES ('hash', 'Rep', '{contenedor}', 'tester', now())"
        )
        await conn.rollback()
