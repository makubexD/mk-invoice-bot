"""Answering GA-020, on both channels, with a fake mailbox, Drive and sheet (R-G20, R-G23)."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from dataclasses import dataclass, replace
from decimal import Decimal
from pathlib import Path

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
from integration.expenses_db import add_party, category_id, clear_expenses
from integration.expenses_fakes import SETTINGS, FakeFolders, FakeMedia, FakeReader, FakeSheet
from integration.test_expenses_after import ACCOUNT, NOW, Pool
from integration.test_expenses_channels import FACTORIES
from integration.test_expenses_invoices import _ARRIVED, _Mail, hold_receipt
from integration.test_kernel_capture_lookup import _RUC
from invoicebot.channels.base import Channel, OutboundMessage
from invoicebot.kernel.wiring import ModuleDeps
from invoicebot.modules.expenses import api, expenses
from invoicebot.modules.expenses.capture_store import EXPENSE_QUESTION
from invoicebot.modules.expenses.records import Expense, ExpensesEnv, NewPayment

pytestmark = pytest.mark.asyncio(loop_scope="session")


@pytest_asyncio.fixture(autouse=True, loop_scope="session")
async def _no_expenses(db_pool: Pool) -> AsyncIterator[None]:
    async with db_pool.connection() as conn:
        await clear_expenses(conn)
    yield
    async with db_pool.connection() as conn:
        await clear_expenses(conn)


@dataclass
class _Asked:
    """A paid expense of the vendor, the mailbox that holds its candidates and the chat that answers."""

    pool: Pool
    chat: CatalogChat
    mail: _Mail
    expense: Expense

    async def get(self) -> Expense:
        async with self.pool.connection() as conn:
            found = await expenses.get(conn, self.expense.id)
        assert found is not None
        return found

    def button(self, doc: str = "F001-5", name: str = "inv") -> str:
        return f"gas_{name}_{self.expense.id}_{doc}"


async def _asked(pool: Pool, tmp_path: Path, channel: Channel, *, sender: str = OWNER) -> _Asked:
    mail, folders, sheet = _Mail(), FakeFolders("root"), FakeSheet()
    deps = ModuleDeps(
        sunat=catalog_fake_sunat(),
        company_ruc=COMPANY_RUC,
        folders=folders,
        sheets=sheet,
        reader=FakeReader(mail.texts),
        media=FakeMedia(),
        data_dir=tmp_path,
        mail=mail,
    )
    chat = CatalogChat(pool, tmp_path, channel, factories=FACTORIES, deps=deps, sender=sender)
    chat.erp_modules = {"expenses": SETTINGS}
    await chat.ready()
    door = chat._intake.front_door  # type: ignore[union-attr]  # ready() builds the intake
    assert door is not None
    env: ExpensesEnv = door.registry.by_name("expenses").handle._handle.seams.env("America/Lima")  # type: ignore[attr-defined]  # the module's own handler, inside its guide wrapper
    async with pool.connection() as conn:
        party_id = await add_party(conn, "Grifo Sur", ruc=_RUC)
        expense, _staged = await api.create_expense(
            conn,
            {"admin"},
            env,
            person=OWNER,
            opened_at=NOW,
            party_id=party_id,
            short_name="Grifo Sur",
            category_id=await category_id(conn, "Combustible"),
            payment=NewPayment(Decimal("1200.00"), "PEN", _ARRIVED, ACCOUNT, "jpg"),
            proof=b"proof",
            now=NOW,
        )
    return _Asked(pool, chat, mail, expense)


def _rules(sent: list[OutboundMessage]) -> list[str | None]:
    return [message.rule_id for message in sent]


@pytest.mark.parametrize("channel", CHANNELS)
async def test_a_pick_files_once(db_pool: Pool, tmp_path: Path, channel: Channel) -> None:
    """R-G20: the chosen number is filed with no focus; a second press files nothing and shows the card."""
    asked = await _asked(db_pool, tmp_path, channel)
    asked.mail.deliver(total="1000.00")
    asked.mail.deliver(doc="F001-6")

    sent = await asked.chat.press(asked.button())

    assert _rules(list(sent)) == ["GA-019"]
    assert (await asked.get()).invoice_doc == "F001-5"
    stale = list(await asked.chat.press(asked.button("F001-6")))
    assert [r.rule_id for r in stale] == ["GA-009"]
    assert (await asked.get()).invoice_doc == "F001-5"


@pytest.mark.parametrize("channel", CHANNELS)
async def test_a_pick_without_a_total_asks_it_first(db_pool: Pool, tmp_path: Path, channel: Channel) -> None:
    """R-G13, R-G20: no XML, so the person types the total; the payment's currency is assumed."""
    asked = await _asked(db_pool, tmp_path, channel)
    asked.mail.deliver(total=None)

    question = await asked.chat.press(asked.button(name="invt"))
    again = await asked.chat.send("no sé")
    sent = await asked.chat.send("1200")

    assert _rules(list(question)) == _rules(list(again)) == ["GA-013"]
    assert _rules(list(sent)) == ["GA-019"]
    filed = await asked.get()
    assert (filed.invoice_total, filed.invoice_currency) == (Decimal("1200"), "PEN")


@pytest.mark.parametrize(
    ("offered", "later"),
    [("1200.00", "1000.00"), (None, "1000.00")],
    ids=["total-changed", "total-appeared"],
)
async def test_a_number_that_changed_since_it_was_offered_is_asked_again(
    db_pool: Pool, tmp_path: Path, offered: str | None, later: str
) -> None:
    """E-D093: a later mail under the same number is shown before it can be filed."""
    asked = await _asked(db_pool, tmp_path, "telegram")
    asked.mail.deliver(total=offered)
    await asked.chat.press(f"gas_invmore_{asked.expense.id}_0")
    asked.mail.messages.clear()
    asked.mail.deliver(total=later)

    first = list(await asked.chat.press(asked.button()))
    waiting = await asked.get()
    second = list(await asked.chat.press(asked.button()))

    assert _rules(first) == ["GA-020"]
    assert waiting.invoice_state == "missing"
    assert _rules(second) == ["GA-019"]
    assert (await asked.get()).invoice_total == Decimal(later)


async def test_another_pdf_with_the_same_total_is_asked_again(db_pool: Pool, tmp_path: Path) -> None:
    """E-D093: the file behind a number counts, not only what the list shows of it."""
    asked = await _asked(db_pool, tmp_path, "telegram")
    asked.mail.deliver()
    await asked.chat.press(f"gas_invmore_{asked.expense.id}_0")
    [message] = asked.mail.messages
    pdf, xml = message.files
    asked.mail.messages[0] = replace(message, files=(replace(pdf, data=b"%PDF-other"), xml))

    sent = list(await asked.chat.press(asked.button()))

    assert _rules(sent) == ["GA-020"]
    assert (await asked.get()).invoice_state == "missing"


@pytest.mark.parametrize("kind", ["telegram", "whatsapp"])
async def test_the_offer_names_the_sender_of_each_mailed_invoice(
    db_pool: Pool, tmp_path: Path, kind: str
) -> None:
    """E-D191: a full page of strangers' long mails still shows who sent each and fits WhatsApp."""
    asked = await _asked(db_pool, tmp_path, kind)
    for n in range(1, 7):
        asked.mail.deliver(f"F001-0000000{n}", sender=f"{'x' * 60}@attacker.example")

    [offer] = await asked.chat.press(f"gas_invmore_{asked.expense.id}_0")

    assert offer.text.count("@attacker․example «Su factura»") == 3
    assert len(offer.text) <= 1024


async def test_a_person_without_the_right_is_refused(db_pool: Pool, tmp_path: Path) -> None:
    """R-G23: answered as the other screens answer, and nothing is filed."""
    asked = await _asked(db_pool, tmp_path, "telegram", sender=DB_CHATTER)
    asked.mail.deliver()

    sent = await asked.chat.press(asked.button())

    assert _rules(list(sent)) == ["GA-017"]
    assert (await asked.get()).invoice_state == "missing"


async def test_a_number_no_longer_found_files_nothing(db_pool: Pool, tmp_path: Path) -> None:
    """R-G20: the press searches again."""
    asked = await _asked(db_pool, tmp_path, "telegram")

    assert list(await asked.chat.press(asked.button())) == []
    assert (await asked.get()).invoice_state == "missing"


@pytest.mark.parametrize(
    "button_id",
    ["gas_inv_x_F001-5", "gas_inv_{id}_f001-5", "gas_inv_{id}_F001-5_1", "gas_invnone_{id}x"],
)
async def test_a_malformed_id_is_ignored(db_pool: Pool, tmp_path: Path, button_id: str) -> None:
    """R-G20: an id from a channel is parsed strictly."""
    asked = await _asked(db_pool, tmp_path, "telegram")
    asked.mail.deliver()

    assert list(await asked.chat.press(button_id.format(id=asked.expense.id))) == []
    assert (await asked.get()).invoice_state == "missing"


@pytest.mark.parametrize("channel", CHANNELS)
async def test_more_shows_the_next_rows(db_pool: Pool, tmp_path: Path, channel: Channel) -> None:
    """R-K45, R-G20, R-K16: the mail page stays at three; a later page has "Volver" to the first."""
    asked = await _asked(db_pool, tmp_path, channel)
    for number in range(1, 10):
        asked.mail.deliver(doc=f"F001-{number}")

    [first] = await asked.chat.press(f"gas_invmore_{asked.expense.id}_0")
    [second] = await asked.chat.press(f"gas_invmore_{asked.expense.id}_3")
    [back] = await asked.chat.press(second.buttons[-3].id)

    assert len(first.buttons) <= 10
    assert [button.title for button in first.buttons] == [
        "F001-1",
        "F001-2",
        "F001-3",
        "Más",
        "Ninguno",
        "Después",
    ]
    assert len(second.buttons) <= 10
    assert [button.title for button in second.buttons] == [
        "F001-4",
        "F001-5",
        "F001-6",
        "Más",
        "Volver",
        "Ninguno",
        "Después",
    ]
    assert second.buttons[-3].id == f"gas_invmore_{asked.expense.id}_0"
    assert [button.title for button in back.buttons] == [button.title for button in first.buttons]


async def test_none_of_these_is_recorded_and_not_asked_again(db_pool: Pool, tmp_path: Path) -> None:
    """R-G20: "Ninguno" writes an audit row."""
    asked = await _asked(db_pool, tmp_path, "telegram")

    assert list(await asked.chat.press(f"gas_invnone_{asked.expense.id}")) == []

    async with db_pool.connection() as conn:
        cur = await conn.execute(
            "SELECT count(*) FROM k_audit WHERE action = 'invoice_declined' AND subject = %s",
            (f"expense:{asked.expense.number}",),
        )
        row = await cur.fetchone()
    assert row == (1,)


async def test_presses_search_the_mailbox_one_at_a_time(db_pool: Pool, tmp_path: Path) -> None:
    """R-G20: each search holds its attachments, so a burst of presses must not stack them."""
    asked = await _asked(db_pool, tmp_path, "telegram")
    asked.mail.deliver()
    running, most = 0, 0

    async def slow() -> None:
        nonlocal running, most
        running += 1
        most = max(most, running)
        await asyncio.sleep(0.05)
        running -= 1

    asked.mail.during = slow
    await asyncio.gather(
        asked.chat.press(f"gas_invmore_{asked.expense.id}_0"),
        asked.chat.press(f"gas_invmore_{asked.expense.id}_0"),
    )

    assert most == 1


async def test_a_total_typed_for_an_invoice_filed_meanwhile_is_answered(
    db_pool: Pool, tmp_path: Path
) -> None:
    """R-G20: the card answers, and the next message is not swallowed by the old question."""
    asked = await _asked(db_pool, tmp_path, "telegram")
    asked.mail.deliver()
    await asked.chat.press(asked.button(name="invt"))
    await asked.chat.press(asked.button())

    sent = list(await asked.chat.send("1200"))

    assert sent
    assert "F001-5" in sent[0].text


@pytest.mark.parametrize(
    "button", ["gas_inv_{id}_F001-5", "gas_invt_{id}_F001-5", "gas_invmore_{id}_0", "gas_invnone_{id}"]
)
async def test_a_press_on_an_expense_filed_meanwhile_shows_its_card(
    db_pool: Pool, tmp_path: Path, button: str
) -> None:
    """R-G20: a GA-020 button that is stale because the invoice was filed is answered, not silent."""
    asked = await _asked(db_pool, tmp_path, "telegram")
    async with db_pool.connection() as conn:
        await conn.execute(
            "UPDATE expenses_expenses SET invoice_state = 'not_applicable' WHERE id = %s",
            (asked.expense.id,),
        )

    sent = list(await asked.chat.press(button.format(id=asked.expense.id)))

    assert [r.rule_id for r in sent] == ["GA-009"]
    assert asked.expense.number in sent[0].text


@pytest.mark.parametrize("channel", CHANNELS)
async def test_a_pick_files_a_number_the_capture_flow_asked_about_later(
    db_pool: Pool, tmp_path: Path, channel: Channel
) -> None:
    """R-G20, R-G63: GA-020 was sent before GA-631 asked about the expense; its button still files."""
    asked = await _asked(db_pool, tmp_path, channel)
    asked.mail.deliver()
    await hold_receipt(db_pool, told=EXPENSE_QUESTION, asked=asked.expense.id)

    sent = await asked.chat.press(asked.button())

    assert _rules(list(sent)) == ["GA-019"]
    assert (await asked.get()).invoice_doc == "F001-5"
