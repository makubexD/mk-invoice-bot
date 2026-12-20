"""The offer to register a mailed invoice in "Mi empresa", with a fake registrar (R-W19)."""

from __future__ import annotations

from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest
import pytest_asyncio
from psycopg import AsyncConnection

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
from integration.test_expenses_container_question import _stub
from integration.test_expenses_invoices import _ARRIVED, _Mail
from integration.test_kernel_capture_lookup import _RUC
from invoicebot.channels.base import Channel, ChannelName
from invoicebot.kernel.wiring import InvoiceRefused, ModuleDeps
from invoicebot.modules.expenses import api
from invoicebot.modules.expenses.records import NewPayment

pytestmark = pytest.mark.asyncio(loop_scope="session")


@pytest_asyncio.fixture(autouse=True, loop_scope="session")
async def _no_expenses(db_pool: Pool) -> AsyncIterator[None]:
    async with db_pool.connection() as conn:
        await clear_expenses(conn)
    yield
    async with db_pool.connection() as conn:
        await clear_expenses(conn)


@dataclass
class _Registrar:
    """An ``InvoiceRegistrar`` that keeps what it was given."""

    refusing: bool = False
    able: bool = True
    registered: list[tuple[str, ChannelName, bytes]] = field(default_factory=list)
    max_pdf_bytes: int = 1_000_000

    def can_register(self, profile_id: str) -> bool:
        return self.able

    async def lock(self, conn: AsyncConnection[Any], profile_id: str) -> None:
        return None

    async def register(
        self, conn: AsyncConnection[Any], profile_id: str, channel: ChannelName, pdf: bytes
    ) -> int:
        if self.refusing:
            raise InvoiceRefused("not a PDF")
        self.registered.append((profile_id, channel, pdf))
        return 1


@dataclass
class _Setup:
    chat: CatalogChat
    folders: FakeFolders
    registrar: _Registrar
    deps: ModuleDeps
    factories: dict[str, Any]
    expense_id: int

    async def pick(self) -> list[str | None]:
        return [sent.rule_id for sent in await self.chat.press(f"gas_inv_{self.expense_id}_F001-5")]

    async def press(self, name: str = "reg") -> list[str | None]:
        return [sent.rule_id for sent in await self.chat.press(f"gas_{name}_{self.expense_id}")]


async def _setup(
    pool: Pool,
    tmp_path: Path,
    channel: Channel = "telegram",
    *,
    results_on: bool = True,
    registrar: _Registrar | None = None,
) -> _Setup:
    mail, folders, registrar = _Mail(), FakeFolders("root"), registrar or _Registrar()
    deps = ModuleDeps(
        sunat=catalog_fake_sunat(),
        company_ruc=COMPANY_RUC,
        folders=folders,
        sheets=FakeSheet(),
        reader=FakeReader(mail.texts),
        media=FakeMedia(),
        data_dir=tmp_path,
        mail=mail,
        invoices=registrar,
    )
    factories = dict(FACTORIES)
    if results_on:
        factories["results"] = _stub("results", "rx_")
    chat = CatalogChat(pool, tmp_path, channel, factories=factories, deps=deps, sender=OWNER)
    chat.erp_modules = {"expenses": SETTINGS}
    await chat.ready()
    door = chat._intake.front_door  # type: ignore[union-attr]  # ready() builds the intake
    assert door is not None
    env = door.registry.by_name("expenses").handle._handle.seams.env("America/Lima")  # type: ignore[attr-defined]  # the module's own handler, inside its guide wrapper
    async with pool.connection() as conn:
        expense, _staged = await api.create_expense(
            conn,
            {"admin"},
            env,
            person=OWNER,
            opened_at=NOW,
            party_id=await add_party(conn, "Grifo Sur", ruc=_RUC),
            short_name="Grifo Sur",
            category_id=await category_id(conn, "Combustible"),
            payment=NewPayment(Decimal("1200.00"), "PEN", _ARRIVED, ACCOUNT, "jpg"),
            proof=b"proof",
            now=NOW,
        )
    mail.deliver()
    return _Setup(chat, folders, registrar, deps, factories, expense.id)


@pytest.mark.parametrize("channel", CHANNELS)
async def test_registrar_registers_the_filed_pdf_once(
    db_pool: Pool, tmp_path: Path, channel: Channel
) -> None:
    """R-W19: asked after the filing; one press registers what Drive holds, a second nothing."""
    setup = await _setup(db_pool, tmp_path, channel)

    assert await setup.pick() == ["GA-019", "GA-044"]
    assert setup.registrar.registered == []
    assert await setup.press() == []

    [(person, on, pdf)] = setup.registrar.registered
    assert (person, on) == (OWNER, channel)
    assert pdf
    again = await setup.press()
    assert "GA-044" not in again
    assert len(setup.registrar.registered) == 1


async def test_the_register_offer_ends_with_despues(db_pool: Pool, tmp_path: Path) -> None:
    """R-K46: GA-044 ends with "Después", which answers GA-601 and leaves the offer open."""
    setup = await _setup(db_pool, tmp_path)

    sent = await setup.chat.press(f"gas_inv_{setup.expense_id}_F001-5")

    [offer] = [message for message in sent if message.rule_id == "GA-044"]
    assert [b.title for b in offer.buttons] == ["Registrar", "No", "Después"]
    assert offer.buttons[-1].id == "gas_later"
    answered = await setup.chat.press("gas_later")
    assert [r.rule_id for r in answered] == ["GA-601"]
    await setup.press()
    assert len(setup.registrar.registered) == 1


async def test_no_closes_the_offer(db_pool: Pool, tmp_path: Path) -> None:
    """R-W19: "No" answers it, and "Registrar" afterwards does nothing."""
    setup = await _setup(db_pool, tmp_path)
    await setup.pick()

    assert await setup.press("regno") == ["GA-045"]
    await setup.press()

    assert setup.registrar.registered == []


async def test_another_person_is_refused(db_pool: Pool, tmp_path: Path) -> None:
    """R-W19: a press by someone who was not asked registers nothing."""
    setup = await _setup(db_pool, tmp_path)
    await setup.pick()
    other = CatalogChat(
        db_pool, tmp_path, "telegram", factories=setup.factories, deps=setup.deps, sender=DB_CHATTER
    )
    other.erp_modules = {"expenses": SETTINGS}

    await other.press(f"gas_reg_{setup.expense_id}")

    assert setup.registrar.registered == []


async def test_drive_failing_says_so_and_the_button_still_works(db_pool: Pool, tmp_path: Path) -> None:
    """R-W19: an unreadable PDF leaves the offer open."""
    setup = await _setup(db_pool, tmp_path)
    await setup.pick()
    setup.folders.fail("read_file")

    assert await setup.press() == ["GA-046"]
    assert setup.registrar.registered == []
    await setup.press()

    assert len(setup.registrar.registered) == 1


async def test_a_file_capture_refuses_closes_the_offer(db_pool: Pool, tmp_path: Path) -> None:
    """R-W19: the refusal is said once."""
    setup = await _setup(db_pool, tmp_path, registrar=_Registrar(refusing=True))
    await setup.pick()

    assert await setup.press() == ["GA-047"]
    assert "GA-047" not in await setup.press()


@pytest.mark.parametrize(
    ("results_on", "able"), [(False, True), (True, False)], ids=["results off", "cannot capture"]
)
async def test_nothing_is_asked(db_pool: Pool, tmp_path: Path, results_on: bool, able: bool) -> None:
    """R-W1, R-W19: no offer with results off, nor to a person capture does not take."""
    setup = await _setup(db_pool, tmp_path, results_on=results_on, registrar=_Registrar(able=able))

    assert await setup.pick() == ["GA-019"]
