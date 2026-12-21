"""Integration tests for the owner-only partner company screens (R-PD14, R-PD2)."""

from __future__ import annotations

import hashlib
import re
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from itertools import count
from typing import Any

import pytest
import pytest_asyncio
from code_key import CODE_KEY
from psycopg import AsyncConnection
from psycopg_pool import AsyncConnectionPool

from invoicebot.channels.base import Button, InboundMessage, OutboundMessage
from invoicebot.kernel import store as kernel_store
from invoicebot.kernel.context import DEFAULT_CHANNEL, KernelServices
from invoicebot.kernel.front_door import FrontDoor
from invoicebot.kernel.menu import MenuSlot
from invoicebot.kernel.people import DbSenders
from invoicebot.kernel.registry import Module, ModuleContext, Registry
from invoicebot.kernel.texts import LiveTexts
from invoicebot.modules.partner import api, ids, store, texts_es
from invoicebot.sunat.fake import FakeSunat

pytestmark = pytest.mark.asyncio(loop_scope="session")

NOW = datetime(2027, 1, 14, 12, 0, tzinfo=UTC)
PREFIX = "pdo_"
PERSON = "p-partner-owner"
COLLAB = "p-partner-owner-collab"
_external_ids = count(1)
Pool = AsyncConnectionPool[AsyncConnection[Any]]

#: An id no test creates; the clean fixture empties the partner tables before each test.
MISSING_ID = 999999999


@pytest_asyncio.fixture(autouse=True, loop_scope="session")
async def clean(db_pool: Pool) -> AsyncIterator[None]:
    """Start each test with no partner data, grant, focus, outbox row or people of the owner tests."""

    async def wipe() -> None:
        async with db_pool.connection() as conn:
            for profile in (PERSON, COLLAB):
                await conn.execute("DELETE FROM k_grants WHERE profile_id = %s", (profile,))
                await conn.execute("DELETE FROM k_focus WHERE profile_id = %s", (profile,))
                await conn.execute('DELETE FROM outbox WHERE "to" = %s', (profile,))
                await conn.execute("DELETE FROM messages WHERE profile_id = %s", (profile,))
                await conn.execute("DELETE FROM k_people WHERE profile_id = %s", (profile,))
            await conn.execute(
                "UPDATE k_people SET partner_company_id = NULL WHERE partner_company_id IS NOT NULL"
            )
            await conn.execute("DELETE FROM partner_operations")
            await conn.execute("DELETE FROM partner_emails")
            await conn.execute("DELETE FROM partner_companies")
            await conn.commit()

    async def seed_people() -> None:
        async with db_pool.connection() as conn:
            for profile, name in (
                (PERSON, "Persona Dueña Ejemplo"),
                (COLLAB, "Persona Colaboradora Ejemplo"),
            ):
                await conn.execute(
                    "INSERT INTO k_people (profile_id, display_name, source) VALUES (%s, %s, 'db')",
                    (profile, name),
                )
            await conn.commit()

    await wipe()
    await seed_people()
    yield
    await wipe()


async def _never_taken(_conn: AsyncConnection[Any], _address: str) -> bool:
    return False


def _seams(
    *,
    taken: frozenset[str] = frozenset(),
    customers: tuple[tuple[int, str], ...] = (),
) -> api.OwnerSeams:
    """Build the owner seams: a fixed taken set and a substring customer search."""

    async def taken_elsewhere(_conn: AsyncConnection[Any], address: str) -> bool:
        return address in taken

    async def find_customers(_conn: AsyncConnection[Any], query: str) -> list[tuple[int, str]]:
        needle = query.casefold()
        return [(cid, name) for cid, name in customers if needle in name.casefold()]

    return api.OwnerSeams(
        back=Button(id=f"{PREFIX}back", title=texts_es.PARTNER.text(texts_es.BACK)),
        taken_elsewhere=taken_elsewhere,
        find_customers=find_customers,
        sunat=FakeSunat({}, {}),
    )


def _module(seams: api.OwnerSeams) -> Module:
    table = api.owner_table(PREFIX)

    async def handle(ctx: ModuleContext, msg: InboundMessage) -> None:
        await table.dispatch(ctx, seams, msg, ids.COMMAND)

    return Module(
        name="partner",
        area=ids.AREA,
        title=texts_es.PARTNER.title,
        commands=(),
        button_prefix=PREFIX,
        handle=handle,
        catalog=texts_es.PARTNER,
        text_steps=frozenset(table.steps),
    )


def _door(module: Module) -> FrontDoor:
    registry = Registry.build([module], frozenset({"pendientes", "ayuda", "start"}))
    senders = DbSenders()
    senders.add(kernel_store.DbPerson(PERSON, "Persona Dueña Ejemplo", 1, None))
    services = KernelServices(
        senders, lambda _id: DEFAULT_CHANNEL, lambda _c, _s: False, "UTC", MenuSlot(), code_key=CODE_KEY
    )
    return FrontDoor(registry, timedelta(minutes=120), LiveTexts(registry.catalogs()), services)


def _msg(text: str = "", *, button_id: str | None = None) -> InboundMessage:
    return InboundMessage(
        channel="telegram",
        external_id=f"partner-owner-{next(_external_ids)}",
        profile_id=PERSON,
        sender_role="sender",
        text=text,
        button_id=button_id,
        received_at=NOW,
    )


def _press(screen: str, arg: object = "") -> str:
    suffix = f"_{arg}" if arg != "" else ""
    return f"{PREFIX}{screen}{suffix}"


def _address_hash(address: str) -> str:
    return hashlib.sha1(address.encode(), usedforsecurity=False).hexdigest()[:10]


def _button_named(reply: OutboundMessage, title: str) -> Button:
    matches = [button for button in reply.buttons if button.title == title]
    assert matches, [button.title for button in reply.buttons]
    return matches[0]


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


async def _company(pool: Pool, name: str) -> int:
    async with pool.connection() as conn:
        company_id = await store.create_company(conn, name)
        await conn.commit()
    return company_id


async def test_create_company_by_typed_name(db_pool: Pool) -> None:
    """R-PD14: Nueva empresa asks the name by a typed step and shows the new company's card."""
    door = _door(_module(_seams()))
    [listed] = await _send(db_pool, door, _msg(button_id=_press("companies")))
    assert listed.rule_id == texts_es.NO_COMPANIES
    new = _button_named(listed, texts_es.PARTNER.text(texts_es.NEW_COMPANY_BUTTON))

    [asked] = await _send(db_pool, door, _msg(button_id=new.id))
    assert asked.rule_id == texts_es.ASK_NAME
    [card] = await _send(db_pool, door, _msg("Hosteleria Ejemplo SL"))

    assert card.rule_id == texts_es.COMPANY_CARD
    assert "Hosteleria Ejemplo SL" in card.text
    async with db_pool.connection() as conn:
        [company] = await store.list_companies(conn)
    assert company.name == "Hosteleria Ejemplo SL"
    assert company.active


async def test_companies_list_shows_people_and_email_counts(db_pool: Pool) -> None:
    """R-PD14: PD-090 lists each company with its people and address counts."""
    company_id = await _company(db_pool, "Empresa Conteo S.A.C.")
    async with db_pool.connection() as conn:
        await store.set_person_company(conn, PERSON, company_id)
        await store.set_person_company(conn, COLLAB, company_id)
        assert await store.add_email(conn, company_id, "uno@ejemplo.test", _never_taken) is None
        assert await store.add_email(conn, company_id, "dos@ejemplo.test", _never_taken) is None
        await conn.commit()
    door = _door(_module(_seams()))

    [page] = await _send(db_pool, door, _msg(button_id=_press("companies")))

    assert page.rule_id == texts_es.COMPANIES
    assert "Empresa Conteo S.A.C. · 2 personas · 2 correos" in page.text
    assert page.buttons[0].title == texts_es.PARTNER.text(texts_es.NEW_COMPANY_BUTTON)
    assert page.buttons[1].title.startswith("Empresa Conteo")
    assert page.buttons[-1].title == texts_es.PARTNER.text(texts_es.BACK)


async def test_add_address_accepts_one_and_refuses_taken_and_duplicate(db_pool: Pool) -> None:
    """R-PD14: adding an address works and PD-092 refuses a taken or already-used one."""
    company_a = await _company(db_pool, "Empresa Correo A S.A.C.")
    company_b = await _company(db_pool, "Empresa Correo B S.A.C.")
    seams = _seams(taken=frozenset({"tomado@ejemplo.test"}))
    door = _door(_module(seams))

    [asked] = await _send(db_pool, door, _msg(button_id=_press("addemail", company_a)))
    assert asked.rule_id == texts_es.ASK_EMAIL
    [card] = await _send(db_pool, door, _msg("pablo@ejemplo.test"))
    assert card.rule_id == texts_es.COMPANY_CARD
    assert "pablo@ejemplo.test" in card.text

    await _send(db_pool, door, _msg(button_id=_press("addemail", company_a)))
    [taken] = await _send(db_pool, door, _msg("tomado@ejemplo.test"))
    assert taken.rule_id == texts_es.EMAIL_TAKEN
    assert texts_es.PARTNER.text(texts_es.EMAIL_TAKEN) in taken.text

    await _send(db_pool, door, _msg(button_id=_press("addemail", company_b)))
    [duplicate] = await _send(db_pool, door, _msg("PABLO@ejemplo.test"))
    assert duplicate.rule_id == texts_es.EMAIL_TAKEN

    async with db_pool.connection() as conn:
        assert await store.company_emails(conn, company_a) == ["pablo@ejemplo.test"]
        assert await store.company_emails(conn, company_b) == []


async def test_remove_email_picks_one_address_and_shows_card(db_pool: Pool) -> None:
    """R-PD14: Quitar correo offers the company's addresses and removes the picked one."""
    company_id = await _company(db_pool, "Empresa Quitar S.A.C.")
    async with db_pool.connection() as conn:
        assert await store.add_email(conn, company_id, "uno@ejemplo.test", _never_taken) is None
        assert await store.add_email(conn, company_id, "dos@ejemplo.test", _never_taken) is None
        await conn.commit()
    door = _door(_module(_seams()))

    [picked] = await _send(db_pool, door, _msg(button_id=_press("rmemail", company_id)))
    assert picked.rule_id == texts_es.CHOOSE_EMAIL
    remove = _button_named(picked, "dos@ejemplo.test")
    assert remove.id == _press("rm", f"{company_id}_{_address_hash('dos@ejemplo.test')}")
    [card] = await _send(db_pool, door, _msg(button_id=remove.id))

    assert card.rule_id == texts_es.COMPANY_CARD
    assert "dos@ejemplo.test" not in card.text
    assert "uno@ejemplo.test" in card.text
    async with db_pool.connection() as conn:
        assert await store.company_emails(conn, company_id) == ["uno@ejemplo.test"]


async def test_rename_company_by_typed_name(db_pool: Pool) -> None:
    """R-PD14: Cambiar nombre asks the new name and renames the company."""
    company_id = await _company(db_pool, "Empresa Vieja S.A.C.")
    door = _door(_module(_seams()))

    [asked] = await _send(db_pool, door, _msg(button_id=_press("rename", company_id)))
    assert asked.rule_id == texts_es.ASK_NAME
    [card] = await _send(db_pool, door, _msg("Empresa Nueva S.A.C."))

    assert card.rule_id == texts_es.COMPANY_CARD
    assert "Empresa Nueva S.A.C." in card.text
    async with db_pool.connection() as conn:
        company = await store.get_company(conn, company_id)
    assert company is not None
    assert company.name == "Empresa Nueva S.A.C."


async def test_deactivate_company_ends_its_person_access(db_pool: Pool) -> None:
    """R-PD14: Desactivar deactivates the company and company_of is None at once."""
    company_id = await _company(db_pool, "Empresa Inactiva S.A.C.")
    async with db_pool.connection() as conn:
        await store.set_person_company(conn, COLLAB, company_id)
        await conn.commit()
        assert await store.company_of(conn, COLLAB) == company_id
    door = _door(_module(_seams()))

    [page] = await _send(db_pool, door, _msg(button_id=_press("deactivate", company_id)))

    assert page.rule_id == texts_es.COMPANIES
    async with db_pool.connection() as conn:
        assert await store.company_of(conn, COLLAB) is None
        company = await store.get_company(conn, company_id)
    assert company is not None
    assert not company.active


async def test_assign_operation_creates_number_for_company_and_customer(db_pool: Pool) -> None:
    """R-PD2: Asignar operación searches customers and creates OP-YYYY-NNN for the chosen one."""
    company_id = await _company(db_pool, "Empresa Operación S.A.C.")
    seams = _seams(customers=((501, "Cliente Ejemplo S.A.C."),))
    door = _door(_module(seams))

    [asked] = await _send(db_pool, door, _msg(button_id=_press("assign", company_id)))
    assert asked.rule_id == texts_es.ASK_CUSTOMER
    [results] = await _send(db_pool, door, _msg("Cliente"))
    assert results.rule_id == texts_es.CHOOSE_CUSTOMER
    assert [button.title for button in results.buttons] == ["Cliente Ejemplo S.A…"]
    [created] = await _send(db_pool, door, _msg(button_id=results.buttons[0].id))

    assert created.rule_id == texts_es.OPERATION_CREATED
    async with db_pool.connection() as conn:
        [operation] = await store.operations_of(conn, company_id, 5, 0)
    assert operation.customer_id == 501
    assert re.fullmatch(r"OP-\d{4}-\d{3}", operation.number)
    assert f"Operación {operation.number} creada para Cliente Ejemplo S.A.C." in created.text


@pytest.mark.parametrize(
    ("screen", "arg"),
    [
        ("company", MISSING_ID),
        ("addemail", MISSING_ID),
        ("rmemail", MISSING_ID),
        ("rename", MISSING_ID),
        ("deactivate", MISSING_ID),
        ("assign", MISSING_ID),
        ("rm", f"{MISSING_ID}_0"),
        ("customer", f"{MISSING_ID}_501"),
    ],
)
async def test_missing_company_answers_pd070(db_pool: Pool, screen: str, arg: object) -> None:
    """R-PD14: a screen naming a company that does not exist answers PD-070."""
    door = _door(_module(_seams()))

    [refused] = await _send(db_pool, door, _msg(button_id=_press(screen, arg)))

    assert refused.rule_id == texts_es.OWNER_ONLY
    assert texts_es.PARTNER.text(texts_es.OWNER_ONLY, action="ver eso") in refused.text


@pytest.mark.parametrize("screen", ["assign", "addemail", "rename", "deactivate"])
async def test_deactivated_company_stale_press_answers_pd070(db_pool: Pool, screen: str) -> None:
    """R-PD14: a stale press on a deactivated company creates nothing, changes nothing and answers PD-070."""
    company_id = await _company(db_pool, "Empresa Desactivada S.A.C.")
    async with db_pool.connection() as conn:
        assert await store.add_email(conn, company_id, "uno@ejemplo.test", _never_taken) is None
        await store.deactivate_company(conn, company_id)
        await conn.commit()
    door = _door(_module(_seams()))

    [refused] = await _send(db_pool, door, _msg(button_id=_press(screen, company_id)))

    assert refused.rule_id == texts_es.OWNER_ONLY
    assert texts_es.PARTNER.text(texts_es.OWNER_ONLY, action="ver eso") in refused.text
    async with db_pool.connection() as conn:
        company = await store.get_company(conn, company_id)
        assert await store.company_emails(conn, company_id) == ["uno@ejemplo.test"]
        assert await store.operations_of(conn, company_id, 5, 0) == []
        assert await kernel_store.get_focus(conn, PERSON) is None
    assert company is not None
    assert company.name == "Empresa Desactivada S.A.C."
    assert not company.active


async def test_deactivated_company_stale_customer_press_answers_pd070(db_pool: Pool) -> None:
    """R-PD14: a stale customer press on a deactivated company creates no operation and answers PD-070."""
    company_id = await _company(db_pool, "Empresa Cliente Tarde S.A.C.")
    seams = _seams(customers=((501, "Cliente Ejemplo S.A.C."),))
    door = _door(_module(seams))

    await _send(db_pool, door, _msg(button_id=_press("assign", company_id)))
    [results] = await _send(db_pool, door, _msg("Cliente"))
    async with db_pool.connection() as conn:
        await store.deactivate_company(conn, company_id)
        await conn.commit()
    [refused] = await _send(db_pool, door, _msg(button_id=results.buttons[0].id))

    assert refused.rule_id == texts_es.OWNER_ONLY
    async with db_pool.connection() as conn:
        assert await store.operations_of(conn, company_id, 5, 0) == []
        assert await kernel_store.get_focus(conn, PERSON) is None


async def test_bad_typed_values_answer_their_pd_text(db_pool: Pool) -> None:
    """R-PD14: an invalid name, address or search answers a clear PD text."""
    company_id = await _company(db_pool, "Empresa Validación S.A.C.")
    door = _door(_module(_seams()))

    await _send(db_pool, door, _msg(button_id=_press("new")))
    [empty_name] = await _send(db_pool, door, _msg("   "))
    assert empty_name.rule_id == texts_es.BAD_NAME
    [long_name] = await _send(db_pool, door, _msg("x" * 81))
    assert long_name.rule_id == texts_es.BAD_NAME

    await _send(db_pool, door, _msg(button_id=_press("addemail", company_id)))
    [bad_email] = await _send(db_pool, door, _msg("no-es-correo"))
    assert bad_email.rule_id == texts_es.BAD_EMAIL

    await _send(db_pool, door, _msg(button_id=_press("assign", company_id)))
    [bad_search] = await _send(db_pool, door, _msg("x" * 61))
    assert bad_search.rule_id == texts_es.BAD_SEARCH
    async with db_pool.connection() as conn:
        [company] = await store.list_companies(conn)
    assert company.name == "Empresa Validación S.A.C."


async def test_second_customer_press_creates_one_operation(db_pool: Pool) -> None:
    """R-PD2: pressing one customer button twice creates one operation and refuses the stale press."""
    company_id = await _company(db_pool, "Empresa Doble S.A.C.")
    seams = _seams(customers=((501, "Cliente Ejemplo S.A.C."),))
    door = _door(_module(seams))

    await _send(db_pool, door, _msg(button_id=_press("assign", company_id)))
    [results] = await _send(db_pool, door, _msg("Cliente"))
    [created] = await _send(db_pool, door, _msg(button_id=results.buttons[0].id))
    assert created.rule_id == texts_es.OPERATION_CREATED

    [again] = await _send(db_pool, door, _msg(button_id=results.buttons[0].id))

    assert again.rule_id == texts_es.OWNER_ONLY
    async with db_pool.connection() as conn:
        operations = await store.operations_of(conn, company_id, 5, 0)
    assert len(operations) == 1


async def test_customer_not_in_search_results_is_refused(db_pool: Pool) -> None:
    """R-PD2: a customer button not among the shown results is refused and creates no operation."""
    company_id = await _company(db_pool, "Empresa Ajena S.A.C.")
    seams = _seams(customers=((501, "Cliente Ejemplo S.A.C."),))
    door = _door(_module(seams))

    await _send(db_pool, door, _msg(button_id=_press("assign", company_id)))
    await _send(db_pool, door, _msg("Cliente"))
    [refused] = await _send(db_pool, door, _msg(button_id=_press("customer", f"{company_id}_502")))

    assert refused.rule_id == texts_es.OWNER_ONLY
    async with db_pool.connection() as conn:
        assert await store.operations_of(conn, company_id, 5, 0) == []


async def test_inactive_company_card_has_only_addresses_and_back(db_pool: Pool) -> None:
    """R-PD14: an inactive company's card offers only the back button and no assign or edit actions."""
    company_id = await _company(db_pool, "Empresa Apagada S.A.C.")
    async with db_pool.connection() as conn:
        await store.deactivate_company(conn, company_id)
        await conn.commit()
    door = _door(_module(_seams()))

    [card] = await _send(db_pool, door, _msg(button_id=_press("company", company_id)))

    assert card.rule_id == texts_es.COMPANY_CARD
    assert [button.id for button in card.buttons] == [_press("companies", 0)]
    assert _press("assign", company_id) not in {button.id for button in card.buttons}


async def test_stale_remove_button_removes_only_its_address(db_pool: Pool) -> None:
    """R-PD14: a remove button pressed after the address list changed removes only its own address."""
    company_id = await _company(db_pool, "Empresa Cambiada S.A.C.")
    async with db_pool.connection() as conn:
        assert await store.add_email(conn, company_id, "uno@ejemplo.test", _never_taken) is None
        assert await store.add_email(conn, company_id, "dos@ejemplo.test", _never_taken) is None
        await conn.commit()
    door = _door(_module(_seams()))

    [picked] = await _send(db_pool, door, _msg(button_id=_press("rmemail", company_id)))
    stale = _button_named(picked, "uno@ejemplo.test")
    async with db_pool.connection() as conn:
        assert await store.add_email(conn, company_id, "aaa@ejemplo.test", _never_taken) is None
        await conn.commit()
    [card] = await _send(db_pool, door, _msg(button_id=stale.id))

    assert card.rule_id == texts_es.COMPANY_CARD
    assert "uno@ejemplo.test" not in card.text
    assert "aaa@ejemplo.test" in card.text
    assert "dos@ejemplo.test" in card.text
    async with db_pool.connection() as conn:
        assert await store.company_emails(conn, company_id) == ["aaa@ejemplo.test", "dos@ejemplo.test"]

    [picker] = await _send(db_pool, door, _msg(button_id=stale.id))
    assert picker.rule_id == texts_es.CHOOSE_EMAIL
