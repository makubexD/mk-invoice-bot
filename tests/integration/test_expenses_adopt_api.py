"""R-G70, R-G71, R-G73: the door functions that adopt hand-typed rows with their hand folder and vendor."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any
from uuid import uuid4
from zoneinfo import ZoneInfo

import pytest
import pytest_asyncio
from psycopg import AsyncConnection
from psycopg_pool import AsyncConnectionPool

from integration.catalog_db import clear_catalog
from integration.expenses_db import add_party, category_id, clear_expenses
from integration.expenses_fakes import SETTINGS as SECTION
from integration.expenses_fakes import FakeFolders, FakeSheet
from invoicebot.modules.expenses import api
from invoicebot.modules.expenses.records import ExpensesEnv
from invoicebot.modules.expenses.rights import ExpensesDenied
from invoicebot.modules.expenses.settings import Account, ExpenseSettings

pytestmark = pytest.mark.asyncio(loop_scope="session")

Pool = AsyncConnectionPool[AsyncConnection[Any]]
Conn = AsyncConnection[Any]

NOW = datetime(2026, 12, 27, 15, 0, tzinfo=UTC)
ACCOUNT = Account(code="BA-PEN", name="Banco A soles", currency="PEN", sheet_code="BCP S/")
MONTH = "root/2026/12/Compras - Pagos"
GASTOS = {"gastos"}


@pytest_asyncio.fixture(autouse=True, loop_scope="session")
async def _clean(db_pool: Pool) -> None:
    async with db_pool.connection() as conn:
        await clear_expenses(conn)
        await clear_catalog(conn)
        await conn.execute("DELETE FROM k_grants")


@pytest_asyncio.fixture(loop_scope="session")
async def conn(db_pool: Pool) -> AsyncIterator[Conn]:
    """Yield a connection whose writes are all rolled back."""
    async with db_pool.connection() as connection, connection.transaction(force_rollback=True):
        yield connection


def _env(
    folders: FakeFolders,
    tmp_path: Path,
    labels: dict[int, str] | None = None,
    *,
    accounts: tuple[Account, ...] = (ACCOUNT,),
) -> ExpensesEnv:
    settings = ExpenseSettings.model_validate(SECTION).model_copy(
        update={"accounts": accounts, "folder_labels": labels or {}}
    )
    return ExpensesEnv(
        folders, FakeSheet(), settings, tmp_path, ZoneInfo("America/Lima"), asyncio.Lock(), asyncio.Lock()
    )


async def _row(conn: Conn, concept: str, amount: str = "118.00", *, code: str = "BCP S/") -> int:
    cur = await conn.execute(
        "INSERT INTO expenses_book_rows (origin, idem_key, sheet_code, row_date, date_text, "
        "concept, out_pen, state, kind, sheet_row) "
        "VALUES ('owner', %s, %s, %s, 'x', %s, %s, 'present', 'expense', 9) RETURNING id",
        (uuid4().hex, code, date(2026, 12, 5), concept, Decimal(amount)),
    )
    [(row_id,)] = await cur.fetchall()
    return int(row_id)


async def _usd_row(conn: Conn, concept: str, *, code: str) -> int:
    cur = await conn.execute(
        "INSERT INTO expenses_book_rows (origin, idem_key, sheet_code, row_date, date_text, "
        "concept, out_usd, state, kind, sheet_row) "
        "VALUES ('owner', %s, %s, %s, 'x', %s, 50, 'present', 'expense', 9) RETURNING id",
        (uuid4().hex, code, date(2026, 12, 5), concept),
    )
    [(row_id,)] = await cur.fetchall()
    return int(row_id)


IBK_S = Account(code="IBK-S", name="Interbank soles", currency="PEN", sheet_code="IBK")
IBK_D = Account(code="IBK-D", name="Interbank dólares", currency="USD", sheet_code="IBK")


@pytest.mark.parametrize("accounts", [(IBK_S, IBK_D), (IBK_D, IBK_S)])
async def test_two_accounts_with_one_sheet_code_are_told_apart_by_currency(
    conn: Conn, tmp_path: Path, accounts: tuple[Account, ...]
) -> None:
    """R-G71: a row's account is the active one with its sheet code and its currency, in any order."""
    category = await _seed(conn)
    env = _env(FakeFolders(), tmp_path, accounts=accounts)
    soles = await _row(conn, "(07_Acme) -- FACTURA PENDIENTE", code="IBK")
    dollars = await _usd_row(conn, "(08_Acme) -- FACTURA PENDIENTE", code="IBK")

    first = await _adopt(conn, env, [soles], category=category)
    second = await _adopt(conn, env, [dollars], category=category)

    cur = await conn.execute(
        "SELECT expense_id, account_code FROM expenses_payments WHERE expense_id = ANY(%s)",
        ([first.expense.id, second.expense.id],),
    )
    assert dict(await cur.fetchall()) == {first.expense.id: "IBK-S", second.expense.id: "IBK-D"}


async def test_a_row_with_no_account_in_its_currency_is_not_adoptable(conn: Conn, tmp_path: Path) -> None:
    """R-G71: one sheet code with no account in the row's currency is still refused."""
    category = await _seed(conn)
    env = _env(FakeFolders(), tmp_path, accounts=(IBK_D,))
    row = await _row(conn, "(07_Acme) -- FACTURA PENDIENTE", code="IBK")

    with pytest.raises(api.NoAccount):
        await _adopt(conn, env, [row], category=category)


async def test_two_accounts_of_one_sheet_code_and_currency_are_not_adoptable(
    conn: Conn, tmp_path: Path
) -> None:
    """R-G71: several active accounts with the row's sheet code and currency refuse, writing nothing."""
    category = await _seed(conn)
    twin = Account(code="IBK-S2", name="Interbank soles 2", currency="PEN", sheet_code="IBK")
    env = _env(FakeFolders(), tmp_path, accounts=(IBK_S, twin))
    row = await _row(conn, "(07_Acme) -- FACTURA PENDIENTE", code="IBK")

    with pytest.raises(api.NoAccount):
        await _adopt(conn, env, [row], category=category)

    cur = await conn.execute("SELECT count(*) FROM expenses_payments")
    assert (await cur.fetchone()) == (0,)


async def _adopt(
    conn: Conn, env: ExpensesEnv, ids: list[int], *, category: int | None = None, areas: set[str] = GASTOS
) -> api.Adopted:
    return await api.adopt_rows(conn, areas, env, person="ana", row_ids=ids, category_id=category, now=NOW)


async def _seed(conn: Conn, vendor: str = "Acme") -> int:
    await add_party(conn, vendor)
    return await category_id(conn, "Combustible")


async def test_a_folder_is_found_by_its_number(conn: Conn, tmp_path: Path) -> None:
    """R-G71: the hand folder with the row's number is the expense's folder."""
    category = await _seed(conn)
    folders = FakeFolders()
    folder_id = folders.mkdir(f"{MONTH}/07_Acme -- FACTURA PENDIENTE")
    row = await _row(conn, "(07_Acme) -- FACTURA PENDIENTE")

    adopted = await _adopt(conn, _env(folders, tmp_path), [row], category=category)

    assert adopted.folder_found
    assert (adopted.expense.nn, adopted.expense.folder_name, adopted.expense.folder_id) == (
        7, "07_Acme", folder_id,
    )  # fmt: skip


async def test_a_folder_is_found_by_its_name(conn: Conn, tmp_path: Path) -> None:
    """R-G71: with no number in the concept, the folder is found by the vendor's name."""
    category = await _seed(conn)
    folders = FakeFolders()
    folders.mkdir(f"{MONTH}/04_Acme")
    row = await _row(conn, "FACTURA PENDIENTE ACME")

    adopted = await _adopt(conn, _env(folders, tmp_path), [row], category=category)

    assert (adopted.folder_found, adopted.expense.nn, adopted.expense.folder_name) == (True, 4, "04_Acme")


async def test_a_folder_with_the_category_label_is_found(conn: Conn, tmp_path: Path) -> None:
    """R-G71: 13_Comida_Acme is the vendor Acme once the label is taken out."""
    category = await _seed(conn)
    folders = FakeFolders()
    folders.mkdir(f"{MONTH}/13_Comida_Acme")
    row = await _row(conn, "(13_Acme) -- FACTURA PENDIENTE")

    adopted = await _adopt(conn, _env(folders, tmp_path, {category: "Comida"}), [row], category=category)

    assert (adopted.folder_found, adopted.expense.folder_name) == (True, "13_Comida_Acme")


async def test_no_folder_gives_a_bot_number(conn: Conn, tmp_path: Path) -> None:
    """R-G71, GA-676: with no hand folder the bot names one with the month's next number."""
    category = await _seed(conn)
    folders = FakeFolders()
    folders.mkdir(f"{MONTH}/02_Otro")
    row = await _row(conn, "(07_Acme) -- FACTURA PENDIENTE")

    adopted = await _adopt(conn, _env(folders, tmp_path), [row], category=category)

    assert (adopted.folder_found, adopted.expense.nn, adopted.expense.folder_id) == (False, 3, None)


async def test_the_category_is_the_vendors_last_one(conn: Conn, tmp_path: Path) -> None:
    """R-G71: with no category given, the vendor's last expense's is used; none at all asks."""
    category = await _seed(conn)
    env = _env(FakeFolders(), tmp_path)
    first = await _row(conn, "(07_Acme) -- FACTURA PENDIENTE")
    with pytest.raises(api.NeedsCategory):
        await _adopt(conn, env, [first])
    await _adopt(conn, env, [first], category=category)

    second = await _row(conn, "(07_Acme) -- FACTURA PENDIENTE")
    adopted = await _adopt(conn, env, [second])

    assert adopted.expense.category_id == category


async def test_an_unknown_vendor_writes_nothing(conn: Conn, tmp_path: Path) -> None:
    """R-G71, GA-668: a name not in the catalog raises and changes nothing."""
    category = await _seed(conn, "Otro")
    row = await _row(conn, "(07_Acme) -- FACTURA PENDIENTE")

    with pytest.raises(api.PayeeUnknown):
        await _adopt(conn, _env(FakeFolders(), tmp_path), [row], category=category)

    cur = await conn.execute("SELECT count(*) FROM expenses_expenses")
    assert await cur.fetchone() == (0,)


async def test_a_named_vendor_is_taken_and_the_folder_is_found_by_the_rows_own_name(
    conn: Conn, tmp_path: Path
) -> None:
    """R-G71, E-D869: with a vendor named, a row of another name adopts; its own hand folder is found."""
    category = await _seed(conn, "Acme")
    row = await _row(conn, "(07_Purpose-Words -- PENDIENTE COMPROBANTE)")
    cur = await conn.execute("SELECT id FROM catalog_parties WHERE short_name = 'Acme'")
    [(party,)] = await cur.fetchall()
    folders = FakeFolders("root")
    folder = folders.mkdir("root/2026/12/Compras - Pagos/07_Purpose-Words -- PENDIENTE COMPROBANTE")

    adopted = await api.adopt_rows(
        conn, GASTOS, _env(folders, tmp_path), person="ana", row_ids=[row], category_id=category,
        party_id=int(party), now=NOW,
    )  # fmt: skip

    assert adopted.folder_found
    assert (adopted.expense.folder_name, adopted.expense.folder_id) == ("07_Purpose-Words", folder)
    assert adopted.expense.party_id == int(party)


async def test_a_named_vendor_that_is_not_in_the_catalog_writes_nothing(conn: Conn, tmp_path: Path) -> None:
    """R-G71, E-D869: a vendor id nobody has raises PayeeUnknown and changes nothing."""
    category = await _seed(conn, "Acme")
    row = await _row(conn, "(07_Acme) -- FACTURA PENDIENTE")

    with pytest.raises(api.PayeeUnknown):
        await api.adopt_rows(
            conn, GASTOS, _env(FakeFolders(), tmp_path), person="ana", row_ids=[row], category_id=category,
            party_id=999999, now=NOW,
        )  # fmt: skip

    cur = await conn.execute("SELECT count(*) FROM expenses_expenses")
    assert await cur.fetchone() == (0,)


async def test_a_customer_is_not_a_vendor_for_a_row(conn: Conn, tmp_path: Path) -> None:
    """R-G71, E-D869: a button naming a customer's id raises PayeeUnknown; only vendors are taken."""
    category = await _seed(conn, "Acme")
    customer = await add_party(conn, "Cliente", kind="customer")
    row = await _row(conn, "(07_Acme) -- FACTURA PENDIENTE")

    with pytest.raises(api.PayeeUnknown):
        await api.adopt_rows(
            conn, GASTOS, _env(FakeFolders(), tmp_path), person="ana", row_ids=[row], category_id=category,
            party_id=customer, now=NOW,
        )  # fmt: skip


async def test_a_customer_of_the_rows_name_is_not_its_vendor(conn: Conn, tmp_path: Path) -> None:
    """R-G71, E-D869: the name in a row matches vendors only, not a customer of the same name."""
    category = await _seed(conn, "Other")
    await add_party(conn, "Acme", kind="customer")
    row = await _row(conn, "(07_Acme) -- FACTURA PENDIENTE")

    with pytest.raises(api.PayeeUnknown):
        await _adopt(conn, _env(FakeFolders(), tmp_path), [row], category=category)


async def test_rows_of_two_vendors_are_not_adoptable_together(conn: Conn, tmp_path: Path) -> None:
    """R-G70: "Dos filas" is for one vendor."""
    category = await _seed(conn)
    await add_party(conn, "Beta")
    rows = [
        await _row(conn, "(07_Acme) -- FACTURA PENDIENTE"),
        await _row(conn, "(08_Beta) -- FACTURA PENDIENTE"),
    ]

    with pytest.raises(api.NotAdoptable):
        await _adopt(conn, _env(FakeFolders(), tmp_path), rows, category=category)


async def test_a_person_without_the_area_is_refused(conn: Conn, tmp_path: Path) -> None:
    """R-G70: only the expenses area adopts."""
    category = await _seed(conn)
    row = await _row(conn, "(07_Acme) -- FACTURA PENDIENTE")

    with pytest.raises(ExpensesDenied):
        await _adopt(conn, _env(FakeFolders(), tmp_path), [row], category=category, areas=set())


async def test_row_fit_checks_only_adopted_expenses(conn: Conn, tmp_path: Path) -> None:
    """R-G73: an adopted expense is compared with its rows; any other is "not_adopted"."""
    category = await _seed(conn)
    row = await _row(conn, "(07_Acme) -- FACTURA PENDIENTE")
    adopted = await _adopt(conn, _env(FakeFolders(), tmp_path), [row], category=category)

    assert await api.row_fit(conn, adopted.expense.id, Decimal("118.00"), "PEN", 15) == "exact"
    assert await api.row_fit(conn, adopted.expense.id, Decimal("150.00"), "PEN", 15) == "mismatch"
    cur = await conn.execute(
        "UPDATE expenses_expenses SET adopted = false WHERE id = %s", (adopted.expense.id,)
    )
    assert cur.rowcount == 1
    assert await api.row_fit(conn, adopted.expense.id, Decimal("118.00"), "PEN", 15) == "not_adopted"


async def test_only_the_creator_cancels_an_adoption(conn: Conn, tmp_path: Path) -> None:
    """R-G71: "Cancelar" deletes the expense, so another person of the area cannot do it."""
    category = await _seed(conn)
    row = await _row(conn, "(07_Acme) -- FACTURA PENDIENTE")
    adopted = await _adopt(conn, _env(FakeFolders(), tmp_path), [row], category=category)

    with pytest.raises(ExpensesDenied):
        await api.unadopt(conn, GASTOS, person="luis", expense_id=adopted.expense.id, now=NOW)

    await api.unadopt(conn, GASTOS, person="ana", expense_id=adopted.expense.id, now=NOW)


async def test_a_pair_on_two_banks_is_refused_and_writes_nothing(conn: Conn, tmp_path: Path) -> None:
    """R-G71: one BCP and one Interbank row of one vendor and currency cannot share one payment account."""
    category = await _seed(conn)
    bcp = Account(code="BCP-S", name="BCP soles", currency="PEN", sheet_code="BCP")
    env = _env(FakeFolders(), tmp_path, accounts=(bcp, IBK_S))
    first = await _row(conn, "(07_Acme) -- FACTURA PENDIENTE", code="BCP")
    second = await _row(conn, "(07_Acme) -- FACTURA PENDIENTE", code="IBK")

    with pytest.raises(api.MixedAccounts):
        await _adopt(conn, env, [first, second], category=category)

    cur = await conn.execute("SELECT count(*) FROM expenses_payments")
    assert (await cur.fetchone()) == (0,)


async def test_a_cash_row_is_adopted_on_the_cash_account(conn: Conn, tmp_path: Path) -> None:
    """R-G71: a row on the cash sheet code takes the cash account, not GA-707."""
    category = await _seed(conn)
    env = _env(FakeFolders(), tmp_path, accounts=(IBK_S,))
    row = await _row(conn, "(07_Acme) -- FACTURA PENDIENTE", code=env.settings.cash_sheet_code.upper())

    adopted = await _adopt(conn, env, [row], category=category)

    cur = await conn.execute(
        "SELECT account_code FROM expenses_payments WHERE expense_id = %s", (adopted.expense.id,)
    )
    assert await cur.fetchall() == [("CASH",)]


async def test_the_account_is_checked_before_the_vendor(conn: Conn, tmp_path: Path) -> None:
    """R-G71: a row that cannot succeed is refused before any vendor question."""
    env = _env(FakeFolders(), tmp_path, accounts=(IBK_D,))
    row = await _row(conn, "(07_Nobody) -- FACTURA PENDIENTE", code="IBK")

    with pytest.raises(api.NoAccount) as refused:
        await _adopt(conn, env, [row])

    assert (refused.value.sheet_code, refused.value.currency) == ("IBK", "PEN")
