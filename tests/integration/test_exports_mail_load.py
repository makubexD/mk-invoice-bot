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
    add_branch,
    add_supplier,
    approve_bl,
    bl_approved_at,
    clean_exports,  # noqa: F401  autouse once imported
    exports_chat,
    sent,
)
from integration.mail_rig import FakeMail, clear_mail_tables
from integration.purchases_chat import clean_purchases  # noqa: F401  autouse once imported
from integration.sales_chat import sales_deps, with_data_dir
from integration.task_context import task_context
from integration.test_exports_mail_link import FORWARDER, Rig
from invoicebot.kernel.mail_send import MailSender, SendPolicy
from invoicebot.kernel.mail_watch import MailWatch
from invoicebot.modules.exports import records
from invoicebot.modules.exports.audit import By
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
    watch = MailWatch(
        mail, MailSender(mail, handlers, SendPolicy.everyone()), "company", {"exports": task}, handlers
    )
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


async def test_an_older_offer_does_not_reset_a_date_set_since(rig: Rig) -> None:
    """R-E34: the offer's button carries the date it was made against, so an old tap changes nothing."""
    operation = await rig.operation("COT-2027-001", "ABC123456")
    await rig.arrives("t1", "ABC123456", body="La carga es el 12 de enero.", received=NEW_YEARS_EVE)
    [first] = await sent(rig.pool, "EM-072")
    async with rig.pool.connection() as conn:  # the date is set another way after the offer
        await records.update_operation(
            conn, By(OWNER, datetime.now(UTC)), operation, {"load_date": date(2027, 1, 20)}
        )

    await rig.chat.press(first.buttons[0].id)

    assert (await _now(rig, operation)).load_date == date(2027, 1, 20)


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
    [again] = await rig.chat.press(offer.buttons[0].id)  # a second tap asks nothing
    assert again.rule_id == "EM-011"


async def test_a_free_text_fact_from_a_mail_shows_no_link(rig: Rig) -> None:
    """EM-019: a carrier name in a stranger's mail is shown without its link."""
    await rig.operation("COT-2027-001", "ABC123456")

    await rig.arrives(
        "t1",
        "ABC123456",
        html_text=(
            "Contenedor: ABCU1234567\nPlaca: ABC-123\nTransportista: Ver https://x.example/a www.x.example"
            "\nDNI: https://y.example/x\nPrecinto: www.z.example/a"
        ),
    )

    [offer] = await sent(rig.pool, "EM-019")
    assert "Transportista" not in offer.text
    assert "https" not in offer.text
    assert "x.example" not in offer.text
    assert "y.example" not in offer.text
    assert "z.example" not in offer.text


async def test_a_mail_s_correcto_does_not_confirm_data_noted_since(rig: Rig) -> None:
    """R-E13, R-E34: data noted after the offer is shown before anything is confirmed."""
    operation = await rig.operation("COT-2027-001", "ABC123456")
    await rig.arrives("t1", "ABC123456", html_text="Contenedor: ABCU1234567\nPlaca: ABC-123")
    [offer] = await sent(rig.pool, "EM-019")
    await rig.chat.press(f"emb_unit_{operation.id}")
    await rig.chat.send("Chofer: Juan Prueba")

    [again] = await rig.chat.press(offer.buttons[0].id)

    assert again.rule_id == "EM-019"
    assert "ABCU1234567" in again.text
    assert "Juan Prueba" in again.text
    noted = await _unit(rig, operation)
    assert noted is not None
    assert (noted.container, noted.confirmed_at) == (None, None)
    await rig.chat.press(again.buttons[0].id)
    noted = await _unit(rig, operation)
    assert noted is not None
    assert noted.container == "ABCU1234567"
    assert noted.confirmed_at is not None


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


async def test_an_unverified_forwarder_mail_raises_at_most_two_offers(rig: Rig) -> None:
    """R-E34, question 40: read, but a forged mail cannot fill the chat with its three offers."""
    await rig.operation("COT-2027-001", "ABC123456")
    await rig.arrives("t1", "ABC123456")

    await rig.arrives(
        "t1",
        "Re",
        body="La carga es el 12 de enero a las 19hr.\nPrecinto aduana: A12345\nHabrá inspección en puerto",
        received=NEW_YEARS_EVE,
        verified=False,
    )

    shown = [len(await sent(rig.pool, text_id)) for text_id in ("EM-072", "EM-019", "EM-074")]
    assert sum(shown) == 2


async def test_unverified_offers_stop_at_the_days_limit_and_tell_once(rig: Rig) -> None:
    """R-E34, question 40: past the /admin daily limit nothing more is offered; the admin is told once."""
    await rig.operation("COT-2027-001", "ABC123456")
    await rig.arrives("t1", "ABC123456")
    async with rig.pool.connection() as conn:
        await conn.execute("UPDATE exports_mail SET offers = 19")

    body = "La carga es el 12 de enero.\nHabrá inspección en puerto"
    await rig.arrives("t1", "Re", body=body, received=NEW_YEARS_EVE, verified=False)
    await rig.arrives("t1", "Re 2", body=body, received=NEW_YEARS_EVE, verified=False)

    offered = [len(await sent(rig.pool, text_id)) for text_id in ("EM-072", "EM-074")]
    assert sum(offered) == 1
    assert len(await sent(rig.pool, "EM-614")) == 1


async def test_seals_taken_from_a_mail_undo_the_bl_approval(rig: Rig) -> None:
    """R-E29, E-D470: "Correcto" with the mail's seals makes the list and the BL approval be redone."""
    operation = await rig.operation("COT-2027-001", "ABC123456")
    await approve_bl(rig.pool, operation.id)

    await rig.arrives(
        "t1", "ABC123456", body="Precinto aduana: A12345\nPrecinto línea: HL12345\nPlaca: ABC-123"
    )
    [offer] = await sent(rig.pool, "EM-019")
    await rig.chat.press(offer.buttons[0].id)

    assert await bl_approved_at(rig.pool, operation.id) is None


async def test_a_table_in_the_html_is_read_when_the_plain_part_names_nothing(rig: Rig) -> None:
    """R-E34: the plain part of a table has no colons; the HTML's rows have them."""
    operation = await rig.operation("COT-2027-001", "ABC123456")

    await rig.arrives(
        "t1",
        "ABC123456",
        body="Contenedor\nABCU1234567\nPlaca\nABC-123",
        html_text="Contenedor: ABCU1234567\nPlaca: ABC-123",
    )
    [offer] = await sent(rig.pool, "EM-019")
    await rig.chat.press(offer.buttons[0].id)

    noted = await _unit(rig, operation)
    assert noted is not None
    assert (noted.container, noted.plate_tractor) == ("ABCU1234567", "ABC-123")


async def test_a_loading_date_confirmed_from_mail_offers_the_confirmation(rig: Rig) -> None:
    """R-E32: EM-207 with "Enviar" once the mail's day completes the loading data."""
    operation = await rig.operation("COT-2027-001", "ABC123456")
    async with rig.pool.connection() as conn:
        branch_id = await add_branch(rig.pool, await add_supplier(rig.pool), "Patio")
        await conn.execute(
            "UPDATE exports_operations SET load_mode = 'branch', branch_id = %s, load_time = '19:00',"
            " container_type = '40 HC', destination_port = 'Valparaiso'",
            (branch_id,),
        )
        await conn.execute("UPDATE sales_versions SET pdf_file_id = 'pdf', pdf_name = 'p.pdf'")

    await rig.arrives("t1", "ABC123456", body="La carga es el 12 de enero.", received=NEW_YEARS_EVE)
    [offer] = await sent(rig.pool, "EM-072")
    await rig.chat.press(offer.buttons[0].id)

    [confirmation] = await sent(rig.pool, "EM-053")
    assert "Confirmamos carga el 12/01/2027 a las 19:00" in confirmation.text
    assert confirmation.buttons[0].id == f"emb_msend_{operation.id}_load"
