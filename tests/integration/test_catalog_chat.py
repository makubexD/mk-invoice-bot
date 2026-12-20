"""The catalog chat harness against real Postgres, on both channels, with a fake ``demo`` module (R-C22)."""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
from psycopg import AsyncConnection
from psycopg_pool import AsyncConnectionPool

from integration.catalog_chat import (  # noqa: F401  clean_catalog_chat is autouse once imported
    CHANNELS,
    OWNER,
    CatalogChat,
    Channel,
    Sent,
    clean_catalog_chat,
)
from integration.catalog_db import COMPANY_RUC, SEEDED_GROUPS, catalog_fake_sunat
from invoicebot.channels.base import Button, InboundMessage
from invoicebot.kernel.access import Roles
from invoicebot.kernel.config import ErpConfig
from invoicebot.kernel.registry import MenuEntry, Module, ModuleContext
from invoicebot.kernel.texts import Catalog
from invoicebot.kernel.wiring import ModuleDeps
from invoicebot.modules import AVAILABLE
from invoicebot.modules.catalog import api as catalog_api
from invoicebot.modules.catalog import parties
from invoicebot.sunat.fake import FakeSunat
from invoicebot.sunat.port import Taxpayer

pytestmark = pytest.mark.asyncio(loop_scope="session")

FACTORIES = {**AVAILABLE, "catalog": catalog_api.build}
BUTTONS = (Button(id="dm_a", title="A"), Button(id="dm_b", title="B"))


class _Demo:
    """A fake module that records what reaches its factory and handler and always replies DM-001."""

    def __init__(self) -> None:
        self.deps: list[ModuleDeps | None] = []
        self.messages: list[InboundMessage] = []

    def build(self, erp: ErpConfig, roles: Roles, deps: ModuleDeps | None) -> Module:
        self.deps.append(deps)
        return Module(
            name="demo",
            area="admin",
            title="Demo",
            commands=(MenuEntry("demo", "Demo"),),
            button_prefix="dm_",
            handle=self.handle,
            catalog=Catalog("DM-", {"DM-001": "Hola"}),
        )

    async def handle(self, ctx: ModuleContext, msg: InboundMessage) -> None:
        self.messages.append(msg)
        await ctx.reply("DM-001", buttons=BUTTONS)


@pytest.fixture
def demo() -> _Demo:
    return _Demo()


@pytest.fixture
def deps() -> ModuleDeps:
    return ModuleDeps(sunat=catalog_fake_sunat(), company_ruc=COMPANY_RUC)


@pytest.fixture
def chat(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
    tmp_path: Path,
    channel: Channel,
    demo: _Demo,
    deps: ModuleDeps,
) -> CatalogChat:
    return CatalogChat(db_pool, tmp_path, channel, factories={"demo": demo.build}, deps=deps, sender=OWNER)


@pytest.fixture
def supplier_chat(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
    tmp_path: Path,
    channel: Channel,
    deps: ModuleDeps,
) -> CatalogChat:
    return CatalogChat(db_pool, tmp_path, channel, factories=FACTORIES, deps=deps, sender=OWNER)


@pytest.mark.parametrize("channel", CHANNELS)
async def test_send_command_returns_the_queued_reply(chat: CatalogChat) -> None:
    """R-C22: /demo returns one Sent with DM-001 and its two buttons."""
    sent = await chat.send("/demo")

    assert sent == [Sent("Admin\nHola", BUTTONS, "DM-001")]
    assert sent.texts_with("DM-001") == ["Admin\nHola"]
    assert sent.texts_with("DM-002") == []


@pytest.mark.parametrize("channel", CHANNELS)
async def test_press_reaches_the_handler_with_its_button_id(chat: CatalogChat, demo: _Demo) -> None:
    """R-C22: a press reaches the handler with the pressed id and returns only its own reply."""
    await chat.send("/demo")

    sent = await chat.press("dm_a")

    assert demo.messages[-1].button_id == "dm_a"
    assert [s.rule_id for s in sent] == ["DM-001"]


@pytest.mark.parametrize("channel", CHANNELS)
@pytest.mark.parametrize("button_id", [None, "dm_a"], ids=["text", "press"])
async def test_at_sets_the_received_time(
    chat: CatalogChat,
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
    demo: _Demo,
    button_id: str | None,
) -> None:
    """R-C22: the inbound row of the payload after at(t) is received at t."""
    when = datetime(2026, 11, 3, 15, 30, tzinfo=UTC)

    chat.at(when)
    await (chat.send("/demo") if button_id is None else chat.press(button_id))

    inbound = demo.messages[-1]
    async with db_pool.connection() as conn:
        cur = await conn.execute(
            "SELECT received_at FROM messages WHERE channel = %s AND external_id = %s",
            (inbound.channel, inbound.external_id),
        )
        assert await cur.fetchone() == (when,)


@pytest.mark.parametrize("channel", CHANNELS)
async def test_factory_receives_the_passed_deps(chat: CatalogChat, demo: _Demo, deps: ModuleDeps) -> None:
    """R-C22: the deps given to the chat reach the module factory."""
    await chat.send("/demo")

    assert demo.deps == [deps]
    assert demo.deps[0] is deps


@pytest.mark.parametrize("channel", CHANNELS)
async def test_new_supplier_ruc_question_volver_opens_the_suppliers_list(
    supplier_chat: CatalogChat,
) -> None:
    """R-K46: CA-002 ends with "Volver", which opens the suppliers list."""
    asked = await supplier_chat.press("cat_newsupplier")
    assert [r.rule_id for r in asked] == ["CA-002"]
    assert asked[0].buttons[-1].title == "Volver"

    left = await supplier_chat.press(asked[0].buttons[-1].id)

    assert [r.rule_id for r in left] == ["CA-105"]


@pytest.mark.parametrize("channel", CHANNELS)
async def test_name_question_volver_asks_the_ruc_again(supplier_chat: CatalogChat) -> None:
    """R-K46: CA-010 ends with "Volver", which asks the RUC question again."""
    await supplier_chat.press("cat_newsupplier")
    name = await supplier_chat.send("20000000001")
    assert [r.rule_id for r in name] == ["CA-010"]
    assert name[0].buttons[-1].title == "Volver"

    back = await supplier_chat.press(name[0].buttons[-1].id)
    assert [r.rule_id for r in back] == ["CA-002"]
    assert back[0].buttons[-1].title == "Volver"

    again = await supplier_chat.send("20000000001")
    assert [r.rule_id for r in again] == ["CA-010"]


@pytest.mark.parametrize("channel", CHANNELS)
async def test_type_another_volver_asks_the_name_choice_when_one_was_offered(
    supplier_chat: CatalogChat,
) -> None:
    """R-K46: the first CA-112 ends with "Volver", which asks CA-010 when a name was suggested."""
    await supplier_chat.press("cat_newsupplier")
    name = await supplier_chat.send("20000000001")
    other = next(b for b in name[0].buttons if b.title == "Escribir otro")

    typed = await supplier_chat.press(other.id)
    assert [r.rule_id for r in typed] == ["CA-112"]
    assert typed[0].buttons[-1].title == "Volver"

    back = await supplier_chat.press(typed[0].buttons[-1].id)
    assert [r.rule_id for r in back] == ["CA-010"]
    assert [b.title for b in back[0].buttons] == ["Cajas Ejemplo", "Escribir otro", "Volver"]

    ruc = await supplier_chat.press(back[0].buttons[-1].id)
    assert [r.rule_id for r in ruc] == ["CA-002"]


@pytest.mark.parametrize("channel", CHANNELS)
async def test_type_another_volver_asks_the_ruc_when_no_name_was_offered(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
    tmp_path: Path,
    channel: Channel,
) -> None:
    """R-K46: CA-112 ends with "Volver", which asks the RUC question without a suggested name."""
    taxpayer = Taxpayer(
        ruc="20000000010",
        razon_social="S.A.C.",
        estado="ACTIVO",
        condicion="HABIDO",
        direccion_fiscal="AV. EJEMPLO 98, LIMA",
        establishments=(),
        source="fake",
        fetched_at=datetime(2026, 12, 1, tzinfo=UTC),
    )
    deps = ModuleDeps(sunat=FakeSunat({"20000000010": taxpayer}, {}), company_ruc=COMPANY_RUC)
    chat = CatalogChat(db_pool, tmp_path, channel, factories=FACTORIES, deps=deps, sender=OWNER)
    await chat.press("cat_newsupplier")
    name = await chat.send("20000000010")
    assert [r.rule_id for r in name] == ["CA-010"]
    assert [b.title for b in name[0].buttons] == ["Escribir otro", "Volver"]

    typed = await chat.press(name[0].buttons[0].id)
    assert [r.rule_id for r in typed] == ["CA-112"]
    back = await chat.press(typed[0].buttons[-1].id)

    assert [r.rule_id for r in back] == ["CA-002"]


@pytest.mark.parametrize("channel", CHANNELS)
async def test_sunat_warning_volver_asks_the_ruc_again(supplier_chat: CatalogChat) -> None:
    """R-K46: CA-008 ends with "Volver", which asks the RUC question again."""
    await supplier_chat.press("cat_newsupplier")
    warning = await supplier_chat.send("20000000044")
    assert [r.rule_id for r in warning] == ["CA-008"]
    assert warning[0].buttons[-1].title == "Volver"

    back = await supplier_chat.press(warning[0].buttons[-1].id)

    assert [r.rule_id for r in back] == ["CA-002"]


@pytest.mark.parametrize("channel", CHANNELS)
@pytest.mark.parametrize(("ruc", "rule_id"), [("20000000079", "CA-241"), ("20000000028", "CA-007")])
async def test_unverified_name_volver_asks_the_ruc_again(
    supplier_chat: CatalogChat, ruc: str, rule_id: str
) -> None:
    """R-K46: CA-007 and CA-241 end with "Volver", which asks the RUC question again."""
    await supplier_chat.press("cat_newsupplier")
    asked = await supplier_chat.send(ruc)
    assert [r.rule_id for r in asked] == [rule_id]
    assert asked[0].buttons[-1].title == "Volver"

    back = await supplier_chat.press(asked[0].buttons[-1].id)

    assert [r.rule_id for r in back] == ["CA-002"]


@pytest.mark.parametrize("channel", CHANNELS)
@pytest.mark.parametrize(
    ("text", "rule_id"),
    [("2000000001", "CA-003"), ("Estimados, saludos cordiales desde Lima.", "CA-004")],
)
async def test_ruc_retry_volver_opens_the_suppliers_list(
    supplier_chat: CatalogChat, text: str, rule_id: str
) -> None:
    """R-K46: a RUC retry collapses onto the RUC question; its "Volver" opens the suppliers list."""
    await supplier_chat.press("cat_newsupplier")
    retry = await supplier_chat.send(text)
    assert [r.rule_id for r in retry] == [rule_id]
    assert retry[0].buttons[-1].title == "Volver"

    back = await supplier_chat.press(retry[0].buttons[-1].id)

    assert [r.rule_id for r in back] == ["CA-105"]


@pytest.mark.parametrize("channel", CHANNELS)
async def test_a_stale_volver_on_the_name_question_asks_the_ruc_again(
    supplier_chat: CatalogChat,
) -> None:
    """R-K46: a second press of CA-010's "Volver" asks the open RUC question, not going back twice."""
    await supplier_chat.press("cat_newsupplier")
    name = await supplier_chat.send("20000000001")
    pressed = name[0].buttons[-1].id
    assert [r.rule_id for r in await supplier_chat.press(pressed)] == ["CA-002"]

    stale = await supplier_chat.press(pressed)

    assert [r.rule_id for r in stale] == ["CA-002"]
    assert stale[0].buttons[-1].title == "Volver"


async def _add_category(db_pool: AsyncConnectionPool[AsyncConnection[Any]], name: str = "Embalaje") -> int:
    """Add one category to the second seeded group and return its id."""
    async with db_pool.connection() as conn:
        group = next(g for g in await parties.groups(conn) if g.name == SEEDED_GROUPS[1])
        added = await parties.add_category(
            conn, group.id, name, actor=OWNER, now=datetime(2026, 12, 1, tzinfo=UTC)
        )
        return added.id


async def _to_categories(supplier_chat: CatalogChat) -> Sent:
    """Start a new supplier and type its name, returning the CA-113 picker."""
    await supplier_chat.press("cat_newsupplier")
    await supplier_chat.send("20000000001")
    [categories] = await supplier_chat.send("Cajas")
    return categories


@pytest.mark.parametrize("channel", CHANNELS)
async def test_categories_volver_asks_the_short_name_and_a_typed_name_asks_them_again(
    supplier_chat: CatalogChat, db_pool: AsyncConnectionPool[AsyncConnection[Any]]
) -> None:
    """R-K46: CA-113 ends with "Volver" to the short name; a typed name asks the categories again."""
    await _add_category(db_pool)
    categories = await _to_categories(supplier_chat)
    assert categories.rule_id == "CA-113"
    assert categories.buttons[-1].title == "Volver"

    back = await supplier_chat.press(categories.buttons[-1].id)
    assert [r.rule_id for r in back] == ["CA-010"]
    assert back[0].buttons[-1].title == "Volver"

    again = await supplier_chat.send("Otra Caja")
    assert [r.rule_id for r in again] == ["CA-113"]
    assert again[0].buttons[-1].title == "Volver"


@pytest.mark.parametrize("channel", CHANNELS)
async def test_empty_categories_volver_asks_the_short_name_again(
    supplier_chat: CatalogChat, db_pool: AsyncConnectionPool[AsyncConnection[Any]]
) -> None:
    """R-K46: CA-114 ends with "Volver" to the short name; a typed name asks the categories again."""
    await _add_category(db_pool)
    categories = await _to_categories(supplier_chat)
    done = next(b for b in categories.buttons if b.title == "Listo")
    empty = await supplier_chat.press(done.id)
    assert [r.rule_id for r in empty] == ["CA-114"]
    assert empty[0].buttons[-1].title == "Volver"

    back = await supplier_chat.press(empty[0].buttons[-1].id)
    assert [r.rule_id for r in back] == ["CA-010"]
    assert [r.rule_id for r in await supplier_chat.send("Otra Caja")] == ["CA-113"]


@pytest.mark.parametrize("channel", CHANNELS)
async def test_categories_page_two_keeps_its_own_volver(
    supplier_chat: CatalogChat, db_pool: AsyncConnectionPool[AsyncConnection[Any]]
) -> None:
    """R-K46: CA-113 page 2 keeps R-K45's own "Volver" to page 1, not a second one."""
    for number in range(9):
        await _add_category(db_pool, f"Cat {number:02d}")
    first = await _to_categories(supplier_chat)
    assert len(first.buttons) <= 10
    assert [b.title for b in first.buttons][-1] == "Volver"
    more = next(b for b in first.buttons if b.title == "Más")

    later = await supplier_chat.press(more.id)

    assert later[0].rule_id == "CA-113"
    assert len(later[0].buttons) <= 10
    assert [b.title for b in later[0].buttons] == ["Cat 07", "Cat 08", "Volver", "Listo"]
    own_back = next(b for b in later[0].buttons if b.title == "Volver")
    went = await supplier_chat.press(own_back.id)
    assert [b.id for b in went[0].buttons] == [b.id for b in first.buttons]


@pytest.mark.parametrize("channel", CHANNELS)
async def test_saved_supplier_volver_opens_the_card_and_creates_nothing(
    supplier_chat: CatalogChat, db_pool: AsyncConnectionPool[AsyncConnection[Any]]
) -> None:
    """R-K46: CA-011 ends with "Volver" to the supplier's card; pressing it creates nothing."""
    await _add_category(db_pool)
    categories = await _to_categories(supplier_chat)
    toggle = next(b for b in categories.buttons if b.title == "Embalaje")
    marked = await supplier_chat.press(toggle.id)
    done = next(b for b in marked[0].buttons if b.title == "Listo")
    saved = await supplier_chat.press(done.id)
    assert [r.rule_id for r in saved] == ["CA-011"]
    assert [b.title for b in saved[0].buttons] == ["Agregar contacto", "Ver ficha", "Listo", "Volver"]

    card = await supplier_chat.press(saved[0].buttons[-1].id)

    assert [r.rule_id for r in card] == ["CA-120"]
    async with db_pool.connection() as conn:
        cur = await conn.execute("SELECT count(*) FROM catalog_parties")
        assert await cur.fetchone() == (1,)


async def _edit_supplier(db_pool: AsyncConnectionPool[AsyncConnection[Any]]) -> int:
    """Store one verified supplier with a category and return its id."""
    category_id = await _add_category(db_pool, "Bebidas")
    now = datetime(2026, 12, 1, tzinfo=UTC)
    async with db_pool.connection() as conn:
        party = await parties.add_supplier(
            conn,
            parties.NewSupplier(
                ruc="20000000010",
                short_name="Cajas Ejemplo",
                legal_name="CAJAS EJEMPLO S.A.C.",
                estado="ACTIVO",
                condicion="HABIDO",
                address="AV. EJEMPLO 1, LIMA",
                verification="verified",
                checked_at=now,
                category_ids=[category_id],
            ),
            actor=OWNER,
            now=now,
        )
    return party.id


@pytest.mark.parametrize("channel", CHANNELS)
async def test_edit_email_volver_opens_the_card(
    supplier_chat: CatalogChat, db_pool: AsyncConnectionPool[AsyncConnection[Any]]
) -> None:
    """R-K46: CA-122 and its retry CA-123 end with "Volver" to the supplier's card."""
    party_id = await _edit_supplier(db_pool)
    asked = await supplier_chat.press(f"cat_supemail_{party_id}")
    assert [r.rule_id for r in asked] == ["CA-122"]
    assert asked[0].buttons[-1].title == "Volver"

    refused = await supplier_chat.send("no-es-correo")
    assert [r.rule_id for r in refused] == ["CA-123"]
    assert refused[0].buttons[-1].title == "Volver"

    card = await supplier_chat.press(refused[0].buttons[-1].id)

    assert [r.rule_id for r in card] == ["CA-120"]


@pytest.mark.parametrize("channel", CHANNELS)
async def test_edit_terms_volver_asks_currency_again_and_drops_the_currency(
    supplier_chat: CatalogChat, db_pool: AsyncConnectionPool[AsyncConnection[Any]]
) -> None:
    """R-K46: CA-124 opens the card; CA-125's "Volver" asks CA-124 again and drops the currency."""
    party_id = await _edit_supplier(db_pool)
    first = await supplier_chat.press(f"cat_supterms_{party_id}")
    assert [r.rule_id for r in first] == ["CA-124"]
    assert first[0].buttons[-1].title == "Volver"
    assert [r.rule_id for r in await supplier_chat.press(first[0].buttons[-1].id)] == ["CA-120"]

    await supplier_chat.press(f"cat_supterms_{party_id}")
    terms = await supplier_chat.choose("cat_supcur_usd")
    assert [r.rule_id for r in terms] == ["CA-125"]
    assert terms[0].buttons[-1].title == "Volver"

    back = await supplier_chat.press(terms[0].buttons[-1].id)
    assert [r.rule_id for r in back] == ["CA-124"]
    assert back[0].buttons[-1].title == "Volver"

    await supplier_chat.choose("cat_supcur_pen")
    saved = await supplier_chat.send("30 días")
    assert "Moneda: soles · Condiciones: 30 días" in saved[1].text


@pytest.mark.parametrize("channel", CHANNELS)
async def test_a_stale_volver_on_the_terms_question_asks_currency_again(
    supplier_chat: CatalogChat, db_pool: AsyncConnectionPool[AsyncConnection[Any]]
) -> None:
    """R-K46: a second press of CA-125's "Volver" asks the open CA-124, not going back twice."""
    party_id = await _edit_supplier(db_pool)
    await supplier_chat.press(f"cat_supterms_{party_id}")
    terms = await supplier_chat.choose("cat_supcur_usd")
    pressed = terms[0].buttons[-1].id
    assert [r.rule_id for r in await supplier_chat.press(pressed)] == ["CA-124"]

    stale = await supplier_chat.press(pressed)

    assert [r.rule_id for r in stale] == ["CA-124"]
    assert stale[0].buttons[-1].title == "Volver"


@pytest.mark.parametrize("channel", CHANNELS)
async def test_edit_bank_volver_asks_the_question_before_and_drops_later_answers(
    supplier_chat: CatalogChat, db_pool: AsyncConnectionPool[AsyncConnection[Any]]
) -> None:
    """R-K46: CA-126 opens the card; "Volver" walks CA-127 to CA-128 to CA-126, dropping answers."""
    party_id = await _edit_supplier(db_pool)
    first = await supplier_chat.press(f"cat_supbank_{party_id}")
    assert [r.rule_id for r in first] == ["CA-126"]
    assert first[0].buttons[-1].title == "Volver"
    assert [r.rule_id for r in await supplier_chat.press(first[0].buttons[-1].id)] == ["CA-120"]

    await supplier_chat.press(f"cat_supbank_{party_id}")
    currency = await supplier_chat.send("Banco A")
    assert [r.rule_id for r in currency] == ["CA-128"]
    assert currency[0].buttons[-1].title == "Volver"
    bank_again = await supplier_chat.press(currency[0].buttons[-1].id)
    assert [r.rule_id for r in bank_again] == ["CA-126"]
    again = await supplier_chat.send("Banco B")
    assert [r.rule_id for r in again] == ["CA-128"]
    account = await supplier_chat.choose("cat_supbankcur_usd")
    assert [r.rule_id for r in account] == ["CA-127"]
    assert account[0].buttons[-1].title == "Volver"
    currency_again = await supplier_chat.press(account[0].buttons[-1].id)
    assert [r.rule_id for r in currency_again] == ["CA-128"]
    assert currency_again[0].buttons[-1].title == "Volver"

    await supplier_chat.choose("cat_supbankcur_pen")
    saved = await supplier_chat.send("0011001234")

    assert [r.rule_id for r in saved] == ["CA-121", "CA-120"]
    assert "Banco B ···1234" in saved[1].text
    async with db_pool.connection() as conn:
        party = await parties.get_party(conn, party_id)
    assert party is not None
    assert party.bank is not None
    assert (party.bank.bank, party.bank.account, party.bank.currency) == ("Banco B", "0011001234", "PEN")


@pytest.mark.parametrize("channel", CHANNELS)
async def test_an_edit_volver_on_a_hidden_supplier_opens_the_list(
    supplier_chat: CatalogChat, db_pool: AsyncConnectionPool[AsyncConnection[Any]]
) -> None:
    """R-K46: re-asking an edit question whose supplier was hidden meanwhile opens the suppliers list."""
    party_id = await _edit_supplier(db_pool)
    await supplier_chat.press(f"cat_supterms_{party_id}")
    terms = await supplier_chat.choose("cat_supcur_usd")
    async with db_pool.connection() as conn:
        await parties.hide_party(conn, party_id, True, actor=OWNER, now=datetime(2026, 12, 1, tzinfo=UTC))

    listed = await supplier_chat.press(terms[0].buttons[-1].id)

    assert [r.rule_id for r in listed] == ["CA-105"]


@pytest.mark.parametrize("channel", CHANNELS)
async def test_edit_name_volver_after_a_retry_opens_the_card(
    supplier_chat: CatalogChat, db_pool: AsyncConnectionPool[AsyncConnection[Any]]
) -> None:
    """R-K46: CA-112 on an edit keeps "Volver" to the card after a retry."""
    party_id = await _edit_supplier(db_pool)
    asked = await supplier_chat.press(f"cat_supedit_{party_id}")
    assert [r.rule_id for r in asked] == ["CA-112"]
    assert asked[0].buttons[-1].title == "Volver"

    retry = await supplier_chat.send("x" * 41)
    assert [r.rule_id for r in retry] == ["CA-112"]
    assert retry[0].buttons[-1].title == "Volver"

    card = await supplier_chat.press(retry[0].buttons[-1].id)

    assert [r.rule_id for r in card] == ["CA-120"]


@pytest.mark.parametrize("channel", CHANNELS)
async def test_edit_categories_volver_opens_the_card(
    supplier_chat: CatalogChat, db_pool: AsyncConnectionPool[AsyncConnection[Any]]
) -> None:
    """R-K46: CA-113 on an edit ends with "Volver" to the supplier's card."""
    party_id = await _edit_supplier(db_pool)
    asked = await supplier_chat.press(f"cat_supcats_{party_id}")
    assert [r.rule_id for r in asked] == ["CA-113"]
    assert asked[0].buttons[-1].title == "Volver"

    card = await supplier_chat.press(asked[0].buttons[-1].id)

    assert [r.rule_id for r in card] == ["CA-120"]
