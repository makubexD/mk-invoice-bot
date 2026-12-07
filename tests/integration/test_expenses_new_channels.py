""" "Nuevo gasto" on both channels, against real Postgres (R-G4, E-D045, D6)."""

from __future__ import annotations

from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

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
from integration.expenses_db import clear_expenses
from integration.expenses_fakes import FakeFolders, FakeMedia, FakeReader, FakeSheet
from invoicebot.kernel import store
from invoicebot.kernel.files import FileText
from invoicebot.kernel.wiring import ModuleDeps
from invoicebot.modules import AVAILABLE

pytestmark = pytest.mark.asyncio(loop_scope="session")

Pool = AsyncConnectionPool[AsyncConnection[Any]]

FACTORIES = {name: AVAILABLE[name] for name in ("admin", "catalog", "expenses")}
SETTINGS = {"facturas_folder_id": "root", "book": {"spreadsheet_id": "s", "tab": "2026"}}
PROOF = b"proof"
PROOF_TEXT = "Monto: S/ 1,200.00\nFecha: 14/11/2026\nPara: GRIFO SUR"
NO_DATE_TEXT = "Monto: S/ 1,200.00\nPara: GRIFO SUR"


@pytest_asyncio.fixture(autouse=True, loop_scope="session")
async def _no_expenses(db_pool: Pool) -> AsyncIterator[None]:
    """Expenses point at catalog parties, so they go before and after each test."""
    async with db_pool.connection() as conn:
        await clear_expenses(conn)
    yield
    async with db_pool.connection() as conn:
        await clear_expenses(conn)


def _chat(
    pool: Pool,
    tmp_path: Path,
    channel: Channel,
    *,
    text: str | None = PROOF_TEXT,
    media: FakeMedia | None = None,
    sender: str = OWNER,
) -> CatalogChat:
    """A chat whose reader maps the proof to ``text``; no reader at all when it is None."""
    deps = ModuleDeps(
        sunat=catalog_fake_sunat(),
        company_ruc=COMPANY_RUC,
        folders=FakeFolders("root"),
        sheets=FakeSheet(),
        reader=None if text is None else FakeReader({PROOF: FileText(text)}),
        media=media or FakeMedia(),
        data_dir=tmp_path,
    )
    chat = CatalogChat(pool, tmp_path, channel, factories=FACTORIES, deps=deps, sender=sender)
    chat.erp_modules = {"expenses": SETTINGS}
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
async def test_a_fully_read_proof_goes_to_the_payee_unsaved(
    db_pool: Pool, tmp_path: Path, channel: Channel
) -> None:
    """R-G4, D6: every field is kept in the focus and nothing is saved yet."""
    chat = _chat(db_pool, tmp_path, channel)

    await _send_proof(chat)

    step, draft = await _focus(db_pool, chat)
    assert step == "nuevo_destinatario"
    assert (draft["amount"], draft["currency"]) == ("1200.00", "PEN")
    assert (draft["paid_on"], draft["payee"]) == ("2026-11-14", "GRIFO SUR")
    assert draft["proof"]["channel"] == channel
    assert await _expense_rows(db_pool) == 0


@pytest.mark.parametrize("channel", CHANNELS)
async def test_an_unread_date_is_asked_until_it_reads(
    db_pool: Pool, tmp_path: Path, channel: Channel
) -> None:
    """E-D045: GA-004 for the date; an answer that is no date asks again."""
    chat = _chat(db_pool, tmp_path, channel, text=NO_DATE_TEXT)

    asked = await _send_proof(chat)
    again = await chat.send("ayer")
    await chat.send("14/11/2026")

    question = "Gastos\nNo pude leer la fecha en la constancia. Escríbelo."
    assert asked.texts_with("GA-004") == [question]
    assert again.texts_with("GA-004") == [question]
    step, draft = await _focus(db_pool, chat)
    assert (step, draft["paid_on"]) == ("nuevo_destinatario", "2026-11-14")


@pytest.mark.parametrize("channel", CHANNELS)
async def test_without_a_reader_every_field_is_asked(db_pool: Pool, tmp_path: Path, channel: Channel) -> None:
    """E-D045: amount, date, then payee."""
    chat = _chat(db_pool, tmp_path, channel, text=None)

    amount = await _send_proof(chat)
    day = await chat.send("S/ 1,200.50")
    payee = await chat.send("14/11")

    assert "el monto" in amount[-1].text
    assert "la fecha" in day[-1].text
    assert "a quién se pagó" in payee[-1].text
    await chat.send("Grifo Sur")
    step, draft = await _focus(db_pool, chat)
    assert step == "nuevo_destinatario"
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
        "nuevo_destinatario",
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
    chat = _chat(db_pool, tmp_path, channel, media=media)
    media.fail(refused=refused)

    replies = await _send_proof(chat)

    assert [r.rule_id for r in replies] == [rule_id]


@pytest.mark.parametrize("channel", CHANNELS)
async def test_a_database_person_has_the_same_flow(db_pool: Pool, tmp_path: Path, channel: Channel) -> None:
    """R-G23: ``gastos`` is enough."""
    chat = _chat(db_pool, tmp_path, channel, sender=DB_CHATTER)

    await _send_proof(chat)

    step, _ = await _focus(db_pool, chat)
    assert step == "nuevo_destinatario"


@pytest.mark.parametrize("channel", CHANNELS)
async def test_a_photo_at_a_question_gets_the_file_question(
    db_pool: Pool, tmp_path: Path, channel: Channel
) -> None:
    """R-G26: a field's question takes no file, and there is no record to attach to."""
    chat = _chat(db_pool, tmp_path, channel, text=NO_DATE_TEXT)
    await _send_proof(chat)

    replies = await chat.send_file("other.jpg", "image/jpeg", b"other")

    assert [r.rule_id for r in replies] == ["K-010"]
