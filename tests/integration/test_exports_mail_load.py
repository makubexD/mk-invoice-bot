"""R-E34: what the forwarder's mail says is offered, and changes nothing until a tap."""

from __future__ import annotations

from collections.abc import AsyncIterator
from dataclasses import replace
from datetime import UTC, date, datetime, time
from pathlib import Path

import pytest
import pytest_asyncio

from integration.catalog_chat import (
    OWNER,
    clean_catalog_chat,  # noqa: F401  autouse once imported
)
from integration.exports_chat import (
    clean_exports,  # noqa: F401  autouse once imported
    exports_chat,
    sent,
)
from integration.mail_rig import FakeMail, clear_mail_tables
from integration.purchases_chat import clean_purchases  # noqa: F401  autouse once imported
from integration.sales_chat import sales_deps, with_data_dir
from integration.task_context import task_context
from integration.test_exports_mail_link import FORWARDER, Rig
from invoicebot.kernel.mail_send import MailSender
from invoicebot.kernel.mail_watch import MailWatch
from invoicebot.modules.exports import records
from invoicebot.store.db import Pool

pytestmark = pytest.mark.asyncio(loop_scope="session")

#: 31 December, 19:30 in Lima: UTC is already a year ahead.
NEW_YEARS_EVE = datetime(2027, 1, 1, 0, 30, tzinfo=UTC)


@pytest_asyncio.fixture(loop_scope="session")
async def rig(db_pool: Pool, tmp_path: Path) -> AsyncIterator[Rig]:
    await clear_mail_tables(db_pool)
    mail = FakeMail()
    deps = with_data_dir(sales_deps(mail=mail), tmp_path)
    chat = exports_chat(db_pool, tmp_path, "telegram", deps=deps)
    chat.erp_modules = {**chat.erp_modules, "exports": {"forwarder_emails": [FORWARDER]}}
    await chat.send("/embarques")
    door = chat._intake.front_door  # type: ignore[union-attr]  # a message was delivered
    assert door is not None
    exports = door.registry.by_name("exports")
    assert exports is not None
    assert exports.mail is not None
    task = replace(task_context(db_pool, exports, datetime.now(UTC)), owner=OWNER)
    handlers = {"exports": exports.mail}
    watch = MailWatch(mail, MailSender(mail, handlers), "company", {"exports": task}, handlers)
    await watch.tick()  # the first look
    yield Rig(db_pool, chat, mail, watch)
    await clear_mail_tables(db_pool)


async def _now(rig: Rig, operation: records.Operation) -> records.Operation:
    async with rig.pool.connection() as conn:
        found = await records.get_operation(conn, operation.id)
    assert found is not None
    return found


async def _unit(rig: Rig, operation: records.Operation) -> records.Unit | None:
    async with rig.pool.connection() as conn:
        return await records.get_unit(conn, operation.id)


async def test_a_loading_day_is_offered_then_a_change_and_the_same_is_silent(rig: Rig) -> None:
    """R-E34: EM-072 changes nothing until "Confirmar"; EM-073 for another day; no repeat."""
    operation = await rig.operation("COT-2027-001", "ABC123456")
    day = date(2027, 1, 12)

    await rig.arrives(
        "t1", "ABC123456", body="La carga es el 12 de enero a las 19hr.", received=NEW_YEARS_EVE
    )
    [offer] = await sent(rig.pool, "EM-072")
    assert "19:00" in offer.text
    assert (await _now(rig, operation)).load_date is None

    await rig.chat.press(offer.buttons[0].id)
    found = await _now(rig, operation)
    assert (found.load_date, found.load_time) == (day, time(19, 0))

    await rig.arrives("t1", "Re: ABC123456", body="Confirmamos carga 12/01.", received=NEW_YEARS_EVE)
    assert await sent(rig.pool, "EM-073") == []

    await rig.arrives("t1", "Re: ABC123456", body="La carga pasa al 15 de enero.", received=NEW_YEARS_EVE)
    [change] = await sent(rig.pool, "EM-073")
    assert "12/01" in change.text
    assert "15/01" in change.text
    assert (await _now(rig, operation)).load_date == day

    await rig.chat.press(change.buttons[0].id)
    found = await _now(rig, operation)
    assert (found.load_date, found.load_time) == (day.replace(day=15), time(19, 0))


async def test_unit_data_is_noted_only_on_correcto(rig: Rig) -> None:
    """R-E34: a table's rows open EM-019; "Correcto" reads the mail again and confirms."""
    operation = await rig.operation("COT-2027-001", "ABC123456")

    await rig.arrives(
        "t1", "ABC123456", html_text="Contenedor: ABCU1234567\nPlaca: ABC-123\nChofer: Juan Prueba"
    )
    [offer] = await sent(rig.pool, "EM-019")
    assert "ABC-123" in offer.text
    assert await _unit(rig, operation) is None

    await rig.chat.press(offer.buttons[0].id)

    noted = await _unit(rig, operation)
    assert noted is not None
    assert (noted.container, noted.plate_tractor) == ("ABCU1234567", "ABC-123")


async def test_an_inspection_is_announced_and_only_the_forwarder_is_read(rig: Rig) -> None:
    """R-E34: EM-074 for the forwarder's message; another sender in the thread says nothing."""
    await rig.operation("COT-2027-001", "ABC123456")
    await rig.arrives("t1", "ABC123456")

    await rig.arrives("t1", "Re", sender="otro@else.example", body="Habrá inspección en puerto")
    assert await sent(rig.pool, "EM-074") == []

    await rig.arrives("t1", "Re", body="Habrá inspección en puerto", verified=False)
    [warning] = await sent(rig.pool, "EM-074")
    assert [b.title for b in warning.buttons] == ["Cambió precinto", "Sin cambios"]
    assert len(await sent(rig.pool, "EM-081")) == 1
