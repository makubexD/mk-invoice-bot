"""The approved partner version's draft written in the operation's thread (R-PD10)."""

from __future__ import annotations

from collections.abc import AsyncIterator
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest
import pytest_asyncio
from code_key import CODE_KEY

from integration.catalog_db import clear_catalog
from integration.expenses_fakes import FakeFolders, FakeMedia, FakeSheet
from integration.mail_rig import FakeMail, clear_mail_tables
from invoicebot.kernel import numbers
from invoicebot.kernel.access import Roles
from invoicebot.kernel.config import ErpConfig
from invoicebot.kernel.context import DEFAULT_CHANNEL, KernelServices
from invoicebot.kernel.daily import KernelTaskContext
from invoicebot.kernel.files import SlowSlots
from invoicebot.kernel.live_settings import LiveSection
from invoicebot.kernel.menu import MenuSlot
from invoicebot.kernel.people import DbSenders
from invoicebot.kernel.registry import MenuEntry, Module, Registry
from invoicebot.kernel.storage import StorageUnavailable
from invoicebot.kernel.wiring import MailSenderSlot
from invoicebot.modules.catalog import api as catalog_api
from invoicebot.modules.partner import store
from invoicebot.modules.sales import api as sales_api
from invoicebot.modules.sales import drive, partner_draft
from invoicebot.modules.sales.approval import Rate
from invoicebot.modules.sales.audit import By
from invoicebot.modules.sales.screens import Seams, files_of
from invoicebot.modules.sales.settings import SalesSettings
from invoicebot.modules.sales.texts_es import SALES
from invoicebot.store.db import Pool
from invoicebot.sunat.fake import FakeSunat

pytestmark = pytest.mark.asyncio(loop_scope="session")

NOW = datetime(2027, 1, 14, 12, 0, tzinfo=UTC)
TODAY = date(2027, 1, 14)
SERIES = numbers.Series("COT", "America/Lima", ())
COMPANY = "Empresa Hilo Inventada S.A.C."
CUSTOMER_NAME = "Cliente Hilo SL"
CUSTOMER_EMAIL = "compras@example.com"
OPERATIONS_FOLDER = "example-operations-folder-id"
EXCHANGE_RATE = Decimal("3.75")
MANTEL = sales_api.Line("Mantel ejemplo", Decimal("3"), cost_pen=Decimal("3100"))
_TABLES = (
    "outbox",
    "k_grants",
    "k_audit",
    "k_focus",
    "k_people",
    "messages",
    "k_numbers",
    "partner_operations",
    "partner_emails",
    "partner_companies",
)


@pytest_asyncio.fixture(autouse=True, loop_scope="session")
async def clean(db_pool: Pool) -> AsyncIterator[None]:
    """Start each test with no quotation, partner, number, mail or catalog row."""

    async def wipe() -> None:
        await clear_mail_tables(db_pool)
        async with db_pool.connection() as conn:
            await conn.execute("TRUNCATE sales_quotes CASCADE")
            for table in _TABLES:
                await conn.execute(f"DELETE FROM {table}")  # noqa: S608  fixed table names above
            await conn.execute("DELETE FROM channel_windows")
            await conn.execute("DELETE FROM k_settings")
            await conn.execute("DELETE FROM k_texts")
            await clear_catalog(conn)
            await conn.commit()

    await wipe()
    yield
    await wipe()


@dataclass(frozen=True)
class _Rig:
    """The task, seams and fakes ``write_approved_draft`` works with."""

    task: KernelTaskContext
    seams: Seams
    mail: FakeMail
    folders: FakeFolders
    sheet: FakeSheet


async def _handle(_ctx: Any, _msg: Any) -> None:
    return None


def _task(pool: Pool) -> KernelTaskContext:
    """A sales task context bound to the admin-hosted owner screen, so the sales texts resolve."""
    module = Module("sales", "ventas", "Ventas", (MenuEntry("ventas", "Ventas"),), "ven_", _handle, SALES)
    registry = Registry.build((module,), frozenset())
    services = KernelServices(
        DbSenders(),
        lambda _id: DEFAULT_CHANNEL,
        lambda _c, _s: False,
        "UTC",
        MenuSlot(),
        settings=registry.settings,
        code_key=CODE_KEY,
        registry=registry,
    )
    return KernelTaskContext(
        pool, module, services, registry.texts, "p-mail-owner", lambda: NOW, timedelta(hours=1)
    )


def _seams(folders: FakeFolders, sheet: FakeSheet, mail: FakeMail, tmp_path: Path) -> Seams:
    """The sales seams over the fakes, with the host's proforma templates and folder id."""
    section = {"proforma_templates": {"es": "example-template-es-id"}, "proforma_tab": "Cliente"}
    return Seams(
        settings=LiveSection(section, SalesSettings.model_validate, ()),
        folders=folders,
        sheets=sheet,
        sunat=FakeSunat({}, {}),
        operations_folder_id=OPERATIONS_FOLDER,
        matching=catalog_api.load_matching(ErpConfig.model_construct(modules={})),
        media=FakeMedia(),
        data_dir=tmp_path / "data",
        slots=SlowSlots(),
        roles=Roles("o", frozenset()),
        mail=mail,
        mail_sender=MailSenderSlot(),
        account="ejemplo",
    )


def _rig(pool: Pool, tmp_path: Path) -> _Rig:
    mail = FakeMail()
    folders = FakeFolders()
    folders.add_top_folder(OPERATIONS_FOLDER)
    sheet = FakeSheet()
    return _Rig(_task(pool), _seams(folders, sheet, mail, tmp_path), mail, folders, sheet)


async def _seed(pool: Pool, rig: _Rig, *, pre_write: bool) -> tuple[int, int, int]:
    """A guarded quotation, submitted and approved; ``pre_write`` writes its draft file first."""
    async with pool.connection() as conn:
        cur = await conn.execute(
            "INSERT INTO catalog_parties (kind, short_name, currency, country, emails)"
            " VALUES ('customer', %s, 'USD', 'España', %s) RETURNING id",
            (CUSTOMER_NAME, [CUSTOMER_EMAIL]),
        )
        row = await cur.fetchone()
        assert row is not None
        customer_id = int(row[0])
        company_id = await store.create_company(conn, COMPANY)
        operation_id, _ = await store.create_operation(conn, company_id, customer_id)
        quote = await sales_api.start_quote(
            conn, "o", NOW, SERIES, customer_id=customer_id, operation_id=operation_id, lines=[MANTEL]
        )
        version = await sales_api.current_version(conn, quote.id)
        assert version is not None
        await sales_api.set_markup(conn, version.id, "on_total", Decimal("15"), [])
        await conn.commit()
    if pre_write:
        # The file is written while the version is still a draft, so its old, unpriced content is on
        # the sheet at approval time; the later write must not take that for a hand edit.
        files = files_of(rig.task, rig.seams)
        await drive.write(files, quote.id, By("o", NOW), drive.Customer(CUSTOMER_NAME, CUSTOMER_NAME))
    async with pool.connection() as conn:
        assert await sales_api.move(conn, version.id, "draft", "pending_approval")
        lines = await sales_api.quote_lines(conn, quote.id)
        assert len(lines) == 1
        assert await sales_api.approve(
            conn,
            version.id,
            by="o",
            rate=Rate(EXCHANGE_RATE, TODAY, "sunat"),
            prices=[(lines[0].id, Decimal("950.67"))],
            total=Decimal("2852.01"),
        )
        await conn.commit()
    return quote.id, version.id, customer_id


async def _versions(pool: Pool, quote_id: int) -> list[tuple[Any, ...]]:
    async with pool.connection() as conn:
        cur = await conn.execute(
            "SELECT id, version, state FROM sales_versions WHERE quote_id = %s ORDER BY version", (quote_id,)
        )
        return await cur.fetchall()


async def _state(pool: Pool, quote_id: int) -> tuple[Any, ...]:
    """The version's draft, the quotation's thread and what is registered on that thread."""
    async with pool.connection() as conn:
        cur = await conn.execute(
            "SELECT v.draft_id, q.thread_id, t.record FROM sales_quotes q"
            " JOIN sales_versions v ON v.quote_id = q.id AND v.version = q.current_version"
            " LEFT JOIN k_mail_threads t ON t.thread_id = q.thread_id WHERE q.id = %s",
            (quote_id,),
        )
        row = await cur.fetchone()
    assert row is not None
    return row


async def test_write_after_approval_keeps_the_approved_version_and_splits_nothing(
    db_pool: Pool, tmp_path: Path
) -> None:
    """R-PD10: writing the approved draft right after approval reads the sheet's old prices, not a
    hand edit, so no pending version is made and the version stays approved."""
    rig = _rig(db_pool, tmp_path)
    quote_id, version_id, _customer = await _seed(db_pool, rig, pre_write=True)
    async with db_pool.connection() as conn:
        cur = await conn.execute(
            "SELECT file_id, file_digest FROM sales_versions WHERE id = %s", (version_id,)
        )
        row = await cur.fetchone()
    assert row is not None
    assert row[0] is not None
    assert row[1] is not None  # the old sheet is written

    result = await partner_draft.write_approved_draft(rig.task, rig.seams, quote_id, None, By("o", NOW))

    assert isinstance(result, partner_draft.ApprovedDraft)
    assert [(one[1], one[2]) for one in await _versions(db_pool, quote_id)] == [(1, "approved")]
    assert version_id == (await _versions(db_pool, quote_id))[0][0]


async def test_sales_texts_resolve_on_a_task_bound_to_admin(db_pool: Pool, tmp_path: Path) -> None:
    """R-PD10: the draft is composed with the sales texts, greeting the customer by name."""
    rig = _rig(db_pool, tmp_path)
    quote_id, _version_id, _customer = await _seed(db_pool, rig, pre_write=False)

    result = await partner_draft.write_approved_draft(rig.task, rig.seams, quote_id, None, By("o", NOW))

    assert isinstance(result, partner_draft.ApprovedDraft)
    draft_id = (await _state(db_pool, quote_id))[0]
    assert draft_id is not None
    draft = rig.mail.drafts[draft_id][0]
    assert draft.body.startswith(f"Estimado(a) {CUSTOMER_NAME}: adjuntamos nuestra cotización COT-")
    assert "Cotización" in draft.subject


async def test_a_given_thread_saves_the_draft_in_it_with_the_pdf_and_registers_it(
    db_pool: Pool, tmp_path: Path
) -> None:
    """R-PD10: a thread given is where the draft goes, with the PDF, and it is registered to sales."""
    rig = _rig(db_pool, tmp_path)
    quote_id, _version_id, _customer = await _seed(db_pool, rig, pre_write=False)
    rig.mail.add("t-customer", "INBOX", subject="Pedido de agua")

    result = await partner_draft.write_approved_draft(
        rig.task, rig.seams, quote_id, "t-customer", By("o", NOW)
    )

    assert isinstance(result, partner_draft.ApprovedDraft)
    assert result.thread_id == "t-customer"
    assert result.subject == "Pedido de agua"
    assert result.count == 1
    assert "t-customer" in result.link
    draft_id, thread_id, record = await _state(db_pool, quote_id)
    assert thread_id == "t-customer"
    assert record == str(quote_id)
    assert draft_id is not None
    (pdf,) = rig.mail.drafts[draft_id][0].files
    assert pdf.mime == "application/pdf"
    assert pdf.name.endswith(".pdf")
    assert result.file_name == pdf.name


async def test_no_thread_saves_a_draft_in_a_fresh_thread(db_pool: Pool, tmp_path: Path) -> None:
    """R-PD10: without a thread the draft is saved in a thread of its own and still registered."""
    rig = _rig(db_pool, tmp_path)
    quote_id, _version_id, _customer = await _seed(db_pool, rig, pre_write=False)

    result = await partner_draft.write_approved_draft(rig.task, rig.seams, quote_id, None, By("o", NOW))

    assert isinstance(result, partner_draft.ApprovedDraft)
    assert result.count == 0
    draft_id, thread_id, record = await _state(db_pool, quote_id)
    assert draft_id is not None
    assert thread_id is not None
    assert record == str(quote_id)
    draft = rig.mail.drafts[draft_id][0]
    assert result.subject == draft.subject
    assert "Cotización" in result.subject
    assert result.file_name == draft.files[0].name
    assert result.file_name.endswith(".pdf")


async def test_new_mail_after_an_earlier_thread_draft_uses_a_fresh_thread(
    db_pool: Pool, tmp_path: Path
) -> None:
    """R-PD10: Correo nuevo (no thread) after a draft in T1 still saves in a fresh thread."""
    rig = _rig(db_pool, tmp_path)
    quote_id, _version_id, _customer = await _seed(db_pool, rig, pre_write=False)
    rig.mail.add("t-first", "INBOX", subject="Primer hilo")
    first = await partner_draft.write_approved_draft(rig.task, rig.seams, quote_id, "t-first", By("o", NOW))
    assert isinstance(first, partner_draft.ApprovedDraft)
    assert first.thread_id == "t-first"

    second = await partner_draft.write_approved_draft(rig.task, rig.seams, quote_id, None, By("o", NOW))

    assert isinstance(second, partner_draft.ApprovedDraft)
    assert second.thread_id != "t-first"
    draft_id, thread_id, record = await _state(db_pool, quote_id)
    assert draft_id is not None
    assert thread_id == second.thread_id
    assert thread_id != "t-first"
    assert record == str(quote_id)
    draft_message = rig.mail.messages[rig.mail.drafts[draft_id][2]]
    assert draft_message.thread_id != "t-first"


async def test_unavailable_thread_read_still_returns_the_approved_draft(
    db_pool: Pool, tmp_path: Path
) -> None:
    """R-PD10: a mailbox failure reading the thread still returns the written draft's notice data."""
    rig = _rig(db_pool, tmp_path)
    quote_id, _version_id, _customer = await _seed(db_pool, rig, pre_write=False)
    rig.mail.fail["thread_messages"] = [StorageUnavailable("down")]

    result = await partner_draft.write_approved_draft(rig.task, rig.seams, quote_id, None, By("o", NOW))

    assert isinstance(result, partner_draft.ApprovedDraft)
    assert result.count == 0
    draft_id, _thread_id, _record = await _state(db_pool, quote_id)
    assert draft_id is not None
    assert result.subject == rig.mail.drafts[draft_id][0].subject


async def test_request_thread_returns_the_requests_thread(db_pool: Pool, tmp_path: Path) -> None:
    """R-PD10: the fallback reader returns the thread of the mail request the quotation answered."""
    rig = _rig(db_pool, tmp_path)
    quote_id, _version_id, customer_id = await _seed(db_pool, rig, pre_write=False)
    async with db_pool.connection() as conn:
        await conn.execute(
            "INSERT INTO sales_mail_requests"
            " (message_id, thread_id, customer_id, contact, lines, asked_to, quote_id)"
            " VALUES ('m-req', 't-request', %s, 'Contacto', '[]', 'o', %s)",
            (customer_id, quote_id),
        )
        assert await sales_api.request_thread(conn, quote_id) == "t-request"


async def test_customer_thread_lines_carry_the_newest_contact_and_date_per_thread(
    db_pool: Pool, tmp_path: Path
) -> None:
    """R-PD10: the customer's lines carry the newest contact and date of each thread, newest first."""
    rig = _rig(db_pool, tmp_path)
    _quote_id, _version_id, customer_id = await _seed(db_pool, rig, pre_write=False)
    older = datetime(2026, 12, 1, 12, 0, tzinfo=UTC)
    newer = datetime(2026, 12, 5, 12, 0, tzinfo=UTC)
    other = datetime(2026, 12, 3, 12, 0, tzinfo=UTC)
    async with db_pool.connection() as conn:
        for index, (thread, contact, when) in enumerate(
            (
                ("t-old", "antiguo@example.com", older),
                ("t-new", "nuevo@example.com", other),
                ("t-old", "ultimo@example.com", newer),
            )
        ):
            await conn.execute(
                "INSERT INTO sales_mail_requests"
                " (message_id, thread_id, customer_id, contact, lines, asked_to, created_at)"
                " VALUES (%s, %s, %s, %s, '[]', 'o', %s)",
                (f"m-line-{index}", thread, customer_id, contact, when),
            )
        lines = await sales_api.customer_thread_lines(conn, customer_id)
    assert [(line.thread_id, line.contact, line.created_at) for line in lines] == [
        ("t-old", "ultimo@example.com", newer),
        ("t-new", "nuevo@example.com", other),
    ]


async def test_send_button_is_the_ve_send_button() -> None:
    """R-PD10: the exported send button is the existing ``ven_send`` screen."""
    button = sales_api.send_button(7, "Enviar")
    assert button.id == "ven_send_7"
    assert button.title == "Enviar"


async def test_gmail_down_returns_none_and_writes_nothing(db_pool: Pool, tmp_path: Path) -> None:
    """R-PD10: Gmail down returns None, leaves no draft and registers no thread."""
    rig = _rig(db_pool, tmp_path)
    quote_id, _version_id, _customer = await _seed(db_pool, rig, pre_write=False)
    rig.mail.fail["save_draft"] = [StorageUnavailable("down")]

    result = await partner_draft.write_approved_draft(rig.task, rig.seams, quote_id, None, By("o", NOW))

    assert result is None
    assert await _state(db_pool, quote_id) == (None, None, None)
    assert rig.mail.drafts == {}
