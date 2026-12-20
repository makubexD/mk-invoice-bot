"""Integration tests for the catalog's supplier lookup and daily recheck."""

import logging
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
import pytest_asyncio
from code_key import CODE_KEY
from psycopg import AsyncConnection
from psycopg_pool import AsyncConnectionPool

from integration.catalog_chat import (  # noqa: F401  clean_catalog_chat is autouse once imported
    CHANNELS,
    CatalogChat,
    Channel,
    Sent,
    clean_catalog_chat,
)
from integration.catalog_chat import OWNER as CHAT_OWNER
from integration.catalog_db import (
    COMPANY_RUC,
    SEEDED_GROUPS,
    add_padron,
    catalog_fake_sunat,
    clear_catalog,
)
from invoicebot.channels.base import InboundMessage
from invoicebot.config.loader import load_config
from invoicebot.kernel.context import KernelServices, address_taken_for, recipient_channel_for
from invoicebot.kernel.daily import KernelTaskContext
from invoicebot.kernel.menu import MenuSlot
from invoicebot.kernel.people import DbSenders
from invoicebot.kernel.registry import Module, ModuleContext, TaskDegraded
from invoicebot.kernel.store import db_now
from invoicebot.kernel.texts import Catalog, merge
from invoicebot.kernel.wiring import ModuleDeps
from invoicebot.modules import AVAILABLE
from invoicebot.modules.catalog import api, parties, suppliers
from invoicebot.modules.catalog.parties import NewSupplier, Party
from invoicebot.modules.catalog.ruc import RucProblem
from invoicebot.modules.catalog.settings import CatalogSettings
from invoicebot.modules.catalog.suppliers import (
    Existing,
    Found,
    Invalid,
    NoAnswer,
    NotInPadron,
    SupplierFacts,
    Unknown,
)
from invoicebot.modules.catalog.texts_es import CATALOG
from invoicebot.sunat.fake import FakeSunat
from invoicebot.sunat.port import SunatInvalid, SunatUnavailable, Taxpayer

pytestmark = pytest.mark.asyncio(loop_scope="session")

Pool = AsyncConnectionPool[AsyncConnection[Any]]
Conn = AsyncConnection[Any]

CFG = load_config(Path(__file__).resolve().parents[2] / "config" / "example.yaml")
OWNER = CFG.owner.profile
NOW = datetime(2026, 12, 1, 13, 10, tzinfo=UTC)
FACTORIES = {**AVAILABLE, "catalog": api.build}

PADRON_RUC = "20000000028"
NO_ANSWER_RUC = "20000000036"
OVERRIDDEN_RUC = "20000000079"
NO_ADDRESS_RUC = "20000000044"
CAJAS_RUC = "20000000001"
STORED_ADDRESS = "JR. ESTE 45, LIMA"


async def _reset(pool: Pool) -> None:
    async with pool.connection() as conn:
        await clear_catalog(conn)
        await conn.execute(
            "DELETE FROM padron WHERE ruc = ANY(%s)",
            ([int(ruc) for ruc in (PADRON_RUC, NO_ANSWER_RUC, OVERRIDDEN_RUC)],),
        )
        await conn.execute("DELETE FROM outbox WHERE payload_json->>'rule_id' = 'CA-009'")


@pytest_asyncio.fixture(autouse=True, loop_scope="session")
async def clean(db_pool: Pool) -> AsyncIterator[None]:
    """Start with an empty catalog, the padrón rows and no CA-009; leave none of them behind.

    The recheck commits, so these tests cannot roll back, and other files read the owner's outbox.
    """
    await _reset(db_pool)
    async with db_pool.connection() as conn:
        await add_padron(conn, PADRON_RUC, "PALLETS EJEMPLO E.I.R.L.", "ACTIVO", "HABIDO")
        await add_padron(conn, OVERRIDDEN_RUC, "ENVASES EJEMPLO S.A.", "ACTIVO", "HABIDO")
    yield
    await _reset(db_pool)


@pytest.fixture
def chat(db_pool: Pool, tmp_path: Path, channel: Channel) -> CatalogChat:
    deps = ModuleDeps(catalog_fake_sunat(), COMPANY_RUC)
    return CatalogChat(db_pool, tmp_path, channel, factories=FACTORIES, deps=deps, sender=CHAT_OWNER)


def _title_button(sent: Sent, title: str) -> str:
    return next(button.id for button in sent.buttons if button.title == title)


async def _category_id(conn: Conn) -> int:
    """Return the test category, adding it the first time."""
    cur = await conn.execute("SELECT id FROM catalog_categories")
    row = await cur.fetchone()
    if row is not None:
        return int(row[0])
    cur = await conn.execute("SELECT id FROM catalog_groups WHERE name = %s", (SEEDED_GROUPS[0],))
    group = await cur.fetchone()
    assert group is not None
    category = await parties.add_category(conn, int(group[0]), "Bebidas", actor="ana", now=NOW)
    return category.id


async def _add_supplier(pool: Pool, ruc: str, short_name: str, address: str | None = None) -> Party:
    """Commit one unverified supplier, as saved while SUNAT did not answer."""
    async with pool.connection() as conn, conn.transaction():
        categories = [await _category_id(conn)]
        supplier = NewSupplier(ruc, short_name, None, None, None, address, "unverified", None, categories)
        return await parties.add_supplier(conn, supplier, actor="ana", now=NOW)


async def _stored(pool: Pool, party: Party) -> Party:
    async with pool.connection() as conn:
        stored = await parties.get_party(conn, party.id)
    assert stored is not None
    return stored


async def _notices(pool: Pool) -> list[tuple[str, str]]:
    async with pool.connection() as conn:
        cur = await conn.execute(
            """SELECT "to", payload_json->>'text' FROM outbox """
            "WHERE payload_json->>'rule_id' = 'CA-009' ORDER BY id"
        )
        return [(row[0], row[1]) for row in await cur.fetchall()]


async def _ignore(ctx: ModuleContext, msg: InboundMessage) -> None:
    """A handler these tests never call."""


async def _run_recheck(pool: Pool, port: FakeSunat) -> None:
    """Run the task with the kernel's own context, as the ops loop does."""
    task = suppliers.recheck_task(port, CatalogSettings().recheck_at)
    module = Module("catalog", "catalogo", "Catálogo", (), "ca_", _ignore, Catalog("CA-", {}), (task,))
    senders = DbSenders()
    services = KernelServices(
        senders,
        recipient_channel_for(CFG, senders),
        address_taken_for(CFG, senders),
        CFG.owner.timezone,
        MenuSlot(),
        code_key=CODE_KEY,
    )
    context = KernelTaskContext(
        pool, module, services, merge([CATALOG]), OWNER, lambda: NOW, timedelta(minutes=30)
    )
    await task.run(context)


async def _database_now(pool: Pool) -> datetime:
    async with pool.connection() as conn:
        return await db_now(conn)


async def _lookup(pool: Pool, port: FakeSunat, text: str) -> suppliers.LookupOutcome:
    async with pool.connection() as conn:
        return await suppliers.lookup_supplier(conn, port, text)


async def test_lookup_short_ruc_is_invalid_without_a_port_call(db_pool: Pool) -> None:
    """R-C5: the RUC is checked before any lookup."""
    port = catalog_fake_sunat()

    outcome = await _lookup(db_pool, port, "2000000001")

    assert outcome == Invalid(RucProblem("length", 10))
    assert port.calls == []


async def test_lookup_stored_ruc_is_existing_without_a_port_call(db_pool: Pool) -> None:
    """R-C6: a RUC already in the catalog gives its party."""
    stored = await _add_supplier(db_pool, "20000000010", "Bebidas Ejemplo")
    port = catalog_fake_sunat()

    outcome = await _lookup(db_pool, port, "20000000010")

    assert outcome == Existing(stored)
    assert port.calls == []


@pytest.mark.parametrize("text", ["20000000001", " 20-000000001 "])
async def test_lookup_ruc_sunat_knows_is_found_by_the_port(db_pool: Pool, text: str) -> None:
    """R-C6: the port gives the legal name, state and address; separators are ignored."""
    outcome = await _lookup(db_pool, catalog_fake_sunat(), text)

    assert outcome == Found(
        SupplierFacts(
            "20000000001", "CAJAS EJEMPLO S.A.C.", "ACTIVO", "HABIDO", "AV. EJEMPLO 120, LIMA", "port"
        )
    )


async def test_lookup_port_unavailable_is_no_answer_even_with_a_padron_row(db_pool: Pool) -> None:
    """R-C6, E-D022: while the port is down a padrón row does not answer."""
    assert await _lookup(db_pool, catalog_fake_sunat(), PADRON_RUC) == NoAnswer()


async def test_lookup_port_unavailable_without_padron_row_is_no_answer(db_pool: Pool) -> None:
    """R-C6: neither source answers."""
    assert await _lookup(db_pool, catalog_fake_sunat(), NO_ANSWER_RUC) == NoAnswer()


async def test_lookup_ruc_the_padron_copy_lacks_is_not_in_padron(db_pool: Pool) -> None:
    """R-C6, E-D060: a RUC the port does not have may be new, so it is not refused."""
    assert await _lookup(db_pool, catalog_fake_sunat(), OVERRIDDEN_RUC) == NotInPadron()


async def test_lookup_ruc_the_port_refuses_as_invalid_is_unknown(db_pool: Pool) -> None:
    """R-C6: a RUC the port itself calls invalid is Unknown, not an answer from SUNAT."""
    port = catalog_fake_sunat()
    port.fail("20000000001", SunatInvalid("bad check digit"))

    assert await _lookup(db_pool, port, "20000000001") == Unknown()


@pytest.mark.parametrize(
    ("estado", "condicion", "mark"),
    [
        ("ACTIVO", "NO HABIDO", "no habido"),
        ("BAJA DE OFICIO", "HABIDO", "baja de oficio"),
        ("activo", "habido", None),
    ],
)
async def test_flagged_gives_the_first_value_that_differs(
    estado: str, condicion: str, mark: str | None
) -> None:
    """R-C7: only a supplier that is not active and found is marked."""
    assert suppliers.flagged(estado, condicion) == mark


@pytest.mark.parametrize(
    ("facts", "verification"),
    [
        (SupplierFacts(PADRON_RUC, "X", "ACTIVO", "HABIDO", "AV. 1", "port"), "verified"),
        (None, "unverified"),
    ],
)
async def test_verification_for_only_the_port_verifies(
    facts: SupplierFacts | None, verification: str
) -> None:
    """E-D022: only a port answer verifies; no answer saves the supplier unverified."""
    assert suppliers.verification_for(facts) == verification


async def test_recheck_task_is_keyed_and_timed_by_the_settings() -> None:
    """R-C21: the task is ``recheck``, at the configured time."""
    settings = CatalogSettings()

    task = suppliers.recheck_task(catalog_fake_sunat(), settings.recheck_at)

    assert (task.key, task.at) == ("recheck", settings.recheck_at)


async def test_recheck_verifies_the_supplier_sunat_now_answers_for(db_pool: Pool) -> None:
    """R-C21: a success fills the SUNAT fields, audits as the bot and tells the owner."""
    pallets = await _add_supplier(db_pool, PADRON_RUC, "Pallets Ejemplo")
    other = await _add_supplier(db_pool, NO_ANSWER_RUC, "Otro Ejemplo")
    port = catalog_fake_sunat()
    port.clear(PADRON_RUC)

    before = await _database_now(db_pool)

    with pytest.raises(TaskDegraded):  # the other supplier gets no answer, so SUNAT counts as stopped
        await _run_recheck(db_pool, port)

    after = await _database_now(db_pool)
    verified = await _stored(db_pool, pallets)
    assert verified.verification == "verified"
    assert verified.legal_name == "PALLETS EJEMPLO E.I.R.L."
    assert (verified.sunat_estado, verified.sunat_condicion) == ("ACTIVO", "HABIDO")
    assert verified.address is not None
    # The task context's clock is fixed at NOW: the stored time is the database's.
    assert verified.sunat_checked_at is not None
    assert before <= verified.sunat_checked_at <= after
    assert await _stored(db_pool, other) == other
    async with db_pool.connection() as conn:
        cur = await conn.execute(
            "SELECT actor_profile_id, action FROM k_audit WHERE subject = %s ORDER BY id DESC LIMIT 1",
            (f"supplier:{pallets.id}",),
        )
        assert await cur.fetchone() == ("bot", "supplier_edited")
    [(to, text)] = await _notices(db_pool)
    assert to == OWNER
    assert text == (
        "Catálogo · Pallets Ejemplo\n✅ Verificado más tarde: PALLETS EJEMPLO E.I.R.L., activo, habido."
    )


async def test_recheck_port_unavailable_stops_at_the_first_supplier(db_pool: Pool) -> None:
    """R-C21: while SUNAT is down nothing changes and no other supplier is asked about."""
    first = await _add_supplier(db_pool, PADRON_RUC, "Pallets Ejemplo")
    second = await _add_supplier(db_pool, NO_ANSWER_RUC, "Otro Ejemplo")
    port = catalog_fake_sunat()
    port.fail(PADRON_RUC, SunatUnavailable(None))

    with pytest.raises(TaskDegraded):  # BR-O08: the third stopped run in a row alerts
        await _run_recheck(db_pool, port)

    assert port.calls == [("lookup", PADRON_RUC)]
    assert await _stored(db_pool, first) == first
    assert await _stored(db_pool, second) == second
    assert await _notices(db_pool) == []


class _LeakyUnavailable(SunatUnavailable):
    """An outage whose text carries a phone number, to prove the log never prints it."""

    def __str__(self) -> str:
        return "sin respuesta para +51999888777"


async def test_recheck_stop_logs_the_error_class_not_its_text(
    db_pool: Pool, caplog: pytest.LogCaptureFixture
) -> None:
    """R-9.12: the recheck's stop warning names the error class and carries none of its text."""
    await _add_supplier(db_pool, PADRON_RUC, "Pallets Ejemplo")
    port = catalog_fake_sunat()
    port.fail(PADRON_RUC, _LeakyUnavailable(None))

    with caplog.at_level("WARNING"), pytest.raises(TaskDegraded):
        await _run_recheck(db_pool, port)

    assert "_LeakyUnavailable" in caplog.text
    assert "+51999888777" not in caplog.text


async def test_recheck_ruc_the_port_refuses_as_invalid_is_warned_and_the_next_is_asked(
    db_pool: Pool, caplog: pytest.LogCaptureFixture
) -> None:
    """R-C21: a stored RUC the port calls invalid stays as it is, logs a warning and does not stop the run."""
    refused = await _add_supplier(db_pool, PADRON_RUC, "Pallets Ejemplo")
    next_one = await _add_supplier(db_pool, NO_ANSWER_RUC, "Otro Ejemplo")
    port = catalog_fake_sunat()
    port.fail(PADRON_RUC, SunatInvalid("bad check digit"))

    with (
        caplog.at_level(logging.WARNING, logger=suppliers.logger.name),
        pytest.raises(TaskDegraded),  # the other supplier gets no answer, so SUNAT counts as stopped
    ):
        await _run_recheck(db_pool, port)

    assert port.calls == [("lookup", PADRON_RUC), ("lookup", NO_ANSWER_RUC)]
    assert await _stored(db_pool, refused) == refused
    assert "refused a stored RUC as invalid" in caplog.text
    assert PADRON_RUC not in caplog.text
    assert await _stored(db_pool, next_one) == next_one


async def test_recheck_with_one_bad_row_still_rechecks_the_other_two(db_pool: Pool) -> None:
    """R-C21: the port calling one stored RUC invalid does not stop the other two suppliers' recheck."""
    await _add_supplier(db_pool, PADRON_RUC, "Pallets Ejemplo")
    await _add_supplier(db_pool, NO_ADDRESS_RUC, "Otro Ejemplo")
    await _add_supplier(db_pool, CAJAS_RUC, "Cajas Ejemplo")
    port = catalog_fake_sunat()
    port.fail(PADRON_RUC, SunatInvalid("unusable padrón row"))

    await _run_recheck(db_pool, port)

    assert sorted(ruc for _, ruc in port.calls) == sorted([PADRON_RUC, NO_ADDRESS_RUC, CAJAS_RUC])
    assert len(await _notices(db_pool)) == 2


async def test_recheck_ruc_sunat_lacks_is_left_and_only_counted(
    db_pool: Pool, caplog: pytest.LogCaptureFixture
) -> None:
    """R-C21, E-D060: a RUC SUNAT lacks stays as it is; one INFO line counts it and names nobody."""
    unknown = await _add_supplier(db_pool, OVERRIDDEN_RUC, "Envases Ejemplo")

    with caplog.at_level(logging.INFO, logger=suppliers.logger.name):
        await _run_recheck(db_pool, catalog_fake_sunat())
        await _run_recheck(db_pool, catalog_fake_sunat())

    assert await _stored(db_pool, unknown) == unknown
    assert await _notices(db_pool) == []
    records = [rec for rec in caplog.records if rec.name == suppliers.logger.name]
    assert [(rec.levelno, rec.getMessage(), getattr(rec, "count", None)) for rec in records] == [
        (logging.INFO, "supplier recheck: not in the padrón yet", 1)
    ] * 2
    assert OVERRIDDEN_RUC not in caplog.text
    assert "Envases" not in caplog.text


async def test_recheck_without_unverified_suppliers_does_nothing(db_pool: Pool) -> None:
    """R-C21: no unverified supplier means no port call and no message."""
    port = catalog_fake_sunat()

    await _run_recheck(db_pool, port)

    assert port.calls == []
    assert await _notices(db_pool) == []


def _sunat_without_address() -> FakeSunat:
    """A FakeSunat that knows 20000000044 with an empty fiscal address (the padrón had none)."""
    taxpayer = Taxpayer(
        ruc=NO_ADDRESS_RUC,
        razon_social="DISTRIBUIDORA EJEMPLO ESTE S.R.L.",
        estado="ACTIVO",
        condicion="HABIDO",
        direccion_fiscal="",
        establishments=(),
        source="fake",
        fetched_at=NOW,
    )
    return FakeSunat({NO_ADDRESS_RUC: taxpayer}, {})


async def test_lookup_empty_sunat_address_is_none(db_pool: Pool) -> None:
    """R-C6: an empty fiscal address is no address."""
    outcome = await _lookup(db_pool, _sunat_without_address(), NO_ADDRESS_RUC)

    assert isinstance(outcome, Found)
    assert outcome.facts.address is None


async def test_recheck_empty_sunat_address_keeps_the_stored_one(db_pool: Pool) -> None:
    """R-C21: an empty address never replaces a stored one, and the audit does not list it."""
    supplier = await _add_supplier(db_pool, NO_ADDRESS_RUC, "Este Ejemplo", STORED_ADDRESS)

    await _run_recheck(db_pool, _sunat_without_address())

    stored = await _stored(db_pool, supplier)
    assert stored.verification == "verified"
    assert stored.address == STORED_ADDRESS
    async with db_pool.connection() as conn:
        cur = await conn.execute(
            "SELECT detail->'fields' FROM k_audit WHERE subject = %s ORDER BY id DESC LIMIT 1",
            (f"supplier:{supplier.id}",),
        )
        row = await cur.fetchone()
    assert row is not None
    assert "address" not in row[0]


async def test_recheck_sunat_address_replaces_the_stored_one(db_pool: Pool) -> None:
    """R-C21: a non-empty SUNAT address replaces the stored one."""
    supplier = await _add_supplier(db_pool, NO_ADDRESS_RUC, "Este Ejemplo", "AV. VIEJA 1")

    await _run_recheck(db_pool, catalog_fake_sunat())

    assert (await _stored(db_pool, supplier)).address == STORED_ADDRESS


@pytest.mark.parametrize("channel", CHANNELS)
async def test_supplier_category_page_has_volver_and_keeps_the_picks(
    chat: CatalogChat, db_pool: Pool
) -> None:
    """R-K45, R-C8: CA-113 page 2 has "Volver" to page 1 and keeps the picks; no page has over 10 rows."""
    async with db_pool.connection() as conn:
        group = next(g for g in await parties.groups(conn) if g.name == SEEDED_GROUPS[1])
        for number in range(9):
            await parties.add_category(conn, group.id, f"Cat {number:02d}", actor=OWNER, now=NOW)
    await chat.press("cat_newsupplier")
    await chat.send("20000000001")
    [first] = await chat.send("Pallets Ejemplo")

    assert first.rule_id == "CA-113"
    assert len(first.buttons) <= 10
    assert [b.title for b in first.buttons] == [f"Cat {n:02d}" for n in range(7)] + ["Más", "Listo", "Volver"]
    [marked_first] = await chat.press(first.buttons[0].id)
    assert marked_first.buttons[0].title == "✓ Cat 00"
    [later] = await chat.press(_title_button(marked_first, "Más"))

    assert later.rule_id == "CA-113"
    assert len(later.buttons) <= 10
    assert [b.title for b in later.buttons] == ["Cat 07", "Cat 08", "Volver", "Listo"]
    [marked_later] = await chat.press(later.buttons[0].id)
    assert marked_later.buttons[0].title == "✓ Cat 07"
    [back] = await chat.press(_title_button(marked_later, "Volver"))

    assert back.rule_id == "CA-113"
    assert len(back.buttons) <= 10
    assert [b.id for b in back.buttons] == [b.id for b in marked_first.buttons]
    assert [b.title for b in back.buttons] == [b.title for b in marked_first.buttons]
    [again] = await chat.press(_title_button(back, "Más"))

    assert again.buttons[0].title == "✓ Cat 07"
