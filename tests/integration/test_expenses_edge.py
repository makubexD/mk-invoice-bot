"""Edge cases of the expenses chat and mail filing: empty, oversized, forged, doubled input (R-G4 to R-G9)."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

import pytest
import pytest_asyncio
from psycopg import AsyncConnection
from psycopg_pool import AsyncConnectionPool

from integration.catalog_chat import (  # noqa: F401  clean_catalog_chat is autouse once imported
    OWNER,
    CatalogChat,
    Replies,
    clean_catalog_chat,
)
from integration.catalog_db import COMPANY_RUC, catalog_fake_sunat
from integration.expenses_db import add_party, category_id, clear_expenses
from integration.expenses_fakes import SETTINGS, FakeFolders, FakeMedia, FakeReader, FakeSheet
from invoicebot.kernel import store
from invoicebot.kernel.files import FileText, MediaFile
from invoicebot.kernel.wiring import ModuleDeps
from invoicebot.modules import AVAILABLE
from invoicebot.modules.expenses import api, expenses
from invoicebot.modules.expenses.records import ExpensesEnv
from invoicebot.modules.expenses.settings import ExpenseSettings

pytestmark = pytest.mark.asyncio(loop_scope="session")

Pool = AsyncConnectionPool[AsyncConnection[Any]]

FACTORIES = {name: AVAILABLE[name] for name in ("admin", "catalog", "expenses")}
PROOF = b"proof"
HUGE_ID = "9" * 20  # past any bigint: no database id


@pytest_asyncio.fixture(autouse=True, loop_scope="session")
async def _no_expenses(db_pool: Pool) -> AsyncIterator[None]:
    async with db_pool.connection() as conn:
        await clear_expenses(conn)
    yield
    async with db_pool.connection() as conn:
        await clear_expenses(conn)


def _chat(pool: Pool, tmp_path: Path, text: str | None) -> CatalogChat:
    """A chat of the owner; ``text`` is what the reader finds in the proof (None: no reader)."""
    deps = ModuleDeps(
        sunat=catalog_fake_sunat(),
        company_ruc=COMPANY_RUC,
        folders=FakeFolders("root"),
        sheets=FakeSheet(),
        reader=None if text is None else FakeReader({PROOF: FileText(text)}),
        media=FakeMedia(),
        data_dir=tmp_path,
    )
    chat = CatalogChat(pool, tmp_path, "telegram", factories=FACTORIES, deps=deps, sender=OWNER)
    rows = [{"code": "BA-PEN", "name": "Banco A", "currency": "PEN", "sheet_code": "BA S/"}]
    chat.erp_modules = {"expenses": SETTINGS, "bank": {"accounts": rows}}
    return chat


async def _focus(pool: Pool, chat: CatalogChat) -> tuple[str, dict[str, Any]]:
    async with pool.connection() as conn:
        focus = await store.get_focus(conn, await chat.ready())
    assert focus is not None
    return focus.step, focus.state


async def _count(pool: Pool, table: str) -> int:
    async with pool.connection() as conn:
        cur = await conn.execute(f"SELECT count(*) FROM {table}")  # noqa: S608  # fixed names below
        row = await cur.fetchone()
    assert row is not None
    return int(row[0])


async def _new_expense(chat: CatalogChat) -> None:
    await chat.send("/gastos")
    await chat.press("gas_new")


def _token(replies: Replies) -> str:
    """The token of the question the last reply's buttons belong to."""
    return replies[-1].buttons[0].id.rpartition("_")[2]


@pytest.mark.parametrize("typed", ["", "   ", "\n"])
async def test_an_empty_payee_asks_for_the_proof_again(db_pool: Pool, tmp_path: Path, typed: str) -> None:
    """R-G4: GA-002 again, and no draft payee is kept."""
    chat = _chat(db_pool, tmp_path, "")
    await _new_expense(chat)

    replies = await chat.send(typed)

    assert [r.rule_id for r in replies][-1:] == ["GA-002"]
    step, draft = await _focus(db_pool, chat)
    assert (step, draft["payee"]) == ("nuevo_comprobante", None)


async def test_an_oversized_payee_is_cut_before_it_is_searched_or_kept(db_pool: Pool, tmp_path: Path) -> None:
    """R-G5: a 3000-character name is cut to the payee's limit, and a vendor is made from at most 40 of it."""
    chat = _chat(db_pool, tmp_path, "")
    await _new_expense(chat)

    asked = await chat.send("ñ" * 3000)
    _, draft = await _focus(db_pool, chat)
    await chat.press(next(b.id for b in asked[-1].buttons))
    await chat.send("x" * 3000)

    assert [r.rule_id for r in asked] == ["GA-006"]
    assert len(draft["payee"]) == 60
    async with db_pool.connection() as conn:
        cur = await conn.execute("SELECT short_name FROM catalog_parties")
        assert [len(name) for (name,) in await cur.fetchall()] == [40]


@pytest.mark.parametrize("name", ["Taxi (Lima)", "(", "   "])
async def test_a_short_name_the_book_cannot_hold_is_asked_again(
    db_pool: Pool, tmp_path: Path, name: str
) -> None:
    """R-G17, E-D064: parentheses or nothing: GA-028 again and no vendor is made."""
    chat = _chat(db_pool, tmp_path, "")
    await _new_expense(chat)
    asked = await chat.send("Taxi Lima")
    await chat.press(next(b.id for b in asked[-1].buttons))

    replies = await chat.send(name)

    assert [r.rule_id for r in replies] == ["GA-028"]
    assert await _count(db_pool, "catalog_parties") == 0


@pytest.mark.parametrize("typed", ["quince soles", "S/ 15,50", "1.500,00", "0", "-20", "٣٠", "1e3", "NaN"])
async def test_an_amount_in_another_form_is_asked_again(db_pool: Pool, tmp_path: Path, typed: str) -> None:
    """E-D045: a typed amount that is no amount in the bot's form asks again, and nothing is kept."""
    chat = _chat(db_pool, tmp_path, None)
    await _new_expense(chat)
    await chat.send_file("proof.jpg", "image/jpeg", PROOF)

    replies = await chat.send(typed)

    assert [r.rule_id for r in replies] == ["GA-004"]
    step, draft = await _focus(db_pool, chat)
    assert (step, draft["amount"], draft["field"]) == ("nuevo_dato", None, "amount")


async def test_a_proof_with_a_decimal_comma_does_not_give_a_wrong_amount(
    db_pool: Pool, tmp_path: Path
) -> None:
    """R-G4: "S/ 15,50" must not read as 15 (the cents lost); the amount is asked."""
    chat = _chat(db_pool, tmp_path, "Monto: S/ 15,50\nFecha: 14/11/2026\nPara: GRIFO SUR")
    await _new_expense(chat)

    replies = await chat.send_file("proof.jpg", "image/jpeg", PROOF)

    assert [r.rule_id for r in replies] == ["GA-004"]
    _, draft = await _focus(db_pool, chat)
    assert (draft["amount"], draft["currency"]) == (None, None)


@pytest.mark.parametrize(
    "typed", ["ayer", "31/02/2026", "00/00/0000", "1/13", "32/12", "2026-11-14", "mañana"]
)
async def test_a_date_that_is_no_past_day_is_asked_again(db_pool: Pool, tmp_path: Path, typed: str) -> None:
    """E-D045: GA-004 for the date until it reads; the amount already read is kept."""
    chat = _chat(db_pool, tmp_path, "Monto: S/ 1,200.00\nPara: GRIFO SUR")
    await _new_expense(chat)
    await chat.send_file("proof.jpg", "image/jpeg", PROOF)

    replies = await chat.send(typed)

    assert [r.rule_id for r in replies] == ["GA-004"]
    _, draft = await _focus(db_pool, chat)
    assert (draft["amount"], draft["paid_on"]) == ("1200.00", None)


async def test_a_future_day_is_not_a_payment_date(db_pool: Pool, tmp_path: Path) -> None:
    """E-D045: a payment cannot be dated after today."""
    chat = _chat(db_pool, tmp_path, "Monto: S/ 1,200.00\nPara: GRIFO SUR")
    await _new_expense(chat)
    await chat.send_file("proof.jpg", "image/jpeg", PROOF)

    replies = await chat.send("31/12/2999")

    assert [r.rule_id for r in replies] == ["GA-004"]


async def test_a_forged_payee_id_past_the_database_range_is_a_stale_press(
    db_pool: Pool, tmp_path: Path
) -> None:
    """R-C22: a button id comes from the channel; a payee id no database holds is stale, not a failure."""
    async with db_pool.connection() as conn:
        await add_party(conn, "Grifo Sur")
        await add_party(conn, "Grifo Norte")
    chat = _chat(db_pool, tmp_path, "")
    await _new_expense(chat)
    asked = await chat.send("grifo")

    replies = await chat.press(f"gas_payee_{HUGE_ID}_{_token(asked)}")

    assert [r.rule_id for r in replies] == ["GA-029"]


@pytest.mark.parametrize("button", [f"gas_reg_{HUGE_ID}", f"gas_regno_{HUGE_ID}", f"gas_box_{HUGE_ID}-1"])
async def test_a_forged_expense_id_past_the_database_range_is_a_stale_press(
    db_pool: Pool, tmp_path: Path, button: str
) -> None:
    """R-C22: an expense id no database holds is answered as a stale press, never as a failure (K-001)."""
    chat = _chat(db_pool, tmp_path, "")
    await chat.send("/gastos")

    replies = await chat.press(button)

    assert "K-001" not in [r.rule_id for r in replies]


async def test_a_category_press_of_an_older_question_creates_nothing(db_pool: Pool, tmp_path: Path) -> None:
    """R-C22, D6: only the open question's buttons create; an older token shows the open question again."""
    async with db_pool.connection() as conn:
        await add_party(conn, "Grifo Sur")
    chat = _chat(db_pool, tmp_path, "")
    await _new_expense(chat)
    asked = await chat.send("grifo sur")
    category = next(b.id for b in asked[-1].buttons if b.id.startswith("gas_cats_"))
    older = category.rsplit("_", 1)[0] + "_1"

    replies = await chat.press(older.replace("gas_cats_0", "gas_cat_1"))
    typed = await chat.send("cualquier cosa")

    assert [r.rule_id for r in replies] == ["GA-007"]
    assert [r.rule_id for r in typed] == ["GA-007"]
    assert await _count(db_pool, "expenses_expenses") == 0


async def test_a_button_with_no_open_draft_opens_the_home(db_pool: Pool, tmp_path: Path) -> None:
    """R-C22: a category press after the draft ended (or never began) creates nothing."""
    chat = _chat(db_pool, tmp_path, "")
    await chat.send("/gastos")

    replies = await chat.press("gas_cat_1_1")

    assert [r.rule_id for r in replies] == ["GA-001"]
    assert await _count(db_pool, "expenses_expenses") == 0


# --- A mail's files (R-I10, R-I12) ---

NOW = datetime(2026, 11, 14, 15, 0, tzinfo=UTC)
GASTOS = {"gastos"}
VENDOR_RUC = "20000000001"
XML = FileText(
    "", doc="F001-123", total=Decimal("1200.00"), currency="PEN", issuer=VENDOR_RUC, kind="factura"
)
PDF_FILE = MediaFile(b"%PDF-1.4 invoice", "application/pdf", "F001-123.pdf")
XML_FILE = MediaFile(b"<Invoice/>", "text/xml", "F001-123.xml")


class _MailReader:
    """An XML says what the test gives it; any other file says nothing."""

    async def read(self, file: MediaFile) -> FileText:
        return XML if file.mime == "application/xml" else FileText("")


@pytest_asyncio.fixture(loop_scope="session")
async def conn(db_pool: Pool) -> AsyncIterator[AsyncConnection[Any]]:
    """Yield a connection whose writes are all rolled back."""
    async with db_pool.connection() as connection, connection.transaction(force_rollback=True):
        yield connection


async def _mail_expense(conn: AsyncConnection[Any], env: ExpensesEnv) -> int:
    party = await add_party(conn, "Grifo Sur", ruc=VENDOR_RUC)
    expense, _ = await api.create_expense(
        conn,
        GASTOS,
        env,
        person="ana",
        opened_at=NOW,
        party_id=party,
        short_name="Grifo Sur",
        category_id=await category_id(conn, "Combustible"),
        now=NOW,
    )
    return expense.id


def _mail_env(tmp_path: Path) -> ExpensesEnv:
    folders = FakeFolders()
    folders.mkdir("root/2026/11/Compras - Pagos")
    return ExpensesEnv(
        folders,
        FakeSheet(),
        ExpenseSettings.model_validate(SETTINGS),
        tmp_path,
        ZoneInfo("America/Lima"),
        asyncio.Lock(),
        asyncio.Lock(),
        reader=_MailReader(),
    )


async def _file_mail(
    conn: AsyncConnection[Any], env: ExpensesEnv, expense_id: int, *files: MediaFile
) -> api.MailFiled:
    return await api.file_mail(
        conn, GASTOS, env, person="ana", expense_id=expense_id, files=files, as_invoice=True, now=NOW
    )


async def test_a_mail_with_no_files_files_nothing(conn: AsyncConnection[Any], tmp_path: Path) -> None:
    """R-I10: no attachment: nothing saved, no invoice, and the expense still waits for one."""
    env = _mail_env(tmp_path)
    expense_id = await _mail_expense(conn, env)

    filed = await _file_mail(conn, env, expense_id)

    assert filed == api.MailFiled((), False, ())
    expense = await expenses.get(conn, expense_id)
    assert expense is not None
    assert expense.invoice_state == "missing"


async def test_a_mail_with_the_same_pdf_twice_files_one_invoice_and_keeps_both_copies(
    conn: AsyncConnection[Any], tmp_path: Path
) -> None:
    """R-I12: a repeated attachment is never a second invoice; each copy is saved under its own name."""
    env = _mail_env(tmp_path)
    expense_id = await _mail_expense(conn, env)

    filed = await _file_mail(conn, env, expense_id, PDF_FILE, XML_FILE, PDF_FILE)

    assert filed.invoice
    assert len(filed.saved) == 3
    assert len(set(filed.saved)) == 3
    cur = await conn.execute(
        "SELECT count(*) FILTER (WHERE kind = 'invoice'), count(*) "
        "FROM expenses_documents WHERE expense_id = %s",
        (expense_id,),
    )
    assert await cur.fetchone() == (1, 3)


@pytest.mark.parametrize(
    ("name", "label"),
    [
        ("", None),
        (".pdf", "pdf"),
        ("   ", None),
        ("../..", None),
        ("a" * 400 + ".pdf", "a" * 20),
        ("fa\x00ct\nura.pdf", "factura"),
    ],
)
async def test_a_mail_file_with_an_odd_name_is_saved_under_a_safe_one(
    conn: AsyncConnection[Any], tmp_path: Path, name: str, label: str | None
) -> None:
    """R-I10: the name only labels the copy: the saved name is one clean file name."""
    env = _mail_env(tmp_path)
    expense_id = await _mail_expense(conn, env)

    filed = await api.file_mail(
        conn,
        GASTOS,
        env,
        person="ana",
        expense_id=expense_id,
        files=[MediaFile(b"%PDF-1", "application/pdf", name)],
        as_invoice=False,
        now=NOW,
    )

    (saved,) = filed.saved
    assert saved.endswith(".pdf")
    assert not saved.startswith(".")
    assert not any(ch in saved for ch in "/\\\x00\n")
    assert len(saved) < 100
    cur = await conn.execute(
        "SELECT label FROM expenses_documents WHERE expense_id = %s AND kind = 'other'", (expense_id,)
    )
    assert await cur.fetchall() == [(label,)]
