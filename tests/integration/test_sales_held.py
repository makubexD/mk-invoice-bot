"""A quotation held by an export operation: its draft version never moves its money (R-E20)."""

from __future__ import annotations

from collections.abc import AsyncIterator
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path

import pytest
import pytest_asyncio

from integration.catalog_chat import (  # noqa: F401  clean_catalog_chat is autouse once imported
    CHANNELS,
    CatalogChat,
    Channel,
    Replies,
    clean_catalog_chat,
)
from integration.expenses_fakes import FakeFolders, FakeSheet
from integration.mail_rig import FakeMail, clear_mail_tables
from integration.purchases_chat import clean_purchases  # noqa: F401  autouse once imported
from integration.sales_chat import sales_deps
from integration.sales_pay_chat import (  # noqa: F401  clean_payments is autouse once imported
    OWNER,
    add_quote,
    ask_payment,
    clean_payments,
    pay_chat,
    rows,
)
from invoicebot.modules.sales import api, lapse, mail_records, payments, records
from invoicebot.modules.sales.audit import By
from invoicebot.store.db import Pool

pytestmark = pytest.mark.asyncio(loop_scope="session")

_BY = By(OWNER, datetime(2027, 1, 14, 12, 0, tzinfo=UTC))
_STATE_SQL = "SELECT state, pay_state, current_version FROM sales_quotes WHERE id = %s"
_VERSIONS_SQL = (
    "SELECT version, discarded_at IS NOT NULL FROM sales_versions WHERE quote_id = %s ORDER BY version"
)


async def _held(pool: Pool, number: str = "COT-2027-007") -> int:
    quote_id = await add_quote(pool, number, state="accepted")
    async with pool.connection() as conn:
        assert await records.hold(conn, _BY, quote_id) == 1
    return quote_id


async def _new_version(pool: Pool, quote_id: int, price: str | None = None) -> None:
    """ "Nueva versión", then its one line at ``price`` when given."""
    async with pool.connection() as conn:
        quote = await records.get_quote(conn, quote_id, lock=True)
        assert quote is not None
        await records.new_version(conn, _BY, quote)
        if price is not None:
            quote = await records.get_quote(conn, quote_id)
            assert quote is not None
            line = records.Line("Agua Ejemplo", Decimal(1), None, None, Decimal(price), None)
            await records.replace_lines(conn, _BY, quote, [line])


async def _pay(pool: Pool, quote_id: int, amount: str) -> None:
    async with pool.connection() as conn:
        row = await (
            await conn.execute(
                "INSERT INTO sales_receipts (customer_id, arrived_on, account_code, currency, amount, "
                "account_amount, created_by) VALUES (1, '2027-01-14', 'CASH', 'USD', %s, %s, 'tester') "
                "RETURNING id",
                (Decimal(amount), Decimal(amount)),
            )
        ).fetchone()
        assert row is not None
        await conn.execute(
            "INSERT INTO sales_shares (receipt_id, quote_id, amount) VALUES (%s, %s, %s)",
            (row[0], quote_id, Decimal(amount)),
        )
        await records.set_pay_state(conn, quote_id)


async def _owed(pool: Pool, quote_id: int) -> Decimal:
    async with pool.connection() as conn:
        quote = await records.get_quote(conn, quote_id)
        assert quote is not None
        return await payments.owed(conn, quote)


async def test_a_held_quotation_with_a_new_version_is_still_owed(db_pool: Pool) -> None:
    """R-E20: it stays "Aceptada", so Por cobrar lists it and it is never offered to lapse."""
    quote_id = await _held(db_pool)
    await _new_version(db_pool, quote_id)

    async with db_pool.connection() as conn:
        await lapse.lapse(conn, datetime(2030, 1, 1, tzinfo=UTC))
        listed = [quote.id for quote in await records.list_owed(conn, None, 0, 10)]

    assert listed == [quote_id]
    assert await rows(db_pool, _STATE_SQL, (quote_id,)) == [("accepted", "pending", 2)]


@pytest.mark.parametrize(("paid", "pay_state", "owed"), [("1000", "paid", "0"), ("400", "partial", "600")])
async def test_a_drafts_total_leaves_the_money_unchanged(
    db_pool: Pool, paid: str, pay_state: str, owed: str
) -> None:
    """R-E20: amount owed and payment state are those of the agreed version."""
    quote_id = await _held(db_pool)
    await _pay(db_pool, quote_id, paid)

    await _new_version(db_pool, quote_id, price="2000")

    assert await rows(db_pool, _STATE_SQL, (quote_id,)) == [("accepted", pay_state, 2)]
    assert await _owed(db_pool, quote_id) == Decimal(owed)


async def test_a_payment_answer_shows_the_agreed_total(db_pool: Pool, tmp_path: Path) -> None:
    """R-E20: paying the agreed total of a held quotation with a dearer draft settles it."""
    folders = FakeFolders("root")
    folders.add_top_folder("example-operations-folder-id")
    chat = pay_chat(db_pool, tmp_path, "telegram", deps=sales_deps(folders, FakeSheet()))
    quote_id = await _held(db_pool)
    await _new_version(db_pool, quote_id, price="2000")

    shown = await ask_payment(chat, quote_id)
    done = await chat.press(next(b.id for b in shown[-1].buttons if b.title == "Confirmar"))

    assert [reply.rule_id for reply in done if reply.rule_id in ("VE-061", "VE-062")] == ["VE-062"]
    assert await rows(db_pool, _STATE_SQL, (quote_id,)) == [("accepted", "paid", 2)]


async def test_a_discarded_number_is_not_used_again(db_pool: Pool) -> None:
    """R-E20: after "Descartar versión" the next draft is version 3."""
    quote_id = await _held(db_pool)
    await _new_version(db_pool, quote_id)
    async with db_pool.connection() as conn:
        assert await records.discard(conn, _BY, quote_id)

    await _new_version(db_pool, quote_id)

    assert await rows(db_pool, _VERSIONS_SQL, (quote_id,)) == [(1, False), (2, True), (3, False)]
    assert await rows(db_pool, _STATE_SQL, (quote_id,)) == [("accepted", "pending", 3)]


async def test_a_discarded_versions_file_is_not_copied(db_pool: Pool) -> None:
    """R-E20: version 3 starts from the file of version 1, not of the discarded version 2."""
    quote_id = await _held(db_pool)
    await _new_version(db_pool, quote_id)
    async with db_pool.connection() as conn:
        await conn.execute(
            "UPDATE sales_versions SET file_id = 'file-' || version WHERE quote_id = %s", (quote_id,)
        )
        await records.discard(conn, _BY, quote_id)
    await _new_version(db_pool, quote_id)

    async with db_pool.connection() as conn:
        quote = await records.get_quote(conn, quote_id)
        assert quote is not None
        version = await records.current_version(conn, quote)
        assert await records.earlier_file(conn, quote, version) == "file-1"


async def test_releasing_a_cancelled_sale_discards_the_draft(db_pool: Pool) -> None:
    """R-E20: it stays cancelled and its current version is the agreed one again."""
    quote_id = await _held(db_pool)
    await _new_version(db_pool, quote_id, price="2000")
    async with db_pool.connection() as conn:
        quote = await records.get_quote(conn, quote_id, lock=True)
        assert quote is not None
        await records.cancel(conn, _BY, quote, None)
        await records.release(conn, _BY, quote_id)

    assert await rows(db_pool, _STATE_SQL, (quote_id,)) == [("cancelled", "pending", 1)]
    assert await rows(db_pool, _VERSIONS_SQL, (quote_id,)) == [(1, False), (2, True)]


async def test_releasing_with_a_kept_draft_counts_its_total(db_pool: Pool) -> None:
    """R-E20, R-Q36: the quotation goes to "Borrador" and the payment state follows the draft."""
    quote_id = await _held(db_pool)
    await _pay(db_pool, quote_id, "1000")
    await _new_version(db_pool, quote_id, price="2000")

    async with db_pool.connection() as conn:
        await records.release(conn, _BY, quote_id)

    assert await rows(db_pool, _STATE_SQL, (quote_id,)) == [("draft", "partial", 2)]
    assert await _owed(db_pool, quote_id) == Decimal("1000")


async def test_an_unheld_quotation_behaves_as_before(db_pool: Pool) -> None:
    """R-Q36: its new version is a "Borrador" and its money follows it."""
    quote_id = await add_quote(db_pool, "COT-2027-007", state="accepted")
    await _pay(db_pool, quote_id, "1000")

    await _new_version(db_pool, quote_id, price="2000")

    assert await rows(db_pool, _STATE_SQL, (quote_id,)) == [("draft", "partial", 2)]
    assert await _owed(db_pool, quote_id) == Decimal("1000")


def _drive() -> FakeFolders:
    folders = FakeFolders("root")
    folders.add_top_folder("example-operations-folder-id")
    return folders


def _buttons(replies: Replies) -> list[str]:
    return [button.id.split("_")[1] for button in replies[-1].buttons]


async def _close(pool: Pool, quote_id: int) -> None:
    async with pool.connection() as conn:
        await records.close_versions(conn, _BY, quote_id)


@pytest.mark.parametrize("channel", CHANNELS)
async def test_the_drafts_card_edits_it_and_offers_no_second_one(
    db_pool: Pool, tmp_path: Path, channel: Channel
) -> None:
    """R-E20: the held quotation's draft is edited with the Ventas screens, its money unchanged."""
    chat = pay_chat(db_pool, tmp_path, channel, deps=sales_deps(_drive(), FakeSheet()))
    quote_id = await _held(db_pool)
    await _new_version(db_pool, quote_id, price="2000")

    card = await chat.press(f"ven_open_{quote_id}")
    await chat.press(f"ven_newver_{quote_id}")

    assert {"resume", "pdf", "pay"} <= set(_buttons(card))
    assert "newver" not in _buttons(card)
    assert "1,000.00" in card[-1].text
    assert await rows(db_pool, _VERSIONS_SQL, (quote_id,)) == [(1, False), (2, False)]


async def test_the_drafts_pdf_is_made_while_it_stays_accepted(db_pool: Pool, tmp_path: Path) -> None:
    """R-E20: "Nueva versión" writes the file and "PDF" exports it."""
    sheet = FakeSheet()
    folders = _drive()
    chat = pay_chat(db_pool, tmp_path, "telegram", deps=sales_deps(folders, sheet))
    quote_id = await _held(db_pool)

    await chat.press(f"ven_newver_{quote_id}")
    shown = await chat.press(f"ven_pdf_{quote_id}")

    assert shown[-1].rule_id == "VE-043"
    made = "SELECT pdf_file_id IS NOT NULL FROM sales_versions WHERE quote_id = %s AND version = 2"
    assert await rows(db_pool, made, (quote_id,)) == [(True,)]
    assert await rows(db_pool, _STATE_SQL, (quote_id,)) == [("accepted", "pending", 2)]


@pytest.mark.parametrize("press", ["newver", "edit", "pdf"])
async def test_closed_versions_answer_ve178(db_pool: Pool, tmp_path: Path, press: str) -> None:
    """R-E20: from the card's "Nueva versión" and from a button of the discarded draft."""
    chat = pay_chat(db_pool, tmp_path, "telegram", deps=sales_deps(_drive(), FakeSheet()))
    quote_id = await _held(db_pool)
    await _new_version(db_pool, quote_id)
    await _close(db_pool, quote_id)

    said = await chat.press(f"ven_{press}_{quote_id}")

    assert [reply.rule_id for reply in said] == ["VE-178"]
    assert await rows(db_pool, _VERSIONS_SQL, (quote_id,)) == [(1, False), (2, True)]


async def test_a_frozen_version_is_not_edited(db_pool: Pool, tmp_path: Path) -> None:
    """R-E20: an adopted version refuses edits, and "Nueva versión" starts the next one."""
    chat = pay_chat(db_pool, tmp_path, "telegram", deps=sales_deps(_drive(), FakeSheet()))
    quote_id = await _held(db_pool)
    await _new_version(db_pool, quote_id)
    async with db_pool.connection() as conn:
        await conn.execute(
            "UPDATE sales_versions SET pdf_file_id = 'pdf-2' WHERE quote_id = %s AND version = 2",
            (quote_id,),
        )
        assert await records.adopt(conn, _BY, quote_id, 2)
        assert not await records.editable(conn, quote_id)

    said = await chat.press(f"ven_pdf_{quote_id}")
    card = await chat.press(f"ven_open_{quote_id}")

    assert [r.rule_id for r in said] == ["VE-051"]  # R-Q38: answered with the card
    assert "newver" in _buttons(card)
    assert "edit" not in _buttons(card)


async def test_a_new_version_copies_the_file_of_the_one_before(db_pool: Pool) -> None:
    """R-Q36: version 3 starts from version 2's file when nothing was discarded."""
    quote_id = await add_quote(db_pool, "COT-2027-007", state="accepted")
    await _new_version(db_pool, quote_id)
    await _new_version(db_pool, quote_id)

    async with db_pool.connection() as conn:
        await conn.execute(
            "UPDATE sales_versions SET file_id = 'file-' || version WHERE quote_id = %s", (quote_id,)
        )
        quote = await records.get_quote(conn, quote_id)
        assert quote is not None
        version = await records.current_version(conn, quote)
        assert (version.version, await records.earlier_file(conn, quote, version)) == (3, "file-2")


_BUYER = "compras@example.com"
_VERSION_2_SQL = "SELECT sent_at IS NOT NULL, sent_by FROM sales_versions WHERE quote_id = %s AND version = 2"


@pytest_asyncio.fixture(loop_scope="session")
async def mail(db_pool: Pool) -> AsyncIterator[FakeMail]:
    """An empty mailbox, and no send left for another test."""
    await clear_mail_tables(db_pool)
    yield FakeMail()
    await clear_mail_tables(db_pool)


async def _sendable(db_pool: Pool, tmp_path: Path, mail: FakeMail) -> tuple[CatalogChat, int]:
    """A held quotation whose v2 has its file, for a customer with an address."""
    chat = pay_chat(db_pool, tmp_path, "telegram", deps=sales_deps(_drive(), FakeSheet(), mail))
    quote_id = await _held(db_pool)
    async with db_pool.connection() as conn:
        await conn.execute("UPDATE catalog_parties SET emails = %s", ([_BUYER],))
    await chat.press(f"ven_newver_{quote_id}")
    return chat, quote_id


async def test_sending_a_held_version_keeps_it_accepted(
    db_pool: Pool, tmp_path: Path, mail: FakeMail
) -> None:
    """R-E20, R-Q36: one mail leaves, it stays "Aceptada" and the sent version is locked."""
    chat, quote_id = await _sendable(db_pool, tmp_path, mail)
    await _pay(db_pool, quote_id, "1000")

    await chat.press(f"ven_send_{quote_id}")
    again = await chat.press(f"ven_send_{quote_id}")
    card = await chat.press(f"ven_open_{quote_id}")

    assert len(mail.sent) == 1
    assert [r.rule_id for r in again] == ["VE-051"]  # R-Q38: answered with the card
    assert "newver" in _buttons(card)
    assert await rows(db_pool, _VERSION_2_SQL, (quote_id,)) == [(True, OWNER)]
    assert await rows(db_pool, _STATE_SQL, (quote_id,)) == [("accepted", "paid", 2)]
    agreed = "SELECT agreed_version FROM sales_quotes WHERE id = %s"
    assert await rows(db_pool, agreed, (quote_id,)) == [(1,)]


async def test_releasing_a_sent_version_leaves_it_enviada(
    db_pool: Pool, tmp_path: Path, mail: FakeMail
) -> None:
    """R-E20, R-Q36: cancelling the operation does not make a sent version a "Borrador" again."""
    chat, quote_id = await _sendable(db_pool, tmp_path, mail)
    await chat.press(f"ven_send_{quote_id}")

    async with db_pool.connection() as conn:
        await records.release(conn, _BY, quote_id)

    assert await rows(db_pool, _STATE_SQL, (quote_id,)) == [("sent", "pending", 2)]


async def test_a_held_version_sent_from_gmail_is_marked_sent(db_pool: Pool) -> None:
    """R-Q11, R-E20: its own PDF sent by hand marks v2, and the quotation stays "Aceptada"."""
    quote_id = await _held(db_pool)
    await _new_version(db_pool, quote_id)
    async with db_pool.connection() as conn:
        await conn.execute(
            "UPDATE sales_versions SET pdf_name = 'v2.pdf' WHERE quote_id = %s AND version = 2",
            (quote_id,),
        )
        quote = await records.get_quote(conn, quote_id, lock=True)
        assert quote is not None
        at = _BY.at
        assert await mail_records.set_sent_from_gmail(conn, quote, at, at.date(), ("v2.pdf",))

    assert await rows(db_pool, _VERSION_2_SQL, (quote_id,)) == [(True, None)]
    assert await rows(db_pool, _STATE_SQL, (quote_id,)) == [("accepted", "pending", 2)]


async def test_sending_with_closed_versions_answers_ve178(
    db_pool: Pool, tmp_path: Path, mail: FakeMail
) -> None:
    """R-E20: after the packing list nothing is sent."""
    chat, quote_id = await _sendable(db_pool, tmp_path, mail)
    await _close(db_pool, quote_id)

    said = await chat.press(f"ven_send_{quote_id}")

    assert [reply.rule_id for reply in said] == ["VE-178"]
    assert mail.sent == []


async def test_releasing_a_sent_version_uses_the_money_in_favour(db_pool: Pool) -> None:
    """R-E20, E-D355: left "Enviada" at 1200, the 200 kept in favour pays it."""
    quote_id = await _held(db_pool)
    await _pay(db_pool, quote_id, "1000")
    async with db_pool.connection() as conn:
        await conn.execute("UPDATE sales_receipts SET amount = 1200, account_amount = 1200")
        await records.add_favor(conn, quote_id, Decimal("200"))
    await _new_version(db_pool, quote_id, price="1200")
    async with db_pool.connection() as conn:
        await conn.execute("UPDATE sales_versions SET sent_at = now() WHERE version = 2")
        await api.release(conn, _BY, quote_id)

    assert await rows(db_pool, _STATE_SQL, (quote_id,)) == [("sent", "paid", 2)]
