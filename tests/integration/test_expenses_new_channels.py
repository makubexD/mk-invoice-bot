""" "Nuevo gasto" on both channels, against real Postgres (R-G4 to R-G9, D5 to D7)."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

import pytest
import pytest_asyncio
from psycopg import AsyncConnection
from psycopg_pool import AsyncConnectionPool

from integration.catalog_chat import (  # noqa: F401  clean_catalog_chat is autouse once imported
    CHANNELS,
    DB_CHATTER,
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
from invoicebot.kernel.after import AfterCommit
from invoicebot.kernel.files import FileText
from invoicebot.kernel.setting_store import StoredSetting, save_setting
from invoicebot.kernel.wiring import ModuleDeps
from invoicebot.modules import AVAILABLE
from invoicebot.modules.expenses import drive, expenses
from invoicebot.modules.expenses.records import ExpensesEnv, NewExpense
from invoicebot.modules.expenses.settings import ExpenseSettings
from invoicebot.sunat.fake import FakeSunat
from invoicebot.sunat.port import SunatInvalid

pytestmark = pytest.mark.asyncio(loop_scope="session")

Pool = AsyncConnectionPool[AsyncConnection[Any]]

FACTORIES = {name: AVAILABLE[name] for name in ("admin", "catalog", "expenses")}
PROOF = b"proof"
PROOF_TEXT = "Monto: S/ 1,200.00\nFecha: 14/11/2026\nPara: GRIFO SUR"
NO_DATE_TEXT = "Monto: S/ 1,200.00\nPara: GRIFO SUR"
FEE_TEXT = "Monto: S/ 1,200.00\nComisión: S/ 3.50\nFecha: 14/11/2026\nPara: GRIFO SUR"


@pytest_asyncio.fixture(autouse=True, loop_scope="session")
async def _no_expenses(db_pool: Pool) -> AsyncIterator[None]:
    """Expenses point at catalog parties, so they go before and after each test."""
    async with db_pool.connection() as conn:
        await clear_expenses(conn)
    yield
    async with db_pool.connection() as conn:
        await clear_expenses(conn)
        await conn.execute("DELETE FROM k_settings")  # the account changes some tests store


@dataclass(frozen=True)
class _Setup:
    """What a test changes: the proof's text (None: no reader), who writes, and the fakes it inspects."""

    text: str | None = PROOF_TEXT
    sender: str = OWNER
    accounts: tuple[str, ...] = ("BA",)
    media: FakeMedia = field(default_factory=FakeMedia)
    folders: FakeFolders = field(default_factory=lambda: FakeFolders("root"))
    sheet: FakeSheet = field(default_factory=FakeSheet)
    sunat: FakeSunat = field(default_factory=catalog_fake_sunat)


def _chat(pool: Pool, tmp_path: Path, channel: Channel, setup: _Setup | None = None) -> CatalogChat:
    setup = setup or _Setup()
    deps = ModuleDeps(
        sunat=setup.sunat,
        company_ruc=COMPANY_RUC,
        folders=setup.folders,
        sheets=setup.sheet,
        reader=None if setup.text is None else FakeReader({PROOF: FileText(setup.text)}),
        media=setup.media,
        data_dir=tmp_path,
    )
    chat = CatalogChat(pool, tmp_path, channel, factories=FACTORIES, deps=deps, sender=setup.sender)
    rows = [
        {"code": f"{c}-PEN", "name": f"Banco {c[-1]}", "currency": "PEN", "sheet_code": f"{c} S/"}
        for c in setup.accounts
    ]
    chat.erp_modules = {"expenses": SETTINGS, "bank": {"accounts": rows}}
    return chat


async def _send_proof(chat: CatalogChat) -> Replies:
    await chat.send("/gastos")
    await chat.press("gas_new")
    return await chat.send_file("proof.jpg", "image/jpeg", PROOF)


async def _focus(pool: Pool, chat: CatalogChat) -> tuple[str, dict[str, Any]]:
    async with pool.connection() as conn:
        focus = await store.get_focus(conn, await chat.ready())
    assert focus is not None
    return focus.step, focus.state


async def _expense_rows(pool: Pool) -> int:
    async with pool.connection() as conn:
        cur = await conn.execute("SELECT count(*) FROM expenses_expenses")
        row = await cur.fetchone()
    assert row is not None
    return int(row[0])


@pytest.mark.parametrize("channel", CHANNELS)
async def test_new_expense_asks_for_the_proof(db_pool: Pool, tmp_path: Path, channel: Channel) -> None:
    """R-G4: GA-002."""
    chat = _chat(db_pool, tmp_path, channel)
    await chat.send("/gastos")

    replies = await chat.press("gas_new")

    assert [r.rule_id for r in replies] == ["GA-002"]


@pytest.mark.parametrize("channel", CHANNELS)
async def test_a_new_expense_offers_volver_to_the_menu(
    db_pool: Pool, tmp_path: Path, channel: Channel
) -> None:
    """R-K46: GA-002 carries "Volver", which opens GA-001 when it is the first question."""
    chat = _chat(db_pool, tmp_path, channel)
    await chat.send("/gastos")

    asked = await chat.press("gas_new")
    home = await chat.press(_button(asked, "Volver"))

    assert [b.title for b in asked[-1].buttons] == ["Volver"]
    assert [r.rule_id for r in home] == ["GA-001"]


@pytest.mark.parametrize("channel", CHANNELS)
async def test_volver_from_the_date_asks_the_amount_again(
    db_pool: Pool, tmp_path: Path, channel: Channel
) -> None:
    """R-K46: "Volver" on GA-004 reopens the question before and drops the answer."""
    chat = _chat(db_pool, tmp_path, channel, _Setup(text=None))

    amount = await _send_proof(chat)
    day = await chat.send("S/ 1,200.00")
    back = await chat.press(_button(day, "Volver"))

    assert [r.rule_id for r in amount] == ["GA-004"]
    assert "el monto" in amount[-1].text
    assert "la fecha" in day[-1].text
    assert [r.rule_id for r in back] == ["GA-004"]
    assert "el monto" in back[-1].text
    step, draft = await _focus(db_pool, chat)
    assert (step, draft["field"]) == ("nuevo_dato", "amount")


@pytest.mark.parametrize("channel", CHANNELS)
async def test_pressing_the_same_volver_twice_goes_back_once(
    db_pool: Pool, tmp_path: Path, channel: Channel
) -> None:
    """R-K46, R-C22: a second press of the same "Volver" keeps the reopened question."""
    chat = _chat(db_pool, tmp_path, channel, _Setup(text=None))

    await _send_proof(chat)
    await chat.send("S/ 1,200.00")
    payee = await chat.send("14/11")
    back_id = _button(payee, "Volver")
    once = await chat.press(back_id)
    twice = await chat.press(back_id)

    assert [r.rule_id for r in once] == ["GA-004"]
    assert "la fecha" in once[-1].text
    assert [r.rule_id for r in twice] == ["GA-004"]
    assert "la fecha" in twice[-1].text
    step, draft = await _focus(db_pool, chat)
    assert (step, draft["field"]) == ("nuevo_dato", "paid_on")


@pytest.mark.parametrize("channel", CHANNELS)
async def test_a_fully_read_proof_goes_to_the_payee_unsaved(
    db_pool: Pool, tmp_path: Path, channel: Channel
) -> None:
    """R-G4, D6: every field is kept in the focus and nothing is saved yet."""
    chat = _chat(db_pool, tmp_path, channel)

    await _send_proof(chat)

    step, draft = await _focus(db_pool, chat)
    assert step == "nuevo_ruc"
    assert (draft["amount"], draft["currency"]) == ("1200.00", "PEN")
    assert (draft["paid_on"], draft["payee"]) == ("2026-11-14", "GRIFO SUR")
    assert draft["proof"]["channel"] == channel
    assert await _expense_rows(db_pool) == 0


@pytest.mark.parametrize("channel", CHANNELS)
async def test_an_unread_date_is_asked_until_it_reads(
    db_pool: Pool, tmp_path: Path, channel: Channel
) -> None:
    """E-D045: GA-004 for the date; an answer that is no date asks again."""
    chat = _chat(db_pool, tmp_path, channel, _Setup(text=NO_DATE_TEXT))

    asked = await _send_proof(chat)
    again = await chat.send("ayer")
    await chat.send("14/11/2026")

    question = "Gastos\nNo pude leer la fecha en la constancia. Escribe el dato."
    assert asked.texts_with("GA-004") == [question]
    assert again.texts_with("GA-004") == [question]
    step, draft = await _focus(db_pool, chat)
    assert (step, draft["paid_on"]) == ("nuevo_ruc", "2026-11-14")


@pytest.mark.parametrize("channel", CHANNELS)
async def test_without_a_reader_every_field_is_asked(db_pool: Pool, tmp_path: Path, channel: Channel) -> None:
    """E-D045: amount, date, then payee."""
    chat = _chat(db_pool, tmp_path, channel, _Setup(text=None))

    amount = await _send_proof(chat)
    day = await chat.send("S/ 1,200.50")
    payee = await chat.send("14/11")

    assert "el monto" in amount[-1].text
    assert "la fecha" in day[-1].text
    assert "a quién se pagó" in payee[-1].text
    await chat.send("Grifo Sur")
    step, draft = await _focus(db_pool, chat)
    assert step == "nuevo_ruc"
    assert (draft["amount"], draft["currency"], draft["payee"]) == ("1200.50", "PEN", "Grifo Sur")


@pytest.mark.parametrize("channel", CHANNELS)
async def test_a_typed_name_is_the_payee_of_an_unpaid_expense(
    db_pool: Pool, tmp_path: Path, channel: Channel
) -> None:
    """R-G4: no proof, no payment."""
    chat = _chat(db_pool, tmp_path, channel)
    await chat.send("/gastos")
    await chat.press("gas_new")

    await chat.send("Grifo Sur")

    step, draft = await _focus(db_pool, chat)
    assert (step, draft["payee"], draft["proof"], draft["amount"]) == (
        "nuevo_ruc",
        "Grifo Sur",
        None,
        None,
    )


@pytest.mark.parametrize("channel", CHANNELS)
@pytest.mark.parametrize(("refused", "rule_id"), [(True, "GA-002"), (False, "K-001")])
async def test_a_proof_that_cannot_be_fetched(
    db_pool: Pool, tmp_path: Path, channel: Channel, refused: bool, rule_id: str
) -> None:
    """R-G4: a refused file asks again; an unreachable one is the kernel's failure."""
    media = FakeMedia()
    chat = _chat(db_pool, tmp_path, channel, _Setup(media=media))
    media.fail(refused=refused)

    replies = await _send_proof(chat)

    assert [r.rule_id for r in replies] == [rule_id]


@pytest.mark.parametrize("channel", CHANNELS)
async def test_a_database_person_has_the_same_flow(db_pool: Pool, tmp_path: Path, channel: Channel) -> None:
    """R-G23: ``gastos`` is enough."""
    chat = _chat(db_pool, tmp_path, channel, _Setup(sender=DB_CHATTER))

    await _send_proof(chat)

    step, _ = await _focus(db_pool, chat)
    assert step == "nuevo_ruc"


@pytest.mark.parametrize("channel", CHANNELS)
async def test_a_photo_at_a_question_gets_the_file_question(
    db_pool: Pool, tmp_path: Path, channel: Channel
) -> None:
    """R-G26: a field's question takes no file, and there is no record to attach to."""
    chat = _chat(db_pool, tmp_path, channel, _Setup(text=NO_DATE_TEXT))
    await _send_proof(chat)

    replies = await chat.send_file("other.jpg", "image/jpeg", b"other")

    assert [r.rule_id for r in replies] == ["K-010"]


RUC = "20000000001"
CONCEPT = "(01_Grifo Sur) -- FACTURA PENDIENTE"


async def _known_payee(pool: Pool, *, waiting: bool = False) -> None:
    """Grifo Sur, whose last expense (earlier month) was fuel; ``waiting``: awaiting its invoice (R-G75)."""
    async with pool.connection() as conn:
        cur = await conn.execute("SELECT id FROM catalog_parties WHERE short_name = 'Grifo Sur'")
        found = await cur.fetchone()
        party = int(found[0]) if found else await add_party(conn, "Grifo Sur")
        category = await category_id(conn, "Combustible")
        new = NewExpense(2026, 1, frozenset(), party, "Grifo Sur", category, True, None)
        opened = await expenses.open_expense(conn, new, actor=OWNER, now=await store.db_now(conn))
        if not waiting:
            await conn.execute(
                "UPDATE expenses_expenses SET invoice_state = 'not_applicable' WHERE id = %s", (opened.id,)
            )


def _button(replies: Replies, title: str) -> str:
    return next(b.id for b in replies[-1].buttons if b.title == title)


async def _count(pool: Pool, table: str) -> int:
    async with pool.connection() as conn:
        cur = await conn.execute(f"SELECT count(*) FROM {table}")  # noqa: S608  fixed names below
        row = await cur.fetchone()
    assert row is not None
    return int(row[0])


@pytest.mark.parametrize("channel", CHANNELS)
async def test_the_category_press_creates_the_expense_once(
    db_pool: Pool, tmp_path: Path, channel: Channel
) -> None:
    """R-G6, R-G8, R-G9, D6: last category first; one expense, folder, proof and sheet write."""
    await _known_payee(db_pool)
    folders, sheet = FakeFolders("root"), FakeSheet()
    chat = _chat(db_pool, tmp_path, channel, _Setup(folders=folders, sheet=sheet))

    asked = await _send_proof(chat)
    fuel = _button(asked, "Combustible")
    done = await chat.press(fuel)
    await chat.press(fuel)

    assert asked.texts_with("GA-003") == [
        "Gastos\nTransferencia de S/ 1,200.00 a Grifo Sur. ¿En qué categoría?"
    ]
    assert [b.title for b in asked[-1].buttons] == ["Combustible", "Otra categoría", "Volver"]
    saved = done.texts_with("GA-008")[0]
    assert "/Compras - Pagos/01_Grifo Sur -- FACTURA PENDIENTE" in saved  # E-D671: the name the folder gets
    assert CONCEPT in saved
    month = saved.split("Facturas/")[1].split("/Compras")[0]
    proofs = folders.mkdir(f"root/{month}/Compras - Pagos/01_Grifo Sur -- FACTURA PENDIENTE/Comprobantes")
    assert folders.files_in(proofs) == {"Pago_01.jpg": PROOF}
    assert len(sheet.writes) == 1
    assert await _count(db_pool, "expenses_expenses") == 2
    assert await _count(db_pool, "expenses_book_rows") == 1


async def test_a_hidden_last_category_opens_the_category_list(db_pool: Pool, tmp_path: Path) -> None:
    """R-G6, E-D780: a last category no longer listed counts as none."""
    await _known_payee(db_pool)
    hide = "UPDATE catalog_categories SET hidden_at = {} WHERE name = 'Combustible'"
    async with db_pool.connection() as conn:
        await conn.execute(hide.format("now()"))
    try:
        asked = await _send_proof(_chat(db_pool, tmp_path, "telegram"))
    finally:
        # The seeded categories outlive a test.
        async with db_pool.connection() as conn:
            await conn.execute(hide.format("NULL"))

    titles = [b.title for b in asked[-1].buttons]
    assert "Combustible" not in titles
    assert "Otra categoría" not in titles
    assert len(titles) > 1


async def test_a_proof_stays_staged_when_its_job_never_runs(
    db_pool: Pool, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """R-G9: a restart between the commit and the job loses nothing; a later sync files the proof."""
    monkeypatch.setattr(AfterCommit, "start", lambda *_: None)
    await _known_payee(db_pool)
    folders = FakeFolders("root")
    chat = _chat(db_pool, tmp_path, "telegram", _Setup(folders=folders))
    asked = await _send_proof(chat)
    await chat.press(_button(asked, "Combustible"))
    async with db_pool.connection() as conn:
        cur = await conn.execute("SELECT expense_id FROM expenses_documents WHERE kind = 'payment_proof'")
        row = await cur.fetchone()
    assert row is not None
    settings = ExpenseSettings.model_validate(SETTINGS)
    env = ExpensesEnv(
        folders, FakeSheet(), settings, tmp_path, ZoneInfo("America/Lima"), asyncio.Lock(), asyncio.Lock()
    )

    assert await drive.sync_files(db_pool.connection, env, row[0]) == ["Pago_01.jpg"]


@pytest.mark.parametrize("channel", CHANNELS)
async def test_an_unpaid_expense_has_no_payment_row_or_proof(
    db_pool: Pool, tmp_path: Path, channel: Channel
) -> None:
    """R-G9: GA-007 then GA-025."""
    await _known_payee(db_pool)
    sheet = FakeSheet()
    chat = _chat(db_pool, tmp_path, channel, _Setup(sheet=sheet))
    await chat.send("/gastos")
    await chat.press("gas_new")

    asked = await chat.send("grifo sur")
    done = await chat.press(_button(asked, "Combustible"))

    assert [r.rule_id for r in asked] == ["GA-007"]
    assert [r.rule_id for r in done] == ["GA-025"]
    assert await _count(db_pool, "expenses_payments") == 0
    assert await _count(db_pool, "expenses_book_rows") == 0
    assert sheet.writes == []


@pytest.mark.parametrize("channel", CHANNELS)
async def test_a_new_payee_is_added_by_ruc(db_pool: Pool, tmp_path: Path, channel: Channel) -> None:
    """R-G5, E-D046: GA-006, then the vendor the catalog looks up."""
    chat = _chat(db_pool, tmp_path, channel)

    unknown = await _send_proof(chat)
    after_ruc = await chat.send(RUC)

    assert [r.rule_id for r in unknown] == ["GA-006"]
    assert [r.rule_id for r in after_ruc] == ["GA-003"]
    async with db_pool.connection() as conn:
        cur = await conn.execute("SELECT kind, short_name FROM catalog_parties WHERE ruc = %s", (RUC,))
        assert await cur.fetchall() == [("vendor", "GRIFO SUR")]


@pytest.mark.parametrize("channel", CHANNELS)
@pytest.mark.parametrize(
    "written", [f"RUC {RUC}", f"{RUC[:2]} {RUC[2:10]} {RUC[10]}", f"{RUC[:2]}-{RUC[2:10]}-{RUC[10]}"]
)
async def test_a_ruc_written_with_spaces_dashes_or_a_prefix_is_a_ruc(
    db_pool: Pool, tmp_path: Path, channel: Channel, written: str
) -> None:
    """R-G5, E-D046: the payee keeps its name; the RUC is read out of how people write it."""
    chat = _chat(db_pool, tmp_path, channel)

    await _send_proof(chat)
    after_ruc = await chat.send(written)

    assert [r.rule_id for r in after_ruc] == ["GA-003"]
    async with db_pool.connection() as conn:
        cur = await conn.execute("SELECT short_name FROM catalog_parties WHERE ruc = %s", (RUC,))
        assert await cur.fetchall() == [("GRIFO SUR",)]


@pytest.mark.parametrize("channel", CHANNELS)
@pytest.mark.parametrize(
    ("ruc", "rule", "said"),
    [
        ("2000000000", "GA-048", "tiene 10 dígitos; debe tener 11"),
        ("20000000002", "GA-048", "el dígito verificador no cuadra"),
        ("20000000052", "GA-049", "SUNAT no tiene el RUC 20000000052."),
    ],
)
async def test_a_refused_ruc_says_why_and_is_asked_again(
    db_pool: Pool, tmp_path: Path, channel: Channel, ruc: str, rule: str, said: str
) -> None:
    """R-G5, E-D046: the reason, "Sin RUC" still offered, and the next RUC is taken."""
    sunat = catalog_fake_sunat()
    sunat.fail("20000000052", SunatInvalid())
    chat = _chat(db_pool, tmp_path, channel, _Setup(sunat=sunat))

    await _send_proof(chat)
    refused = await chat.send(ruc)
    done = await chat.send(RUC)

    assert [r.rule_id for r in refused] == [rule]
    assert said in refused[-1].text
    assert _button(refused, "Sin RUC")
    assert [r.rule_id for r in done] == ["GA-003"]


@pytest.mark.parametrize("channel", CHANNELS)
async def test_a_ruc_refused_after_the_short_name_keeps_the_name(
    db_pool: Pool, tmp_path: Path, channel: Channel
) -> None:
    """R-G5, E-D064: a RUC kept while GA-028 asks the name is refused; the next one takes that name."""
    proof = PROOF_TEXT.replace("GRIFO SUR", "GRIFO (SUR)")
    chat = _chat(db_pool, tmp_path, channel, _Setup(text=proof))

    await _send_proof(chat)
    asked = await chat.send("20000000002")
    refused = await chat.send("Taxi Lima")
    done = await chat.send(RUC)

    assert [r.rule_id for r in asked] == ["GA-028"]
    assert [r.rule_id for r in refused] == ["GA-048"]
    assert [r.rule_id for r in done] == ["GA-003"]
    async with db_pool.connection() as conn:
        cur = await conn.execute("SELECT short_name FROM catalog_parties WHERE ruc = %s", (RUC,))
        assert await cur.fetchall() == [("Taxi Lima",)]


@pytest.mark.parametrize("channel", CHANNELS)
async def test_a_new_payee_without_ruc_gets_its_short_name(
    db_pool: Pool, tmp_path: Path, channel: Channel
) -> None:
    """R-G5, E-D064: "Sin RUC", GA-028, then the vendor."""
    chat = _chat(db_pool, tmp_path, channel)

    unknown = await _send_proof(chat)
    asked = await chat.press(_button(unknown, "Sin RUC"))
    done = await chat.send("Taxi Lima")

    assert [r.rule_id for r in asked] == ["GA-028"]
    assert "Taxi Lima" in done[-1].text
    async with db_pool.connection() as conn:
        cur = await conn.execute("SELECT kind, ruc FROM catalog_parties WHERE short_name = 'Taxi Lima'")
        assert await cur.fetchall() == [("vendor", None)]


@pytest.mark.parametrize("channel", CHANNELS)
async def test_a_double_tap_on_sin_ruc_keeps_the_open_draft(
    db_pool: Pool, tmp_path: Path, channel: Channel
) -> None:
    """R-C22: the second press of an answered button asks the open question again; the name still lands."""
    chat = _chat(db_pool, tmp_path, channel)

    unknown = await _send_proof(chat)
    button = _button(unknown, "Sin RUC")
    await chat.press(button)
    again = await chat.press(button)
    done = await chat.send("Taxi Lima")

    assert [r.rule_id for r in again] == ["GA-028"]
    assert "Taxi Lima" in done[-1].text


@pytest.mark.parametrize("channel", CHANNELS)
async def test_a_message_without_text_keeps_the_payee_being_asked(
    db_pool: Pool, tmp_path: Path, channel: Channel
) -> None:
    """R-G5: an empty message at the RUC question asks it again about the same payee."""
    chat = _chat(db_pool, tmp_path, channel)

    unknown = await _send_proof(chat)
    empty = await chat.send("")
    done = await chat.send(RUC)

    assert [r.rule_id for r in unknown] == ["GA-006"]
    assert [r.rule_id for r in empty] == ["GA-006"]
    assert [r.rule_id for r in done] == ["GA-003"]


@pytest.mark.parametrize("channel", CHANNELS)
async def test_two_accounts_are_asked(db_pool: Pool, tmp_path: Path, channel: Channel) -> None:
    """R-G7: GA-005 lists both; the pick goes on to the category."""
    await _known_payee(db_pool)
    chat = _chat(db_pool, tmp_path, channel, _Setup(accounts=("BA", "BB")))

    asked = await _send_proof(chat)
    picked = await chat.press(_button(asked, "Banco B · PEN"))

    assert [b.title for b in asked[-1].buttons] == ["Banco A · PEN", "Banco B · PEN", "Volver"]
    assert [r.rule_id for r in picked] == ["GA-003"]


async def _store_account(pool: Pool, code: str, sheet_code: str, *, active: bool) -> None:
    async with pool.connection() as conn:
        value = {"name": f"Banco {code[1]}", "sheet_code": sheet_code, "active": active}
        row = StoredSetting(f"bank.accounts.{code}", value, OWNER, await store.db_now(conn))
        await save_setting(conn, row)


@pytest.mark.parametrize("channel", CHANNELS)
async def test_a_payment_takes_the_stored_book_code(db_pool: Pool, tmp_path: Path, channel: Channel) -> None:
    """R-A27: a book code changed in /admin is the one the payment's book row gets."""
    await _known_payee(db_pool)
    await _store_account(db_pool, "BA-PEN", "NUEVO", active=True)
    chat = _chat(db_pool, tmp_path, channel)

    await chat.press(_button(await _send_proof(chat), "Combustible"))

    async with db_pool.connection() as conn:
        cur = await conn.execute("SELECT sheet_code FROM expenses_book_rows")
        assert await cur.fetchall() == [("NUEVO",)]


@pytest.mark.parametrize("channel", CHANNELS)
async def test_an_account_turned_off_mid_draft_is_asked_again(
    db_pool: Pool, tmp_path: Path, channel: Channel
) -> None:
    """R-A27: the category press does not book to an account turned off after it was picked."""
    await _known_payee(db_pool)
    setup = _Setup(accounts=("BA", "BB", "BC"))
    chat = _chat(db_pool, tmp_path, channel, setup)
    picked = await chat.press(_button(await _send_proof(chat), "Banco B · PEN"))
    fuel = _button(picked, "Combustible")
    await _store_account(db_pool, "BB-PEN", "BB S/", active=False)
    again = _chat(db_pool, tmp_path, channel, setup)  # a new process reads the stored change

    asked = await again.press(fuel)

    assert [b.title for b in asked[-1].buttons] == ["Banco A · PEN", "Banco C · PEN", "Volver"]
    assert await _count(db_pool, "expenses_book_rows") == 0


@pytest.mark.parametrize("channel", CHANNELS)
async def test_a_hand_made_folder_takes_its_number(db_pool: Pool, tmp_path: Path, channel: Channel) -> None:
    """R-G8: after ``03_Otro`` comes ``04``."""
    await _known_payee(db_pool)
    folders = FakeFolders("root")
    chat = _chat(db_pool, tmp_path, channel, _Setup(folders=folders))
    asked = await _send_proof(chat)
    async with db_pool.connection() as conn:
        now = await store.db_now(conn)
    folders.mkdir(f"root/{now.astimezone(ZoneInfo('America/Lima')):%Y/%m}/Compras - Pagos/03_Otro")

    done = await chat.press(_button(asked, "Combustible"))

    assert "/04_Grifo Sur" in done[-1].text


@pytest.mark.parametrize("channel", CHANNELS)
async def test_a_gastos_person_sees_none_of_a_suppliers_private_data(
    db_pool: Pool, tmp_path: Path, channel: Channel
) -> None:
    """E-D048: no reply, title or audit row holds the account, the e-mails or the address."""
    async with db_pool.connection() as conn:
        await conn.execute(
            "INSERT INTO catalog_parties (kind, short_name, legal_name, ruc, address, terms, quote_email, "
            "emails, bank, verification) VALUES "
            "('supplier', 'Grifo Sur Norte', 'GRIFO SUR NORTE S.A.C.', '20000000044', "
            "'AV. SECRETA 9', 'PLAZO SECRETO', "
            "'cotiza@secreto.test', '{ventas@secreto.test}', "
            '\'{"bank": "Banco S", "account": "999888777", "currency": "PEN"}\', \'verified\')'
        )
    chat = _chat(db_pool, tmp_path, channel, _Setup(sender=DB_CHATTER))

    listed = await _send_proof(chat)
    picked = await chat.press(_button(listed, "Grifo Sur Norte"))

    assert [r.rule_id for r in listed] == ["GA-029"]
    assert [r.rule_id for r in picked] == ["GA-003"]
    shown = repr([listed, picked])
    async with db_pool.connection() as conn:
        cur = await conn.execute("SELECT coalesce(string_agg(detail::text, ' '), '') FROM k_audit")
        audited = (await cur.fetchone() or ("",))[0]
    for secret in ("999888777", "secreto.test", "SECRETA", "SECRETO"):
        assert secret not in shown
        assert secret not in audited


# --- Edge review 17: typed payees ---


@pytest.mark.parametrize("channel", CHANNELS)
async def test_a_ruc_typed_as_the_payee_asks_the_name_not_a_digits_vendor(
    db_pool: Pool, tmp_path: Path, channel: Channel
) -> None:
    """R-G5: a RUC where the payee goes is the RUC; the vendor is named by what is asked next."""
    chat = _chat(db_pool, tmp_path, channel)
    await chat.send("/gastos")
    await chat.press("gas_new")

    asked = await chat.send(RUC)
    done = await chat.send("Taxi Lima")

    assert [r.rule_id for r in asked] == ["GA-028"]
    assert [r.rule_id for r in done] == ["GA-007"]
    async with db_pool.connection() as conn:
        cur = await conn.execute("SELECT short_name FROM catalog_parties WHERE ruc = %s", (RUC,))
        assert await cur.fetchall() == [("Taxi Lima",)]
        cur = await conn.execute("SELECT count(*) FROM catalog_parties WHERE short_name = %s", (RUC,))
        assert await cur.fetchall() == [(0,)]


@pytest.mark.parametrize("channel", CHANNELS)
async def test_a_short_number_typed_as_the_payee_is_still_a_name(
    db_pool: Pool, tmp_path: Path, channel: Channel
) -> None:
    """R-G5: "24" is not a RUC; it is offered as a new payee."""
    chat = _chat(db_pool, tmp_path, channel)
    await chat.send("/gastos")
    await chat.press("gas_new")

    asked = await chat.send("24")

    assert [r.rule_id for r in asked] == ["GA-006"]


@pytest.mark.parametrize("channel", CHANNELS)
async def test_a_new_payee_inside_an_existing_name_can_be_added(
    db_pool: Pool, tmp_path: Path, channel: Channel
) -> None:
    """R-G5: "Grifo Sur" is part of "Grifo Sur Norte"; "Ninguno" offers it as a new payee."""
    async with db_pool.connection() as conn:
        await add_party(conn, "Grifo Sur Norte")
    chat = _chat(db_pool, tmp_path, channel)
    await chat.send("/gastos")
    await chat.press("gas_new")

    listed = await chat.send("Grifo Sur")
    offered = await chat.press(_button(listed, "Ninguno"))
    asked = await chat.press(_button(offered, "Sin RUC"))
    done = await chat.send("Grifo Sur")

    assert [r.rule_id for r in listed] == ["GA-029"]
    assert [r.rule_id for r in offered] == ["GA-006"]
    assert [r.rule_id for r in asked] == ["GA-028"]
    assert [r.rule_id for r in done] == ["GA-007"]
    async with db_pool.connection() as conn:
        cur = await conn.execute("SELECT count(*) FROM catalog_parties WHERE short_name = 'Grifo Sur'")
        assert await cur.fetchall() == [(1,)]


@pytest.mark.parametrize("channel", CHANNELS)
async def test_ninguno_on_a_typed_ruc_asks_the_name_keeping_the_ruc(
    db_pool: Pool, tmp_path: Path, channel: Channel
) -> None:
    """R-G5: "Ninguno" after an 11-digit RUC goes to GA-028, not GA-006, and the RUC is kept."""
    async with db_pool.connection() as conn:
        await add_party(conn, "Taxi Lima", ruc=RUC)
    chat = _chat(db_pool, tmp_path, channel)
    await chat.send("/gastos")
    await chat.press("gas_new")
    listed = await chat.send(RUC)
    assert [r.rule_id for r in listed] == ["GA-029"]

    asked = await chat.press(_button(listed, "Ninguno"))

    assert [r.rule_id for r in asked] == ["GA-028"]


@pytest.mark.parametrize("channel", CHANNELS)
async def test_an_old_ninguno_press_asks_the_open_question_again(
    db_pool: Pool, tmp_path: Path, channel: Channel
) -> None:
    """R-C22: a "Ninguno" of an answered list does not start a new payee."""
    async with db_pool.connection() as conn:
        await add_party(conn, "Grifo Sur Norte")
    chat = _chat(db_pool, tmp_path, channel)
    await chat.send("/gastos")
    await chat.press("gas_new")
    listed = await chat.send("Grifo Sur")
    none = _button(listed, "Ninguno")
    await chat.press(none)

    again = await chat.press(none)

    assert [r.rule_id for r in again] == ["GA-006"]


@pytest.mark.parametrize("channel", CHANNELS)
async def test_a_file_at_a_typed_step_is_answered_not_ignored(
    db_pool: Pool, tmp_path: Path, channel: Channel
) -> None:
    """R-G26: a file where the amount is typed gets the kernel's question; the draft is kept."""
    chat = _chat(db_pool, tmp_path, channel, _Setup(text=None))
    await _send_proof(chat)

    again = await chat.send_file("other.jpg", "image/jpeg", PROOF)

    assert [r.rule_id for r in again] == ["K-010"]
    step, draft = await _focus(db_pool, chat)
    assert (step, draft["field"]) == ("nuevo_dato", "amount")


# --- Paged category lists (R-K45) ---


async def _new_payee_categories(chat: CatalogChat) -> Replies:
    """Start an unpaid expense for a new payee; return the GA-007 category list it opens."""
    await chat.send("/gastos")
    await chat.press("gas_new")
    unknown = await chat.send("Taxi Lima")
    await chat.press(_button(unknown, "Sin RUC"))
    return await chat.send("Taxi Lima")


async def _new_vendor_with_proof(chat: CatalogChat) -> Replies:
    """Add the proof's payee by RUC; return the GA-003 category list it opens."""
    await _send_proof(chat)
    return await chat.send(RUC)


async def _change_category_list(chat: CatalogChat) -> Replies:
    """Open "Cambiar categoría" on the one pending expense; return its GA-007 list."""
    menu = await chat.send("/gastos")
    listed = await chat.press(_button(menu, "Pendientes (1)"))
    card = await chat.press(listed[-1].buttons[0].id)
    return await chat.press(_button(card, "Cambiar categoría"))


async def _prove_turns(first: Replies, later: Replies, back: Replies) -> None:
    """Prove "Más", then "Volver", turn a category list between pages two and one (R-K45)."""
    assert len(first[-1].buttons) <= 10
    assert [r.rule_id for r in first] == ["GA-007"]
    assert len(later[-1].buttons) <= 10
    assert [b.title for b in later[-1].buttons][-1] == "Volver"
    assert "Más" in [b.title for b in first[-1].buttons]
    assert all(b.id not in {other.id for other in first[-1].buttons} for b in later[-1].buttons[:-1])
    assert [r.rule_id for r in back] == ["GA-007"]
    assert [b.id for b in back[-1].buttons] == [b.id for b in first[-1].buttons]


@pytest.mark.parametrize("channel", CHANNELS)
async def test_a_new_payee_with_proof_gets_the_category_list_at_once(
    db_pool: Pool, tmp_path: Path, channel: Channel
) -> None:
    """R-K45: without a last category, GA-003 lists the first page of categories."""
    chat = _chat(db_pool, tmp_path, channel)

    asked = await _new_vendor_with_proof(chat)

    titles = [b.title for b in asked[-1].buttons]
    assert [r.rule_id for r in asked] == ["GA-003"]
    assert asked.texts_with("GA-003") == [
        "Gastos\nTransferencia de S/ 1,200.00 a GRIFO SUR. ¿En qué categoría?"
    ]
    assert "Otra categoría" not in titles
    assert "Más" in titles
    assert titles[-1] == "Volver"
    assert len(titles) == 10


@pytest.mark.parametrize("channel", CHANNELS)
async def test_a_new_payee_without_proof_gets_the_category_list_at_once(
    db_pool: Pool, tmp_path: Path, channel: Channel
) -> None:
    """R-K45: without a last category, GA-007 lists the first page of categories."""
    chat = _chat(db_pool, tmp_path, channel)

    asked = await _new_payee_categories(chat)

    titles = [b.title for b in asked[-1].buttons]
    assert [r.rule_id for r in asked] == ["GA-007"]
    assert "Otra categoría" not in titles
    assert "Más" in titles
    assert titles[-1] == "Volver"
    assert len(titles) == 10


@pytest.mark.parametrize("channel", CHANNELS)
async def test_a_payee_with_history_gets_two_buttons(db_pool: Pool, tmp_path: Path, channel: Channel) -> None:
    """R-K45: with a last category, GA-003 offers it and "Otra categoría"."""
    await _known_payee(db_pool)
    chat = _chat(db_pool, tmp_path, channel)

    asked = await _send_proof(chat)

    assert [r.rule_id for r in asked] == ["GA-003"]
    assert [b.title for b in asked[-1].buttons] == ["Combustible", "Otra categoría", "Volver"]


@pytest.mark.parametrize("channel", CHANNELS)
async def test_typed_text_at_the_category_question_asks_again_with_the_same_list(
    db_pool: Pool, tmp_path: Path, channel: Channel
) -> None:
    """R-K45: typed text at GA-003 shows the same category list again."""
    chat = _chat(db_pool, tmp_path, channel)
    asked = await _new_vendor_with_proof(chat)

    again = await chat.send("no sé")

    assert [r.rule_id for r in again] == ["GA-003"]
    assert [b.id for b in again[-1].buttons] == [b.id for b in asked[-1].buttons]


@pytest.mark.parametrize("channel", CHANNELS)
async def test_a_later_new_expense_category_page_has_volver_to_the_first_page(
    db_pool: Pool, tmp_path: Path, channel: Channel
) -> None:
    """R-K45: GA-007 page 2 has "Volver" to page 1, and no page has over 10 rows."""
    chat = _chat(db_pool, tmp_path, channel)
    first = await _new_payee_categories(chat)

    later = await chat.press(_button(first, "Más"))
    back = await chat.press(_button(later, "Volver"))

    await _prove_turns(first, later, back)


@pytest.mark.parametrize("channel", CHANNELS)
async def test_a_later_change_category_page_has_volver_to_the_first_page(
    db_pool: Pool, tmp_path: Path, channel: Channel
) -> None:
    """R-K45: "Cambiar categoría" page 2 has "Volver" to page 1, and no page has over 10 rows."""
    await _known_payee(db_pool, waiting=True)
    chat = _chat(db_pool, tmp_path, channel)
    first = await _change_category_list(chat)

    later = await chat.press(_button(first, "Más"))
    back = await chat.press(_button(later, "Volver"))

    await _prove_turns(first, later, back)


# --- "Volver" on the payee, RUC, name and category questions (R-K46) ---


@pytest.mark.parametrize("channel", CHANNELS)
async def test_volver_on_the_new_payee_questions_goes_back_one_by_one(
    db_pool: Pool, tmp_path: Path, channel: Channel
) -> None:
    """R-K46: GA-006 "Volver" -> GA-028 "Volver" -> GA-006 "Volver" -> GA-002."""
    chat = _chat(db_pool, tmp_path, channel)
    await chat.send("/gastos")
    await chat.press("gas_new")

    unknown = await chat.send("Taxi Lima")
    name = await chat.press(_button(unknown, "Sin RUC"))
    ruc = await chat.press(_button(name, "Volver"))
    proof = await chat.press(_button(ruc, "Volver"))

    assert [r.rule_id for r in name] == ["GA-028"]
    assert [r.rule_id for r in ruc] == ["GA-006"]
    assert [r.rule_id for r in proof] == ["GA-002"]


@pytest.mark.parametrize("channel", CHANNELS)
async def test_volver_from_the_category_question_of_a_typed_name_returns_to_the_proof(
    db_pool: Pool, tmp_path: Path, channel: Channel
) -> None:
    """R-K46: a vendor saved at GA-028 is not asked again; "Volver" on GA-007 opens GA-002."""
    chat = _chat(db_pool, tmp_path, channel)
    await chat.send("/gastos")
    await chat.press("gas_new")
    unknown = await chat.send("Taxi Lima")
    await chat.press(_button(unknown, "Sin RUC"))

    categories = await chat.send("Taxi Lima")
    back = await chat.press(_button(categories, "Volver"))

    assert [r.rule_id for r in categories] == ["GA-007"]
    assert [r.rule_id for r in back] == ["GA-002"]
    async with db_pool.connection() as conn:
        cur = await conn.execute("SELECT count(*) FROM catalog_parties WHERE short_name = 'Taxi Lima'")
        assert await cur.fetchall() == [(1,)]


@pytest.mark.parametrize("channel", CHANNELS)
async def test_volver_from_a_new_payee_offer_lists_the_payees_again(
    db_pool: Pool, tmp_path: Path, channel: Channel
) -> None:
    """R-K46: "Ninguno" -> GA-006, "Volver" searches and lists GA-029 again without taking a party."""
    async with db_pool.connection() as conn:
        await add_party(conn, "Grifo Sur Norte")
    chat = _chat(db_pool, tmp_path, channel)
    await chat.send("/gastos")
    await chat.press("gas_new")

    listed = await chat.send("Grifo Sur")
    offered = await chat.press(_button(listed, "Ninguno"))
    again = await chat.press(_button(offered, "Volver"))

    assert [r.rule_id for r in listed] == ["GA-029"]
    assert [r.rule_id for r in offered] == ["GA-006"]
    assert [r.rule_id for r in again] == ["GA-029"]
    assert "Grifo Sur Norte" in [b.title for b in again[-1].buttons]
    assert [b.title for b in again[-1].buttons][-1] == "Volver"


@pytest.mark.parametrize("channel", CHANNELS)
async def test_volver_on_an_empty_ga029_after_ninguno_returns_to_the_proof(
    db_pool: Pool, tmp_path: Path, channel: Channel
) -> None:
    """R-K46: "Ninguno" -> GA-006, then the listed party is hidden and "Volver" twice ends at GA-002."""
    async with db_pool.connection() as conn:
        party = await add_party(conn, "Grifo Sur Norte")
    chat = _chat(db_pool, tmp_path, channel)
    await chat.send("/gastos")
    await chat.press("gas_new")

    listed = await chat.send("Grifo Sur")
    offered = await chat.press(_button(listed, "Ninguno"))
    async with db_pool.connection() as conn:
        await conn.execute("UPDATE catalog_parties SET hidden_at = now() WHERE id = %s", (party,))
    empty = await chat.press(_button(offered, "Volver"))
    back = await chat.press(_button(empty, "Volver"))

    assert [r.rule_id for r in listed] == ["GA-029"]
    assert [r.rule_id for r in offered] == ["GA-006"]
    assert [r.rule_id for r in empty] == ["GA-029"]
    assert [b.title for b in empty[-1].buttons] == ["Ninguno", "Volver"]
    assert [r.rule_id for r in back] == ["GA-002"]


@pytest.mark.parametrize("channel", CHANNELS)
async def test_an_old_volver_after_the_category_creates_the_expense_opens_the_menu(
    db_pool: Pool, tmp_path: Path, channel: Channel
) -> None:
    """R-K46: an old "Volver" from GA-003 after the press creates the expense opens GA-001 once."""
    chat = _chat(db_pool, tmp_path, channel)
    unknown = await _send_proof(chat)
    categories = await chat.send(RUC)
    old_back = _button(categories, "Volver")
    done = await chat.press(_button(categories, "Combustible"))
    home = await chat.press(old_back)

    assert [r.rule_id for r in unknown] == ["GA-006"]
    assert [r.rule_id for r in categories] == ["GA-003"]
    assert [r.rule_id for r in done] == ["GA-008"]
    assert [r.rule_id for r in home] == ["GA-001"]
    assert await _count(db_pool, "expenses_expenses") == 1
    assert await _count(db_pool, "expenses_book_rows") == 1


@pytest.mark.parametrize("channel", CHANNELS)
async def test_volver_from_the_category_of_a_new_payee_shows_ga029_not_ga028(
    db_pool: Pool, tmp_path: Path, channel: Channel
) -> None:
    """R-K46: GA-029 "Ninguno" -> "Sin RUC" -> GA-028 -> name -> category -> "Volver" shows GA-029."""
    async with db_pool.connection() as conn:
        await add_party(conn, "Grifo Sur Norte")
    chat = _chat(db_pool, tmp_path, channel)
    await chat.send("/gastos")
    await chat.press("gas_new")

    listed = await chat.send("Grifo Sur")
    offered = await chat.press(_button(listed, "Ninguno"))
    asked = await chat.press(_button(offered, "Sin RUC"))
    categories = await chat.send("Grifo Sur")
    back = await chat.press(_button(categories, "Volver"))

    assert [r.rule_id for r in listed] == ["GA-029"]
    assert [r.rule_id for r in offered] == ["GA-006"]
    assert [r.rule_id for r in asked] == ["GA-028"]
    assert [r.rule_id for r in categories] == ["GA-007"]
    assert [r.rule_id for r in back] == ["GA-029"]


@pytest.mark.parametrize("channel", CHANNELS)
async def test_volver_from_the_category_of_a_vendor_created_by_ruc_does_not_show_ga006(
    db_pool: Pool, tmp_path: Path, channel: Channel
) -> None:
    """R-K46: a RUC typed at GA-006 creates the vendor; "Volver" from GA-003 does not reopen GA-006."""
    chat = _chat(db_pool, tmp_path, channel)
    unknown = await _send_proof(chat)
    categories = await chat.send(RUC)
    back = await chat.press(_button(categories, "Volver"))

    assert [r.rule_id for r in unknown] == ["GA-006"]
    assert [r.rule_id for r in categories] == ["GA-003"]
    assert "GA-006" not in [r.rule_id for r in back]


@pytest.mark.parametrize("channel", CHANNELS)
async def test_volver_from_the_category_question_of_an_unpaid_expense_returns_to_the_proof(
    db_pool: Pool, tmp_path: Path, channel: Channel
) -> None:
    """R-K46: "Volver" on GA-007 of a known payee reopens GA-002."""
    await _known_payee(db_pool)
    chat = _chat(db_pool, tmp_path, channel)
    await chat.send("/gastos")
    await chat.press("gas_new")

    asked = await chat.send("grifo sur")
    back = await chat.press(_button(asked, "Volver"))

    assert [r.rule_id for r in asked] == ["GA-007"]
    assert [r.rule_id for r in back] == ["GA-002"]


# --- R-G75: "¿Es otro pago de un gasto que ya existe?" ---


async def _own_question(
    pool: Pool, tmp_path: Path, channel: Channel, *, open_before: int = 1
) -> tuple[CatalogChat, Replies]:
    """Send a proof of a payee that already has ``open_before`` open expenses waiting for their invoice."""
    for _ in range(open_before):
        await _known_payee(pool, waiting=True)
    chat = _chat(pool, tmp_path, channel)
    return chat, await _send_proof(chat)


@pytest.mark.parametrize("channel", CHANNELS)
async def test_the_payee_with_an_open_expense_is_asked_if_it_is_another_payment(
    db_pool: Pool, tmp_path: Path, channel: Channel
) -> None:
    """R-G75: one choice per open expense and "No, es otro gasto"; nothing is saved yet."""
    _, asked = await _own_question(db_pool, tmp_path, channel, open_before=2)

    assert asked[-1].rule_id == "GA-705"
    assert [b.title for b in asked[-1].buttons[:2]] == ["G-2026-01-02", "G-2026-01-01"]
    assert [b.title for b in asked[-1].buttons[2:]] == ["No, es otro gasto", "Volver"]
    assert await _count(db_pool, "expenses_expenses") == 2


@pytest.mark.parametrize("channel", CHANNELS)
async def test_si_adds_the_payment_to_that_expense_and_opens_none(
    db_pool: Pool, tmp_path: Path, channel: Channel
) -> None:
    """R-G75, R-G14: "Registrar pago" on the expense picked; its card follows."""
    chat, asked = await _own_question(db_pool, tmp_path, channel)

    done = await chat.press(asked[-1].buttons[0].id)

    assert done.texts_with("GA-015")
    assert done[-1].rule_id == "GA-009"
    assert await _count(db_pool, "expenses_expenses") == 1
    assert await _count(db_pool, "expenses_payments") == 1


@pytest.mark.parametrize("channel", CHANNELS)
async def test_no_continues_as_a_new_expense_and_is_not_asked_again(
    db_pool: Pool, tmp_path: Path, channel: Channel
) -> None:
    """R-G75: "No, es otro gasto" goes on to the category; the draft remembers it asked."""
    chat, asked = await _own_question(db_pool, tmp_path, channel)

    after_no = await chat.press(_button(asked, "No, es otro gasto"))

    assert after_no[-1].rule_id == "GA-003"
    _, draft = await _focus(db_pool, chat)
    assert draft["own_asked"] is True


@pytest.mark.parametrize("channel", CHANNELS)
async def test_an_old_button_of_the_question_shows_the_question_again(
    db_pool: Pool, tmp_path: Path, channel: Channel
) -> None:
    """R-C22: a press of an older question's button changes nothing."""
    chat, asked = await _own_question(db_pool, tmp_path, channel)
    pick = asked[-1].buttons[0].id
    await chat.press(_button(asked, "No, es otro gasto"))

    again = await chat.press(pick)

    assert await _count(db_pool, "expenses_payments") == 0
    assert again[-1].rule_id != "GA-015"


@pytest.mark.parametrize("channel", CHANNELS)
async def test_a_payee_with_no_expense_waiting_is_not_asked(
    db_pool: Pool, tmp_path: Path, channel: Channel
) -> None:
    """R-G75: nothing to join, the flow is as before."""
    chat = _chat(db_pool, tmp_path, channel)

    asked = await _send_proof(chat)

    assert all(r.rule_id != "GA-705" for r in asked)


@pytest.mark.parametrize("channel", CHANNELS)
async def test_an_amount_read_among_several_is_asked_for_a_yes(
    db_pool: Pool, tmp_path: Path, channel: Channel
) -> None:
    """R-G4, E-D885: GA-731 shows the amount read, with "Sí"; nothing is saved."""
    chat = _chat(db_pool, tmp_path, channel, _Setup(text=FEE_TEXT))

    asked = await _send_proof(chat)

    assert asked.texts_with("GA-731") == [
        "Gastos\nLa constancia muestra más de un monto. Leí S/ 1,200.00. "
        'Si eso se pagó, toca "Sí". Si no, escribe el monto que se pagó.'
    ]
    assert [b.title for b in asked[-1].buttons] == ["Sí", "Volver"]
    step, _ = await _focus(db_pool, chat)
    assert step == "nuevo_monto"
    assert await _expense_rows(db_pool) == 0


@pytest.mark.parametrize("channel", CHANNELS)
async def test_yes_keeps_the_amount_read_among_several(
    db_pool: Pool, tmp_path: Path, channel: Channel
) -> None:
    """R-G4, E-D885: "Sí" goes on to the payee with the amount read."""
    chat = _chat(db_pool, tmp_path, channel, _Setup(text=FEE_TEXT))

    asked = await _send_proof(chat)
    await chat.press(_button(asked, "Sí"))

    step, draft = await _focus(db_pool, chat)
    assert step == "nuevo_ruc"
    assert (draft["amount"], draft["currency"], draft["confirm"]) == ("1200.00", "PEN", False)


@pytest.mark.parametrize(
    ("typed", "amount", "currency"),
    [("1,203.50", "1203.50", "PEN"), ("S/ 1,203.50", "1203.50", "PEN"), ("USD 21.20", "21.20", "USD")],
)
async def test_an_amount_typed_at_the_question_replaces_the_one_read(
    db_pool: Pool, tmp_path: Path, typed: str, amount: str, currency: str
) -> None:
    """R-G4, E-D885: the typed amount goes on with no second question; a bare one keeps the proof's currency."""
    chat = _chat(db_pool, tmp_path, "telegram", _Setup(text=FEE_TEXT))

    await _send_proof(chat)
    await chat.send(typed)

    step, draft = await _focus(db_pool, chat)
    assert step == "nuevo_ruc"
    assert (draft["amount"], draft["currency"], draft["confirm"]) == (amount, currency, False)


async def test_a_dollar_proof_keeps_its_currency_for_an_amount_typed_bare(
    db_pool: Pool, tmp_path: Path
) -> None:
    """E-D885: the live case. US$ 20.00 read from a receipt of US$ 21.20; "21.20" typed stays in dollars."""
    receipt = "Total excluding tax $20.00\nTax $1.20\nTotal $21.20\nFecha: 14/11/2026\nPara: DEEP"
    chat = _chat(db_pool, tmp_path, "telegram", _Setup(text=receipt))

    asked = await _send_proof(chat)
    await chat.send("21.20")

    assert "Leí USD 20.00." in asked[-1].text
    _, draft = await _focus(db_pool, chat)
    assert (draft["amount"], draft["currency"]) == ("21.20", "USD")


async def test_the_amount_question_comes_after_an_unread_date(db_pool: Pool, tmp_path: Path) -> None:
    """R-G4, E-D885: the live order. The date is asked first (GA-004), then the amount is shown (GA-731)."""
    text = "Monto: S/ 1,200.00\nComisión: S/ 3.50\nPara: GRIFO SUR"
    chat = _chat(db_pool, tmp_path, "telegram", _Setup(text=text))

    day = await _send_proof(chat)
    amount = await chat.send("14/11/2026")

    assert [r.rule_id for r in day] == ["GA-004"]
    assert [r.rule_id for r in amount] == ["GA-731"]


async def test_an_answered_amount_question_does_not_answer_twice(db_pool: Pool, tmp_path: Path) -> None:
    """R-C22: a second press of "Sí" shows the open question and changes nothing."""
    chat = _chat(db_pool, tmp_path, "telegram", _Setup(text=FEE_TEXT))

    asked = await _send_proof(chat)
    await chat.press(_button(asked, "Sí"))
    before = await _focus(db_pool, chat)
    await chat.press(_button(asked, "Sí"))

    assert await _focus(db_pool, chat) == before
    assert before[1]["amount"] == "1200.00"


async def test_text_that_is_no_amount_asks_the_amount_question_again(db_pool: Pool, tmp_path: Path) -> None:
    """R-G4, E-D885: text that does not read as an amount gets GA-731 again and keeps the amount read."""
    chat = _chat(db_pool, tmp_path, "telegram", _Setup(text=FEE_TEXT))

    await _send_proof(chat)
    again = await chat.send("no sé")

    assert [r.rule_id for r in again] == ["GA-731"]
    step, draft = await _focus(db_pool, chat)
    assert (step, draft["amount"]) == ("nuevo_monto", "1200.00")


async def test_volver_after_the_amount_question_asks_it_again(db_pool: Pool, tmp_path: Path) -> None:
    """R-K46: "Volver" after a typed amount reopens GA-731 with the amount read: the answer can be changed."""
    chat = _chat(db_pool, tmp_path, "telegram", _Setup(text=FEE_TEXT))

    await _send_proof(chat)
    payee = await chat.send("1,203.50")
    back = await chat.press(_button(payee, "Volver"))

    assert [r.rule_id for r in back] == ["GA-731"]
    assert "Leí S/ 1,200.00." in back[-1].text
    step, _ = await _focus(db_pool, chat)
    assert step == "nuevo_monto"
