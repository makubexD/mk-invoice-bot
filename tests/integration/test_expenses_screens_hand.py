"""R-G70, R-G71, R-G73: the screens of "Fila pendiente" on both channels, against real Postgres."""

from __future__ import annotations

from collections.abc import AsyncIterator
from datetime import date
from decimal import Decimal
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest
import pytest_asyncio
from psycopg import AsyncConnection
from psycopg_pool import AsyncConnectionPool

from integration.catalog_chat import (  # noqa: F401  clean_catalog_chat is autouse once imported
    CHANNELS,
    OWNER,
    CatalogChat,
    Channel,
    Replies,
    clean_catalog_chat,
)
from integration.catalog_db import COMPANY_RUC, catalog_fake_sunat
from integration.expenses_db import add_party, category_id, clear_expenses
from integration.expenses_fakes import SETTINGS, FakeFolders, FakeMedia, FakeReader, FakeSheet
from invoicebot.kernel import store
from invoicebot.kernel.wiring import ModuleDeps
from invoicebot.modules import AVAILABLE
from invoicebot.modules.expenses import expenses
from invoicebot.modules.expenses.records import NewExpense

pytestmark = pytest.mark.asyncio(loop_scope="session")

Pool = AsyncConnectionPool[AsyncConnection[Any]]
FACTORIES = {name: AVAILABLE[name] for name in ("admin", "catalog", "expenses")}
BANK = {"accounts": [{"code": "BA-PEN", "name": "Banco A", "currency": "PEN", "sheet_code": "A S/"}]}
WHATSAPP_TITLE_MAX = 24


@pytest_asyncio.fixture(autouse=True, loop_scope="session")
async def _clean(db_pool: Pool) -> AsyncIterator[None]:
    async with db_pool.connection() as conn:
        await clear_expenses(conn)
    yield
    async with db_pool.connection() as conn:
        await clear_expenses(conn)


def _chat(pool: Pool, tmp_path: Path, channel: Channel, folders: FakeFolders | None = None) -> CatalogChat:
    deps = ModuleDeps(
        sunat=catalog_fake_sunat(),
        company_ruc=COMPANY_RUC,
        folders=folders or FakeFolders("root"),
        sheets=FakeSheet(),
        reader=FakeReader({}),
        media=FakeMedia(),
        data_dir=tmp_path,
    )
    chat = CatalogChat(pool, tmp_path, channel, factories=FACTORIES, deps=deps, sender=OWNER)
    chat.erp_modules = {"expenses": SETTINGS, "bank": BANK}
    return chat


async def _row(pool: Pool, concept: str, day: int, amount: str = "118.00", *, code: str = "A S/") -> int:
    async with pool.connection() as conn:
        cur = await conn.execute(
            "INSERT INTO expenses_book_rows (origin, idem_key, sheet_code, row_date, date_text, concept, "
            "out_pen, state, kind, sheet_row, expense_id) "
            "VALUES ('owner', %s, %s, %s, 'x', %s, %s, 'present', 'expense', %s, %s) RETURNING id",
            (uuid4().hex, code, date(2026, 12, day), concept, Decimal(amount), day + 10, None),
        )
        [(row_id,)] = await cur.fetchall()
    return int(row_id)


async def _usd_row(pool: Pool, concept: str, day: int, *, code: str) -> int:
    async with pool.connection() as conn:
        cur = await conn.execute(
            "INSERT INTO expenses_book_rows (origin, idem_key, sheet_code, row_date, date_text, concept, "
            "out_usd, state, kind, sheet_row) "
            "VALUES ('owner', %s, %s, %s, 'x', %s, 50, 'present', 'expense', %s) RETURNING id",
            (uuid4().hex, code, date(2026, 12, day), concept, day + 10),
        )
        [(row_id,)] = await cur.fetchall()
    return int(row_id)


@pytest.mark.parametrize("channel", CHANNELS)
async def test_the_list_shows_pending_rows_newest_first(
    db_pool: Pool, tmp_path: Path, channel: Channel
) -> None:
    """R-G70: three pending rows come newest first; a row that already cites an invoice is not listed."""
    first = await _row(db_pool, "(01_Acme) -- FACTURA PENDIENTE", 3)
    third = await _row(db_pool, "(03_Acme) -- FACTURA PENDIENTE", 9)
    second = await _row(db_pool, "(02_Acme) -- FACTURA PENDIENTE", 6)
    await _row(db_pool, "(04_Acme) -- F001-5", 8)
    chat = _chat(db_pool, tmp_path, channel)

    await chat.send("/gastos")
    replies = await chat.press("gas_hand")

    picks = [b.id for b in replies[-1].buttons if "handpick" in b.id]
    assert picks == [f"gas_handpick_{n}" for n in (third, second, first)]
    assert replies[-1].rule_id == "GA-667"


@pytest.mark.parametrize("channel", CHANNELS)
async def test_a_row_gone_from_the_book_is_not_listed(
    db_pool: Pool, tmp_path: Path, channel: Channel
) -> None:
    """R-G70: a row gone from the book is not listed; with none, GA-673 answers."""
    await _row(db_pool, "(01_Acme) -- FACTURA PENDIENTE", 3)
    async with db_pool.connection() as conn:
        await conn.execute("UPDATE expenses_book_rows SET state = 'gone'")
    chat = _chat(db_pool, tmp_path, channel)

    await chat.send("/gastos")
    replies = await chat.press("gas_hand")

    assert replies[-1].rule_id == "GA-673"


@pytest.mark.parametrize("channel", CHANNELS)
async def test_eight_rows_make_a_second_page_with_short_titles(
    db_pool: Pool, tmp_path: Path, channel: Channel
) -> None:
    """R-G70: six to a page with Más; page two has the other two; every title fits the channel."""
    for day in range(1, 9):
        await _row(db_pool, f"(0{day}_Acme) -- FACTURA PENDIENTE", day, "1234567.89")
    chat = _chat(db_pool, tmp_path, channel)

    await chat.send("/gastos")
    page_one = await chat.press("gas_hand")
    assert len([b for b in page_one[-1].buttons if "handpick" in b.id]) == 6
    assert all(len(b.title) <= WHATSAPP_TITLE_MAX for b in page_one[-1].buttons)
    page_two = await chat.press("gas_hand_6")

    assert len([b for b in page_two[-1].buttons if "handpick" in b.id]) == 2


@pytest.mark.parametrize("channel", CHANNELS)
async def test_two_rows_reach_the_pick_with_both(db_pool: Pool, tmp_path: Path, channel: Channel) -> None:
    """R-G73: "Dos filas", a first row, then a second of the same vendor offers the pair's pick."""
    a = await _row(db_pool, "(01_Acme) -- FACTURA PENDIENTE", 3)
    b = await _row(db_pool, "(01_Acme) -- FACTURA PENDIENTE", 4)
    await _row(db_pool, "(02_Other) -- FACTURA PENDIENTE", 5)
    chat = _chat(db_pool, tmp_path, channel)

    await chat.send("/gastos")
    await chat.press("gas_hand")
    first = await chat.press("gas_handtwo_0")
    assert any(button.id == f"gas_handsec_{a}" for button in first[-1].buttons)
    second = await chat.press(f"gas_handsec_{a}")

    assert [x.id for x in second[-1].buttons if "handpick" in x.id] == [f"gas_handpick_{a}-{b}"]
    assert second[-1].rule_id == "GA-678"


@pytest.mark.parametrize("channel", CHANNELS)
async def test_volver_returns_home(db_pool: Pool, tmp_path: Path, channel: Channel) -> None:
    """R-G70: "Volver" on the list opens the menu."""
    await _row(db_pool, "(01_Acme) -- FACTURA PENDIENTE", 3)
    chat = _chat(db_pool, tmp_path, channel)

    await chat.send("/gastos")
    await chat.press("gas_hand")
    replies = await chat.press("gas_home")

    assert replies[-1].rule_id == "GA-001"


async def _vendor(pool: Pool, with_history: bool = True) -> None:
    """A catalog vendor; with history an earlier expense gives it a last category."""
    async with pool.connection() as conn:
        party = await add_party(conn, "Acme")
        if with_history:
            category = await category_id(conn, "Combustible")
            new = NewExpense(2026, 11, frozenset(), party, "Acme", category, True, None)
            await expenses.open_expense(conn, new, actor=OWNER, now=await store.db_now(conn))


async def _expense_count(pool: Pool) -> int:
    async with pool.connection() as conn:
        cur = await conn.execute("SELECT count(*) FROM expenses_expenses WHERE adopted")
        return int((await cur.fetchone())[0])  # type: ignore[index]


@pytest.mark.parametrize("channel", CHANNELS)
async def test_a_pick_then_no_invoice_closes_the_row(db_pool: Pool, tmp_path: Path, channel: Channel) -> None:
    """R-G71: picking adopts the row, GA-675/676 says which folder, "Sin factura" ends it."""
    await _vendor(db_pool)
    row = await _row(db_pool, "(07_Acme) -- FACTURA PENDIENTE", 5)
    chat = _chat(db_pool, tmp_path, channel)

    await chat.send("/gastos")
    await chat.press("gas_hand")
    picked = await chat.press(f"gas_handpick_{row}")
    assert picked[-1].rule_id == "GA-669"
    assert "No había carpeta" in picked[-1].text
    await chat.choose("gas_noinv")

    async with db_pool.connection() as conn:
        cur = await conn.execute("SELECT invoice_state FROM expenses_expenses WHERE adopted")
        assert [state for (state,) in await cur.fetchall()] == ["not_applicable"]


@pytest.mark.parametrize("channel", CHANNELS)
async def test_two_taps_give_one_expense(db_pool: Pool, tmp_path: Path, channel: Channel) -> None:
    """R-G71: a second tap on the same row opens the card and adopts nothing more."""
    await _vendor(db_pool)
    row = await _row(db_pool, "(07_Acme) -- FACTURA PENDIENTE", 5)
    chat = _chat(db_pool, tmp_path, channel)

    await chat.send("/gastos")
    await chat.press(f"gas_handpick_{row}")
    again = await chat.press(f"gas_handpick_{row}")

    assert again[-1].rule_id != "GA-669"
    assert await _expense_count(db_pool) == 1


@pytest.mark.parametrize("channel", CHANNELS)
async def test_cancel_frees_the_row_for_a_later_pick(db_pool: Pool, tmp_path: Path, channel: Channel) -> None:
    """R-G71: "Cancelar" undoes the adoption; the row can be picked again."""
    await _vendor(db_pool)
    row = await _row(db_pool, "(07_Acme) -- FACTURA PENDIENTE", 5)
    chat = _chat(db_pool, tmp_path, channel)

    await chat.send("/gastos")
    await chat.press(f"gas_handpick_{row}")
    freed = await chat.choose("gas_handcancel")
    assert await _expense_count(db_pool) == 0
    assert any(f"handpick_{row}" in b.id for b in freed[-1].buttons)
    again = await chat.press(f"gas_handpick_{row}")

    assert again[-1].rule_id == "GA-669"


@pytest.mark.parametrize("channel", CHANNELS)
async def test_cancel_after_a_filed_document_opens_the_card(
    db_pool: Pool, tmp_path: Path, channel: Channel
) -> None:
    """R-G71: with a filed document "Cancelar" changes nothing and shows the card."""
    await _vendor(db_pool)
    row = await _row(db_pool, "(07_Acme) -- FACTURA PENDIENTE", 5)
    chat = _chat(db_pool, tmp_path, channel)
    await chat.send("/gastos")
    await chat.press(f"gas_handpick_{row}")
    async with db_pool.connection() as conn:
        await conn.execute(
            "INSERT INTO expenses_documents (expense_id, kind, expected, file_id, file_name, created_by, "
            "created_at) SELECT id, 'guia', false, 'f1', 'g.pdf', 'x', now() "
            "FROM expenses_expenses WHERE adopted"
        )
        cur = await conn.execute("SELECT id FROM expenses_expenses WHERE adopted")
        [(expense_id,)] = await cur.fetchall()

    replies = await chat.press(f"gas_handcancel_{expense_id}")

    assert await _expense_count(db_pool) == 1
    assert replies[-1].rule_id == "GA-009"


@pytest.mark.parametrize("channel", CHANNELS)
async def test_the_category_is_asked_once_and_used(db_pool: Pool, tmp_path: Path, channel: Channel) -> None:
    """R-G71: a vendor with no earlier expense makes the person pick the category, then the row is adopted."""
    await _vendor(db_pool, with_history=False)
    row = await _row(db_pool, "(07_Acme) -- FACTURA PENDIENTE", 5)
    chat = _chat(db_pool, tmp_path, channel)

    await chat.send("/gastos")
    asked = await chat.press(f"gas_handpick_{row}")
    assert asked[-1].rule_id == "GA-007"
    async with db_pool.connection() as conn:
        category = await category_id(conn, "Combustible")
    done = await chat.press(f"gas_handpick_{row}_{category}")

    assert done[-1].rule_id == "GA-669"
    assert await _expense_count(db_pool) == 1


@pytest.mark.parametrize("channel", CHANNELS)
async def test_an_unknown_vendor_answers_and_writes_nothing(
    db_pool: Pool, tmp_path: Path, channel: Channel
) -> None:
    """R-G71, E-D869: a concept naming no catalog vendor gives GA-668 (who is it?) and adopts nothing yet."""
    row = await _row(db_pool, "(07_Nobody) -- FACTURA PENDIENTE", 5)
    chat = _chat(db_pool, tmp_path, channel)

    await chat.send("/gastos")
    replies = await chat.press(f"gas_handpick_{row}")

    assert replies[-1].rule_id == "GA-668"
    assert await _expense_count(db_pool) == 0


@pytest.mark.parametrize("channel", CHANNELS)
async def test_a_taken_folder_number_answers_and_writes_nothing(
    db_pool: Pool, tmp_path: Path, channel: Channel
) -> None:
    """R-G71: a row naming a number another expense of the month holds gives GA-677."""
    await _vendor(db_pool)
    row = await _row(db_pool, "(01_Acme) -- FACTURA PENDIENTE", 5)
    async with db_pool.connection() as conn:
        party = await add_party(conn, "Other")
        category = await category_id(conn, "Combustible")
        new = NewExpense(2026, 12, frozenset(), party, "Other", category, True, None)
        await expenses.open_expense(conn, new, actor=OWNER, now=await store.db_now(conn))
    folders = FakeFolders("root")
    folders.mkdir("root/2026/12/Compras - Pagos/01_Acme -- FACTURA PENDIENTE")
    chat = _chat(db_pool, tmp_path, channel, folders)

    await chat.send("/gastos")
    replies = await chat.press(f"gas_handpick_{row}")

    assert replies[-1].rule_id == "GA-677"
    assert await _expense_count(db_pool) == 0


@pytest.mark.parametrize("channel", CHANNELS)
async def test_a_changed_row_answers_and_writes_nothing(
    db_pool: Pool, tmp_path: Path, channel: Channel
) -> None:
    """R-G71: a row gone from the book since the list was shown gives GA-674."""
    await _vendor(db_pool)
    row = await _row(db_pool, "(07_Acme) -- FACTURA PENDIENTE", 5)
    async with db_pool.connection() as conn:
        await conn.execute("UPDATE expenses_book_rows SET state = 'gone'")
    chat = _chat(db_pool, tmp_path, channel)

    await chat.send("/gastos")
    replies = await chat.press(f"gas_handpick_{row}")

    assert replies[-1].rule_id == "GA-674"
    assert await _expense_count(db_pool) == 0


def _ibk(*currencies: str) -> dict[str, list[dict[str, str]]]:
    return {
        "accounts": [
            {"code": f"IBK-{cur}", "name": f"Interbank {cur}", "currency": cur, "sheet_code": "IBK"}
            for cur in currencies
        ]
    }


@pytest.mark.parametrize("currencies", [("USD", "PEN"), ("PEN", "USD")])
@pytest.mark.parametrize("channel", CHANNELS)
async def test_a_row_of_a_shared_sheet_code_is_adopted_on_its_currency(
    db_pool: Pool, tmp_path: Path, channel: Channel, currencies: tuple[str, ...]
) -> None:
    """R-G71: two accounts share one sheet code; the soles row still gets to the invoice question."""
    await _vendor(db_pool)
    row = await _row(db_pool, "(07_Acme) -- FACTURA PENDIENTE", 5, code="IBK")
    chat = _chat(db_pool, tmp_path, channel)
    chat.erp_modules = {"expenses": SETTINGS, "bank": _ibk(*currencies)}

    await chat.send("/gastos")
    replies = await chat.press(f"gas_handpick_{row}")

    assert replies[-1].rule_id == "GA-669"
    assert await _expense_count(db_pool) == 1


@pytest.mark.parametrize("channel", CHANNELS)
async def test_a_row_with_no_account_in_its_currency_says_so(
    db_pool: Pool, tmp_path: Path, channel: Channel
) -> None:
    """R-G71: the sheet code has only a dollar account, so a soles row gets GA-707 and writes nothing."""
    await _vendor(db_pool)
    row = await _row(db_pool, "(07_Acme) -- FACTURA PENDIENTE", 5, code="IBK")
    chat = _chat(db_pool, tmp_path, channel)
    chat.erp_modules = {"expenses": SETTINGS, "bank": _ibk("USD")}

    await chat.send("/gastos")
    replies = await chat.press(f"gas_handpick_{row}")

    assert replies[-1].rule_id == "GA-707"
    assert await _expense_count(db_pool) == 0


@pytest.mark.parametrize("channel", CHANNELS)
async def test_two_rows_give_one_expense_with_two_payments(
    db_pool: Pool, tmp_path: Path, channel: Channel
) -> None:
    """R-G73: a pair is one expense that pays both rows."""
    await _vendor(db_pool)
    a = await _row(db_pool, "(07_Acme) -- FACTURA PENDIENTE", 5, "60.00")
    b = await _row(db_pool, "(07_Acme) -- FACTURA PENDIENTE", 6, "58.00")
    chat = _chat(db_pool, tmp_path, channel)

    await chat.send("/gastos")
    await chat.press(f"gas_handpick_{a}-{b}")

    assert await _expense_count(db_pool) == 1
    async with db_pool.connection() as conn:
        cur = await conn.execute("SELECT count(*) FROM expenses_payments")
        assert (await cur.fetchone())[0] == 2  # type: ignore[index]


def _file_button(listed: Replies) -> str:
    """The id of the first listed folder file."""
    return next(b.id for b in listed[-1].buttons if "handfile" in b.id)


HAND = "root/2026/12/Compras - Pagos/07_Acme -- FACTURA PENDIENTE"
PDF = b"%PDF-1.4 invoice"


async def _folder_chat(
    db_pool: Pool, tmp_path: Path, channel: Channel, names: tuple[str, ...] = ("F001-123.pdf",)
) -> tuple[CatalogChat, FakeFolders, int, str]:
    """A vendor, a pending row and a hand folder holding ``names``; the row is picked already."""
    await _vendor(db_pool)
    row = await _row(db_pool, "(07_Acme) -- FACTURA PENDIENTE", 5)
    folders = FakeFolders("root")
    folder = folders.mkdir(HAND)
    for name in names:
        await folders.put_file(folder, name, PDF, "application/pdf")
    chat = _chat(db_pool, tmp_path, channel, folders)
    await chat.send("/gastos")
    picked = await chat.press(f"gas_handpick_{row}")
    assert picked[-1].rule_id == "GA-669"
    return chat, folders, row, folder


@pytest.mark.parametrize("channel", CHANNELS)
async def test_the_folder_invoice_is_listed_read_and_filed_without_a_copy(
    db_pool: Pool, tmp_path: Path, channel: Channel
) -> None:
    """R-G71: the PDF in the hand folder is listed, its total asked, and filed in place (no second file)."""
    chat, folders, _row_id, folder = await _folder_chat(db_pool, tmp_path, channel)

    listed = await chat.choose("gas_handfolder")
    asked = await chat.press(_file_button(listed))
    done = await chat.send("118")

    assert listed[-1].rule_id == "GA-670"
    assert asked[-1].rule_id == "GA-013"
    assert done[0].rule_id == "GA-014"
    assert list(folders.files_in(folder)) == ["F001-123.pdf"]
    async with db_pool.connection() as conn:
        cur = await conn.execute("SELECT invoice_state, invoice_doc FROM expenses_expenses WHERE adopted")
        assert await cur.fetchall() == [("filed", "F001-123")]


@pytest.mark.parametrize("channel", CHANNELS)
async def test_a_different_total_is_refused_with_ga_671(
    db_pool: Pool, tmp_path: Path, channel: Channel
) -> None:
    """R-G73: a total that is not the row's files nothing from the folder either."""
    chat, _folders, _row_id, _folder = await _folder_chat(db_pool, tmp_path, channel)
    listed = await chat.choose("gas_handfolder")
    await chat.press(_file_button(listed))

    replies = await chat.send("100")

    assert replies[0].rule_id == "GA-671"
    async with db_pool.connection() as conn:
        cur = await conn.execute("SELECT invoice_state FROM expenses_expenses WHERE adopted")
        assert await cur.fetchall() == [("missing",)]


@pytest.mark.parametrize("channel", CHANNELS)
async def test_a_number_already_on_another_expense_gives_ga_055(
    db_pool: Pool, tmp_path: Path, channel: Channel
) -> None:
    """R-G40: the vendor's number filed on another expense is refused."""
    chat, _folders, _row_id, _folder = await _folder_chat(db_pool, tmp_path, channel)
    async with db_pool.connection() as conn:
        await conn.execute("UPDATE expenses_expenses SET invoice_doc = 'F001-123' WHERE NOT adopted")
    listed = await chat.choose("gas_handfolder")

    replies = await chat.press(_file_button(listed))
    replies = replies if any(r.rule_id == "GA-055" for r in replies) else await chat.send("118")

    assert any(r.rule_id == "GA-055" for r in replies)


@pytest.mark.parametrize("channel", CHANNELS)
async def test_a_file_removed_since_the_list_lists_again(
    db_pool: Pool, tmp_path: Path, channel: Channel
) -> None:
    """R-G71: a tapped file that is no longer there answers with the folder again, nothing filed."""
    chat, folders, _row_id, folder = await _folder_chat(db_pool, tmp_path, channel)
    listed = await chat.choose("gas_handfolder")
    old = _file_button(listed)
    await folders.trash_file(next(i.id for i in await folders.children(folder)))
    await folders.put_file(folder, "other.pdf", PDF, "application/pdf")

    replies = await chat.press(old)

    assert replies[-1].rule_id in {"GA-670", "GA-011"}
    async with db_pool.connection() as conn:
        cur = await conn.execute("SELECT invoice_state FROM expenses_expenses WHERE adopted")
        assert await cur.fetchall() == [("missing",)]


@pytest.mark.parametrize("channel", CHANNELS)
async def test_other_row_finds_a_row_citing_a_wrong_number_and_files_the_folder_invoice(
    db_pool: Pool, tmp_path: Path, channel: Channel
) -> None:
    """R-G70: "Otra fila" finds a row citing a document by a typed word; the folder invoice then files."""
    await _vendor(db_pool)
    row = await _row(db_pool, "(07_Acme) -- F001-99", 5)
    folders = FakeFolders("root")
    folder = folders.mkdir(HAND)
    await folders.put_file(folder, "F001-123.pdf", PDF, "application/pdf")
    chat = _chat(db_pool, tmp_path, channel, folders)

    await chat.send("/gastos")
    asked = await chat.press("gas_handother")
    found = await chat.send("acme")
    picked = await chat.press(f"gas_handpick_{row}")
    listed = await chat.choose("gas_handfolder")
    await chat.press(_file_button(listed))
    done = await chat.send("118")

    assert asked[-1].rule_id == "GA-685"
    assert found[-1].rule_id == "GA-687"
    assert [b.id for b in found[-1].buttons if "handpick" in b.id] == [f"gas_handpick_{row}"]
    assert picked[-1].rule_id == "GA-669"
    assert done[0].rule_id == "GA-014"
    async with db_pool.connection() as conn:
        cur = await conn.execute("SELECT invoice_state, invoice_doc FROM expenses_expenses WHERE adopted")
        assert await cur.fetchall() == [("filed", "F001-123")]


@pytest.mark.parametrize("channel", CHANNELS)
async def test_other_row_does_not_list_a_row_tied_to_a_bot_expense(
    db_pool: Pool, tmp_path: Path, channel: Channel
) -> None:
    """R-G70: a row already tied to an expense, or one with no match, answers GA-686."""
    await _vendor(db_pool)
    row = await _row(db_pool, "(07_Acme) -- F001-99", 5)
    await _row(db_pool, "(08_Other) -- F001-5", 6)
    chat = _chat(db_pool, tmp_path, channel)

    await chat.send("/gastos")
    await chat.press(f"gas_handpick_{row}")  # adopted: the row is tied to an expense now
    await chat.press("gas_handother")
    none = await chat.send("acme")
    nothing = await chat.send("zzzz")

    assert none[-1].rule_id == "GA-686"
    assert nothing[-1].rule_id == "GA-686"


@pytest.mark.parametrize("channel", CHANNELS)
async def test_a_payment_proof_alone_goes_to_the_hand_folders_comprobantes(
    db_pool: Pool, tmp_path: Path, channel: Channel
) -> None:
    """R-G72: "Adjuntar", "Constancia de pago" files Pago_01 in Comprobantes; the invoice stays open."""
    chat, folders, _row_id, folder = await _folder_chat(db_pool, tmp_path, channel)
    expense_id = await _adopted_id(db_pool)

    await chat.press(f"gas_attach_{expense_id}")
    await chat.send_file("proof.jpg", "image/jpeg", b"proof")
    await chat.choose("gas_kind_payment_proof")

    proofs = await folders.ensure_folder(folder, "Comprobantes")
    assert folders.files_in(proofs) == {"Pago_01.jpg": b"proof"}
    async with db_pool.connection() as conn:
        cur = await conn.execute("SELECT invoice_state FROM expenses_expenses WHERE adopted")
        assert await cur.fetchall() == [("missing",)]


async def _adopted_id(pool: Pool) -> int:
    async with pool.connection() as conn:
        cur = await conn.execute("SELECT id FROM expenses_expenses WHERE adopted")
        [(expense_id,)] = await cur.fetchall()
    return int(expense_id)


@pytest.mark.parametrize("channel", CHANNELS)
@pytest.mark.parametrize("typed", ["   ", "%", "A_m", "\\", "x" * 500, "ac\x00me"])
async def test_other_row_odd_text_never_lists_an_unrelated_row_or_fails(
    db_pool: Pool, tmp_path: Path, channel: Channel, typed: str
) -> None:
    """R-G70: blank, wildcard, backslash, oversized or NUL text lists no wrong row; the bot answers."""
    await _vendor(db_pool)
    await _row(db_pool, "(07_Acme) -- F001-99", 5)
    chat = _chat(db_pool, tmp_path, channel)

    await chat.send("/gastos")
    await chat.press("gas_handother")
    answer = await chat.send(typed)

    assert answer[-1].rule_id in {"GA-685", "GA-686"}
    assert not [b for b in answer[-1].buttons if "handpick" in b.id]


@pytest.mark.parametrize("channel", CHANNELS)
async def test_a_dollar_row_of_a_shared_sheet_code_is_adopted_on_the_dollar_account(
    db_pool: Pool, tmp_path: Path, channel: Channel
) -> None:
    """R-G71: with IBK-S and IBK-D on one sheet code, a dollar row reaches GA-669 on the dollar account."""
    await _vendor(db_pool)
    row = await _usd_row(db_pool, "(07_Acme) -- FACTURA PENDIENTE", 5, code="IBK")
    chat = _chat(db_pool, tmp_path, channel)
    chat.erp_modules = {"expenses": SETTINGS, "bank": _ibk("PEN", "USD")}

    await chat.send("/gastos")
    replies = await chat.press(f"gas_handpick_{row}")

    assert replies[-1].rule_id == "GA-669"
    async with db_pool.connection() as conn:
        cur = await conn.execute("SELECT account_code FROM expenses_payments")
        assert await cur.fetchall() == [("IBK-USD",)]


@pytest.mark.parametrize("channel", CHANNELS)
async def test_the_walk_asks_the_category_then_adopts_on_a_shared_sheet_code(
    db_pool: Pool, tmp_path: Path, channel: Channel
) -> None:
    """R-G71: IBK-S and IBK-D in the settings; a vendor with no history is asked the category (GA-007)."""
    await _vendor(db_pool, with_history=False)
    row = await _row(db_pool, "(07_Acme) -- FACTURA PENDIENTE", 5, code="IBK")
    chat = _chat(db_pool, tmp_path, channel)
    chat.erp_modules = {"expenses": SETTINGS, "bank": _ibk("PEN", "USD")}

    await chat.send("/gastos")
    asked = await chat.press(f"gas_handpick_{row}")
    assert asked[-1].rule_id == "GA-007"
    async with db_pool.connection() as conn:
        category = await category_id(conn, "Combustible")
    done = await chat.press(f"gas_handpick_{row}_{category}")

    assert done[-1].rule_id == "GA-669"


@pytest.mark.parametrize("channel", CHANNELS)
async def test_the_refusal_names_the_sheet_code_and_currency_before_any_question(
    db_pool: Pool, tmp_path: Path, channel: Channel
) -> None:
    """R-G71: GA-707 says which code and currency, and comes before the vendor question."""
    row = await _row(db_pool, "(07_Nobody) -- FACTURA PENDIENTE", 5, code="IBK")
    chat = _chat(db_pool, tmp_path, channel)
    chat.erp_modules = {"expenses": SETTINGS, "bank": _ibk("USD")}

    await chat.send("/gastos")
    replies = await chat.press(f"gas_handpick_{row}")

    assert replies[-1].rule_id == "GA-707"
    assert "«IBK» en soles" in replies[-1].text


@pytest.mark.parametrize("channel", CHANNELS)
async def test_the_second_row_picker_offers_only_rows_of_the_same_account(
    db_pool: Pool, tmp_path: Path, channel: Channel
) -> None:
    """R-G70: a row of another sheet code is not offered as the second; with none left, GA-688."""
    a = await _row(db_pool, "(01_Acme) -- FACTURA PENDIENTE", 3, code="A S/")
    await _row(db_pool, "(01_Acme) -- FACTURA PENDIENTE", 4, code="IBK")
    chat = _chat(db_pool, tmp_path, channel)

    await chat.send("/gastos")
    await chat.press("gas_hand")
    replies = await chat.press(f"gas_handsec_{a}")

    assert replies[-1].rule_id == "GA-688"


@pytest.mark.parametrize("channel", CHANNELS)
async def test_a_forged_pair_on_two_accounts_gives_ga_708_and_writes_nothing(
    db_pool: Pool, tmp_path: Path, channel: Channel
) -> None:
    """R-G70: a stale or forged pair button over rows of two sheet codes is refused with GA-708."""
    await _vendor(db_pool)
    a = await _row(db_pool, "(07_Acme) -- FACTURA PENDIENTE", 5, code="A S/")
    b = await _row(db_pool, "(07_Acme) -- FACTURA PENDIENTE", 6, code="IBK")
    chat = _chat(db_pool, tmp_path, channel)
    chat.erp_modules = {
        "expenses": SETTINGS,
        "bank": {"accounts": [*BANK["accounts"], *_ibk("PEN")["accounts"]]},
    }

    await chat.send("/gastos")
    replies = await chat.press(f"gas_handpick_{a}-{b}")

    assert replies[-1].rule_id == "GA-708"
    assert await _expense_count(db_pool) == 0
