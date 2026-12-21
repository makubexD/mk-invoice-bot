"""Integration tests for the partner markup screens and the quotation preview.

R-PD6, R-PD7.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from itertools import count
from typing import Any

import pytest
import pytest_asyncio
from code_key import CODE_KEY
from psycopg import AsyncConnection
from psycopg_pool import AsyncConnectionPool

from integration.catalog_db import COMPANY_RUC, catalog_fake_sunat, clear_catalog
from invoicebot.channels.base import InboundMessage, OutboundMessage
from invoicebot.kernel import numbers
from invoicebot.kernel import store as kernel_store
from invoicebot.kernel.access import Roles
from invoicebot.kernel.amounts import money
from invoicebot.kernel.config import ErpConfig
from invoicebot.kernel.context import DEFAULT_CHANNEL, KernelServices
from invoicebot.kernel.front_door import FrontDoor
from invoicebot.kernel.menu import MenuSlot
from invoicebot.kernel.people import DbSenders
from invoicebot.kernel.registry import Module, Registry
from invoicebot.kernel.texts import LiveTexts
from invoicebot.kernel.wiring import ModuleDeps
from invoicebot.modules.partner import ids, margin, store, texts_es
from invoicebot.modules.partner import module as partner_module
from invoicebot.modules.sales import api as sales_api
from invoicebot.sunat.fake import FakeSunat
from invoicebot.sunat.port import SunatUnavailable

pytestmark = pytest.mark.asyncio(loop_scope="session")

NOW = datetime(2027, 1, 14, 12, 0, tzinfo=UTC)
TODAY = "2027-01-14"
PERSON = "p-partner-markup"
SERIES = numbers.Series("COT", "America/Lima", ())
_external_ids = count(1)
Pool = AsyncConnectionPool[AsyncConnection[Any]]
_TABLES = (
    "sales_lines",
    "sales_versions",
    "sales_quotes",
    "k_numbers",
    "k_audit",
    "partner_operations",
    "partner_companies",
)


@pytest_asyncio.fixture(autouse=True, loop_scope="session")
async def clean(db_pool: Pool) -> AsyncIterator[None]:
    """Start each test with no partner data, quotation, number, focus or catalog product of the person."""

    async def wipe() -> None:
        async with db_pool.connection() as conn:
            await conn.execute("DELETE FROM k_grants WHERE profile_id = %s", (PERSON,))
            await conn.execute("DELETE FROM k_focus WHERE profile_id = %s", (PERSON,))
            await conn.execute('DELETE FROM outbox WHERE "to" = %s', (PERSON,))
            await conn.execute("DELETE FROM messages WHERE profile_id = %s", (PERSON,))
            await conn.execute("DELETE FROM k_people WHERE profile_id = %s", (PERSON,))
            await conn.execute(
                "UPDATE k_people SET partner_company_id = NULL WHERE partner_company_id IS NOT NULL"
            )
            for table in _TABLES:
                await conn.execute(f"DELETE FROM {table}")  # noqa: S608  fixed table names above
            await conn.execute("DELETE FROM partner_emails")
            await clear_catalog(conn)
            await conn.commit()

    await wipe()
    yield
    await wipe()


def _module(sunat: FakeSunat | None = None) -> Module:
    deps = ModuleDeps(sunat=sunat if sunat is not None else catalog_fake_sunat(), company_ruc=COMPANY_RUC)
    return partner_module.build(ErpConfig(enabled=("catalog", "partner")), Roles("owner", frozenset()), deps)


def _door(module: Module) -> FrontDoor:
    registry = Registry.build([module], frozenset({"pendientes", "ayuda", "start"}))
    senders = DbSenders()
    senders.add(kernel_store.DbPerson(PERSON, "Pablo Ejemplo", 1, None))
    services = KernelServices(
        senders, lambda _id: DEFAULT_CHANNEL, lambda _c, _s: False, "UTC", MenuSlot(), code_key=CODE_KEY
    )
    return FrontDoor(registry, timedelta(minutes=120), LiveTexts(registry.catalogs()), services)


def _msg(text: str = "", *, button_id: str | None = None) -> InboundMessage:
    return InboundMessage(
        channel="telegram",
        external_id=f"partner-markup-{next(_external_ids)}",
        profile_id=PERSON,
        sender_role="sender",
        text=text,
        button_id=button_id,
        received_at=NOW,
    )


async def _send(pool: Pool, door: FrontDoor, msg: InboundMessage) -> list[OutboundMessage]:
    """Grant the area, hand ``msg`` to the door and return what it queued for the person."""
    async with pool.connection() as conn:
        cur = await conn.execute("SELECT coalesce(max(id), 0) FROM outbox")
        row = await cur.fetchone()
        assert row is not None
        last_id = row[0]
        await kernel_store.grant(conn, PERSON, ids.AREA, "owner", NOW)
        await conn.commit()
        assert await door(conn, msg)
        cur = await conn.execute(
            'SELECT payload_json FROM outbox WHERE id > %s AND "to" = %s ORDER BY id',
            (last_id, PERSON),
        )
        return [OutboundMessage.model_validate(row[0]) for row in await cur.fetchall()]


async def _person_with_company(pool: Pool, name: str) -> int:
    async with pool.connection() as conn:
        await conn.execute(
            "INSERT INTO k_people (profile_id, display_name, source) VALUES (%s, %s, 'db')",
            (PERSON, "Pablo Ejemplo"),
        )
        company_id = await store.create_company(conn, name)
        await store.set_person_company(conn, PERSON, company_id)
        await conn.commit()
    return company_id


async def _operation(pool: Pool, company_id: int, customer_id: int) -> tuple[int, str]:
    async with pool.connection() as conn:
        operation_id, number = await store.create_operation(conn, company_id, customer_id)
        await conn.commit()
    return operation_id, number


async def _quote(
    pool: Pool,
    operation_id: int,
    customer_id: int,
    lines: list[sales_api.Line],
    *,
    by: str = "otro-colaborador",
) -> tuple[int, str]:
    async with pool.connection() as conn:
        quote = await sales_api.start_quote(
            conn,
            by,
            NOW,
            SERIES,
            customer_id=customer_id,
            operation_id=operation_id,
            lines=lines,
        )
        await conn.commit()
        return quote.id, quote.number


async def _focus(pool: Pool) -> tuple[str, dict[str, Any]] | None:
    async with pool.connection() as conn:
        cur = await conn.execute("SELECT step, state FROM k_focus WHERE profile_id = %s", (PERSON,))
        row = await cur.fetchone()
        return None if row is None else (str(row[0]), dict(row[1]))


async def _version_markup(pool: Pool, quote_id: int) -> tuple[int, str, str | None, Decimal | None]:
    async with pool.connection() as conn:
        row = await (
            await conn.execute(
                """
                SELECT v.id, v.state, v.markup_method, v.markup_pct
                FROM sales_versions v
                JOIN sales_quotes q ON q.id = v.quote_id AND v.version = q.current_version
                WHERE q.id = %s
                """,
                (quote_id,),
            )
        ).fetchone()
    assert row is not None
    return int(row[0]), str(row[1]), None if row[2] is None else str(row[2]), row[3]


async def _line_markups(pool: Pool, quote_id: int) -> list[tuple[Decimal | None, Decimal | None]]:
    async with pool.connection() as conn:
        cur = await conn.execute(
            """
            SELECT l.markup_pct, l.price
            FROM sales_lines l
            JOIN sales_versions v ON v.id = l.version_id
            JOIN sales_quotes q ON q.id = v.quote_id AND v.version = q.current_version
            WHERE q.id = %s
            ORDER BY l.position
            """,
            (quote_id,),
        )
        return [(row[0], row[1]) for row in await cur.fetchall()]


def _button_id(reply: OutboundMessage, title: str) -> str:
    found = [b.id for b in reply.buttons if b.title == title]
    assert found, f"no button {title!r} in {[b.title for b in reply.buttons]}"
    return found[0]


async def _open_method(pool: Pool, door: FrontDoor, quote_id: int) -> OutboundMessage:
    replies = await _send(pool, door, _msg(button_id=f"{ids.PREFIX}method_{quote_id}"))
    [asked] = replies
    assert asked.rule_id == texts_es.ASK_METHOD
    assert [b.title for b in asked.buttons] == [
        texts_es.PARTNER.text(texts_es.PER_LINE_BUTTON),
        texts_es.PARTNER.text(texts_es.ON_TOTAL_BUTTON),
    ]
    assert all(b.id.endswith(f"_{quote_id}") for b in asked.buttons)
    return asked


async def test_on_total_refuses_bad_input_keeps_the_step_and_previews_the_total(db_pool: Pool) -> None:
    """R-PD6, R-PD7: bad markup answers PD-034; 15 % on the total previews 2852.01 at rate 3.75."""
    company_id = await _person_with_company(db_pool, "Empresa Margen Total Inventada S.A.C.")
    operation_id, _ = await _operation(db_pool, company_id, 9401)
    quote_id, quote_number = await _quote(
        db_pool,
        operation_id,
        9401,
        [sales_api.Line("Mantel ejemplo", Decimal("3"), cost_pen=Decimal("3100"))],
    )
    door = _door(_module())

    asked = await _open_method(db_pool, door, quote_id)
    assert quote_number in asked.text
    assert money(Decimal("9300"), "PEN") in asked.text

    [total] = await _send(
        db_pool, door, _msg(button_id=_button_id(asked, texts_es.PARTNER.text(texts_es.ON_TOTAL_BUTTON)))
    )
    assert total.rule_id == texts_es.ASK_TOTAL_MARKUP
    assert await _focus(db_pool) == ("partner_markup_total", {"quote_id": quote_id})

    for bad in ("abc", "100", "-1", "12,55"):
        [refused] = await _send(db_pool, door, _msg(bad))
        assert refused.rule_id == texts_es.BAD_MARKUP
        assert await _focus(db_pool) == ("partner_markup_total", {"quote_id": quote_id})

    [preview] = await _send(db_pool, door, _msg("15"))
    assert preview.rule_id == texts_es.PREVIEW
    assert quote_number in preview.text
    assert money(Decimal("9300"), "PEN") in preview.text
    assert "15 % sobre el total" in preview.text
    assert "T.C. 3,75" in preview.text
    assert money(Decimal("2852.01"), "USD") in preview.text
    assert [b.title for b in preview.buttons] == [
        texts_es.PARTNER.text(texts_es.CHANGE_MARKUP_BUTTON),
        texts_es.PARTNER.text(texts_es.SUBMIT_BUTTON),
    ]
    assert await _focus(db_pool) is None
    _version_id, _state, method, pct = await _version_markup(db_pool, quote_id)
    assert (method, pct) == ("on_total", Decimal("15.0"))
    assert await _line_markups(db_pool, quote_id) == [(None, None)]

    [back] = await _send(
        db_pool,
        door,
        _msg(button_id=_button_id(preview, texts_es.PARTNER.text(texts_es.CHANGE_MARKUP_BUTTON))),
    )
    assert back.rule_id == texts_es.ASK_METHOD


async def test_per_line_walks_three_lines_stores_each_markup_and_sums_rounded_lines(db_pool: Pool) -> None:
    """R-PD6, R-PD7: three per-line answers store three line markups and preview the sum of rounded lines."""
    company_id = await _person_with_company(db_pool, "Empresa Margen Linea Inventada S.A.C.")
    operation_id, _ = await _operation(db_pool, company_id, 9402)
    lines = [
        sales_api.Line("Mantel ejemplo", Decimal("3"), cost_pen=Decimal("3100")),
        sales_api.Line("Servilleta ejemplo", Decimal("1"), cost_pen=Decimal("10")),
        sales_api.Line("Copa ejemplo", Decimal("2"), cost_pen=Decimal("20")),
    ]
    quote_id, _ = await _quote(db_pool, operation_id, 9402, lines)
    door = _door(_module())

    asked = await _open_method(db_pool, door, quote_id)
    [first] = await _send(
        db_pool, door, _msg(button_id=_button_id(asked, texts_es.PARTNER.text(texts_es.PER_LINE_BUTTON)))
    )
    assert first.rule_id == texts_es.ASK_LINE_MARKUP
    assert "1" in first.text
    assert "3" in first.text
    assert "Mantel ejemplo" in first.text
    assert money(Decimal("3100"), "PEN") in first.text

    [refused] = await _send(db_pool, door, _msg("100"))
    assert refused.rule_id == texts_es.BAD_MARKUP
    step, state = await _focus(db_pool) or ("", {})
    assert step == "partner_markup_line"
    assert state["index"] == 0
    assert await _line_markups(db_pool, quote_id) == [(None, None), (None, None), (None, None)]

    [second] = await _send(db_pool, door, _msg("15"))
    assert second.rule_id == texts_es.ASK_LINE_MARKUP
    assert "Servilleta ejemplo" in second.text
    [third] = await _send(db_pool, door, _msg("20"))
    assert third.rule_id == texts_es.ASK_LINE_MARKUP
    assert "Copa ejemplo" in third.text

    [preview] = await _send(db_pool, door, _msg("10,5"))
    assert preview.rule_id == texts_es.PREVIEW
    assert "por producto" in preview.text
    assert "T.C. 3,75" in preview.text
    expected_lines = [
        margin.line_total(
            Decimal("3"), margin.unit_price_usd(Decimal("3100"), Decimal("15"), Decimal("3.75"))
        ),
        margin.line_total(Decimal("1"), margin.unit_price_usd(Decimal("10"), Decimal("20"), Decimal("3.75"))),
        margin.line_total(
            Decimal("2"), margin.unit_price_usd(Decimal("20"), Decimal("10.5"), Decimal("3.75"))
        ),
    ]
    expected_total = margin.quote_total(expected_lines)
    assert money(expected_total, "USD") in preview.text
    assert await _focus(db_pool) is None
    _version_id, _state, method, pct = await _version_markup(db_pool, quote_id)
    assert (method, pct) == ("per_line", None)
    assert await _line_markups(db_pool, quote_id) == [
        (Decimal("15.0"), None),
        (Decimal("20.0"), None),
        (Decimal("10.5"), None),
    ]


async def test_sunat_unavailable_at_preview_answers_pd046_and_retry_reruns_it(db_pool: Pool) -> None:
    """R-PD7: SunatUnavailable answers PD-046 with Reintentar; pressing it reruns the preview."""
    company_id = await _person_with_company(db_pool, "Empresa Margen Sunat Inventada S.A.C.")
    operation_id, _ = await _operation(db_pool, company_id, 9403)
    quote_id, _ = await _quote(
        db_pool,
        operation_id,
        9403,
        [sales_api.Line("Mantel ejemplo", Decimal("3"), cost_pen=Decimal("3100"))],
    )
    sunat = FakeSunat({}, {})
    sunat.fail(TODAY, SunatUnavailable("down"))
    door = _door(_module(sunat))

    asked = await _open_method(db_pool, door, quote_id)
    await _send(
        db_pool, door, _msg(button_id=_button_id(asked, texts_es.PARTNER.text(texts_es.ON_TOTAL_BUTTON)))
    )
    [missing] = await _send(db_pool, door, _msg("15"))
    assert missing.rule_id == texts_es.RATE_MISSING
    assert [b.title for b in missing.buttons] == [texts_es.PARTNER.text(texts_es.RETRY_BUTTON)]
    assert missing.buttons[0].id == f"{ids.PREFIX}preview_{quote_id}"
    assert await _focus(db_pool) is None
    _version_id, _state, method, pct = await _version_markup(db_pool, quote_id)
    assert (method, pct) == ("on_total", Decimal("15.0"))

    sunat.clear(TODAY)
    [preview] = await _send(db_pool, door, _msg(button_id=missing.buttons[0].id))
    assert preview.rule_id == texts_es.PREVIEW
    assert money(Decimal("2852.01"), "USD") in preview.text


async def test_a_foreign_quotation_answers_pd070_and_stores_nothing(db_pool: Pool) -> None:
    """R-PD2, R-PD6: a press on another company's quotation answers PD-070 and changes nothing."""
    await _person_with_company(db_pool, "Empresa Margen Propia Inventada S.A.C.")
    async with db_pool.connection() as conn:
        foreign_company = await store.create_company(conn, "Empresa Margen Ajena Inventada S.A.C.")
        await conn.commit()
    foreign_operation, _ = await _operation(db_pool, foreign_company, 9404)
    foreign_id, _ = await _quote(
        db_pool,
        foreign_operation,
        9404,
        [sales_api.Line("Ajena línea ejemplo", Decimal("1"), cost_pen=Decimal("10"))],
    )
    door = _door(_module())

    for name in ("method", "perline", "ontotal", "preview"):
        replies = await _send(db_pool, door, _msg(button_id=f"{ids.PREFIX}{name}_{foreign_id}"))
        [refused] = replies
        assert refused.rule_id == texts_es.OWNER_ONLY
    replies = await _send(db_pool, door, _msg(button_id=f"{ids.PREFIX}ontotal_999999"))
    [stale] = replies
    assert stale.rule_id == texts_es.OWNER_ONLY
    _version_id, _state, method, pct = await _version_markup(db_pool, foreign_id)
    assert (method, pct) == (None, None)
    assert await _line_markups(db_pool, foreign_id) == [(None, None)]


async def test_a_locked_version_answers_pd049_on_a_press_and_on_a_step(db_pool: Pool) -> None:
    """R-PD4, R-PD6: a pending_approval version answers PD-049 and its markup does not change."""
    company_id = await _person_with_company(db_pool, "Empresa Margen Bloqueada Inventada S.A.C.")
    operation_id, _ = await _operation(db_pool, company_id, 9405)
    quote_id, _ = await _quote(
        db_pool,
        operation_id,
        9405,
        [sales_api.Line("Mantel ejemplo", Decimal("3"), cost_pen=Decimal("3100"))],
    )
    door = _door(_module())
    asked = await _open_method(db_pool, door, quote_id)
    await _send(
        db_pool, door, _msg(button_id=_button_id(asked, texts_es.PARTNER.text(texts_es.ON_TOTAL_BUTTON)))
    )
    version_id, _state, _method, _pct = await _version_markup(db_pool, quote_id)
    async with db_pool.connection() as conn:
        assert await sales_api.move(conn, version_id, "draft", "pending_approval")
        await conn.commit()

    [refused] = await _send(db_pool, door, _msg("15"))
    assert refused.rule_id == texts_es.ALREADY_DECIDED
    assert await _focus(db_pool) is None
    replies = await _send(db_pool, door, _msg(button_id=f"{ids.PREFIX}method_{quote_id}"))
    [locked] = replies
    assert locked.rule_id == texts_es.ALREADY_DECIDED
    _version_id, state, method, pct = await _version_markup(db_pool, quote_id)
    assert (state, method, pct) == ("pending_approval", None, None)
    assert await _line_markups(db_pool, quote_id) == [(None, None)]
