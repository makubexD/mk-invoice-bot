"""Admin → Mensajes over the front door: find, read, change and restore a text (admin spec R-A9 on)."""

from collections.abc import AsyncIterator, Iterable
from datetime import UTC, datetime, timedelta
from pathlib import Path

import httpx
import pytest
import pytest_asyncio
from code_key import CODE_KEY

from integration.admin_chat import OWNER, Channel, Chat, Pool, titles
from integration.catalog_db import COMPANY_RUC, catalog_fake_sunat
from invoicebot.channels.base import OutboundMessage
from invoicebot.channels.whatsapp.client import WhatsAppClient
from invoicebot.channels.whatsapp.transport import PaidTemplates, address_book, make_transport
from invoicebot.config.loader import load_config
from invoicebot.config.models import ChannelTemplates, WhatsAppChannel
from invoicebot.kernel.registry import Catalog, Module
from invoicebot.kernel.store import Cover, add_cover
from invoicebot.kernel.text_store import StoredText, save_text, stored_texts
from invoicebot.kernel.wiring import ModuleDeps, ModuleFactory, erp_wiring
from invoicebot.modules import AVAILABLE
from invoicebot.modules.admin.messages import TEXT_STEPS
from invoicebot.queue.outbox import OutboxRow

pytestmark = [pytest.mark.asyncio(loop_scope="session"), pytest.mark.usefixtures("empty_texts")]


EXAMPLE_CONFIG = Path(__file__).resolve().parents[2] / "config" / "example.yaml"
OTHER = "luis"
BEARER = "synthetic-bearer-value"


async def _start(
    pool: Pool,
    tmp_path: Path,
    channel: Channel,
    enabled: str = "admin",
    available: dict[str, ModuleFactory] = AVAILABLE,
) -> Chat:
    async with pool.connection() as conn:
        for table in ("outbox", "k_grants", "k_audit", "k_focus", "k_people"):
            await conn.execute(f"DELETE FROM {table}")  # noqa: S608 - fixed table names
    (tmp_path / "erp.yaml").write_text(f"enabled: [{enabled}]\n", encoding="utf-8")
    deps = ModuleDeps(sunat=catalog_fake_sunat(), company_ruc=COMPANY_RUC)
    erp = await erp_wiring(
        pool, tmp_path, load_config(EXAMPLE_CONFIG), available, deps=deps, code_key=CODE_KEY
    )
    assert erp is not None
    return Chat(pool, erp.front_door, channel)


@pytest_asyncio.fixture(loop_scope="session")
async def chat(db_pool: Pool, tmp_path: Path) -> AsyncIterator[Chat]:
    """A Telegram chat over clean kernel tables with only the admin module."""
    yield await _start(db_pool, tmp_path, "telegram")
    async with db_pool.connection() as conn:
        await conn.execute("DELETE FROM channel_windows WHERE recipient = %s", (OWNER,))


async def _store(pool: Pool, text_id: str, body: str) -> None:
    async with pool.connection() as conn:
        await save_text(conn, StoredText(text_id, body, OWNER, datetime(2026, 12, 5, 15, 0, tzinfo=UTC)))


async def test_the_home_offers_changed_by_area_and_back(chat: Chat) -> None:
    """R-A9: Mensajes asks for a word or a code; "Volver" goes to the menu."""
    home = await chat.mensajes()

    assert titles(home) == ["Cambiados", "Por área", "Volver"]
    [menu] = await chat.press(home, "Volver")
    assert menu.rule_id == "AD-001"


async def test_a_search_lists_the_hits_with_their_codes(chat: Chat) -> None:
    """R-A9: each row is a code and the start of its text, at most 20 characters."""
    await chat.mensajes()

    [found] = await chat.send("enlace")

    assert found.rule_id == "AD-040"
    assert "«enlace»" in found.text
    assert titles(found)[-1] == "Volver"
    assert any(title.startswith("AD-012 Envía") for title in titles(found))
    assert all(len(title) <= 20 for title in titles(found))


async def test_a_long_result_comes_in_pages_of_eight(chat: Chat) -> None:
    """R-A9: eight to a page, then "Más" and "Volver"."""
    await chat.mensajes()

    [first] = await chat.send("AD-0")
    [second] = await chat.press(first, "Más")

    assert len(first.buttons) == 10
    assert titles(first)[-2:] == ["Más", "Volver"]
    assert second.rule_id == "AD-040"
    assert not {b.id for b in first.buttons[:8]} & {b.id for b in second.buttons[:8]}


async def test_no_hit_says_so_and_the_next_word_searches_again(chat: Chat) -> None:
    """R-A9, R-A23: the query is shown back cut to 40, and "gastos" is a word to search."""
    await chat.mensajes()

    [none] = await chat.send("z" * 60)
    [again] = await chat.send("gastos")

    assert none.rule_id == "AD-042"
    assert f"«{'z' * 40}»" in none.text
    assert again.rule_id in {"AD-040", "AD-042"}


async def test_an_exact_code_opens_its_card(chat: Chat) -> None:
    """R-A11: the preview comes first, then the card with what the bot fills in."""
    await chat.mensajes()

    preview, card = await chat.send("ad-012")

    assert preview.rule_id == "AD-041"
    assert "https://t.me/ejemplo_bot" in preview.text
    assert card.rule_id == "AD-047"
    assert "AD-012 · Admin\nTexto (original):" in card.text
    assert "{name} el nombre de la persona; {link} el enlace de invitación." in card.text
    assert titles(card) == ["Cambiar", "Volver"]


async def test_a_changed_text_says_who_and_when(db_pool: Pool, tmp_path: Path) -> None:
    """R-A10, R-A11: "Cambiados" lists it, and its card offers "Original"."""
    await _store(db_pool, "AD-039", "Escribe lo que buscas.")
    await _store(db_pool, "AD-012", "Roto, sin partes.")
    chat = await _start(db_pool, tmp_path, "telegram")
    [menu] = await chat.send("/admin")
    [home] = await chat.press(menu, "Mensajes")

    [changed] = await chat.press(home, "Cambiados")
    _, card = await chat.press(changed, titles(changed)[0])

    assert "Escribe lo que buscas." in home.text
    assert changed.rule_id == "AD-044"
    assert titles(changed) == ["AD-039 Escribe lo qu", "Volver"]
    assert "cambiado el 05/12 por" in card.text
    assert titles(card) == ["Cambiar", "Original", "Volver"]


async def test_with_nothing_changed_cambiados_says_so(chat: Chat) -> None:
    """R-A10: no changed message."""
    home = await chat.mensajes()

    [reply] = await chat.press(home, "Cambiados")

    assert reply.rule_id == "AD-043"
    assert titles(reply) == ["Volver"]


async def test_por_area_lists_only_the_enabled_catalogs(chat: Chat) -> None:
    """R-A10: a disabled module's texts are neither listed nor found."""
    home = await chat.mensajes()

    [areas] = await chat.press(home, "Por área")
    [general] = await chat.press(areas, "General")
    [none] = await chat.send("CA-001")

    assert titles(areas) == ["General", "Admin", "Volver"]
    assert general.rule_id == "AD-046"
    assert "Mensajes de General: " in general.text
    assert none.rule_id == "AD-042"


def _empty_module(name: str) -> ModuleFactory:
    """A module that only brings a catalog, so that "Por área" has one more area."""

    async def handle(_ctx: object, _msg: object) -> None:
        raise AssertionError("not called")

    catalog = Catalog(prefix=f"{name.upper()}-", entries={}, title=name)
    module = Module(name, "admin", name, (), f"x{name}_", handle, catalog)
    return lambda _erp, _roles, _deps: module


async def test_more_areas_than_a_list_holds_come_in_pages(db_pool: Pool, tmp_path: Path) -> None:
    """R-A10: WhatsApp takes 10 rows, so eleven catalogs come as eight, "Más" and "Volver"."""
    names = [name for name in AVAILABLE if name != "admin"][:9]
    available = {"admin": AVAILABLE["admin"], **{name: _empty_module(name) for name in names}}
    chat = await _start(db_pool, tmp_path, "whatsapp", ", ".join(available), available)
    await chat.send("/admin")
    [home] = await chat.send(button_id="ad_m_home")

    [first] = await chat.press(home, "Por área")
    [second] = await chat.press(first, "Más")

    assert titles(first) == ["General", "Admin", *names[:6], "Más", "Volver"]
    assert titles(second) == [*names[6:], "Volver"]
    assert await _send_on_whatsapp(db_pool, tmp_path, chat.fake.sent) == len(chat.fake.sent)


async def test_the_longest_changed_text_can_still_be_shown(db_pool: Pool, tmp_path: Path) -> None:
    """R-A8: the card of a 600-character text and its preview are both sendable."""
    await _store(db_pool, "AD-039", "a" * 600)
    chat = await _start(db_pool, tmp_path, "whatsapp")
    await chat.send("/admin")
    await chat.send(button_id="ad_m_home")

    preview, card = await chat.send("AD-039")

    assert len(preview.text) <= 4096
    assert len(card.text) <= 1024


async def _step(pool: Pool) -> str:
    async with pool.connection() as conn:
        cur = await conn.execute("SELECT step FROM k_focus")
        [row] = await cur.fetchall()
        return str(row[0])


async def test_only_the_screens_that_ask_for_typing_take_command_words(chat: Chat, db_pool: Pool) -> None:
    """R-A23: the search and the new text are free-text steps; a card and "Listo" are not."""
    await chat.mensajes()
    at_home = await _step(db_pool)
    _, card = await chat.send("AD-039")
    at_card = await _step(db_pool)
    await chat.press(card, "Cambiar")
    at_edit = await _step(db_pool)
    [preview] = await chat.send("Otra frase.")
    await chat.press(preview, "Guardar")
    at_done = await _step(db_pool)
    [searched] = await chat.send("enlace")

    assert {at_home, at_edit} <= TEXT_STEPS
    assert not {at_card, at_done} & TEXT_STEPS
    assert searched.rule_id == "AD-040"


async def test_the_admin_word_opens_the_menu_from_a_card_only(chat: Chat) -> None:
    """R-A23: at the search "admin" is a word; on a card, which asks for nothing, it is the command."""
    await chat.mensajes()
    [searched] = await chat.send("admin")
    await chat.send("AD-039")

    [menu] = await chat.send("admin")

    assert searched.rule_id in {"AD-040", "AD-042"}
    assert menu.rule_id == "AD-001"


async def test_a_button_for_a_text_that_no_longer_exists_shows_the_home(chat: Chat) -> None:
    """R-A9: an old button never fails."""
    await chat.mensajes()

    [reply] = await chat.send(button_id="ad_m_card_ZZ-999")

    assert reply.rule_id == "AD-039"


async def _stored(pool: Pool) -> dict[str, str]:
    async with pool.connection() as conn:
        return {row.text_id: row.body for row in await stored_texts(conn)}


async def _audits(pool: Pool) -> list[tuple[str, str, dict[str, str]]]:
    async with pool.connection() as conn:
        cur = await conn.execute("SELECT action, subject, detail FROM k_audit ORDER BY id")
        return [(row[0], row[1], row[2]) for row in await cur.fetchall()]


async def _ask_to_change(chat: Chat, text_id: str) -> OutboundMessage:
    """Open ``text_id`` from Mensajes and press "Cambiar"."""
    await chat.mensajes()
    _, card = await chat.send(text_id)
    [asked] = await chat.press(card, "Cambiar")
    return asked


async def test_a_change_is_previewed_saved_and_used_at_once(chat: Chat, db_pool: Pool) -> None:
    """R-A12, R-A13, R-A3: nothing is stored before "Guardar"; then the new text is sent."""
    asked = await _ask_to_change(chat, "AD-039")

    [preview] = await chat.send("Pendientes: escribe una palabra.")
    before_saving = await _stored(db_pool)
    [saved] = await chat.press(preview, "Guardar")
    home = await chat.mensajes()

    assert asked.rule_id == "AD-049"
    assert preview.rule_id == "AD-050"
    assert titles(preview) == ["Guardar", "Cambiar", "Cancelar"]
    assert before_saving == {}
    assert saved.rule_id == "AD-051"
    assert "Pendientes: escribe una palabra." in home.text
    [(action, subject, detail)] = await _audits(db_pool)
    assert (action, subject, detail["after"]) == (
        "text_changed",
        "AD-039",
        "Pendientes: escribe una palabra.",
    )
    assert detail["before"].startswith("Escribe una palabra del mensaje")


async def test_original_asks_first_and_removes_the_row(chat: Chat, db_pool: Pool) -> None:
    """R-A4, R-A12: "Original" shows the default and "Sí, volver" restores it."""
    await _ask_to_change(chat, "AD-039")
    [preview] = await chat.send("Otra frase.")
    await chat.press(preview, "Guardar")
    await chat.mensajes()
    _, card = await chat.send("AD-039")

    [ask] = await chat.press(card, "Original")
    [done] = await chat.press(ask, "Sí, volver")

    assert ask.rule_id == "AD-052"
    assert titles(ask) == ["Sí, volver", "Cancelar"]
    assert done.rule_id == "AD-053"
    assert await _stored(db_pool) == {}
    assert [action for action, _, _ in await _audits(db_pool)] == ["text_changed", "text_restored"]


async def test_saving_the_default_leaves_no_row(chat: Chat, db_pool: Pool) -> None:
    """R-A4: only changes are stored."""
    await _ask_to_change(chat, "AD-045")

    [preview] = await chat.send("¿De qué área?")
    await chat.press(preview, "Guardar")

    assert await _stored(db_pool) == {}


@pytest.mark.parametrize(
    ("text_id", "typed", "refusal"),
    [
        ("AD-012", "Hola {nombre} {link}", "AD-054"),
        ("AD-039", "Hola {name}", "AD-055"),
        ("AD-012", "Hola {name}", "AD-056"),
        ("AD-012", "Hola {name {link}", "AD-057"),
        ("AD-039", "a" * 601, "AD-058"),
        ("AD-105", "dos\nlíneas", "AD-059"),
        ("AD-017", "{name} y {name}", "AD-061"),
        ("AD-111", "volver", "AD-062"),
        ("AD-110", "salir", "AD-062"),
        ("AD-504", "dos\nlíneas", "AD-063"),
        ("AD-039", "   ", "AD-049"),
    ],
)
async def test_a_refused_text_says_why_and_takes_the_next(
    chat: Chat, db_pool: Pool, text_id: str, typed: str, refusal: str
) -> None:
    """R-A5, R-A6: a refusal stores nothing and the person stays on the same step."""
    await _ask_to_change(chat, text_id)

    [refused] = await chat.send(typed)
    [cancelled] = (await chat.press(refused, "Cancelar"))[-1:]

    assert refused.rule_id == refusal
    assert cancelled.rule_id == "AD-047"
    assert await _stored(db_pool) == {}


async def test_the_answer_after_a_refusal_is_taken(chat: Chat) -> None:
    """R-A6: the step stays open."""
    await _ask_to_change(chat, "AD-017")
    await chat.send("sin nombre")

    [preview] = await chat.send("Ya entró {name}.")

    assert preview.rule_id == "AD-050"
    assert "Ya entró Ana." in preview.text


async def test_an_old_guardar_stores_nothing(chat: Chat, db_pool: Pool) -> None:
    """R-A12: a "Guardar" for a change that no longer waits only shows the card."""
    await _ask_to_change(chat, "AD-039")
    [preview] = await chat.send("Otra frase.")
    await chat.mensajes()

    replies = await chat.press(preview, "Guardar")

    assert replies[-1].rule_id == "AD-047"
    assert await _stored(db_pool) == {}


async def test_a_label_another_button_took_cannot_be_restored(db_pool: Pool, tmp_path: Path) -> None:
    """R-A6: going back to the original would give two equal buttons, so the change stays."""
    await _store(db_pool, "AD-110", "Editar")
    await _store(db_pool, "AD-111", "Cambiar texto")
    chat = await _start(db_pool, tmp_path, "whatsapp")
    await _store(db_pool, "AD-110", "Original")  # another admin's save this process has not read
    await chat.send("/admin")
    await chat.send(button_id="ad_m_home")
    _, card = await chat.send("AD-111")
    [ask] = await chat.press(card, "Cambiar texto")

    [refused] = await chat.press(ask, "Sí, volver")

    assert refused.rule_id == "AD-062"
    assert (await _stored(db_pool))["AD-111"] == "Cambiar texto"


async def test_stored_labels_are_what_the_admin_list_says(db_pool: Pool, tmp_path: Path) -> None:
    """R-A3: a changed button or row is used like a changed message."""
    await _store(db_pool, "AD-115", "Equipo")
    await _store(db_pool, "AD-117", "Cerrar")
    chat = await _start(db_pool, tmp_path, "telegram")

    [menu] = await chat.send("/admin")

    assert {"Equipo", "Cerrar"} <= set(titles(menu))
    assert "Personas" not in titles(menu)


@pytest.mark.parametrize(("text_id", "refreshed"), [("AD-504", [["*"]]), ("AD-039", [])])
async def test_only_a_changed_menu_description_republishes_the_menus(
    chat: Chat, text_id: str, refreshed: list[list[str]]
) -> None:
    """R-A3: the Menú is not a message, so it is published again when its words change."""
    asked: list[list[str]] = []

    async def refresher(profile_ids: Iterable[str]) -> None:
        asked.append(list(profile_ids))

    chat.front_door.services.menu_slot.refresher = refresher
    await _ask_to_change(chat, text_id)
    [preview] = await chat.send("Otra frase")

    await chat.press(preview, "Guardar")

    assert asked == refreshed


async def _send_on_whatsapp(pool: Pool, data_dir: Path, messages: list[OutboundMessage]) -> int:
    """Build and post each message with the real WhatsApp transport, which refuses what Meta would."""
    posted: list[httpx.Request] = []

    def accept(request: httpx.Request) -> httpx.Response:
        posted.append(request)
        return httpx.Response(200, json={"messages": [{"id": f"wamid.{len(posted)}"}]})

    async def no_alert() -> None:
        raise AssertionError("the token was not rejected")

    names = ("completion", "manual_required", "resume_notice", "pending_user_reminder", "batch_preview")
    channel = WhatsAppChannel(
        kind="whatsapp_cloud",
        phone_number_id="123456789",
        graph_api_version="v23.0",
        templates=ChannelTemplates(admin_alert="a", **dict.fromkeys(names, "b")),
    )
    async with httpx.AsyncClient(transport=httpx.MockTransport(accept)) as http:
        client = WhatsAppClient(http, phone_number_id="123456789", graph_api_version="v23.0", token=BEARER)
        transport = make_transport(
            client,
            pool,
            address_of=address_book(pool, {OWNER: "51900000000"}, lambda _: False),
            data_dir=data_dir,
            paid=PaidTemplates(channel, lambda: True),
            on_token_rejected=no_alert,
        )
        for number, message in enumerate(messages, start=1):
            payload = message.model_dump(mode="json")
            await transport(OutboxRow(number, "whatsapp", OWNER, payload, None, 0, "pending"))
    return len(posted)


@pytest.mark.parametrize("channel", ["telegram", "whatsapp"])
async def test_the_whole_flow_can_be_sent_on_both_channels(
    db_pool: Pool, tmp_path: Path, channel: Channel
) -> None:
    """R-A15, R-K16: find, change, save and restore, every screen within the channel's limits."""
    chat = await _start(db_pool, tmp_path, channel)
    home = await chat.mensajes()
    [areas] = await chat.press(home, "Por área")
    await chat.press(areas, "Admin")
    [found] = await chat.send("enlace")
    assert found.rule_id == "AD-040"
    _, card = await chat.send("AD-012")
    [asked] = await chat.press(card, "Cambiar")
    [preview] = await chat.send("Pásale a {name} este enlace: {link}")
    [saved] = await chat.press(preview, "Guardar")
    _, changed_card = await chat.send("AD-012")
    [ask] = await chat.press(changed_card, "Original")
    [done] = await chat.press(ask, "Sí, volver")
    # A button is changed and restored the same way, and the new word is on the next screen.
    _, label = await chat.send("AD-117")
    await chat.press(label, "Cambiar")
    [label_preview] = await chat.send("Cerrar")
    await chat.press(label_preview, "Guardar")
    [menu] = await chat.send("/admin")
    assert "Cerrar" in titles(menu)
    await chat.press(menu, "Mensajes")
    _, label = await chat.send("AD-117")
    [ask_label] = await chat.press(label, "Original")
    await chat.press(ask_label, "Sí, volver")
    [menu_again] = await chat.send("/admin")
    assert "Salir" in titles(menu_again)

    assert [asked.rule_id, saved.rule_id, done.rule_id] == ["AD-048", "AD-051", "AD-053"]
    sent = chat.fake.sent
    assert all(len(b.title) <= 20 and len(b.id.encode()) <= 64 for m in sent for b in m.buttons)
    assert all(len(m.buttons) <= 10 and len(m.text) <= (1024 if m.buttons else 4096) for m in sent)
    if channel == "whatsapp":
        assert await _send_on_whatsapp(db_pool, tmp_path, sent) == len(sent)


@pytest.mark.parametrize("covering", [False, True])
async def test_only_the_admin_area_reaches_mensajes(db_pool: Pool, tmp_path: Path, covering: bool) -> None:
    """R-A1: without ``admin``, a command or an old button gets K-002, also while covering the admin."""
    chat = await _start(db_pool, tmp_path, "telegram")
    now = datetime.now(UTC)
    if covering:
        cover = Cover(OTHER, OWNER, frozenset({"gastos", "ventas"}), now + timedelta(days=1))
        async with db_pool.connection() as conn:
            await add_cover(conn, cover, OWNER, now)
    chat.person = OTHER

    replies = [
        *await chat.send("/admin"),
        *await chat.send(button_id="ad_m_home"),
        *await chat.send(button_id="ad_m_save_AD-039"),
    ]

    assert [reply.rule_id for reply in replies] == ["K-002", "K-002", "K-002"]
    assert await _stored(db_pool) == {}
    assert await _audits(db_pool) == []


@pytest.mark.parametrize("channel", ["telegram", "whatsapp"])
async def test_a_catalog_label_is_found_changed_and_restored(
    db_pool: Pool, tmp_path: Path, channel: Channel
) -> None:
    """R-A9, R-A3, R-A15: a catalog row is found by its word, and the catalog says the change at once."""
    chat = await _start(db_pool, tmp_path, channel, enabled="admin, catalog")
    await chat.mensajes()
    [found] = await chat.send("Proveedores")
    while "CA-301 Proveedores" not in titles(found):
        [found] = await chat.press(found, "Más")
    _, card = await chat.press(found, "CA-301 Proveedores")
    [asked] = await chat.press(card, "Cambiar")
    [preview] = await chat.send("Mis proveedores")
    [saved] = await chat.press(preview, "Guardar")
    [home] = await chat.send(button_id="cat_open")
    assert "Mis proveedores" in titles(home)

    await chat.mensajes()
    _, changed_card = await chat.send("CA-301")
    [ask] = await chat.press(changed_card, "Original")
    [done] = await chat.press(ask, "Sí, volver")
    [home_again] = await chat.send(button_id="cat_open")

    assert "Proveedores" in titles(home_again)
    assert [asked.rule_id, saved.rule_id, done.rule_id] == ["AD-049", "AD-051", "AD-053"]
    if channel == "whatsapp":
        assert await _send_on_whatsapp(db_pool, tmp_path, chat.fake.sent) == len(chat.fake.sent)


async def test_an_old_guardar_shows_the_card_and_the_newer_one_still_saves(db_pool: Pool, chat: Chat) -> None:
    """R-A5: "Guardar" stores only the wording it was shown with; an unmarked one is old too."""
    await _ask_to_change(chat, "AD-039")
    [first] = await chat.send("Hola A")
    [second] = await chat.send("Hola B")

    for old in (next(b.id for b in first.buttons if b.title == "Guardar"), "ad_m_save_AD-039"):
        await chat.send(button_id=old)
        assert await _stored(db_pool) == {}

    await chat.press(second, "Guardar")

    assert await _stored(db_pool) == {"AD-039": "Hola B"}
