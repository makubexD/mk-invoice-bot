"""R-G57 to R-G64: deciding each captured receipt, to open it, ask or say why it waits, on real Postgres."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import AsyncIterator, Sequence
from dataclasses import dataclass, field, replace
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

from integration.catalog_db import COMPANY_RUC, catalog_fake_sunat, clear_catalog
from integration.expenses_db import add_party, category_id, clear_expenses
from integration.expenses_fakes import SETTINGS, FakeFolders, FakeMedia, FakeSheet
from integration.task_context import CFG, task_context
from invoicebot.channels.base import Button, OutboundMessage
from invoicebot.kernel.access import Roles
from invoicebot.kernel.config import ErpConfig
from invoicebot.kernel.registry import TaskContext, TaskDegraded
from invoicebot.kernel.wiring import ModuleDeps
from invoicebot.modules.bank import api as bank_api
from invoicebot.modules.bank import store as bank_store
from invoicebot.modules.bank.lines import Line, Read
from invoicebot.modules.expenses import capture_pick, capture_store, capture_task, drive, module, names
from invoicebot.modules.expenses.audit import audit_change
from invoicebot.modules.expenses.capture_store import Captured
from invoicebot.modules.expenses.records import ExpensesEnv
from invoicebot.modules.expenses.settings import ExpenseSettings
from invoicebot.store.invoices import create_invoice

pytestmark = pytest.mark.asyncio(loop_scope="session")

Pool = AsyncConnectionPool[AsyncConnection[Any]]

NOW = datetime(2026, 12, 2, 15, 0, tzinfo=UTC)
#: When the expense that waits was opened: R-G20's days before it take in the receipts' dates.
OPENED_AT = datetime(2026, 9, 30, 15, 0, tzinfo=UTC)
OWNER = CFG.owner.profile
SENDER = "capture-task-test"
BANK_PEN = {"code": "BA-PEN", "name": "Banco A", "currency": "PEN", "sheet_code": "BA"}
OTHER_PEN = {"code": "BB-PEN", "name": "Banco B", "currency": "PEN", "sheet_code": "BB"}
BANK_USD = {"code": "BA-USD", "name": "Banco A", "currency": "USD", "sheet_code": "BU"}
RUC = "20000000001"
ISSUER = "RESTAURANTE EJEMPLO SAC"
VENDOR = "Restaurante Ejemplo"
DOC = "FF02-2830"
OTHER_DOC = "FF02-2831"
TOTAL = "112.80"
WITH_TIP = "115.80"
#: Mid-month, so every day a payment could be on is in October's statement.
ISSUED = date(2026, 10, 15)
SHOWN = "15/10/2026"
LINE_KEY = ("BA-PEN", 2026, 10, 1)
ARG = "BA-PEN:2026-10:1"
QUESTIONS = {"GA-612", "GA-613"}
ARRIVED = f"Llegó la factura {DOC} de {ISSUER}: S/ {TOTAL}, del {SHOWN}. "
ASKS = f"{ARRIVED}Pago en Banco A · PEN el {SHOWN}: S/ {TOTAL}. ¿La registro en Gastos?"
ASKS_TIP = f"{ARRIVED}Pago en Banco A · PEN el {SHOWN}: S/ {WITH_TIP}, con S/ 3.00 de propina. ¿Es así?"
AWAITING = "G-2026-09-03"
AWAITED = (
    f"Llegó la factura {DOC} de {ISSUER}: S/ {TOTAL}. Si es del gasto {AWAITING}, adjúntala ahí. "
    "Mientras ese gasto espere su factura, no abro otro de ese proveedor por este monto."
)
ASKS_EXPENSE = (
    f"Llegó la factura {DOC} de {ISSUER}: S/ {TOTAL}. "
    f"El gasto {AWAITING} de ese proveedor espera su comprobante (pagado: {{paid}}). ¿Es de ese gasto?"
)
OTHER_RUC = "20000000002"
NO_STATEMENT = (
    f"{ARRIVED}Si se pagó por el banco, la registro cuando llegue el estado de cuenta de esos días. "
    "Si la pagaste en efectivo, toca el botón."
)
NO_PAYMENT = (
    f"{ARRIVED}No encuentro en el banco un pago que coincida. Si aparece, la registro. "
    "Si se pagó con otro monto o en otro día, elige el pago. Si fue en efectivo, toca el botón."
)
LISTED = f"{ARRIVED}En el banco hay {{count}} pagos que coinciden. Toca el que la pagó."
LISTED_TIP = (
    f"{ARRIVED}En el banco hay 2 pagos de ese día por un poco más. "
    "Toca el que la pagó: la diferencia queda como propina."
)
#: What the row of a line of the receipt's day says under its title.
LINE_ROW = f"{SHOWN} · Banco A · PEN: COMPRA POS RESTAURANTE"
#: The most characters a row's title and its description hold (R-K16).
TITLE_MAX, DESCRIPTION_MAX = 20, 72
#: The first row of the book's tab that holds a movement, and one further down.
SHEET_ROW = 7
OTHER_SHEET_ROW = 9


async def _wipe(conn: AsyncConnection[Any]) -> None:
    await clear_expenses(conn)
    await clear_catalog(conn)
    await conn.execute("DELETE FROM k_grants")
    await conn.execute("DELETE FROM invoices WHERE profile_id = %s", (SENDER,))
    await conn.execute("DELETE FROM k_people WHERE profile_id = %s", (SENDER,))


@pytest_asyncio.fixture(autouse=True, loop_scope="session")
async def _clean(db_pool: Pool) -> AsyncIterator[None]:
    async with db_pool.connection() as conn:
        await _wipe(conn)
        await conn.execute(
            "INSERT INTO k_people (profile_id, display_name, source, active, created_at) "
            "VALUES (%s, %s, 'config', true, %s) "
            "ON CONFLICT (profile_id) DO UPDATE SET active = true",
            (OWNER, "Dueño", NOW),
        )
    yield
    async with db_pool.connection() as conn:
        await _wipe(conn)


def _settings(*accounts: dict[str, str]) -> ExpenseSettings:
    return ExpenseSettings.model_validate({**SETTINGS, "accounts": list(accounts)})


def _line(amount: str = TOTAL, day: date = ISSUED) -> Line:
    return Line(day, "COMPRA POS RESTAURANTE", "out", Decimal(amount))


@dataclass
class _World:
    """The database, Drive, the book and the task context the receipts are decided with."""

    pool: Pool
    folders: FakeFolders
    sheet: FakeSheet
    env: ExpensesEnv
    task: TaskContext
    sent: list[OutboundMessage] = field(default_factory=list)

    def accounts(self, *accounts: dict[str, str]) -> None:
        """Change the accounts Gastos pays from."""
        self.env = replace(self.env, settings=_settings(*accounts))

    async def run(self) -> list[OutboundMessage]:
        """Run the task once and return what it queued, also when it raises."""
        before = await self._max_outbox()
        try:
            await capture_task.run(self.env, self.task)
        finally:
            self.sent = await self._sent(before)
        return self.sent

    async def _max_outbox(self) -> int:
        async with self.pool.connection() as conn:
            row = await (await conn.execute("SELECT coalesce(max(id), 0) FROM outbox")).fetchone()
        assert row is not None
        return int(row[0])

    async def _sent(self, after_id: int) -> list[OutboundMessage]:
        async with self.pool.connection() as conn:
            cur = await conn.execute("SELECT payload_json FROM outbox WHERE id > %s ORDER BY id", (after_id,))
            return [OutboundMessage.model_validate(found[0]) for found in await cur.fetchall()]

    async def statement(
        self, lines: Sequence[Line], *, code: str = "BA-PEN", month: int = 10, matched: bool = True
    ) -> None:
        """File the statement of ``code`` for that month of 2026 with ``lines``, matched to nothing."""
        total_out = sum((line.amount for line in lines if line.direction == "out"), Decimal("0.00"))
        total_in = sum((line.amount for line in lines if line.direction == "in"), Decimal("0.00"))
        read = Read(lines=tuple(lines), total_in=total_in, total_out=total_out, closing=total_in - total_out)
        async with self.pool.connection() as conn:
            await bank_store.record_statement(
                conn,
                account_code=code,
                year=2026,
                month=month,
                file_id=f"{code}-{month}",
                file_name=f"2026-{month}.pdf",
                total_in=read.total_in,
                total_out=read.total_out,
                closing_balance=read.closing,
                filed_by="yo",
            )
            assert await bank_store.save_lines(conn, code, 2026, month, read)
            if matched:
                assert await bank_store.save_matches(conn, code, 2026, month, {})

    async def receipt(self, doc: str = DOC, total: str = TOTAL, **changes: Any) -> int:
        """Save a waiting receipt of the issuer in soles, under a capture invoice that exists."""
        async with self.pool.connection() as conn:
            invoice_id = await create_invoice(conn, SENDER, "telegram")
            row = Captured(
                invoice_id=invoice_id,
                state="waiting",
                sender=SENDER,
                ruc=RUC,
                issuer_name=ISSUER,
                kind="factura",
                doc=doc,
                total=Decimal(total),
                currency="PEN",
                issued_on=ISSUED,
            )
            await capture_store.save(conn, replace(row, **changes))
        return invoice_id

    def keep_copy(self, invoice_id: int) -> None:
        """Give the receipt Gastos's own copy of its PDF, as taking it does."""
        source = self.env.data_dir / "capture.pdf"
        source.write_bytes(b"%PDF-1.4 the receipt")
        assert drive.keep_captured(self.env.data_dir, invoice_id, source)

    async def row(self, invoice_id: int) -> Captured:
        async with self.pool.connection() as conn:
            row = await capture_store.get(conn, invoice_id)
        assert row is not None
        return row

    async def state(self, invoice_id: int) -> str:
        return (await self.row(invoice_id)).state

    async def expenses(self) -> int:
        """Return how many expenses the receipts opened."""
        async with self.pool.connection() as conn:
            cur = await conn.execute(
                "SELECT count(*) FROM expenses_expenses WHERE year = 2026 AND month = 10"
            )
            row = await cur.fetchone()
        assert row is not None
        return int(row[0])


@pytest.fixture
def world(db_pool: Pool, tmp_path: Path) -> _World:
    folders, sheet = FakeFolders("root"), FakeSheet()
    env = ExpensesEnv(
        folders,
        sheet,
        _settings(BANK_PEN),
        tmp_path,
        ZoneInfo("America/Lima"),
        asyncio.Lock(),
        asyncio.Lock(),
        company_ruc=COMPANY_RUC,
    )
    deps = ModuleDeps(
        sunat=catalog_fake_sunat(),
        company_ruc=COMPANY_RUC,
        folders=folders,
        sheets=sheet,
        media=FakeMedia(),
        data_dir=tmp_path,
    )
    erp = ErpConfig(enabled=("expenses",), modules={"expenses": SETTINGS})
    built = module.build(erp, Roles(OWNER, frozenset()), deps)
    return _World(db_pool, folders, sheet, env, task_context(db_pool, built, NOW))


async def _vendor(world: _World, *, kind: str = "vendor", usual_category: bool = True, ruc: str = RUC) -> int:
    """Add the issuer to the catalog, with an earlier expense that gives its usual category."""
    async with world.pool.connection() as conn:
        party = await add_party(conn, VENDOR if ruc == RUC else "Otro Ejemplo", kind=kind, ruc=ruc)
        if usual_category:
            await conn.execute(
                "INSERT INTO expenses_expenses (number, year, month, nn, party_id, category_id, folder_name, "
                "invoice_state, invoice_doc, invoice_file_id, created_by, created_at) VALUES "
                "('G-2026-09-01', 2026, 9, 1, %s, %s, '01_Antes', 'filed', 'F001-1', 'invoice-file', %s, %s)",
                (party, await category_id(conn, "Combustible"), OWNER, NOW),
            )
    return party


async def _hand_row(
    world: _World,
    amount: str = TOTAL,
    *,
    day: date = ISSUED,
    sheet_row: int | None = None,
    expense_id: int | None = None,
) -> int:
    """Insert a hand-written book row of soles out that cites nothing, on the receipt's day unless given."""
    async with world.pool.connection() as conn:
        cur = await conn.execute(
            "INSERT INTO expenses_book_rows (origin, idem_key, sheet_code, row_date, date_text, concept, "
            "out_pen, state, kind, sheet_row, expense_id) "
            "VALUES ('owner', %s, 'BA', %s, 'x', 'Pago', %s, 'present', 'expense', %s, %s) RETURNING id",
            (uuid4().hex, day, Decimal(amount), sheet_row, expense_id),
        )
        found = await cur.fetchone()
    assert found is not None
    return int(found[0])


async def _grant_gastos(world: _World, profile: str = SENDER) -> None:
    async with world.pool.connection() as conn:
        await conn.execute(
            "INSERT INTO k_people (profile_id, display_name, source, active, created_at) "
            "VALUES (%s, 'Ana', 'config', true, %s) ON CONFLICT (profile_id) DO NOTHING",
            (profile, NOW),
        )
        await conn.execute(
            "INSERT INTO k_grants (profile_id, area, granted_by) VALUES (%s, 'gastos', %s)", (profile, OWNER)
        )


def _rules(sent: list[OutboundMessage]) -> list[str | None]:
    return [message.rule_id for message in sent]


def _keys(*nns: int) -> tuple[str, ...]:
    """Return the keys of those lines of October's statement, as a receipt's row holds them."""
    return tuple(f"BA-PEN:2026-10:{nn}" for nn in nns)


async def _new_line(world: _World, nn: int, amount: str = TOTAL) -> None:
    """Add an open line of the receipt's day to October's matched statement."""
    async with world.pool.connection() as conn:
        await conn.execute(
            "INSERT INTO bank_lines (account_code, year, month, nn, day, description, direction, amount) "
            "VALUES ('BA-PEN', 2026, 10, %s, %s, 'COMPRA POS RESTAURANTE', 'out', %s)",
            (nn, ISSUED, Decimal(amount)),
        )


def _line_button(world: _World, account: dict[str, str], amount: str = TOTAL, **changes: Any) -> Button:
    """Return the row ``capture_task`` builds for a line of ``account`` on the receipt's day."""
    [found] = _settings(account).accounts
    line = replace(bank_api.StatementLine(1, ISSUED, "COMPRA POS", "out", Decimal(amount)), **changes)
    row = Captured(1, "waiting", SENDER, RUC, ISSUER, "factura", DOC, Decimal(TOTAL), None, ISSUED)
    return capture_task.line_button(
        world.task.settings, found, row, bank_api.OpenLine(found.code, 2026, 10, line, None, False, None)
    )


def _buttons(message: OutboundMessage) -> list[tuple[str, str]]:
    return [(button.id, button.title) for button in message.buttons]


def _drop(invoice_id: int) -> tuple[str, str]:
    """The id and title of "No es un gasto", the last button of a text about a waiting receipt (R-G68)."""
    return (f"gas_capdrop_{invoice_id}", "No es un gasto")


def _body(message: OutboundMessage) -> str:
    """Return the text under the area heading."""
    return message.text.split("\n", 1)[1]


async def test_an_unknown_vendor_with_a_tip_line_is_asked_once(world: _World) -> None:
    """R-G60, R-G68: one GA-613 with its three buttons, the third "No es un gasto" and no "Después", and
    nothing more on the next run."""
    await world.statement([_line(WITH_TIP)])
    invoice_id = await world.receipt()

    [asked] = await world.run()
    again = await world.run()

    assert (asked.rule_id, asked.profile_id, _body(asked)) == ("GA-613", OWNER, ASKS_TIP)
    assert [(button.id, button.title) for button in asked.buttons] == [
        (f"gas_cap_{invoice_id}_{ARG}", "Sí, con propina"),
        (f"gas_capno_{invoice_id}_{ARG}", "No es ese pago"),
        _drop(invoice_id),
    ]
    assert again == []
    row = await world.row(invoice_id)
    assert (row.state, row.person, row.line) == ("asked", OWNER, LINE_KEY)


@pytest.mark.parametrize("in_catalog", [False, True], ids=["unknown-vendor", "vendor-without-an-expense"])
async def test_an_exact_line_without_a_usual_category_is_asked(world: _World, in_catalog: bool) -> None:
    """R-G60, R-G68: with nothing to take the category from, the exact line is proposed with GA-612; its
    third button is "No es un gasto", which carries the receipt alone."""
    await world.statement([_line()])
    if in_catalog:
        await _vendor(world, usual_category=False)
    invoice_id = await world.receipt()

    [asked] = await world.run()

    assert (asked.rule_id, _body(asked)) == ("GA-612", ASKS)
    assert [button.title for button in asked.buttons] == ["Registrar", "No es ese pago", "No es un gasto"]
    assert asked.buttons[2].id == f"gas_capdrop_{invoice_id}"
    assert await world.state(invoice_id) == "asked"
    assert await world.expenses() == 0


async def test_a_known_vendor_with_an_exact_line_is_opened_with_no_question(world: _World) -> None:
    """R-G60: usual category, exact line, currency read and the month in: only GA-617 is sent."""
    await world.statement([_line()])
    await _vendor(world)
    invoice_id = await world.receipt()
    world.keep_copy(invoice_id)

    sent = await world.run()

    assert _rules(sent) == ["GA-617", "GA-664"]
    row = await world.row(invoice_id)
    assert (row.state, row.person) == ("done", OWNER)
    assert await world.expenses() == 1


async def _unknown_currency(world: _World) -> dict[str, Any]:
    return {"currency": None}


async def _second_account_without_its_statement(world: _World) -> dict[str, Any]:
    world.accounts(BANK_PEN, OTHER_PEN)
    return {}


async def _line_answered_later(world: _World) -> dict[str, Any]:
    async with world.pool.connection() as conn:
        assert await bank_api.answer_line(conn, LINE_KEY, "later")
    return {}


async def _vendor_hidden(world: _World) -> dict[str, Any]:
    async with world.pool.connection() as conn:
        await conn.execute("UPDATE catalog_parties SET hidden_at = now() WHERE ruc = %s", (RUC,))
    return {}


async def _nothing(world: _World) -> dict[str, Any]:
    return {}


@pytest.mark.parametrize(
    ("spoil", "kind", "amount", "rule"),
    [
        (_unknown_currency, "vendor", TOTAL, "GA-612"),
        (_second_account_without_its_statement, "vendor", TOTAL, "GA-612"),
        (_line_answered_later, "vendor", TOTAL, "GA-612"),
        (_nothing, "customer", TOTAL, "GA-612"),
        (_vendor_hidden, "vendor", TOTAL, "GA-612"),
        (_nothing, "vendor", WITH_TIP, "GA-613"),
    ],
    ids=["currency-unknown", "statement-missing", "answered-later", "customer", "hidden", "tip"],
)
async def test_a_known_vendor_is_still_asked_when_one_condition_fails(
    world: _World, spoil: Any, kind: str, amount: str, rule: str
) -> None:
    """R-G60: each condition of opening alone, when it fails, turns the opening into a question."""
    await world.statement([_line(amount)])
    await _vendor(world, kind=kind)
    invoice_id = await world.receipt(**await spoil(world))

    sent = await world.run()

    assert _rules(sent) == [rule]
    assert await world.state(invoice_id) == "asked"
    assert await world.expenses() == 0


async def test_a_book_row_that_could_be_the_payment_turns_the_opening_into_a_question(world: _World) -> None:
    """R-G60, E-D849: the purchase may be in the book by hand on another line, so the free line is asked."""
    next_day = date(2026, 10, 16)
    await world.statement([_line(), _line(day=next_day)])
    await _vendor(world)
    row_id = await _hand_row(world, day=next_day)
    async with world.pool.connection() as conn:
        assert await bank_api.link_line(conn, ("BA-PEN", 2026, 10, 2), row_id)
    invoice_id = await world.receipt()

    sent = await world.run()

    assert (_rules(sent), _body(sent[0])) == (["GA-612"], ASKS)
    row = await world.row(invoice_id)
    assert (row.state, row.line) == ("asked", LINE_KEY)
    assert await world.expenses() == 0


@pytest.mark.parametrize(
    ("november_in", "rules", "state"), [(False, ["GA-612"], "asked"), (True, ["GA-617", "GA-664"], "done")]
)
async def test_a_receipt_near_the_month_end_needs_the_next_statement_too(
    world: _World, november_in: bool, rules: list[str], state: str
) -> None:
    """R-G60: the real payment can be a line of 02/11, so October alone does not open it."""
    await world.statement([_line(day=date(2026, 10, 30))])
    if november_in:
        await world.statement([Line(date(2026, 11, 5), "ABONO", "in", Decimal("10.00"))], month=11)
    await _vendor(world)
    invoice_id = await world.receipt(issued_on=date(2026, 10, 31))
    world.keep_copy(invoice_id)

    sent = await world.run()

    assert _rules(sent) == rules
    assert await world.state(invoice_id) == state


@pytest.mark.parametrize(("currency", "rules"), [(None, ["GA-612"]), ("PEN", [])], ids=["unknown", "soles"])
async def test_a_dollar_line_is_offered_only_when_the_currency_is_unknown(
    world: _World, currency: str | None, rules: list[str]
) -> None:
    """R-G58: with no currency the dollar account and USD 112.80 are named; a soles receipt skips it."""
    world.accounts(BANK_PEN, BANK_USD)
    await world.statement([_line()], code="BA-USD")
    await world.statement([_line("999.00")])
    await world.receipt(currency=currency)

    sent = await world.run()

    assert [rule for rule in _rules(sent) if rule in QUESTIONS] == rules
    if rules:
        assert _body(sent[0]) == (
            f"Llegó la factura {DOC} de {ISSUER}: {TOTAL}, del {SHOWN}. "
            f"Pago en Banco A · USD el {SHOWN}: USD {TOTAL}. ¿La registro en Gastos?"
        )


async def _answered_sale(world: _World) -> None:
    async with world.pool.connection() as conn:
        assert await bank_api.answer_line(conn, LINE_KEY, "sale")


async def _answered_gone(world: _World) -> None:
    # ``gone`` is what a difference question leaves when its book row left the book.
    async with world.pool.connection() as conn:
        await conn.execute(
            "UPDATE bank_lines SET answer = 'gone' "
            "WHERE account_code = %s AND year = %s AND month = %s AND nn = %s",
            LINE_KEY,
        )


async def _under_question(world: _World) -> None:
    async with world.pool.connection() as conn:
        await bank_api.mark_asked(conn, LINE_KEY)


async def _hand_row_of_its_amount(world: _World) -> None:
    await _hand_row(world)


@pytest.mark.parametrize(
    "taken",
    [_answered_sale, _answered_gone, _hand_row_of_its_amount],
    ids=["sale", "gone", "unlinked-row"],
)
async def test_a_line_that_is_not_free_is_never_proposed(world: _World, taken: Any) -> None:
    """R-G58: a line answered as something else, or already in the book, is no payment."""
    await world.statement([_line()])
    await taken(world)
    invoice_id = await world.receipt()

    sent = await world.run()

    assert [rule for rule in _rules(sent) if rule in QUESTIONS] == []
    assert await world.state(invoice_id) == "waiting"


async def test_a_line_under_its_own_unanswered_question_is_proposed_to_the_receipt(world: _World) -> None:
    """R-G58, E-D877: the receipt wins over an unanswered unknown-line question: GA-612 names the line."""
    await world.statement([_line()])
    await _under_question(world)
    invoice_id = await world.receipt()

    [asked] = await world.run()

    assert (asked.rule_id, _body(asked)) == ("GA-612", ASKS)
    row = await world.row(invoice_id)
    assert (row.state, row.line) == ("asked", LINE_KEY)


async def test_taking_a_line_under_question_closes_that_question(world: _World) -> None:
    """R-G58, E-D877: the opened expense links the line, so its question leaves the open lines and its old
    buttons are answered as stale."""
    await world.statement([_line()])
    await _vendor(world)
    await _under_question(world)
    invoice_id = await world.receipt()
    world.keep_copy(invoice_id)

    sent = await world.run()

    assert _rules(sent) == ["GA-617", "GA-664"]
    async with world.pool.connection() as conn:
        assert await bank_api.open_lines(conn) == []
        assert not await bank_api.answer_line(conn, LINE_KEY, "expense")


async def test_two_equal_receipts_and_one_line_never_open_alone(world: _World) -> None:
    """R-G60: the line could pay either, so the older is asked and the younger waits in silence."""
    await world.statement([_line()])
    await _vendor(world)
    older = await world.receipt()
    younger = await world.receipt(OTHER_DOC)

    sent = await world.run()

    assert [(m.rule_id, f"_{older}_" in m.buttons[0].id) for m in sent] == [("GA-612", True)]
    assert (await world.state(older), await world.state(younger)) == ("asked", "waiting")
    assert await world.expenses() == 0


async def test_one_person_is_asked_one_receipt_at_a_time(world: _World) -> None:
    """R-G60: the second receipt is asked only after the first is finished."""
    await world.statement([_line(), _line("50.00")])
    older = await world.receipt()
    younger = await world.receipt(OTHER_DOC, "50.00")

    first = await world.run()
    states = (await world.state(older), await world.state(younger))
    async with world.pool.connection() as conn:
        await capture_store.save(conn, replace(await world.row(older), state="done", line=None))
    second = await world.run()

    assert (_rules(first), states) == (["GA-612"], ("asked", "waiting"))
    assert _rules(second) == ["GA-612"]
    assert f"_{younger}_" in second[0].buttons[0].id
    assert await world.state(younger) == "asked"


async def test_a_refused_line_is_not_proposed_again(world: _World) -> None:
    """R-G58: the person said that line is not the payment."""
    await world.statement([_line()])
    invoice_id = await world.receipt(refused=(ARG,))

    sent = await world.run()

    assert [rule for rule in _rules(sent) if rule in QUESTIONS] == []
    assert await world.state(invoice_id) == "waiting"


async def test_an_asked_receipt_whose_line_was_linked_elsewhere_waits_again(world: _World) -> None:
    """R-G58: the question lost its line: waiting with no line and no person, and no message."""
    await world.statement([_line()])
    invoice_id = await world.receipt(state="asked", person=OWNER, line=LINE_KEY)
    row_id = await _hand_row(world)
    async with world.pool.connection() as conn:
        assert await bank_api.link_line(conn, LINE_KEY, row_id)

    sent = await world.run()

    assert sent == []
    row = await world.row(invoice_id)
    assert (row.state, row.line, row.person) == ("waiting", None, None)


async def test_an_asked_receipt_whose_document_reached_gastos_is_known(world: _World) -> None:
    """R-G57: the expense was registered by hand while the question was open."""
    await world.statement([_line()])
    party = await _vendor(world, usual_category=False)
    async with world.pool.connection() as conn:
        await conn.execute(
            "INSERT INTO expenses_expenses (number, year, month, nn, party_id, category_id, folder_name, "
            "invoice_state, invoice_doc, invoice_file_id, created_by, created_at) VALUES "
            "('G-2026-09-02', 2026, 9, 2, %s, %s, '02_Mano', 'filed', %s, 'invoice-file', %s, %s)",
            (party, await category_id(conn, "Combustible"), DOC, OWNER, NOW),
        )
    invoice_id = await world.receipt(state="asked", person=OWNER, line=LINE_KEY)

    sent = await world.run()

    assert sent == []
    row = await world.row(invoice_id)
    assert (row.state, row.line) == ("known", None)


@pytest.mark.parametrize(
    "open_row",
    [{"state": "waiting"}, {"state": "asked", "person": OWNER, "line": LINE_KEY, "tapped": True}],
    ids=["waiting", "asked"],
)
async def test_an_open_receipt_of_a_remembered_vendor_is_dropped(
    world: _World, open_row: dict[str, Any]
) -> None:
    """R-G68: a receipt still open after "Ninguno es un gasto" is dropped, unasked, and holds no line."""
    await world.statement([_line()])
    await _vendor(world)
    invoice_id = await world.receipt(**open_row)
    async with world.pool.connection() as conn:
        await capture_store.drop_vendor(conn, RUC, ISSUER, OWNER)

    sent = await world.run()

    assert sent == []
    row = await world.row(invoice_id)
    assert (row.state, row.person, row.line, row.tapped) == ("dropped", None, None, False)
    assert await world.expenses() == 0


@pytest.mark.parametrize("holds_gastos", [True, False])
async def test_the_sender_is_asked_only_while_holding_gastos(world: _World, holds_gastos: bool) -> None:
    """R-G60: a sender with the area is told; for any other sender the owner is."""
    await world.statement([_line()])
    if holds_gastos:
        await _grant_gastos(world)
    invoice_id = await world.receipt()

    [asked] = await world.run()

    person = SENDER if holds_gastos else OWNER
    assert asked.profile_id == person
    assert (await world.row(invoice_id)).person == person


async def test_a_person_who_lost_gastos_hands_the_question_to_the_owner(world: _World) -> None:
    """R-G60: the asked row waits with no person, and the next run asks the owner."""
    await world.statement([_line()])
    invoice_id = await world.receipt(state="asked", person=SENDER, line=LINE_KEY)

    first = await world.run()
    released = await world.row(invoice_id)
    second = await world.run()

    assert first == []
    assert (released.state, released.person, released.line) == ("waiting", None, None)
    assert [(m.rule_id, m.profile_id) for m in second] == [("GA-612", OWNER)]
    assert (await world.row(invoice_id)).person == OWNER


async def _two_to_open(world: _World) -> tuple[int, int]:
    """Two receipts of a known vendor, each with its own exact line: both open with no question."""
    await world.statement([_line(), _line("50.00")])
    await _vendor(world)
    return await world.receipt(), await world.receipt(OTHER_DOC, "50.00")


async def test_drive_down_for_one_receipt_does_not_stop_the_next(world: _World) -> None:
    """R-G60: the first stays ready for the next run, the second is opened, and the run is degraded."""
    first, second = await _two_to_open(world)
    world.folders.fail("child")

    with pytest.raises(TaskDegraded):
        await world.run()

    assert (await world.state(first), await world.state(second)) == ("ready", "done")
    assert _rules(world.sent) == ["GA-618", "GA-664"]


@pytest.mark.parametrize("unexpected", [False, True], ids=["line-taken", "unexpected-error"])
async def test_a_failure_inside_one_opening_does_not_stop_the_next(
    world: _World, monkeypatch: pytest.MonkeyPatch, unexpected: bool
) -> None:
    """R-G60: LineTaken, or any error, leaves the first ready; the second is opened, the run degraded."""
    first, second = await _two_to_open(world)
    real = bank_api.link_line
    calls = 0

    async def fail_once(conn: Any, key: bank_api.LineKey, row_id: int) -> bool:
        nonlocal calls
        calls += 1
        if calls == 1 and unexpected:
            raise RuntimeError("an error the task does not know")
        return calls > 1 and await real(conn, key, row_id)

    monkeypatch.setattr(bank_api, "link_line", fail_once)

    with pytest.raises(TaskDegraded):
        await world.run()

    assert (await world.state(first), await world.state(second)) == ("ready", "done")
    assert await world.expenses() == 1


async def test_without_the_companys_ruc_nothing_is_read(world: _World) -> None:
    """R-G57: the task does nothing, not even set the start marker."""
    world.env = replace(world.env, company_ruc="")
    await world.statement([_line()])
    invoice_id = await world.receipt()

    sent = await world.run()

    async with world.pool.connection() as conn:
        marker = await (await conn.execute("SELECT count(*) FROM expenses_captured_start")).fetchone()
    assert (sent, marker) == ([], (0,))
    assert await world.state(invoice_id) == "waiting"


async def _awaiting_expense(
    world: _World, paid: str | None = None, *, created_by: str = OWNER, nn: int = 3
) -> int:
    """Add an expense of the issuer, of September, whose invoice is missing, with ``paid`` paid on it.

    The first one adds the issuer to the catalog. Number ``nn`` 3 is ``AWAITING``. Returns its id.
    """
    async with world.pool.connection() as conn:
        known = await (await conn.execute("SELECT id FROM catalog_parties WHERE ruc = %s", (RUC,))).fetchone()
        party = known[0] if known else await add_party(conn, VENDOR, ruc=RUC)
        cur = await conn.execute(
            "INSERT INTO expenses_expenses (number, year, month, nn, party_id, category_id, folder_name, "
            "invoice_state, created_by, created_at) "
            "VALUES (%s, 2026, 9, %s, %s, %s, %s, 'missing', %s, %s) RETURNING id",
            (
                f"G-2026-09-{nn:02d}",
                nn,
                party,
                await category_id(conn, "Combustible"),
                f"{nn:02d}_Espera",
                created_by,
                OPENED_AT,
            ),
        )
        found = await cur.fetchone()
        assert found is not None
        if paid:
            await conn.execute(
                "INSERT INTO expenses_payments (expense_id, account_code, paid_on, amount, currency, "
                "direction, created_by, created_at) VALUES (%s, 'BA-PEN', %s, %s, 'PEN', 'out', %s, %s)",
                (found[0], ISSUED, Decimal(paid), OWNER, NOW),
            )
    return int(found[0])


async def _invoice_of(world: _World, expense_id: int) -> tuple[str, str | None]:
    """Return the expense's invoice state and number."""
    async with world.pool.connection() as conn:
        cur = await conn.execute(
            "SELECT invoice_state, invoice_doc FROM expenses_expenses WHERE id = %s", (expense_id,)
        )
        found = await cur.fetchone()
    assert found is not None
    return found[0], found[1]


async def _receipt_with_copy(world: _World, doc: str = DOC, **changes: Any) -> int:
    invoice_id = await world.receipt(doc, **changes)
    world.keep_copy(invoice_id)
    return invoice_id


async def _other_line(world: _World, month: int = 10) -> None:
    """File that month's statement, matched, with one line no receipt here fits."""
    await world.statement([_line("999.00", date(2026, month, 5))], month=month)


async def test_a_vendor_with_an_expense_awaiting_its_invoice_is_told_once(world: _World) -> None:
    """R-G57, R-G68: GA-616 names that expense once, with "No es un gasto" alone, and keeps which expense
    it named; the receipt's line is not asked about and nothing opens."""
    await world.statement([_line()])
    expense_id = await _awaiting_expense(world)
    invoice_id = await world.receipt()

    [told] = await world.run()
    again = await world.run()

    assert (told.rule_id, told.profile_id, _body(told)) == ("GA-616", OWNER, AWAITED)
    assert _buttons(told) == [_drop(invoice_id)]
    assert again == []
    row = await world.row(invoice_id)
    assert (row.state, row.line, row.told) == ("waiting", None, "GA-616")
    assert row.asked_expense == expense_id
    assert await world.expenses() == 0


def _keep_photo_copy(world: _World, invoice_id: int) -> None:
    """Give the receipt Gastos's own copy of its photo and none of a PDF, as taking a parked receipt does."""
    source = world.env.data_dir / "capture.jpg"
    source.write_bytes(b"jpeg of a ticket")
    assert drive.keep_captured(world.env.data_dir, invoice_id, source)


async def test_a_receipt_with_only_its_photo_is_not_held_behind_an_awaiting_expense(world: _World) -> None:
    """R-G63, D260: a photo cannot be an invoice, so the awaiting expense is not named; the line is asked."""
    await world.statement([_line(WITH_TIP)])
    await _awaiting_expense(world)
    invoice_id = await world.receipt()
    _keep_photo_copy(world, invoice_id)

    sent = await world.run()

    assert _rules(sent) == ["GA-613"]
    assert await world.state(invoice_id) == "asked"


async def test_an_expense_with_the_photo_of_its_receipt_does_not_await_another_receipt(world: _World) -> None:
    """R-G63, D260: the photo-backed expense waits only for its own capture invoice's PDF."""
    await world.statement([_line(WITH_TIP)])
    expense_id = await _awaiting_expense(world)
    async with world.pool.connection() as conn:
        await conn.execute(
            "INSERT INTO expenses_documents (expense_id, kind, expected, label, created_by, created_at) "
            "VALUES (%s, 'other', false, %s, %s, %s)",
            (expense_id, names.PHOTO_LABEL, OWNER, NOW),
        )
    invoice_id = await _receipt_with_copy(world)

    sent = await world.run()

    assert _rules(sent) == ["GA-613"]
    assert await world.state(invoice_id) == "asked"


async def test_an_awaiting_expense_paid_another_amount_does_not_block(world: _World) -> None:
    """R-G57: with 50.00 paid on it, that expense is not of this receipt of 112.80: the line is asked."""
    await world.statement([_line(WITH_TIP)])
    await _awaiting_expense(world, paid="50.00")
    invoice_id = await world.receipt()

    sent = await world.run()

    assert _rules(sent) == ["GA-613"]
    assert await world.state(invoice_id) == "asked"


async def test_a_receipt_is_told_of_the_missing_statement_then_of_no_payment_then_asked(
    world: _World,
) -> None:
    """R-G61, R-G62, R-G68: GA-623 once while the month is not in, GA-615 once when it is, each with the
    cash button of a receipt in soles and then "No es un gasto", and the question for a line."""
    invoice_id = await world.receipt()

    [no_statement] = await world.run()
    still_missing = await world.run()
    await _other_line(world)
    [no_payment] = await world.run()
    still_none = await world.run()
    async with world.pool.connection() as conn:
        # The receipt's line becomes an open line of the matched statement.
        await conn.execute(
            "INSERT INTO bank_lines (account_code, year, month, nn, day, description, direction, amount) "
            "VALUES ('BA-PEN', 2026, 10, 2, %s, 'COMPRA POS RESTAURANTE', 'out', %s)",
            (ISSUED, Decimal(TOTAL)),
        )
    asked = await world.run()

    assert (no_statement.rule_id, no_statement.profile_id, _body(no_statement)) == (
        "GA-623",
        OWNER,
        NO_STATEMENT,
    )
    cash = [
        (f"gas_capbank_{invoice_id}_PEN", "Pagada por el banco"),
        (f"gas_capcash_{invoice_id}_PEN", "Fue en efectivo"),
        _drop(invoice_id),
    ]
    assert _buttons(no_statement) == cash
    assert (no_payment.rule_id, _body(no_payment)) == ("GA-615", NO_PAYMENT)
    assert _buttons(no_payment) == [(f"gas_capmore_{invoice_id}_0", "Elegir el pago"), *cash]
    assert (still_missing, still_none) == ([], [])
    assert _rules(asked) == ["GA-612"]
    assert await world.state(invoice_id) == "asked"


async def _statement_in(world: _World) -> None:
    await _other_line(world)


async def _month_closed(world: _World) -> None:
    async with world.pool.connection() as conn:
        await bank_store.close_months(conn, "BA-PEN", [(2026, 10)], OWNER)


@pytest.mark.parametrize("month_in", [_statement_in, _month_closed], ids=["statement", "closed"])
async def test_no_line_with_the_month_in_is_told_once(world: _World, month_in: Any) -> None:
    """R-G61: GA-615 once over two runs; a month closed without a statement counts as in."""
    await month_in(world)
    invoice_id = await world.receipt()

    first = await world.run()
    second = await world.run()

    assert (_rules(first), second) == (["GA-615"], [])
    assert (await world.row(invoice_id)).told == "GA-615"


async def test_a_sender_holding_gastos_is_the_one_told(world: _World) -> None:
    """R-G60: what is said while a receipt waits goes to its sender when they hold the area."""
    await _other_line(world)
    await _grant_gastos(world)
    await world.receipt()

    [told] = await world.run()

    assert (told.rule_id, told.profile_id) == ("GA-647", SENDER)


async def test_a_sender_who_is_an_admin_gets_elegir_el_pago(world: _World) -> None:
    """R-G65, R-G68: a sender who holds ``gastos`` and ``admin`` sees the bank: GA-615, with "Elegir el
    pago", the cash button and "No es un gasto"."""
    await _other_line(world)
    await _grant_gastos(world)
    async with world.pool.connection() as conn:
        await conn.execute(
            "INSERT INTO k_grants (profile_id, area, granted_by) VALUES (%s, 'admin', %s)", (SENDER, OWNER)
        )
    await world.receipt()

    [told] = await world.run()

    assert (told.rule_id, told.profile_id) == ("GA-615", SENDER)
    assert [button.title for button in told.buttons] == [
        "Elegir el pago",
        "Pagada por el banco",
        "Fue en efectivo",
        "No es un gasto",
    ]


async def test_a_sender_who_is_not_an_admin_gets_no_elegir_el_pago(world: _World) -> None:
    """R-G65, R-G61, R-G68: the bank's open lines are an admin's to see: a sender who only holds
    ``gastos`` is told GA-647, the text of GA-615 without "Elegir el pago", once, with the cash button and
    "No es un gasto"."""
    await _other_line(world)
    await _grant_gastos(world)
    await world.receipt()

    [told] = await world.run()
    again = await world.run()

    assert told.text.endswith(
        "No encuentro en el banco un pago que coincida. Si aparece, la registro. "
        "Si fue en efectivo, toca el botón."
    )
    assert [button.title for button in told.buttons] == [
        "Pagada por el banco",
        "Fue en efectivo",
        "No es un gasto",
    ]
    assert again == []


async def test_a_receipt_at_the_month_end_waits_for_the_next_statement(world: _World) -> None:
    """R-G61: a receipt of 31/10 with October in and November not gets GA-623, then GA-615 once."""
    await _other_line(world)
    await world.receipt(issued_on=date(2026, 10, 31))

    october_only = await world.run()
    await _other_line(world, month=11)
    both = await world.run()
    again = await world.run()

    assert (_rules(october_only), _rules(both), again) == (["GA-623"], ["GA-615"], [])


async def test_an_unknown_currency_needs_the_dollar_statement_too(world: _World) -> None:
    """R-G61: with the currency unknown, the dollar account's missing month keeps it at GA-623."""
    world.accounts(BANK_PEN, BANK_USD)
    await _other_line(world)
    await world.receipt(currency=None)

    sent = await world.run()

    assert _rules(sent) == ["GA-623"]


async def _held_by_a_question(world: _World) -> None:
    await world.receipt(OTHER_DOC, state="asked", person=OWNER, line=LINE_KEY)


async def test_a_line_held_by_another_receipt_brings_no_message(world: _World) -> None:
    """R-G61: the line may still become this receipt's payment, so it is not told there is none."""
    await world.statement([_line()])
    await _held_by_a_question(world)
    invoice_id = await world.receipt()

    sent = await world.run()

    row = await world.row(invoice_id)
    assert (sent, row.state, row.told) == ([], "waiting", None)


@pytest.mark.parametrize("busy", [_held_by_a_question, _under_question], ids=["held", "unknown-line"])
async def test_a_refused_line_in_another_question_does_not_hold_the_message_back(
    world: _World, busy: Any
) -> None:
    """R-G61, R-G58: the receipt refused that line, so it can never be its payment: GA-615 is told."""
    await world.statement([_line()])
    await busy(world)
    invoice_id = await world.receipt(refused=(ARG,))

    sent = await world.run()

    assert _rules(sent) == ["GA-615"]
    assert (await world.row(invoice_id)).told == "GA-615"


async def _nothing_filed(world: _World) -> None:
    return None


async def _row_in_the_book(world: _World) -> None:
    await _other_line(world)
    await _hand_row(world, sheet_row=SHEET_ROW)


@pytest.mark.parametrize("told", ["GA-624", "GA-625"])
@pytest.mark.parametrize(
    ("bank", "said"),
    [(_nothing_filed, []), (_statement_in, ["GA-615"]), (_row_in_the_book, ["GA-627"])],
    ids=["no-statement", "month-in", "book-row"],
)
async def test_after_the_answer_to_a_tap_the_notice_follows_once_the_statements_are_in(
    world: _World, told: str, bank: Any, said: list[str]
) -> None:
    """R-G61: after GA-624 or GA-625, GA-615 or GA-627 once when the statements are in; before, nothing."""
    await bank(world)
    invoice_id = await world.receipt(told=told)

    first = await world.run()
    again = await world.run()

    assert (_rules(first), again) == (said, [])
    assert (await world.row(invoice_id)).told == (said[0] if said else told)


@pytest.mark.parametrize("told", ["GA-631", "GA-634"])
async def test_after_a_text_about_the_waiting_expense_the_missing_statement_is_said(
    world: _World, told: str
) -> None:
    """R-G61, R-G63: a receipt last told GA-631 or GA-634, no longer held by an expense, gets GA-623."""
    invoice_id = await world.receipt(told=told)

    sent = await world.run()

    assert _rules(sent) == ["GA-623"]
    assert (await world.row(invoice_id)).told == "GA-623"


async def test_an_unknown_currency_gets_a_cash_button_for_each(world: _World) -> None:
    """R-G62, R-G68: with the currency unknown the tap says which: one button for soles, one for dollars,
    and "No es un gasto" after them."""
    invoice_id = await world.receipt(currency=None)

    [told] = await world.run()

    assert told.rule_id == "GA-623"
    assert _buttons(told) == [
        (f"gas_capbank_{invoice_id}_PEN", "Banco en soles"),
        (f"gas_capcash_{invoice_id}_PEN", "Efectivo en soles"),
        (f"gas_capcash_{invoice_id}_USD", "Efectivo en dólares"),
        _drop(invoice_id),
    ]


async def test_no_payment_for_an_unknown_currency_carries_four_buttons(world: _World) -> None:
    """R-G65, R-G68: GA-615 for a receipt of unknown currency: "Elegir el pago", a cash button for each
    currency and "No es un gasto"."""
    await _other_line(world)
    invoice_id = await world.receipt(currency=None)

    [told] = await world.run()

    assert told.rule_id == "GA-615"
    assert _buttons(told) == [
        (f"gas_capmore_{invoice_id}_0", "Elegir el pago"),
        (f"gas_capbank_{invoice_id}_PEN", "Banco en soles"),
        (f"gas_capcash_{invoice_id}_PEN", "Efectivo en soles"),
        (f"gas_capcash_{invoice_id}_USD", "Efectivo en dólares"),
        _drop(invoice_id),
    ]


async def test_the_notice_of_a_book_row_carries_the_cash_button(world: _World) -> None:
    """R-G62, R-G68: GA-627 carries the cash button too, the row it names may be of another expense, and
    "No es un gasto" after it."""
    await _row_in_the_book(world)
    invoice_id = await world.receipt()

    [told] = await world.run()

    assert (told.rule_id, _buttons(told)) == (
        "GA-627",
        [
            (f"gas_capbank_{invoice_id}_PEN", "Pagada por el banco"),
            (f"gas_capcash_{invoice_id}_PEN", "Fue en efectivo"),
            _drop(invoice_id),
        ],
    )


@pytest.mark.parametrize("linked", [True, False], ids=["linked", "not-linked-yet"])
async def test_a_hand_row_that_could_be_the_payment_is_named_once(world: _World, linked: bool) -> None:
    """R-G61: GA-627 names the row's amount, date and sheet row, once, in place of GA-615.

    The row holds total plus tip on the receipt's date. Linked, it took the bank line; not linked yet,
    it hides the line: either way no line is open.
    """
    await world.statement([_line(WITH_TIP)])
    row_id = await _hand_row(world, WITH_TIP, sheet_row=SHEET_ROW)
    if linked:
        async with world.pool.connection() as conn:
            assert await bank_api.link_line(conn, LINE_KEY, row_id)
    invoice_id = await world.receipt()

    [told] = await world.run()
    again = await world.run()

    assert (told.rule_id, told.profile_id, _body(told)) == (
        "GA-627",
        OWNER,
        f"{ARRIVED}El libro ya tiene una fila de S/ {WITH_TIP} del {SHOWN} (fila {SHEET_ROW}), "
        "así que no la registré. Si esa fila es de otro gasto y esta se pagó en efectivo, toca el botón.",
    )
    assert again == []
    row = await world.row(invoice_id)
    assert (row.state, row.told) == ("waiting", "GA-627")


async def test_a_hand_row_of_another_amount_is_not_the_payment(world: _World) -> None:
    """R-G61: a row of 50.00 could not pay 112.80: GA-615."""
    await _other_line(world)
    await _hand_row(world, "50.00", sheet_row=SHEET_ROW)
    await world.receipt()

    sent = await world.run()

    assert _rules(sent) == ["GA-615"]


async def test_a_row_of_another_expense_two_days_away_is_named(world: _World) -> None:
    """R-G61: a row of the total within three days could be the payment, whatever expense it is of."""
    await _other_line(world)
    await _vendor(world)
    async with world.pool.connection() as conn:
        found = await (await conn.execute("SELECT id FROM expenses_expenses")).fetchone()
    assert found is not None
    await _hand_row(world, day=date(2026, 10, 17), sheet_row=OTHER_SHEET_ROW, expense_id=found[0])
    await world.receipt()

    [told] = await world.run()

    assert (told.rule_id, _body(told)) == (
        "GA-627",
        f"{ARRIVED}El libro ya tiene una fila de S/ {TOTAL} del 17/10/2026 (fila {OTHER_SHEET_ROW}), "
        "así que no la registré. Si esa fila es de otro gasto y esta se pagó en efectivo, toca el botón.",
    )


async def test_a_row_not_yet_on_the_sheet_is_named_once_it_has_its_number(world: _World) -> None:
    """R-G61: GA-627 names a sheet row, so a row still without one is waited for, with no GA-615."""
    await _other_line(world)
    row_id = await _hand_row(world)
    invoice_id = await world.receipt()

    before = await world.run()
    async with world.pool.connection() as conn:
        await conn.execute("UPDATE expenses_book_rows SET sheet_row = %s WHERE id = %s", (SHEET_ROW, row_id))
    after = await world.run()

    assert (before, _rules(after)) == ([], ["GA-627"])
    assert (await world.row(invoice_id)).told == "GA-627"


async def test_a_receipt_that_is_certainly_the_waiting_expenses_is_filed_alone(world: _World) -> None:
    """R-G63: the only waiting expense, paid the total, and a copy on disk: no question, GA-019, done."""
    expense_id = await _awaiting_expense(world, paid=TOTAL)
    invoice_id = await _receipt_with_copy(world)

    sent = await world.run()
    again = await world.run()

    assert (_rules(sent), again) == (["GA-019"], [])
    assert await _invoice_of(world, expense_id) == ("filed", DOC)
    row = await world.row(invoice_id)
    assert (row.state, row.expense_id) == ("done", expense_id)


async def test_two_receipts_of_the_vendor_are_each_asked_and_none_is_filed_alone(world: _World) -> None:
    """R-G63: with another receipt of the vendor still looking for its payment, nothing is certain."""
    expense_id = await _awaiting_expense(world, paid=TOTAL)
    first = await _receipt_with_copy(world)
    second = await _receipt_with_copy(world, OTHER_DOC)

    sent = await world.run()

    assert _rules(sent) == ["GA-631", "GA-631"]
    assert [message.buttons[0].id for message in sent] == [
        f"gas_capexp_{first}_{expense_id}",
        f"gas_capexp_{second}_{expense_id}",
    ]
    assert await _invoice_of(world, expense_id) == ("missing", None)


async def test_a_number_ga_020_already_offered_for_the_expense_makes_it_a_question(world: _World) -> None:
    """R-G63: GA-020 asked about another number for that expense: GA-631, nothing filed alone."""
    expense_id = await _awaiting_expense(world, paid=TOTAL)
    async with world.pool.connection() as conn:
        await audit_change(conn, NOW, "bot", "invoice_asked", AWAITING, {"docs": [OTHER_DOC]})
    await _receipt_with_copy(world)

    sent = await world.run()

    assert _rules(sent) == ["GA-631"]
    assert await _invoice_of(world, expense_id) == ("missing", None)


async def test_an_unpaid_waiting_expense_is_asked_about_once_to_its_creator(world: _World) -> None:
    """R-G63, R-G68: GA-631 to the sender who created the expense, with both buttons and "No es un
    gasto"; the expense is kept."""
    await _grant_gastos(world)
    expense_id = await _awaiting_expense(world, created_by=SENDER)
    invoice_id = await _receipt_with_copy(world)

    [asked] = await world.run()
    again = await world.run()

    assert (asked.rule_id, asked.profile_id, _body(asked)) == (
        "GA-631",
        SENDER,
        ASKS_EXPENSE.format(paid="ninguno"),
    )
    assert _buttons(asked) == [
        (f"gas_capexp_{invoice_id}_{expense_id}", "Sí, adjuntarla"),
        (f"gas_capnoexp_{invoice_id}_{expense_id}", "No, es otro gasto"),
        _drop(invoice_id),
    ]
    assert again == []
    row = await world.row(invoice_id)
    assert (row.state, row.person, row.told, row.asked_expense) == ("waiting", None, "GA-631", expense_id)


async def test_an_expense_another_person_created_is_asked_about_to_the_owner(world: _World) -> None:
    """R-G63, R-G23: the sender holds the area but did not create the expense: the owner is asked."""
    await _grant_gastos(world)
    await _awaiting_expense(world, paid="113.00")
    await _receipt_with_copy(world)

    [asked] = await world.run()

    assert (asked.rule_id, asked.profile_id) == ("GA-631", OWNER)
    assert _body(asked) == ASKS_EXPENSE.format(paid="S/ 113.00")


async def test_when_another_expense_becomes_the_one_that_waits_it_is_asked_about(world: _World) -> None:
    """R-G63: GA-631 was about an expense that no longer waits: it is said again, about the other."""
    gone = await _awaiting_expense(world)
    other = await _awaiting_expense(world, nn=4)
    invoice_id = await _receipt_with_copy(world, told="GA-631", asked_expense=gone)
    async with world.pool.connection() as conn:
        await conn.execute(
            "UPDATE expenses_expenses SET invoice_state = 'not_applicable' WHERE id = %s", (gone,)
        )

    [asked] = await world.run()

    assert (asked.rule_id, asked.buttons[0].id) == ("GA-631", f"gas_capexp_{invoice_id}_{other}")
    assert (await world.row(invoice_id)).asked_expense == other


async def test_a_receipt_told_to_attach_by_hand_is_asked_once_a_button_can_file_it(world: _World) -> None:
    """R-G63: told GA-616 while it had no copy; with the copy on disk GA-631 follows."""
    await _awaiting_expense(world)
    invoice_id = await _receipt_with_copy(world, told="GA-616")

    sent = await world.run()

    assert _rules(sent) == ["GA-631"]
    assert (await world.row(invoice_id)).told == "GA-631"


async def test_a_receipt_of_unknown_currency_and_an_unpaid_expense_is_attached_by_hand(world: _World) -> None:
    """R-G63, R-G68: nothing says which currency to file it in, so no button can: GA-616, once, with "No
    es un gasto" alone."""
    await _awaiting_expense(world)
    invoice_id = await _receipt_with_copy(world, currency=None)

    [told] = await world.run()
    again = await world.run()

    assert (told.rule_id, _buttons(told), again) == ("GA-616", [_drop(invoice_id)], [])


async def test_an_expense_paid_in_soles_is_asked_about_for_a_dollar_receipt(world: _World) -> None:
    """R-G67: GA-631 names both amounts; nothing is filed alone, though a dollar line pays it exactly."""
    world.accounts(BANK_PEN, BANK_USD)
    await world.statement([_line("100.00")], code="BA-USD")
    expense_id = await _awaiting_expense(world, paid="375.00")
    invoice_id = await _receipt_with_copy(world, total="100.00", currency="USD")

    [asked] = await world.run()

    assert asked.rule_id == "GA-631"
    assert "USD 100.00" in _body(asked)
    assert "pagado: S/ 375.00" in _body(asked)
    assert await _invoice_of(world, expense_id) == ("missing", None)
    row = await world.row(invoice_id)
    assert (row.state, row.told, row.asked_expense) == ("waiting", "GA-631", expense_id)
    assert await world.expenses() == 0


async def test_a_dollar_receipt_without_its_copy_is_attached_by_hand_to_the_one_paid_in_soles(
    world: _World,
) -> None:
    """R-G67, R-G63, R-G68: with no copy of the PDF no button can file it: GA-616 once, which carries
    only "No es un gasto", and the receipt waits."""
    await _awaiting_expense(world, paid="375.00")
    invoice_id = await world.receipt(total="100.00", currency="USD")

    [told] = await world.run()
    again = await world.run()

    assert (told.rule_id, _buttons(told), again) == ("GA-616", [_drop(invoice_id)], [])
    row = await world.row(invoice_id)
    assert (row.state, row.told) == ("waiting", "GA-616")


async def test_a_refused_expense_no_longer_holds_the_receipt_back(world: _World) -> None:
    """R-G63: the waiting expense is one a person said it is not of: the receipt goes on to its bank
    line and gets an expense of its own, at the decision and at the opening; the refused one still waits."""
    await world.statement([_line()])
    refused = await _awaiting_expense(world)
    invoice_id = await _receipt_with_copy(world, refused_expenses=(refused,))

    sent = await world.run()

    assert _rules(sent) == ["GA-617", "GA-664"]
    row = await world.row(invoice_id)
    assert (row.state, row.expense_id not in (None, refused)) == ("done", True)
    assert await _invoice_of(world, refused) == ("missing", None)


async def test_drive_down_at_the_filing_does_not_stop_the_openings(world: _World) -> None:
    """R-G63: the filing fails: that receipt still waits, the next one is opened, the run is degraded."""
    await world.statement([_line("50.00")])
    expense_id = await _awaiting_expense(world, paid=TOTAL)
    filed = await _receipt_with_copy(world)
    await _vendor(world, ruc=OTHER_RUC)
    opened = await world.receipt(OTHER_DOC, "50.00", ruc=OTHER_RUC)
    world.folders.fail("put_file")

    with pytest.raises(TaskDegraded):
        await world.run()

    assert (await world.state(filed), await world.state(opened)) == ("waiting", "done")
    assert await _invoice_of(world, expense_id) == ("missing", None)


@pytest.mark.parametrize(("limit", "warned"), [(0.0, True), (None, False)], ids=["slow", "default"])
async def test_a_slow_decide_phase_is_logged_with_its_count(
    world: _World,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    limit: float | None,
    warned: bool,
) -> None:
    """R-G63: the decide phase holds the env lock: one warning with the count when it is slow, else none."""
    await world.receipt()
    await world.receipt(OTHER_DOC)
    if limit is not None:
        monkeypatch.setattr(capture_task, "_SLOW_SECONDS", limit)

    with caplog.at_level(logging.WARNING, logger=capture_task.__name__):
        await world.run()

    slow = [record.getMessage() for record in caplog.records if "held the lock" in record.getMessage()]
    assert (len(slow), all("deciding 2 " in message for message in slow)) == (int(warned), True)


@pytest.mark.parametrize("state", ["done", "opened"])
async def test_an_expense_another_receipt_opened_is_asked_about_not_filed_on(
    world: _World, state: str
) -> None:
    """R-G63: another receipt opened that expense and its PDF is not on it yet: GA-631, nothing filed."""
    expense_id = await _awaiting_expense(world, paid=TOTAL)
    await world.receipt(OTHER_DOC, state=state, expense_id=expense_id)
    invoice_id = await _receipt_with_copy(world)

    sent = await world.run()

    assert [message.rule_id for message in sent if message.rule_id in {"GA-019", "GA-631"}] == ["GA-631"]
    assert await _invoice_of(world, expense_id) == ("missing", None)
    row = await world.row(invoice_id)
    assert (row.state, row.told) == ("waiting", "GA-631")


@pytest.mark.parametrize(
    ("issued", "said"),
    [(date(2026, 9, 14), "GA-631"), (date(2026, 9, 15), "GA-019")],
    ids=["before-the-window", "first-day-of-it"],
)
async def test_a_receipt_is_filed_alone_only_from_the_days_the_daily_search_reads(
    world: _World, issued: date, said: str
) -> None:
    """R-G63, R-G20: the expense opened on 30/09 takes a receipt alone from 15 days before, not earlier."""
    await _awaiting_expense(world, paid=TOTAL)
    await _receipt_with_copy(world, issued_on=issued)

    sent = await world.run()

    assert _rules(sent) == [said]


async def test_two_exact_lines_are_listed_once(world: _World) -> None:
    """R-G64, R-G68: two free lines of the total: one GA-636 with a row for each, "Ninguno de esos" and
    "No es un gasto"; the receipt waits with the lines it was shown, and the next run says nothing.

    The rows are of one day and amount, so the message numbers the second title (R-A24)."""
    await world.statement([_line(), _line()])
    invoice_id = await world.receipt()

    [listed] = await world.run()
    again = await world.run()

    keys = _keys(1, 2)
    assert (listed.rule_id, listed.profile_id) == ("GA-636", OWNER)
    assert _body(listed) == LISTED.format(count=2)
    assert [(button.id, button.title, button.description) for button in listed.buttons] == [
        (f"gas_capline_{invoice_id}_{keys[0]}", f"15/10 S/ {TOTAL}", LINE_ROW),
        (f"gas_capline_{invoice_id}_{keys[1]}", f"15/10 S/ {TOTAL} 2", LINE_ROW),
        (f"gas_capnone_{invoice_id}_{capture_pick.offer_mark(keys)}", "Ninguno de esos", None),
        (*_drop(invoice_id), None),
    ]
    assert again == []
    row = await world.row(invoice_id)
    assert (row.state, row.told, row.offered, row.line) == ("waiting", "GA-636", keys, None)


async def test_two_lines_with_a_tip_are_listed_as_such(world: _World) -> None:
    """R-G64, R-G68: no line of the total and two above it on the receipt's date: GA-637, which names
    the tip, in four rows."""
    await world.statement([_line(WITH_TIP), _line("120.00")])
    invoice_id = await world.receipt()

    [listed] = await world.run()

    assert (listed.rule_id, _body(listed)) == ("GA-637", LISTED_TIP)
    assert [button.title for button in listed.buttons] == [
        f"15/10 S/ {WITH_TIP}",
        "15/10 S/ 120.00",
        "Ninguno de esos",
        "No es un gasto",
    ]
    assert (await world.row(invoice_id)).told == "GA-637"


async def test_a_third_line_makes_the_list_be_said_again(world: _World) -> None:
    """R-G64: a third line of the total arrives: the list is said again, now with its three rows."""
    await world.statement([_line(), _line()])
    invoice_id = await world.receipt()
    await world.run()
    await _new_line(world, 3)

    [listed] = await world.run()

    assert (listed.rule_id, _body(listed)) == ("GA-636", LISTED.format(count=3))
    assert [button.id.split("_")[1] for button in listed.buttons] == ["capline"] * 3 + ["capnone", "capdrop"]
    assert (await world.row(invoice_id)).offered == _keys(1, 2, 3)


async def test_one_line_left_of_the_list_is_asked_about(world: _World) -> None:
    """R-G64, R-G60: another book row takes one of the two lines: the receipt is asked about the other."""
    await world.statement([_line(), _line()])
    invoice_id = await world.receipt()
    await world.run()
    row_id = await _hand_row(world)
    async with world.pool.connection() as conn:
        assert await bank_api.link_line(conn, LINE_KEY, row_id)

    sent = await world.run()

    assert _rules(sent) == ["GA-612"]
    row = await world.row(invoice_id)
    assert (row.state, row.line) == ("asked", ("BA-PEN", 2026, 10, 2))


async def test_a_list_whose_lines_are_all_gone_is_followed_by_the_no_payment_text(world: _World) -> None:
    """R-G64, R-G65, R-G68: both lines of the list were answered as sales: GA-615, with "Elegir el pago"
    before the cash button and "No es un gasto" after it."""
    await world.statement([_line(), _line()])
    invoice_id = await world.receipt()
    await world.run()
    async with world.pool.connection() as conn:
        for key in (LINE_KEY, ("BA-PEN", 2026, 10, 2)):
            assert await bank_api.answer_line(conn, key, "sale")

    [told] = await world.run()

    assert (told.rule_id, _body(told)) == ("GA-615", NO_PAYMENT)
    assert _buttons(told) == [
        (f"gas_capmore_{invoice_id}_0", "Elegir el pago"),
        (f"gas_capbank_{invoice_id}_PEN", "Pagada por el banco"),
        (f"gas_capcash_{invoice_id}_PEN", "Fue en efectivo"),
        _drop(invoice_id),
    ]


async def test_ten_lines_are_counted_and_eight_are_shown(world: _World) -> None:
    """R-G64, R-G68: ten lines fit: the text says 10, the list has the first eight, "Ninguno de esos" and
    "No es un gasto": ten rows, the most a list holds."""
    await world.statement([_line() for _ in range(10)])
    invoice_id = await world.receipt()

    [listed] = await world.run()

    shown = _keys(*range(1, 9))
    assert _body(listed) == LISTED.format(count=10)
    assert [button.id for button in listed.buttons] == [
        *(f"gas_capline_{invoice_id}_{key}" for key in shown),
        f"gas_capnone_{invoice_id}_{capture_pick.offer_mark(shown)}",
        f"gas_capdrop_{invoice_id}",
    ]
    assert len(listed.buttons) == 10
    assert (await world.row(invoice_id)).offered == shown


@pytest.mark.parametrize(
    ("account", "amount", "title"),
    [
        (BANK_PEN, "1115.80", "15/10 S/ 1,115.80"),
        (BANK_PEN, "11115.80", "15/10 S/ 11,115.80"),
        (BANK_USD, "11115.80", "15/10 USD 11,115.80"),
    ],
    ids=["soles-thousands", "soles-ten-thousands", "dollars-ten-thousands"],
)
async def test_a_lines_row_title_holds_its_whole_amount(
    world: _World, account: dict[str, str], amount: str, title: str
) -> None:
    """R-G64, R-K16: the day and the whole amount fit the 20 characters of a row's title."""
    button = _line_button(world, account, amount)

    assert button.title == title
    assert len(button.title) <= TITLE_MAX


async def test_a_lines_row_describes_what_the_bank_wrote_as_one_short_line(world: _World) -> None:
    """R-G64, R-K16: a bank description of 100 characters with a line break is one line of at most 72."""
    wrote = "PAGO POS\n" + "X" * 91

    button = _line_button(world, BANK_PEN, description=wrote)

    assert len(wrote) == 100
    assert button.description == (f"{SHOWN} · Banco A · PEN: PAGO POS " + "X" * 91)[:DESCRIPTION_MAX]


async def test_after_none_of_those_the_refused_lines_are_not_listed_again(world: _World) -> None:
    """R-G64, R-G61: told GA-646 with the lines it refused still open and the statement in: GA-615."""
    await world.statement([_line(), _line()])
    invoice_id = await world.receipt(told="GA-646", refused=_keys(1, 2))

    sent = await world.run()
    again = await world.run()

    assert (_rules(sent), again) == (["GA-615"], [])
    assert (await world.row(invoice_id)).told == "GA-615"


async def test_after_none_of_those_nothing_is_said_until_the_statements_are_in(world: _World) -> None:
    """R-G64, R-G61: told GA-646 with November's statement missing: nothing; once it is in, GA-615."""
    end_of_month = date(2026, 10, 31)
    await world.statement([_line(day=end_of_month), _line(day=end_of_month)])
    invoice_id = await world.receipt(issued_on=end_of_month, told="GA-646", refused=_keys(1, 2))

    missing = await world.run()
    told_meanwhile = (await world.row(invoice_id)).told
    await _other_line(world, month=11)
    sent = await world.run()

    assert (missing, told_meanwhile) == ([], "GA-646")
    assert _rules(sent) == ["GA-615"]
