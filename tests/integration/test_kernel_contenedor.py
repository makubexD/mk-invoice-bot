"""The area ``contenedor`` at the front door: only what a module names is open to it (R-E5)."""

from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from itertools import count
from typing import Any

import pytest
import pytest_asyncio
from code_key import CODE_KEY

from invoicebot.channels.base import InboundMessage
from invoicebot.kernel import store
from invoicebot.kernel.context import DEFAULT_CHANNEL, KernelServices
from invoicebot.kernel.front_door import FrontDoor
from invoicebot.kernel.menu import MenuSlot, module_entries
from invoicebot.kernel.people import DbSenders
from invoicebot.kernel.registry import GuestAccess, MenuEntry, Module, ModuleContext, Registry
from invoicebot.kernel.texts import Catalog, LiveTexts
from invoicebot.store.db import Pool

pytestmark = pytest.mark.asyncio(loop_scope="session")

NOW = datetime(2027, 1, 14, 12, 0, tzinfo=UTC)
PERSON = "p-contenedor"
OWN_QUOTE = "emb_ok_7"
_external_ids = count(1)


class Exports:
    """A module of ``embarques`` that lets the representative of quotation 7 press "Confirmar"."""

    def __init__(self, *, broken: bool = False) -> None:
        self.presses: list[str | None] = []
        self.asked: list[str] = []
        self._broken = broken

    async def __call__(self, ctx: ModuleContext, msg: InboundMessage) -> None:
        self.presses.append(msg.button_id)
        await ctx.reply("EM-007")

    async def may_press(self, _conn: Any, profile_id: str, button_id: str) -> bool:
        self.asked.append(button_id)
        if self._broken:
            raise RuntimeError("module bug")
        return profile_id == PERSON and button_id == OWN_QUOTE

    def module(self) -> Module:
        return Module(
            "exports",
            "embarques",
            "Embarques",
            (MenuEntry("embarques", "Embarques"),),
            "emb_",
            self,
            Catalog("EM-", {"EM-007": "Contenedor confirmado. Gracias."}),
            guest=GuestAccess("contenedor", ("emb_ok_",), frozenset({"EM-007"}), self.may_press),
        )


def _door(*modules: Module) -> FrontDoor:
    registry = Registry.build(modules, frozenset({"pendientes", "ayuda", "start"}))
    senders = DbSenders()
    senders.add(store.DbPerson(PERSON, "Ana", 1, None))
    services = KernelServices(
        senders, lambda _id: DEFAULT_CHANNEL, lambda _c, _s: False, "UTC", MenuSlot(), code_key=CODE_KEY
    )
    return FrontDoor(registry, timedelta(minutes=120), LiveTexts(registry.catalogs()), services)


def _msg(text: str = "", *, button_id: str | None = None) -> InboundMessage:
    return InboundMessage(
        channel="telegram",
        external_id=f"cont-{next(_external_ids)}",
        profile_id=PERSON,
        sender_role="sender",
        text=text,
        button_id=button_id,
        received_at=NOW,
    )


async def _replies(pool: Pool, door: FrontDoor, msg: InboundMessage, *areas: str) -> list[tuple[str, str]]:
    """Grant ``areas``, hand ``msg`` to the door and return the rule id and text of what was queued."""
    async with pool.connection() as conn:
        for area in areas:
            await store.grant(conn, PERSON, area, "owner", NOW)
        await conn.commit()
        assert await door(conn, msg)
        cur = await conn.execute('SELECT payload_json FROM outbox WHERE "to" = %s ORDER BY id', (PERSON,))
        return [(row[0]["rule_id"], row[0]["text"]) for row in await cur.fetchall()]


@pytest_asyncio.fixture(autouse=True, loop_scope="session")
async def clean(db_pool: Pool) -> AsyncIterator[None]:
    """Start each test with no grant, focus, outbox row or message of the test person."""

    async def wipe() -> None:
        async with db_pool.connection() as conn:
            await conn.execute("DELETE FROM k_grants WHERE profile_id = %s", (PERSON,))
            await conn.execute("DELETE FROM k_focus WHERE profile_id = %s", (PERSON,))
            await conn.execute('DELETE FROM outbox WHERE "to" = %s', (PERSON,))
            await conn.execute("DELETE FROM messages WHERE profile_id = %s", (PERSON,))

    await wipe()
    yield
    await wipe()


async def test_a_named_press_reaches_the_module(db_pool: Pool) -> None:
    """R-E5: the representative's own "Confirmar" runs the handler."""
    exports = Exports()

    replies = await _replies(db_pool, _door(exports.module()), _msg(button_id=OWN_QUOTE), "contenedor")

    assert exports.presses == [OWN_QUOTE]
    assert [rule_id for rule_id, _ in replies] == ["EM-007"]


@pytest.mark.parametrize(
    ("button_id", "broken", "asked"),
    [("emb_card_7", False, []), ("emb_ok_8", False, ["emb_ok_8"]), (OWN_QUOTE, True, [OWN_QUOTE])],
    ids=["unlisted press", "another customer's quotation", "failing check"],
)
async def test_any_other_press_is_answered_as_no_area(
    db_pool: Pool, button_id: str, broken: bool, asked: list[str]
) -> None:
    """R-E5: refused with K-006; the module is asked only about a press it named."""
    exports = Exports(broken=broken)

    replies = await _replies(db_pool, _door(exports.module()), _msg(button_id=button_id), "contenedor")

    assert exports.presses == []
    assert exports.asked == asked
    assert replies == [("K-006", "Aún no tienes áreas. Pide acceso al administrador.")]


async def test_without_the_area_a_named_press_is_refused(db_pool: Pool) -> None:
    """R-E5: removing the area stops the press; the module is not asked."""
    exports = Exports()

    replies = await _replies(db_pool, _door(exports.module()), _msg(button_id=OWN_QUOTE), "ventas")

    assert (exports.presses, exports.asked) == ([], [])
    assert [rule_id for rule_id, _ in replies] == ["K-002"]


async def test_the_holder_gets_no_command_and_no_list(db_pool: Pool) -> None:
    """R-E5: no Menú entry, and the module's command is answered as for a person with no area."""
    exports = Exports()
    door = _door(exports.module())

    replies = await _replies(db_pool, door, _msg("/embarques"), "contenedor")

    assert module_entries(door.registry, frozenset({"contenedor"})) == []
    assert exports.presses == []
    assert [rule_id for rule_id, _ in replies] == ["K-006"]


@pytest.mark.parametrize(
    ("areas", "expected"),
    [
        (("contenedor",), ("K-006", "Aún no tienes áreas. Pide acceso al administrador.")),
        (("contenedor", "compras"), ("K-009", "Aún no hay comandos para Compras.")),
    ],
    ids=["alone", "with another area"],
)
async def test_k009_never_names_the_area(
    db_pool: Pool, areas: tuple[str, ...], expected: tuple[str, str]
) -> None:
    """R-E5: K-009 leaves ``contenedor`` out."""
    replies = await _replies(db_pool, _door(Exports().module()), _msg("hola"), *areas)

    assert replies == [expected]
