"""Confirming a customer's payment: the receipt, its row, its evidence and who is told (R-Q41)."""

from __future__ import annotations

from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path

import pytest

from integration.catalog_chat import (  # noqa: F401  clean_catalog_chat is autouse once imported
    CHANNELS,
    OWNER,
    SENDER,
    CatalogChat,
    Channel,
    Replies,
    clean_catalog_chat,
)
from integration.expenses_fakes import FakeFolders, FakeSheet
from integration.sales_chat import sales_deps
from integration.sales_pay_chat import (  # noqa: F401  clean_payments is autouse once imported
    PHOTO,
    add_quote,
    ask_payment,
    clean_payments,
    pay_chat,
    rows,
)
from integration.task_context import task_context
from invoicebot.kernel.registry import TaskDegraded
from invoicebot.kernel.storage import SignInNeeded, StorageRefused, StorageUnavailable
from invoicebot.modules.expenses import api as expenses_api
from invoicebot.store.db import Pool

pytestmark = pytest.mark.asyncio(loop_scope="session")

_ROW_SQL = "SELECT sheet_code, concept, in_pen, in_usd, state FROM expenses_book_rows"
_OPERATIONS = "example-operations-folder-id"
_STATE_SQL = "SELECT pay_state, state FROM sales_quotes WHERE id = %s"


def _confirm(shown: Replies) -> str:
    return next(b.id for b in shown[-1].buttons if b.title == "Confirmar")


def _chat(pool: Pool, tmp_path: Path, folders: FakeFolders, channel: Channel = "telegram") -> CatalogChat:
    return pay_chat(pool, tmp_path, channel, deps=sales_deps(folders, FakeSheet()))


async def _retry(pool: Pool, chat: CatalogChat) -> None:
    """Run the module's periodic evidence task."""
    door = chat._intake.front_door  # type: ignore[union-attr]  # a message was delivered
    assert door is not None
    module = door.registry.by_name("sales")
    assert module is not None
    task = next(task for task in module.periodic if task.key == "evidence")
    await task.run(task_context(pool, module, datetime.now(UTC)))


def _staged(tmp_path: Path) -> list[Path]:
    return list(tmp_path.rglob("sales/staging/*"))


def _drive() -> FakeFolders:
    folders = FakeFolders("root")
    folders.add_top_folder(_OPERATIONS)
    return folders


async def _saved(folders: FakeFolders) -> dict[str, bytes]:
    quote = await folders.child(_OPERATIONS, "COT-2027-007_Cliente COT-2027-007")
    assert quote is not None
    found = await folders.child(quote.id, "2_Pagos")
    assert found is not None
    return folders.files_in(found.id)


@pytest.mark.parametrize("channel", CHANNELS)
async def test_part_then_the_rest(db_pool: Pool, tmp_path: Path, channel: Channel) -> None:
    """R-Q41: a part leaves it owed (VE-061), the rest pays it (VE-062), each with its row and file."""
    quote = await add_quote(db_pool, "COT-2027-007")
    folders = _drive()
    chat = _chat(db_pool, tmp_path, folders, channel)

    part = await chat.press(_confirm(await ask_payment(chat, quote, "600")))

    assert part[-1].rule_id == "VE-061"
    assert "faltan USD 400.00" in part[-1].text
    assert "COT-2027-007_pago_01.jpg" in part[-1].text
    assert "BANCOAD · " in part[-1].text
    assert await rows(db_pool, _STATE_SQL, (quote,)) == [("partial", "sent")]

    rest = await chat.press(_confirm(await ask_payment(chat, quote, "400")))

    assert rest[-1].rule_id == "VE-062"
    assert await rows(db_pool, _STATE_SQL, (quote,)) == [("paid", "sent")]
    assert await _saved(folders) == {
        "COT-2027-007_pago_01.jpg": PHOTO,
        "COT-2027-007_pago_02.jpg": PHOTO,
    }
    concept = "Transferencia de Cliente COT-2027-007 · COT-2027-007"
    assert await rows(db_pool, _ROW_SQL + " ORDER BY id") == [
        ("BANCOAD", concept, None, Decimal("600.00"), "pending"),
        ("BANCOAD", concept, None, Decimal("400.00"), "pending"),
    ]
    assert not _staged(tmp_path)


@pytest.mark.parametrize("channel", CHANNELS)
async def test_volver_on_a_settling_payment_shows_the_card_and_keeps_it(
    db_pool: Pool, tmp_path: Path, channel: Channel
) -> None:
    """R-K46: VE-062 carries "Volver"; the card opens and the payment stays."""
    quote = await add_quote(db_pool, "COT-2027-007")
    chat = _chat(db_pool, tmp_path, _drive(), channel)
    answered = await chat.press(_confirm(await ask_payment(chat, quote, "1000")))
    assert answered[-1].rule_id == "VE-062"
    assert [b.title for b in answered[-1].buttons] == ["Corregir monto", "Volver"]

    card = await chat.press(next(b.id for b in answered[-1].buttons if b.title == "Volver"))

    assert card[-1].rule_id == "VE-051"
    assert await rows(db_pool, "SELECT count(*) FROM sales_receipts") == [(1,)]
    assert await rows(db_pool, _STATE_SQL, (quote,)) == [("paid", "sent")]


@pytest.mark.parametrize("channel", CHANNELS)
async def test_volver_on_money_in_favour_shows_the_card_and_keeps_it(
    db_pool: Pool, tmp_path: Path, channel: Channel
) -> None:
    """R-K46: VE-067 carries "Volver"; the card opens and the payment stays."""
    quote = await add_quote(db_pool, "COT-2027-007")
    chat = _chat(db_pool, tmp_path, _drive(), channel)
    over = await chat.press(_confirm(await ask_payment(chat, quote, "1200")))
    assert over[-1].rule_id == "VE-063"
    answered = await chat.press(next(b.id for b in over[-1].buttons if b.title == "Queda a favor"))
    assert answered[-1].rule_id == "VE-067"
    assert [b.title for b in answered[-1].buttons] == ["Corregir monto", "Volver"]

    card = await chat.press(next(b.id for b in answered[-1].buttons if b.title == "Volver"))

    assert card[-1].rule_id == "VE-051"
    assert await rows(db_pool, "SELECT count(*) FROM sales_receipts") == [(1,)]
    assert await rows(db_pool, _STATE_SQL, (quote,)) == [("paid", "sent")]


@pytest.mark.parametrize(("amount", "rule_id"), [("1000", "VE-100"), ("1200", "VE-096")])
async def test_volver_on_a_drive_down_answer_shows_the_card_and_keeps_the_payment(
    db_pool: Pool, tmp_path: Path, amount: str, rule_id: str
) -> None:
    """R-K46: VE-100 and VE-096 carry "Volver"; the card opens and the payment stays."""
    quote = await add_quote(db_pool, "COT-2027-007")
    folders = _drive()
    chat = _chat(db_pool, tmp_path, folders)
    shown = await ask_payment(chat, quote, amount)
    folders.fail("put_file")
    answered = await chat.press(_confirm(shown))
    if answered[-1].rule_id == "VE-063":
        answered = await chat.press(next(b.id for b in answered[-1].buttons if b.title == "Queda a favor"))
    assert answered[-1].rule_id == rule_id
    assert [b.title for b in answered[-1].buttons] == ["Corregir monto", "Volver"]

    card = await chat.press(next(b.id for b in answered[-1].buttons if b.title == "Volver"))

    assert card[-1].rule_id == "VE-051"
    assert await rows(db_pool, "SELECT count(*) FROM sales_receipts") == [(1,)]


@pytest.mark.parametrize("drive_down", [False, True], ids=["VE-061", "VE-095"])
async def test_a_part_payment_keeps_its_buttons_without_volver(
    db_pool: Pool, tmp_path: Path, drive_down: bool
) -> None:
    """R-K46: VE-061 and its Drive-down VE-095 keep "Sigue debiendo", "Cerrar con nota" and the fix."""
    quote = await add_quote(db_pool, "COT-2027-007")
    folders = _drive()
    chat = _chat(db_pool, tmp_path, folders)
    shown = await ask_payment(chat, quote, "600")
    if drive_down:
        folders.fail("put_file")

    answered = await chat.press(_confirm(shown))

    assert answered[-1].rule_id == ("VE-095" if drive_down else "VE-061")
    assert [b.title for b in answered[-1].buttons] == ["Sigue debiendo", "Cerrar con nota", "Corregir monto"]


async def test_soles_for_a_dollar_quotation(db_pool: Pool, tmp_path: Path) -> None:
    """R-Q41: the share is in the quotation's currency, the row in the account's."""
    quote = await add_quote(db_pool, "COT-2027-007")
    chat = _chat(db_pool, tmp_path, _drive())
    await chat.press(f"ven_pay_{quote}")
    accounts = await chat.send("600")
    await chat.press(next(b.id for b in accounts[-1].buttons if b.id.endswith("_pen")))
    await chat.send("2200")
    shown = await chat.send_file("voucher.jpg", "image/jpeg", PHOTO)

    await chat.press(_confirm(shown))

    assert await rows(db_pool, "SELECT amount, account_amount, currency FROM sales_receipts") == [
        (Decimal("600.00"), Decimal("2200.00"), "USD")
    ]
    assert await rows(db_pool, "SELECT sheet_code, in_pen, in_usd FROM expenses_book_rows") == [
        ("BANCOA", Decimal("2200.00"), None)
    ]


async def test_cash(db_pool: Pool, tmp_path: Path) -> None:
    """R-Q17: cash takes the cash code and the cash concept."""
    quote = await add_quote(db_pool, "COT-2027-007")
    chat = _chat(db_pool, tmp_path, _drive())

    await chat.press(_confirm(await ask_payment(chat, quote, account=expenses_api.CASH_CODE)))

    row = (await rows(db_pool, _ROW_SQL))[0]
    assert row[0] == "Efectivo"
    assert row[1].startswith("Efectivo de ")


async def test_confirm_twice_stores_one_receipt(db_pool: Pool, tmp_path: Path) -> None:
    """R-Q41: a second "Confirmar" finds no open payment."""
    quote = await add_quote(db_pool, "COT-2027-007")
    chat = _chat(db_pool, tmp_path, _drive())
    button = _confirm(await ask_payment(chat, quote, "600"))

    await chat.press(button)
    await chat.press(button)

    assert await rows(db_pool, "SELECT count(*) FROM sales_receipts") == [(1,)]
    assert await rows(db_pool, "SELECT count(*) FROM expenses_book_rows") == [(1,)]


async def test_drive_down_keeps_the_receipt_and_files_it_later(db_pool: Pool, tmp_path: Path) -> None:
    """R-Q17: the receipt stays and its evidence is filed once, by the periodic retry."""
    quote = await add_quote(db_pool, "COT-2027-007")
    folders = _drive()
    chat = _chat(db_pool, tmp_path, folders)
    shown = await ask_payment(chat, quote, "600")
    folders.fail("put_file")

    replies = await chat.press(_confirm(shown))

    assert replies[-1].rule_id == "VE-095"
    assert await rows(db_pool, "SELECT file_id FROM sales_shares") == [(None,)]
    assert len(_staged(tmp_path)) == 1

    await _retry(db_pool, chat)
    await _retry(db_pool, chat)

    assert await _saved(folders) == {"COT-2027-007_pago_01.jpg": PHOTO}
    assert (await rows(db_pool, "SELECT file_id FROM sales_shares"))[0][0] is not None
    assert not _staged(tmp_path)


@pytest.mark.parametrize(
    ("error", "filed"),
    [(StorageRefused, 1), (FileNotFoundError, 1), (StorageUnavailable, 0), (SignInNeeded, 0)],
    ids=["refused", "staged_file_gone", "drive_down", "sign_in_needed"],
)
async def test_what_one_unfiled_evidence_holds_back(
    db_pool: Pool, tmp_path: Path, error: type[Exception], filed: int
) -> None:
    """BR-O08: a receipt that cannot be filed lets the next be tried; Drive down or signed out does not."""
    folders = _drive()
    chat = _chat(db_pool, tmp_path, folders)
    for number in ("COT-2027-007", "COT-2027-008"):
        shown = await ask_payment(chat, await add_quote(db_pool, number), "600")
        folders.fail("put_file")
        await chat.press(_confirm(shown))
    if error is FileNotFoundError:
        min(_staged(tmp_path), key=lambda path: int(path.name.split("_")[0])).unlink()
    else:
        folders.fail("put_file", error=error)  # type: ignore[arg-type]  # every other case is a storage error

    with pytest.raises(TaskDegraded):
        await _retry(db_pool, chat)

    assert await rows(db_pool, "SELECT count(file_id) FROM sales_shares") == [(filed,)]


async def test_drive_down_on_a_settling_payment_says_nothing_is_owed(db_pool: Pool, tmp_path: Path) -> None:
    """R-Q41, E-D356, R-K46: VE-100, never "faltan 0.00", with "Corregir monto" and "Volver"."""
    quote = await add_quote(db_pool, "COT-2027-007")
    folders = _drive()
    chat = _chat(db_pool, tmp_path, folders)
    shown = await ask_payment(chat, quote, "1000")
    folders.fail("put_file")

    replies = await chat.press(_confirm(shown))

    assert replies[-1].rule_id == "VE-100"
    assert "faltan" not in replies[-1].text
    assert [b.title for b in replies[-1].buttons] == ["Corregir monto", "Volver"]


async def test_drive_down_with_money_in_favour_names_it(db_pool: Pool, tmp_path: Path) -> None:
    """R-Q42, E-D342, R-K46: VE-096 keeps the favour, "Corregir monto" and "Volver"."""
    quote = await add_quote(db_pool, "COT-2027-007")
    folders = _drive()
    chat = _chat(db_pool, tmp_path, folders)
    over = await chat.press(_confirm(await ask_payment(chat, quote, "1200")))
    folders.fail("put_file")

    replies = await chat.press(next(b.id for b in over[-1].buttons if b.title == "Queda a favor"))

    assert replies[-1].rule_id == "VE-096"
    assert "200.00 a favor en COT-2027-007" in replies[-1].text
    assert [b.title for b in replies[-1].buttons] == ["Corregir monto", "Volver"]


async def test_a_ventas_holder_registers_and_the_owner_is_told(db_pool: Pool, tmp_path: Path) -> None:
    """E-D154, VE-089: no ``gastos`` is needed; the notice never goes to who registered it."""
    quote = await add_quote(db_pool, "COT-2027-007", by=SENDER)
    deps = sales_deps(_drive(), FakeSheet())
    chat = pay_chat(db_pool, tmp_path, "telegram", sender=SENDER, deps=deps)
    await chat.ready()
    async with db_pool.connection() as conn:
        await conn.execute(
            "INSERT INTO k_grants (profile_id, area, granted_by) VALUES (%s, 'ventas', 'example') "
            "ON CONFLICT DO NOTHING",
            (SENDER,),
        )

    replies = await chat.press(_confirm(await ask_payment(chat, quote)))

    assert "VE-062" in [r.rule_id for r in replies]
    told = await rows(db_pool, """SELECT "to" FROM outbox WHERE payload_json->>'rule_id' = 'VE-089'""")
    assert told == [(OWNER,)]
