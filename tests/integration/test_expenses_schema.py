"""Integration tests for the expenses schema.

Migration 0028 (expenses tables, the gastos area, the vendor party kind), 0090 (captured receipts, tips),
0091 (a captured receipt's cash mark and refused expenses), 0092 (its offered lines, a line by hand) and
0093 (the state of a receipt that is no expense, the vendors remembered as such).
"""

import asyncio
from collections.abc import AsyncIterator
from datetime import date
from decimal import Decimal
from typing import Any

import pytest
import pytest_asyncio
from psycopg import AsyncConnection, errors
from psycopg_pool import AsyncConnectionPool

from integration.catalog_db import EXPENSES_GROUP, SEEDED_EXPENSE_CATEGORIES, clear_catalog
from integration.expenses_db import add_party, category_id, clear_expenses
from integration.test_invoices_store import _run_alembic

pytestmark = pytest.mark.asyncio(loop_scope="session")

Pool = AsyncConnectionPool[AsyncConnection[Any]]

PROFILE = "gastos-test"
INSERT_EXPENSE = (
    "INSERT INTO expenses_expenses "
    "(number, year, month, nn, party_id, category_id, folder_name, created_by, created_at) "
    "VALUES (%s, %s, %s, %s, %s, %s, 'folder', 'owner', now()) RETURNING id"
)
INSERT_PAYMENT = (
    "INSERT INTO expenses_payments "
    "(expense_id, account_code, paid_on, amount, currency, created_by, created_at) "
    "VALUES (%s, 'BCP', '2026-11-14', %s, %s, 'owner', now()) RETURNING id"
)
INSERT_BOOK_ROW = (
    "INSERT INTO expenses_book_rows "
    "(origin, idem_key, sheet_code, date_text, concept, state, payment_id, sheet_row) "
    "VALUES (%s, %s, 'BCP', '14/11', 'Gasolina', 'pending', %s, %s)"
)
INSERT_STATEMENT = (
    "INSERT INTO bank_statements (account_code, year, month, file_id, file_name, filed_by, filed_at) "
    "VALUES ('BCP', 2026, 11, 'f1', 'nov.pdf', 'owner', now())"
)
INSERT_TIP = "INSERT INTO expenses_tips (expense_id, tip) VALUES (%s, %s)"
INSERT_START = "INSERT INTO expenses_captured_start DEFAULT VALUES"
INSERT_DROPPED = "INSERT INTO expenses_captured_dropped (ruc, issuer_name, person) VALUES (%s, %s, %s)"
DROPPED_VENDOR = ("20000000001", "Restaurante Ejemplo SAC", "owner")
CAPTURED_STATES = ("waiting", "asked", "ready", "opened", "done", "known")
CAPTURED_REQUIRED: dict[str, Any] = {
    "capture_id": 1,
    "state": "waiting",
    "sender": "sender-1",
    "ruc": "20000000001",
    "issuer_name": "Restaurante Ejemplo SAC",
    "kind": "factura",
    "doc": "FF02-2830",
    "total": Decimal("112.80"),
    "issued_on": date(2026, 10, 29),
}
BANK_LINE: dict[str, Any] = {"account_code": "BCP", "year": 2026, "month": 10, "nn": 4}


@pytest_asyncio.fixture(autouse=True, loop_scope="session")
async def empty_expenses(db_pool: Pool) -> AsyncIterator[None]:
    """Start each test from empty expenses and catalog tables, with no test grants or invites."""
    async with db_pool.connection() as conn:
        await clear_expenses(conn)
        await clear_catalog(conn)
        await conn.execute("DELETE FROM k_grants WHERE profile_id = %s", (PROFILE,))
        await conn.execute("DELETE FROM k_invites WHERE created_by = %s", (PROFILE,))
    yield


async def _scalar(conn: AsyncConnection[Any], query: str, params: tuple[Any, ...] = ()) -> Any:
    cur = await conn.execute(query, params)
    row = await cur.fetchone()
    assert row is not None
    return row[0]


async def _party_and_category(conn: AsyncConnection[Any]) -> tuple[int, int]:
    return await add_party(conn, "Grifo"), await category_id(conn, "Combustible")


async def _expense(
    conn: AsyncConnection[Any], refs: tuple[int, int], number: str = "G-2026-11-14", nn: int = 14
) -> int:
    return int(await _scalar(conn, INSERT_EXPENSE, (number, 2026, 11, nn, *refs)))


async def _captured(conn: AsyncConnection[Any], **changes: Any) -> None:
    """Insert a captured receipt with only the required columns, plus ``changes``."""
    row = CAPTURED_REQUIRED | changes
    names = ", ".join(row)
    marks = ", ".join(["%s"] * len(row))
    await conn.execute(
        f"INSERT INTO expenses_captured ({names}) VALUES ({marks})",  # noqa: S608  fixed names above
        tuple(row.values()),
    )


async def test_vendor_party_without_ruc_inserts_and_other_kind_is_refused(db_pool: Pool) -> None:
    """R-G5: a vendor needs no RUC; an unknown party kind violates the CHECK."""
    async with db_pool.connection() as conn:
        await conn.execute("INSERT INTO catalog_parties (kind, short_name) VALUES ('vendor', 'Grifo')")
    with pytest.raises(errors.CheckViolation):
        async with db_pool.connection() as conn:
            await conn.execute("INSERT INTO catalog_parties (kind, short_name) VALUES ('other', 'Grifo')")


async def test_grants_accept_gastos_and_catalogo_but_not_finanzas(db_pool: Pool) -> None:
    """R-G1: a grant may name gastos or catalogo; any other area violates the CHECK."""
    insert = (
        "INSERT INTO k_grants (profile_id, area, granted_by) VALUES (%s, %s, 'owner') ON CONFLICT DO NOTHING"
    )
    async with db_pool.connection() as conn:
        await conn.execute(insert, (PROFILE, "gastos"))
        await conn.execute(insert, (PROFILE, "catalogo"))
    with pytest.raises(errors.CheckViolation):
        async with db_pool.connection() as conn:
            await conn.execute(insert, (PROFILE, "finanzas"))


async def test_invites_accept_gastos_but_not_admin(db_pool: Pool) -> None:
    """R-G1: an invite may offer gastos; admin still violates the CHECK."""
    insert = (
        "INSERT INTO k_invites (code_hash, display_name, areas, created_by, expires_at) "
        "VALUES (%s, 'Ana', %s, %s, now() + interval '1 day')"
    )
    async with db_pool.connection() as conn:
        await conn.execute(insert, ("hash-gastos", ["gastos"], PROFILE))
    with pytest.raises(errors.CheckViolation):
        async with db_pool.connection() as conn:
            await conn.execute(insert, ("hash-admin", ["admin"], PROFILE))


async def test_expense_number_is_unique_and_so_is_year_month_nn(db_pool: Pool) -> None:
    """R-G8: a number and a (year, month, nn) each belong to one expense."""
    async with db_pool.connection() as conn:
        refs = await _party_and_category(conn)
        await _expense(conn, refs)
    with pytest.raises(errors.UniqueViolation):
        async with db_pool.connection() as conn:
            await _expense(conn, refs)
    with pytest.raises(errors.UniqueViolation):
        async with db_pool.connection() as conn:
            await _expense(conn, refs, number="G-2026-11-99")


async def test_expense_number_without_two_digit_nn_is_refused(db_pool: Pool) -> None:
    """R-G8: the number must end in at least two digits."""
    async with db_pool.connection() as conn:
        refs = await _party_and_category(conn)
    with pytest.raises(errors.CheckViolation):
        async with db_pool.connection() as conn:
            await _expense(conn, refs, number="G-2026-11-4", nn=4)


@pytest.mark.parametrize("missing", ["created_by", "year"])
async def test_expense_without_required_column_is_refused(db_pool: Pool, missing: str) -> None:
    """R-G8: an expense needs its creator and its year."""
    async with db_pool.connection() as conn:
        refs = await _party_and_category(conn)
    columns = {
        "number": "G-2026-11-14",
        "year": 2026,
        "month": 11,
        "nn": 14,
        "party_id": refs[0],
        "category_id": refs[1],
        "folder_name": "folder",
        "created_by": "owner",
    }
    columns.pop(missing)
    names = ", ".join([*columns, "created_at"])
    marks = ", ".join(["%s"] * len(columns))
    with pytest.raises(errors.NotNullViolation):
        async with db_pool.connection() as conn:
            await conn.execute(
                f"INSERT INTO expenses_expenses ({names}) VALUES ({marks}, now())",  # noqa: S608  fixed names above
                tuple(columns.values()),
            )


async def test_filed_invoice_needs_its_file_and_cancelled_needs_its_time(db_pool: Pool) -> None:
    """R-G11: a filed invoice carries its file and a cancelled expense its cancel time."""
    async with db_pool.connection() as conn:
        expense = await _expense(conn, await _party_and_category(conn))
    with pytest.raises(errors.CheckViolation):
        async with db_pool.connection() as conn:
            await conn.execute(
                "UPDATE expenses_expenses SET invoice_state = 'filed', invoice_doc = 'F001-1' WHERE id = %s",
                (expense,),
            )
    with pytest.raises(errors.CheckViolation):
        async with db_pool.connection() as conn:
            await conn.execute("UPDATE expenses_expenses SET state = 'cancelled' WHERE id = %s", (expense,))


async def test_book_row_origin_bot_needs_payment_and_keys_are_checked(db_pool: Pool) -> None:
    """R-G15: a bot row names its payment, an idem_key is unique and a sheet row is at least 7."""
    async with db_pool.connection() as conn:
        expense = await _expense(conn, await _party_and_category(conn))
        payment = await _scalar(conn, INSERT_PAYMENT, (expense, 10, "PEN"))
        await conn.execute(INSERT_BOOK_ROW, ("bot", "k1", payment, 7))
    with pytest.raises(errors.CheckViolation):
        async with db_pool.connection() as conn:
            await conn.execute(INSERT_BOOK_ROW, ("bot", "k2", None, 7))
    with pytest.raises(errors.UniqueViolation):
        async with db_pool.connection() as conn:
            await conn.execute(INSERT_BOOK_ROW, ("owner", "k1", None, 7))
    with pytest.raises(errors.CheckViolation):
        async with db_pool.connection() as conn:
            await conn.execute(INSERT_BOOK_ROW, ("owner", "k3", None, 6))


async def test_payment_refuses_zero_amount_unknown_currency_and_no_currency(db_pool: Pool) -> None:
    """R-G14: a payment is positive and in PEN or USD."""
    async with db_pool.connection() as conn:
        expense = await _expense(conn, await _party_and_category(conn))
    with pytest.raises(errors.CheckViolation):
        async with db_pool.connection() as conn:
            await conn.execute(INSERT_PAYMENT, (expense, 0, "PEN"))
    with pytest.raises(errors.CheckViolation):
        async with db_pool.connection() as conn:
            await conn.execute(INSERT_PAYMENT, (expense, 10, "EUR"))
    with pytest.raises(errors.NotNullViolation):
        async with db_pool.connection() as conn:
            await conn.execute(INSERT_PAYMENT, (expense, 10, None))


async def test_bank_statement_is_unique_per_account_and_month(db_pool: Pool) -> None:
    """R-G33: one statement per account and month."""
    async with db_pool.connection() as conn:
        await conn.execute(INSERT_STATEMENT)
    with pytest.raises(errors.UniqueViolation):
        async with db_pool.connection() as conn:
            await conn.execute(INSERT_STATEMENT)


async def test_migration_0028_downgrades_with_gastos_data_and_upgrades_again(db_pool: Pool) -> None:
    """R-9.4: with a gastos grant, a gastos invite and a vendor with a contact, 0028 goes down and up."""
    async with db_pool.connection() as conn:
        await conn.execute(
            "INSERT INTO k_grants (profile_id, area, granted_by) VALUES (%s, 'gastos', 'owner')", (PROFILE,)
        )
        await conn.execute(
            "INSERT INTO k_invites (code_hash, display_name, areas, created_by, expires_at) "
            "VALUES ('hash-down', 'Ana', ARRAY['gastos'], %s, now() + interval '1 day')",
            (PROFILE,),
        )
        vendor = await _scalar(
            conn, "INSERT INTO catalog_parties (kind, short_name) VALUES ('vendor', 'Grifo') RETURNING id"
        )
        await conn.execute("INSERT INTO catalog_contacts (party_id, name) VALUES (%s, 'Luis')", (vendor,))
    try:
        await asyncio.to_thread(_run_alembic, db_pool.conninfo, "0027", downgrade=True)
        async with db_pool.connection() as conn:
            left = [
                await _scalar(conn, "SELECT count(*) FROM k_grants WHERE area = 'gastos'"),
                await _scalar(conn, "SELECT count(*) FROM k_invites WHERE 'gastos' = ANY(areas)"),
                await _scalar(conn, "SELECT count(*) FROM catalog_parties WHERE kind = 'vendor'"),
                await _scalar(conn, "SELECT count(*) FROM catalog_contacts"),
            ]
        for refused in (
            "INSERT INTO k_grants (profile_id, area, granted_by) VALUES ('p', 'gastos', 'owner')",
            "INSERT INTO catalog_parties (kind, short_name) VALUES ('vendor', 'Otro')",
        ):
            with pytest.raises(errors.CheckViolation):
                async with db_pool.connection() as conn:
                    await conn.execute(refused)
    finally:
        await asyncio.to_thread(_run_alembic, db_pool.conninfo, "head")
    assert left == [0, 0, 0, 0]


async def test_expenses_group_is_seeded_with_its_categories(db_pool: Pool) -> None:
    """R-G1: the group Gastos operativos has purpose expenses and exactly the seeded categories."""
    async with db_pool.connection() as conn:
        purpose = await _scalar(conn, "SELECT purpose FROM catalog_groups WHERE name = %s", (EXPENSES_GROUP,))
        cur = await conn.execute(
            "SELECT c.name FROM catalog_categories c JOIN catalog_groups g ON g.id = c.group_id "
            "WHERE g.name = %s",
            (EXPENSES_GROUP,),
        )
        names = {row[0] for row in await cur.fetchall()}
    assert purpose == "expenses"
    assert names == set(SEEDED_EXPENSE_CATEGORIES)


async def test_clear_expenses_empties_every_expenses_table(db_pool: Pool) -> None:
    """R-C11: clear_expenses leaves every expenses table and bank_statements empty."""
    async with db_pool.connection() as conn:
        expense = await _expense(conn, await _party_and_category(conn))
        payment = await _scalar(conn, INSERT_PAYMENT, (expense, 10, "PEN"))
        await conn.execute(INSERT_BOOK_ROW, ("bot", "k1", payment, 7))
        await conn.execute(INSERT_STATEMENT)
        await conn.execute(
            "INSERT INTO bank_lines (account_code, year, month, nn, day, description, direction, amount) "
            "VALUES ('BCP', 2026, 11, 1, '2026-11-03', 'invented movement', 'in', 10.00)"
        )
        await conn.execute(
            "INSERT INTO expenses_documents (expense_id, kind, expected, created_by, created_at) "
            "VALUES (%s, 'invoice', true, 'owner', now())",
            (expense,),
        )
        await conn.execute(
            "INSERT INTO expenses_checks (year, month, ran_at, result) VALUES (2026, 11, now(), '{}')"
        )
        await conn.execute("INSERT INTO expenses_months (year, month, last_nn) VALUES (2026, 11, 1)")
        await conn.execute(INSERT_TIP, (expense, Decimal("3.00")))
        await _captured(conn, expense_id=expense)
        await conn.execute(INSERT_START)
        await conn.execute(INSERT_DROPPED, DROPPED_VENDOR)
        await clear_expenses(conn)
        counts = [
            await _scalar(conn, f"SELECT count(*) FROM {table}")  # noqa: S608  fixed table names below
            for table in (
                "expenses_book_rows",
                "expenses_payments",
                "expenses_documents",
                "expenses_checks",
                "expenses_expenses",
                "expenses_months",
                "bank_lines",
                "bank_statements",
                "expenses_tips",
                "expenses_captured",
                "expenses_captured_start",
                "expenses_captured_dropped",
            )
        ]
    assert counts == [0] * 12


@pytest.mark.parametrize("change", [{"state": "x"}, {"kind": "nota"}, {"total": 0}, {"currency": "EUR"}])
async def test_captured_receipt_with_unknown_value_is_refused(db_pool: Pool, change: dict[str, Any]) -> None:
    """R-G57: a captured receipt refuses an unknown state, kind or currency and a total of zero."""
    with pytest.raises(errors.CheckViolation):
        async with db_pool.connection() as conn:
            await _captured(conn, **change)


async def test_captured_receipt_accepts_each_state_and_no_currency(db_pool: Pool) -> None:
    """R-G57: each of the six states is accepted, and so is a currency that is not known."""
    async with db_pool.connection() as conn:
        for capture_id, state in enumerate(CAPTURED_STATES, start=1):
            await _captured(conn, capture_id=capture_id, state=state, currency=None)
        without_currency = await _scalar(
            conn, "SELECT count(*) FROM expenses_captured WHERE currency IS NULL"
        )
    assert without_currency == len(CAPTURED_STATES)


async def test_captured_receipt_accepts_dropped_and_refuses_an_unlisted_state(db_pool: Pool) -> None:
    """R-G68: a captured receipt may be in the state dropped; a state the CHECK does not list is refused."""
    async with db_pool.connection() as conn:
        await _captured(conn, state="dropped")
        dropped = await _scalar(conn, "SELECT count(*) FROM expenses_captured WHERE state = 'dropped'")
    with pytest.raises(errors.CheckViolation):
        async with db_pool.connection() as conn:
            await _captured(conn, capture_id=2, state="gone")
    assert dropped == 1


async def test_dropped_vendor_is_one_row_per_ruc_dated_by_the_database(db_pool: Pool) -> None:
    """R-G68: a remembered vendor has one row per RUC and the database fills when it was said."""
    async with db_pool.connection() as conn:
        await conn.execute(INSERT_DROPPED, DROPPED_VENDOR)
        recent = await _scalar(
            conn,
            "SELECT said_at BETWEEN now() - interval '1 minute' AND now() FROM expenses_captured_dropped",
        )
    with pytest.raises(errors.UniqueViolation):
        async with db_pool.connection() as conn:
            await conn.execute(INSERT_DROPPED, DROPPED_VENDOR)
    assert recent is True


@pytest.mark.parametrize("missing", [1, 2], ids=["issuer_name", "person"])
async def test_dropped_vendor_without_name_or_person_is_refused(db_pool: Pool, missing: int) -> None:
    """R-G68: a remembered vendor needs the issuer's name and the person who said it."""
    row = [*DROPPED_VENDOR]
    row[missing] = None
    with pytest.raises(errors.NotNullViolation):
        async with db_pool.connection() as conn:
            await conn.execute(INSERT_DROPPED, row)


async def test_captured_receipt_with_only_required_columns_gets_its_defaults(db_pool: Pool) -> None:
    """R-G57, R-G62, R-G63: a new captured receipt has nothing refused, no tap, no text, and is not cash."""
    async with db_pool.connection() as conn:
        await _captured(conn)
        cur = await conn.execute(
            "SELECT refused, tapped, told, cash, refused_expenses, asked_expense FROM expenses_captured"
        )
        row = await cur.fetchone()
        nullable = await conn.execute(
            "SELECT column_name, is_nullable FROM information_schema.columns "
            "WHERE table_name = 'expenses_captured' "
            "AND column_name IN ('cash', 'refused_expenses', 'asked_expense') ORDER BY column_name"
        )
        columns = await nullable.fetchall()
    assert row == ([], False, None, False, [], None)
    assert columns == [("asked_expense", "YES"), ("cash", "NO"), ("refused_expenses", "NO")]


async def test_captured_receipt_gets_no_offered_lines_and_is_not_by_hand(db_pool: Pool) -> None:
    """R-G64, R-G65: a new captured receipt was offered no lines and has no payment named by hand."""
    async with db_pool.connection() as conn:
        await _captured(conn)
        cur = await conn.execute("SELECT offered, by_hand FROM expenses_captured")
        row = await cur.fetchone()
        described = await conn.execute(
            "SELECT column_name, is_nullable, column_default FROM information_schema.columns "
            "WHERE table_name = 'expenses_captured' "
            "AND column_name IN ('offered', 'by_hand') ORDER BY column_name"
        )
        columns = await described.fetchall()
    assert row == ([], False)
    assert columns == [("by_hand", "NO", "false"), ("offered", "NO", "'{}'::text[]")]


async def test_captured_receipt_proposes_a_whole_bank_line_or_none(db_pool: Pool) -> None:
    """R-G58: the proposed line is its four columns together or none of them."""
    with pytest.raises(errors.CheckViolation):
        async with db_pool.connection() as conn:
            await _captured(conn, account_code="BCP")
    async with db_pool.connection() as conn:
        await _captured(conn, capture_id=1, **BANK_LINE)
        await _captured(conn, capture_id=2)
        with_line = await _scalar(conn, "SELECT count(*) FROM expenses_captured WHERE nn IS NOT NULL")
    assert with_line == 1


async def test_captured_start_holds_one_row_dated_by_the_database(db_pool: Pool) -> None:
    """R-G57: the start marker is a single row whose time the database fills."""
    async with db_pool.connection() as conn:
        await conn.execute(INSERT_START)
        recent = await _scalar(
            conn, "SELECT since BETWEEN now() - interval '1 minute' AND now() FROM expenses_captured_start"
        )
    with pytest.raises(errors.UniqueViolation):
        async with db_pool.connection() as conn:
            await conn.execute(INSERT_START)
    assert recent is True


async def test_tip_is_positive_one_per_expense_and_of_a_real_expense(db_pool: Pool) -> None:
    """R-G59: a tip is above zero, an expense has at most one and it belongs to an existing expense."""
    async with db_pool.connection() as conn:
        expense = await _expense(conn, await _party_and_category(conn))
    with pytest.raises(errors.CheckViolation):
        async with db_pool.connection() as conn:
            await conn.execute(INSERT_TIP, (expense, 0))
    async with db_pool.connection() as conn:
        await conn.execute(INSERT_TIP, (expense, Decimal("3.00")))
    with pytest.raises(errors.UniqueViolation):
        async with db_pool.connection() as conn:
            await conn.execute(INSERT_TIP, (expense, Decimal("3.00")))
    with pytest.raises(errors.ForeignKeyViolation):
        async with db_pool.connection() as conn:
            await conn.execute(INSERT_TIP, (-1, Decimal("3.00")))
