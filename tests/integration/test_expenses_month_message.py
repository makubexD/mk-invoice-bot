"""GA-023 and "Ver los {n}", on both channels, with a fake Drive and sheet (R-G19, R-G23)."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Sequence
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
import pytest_asyncio

from integration.catalog_chat import (  # noqa: F401  clean_catalog_chat is autouse once imported
    CHANNELS,
    DB_CHATTER,
    OWNER,
    CatalogChat,
    clean_catalog_chat,
)
from integration.catalog_db import COMPANY_RUC, catalog_fake_sunat
from integration.expenses_db import change_text, clear_expenses
from integration.expenses_fakes import SETTINGS, FakeFolders, FakeMedia, FakeReader, FakeSheet
from integration.test_expenses_after import Pool, _World
from integration.test_expenses_channels import FACTORIES, _expense
from invoicebot.channels.base import Channel, OutboundMessage
from invoicebot.kernel.config import ErpConfig
from invoicebot.kernel.pdf_unlock import UnlockedPdf
from invoicebot.kernel.storage import StorageRefused
from invoicebot.kernel.store import revoke
from invoicebot.kernel.texts import merge
from invoicebot.kernel.texts_es import KERNEL
from invoicebot.kernel.wiring import ModuleDeps
from invoicebot.modules import AVAILABLE
from invoicebot.modules.bank import api as bank_api
from invoicebot.modules.bank import store as bank_store
from invoicebot.modules.bank.texts_es import BANK, BANK_LINE_MISSING
from invoicebot.modules.expenses import book_owner, month_check, month_message
from invoicebot.modules.expenses.settings import BookSettings
from invoicebot.modules.expenses.texts_es import EXPENSES

pytestmark = pytest.mark.asyncio(loop_scope="session")

_ROOT = SETTINGS["facturas_folder_id"]
_MONTH = f"{_ROOT}/2026/11/Compras - Pagos"
_ACCOUNT: dict[str, Any] = {
    "code": "BA-PEN",
    "name": "Banco A",
    "currency": "PEN",
    "last4": "1234",
    "bank_folder": "Banco A",
    "currency_folder": "Soles",
    "format": "range",
    "first_month": "2026-09",
    "sheet_code": "BCA",
}
_BANK: dict[str, Any] = {"statements_folder_id": "root", "accounts": [_ACCOUNT]}
_ERP_WITH_BANK = ErpConfig(enabled=("expenses", "bank"), modules={"expenses": SETTINGS, "bank": _BANK})


@pytest_asyncio.fixture(autouse=True, loop_scope="session")
async def _no_expenses(db_pool: Pool) -> AsyncIterator[None]:
    async with db_pool.connection() as conn:
        await clear_expenses(conn)
    yield
    async with db_pool.connection() as conn:
        await clear_expenses(conn)


class _OnDay:
    """The kernel's task context, with the clock on a chosen day of December 2026."""

    def __init__(self, task: Any, day: int, hour: int = 15) -> None:
        self._task = task
        self._now = datetime(2026, 12, day, hour, 0, tzinfo=UTC)

    def now(self) -> datetime:
        return self._now

    def __getattr__(self, name: str) -> Any:
        return getattr(self._task, name)


class _Unlocker:
    """The PDF unlocker the month-check tests never call."""

    async def unlock(self, data: bytes, password_names: Sequence[str]) -> UnlockedPdf:
        raise AssertionError("no statement is read here")


def _chat(
    pool: Pool,
    tmp_path: Path,
    channel: Channel,
    folders: FakeFolders,
    sender: str = OWNER,
    sheet: FakeSheet | None = None,
) -> CatalogChat:
    deps = ModuleDeps(
        sunat=catalog_fake_sunat(),
        company_ruc=COMPANY_RUC,
        folders=folders,
        sheets=sheet or FakeSheet(),
        reader=FakeReader({}),
        media=FakeMedia(),
        data_dir=tmp_path,
        pdf_unlocker=_Unlocker(),
    )
    chat = CatalogChat(pool, tmp_path, channel, factories=FACTORIES, deps=deps, sender=sender)
    chat.erp_modules = {"expenses": SETTINGS}
    return chat


def _bank_chat(pool: Pool, tmp_path: Path, channel: Channel, folders: FakeFolders) -> CatalogChat:
    """A chat with expenses and bank enabled."""
    chat = _chat(pool, tmp_path, channel, folders)
    chat.add_module("bank", AVAILABLE["bank"])
    chat.erp_modules["bank"] = _BANK
    return chat


async def _daily(chat: CatalogChat, day: int) -> list[OutboundMessage]:
    """Run the module's own daily task on ``day`` and return the GA-023 it queued."""
    await chat.ready()
    door = chat._intake.front_door  # type: ignore[union-attr]  # ready() builds the intake
    assert door is not None
    [of_the_day] = door.registry.by_name("expenses").daily
    world = _World(chat._pool, Path(), FakeFolders(_ROOT), FakeSheet())
    sent = await world.run(chat, lambda task: of_the_day.run(_OnDay(task, day)))
    return [message for message in sent if message.rule_id == "GA-023"]


@pytest.mark.parametrize("channel", CHANNELS)
async def test_the_check_is_sent_once_from_its_day(db_pool: Pool, tmp_path: Path, channel: Channel) -> None:
    """R-G19, D7: nothing on day 2; once on day 3, with singular lines and no zero counts."""
    chat = _chat(db_pool, tmp_path, channel, FakeFolders(_ROOT))
    await _expense(db_pool)

    early = await _daily(chat, 2)
    [sent] = await _daily(chat, 3)
    later = await _daily(chat, 5)

    assert early == later == []
    assert sent.text == (
        "Gastos · cierre de noviembre\n"
        "Carpeta y libro de bancos:\n"
        "✓ 0 gastos con su fila\n"
        "✗ 1 gasto sin pago registrado\n"
        "✗ 1 factura pendiente (Grifo Sur)"
    )
    assert [button.title for button in sent.buttons] == ["Ver los 2"]


async def test_a_stored_line_is_in_the_check_on_its_own_line(db_pool: Pool, tmp_path: Path) -> None:
    """R-A3: a stored month-check line shows in the month message with its line break."""
    chat = _chat(db_pool, tmp_path, "telegram", FakeFolders(_ROOT))
    await _expense(db_pool)
    await change_text(chat, "GA-506", "✗ 1 gasto por pagar")

    [sent] = await _daily(chat, 3)

    assert "✓ 0 gastos con su fila\n✗ 1 gasto por pagar\n✗ 1 factura" in sent.text


async def test_a_late_run_still_checks(db_pool: Pool, tmp_path: Path) -> None:
    """D7: a bot stopped on day 3 catches up on day 5; nothing wrong means no button."""
    [sent] = await _daily(_chat(db_pool, tmp_path, "telegram", FakeFolders(_ROOT)), 5)

    assert not sent.buttons


@pytest.mark.parametrize("channel", CHANNELS)
async def test_see_all_pages_every_item(db_pool: Pool, tmp_path: Path, channel: Channel) -> None:
    """R-K45, R-G19, R-K16: eight items, then "Más" and the rest with "Volver", with no focus."""
    folders = FakeFolders(_ROOT)
    chat = _chat(db_pool, tmp_path, channel, folders)
    for number in range(10, 21):
        folders.mkdir(f"{_MONTH}/{number}_Taller")
    [sent] = await _daily(chat, 3)
    [see_all] = sent.buttons

    [first] = await chat.press(see_all.id)
    [more] = first.buttons
    [second] = await chat.press(more.id)
    [back] = second.buttons
    [returned] = await chat.press(back.id)

    assert "✗ 11 gastos sin pago registrado" in sent.text
    assert first.text.count("✗ sin pago: ") == 8
    assert len(first.buttons) <= 10
    assert more.title == "Más"
    assert second.text.count("✗ sin pago: ") == 3
    assert len(second.buttons) <= 10
    assert back.title == "Volver"
    assert returned.text == first.text


async def test_see_all_gives_a_person_without_the_area_nothing(db_pool: Pool, tmp_path: Path) -> None:
    """R-G23: the items are for whoever holds ``gastos``."""
    folders = FakeFolders(_ROOT)
    folders.mkdir(f"{_MONTH}/10_Taller")
    [sent] = await _daily(_chat(db_pool, tmp_path, "telegram", folders), 3)
    outsider = _chat(db_pool, tmp_path, "telegram", folders, sender=DB_CHATTER)
    person = await outsider.ready()
    async with db_pool.connection() as conn:
        await revoke(conn, person, "gastos")

    replies = await outsider.press(sent.buttons[0].id)

    assert [message for message in replies if message.rule_id == "GA-037"] == []


_TEXTS = merge([KERNEL, BANK, EXPENSES])
_GA_023 = _TEXTS["GA-023"]


def _long_bank_lines(count: int) -> tuple[bank_api.BankLine, ...]:
    """Bank lines of about 100 characters, to fill the message."""
    return tuple(
        bank_api.BankLine(str(n), False, BANK_LINE_MISSING, {"title": f"Banco {n}: {'x' * 62}"})
        for n in range(count)
    )


def _findings(**changed: Any) -> month_check.Findings:
    empty: dict[str, Any] = dict.fromkeys(
        (
            "unpaid",
            "rows_without_folder",
            "missing_invoices",
            "shared_numbers",
            "pending_with_pdf",
            "overpaid",
            "bank",
            "photo_numbers",
        ),
        (),
    )
    return month_check.Findings(ok=1, **{**empty, **changed})


async def test_the_counts_take_their_plural() -> None:
    """R-G19, spec §4: plural lines, and each vendor named once."""
    values = month_message.text_values(
        _findings(
            rows_without_folder=("(01_A)", "(02_B)"),
            missing_invoices=(("G-1", "Grifo Sur"), ("G-2", "Grifo Sur")),
        ),
        "cierre de noviembre",
        _TEXTS,
    )

    assert values["ok"] == "1 gasto con su fila"
    assert values["count_lines"] == "\n✗ 2 pagos sin carpeta\n✗ 2 facturas pendientes (Grifo Sur)"


async def test_a_missing_invoice_with_its_photo_has_its_own_line() -> None:
    """R-G19, D260: GA-714 names the photo, and the vendor list of the count line stays plain."""
    found = _findings(missing_invoices=(("G-1", "Grifo Sur"), ("G-2", "Grifo Sur")), photo_numbers=("G-2",))

    lines = month_message.item_lines(found, _TEXTS)

    assert lines == [
        "✗ factura pendiente: G-1 · Grifo Sur",
        "✗ factura pendiente, con su foto y sin PDF: G-2 · Grifo Sur",
    ]
    assert month_message.text_values(found, "cierre", _TEXTS)["count_lines"].endswith("(Grifo Sur)")


async def test_a_long_message_gives_up_other_lines() -> None:
    """R-G19, R-K16: at most 1024 characters, ending the other lines in "y {n} más"; every item stays."""
    bank = _long_bank_lines(6)
    found = _findings(pending_with_pdf=tuple(f"{n}_{'Proveedor ' * 8}" for n in range(12)), bank=bank)

    values = month_message.text_values(found, "cierre de noviembre", _TEXTS)
    text = "Gastos · cierre de noviembre\nCarpeta y libro de bancos:\n✓ " + "".join(
        values[name] for name in ("ok", "count_lines", "other_lines", "bank_lines")
    )

    assert len(text) <= 1024
    hidden = 12 - values["other_lines"].count("\n✗ ")
    assert hidden > 3
    assert values["other_lines"].endswith(f"\ny {hidden} más")
    assert len(month_message.item_lines(found, _TEXTS)) == 18


async def test_a_longer_changed_text_takes_the_room_from_the_other_lines() -> None:
    """R-A3, R-A8: the room is measured on the GA-023 in use, so the message still fits."""
    bank = _long_bank_lines(5)
    found = _findings(pending_with_pdf=tuple(f"{n}_{'Proveedor ' * 8}" for n in range(12)), bank=bank)
    longer = "Revisa esto: " + "x" * 200 + _GA_023

    changed = {**_TEXTS, "GA-023": longer}
    values = month_message.text_values(found, "cierre de noviembre", changed)

    usual = month_message.text_values(found, "cierre de noviembre", _TEXTS)
    assert len("Gastos · cierre de noviembre\n" + longer.format(**values)) <= 1024
    assert len(values["other_lines"]) < len(usual["other_lines"])


def test_a_changed_bank_line_shows_in_the_month_message() -> None:
    """R-A3, R-G34: Gastos renders the bank's line with the effective text."""
    line = bank_api.BankLine("BA-PEN", False, BANK_LINE_MISSING, {"title": "Banco A · PEN"})
    changed = {**_TEXTS, BANK_LINE_MISSING: "✗ {title}: sin estado."}

    values = month_message.text_values(_findings(bank=(line,)), "cierre de noviembre", changed)

    assert values["bank_lines"] == "\n✗ Banco A · PEN: sin estado."


_BOOK = SETTINGS["book"]["spreadsheet_id"]


async def _book_row(pool: Pool, sheet: FakeSheet, tab: str, out: str) -> None:
    """A November payment of ``out`` soles held in the database and written in ``tab`` of the old book."""
    sheet.seed(_BOOK, tab, 7, ["BCA", "20/11/2026", "Peaje", None, Decimal(out)])
    async with pool.connection() as conn:
        await conn.execute(
            "INSERT INTO expenses_book_rows (origin, idem_key, sheet_code, row_date, date_text, concept, "
            "out_pen, state, sheet_row, spreadsheet_id, tab) "
            "VALUES ('owner', %s, 'BCA', '2026-11-20', '20/11/2026', 'Peaje', %s, 'present', 7, %s, %s)",
            (uuid4().hex, Decimal(out), _BOOK, tab),
        )


async def _books(pool: Pool, tmp_path: Path, sheet: FakeSheet, **settings: Any) -> tuple[str, Any]:
    """Run the check and return the message and what was saved of the two books."""
    chat = _chat(pool, tmp_path, "telegram", FakeFolders(_ROOT), sheet=sheet)
    bank = settings.pop("bank", None)
    chat.erp_modules = {"expenses": SETTINGS | settings} | ({"bank": bank} if bank else {})
    [sent] = await _daily(chat, 3)
    async with pool.connection() as conn:
        row = await (await conn.execute("SELECT result FROM expenses_checks")).fetchone()
    assert row is not None
    return sent.text, row[0].get("books")


@pytest.mark.parametrize("tab", ["2026", "2025"])
async def test_matching_books_are_said_and_saved(db_pool: Pool, tmp_path: Path, tab: str) -> None:
    """R-G38, E-D265: a month held in a tab the book has moved on from still matches."""
    sheet = FakeSheet()
    await _book_row(db_pool, sheet, tab, "10.00")

    text, books = await _books(db_pool, tmp_path, sheet, generated_book="generated-file")

    assert text.endswith("\nLibro antiguo y libro nuevo: coinciden en todos los bancos y monedas")
    assert books == {"match": True}


async def test_a_formula_cells_float_noise_is_no_difference(db_pool: Pool, tmp_path: Path) -> None:
    """R-G38: the old book's amounts are rounded as the database stores them."""
    sheet = FakeSheet()
    await _book_row(db_pool, sheet, "2025", "300.30")
    sheet.seed(_BOOK, "2025", 7, ["BCA", "20/11/2026", "Peaje", None, Decimal("300.29999999999995")])

    _, books = await _books(db_pool, tmp_path, sheet, generated_book="generated-file")

    assert books == {"match": True}


async def test_a_differing_pair_is_named_with_the_amount(db_pool: Pool, tmp_path: Path) -> None:
    """R-G38, E-D265: an older tab is read fresh, so a row changed there by hand shows."""
    sheet = FakeSheet()
    await _book_row(db_pool, sheet, "2025", "10.00")
    sheet.seed(_BOOK, "2025", 7, ["BCA", "20/11/2026", "Peaje", None, Decimal("22.50")])

    text, books = await _books(db_pool, tmp_path, sheet, generated_book="generated-file")

    assert text.endswith("\nLibro antiguo y libro nuevo: difieren en BCA · PEN (S/ 12.50)")
    assert books == {"match": False}


async def test_a_differing_pair_of_an_account_is_named_by_its_title(db_pool: Pool, tmp_path: Path) -> None:
    """R-G38: GA-030 names a configured account as the bank lines do."""
    sheet = FakeSheet()
    await _book_row(db_pool, sheet, "2025", "10.00")
    sheet.seed(_BOOK, "2025", 7, ["BCA", "20/11/2026", "Peaje", None, Decimal("22.50")])
    account = {"code": "a", "name": "Banco A", "currency": "PEN", "sheet_code": "BCA"}

    text, _ = await _books(
        db_pool, tmp_path, sheet, generated_book="generated-file", bank={"accounts": [account]}
    )

    assert "Libro antiguo y libro nuevo: difieren en Banco A · PEN (S/ 12.50)" in text


async def test_without_a_generated_book_there_is_no_line(db_pool: Pool, tmp_path: Path) -> None:
    """E-D265: nothing is compared or saved before the generated book is set up."""
    sheet = FakeSheet()
    await _book_row(db_pool, sheet, "2026", "10.00")

    text, books = await _books(db_pool, tmp_path, sheet)

    assert "Libro antiguo" not in text
    assert books is None


async def test_an_archived_old_book_has_no_line_or_saved_books(db_pool: Pool, tmp_path: Path) -> None:
    """E-D803: with the old book archived, GA-030 is not sent and no "books" key is saved."""
    sheet = FakeSheet()
    await _book_row(db_pool, sheet, "2026", "10.00")
    book = BookSettings.model_validate(SETTINGS["book"]).model_copy(update={"old_book_archived": True})

    text, books = await _books(
        db_pool, tmp_path, sheet, generated_book="generated-file", book=book.model_dump()
    )

    assert "Libro antiguo" not in text
    assert books is None
    async with db_pool.connection() as conn:
        row = await (await conn.execute("SELECT result FROM expenses_checks")).fetchone()
    assert row is not None
    assert "books" not in row[0]


async def test_an_unarchived_old_book_still_has_the_line(db_pool: Pool, tmp_path: Path) -> None:
    """E-D803: with the old book not archived and a generated book set, GA-030 is sent and saved."""
    sheet = FakeSheet()
    await _book_row(db_pool, sheet, "2026", "10.00")
    book = BookSettings.model_validate(SETTINGS["book"]).model_copy(update={"old_book_archived": False})

    text, books = await _books(
        db_pool, tmp_path, sheet, generated_book="generated-file", book=book.model_dump()
    )

    assert text.endswith("\nLibro antiguo y libro nuevo: coinciden en todos los bancos y monedas")
    assert books == {"match": True}


async def test_an_unread_book_fails_the_daily_run(
    db_pool: Pool, tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    """R-G19, BR-O06: nothing is checked and the run says so, to try again the next day."""
    sheet = FakeSheet()
    sheet.fail("read")
    chat = _chat(db_pool, tmp_path, "telegram", FakeFolders(_ROOT), sheet=sheet)

    await _daily(chat, 3)

    assert "TaskDegraded" in {getattr(r, "error_type", None) for r in caplog.records}


async def test_a_refused_old_book_sends_the_check_and_fails_the_run(
    db_pool: Pool, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """R-G38, BR-O06: the check is saved without the books line, and the run says the book is refused."""
    sheet = FakeSheet()
    await _book_row(db_pool, sheet, "2025", "10.00")
    monkeypatch.setattr(book_owner, "read_money", AsyncMock(side_effect=StorageRefused("no")))
    chat = _chat(db_pool, tmp_path, "telegram", FakeFolders(_ROOT), sheet=sheet)
    chat.erp_modules = {"expenses": SETTINGS | {"generated_book": "generated-file"}}

    await _daily(chat, 3)

    assert "TaskDegraded" in {getattr(r, "error_type", None) for r in caplog.records}

    async with db_pool.connection() as conn:
        cur = await conn.execute("SELECT count(*) FROM expenses_checks")
        assert await cur.fetchone() == (1,)


async def _checks(pool: Pool) -> int:
    """Return how many month checks are saved."""
    async with pool.connection() as conn:
        row = await (await conn.execute("SELECT count(*) FROM expenses_checks")).fetchone()
    assert row is not None
    return int(row[0])


async def _statement(
    pool: Pool,
    code: str = "BA-PEN",
    year: int = 2026,
    month: int = 11,
    *,
    read: bool = False,
    failed: bool = False,
) -> None:
    """File a statement row whose lines are neither read nor failed unless told otherwise."""
    async with pool.connection() as conn:
        await bank_store.record_statement(
            conn,
            account_code=code,
            year=year,
            month=month,
            file_id=f"f-{code}-{year}-{month}",
            file_name="estado.pdf",
            total_in=None,
            total_out=None,
            closing_balance=None,
            filed_by=OWNER,
        )
        if read:
            await conn.execute(
                "UPDATE bank_statements SET lines_read_at = now() "
                "WHERE account_code = %s AND year = %s AND month = %s",
                (code, year, month),
            )
        if failed:
            await conn.execute(
                "UPDATE bank_statements SET lines_failed_at = now() "
                "WHERE account_code = %s AND year = %s AND month = %s",
                (code, year, month),
            )


async def _month_run(chat: CatalogChat, erp: ErpConfig, day: int = 3) -> tuple[bool, list[OutboundMessage]]:
    """Run ``month_message.run`` directly with ``erp`` on ``day``; return its answer and its GA-023."""
    await chat.ready()
    door = chat._intake.front_door  # type: ignore[union-attr]  # ready() builds the intake
    assert door is not None
    world = _World(chat._pool, Path(), FakeFolders(_ROOT), FakeSheet())
    env = await world.env(chat)
    result: list[bool] = []

    async def job(task: Any) -> None:
        result.append(await month_message.run(env, erp, _OnDay(task, day), asyncio.Event()))

    sent = await world.run(chat, job)
    return result[0], [message for message in sent if message.rule_id == "GA-023"]


async def _retry(chat: CatalogChat, day: int, hour: int = 15) -> list[OutboundMessage]:
    """Run the expenses module's ``month_check`` periodic task on ``day`` at ``hour`` UTC."""
    await chat.ready()
    door = chat._intake.front_door  # type: ignore[union-attr]  # ready() builds the intake
    assert door is not None
    [task] = [found for found in door.registry.by_name("expenses").periodic if found.key == "month_check"]
    world = _World(chat._pool, Path(), FakeFolders(_ROOT), FakeSheet())
    sent = await world.run(chat, lambda ctx: task.run(_OnDay(ctx, day, hour)))
    return [message for message in sent if message.rule_id == "GA-023"]


async def test_an_unread_statement_holds_the_check(db_pool: Pool, tmp_path: Path) -> None:
    """R-G19, E-D751: while a configured account's statement has unread lines, nothing is saved or sent."""
    chat = _bank_chat(db_pool, tmp_path, "telegram", FakeFolders(_ROOT))
    await _expense(db_pool)
    await _statement(db_pool)

    checked, sent = await _month_run(chat, _ERP_WITH_BANK)

    assert checked is True
    assert await _checks(db_pool) == 0
    assert sent == []


@pytest.mark.parametrize(("read", "failed"), [(False, True), (True, False)], ids=["failed", "read"])
async def test_a_settled_statement_lets_the_check_run(
    db_pool: Pool, tmp_path: Path, read: bool, failed: bool
) -> None:
    """R-G19, E-D751: lines read or marked failed do not hold the check; it saves and reports as today."""
    chat = _bank_chat(db_pool, tmp_path, "telegram", FakeFolders(_ROOT))
    await _statement(db_pool, read=read, failed=failed)

    checked, sent = await _month_run(chat, _ERP_WITH_BANK)

    assert checked is True
    assert await _checks(db_pool) == 1
    assert len(sent) == 1
    assert sent[0].text.startswith("Gastos · cierre de noviembre")


async def test_an_unread_statement_of_another_month_does_not_block(db_pool: Pool, tmp_path: Path) -> None:
    """R-G19, E-D751: only a statement of the checked month holds the check."""
    chat = _bank_chat(db_pool, tmp_path, "telegram", FakeFolders(_ROOT))
    await _statement(db_pool, month=10)

    checked, sent = await _month_run(chat, _ERP_WITH_BANK)

    assert checked is True
    assert await _checks(db_pool) == 1
    assert len(sent) == 1


async def test_an_unread_statement_of_an_account_not_in_the_settings_does_not_block(
    db_pool: Pool, tmp_path: Path
) -> None:
    """R-G19, E-D751: the backfill skips unlisted accounts, so their statements do not hold the check."""
    chat = _bank_chat(db_pool, tmp_path, "telegram", FakeFolders(_ROOT))
    await _statement(db_pool, code="BA-OTHER")

    checked, sent = await _month_run(chat, _ERP_WITH_BANK)

    assert checked is True
    assert await _checks(db_pool) == 1
    assert len(sent) == 1


async def test_an_unread_statement_does_not_block_with_bank_off(db_pool: Pool, tmp_path: Path) -> None:
    """R-G19, E-D751: with bank off the check runs and saves despite an unread statement."""
    chat = _chat(db_pool, tmp_path, "telegram", FakeFolders(_ROOT))
    await _statement(db_pool)
    erp = ErpConfig(enabled=("expenses",), modules={"expenses": SETTINGS, "bank": _BANK})

    checked, sent = await _month_run(chat, erp)

    assert checked is True
    assert await _checks(db_pool) == 1
    assert len(sent) == 1


async def _read_lines(pool: Pool, code: str = "BA-PEN", year: int = 2026, month: int = 11) -> None:
    """Mark a filed statement's lines as read."""
    async with pool.connection() as conn:
        await conn.execute(
            "UPDATE bank_statements SET lines_read_at = now() "
            "WHERE account_code = %s AND year = %s AND month = %s",
            (code, year, month),
        )


def _degraded_count(caplog: pytest.LogCaptureFixture) -> int:
    return sum(getattr(record, "error_type", None) == "TaskDegraded" for record in caplog.records)


async def test_the_month_check_task_runs_once_the_lines_are_read(db_pool: Pool, tmp_path: Path) -> None:
    """R-G19, E-D751: after the daily run held on an unread statement, the task saves once it is read."""
    chat = _bank_chat(db_pool, tmp_path, "telegram", FakeFolders(_ROOT))
    await _statement(db_pool)

    assert await _daily(chat, 3) == []
    assert await _retry(chat, 3) == []
    assert await _checks(db_pool) == 0

    await _read_lines(db_pool)
    sent = await _retry(chat, 3, 16)

    assert await _checks(db_pool) == 1
    assert len(sent) == 1
    assert sent[0].text.startswith("Gastos · cierre de noviembre")
    assert await _retry(chat, 3, 17) == []
    assert await _checks(db_pool) == 1


async def test_the_month_check_task_does_nothing_without_a_held_check(db_pool: Pool, tmp_path: Path) -> None:
    """R-G19, E-D751: with the lines read and no daily run holding the check, the task saves nothing."""
    chat = _bank_chat(db_pool, tmp_path, "telegram", FakeFolders(_ROOT))
    await _statement(db_pool, read=True)

    sent = await _retry(chat, 3, 15)

    assert sent == []
    assert await _checks(db_pool) == 0


async def test_a_refusing_drive_fails_the_month_check_task_once(
    db_pool: Pool, tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    """R-G19, E-D751: a Drive failure after the lines are read raises once, then waits for the daily run."""
    folders = FakeFolders(_ROOT)
    chat = _bank_chat(db_pool, tmp_path, "telegram", folders)
    await _statement(db_pool)
    await _daily(chat, 3)
    await _read_lines(db_pool)
    folders.fail("children", error=StorageRefused)
    caplog.clear()

    await _retry(chat, 3, 15)

    assert _degraded_count(caplog) == 1
    assert await _checks(db_pool) == 0

    await _retry(chat, 3, 16)

    assert _degraded_count(caplog) == 1
    assert await _checks(db_pool) == 0


async def test_two_concurrent_month_checks_save_one(db_pool: Pool, tmp_path: Path) -> None:
    """R-G19, E-D751: two runs at once save one check and send GA-023 once."""
    chat = _bank_chat(db_pool, tmp_path, "telegram", FakeFolders(_ROOT))
    await _expense(db_pool)
    await chat.ready()
    door = chat._intake.front_door  # type: ignore[union-attr]  # ready() builds the intake
    assert door is not None
    world = _World(chat._pool, Path(), FakeFolders(_ROOT), FakeSheet())
    env = await world.env(chat)

    async def job(task: Any) -> None:
        await asyncio.gather(
            month_message.run(env, _ERP_WITH_BANK, _OnDay(task, 3), asyncio.Event()),
            month_message.run(env, _ERP_WITH_BANK, _OnDay(task, 3), asyncio.Event()),
        )

    sent = await world.run(chat, job)

    assert await _checks(db_pool) == 1
    assert len([message for message in sent if message.rule_id == "GA-023"]) == 1
