"""Adding a supplier from the chat, on both channels, against real Postgres (R-C5 to R-C8)."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from code_key import CODE_KEY
from psycopg import AsyncConnection
from psycopg_pool import AsyncConnectionPool

from integration.catalog_chat import (  # noqa: F401  clean_catalog_chat is autouse once imported
    CHANNELS,
    OWNER,
    CatalogChat,
    Channel,
    Replies,
    clean_catalog_chat,
)
from integration.catalog_db import COMPANY_RUC, SEEDED_GROUPS, add_padron, catalog_fake_sunat
from invoicebot.channels.base import InboundMessage
from invoicebot.config.loader import load_config
from invoicebot.kernel.context import KernelServices, address_taken_for, recipient_channel_for
from invoicebot.kernel.daily import KernelTaskContext
from invoicebot.kernel.menu import MenuSlot
from invoicebot.kernel.people import DbSenders
from invoicebot.kernel.registry import Module, ModuleContext
from invoicebot.kernel.texts import Catalog, merge
from invoicebot.kernel.wiring import ModuleDeps
from invoicebot.modules import AVAILABLE
from invoicebot.modules.catalog import api, parties, suppliers
from invoicebot.modules.catalog.screens_suppliers import suggest_short_name
from invoicebot.modules.catalog.settings import CatalogSettings
from invoicebot.modules.catalog.texts_es import CATALOG
from invoicebot.sunat.fake import FakeSunat
from invoicebot.sunat.port import Taxpayer

pytestmark = pytest.mark.asyncio(loop_scope="session")

type Pool = AsyncConnectionPool[AsyncConnection[Any]]

FACTORIES = {**AVAILABLE, "catalog": api.build}
_EXAMPLE_CONFIG = Path(__file__).resolve().parents[2] / "config" / "example.yaml"
NOW = datetime(2026, 12, 1, 15, 0, tzinfo=UTC)


@pytest.fixture
def sunat() -> FakeSunat:
    return catalog_fake_sunat()


@pytest.fixture
def chat(db_pool: Pool, tmp_path: Path, channel: Channel, sunat: FakeSunat) -> CatalogChat:
    deps = ModuleDeps(sunat=sunat, company_ruc=COMPANY_RUC)
    return CatalogChat(db_pool, tmp_path, channel, factories=FACTORIES, deps=deps, sender=OWNER)


async def _category(pool: Pool, name: str = "Embalaje") -> int:
    async with pool.connection() as conn:
        group = next(g for g in await parties.groups(conn) if g.name == SEEDED_GROUPS[1])
        return (await parties.add_category(conn, group.id, name, actor=OWNER, now=NOW)).id


async def _stored(pool: Pool, ruc: str) -> parties.Party | None:
    async with pool.connection() as conn:
        return await parties.party_by_ruc(conn, ruc)


async def _start(chat: CatalogChat, text: str) -> Replies:
    """Press "Nuevo proveedor" and send ``text``."""
    asked = await chat.press("cat_newsupplier")
    assert [sent.rule_id for sent in asked] == ["CA-002"]
    return await chat.send(text)


async def _mark_and_finish(chat: CatalogChat, categories: Replies, category_id: int) -> Replies:
    assert [sent.rule_id for sent in categories] == ["CA-113"]
    toggled = await chat.choose(f"cat_supcat_toggle{category_id}")
    assert toggled[0].buttons[0].title == "✓ Embalaje"
    return await chat.choose("cat_supcat_done")


def _rules(replies: Replies) -> list[str | None]:
    return [sent.rule_id for sent in replies]


@pytest.mark.parametrize("channel", CHANNELS)
async def test_known_ruc_is_saved_verified(chat: CatalogChat, db_pool: Pool) -> None:
    """R-C8: a RUC SUNAT knows is named, categorised and saved as verified, with one audit row."""
    category = await _category(db_pool)

    facts = await _start(chat, "20000000001")

    assert _rules(facts) == ["CA-010"]
    assert facts[0].text == (
        "Catálogo\nCAJAS EJEMPLO S.A.C.\nSUNAT: activo, habido · AV. EJEMPLO 120, LIMA\n"
        "¿Con qué nombre corto lo llamamos?"
    )
    assert [b.title for b in facts[0].buttons] == ["Cajas Ejemplo", "Escribir otro", "Volver"]
    # Close to the real clock: the focus times out on the gap between two messages.
    when = datetime.now(UTC).replace(microsecond=0) + timedelta(minutes=5)
    await chat.choose("cat_supname")
    await chat.choose(f"cat_supcat_toggle{category}")
    chat.at(when)
    saved = await chat.choose("cat_supcat_done")

    assert _rules(saved) == ["CA-011"]
    assert saved[0].text == (
        "Catálogo · Cajas Ejemplo\nGuardado en Embalaje. Falta: correo de cotizaciones, contactos."
    )
    assert [b.title for b in saved[0].buttons] == ["Agregar contacto", "Ver ficha", "Listo", "Volver"]
    party = await _stored(db_pool, "20000000001")
    assert party is not None
    assert (party.verification, party.sunat_checked_at) == ("verified", when)
    async with db_pool.connection() as conn:
        cur = await conn.execute("SELECT actor_profile_id FROM k_audit WHERE action = 'supplier_added'")
        assert await cur.fetchall() == [(OWNER,)]


@pytest.mark.parametrize("channel", CHANNELS)
async def test_stored_ruc_names_the_supplier(chat: CatalogChat, db_pool: Pool) -> None:
    """R-C5: a RUC already in the catalog is named with the month it was added."""
    category = await _category(db_pool)
    new = parties.NewSupplier(
        ruc="20000000010",
        short_name="Bebidas Ejemplo",
        legal_name="BEBIDAS EJEMPLO S.A.C.",
        estado="ACTIVO",
        condicion="HABIDO",
        address=None,
        verification="verified",
        checked_at=NOW,
        category_ids=(category,),
    )
    async with db_pool.connection() as conn:
        await parties.add_supplier(conn, new, actor=OWNER, now=datetime(2025, 3, 10, tzinfo=UTC))

    replies = await _start(chat, "20000000010")

    assert replies[0].rule_id == "CA-006"
    assert replies[0].text == "Catálogo\nEse RUC ya es Bebidas Ejemplo (desde 03/2025). Te muestro su ficha."


@pytest.mark.parametrize("channel", CHANNELS)
async def test_invalid_ruc_never_reaches_sunat(chat: CatalogChat, sunat: FakeSunat) -> None:
    """R-C5: a bad RUC says why, and SUNAT is not asked."""
    short = await _start(chat, "2000000001")
    bad_digit = await chat.send("20000000002")

    assert _rules(short) == _rules(bad_digit) == ["CA-003"]
    assert "tiene 10 dígitos; debe tener 11" in short[0].text
    assert "el dígito verificador no cuadra" in bad_digit[0].text
    assert sunat.calls == []


@pytest.mark.parametrize("channel", CHANNELS)
async def test_ruc_missing_from_the_padron_is_saved_unverified(chat: CatalogChat, db_pool: Pool) -> None:
    """R-C6, E-D060: a RUC the padrón copy lacks may be new; it is saved unverified, not refused."""
    category = await _category(db_pool)

    asked = await _start(chat, "20000000079")
    assert _rules(asked) == ["CA-241"]
    assert "20000000079" in asked[0].text
    saved = await _mark_and_finish(chat, await chat.send("Envases Ejemplo"), category)

    assert _rules(saved) == ["CA-011"]
    party = await _stored(db_pool, "20000000079")
    assert party is not None
    assert (party.verification, party.legal_name) == ("unverified", None)


@pytest.mark.parametrize("channel", CHANNELS)
async def test_sunat_down_is_asked_for_a_name_even_with_a_padron_row(
    chat: CatalogChat, db_pool: Pool
) -> None:
    """R-C6, E-D022: with SUNAT down a padrón row is not used; the typed name is saved unverified."""
    category = await _category(db_pool)
    async with db_pool.connection() as conn:
        await add_padron(conn, "20000000028", "PALLETS EJEMPLO E.I.R.L.", "ACTIVO", "HABIDO")

    asked = await _start(chat, "20000000028")
    assert _rules(asked) == ["CA-007"]
    saved = await _mark_and_finish(chat, await chat.send("Pallets Ejemplo"), category)

    assert _rules(saved) == ["CA-011"]
    party = await _stored(db_pool, "20000000028")
    assert party is not None
    assert (party.verification, party.legal_name) == ("unverified", None)


@pytest.mark.parametrize("channel", CHANNELS)
async def test_no_answer_is_saved_without_a_legal_name_and_rechecked_later(
    chat: CatalogChat, db_pool: Pool
) -> None:
    """R-C21: with no answer at all the typed name is saved, and the daily recheck verifies it."""
    category = await _category(db_pool)

    asked = await _start(chat, "20000000036")
    assert _rules(asked) == ["CA-007"]
    saved = await _mark_and_finish(chat, await chat.send("Pallets Ejemplo"), category)

    assert _rules(saved) == ["CA-011"]
    party = await _stored(db_pool, "20000000036")
    assert party is not None
    assert (party.verification, party.legal_name) == ("unverified", None)

    recovered = Taxpayer(
        ruc="20000000036",
        razon_social="PALLETS DOS EJEMPLO S.A.C.",
        estado="ACTIVO",
        condicion="HABIDO",
        direccion_fiscal="AV. DOS 36, LIMA",
        establishments=(),
        source="fake",
        fetched_at=NOW,
    )
    await _recheck(db_pool, FakeSunat({recovered.ruc: recovered}, {}))
    async with db_pool.connection() as conn:
        cur = await conn.execute(
            "SELECT payload_json ->> 'recipient' FROM outbox WHERE payload_json ->> 'rule_id' = 'CA-009'"
        )
        assert await cur.fetchall() == [(OWNER,)]


async def _ignore(ctx: ModuleContext, msg: InboundMessage) -> None: ...


async def _recheck(pool: Pool, port: FakeSunat) -> None:
    """Run the daily task with the kernel's own context, as the ops loop does."""
    cfg = load_config(_EXAMPLE_CONFIG)
    owner = cfg.profiles["yo"]
    cfg = cfg.model_copy(
        update={"owner": cfg.owner.model_copy(update={"profile": OWNER}), "profiles": {OWNER: owner}}
    )
    task = suppliers.recheck_task(port, CatalogSettings().recheck_at)
    module = Module("catalog", "admin", "Catálogo", (), "ca_", _ignore, Catalog("CA-", {}), (task,))
    senders = DbSenders()
    services = KernelServices(
        senders,
        recipient_channel_for(cfg, senders),
        address_taken_for(cfg, senders),
        cfg.owner.timezone,
        MenuSlot(),
        code_key=CODE_KEY,
    )
    await task.run(
        KernelTaskContext(pool, module, services, merge([CATALOG]), OWNER, lambda: NOW, timedelta(minutes=30))
    )


@pytest.mark.parametrize("channel", CHANNELS)
async def test_flagged_supplier_kept_is_marked(chat: CatalogChat, db_pool: Pool) -> None:
    """R-C7: a flagged supplier saved anyway is marked after CA-011."""
    category = await _category(db_pool)

    warned = await _start(chat, "20000000044")

    assert _rules(warned) == ["CA-008"]
    assert [b.title for b in warned[0].buttons] == ["Guardar igual", "No guardar", "Volver"]
    facts = await chat.choose("cat_supkeep")
    assert _rules(facts) == ["CA-010"]
    saved = await _mark_and_finish(chat, await chat.choose("cat_supname"), category)
    assert _rules(saved) == ["CA-011", "CA-116"]
    assert saved[1].text.endswith("Guardado con la marca ⚠ no habido. Se verá al pedirle cotización.")


@pytest.mark.parametrize("channel", CHANNELS)
async def test_flagged_supplier_dropped_is_not_saved(chat: CatalogChat, db_pool: Pool) -> None:
    """R-C7: "No guardar" saves nothing and goes back to the suppliers."""
    await _start(chat, "20000000044")

    replies = await chat.choose("cat_supdrop")

    assert _rules(replies) == ["CA-111", "CA-105"]
    assert await _stored(db_pool, "20000000044") is None


@pytest.mark.parametrize("channel", CHANNELS)
async def test_forwarded_email_gives_its_supplier_ruc(chat: CatalogChat) -> None:
    """R-C5: a forwarded email's one RUC is used, and the company's own is left out."""
    email = f"Estimados, adjunto cotización. Cliente RUC {COMPANY_RUC}. Cajas Ejemplo, RUC 20000000001."

    replies = await _start(chat, email)

    assert _rules(replies) == ["CA-010"]
    assert "CAJAS EJEMPLO S.A.C." in replies[0].text


@pytest.mark.parametrize("channel", CHANNELS)
async def test_forwarded_email_with_two_rucs_asks_which(chat: CatalogChat) -> None:
    """R-C5: with several RUCs the admin picks one."""
    replies = await _start(chat, "Proveedores: 20000000001 y 20000000044, saludos")

    assert _rules(replies) == ["CA-110"]
    assert [b.title for b in replies[0].buttons] == ["20000000001", "20000000044", "Volver"]
    assert _rules(await chat.press(replies[0].buttons[0].id)) == ["CA-010"]


@pytest.mark.parametrize("channel", CHANNELS)
async def test_forwarded_email_without_a_ruc(chat: CatalogChat) -> None:
    """R-C5: an email with no RUC asks for it."""
    assert _rules(await _start(chat, "Estimados, saludos cordiales desde Lima.")) == ["CA-004"]


@pytest.mark.parametrize("channel", CHANNELS)
async def test_a_ruc_typed_on_the_home_starts_a_new_supplier(chat: CatalogChat) -> None:
    """R-C4: a RUC nothing holds, typed on the home, is looked up."""
    await chat.press("cat_open")

    assert _rules(await chat.send("20000000001")) == ["CA-010"]


@pytest.mark.parametrize("channel", CHANNELS)
async def test_finishing_without_a_category_asks_for_one(chat: CatalogChat, db_pool: Pool) -> None:
    """R-C8: a supplier needs at least one category."""
    await _category(db_pool)
    await _start(chat, "20000000001")
    await chat.choose("cat_supname")

    replies = await chat.choose("cat_supcat_done")

    assert _rules(replies) == ["CA-114"]
    assert [b.title for b in replies[0].buttons] == ["Embalaje", "Listo", "Volver"]
    assert await _stored(db_pool, "20000000001") is None


@pytest.mark.parametrize("channel", CHANNELS)
async def test_without_any_category_nothing_is_saved(chat: CatalogChat, db_pool: Pool) -> None:
    """R-C8: with no category in the catalog the admin is sent to create one."""
    await _start(chat, "20000000001")

    assert _rules(await chat.choose("cat_supname")) == ["CA-115"]
    assert await _stored(db_pool, "20000000001") is None


@pytest.mark.parametrize("channel", CHANNELS)
async def test_typed_short_name_is_checked(chat: CatalogChat, db_pool: Pool) -> None:
    """R-C8: a typed short name over 40 characters is asked again."""
    await _category(db_pool)
    await _start(chat, "20000000001")
    assert _rules(await chat.choose("cat_supother")) == ["CA-112"]

    assert _rules(await chat.send("x" * 41)) == ["CA-112"]
    assert _rules(await chat.send("  Cajas  ")) == ["CA-113"]


@pytest.mark.parametrize(
    ("legal_name", "short"),
    [
        ("CAJAS EJEMPLO S.A.C.", "Cajas Ejemplo"),
        ("DISTRIBUIDORA EJEMPLO ESTE S.R.L.", "Distribuidora"),
        ("PALLETS EJEMPLO E.I.R.L.", "Pallets Ejemplo"),
        ("S.A.C.", ""),
    ],
)
async def test_suggested_short_name(legal_name: str, short: str) -> None:
    """R-C8: the suggestion drops the legal form and fits a button."""
    assert suggest_short_name(legal_name) == short


@pytest.mark.parametrize("channel", CHANNELS)
async def test_an_old_suggestion_names_no_other_company(
    chat: CatalogChat, db_pool: Pool, sunat: FakeSunat
) -> None:
    """R-C6: the suggested name of one RUC is not taken once another RUC is on screen."""
    await _category(db_pool)
    sunat.clear("20000000028")
    [first] = await _start(chat, "20000000001")
    await _start(chat, "20000000028")

    replies = await chat.press(first.buttons[0].id)

    assert "CA-113" not in _rules(replies)


@pytest.mark.parametrize("channel", CHANNELS)
async def test_an_old_warning_answer_shows_the_current_warning(chat: CatalogChat, db_pool: Pool) -> None:
    """R-C22, R-C7: "Guardar igual" and "No guardar" of an earlier warning save and drop nothing."""
    await _category(db_pool)
    [first] = await _start(chat, "20000000044")
    old_keep, old_drop = first.buttons[0].id, first.buttons[1].id
    [second] = await _start(chat, "20000000044")

    [after_keep] = await chat.press(old_keep)
    [after_drop] = await chat.press(old_drop)

    assert (after_keep.rule_id, after_drop.rule_id) == ("CA-008", "CA-008")
    assert after_keep.text == second.text
    assert await _stored(db_pool, "20000000044") is None
    assert _rules(await chat.choose("cat_supkeep")) == ["CA-010"]


@pytest.mark.parametrize("channel", CHANNELS)
async def test_an_old_category_picker_changes_and_saves_nothing(chat: CatalogChat, db_pool: Pool) -> None:
    """R-C22, R-C8: a toggle and "Listo" of an earlier supplier's picker leave the current picker as it is."""
    category = await _category(db_pool)
    await _start(chat, "20000000001")
    [first] = await chat.choose("cat_supname")
    old_toggle = first.buttons[0].id
    old_done = next(b.id for b in first.buttons if b.title == "Listo")
    await _start(chat, "20000000044")
    await chat.choose("cat_supkeep")
    [second] = await chat.choose("cat_supname")

    [after_toggle] = await chat.press(old_toggle)
    [after_done] = await chat.press(old_done)

    assert [b.title for b in after_toggle.buttons] == [b.title for b in second.buttons]
    assert after_done.rule_id == "CA-113"
    assert await _stored(db_pool, "20000000001") is None
    assert await _stored(db_pool, "20000000044") is None
    saved = await _mark_and_finish(chat, [after_done], category)
    assert _rules(saved)[0] == "CA-011"


@pytest.mark.parametrize("channel", CHANNELS)
async def test_an_old_warning_button_at_a_later_question_opens_the_list(
    chat: CatalogChat, db_pool: Pool
) -> None:
    """R-C22: "No guardar" or "Guardar igual" of the warning, pressed at a later question, open the list."""
    await _category(db_pool)
    [warned] = await _start(chat, "20000000044")
    old_keep = warned.buttons[0].id
    await chat.choose("cat_supkeep")
    [at_name] = await chat.press(old_keep)
    # The list opened and ended that flow, so a second one goes on to the categories.
    [warned] = await _start(chat, "20000000044")
    old_drop = warned.buttons[1].id
    await chat.choose("cat_supkeep")
    assert _rules(await chat.choose("cat_supname")) == ["CA-113"]

    at_categories = await chat.press(old_drop)

    assert at_name.rule_id == "CA-105"
    assert _rules(at_categories) == ["CA-105"]
    assert await _stored(db_pool, "20000000044") is None


@pytest.mark.parametrize("channel", CHANNELS)
async def test_a_category_button_after_the_supplier_was_saved_opens_the_list(
    chat: CatalogChat, db_pool: Pool
) -> None:
    """R-C22: a category toggle kept from the picker, pressed after the supplier was saved, does nothing.

    A regression guard: the focus has left the flow, so the list opens whatever the step check does.
    """
    category = await _category(db_pool)
    await _start(chat, "20000000001")
    [picker] = await chat.choose("cat_supname")
    old_toggle = picker.buttons[0].id
    await _mark_and_finish(chat, [picker], category)
    stored = await _stored(db_pool, "20000000001")

    after = await chat.press(old_toggle)

    assert _rules(after) == ["CA-105"]
    assert await _stored(db_pool, "20000000001") == stored


@pytest.mark.parametrize("channel", CHANNELS)
async def test_an_old_name_button_at_the_category_question_opens_the_list(
    chat: CatalogChat, db_pool: Pool
) -> None:
    """R-C22: the name question's suggestion and "Escribir otro", pressed at the categories, open the list."""
    await _category(db_pool)
    [named] = await _start(chat, "20000000001")
    suggestion = named.buttons[0].id
    assert _rules(await chat.send("Mi nombre")) == ["CA-113"]
    after_suggestion = await chat.press(suggestion)
    # The list opened and ended that flow, so a second one goes on to the categories.
    [named] = await _start(chat, "20000000001")
    other = next(b.id for b in named.buttons if b.title == "Escribir otro")
    assert _rules(await chat.send("Mi nombre")) == ["CA-113"]

    after_other = await chat.press(other)

    assert _rules(after_suggestion) == ["CA-105"]
    assert _rules(after_other) == ["CA-105"]
    assert await _stored(db_pool, "20000000001") is None


async def _two_name_questions(chat: CatalogChat) -> tuple[Replies, Replies]:
    """Reach the name question for 20000000044, then again for 20000000001."""
    await _start(chat, "20000000044")
    first = await chat.choose("cat_supkeep")
    second = await _start(chat, "20000000001")
    return first, second


@pytest.mark.parametrize("channel", CHANNELS)
@pytest.mark.parametrize("which", [0, 1], ids=["suggestion", "type_another"])
async def test_an_old_name_button_asks_the_current_supplier_again(
    chat: CatalogChat, db_pool: Pool, which: int
) -> None:
    """R-C22: an earlier supplier's name buttons leave the current one on screen and unsaved."""
    await _category(db_pool)
    first, [second] = await _two_name_questions(chat)

    [replies] = await chat.press(first[0].buttons[which].id)

    assert replies.rule_id == "CA-010"
    assert (replies.text, replies.buttons) == (second.text, second.buttons)
    assert _rules(await chat.send("Cajas")) == ["CA-113"]
    assert await _stored(db_pool, "20000000001") is None
    assert await _stored(db_pool, "20000000044") is None


@pytest.mark.parametrize("channel", CHANNELS)
async def test_an_old_ruc_button_shows_the_current_choices(chat: CatalogChat, sunat: FakeSunat) -> None:
    """R-C22: a RUC picker's button, pressed during a newer picker, looks nothing up."""
    [first] = await _start(chat, "Proveedores: 20000000001 y 20000000044, saludos")
    [second] = await _start(chat, "Proveedores: 20000000010 y 20000000028, saludos")

    [replies] = await chat.press(first.buttons[0].id)

    assert replies.rule_id == "CA-110"
    assert replies.buttons == second.buttons
    assert sunat.calls == []


@pytest.mark.parametrize("channel", CHANNELS)
async def test_an_old_type_another_at_the_unverified_name_opens_the_list(
    chat: CatalogChat, db_pool: Pool
) -> None:
    """R-C22: "Escribir otro" is not a button of the unverified-name question."""
    [facts] = await _start(chat, "20000000001")
    assert _rules(await _start(chat, "20000000079")) == ["CA-241"]

    replies = await chat.press(facts.buttons[1].id)

    assert _rules(replies) == ["CA-105"]
    assert await _stored(db_pool, "20000000079") is None


@pytest.mark.parametrize("channel", CHANNELS)
async def test_a_gastos_ruc_can_be_made_a_supplier(chat: CatalogChat, db_pool: Pool) -> None:
    """R-C6: a vendor's RUC offers "Hacer proveedor", which asks the categories and converts it."""
    category = await _category(db_pool)
    new = parties.NewVendor(short_name="Gasto Ejemplo", ruc="20000000010")
    async with db_pool.connection() as conn:
        vendor = await parties.add_vendor(conn, new, actor=OWNER, now=NOW)

    [offer] = await _start(chat, "20000000010")
    categories = await chat.press(f"cat_mksupplier_{vendor.id}")
    await _mark_and_finish(chat, categories, category)

    assert offer.rule_id == "CA-572"
    assert "Hacer proveedor" in [b.title for b in offer.buttons]
    stored = await _stored(db_pool, "20000000010")
    assert stored is not None
    assert (stored.id, stored.kind) == (vendor.id, "supplier")
    async with db_pool.connection() as conn:
        assert [c.id for c in await parties.party_categories(conn, vendor.id)] == [category]


@pytest.mark.parametrize("channel", CHANNELS)
async def test_a_flagged_gastos_ruc_warns_before_converting(chat: CatalogChat, db_pool: Pool) -> None:
    """R-C7: "Hacer proveedor" on a vendor SUNAT has flagged warns first."""
    await _category(db_pool)
    new = parties.NewVendor(
        short_name="Gasto Ejemplo", ruc="20000000010", estado="BAJA DE OFICIO", condicion="HABIDO"
    )
    async with db_pool.connection() as conn:
        vendor = await parties.add_vendor(conn, new, actor=OWNER, now=NOW)
    await _start(chat, "20000000010")

    [warning] = await chat.press(f"cat_mksupplier_{vendor.id}")
    [categories] = await chat.choose("cat_supkeep")

    assert warning.rule_id == "CA-008"
    assert categories.rule_id == "CA-113"


@pytest.mark.parametrize("channel", CHANNELS)
async def test_an_old_make_supplier_press_converts_nothing(chat: CatalogChat, db_pool: Pool) -> None:
    """R-C6: "Hacer proveedor" on a record that is already a supplier asks no categories."""
    category = await _category(db_pool)
    new = parties.NewVendor(short_name="Gasto Ejemplo", ruc="20000000010")
    async with db_pool.connection() as conn:
        vendor = await parties.add_vendor(conn, new, actor=OWNER, now=NOW)
        await parties.make_supplier(conn, vendor.id, [category], actor=OWNER, now=NOW)
    await _start(chat, "20000000010")

    replies = await chat.press(f"cat_mksupplier_{vendor.id}")

    assert "CA-113" not in _rules(replies)
