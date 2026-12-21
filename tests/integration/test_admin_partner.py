"""Admin → Permisos: giving and taking the colaborador area and its company (R-PD1)."""

from __future__ import annotations

from collections.abc import AsyncIterator
from datetime import UTC, datetime
from pathlib import Path

import pytest
import pytest_asyncio
from code_key import CODE_KEY

from integration.admin_chat import OWNER, Chat, Pool, titles
from integration.settings_shop import EXAMPLE_CONFIG
from invoicebot.channels.base import OutboundMessage
from invoicebot.config.loader import load_config
from invoicebot.kernel import store as kernel_store
from invoicebot.kernel.people import DbPerson
from invoicebot.kernel.registry import COVER_AREAS, INVITE_AREAS
from invoicebot.kernel.wiring import erp_wiring
from invoicebot.modules import AVAILABLE
from invoicebot.modules.admin import texts_es
from invoicebot.modules.admin.handler import PARTNER_COMPANY_PREFIX, PICK_PREFIX, tag_of

pytestmark = [pytest.mark.asyncio(loop_scope="session"), pytest.mark.usefixtures("empty_settings")]

_SINCE = datetime(2026, 1, 1, tzinfo=UTC)
_YAML = "enabled: [admin]\n"
_QUOTE_NUMBER = "COT-PD-884"


async def _wipe(pool: Pool) -> None:
    async with pool.connection() as conn:
        await conn.execute("DELETE FROM sales_quotes WHERE number LIKE 'COT-PD-%'")
        for table in ("outbox", "k_grants", "k_audit", "k_focus", "k_invites", "k_people"):
            await conn.execute(f"DELETE FROM {table}")  # noqa: S608 - fixed table names
        for table in ("partner_operations", "partner_emails", "partner_companies"):
            await conn.execute(f"DELETE FROM {table}")  # noqa: S608 - fixed table names


@pytest_asyncio.fixture(loop_scope="session")
async def chat(db_pool: Pool, tmp_path: Path) -> AsyncIterator[Chat]:
    """The owner's chat with the admin, with ``asistente`` as a config admin too."""
    await _wipe(db_pool)
    cfg = load_config(EXAMPLE_CONFIG)
    profiles = {
        **cfg.profiles,
        "asistente": cfg.profiles["asistente"].model_copy(update={"admin": True}),
    }
    cfg = cfg.model_copy(update={"profiles": profiles})
    (tmp_path / "erp.yaml").write_text(_YAML, encoding="utf-8")
    erp = await erp_wiring(db_pool, tmp_path, cfg, AVAILABLE, code_key=CODE_KEY)
    assert erp is not None
    yield Chat(db_pool, erp.front_door, "telegram")
    await _wipe(db_pool)
    async with db_pool.connection() as conn:
        await conn.execute("DELETE FROM channel_windows WHERE recipient = %s", (OWNER,))


async def _add(chat: Chat, name: str, telegram_user_id: int) -> DbPerson:
    async with chat.pool.connection() as conn:
        person = await kernel_store.add_db_person(conn, name, telegram_user_id=telegram_user_id, now=_SINCE)
    chat.front_door.services.db_senders.add(person)
    return person


async def _company(chat: Chat, name: str, *, active: bool = True) -> int:
    async with chat.pool.connection() as conn:
        cur = await conn.execute(
            "INSERT INTO partner_companies (name, active) VALUES (%s, %s) RETURNING id", (name, active)
        )
        row = await cur.fetchone()
    assert row is not None
    return int(row[0])


async def _card(chat: Chat, name: str) -> OutboundMessage:
    """Open Permisos, Ver permisos and the card of ``name``; return AD-004."""
    [menu] = await chat.send("/admin")
    [permissions] = await chat.press(menu, "Permisos")
    [who] = await chat.press(permissions, "Ver permisos")
    [card] = await chat.press(who, name)
    assert card.rule_id == "AD-004"
    return card


async def _force_area(chat: Chat, card: OutboundMessage, title: str) -> list[OutboundMessage]:
    """Press the area row ``title``, turning to the next page of the card when it is there."""
    current = card
    while title not in titles(current) and "Más" in titles(current):
        [current] = await chat.press(current, "Más")
    assert title in titles(current)
    return await chat.press(current, title)


async def _grants(chat: Chat, profile_id: str) -> list[str]:
    async with chat.pool.connection() as conn:
        cur = await conn.execute(
            "SELECT area FROM k_grants WHERE profile_id = %s ORDER BY area", (profile_id,)
        )
        return [str(row[0]) for row in await cur.fetchall()]


async def _company_of(chat: Chat, profile_id: str) -> int | None:
    async with chat.pool.connection() as conn:
        cur = await conn.execute(
            "SELECT partner_company_id FROM k_people WHERE profile_id = %s", (profile_id,)
        )
        row = await cur.fetchone()
    return None if row is None or row[0] is None else int(row[0])


async def _audits(chat: Chat, profile_id: str) -> list[tuple[str, dict[str, object]]]:
    async with chat.pool.connection() as conn:
        cur = await conn.execute(
            "SELECT action, detail FROM k_audit "
            "WHERE subject = %s AND action IN ('grant', 'revoke') ORDER BY id",
            (profile_id,),
        )
        return [(str(row[0]), dict(row[1])) for row in await cur.fetchall()]


async def _give_colaborador(chat: Chat, name: str, company: str) -> tuple[OutboundMessage, OutboundMessage]:
    """Give ``name`` colaborador with ``company``; return the question and AD-005."""
    card = await _card(chat, name)
    [question] = await _force_area(chat, card, "Dar Colaborador")
    [done] = await chat.press(question, company)
    assert done.rule_id == "AD-005"
    return question, done


async def test_giving_colaborador_to_the_owner_or_a_config_admin_is_refused(chat: Chat) -> None:
    """R-PD1: the owner and a config admin cannot be collaborators, so giving it is refused."""
    for name, profile_id in (("Yo", OWNER), ("Asistente", "asistente")):
        card = await _card(chat, name)
        [refused] = await _force_area(chat, card, "Dar Colaborador")

        assert refused.rule_id == texts_es.PARTNER_OWNER_REFUSED
        assert "El dueño y los administradores no son colaboradores." in refused.text
        assert await _grants(chat, profile_id) == []
        assert await _company_of(chat, profile_id) is None


async def test_giving_colaborador_to_a_person_with_another_area_is_refused(chat: Chat) -> None:
    """R-PD1: a person who holds another area cannot also become a collaborator."""
    ana = await _add(chat, "Ana Ejemplo", 900301)
    card = await _card(chat, "Ana Ejemplo")
    [given] = await _force_area(chat, card, "Dar Ventas")
    assert given.rule_id == "AD-005"

    [refused] = await _force_area(chat, given, "Dar Colaborador")

    assert refused.rule_id == texts_es.PARTNER_HAS_AREAS
    assert "Ana Ejemplo ya tiene otras áreas: un colaborador no puede tener otra." in refused.text
    assert await _grants(chat, ana.profile_id) == ["ventas"]
    assert await _company_of(chat, ana.profile_id) is None


async def test_giving_another_area_to_a_collaborator_is_refused(chat: Chat) -> None:
    """R-PD1: a collaborator cannot hold any other area either."""
    beto = await _add(chat, "Beto Ejemplo", 900302)
    await _company(chat, "Empresa Alfa")
    await _give_colaborador(chat, "Beto Ejemplo", "Empresa Alfa")
    card = await _card(chat, "Beto Ejemplo")

    [refused] = await _force_area(chat, card, "Dar Ventas")

    assert refused.rule_id == texts_es.PARTNER_ONLY_AREA
    assert "Beto Ejemplo es colaborador: no puede tener otra área." in refused.text
    assert await _grants(chat, beto.profile_id) == ["colaborador"]


async def test_giving_colaborador_asks_for_an_active_company_then_grants_it(chat: Chat) -> None:
    """R-PD1: giving colaborador asks which active company, then grants and audits it."""
    ana = await _add(chat, "Ana Ejemplo", 900303)
    alfa = await _company(chat, "Empresa Alfa")
    beta = await _company(chat, "Empresa Beta")
    await _company(chat, "Empresa Inactiva", active=False)
    card = await _card(chat, "Ana Ejemplo")

    [question] = await _force_area(chat, card, "Dar Colaborador")

    assert question.rule_id == texts_es.PARTNER_COMPANY
    assert "¿De qué empresa es colaborador Ana Ejemplo?" in question.text
    assert titles(question) == ["Empresa Alfa", "Empresa Beta", "Volver"]
    tag = tag_of(ana.profile_id)
    by_title = {button.title: button.id for button in question.buttons}
    assert by_title["Empresa Alfa"] == f"{PARTNER_COMPANY_PREFIX}{tag}_{alfa}"
    assert by_title["Empresa Beta"] == f"{PARTNER_COMPANY_PREFIX}{tag}_{beta}"
    assert by_title["Volver"] == f"{PICK_PREFIX}{tag}"
    assert await _grants(chat, ana.profile_id) == []
    assert await _company_of(chat, ana.profile_id) is None

    [done] = await chat.press(question, "Empresa Alfa")

    assert done.rule_id == "AD-005"
    assert "Ana Ejemplo" in done.text
    assert "Colaborador" in done.text
    assert await _grants(chat, ana.profile_id) == ["colaborador"]
    assert await _company_of(chat, ana.profile_id) == alfa
    assert await _audits(chat, ana.profile_id) == [
        ("grant", {"area": "colaborador", "company": alfa, "via": "telegram"})
    ]


async def test_giving_colaborador_with_no_active_company_offers_the_card_back(chat: Chat) -> None:
    """R-PD1: with no active company, the question says so and "Volver" opens the card."""
    ana = await _add(chat, "Ana Ejemplo", 900304)
    await _company(chat, "Empresa Inactiva", active=False)
    card = await _card(chat, "Ana Ejemplo")

    [refused] = await _force_area(chat, card, "Dar Colaborador")

    assert refused.rule_id == texts_es.PARTNER_NO_COMPANIES
    assert "Aún no hay empresas colaboradoras." in refused.text
    assert titles(refused) == ["Volver"]
    assert refused.buttons[0].id == f"{PICK_PREFIX}{tag_of(ana.profile_id)}"
    assert await _grants(chat, ana.profile_id) == []
    assert await _company_of(chat, ana.profile_id) is None

    [back] = await chat.press(refused, "Volver")
    assert back.rule_id == "AD-004"


async def test_taking_colaborador_clears_the_company_and_keeps_the_quotations(chat: Chat) -> None:
    """R-PD1, R-PD12: Quitar colaborador clears the company, audits and leaves drafts untouched."""
    ana = await _add(chat, "Ana Ejemplo", 900305)
    company = await _company(chat, "Empresa Alfa")
    async with chat.pool.connection() as conn:
        cur = await conn.execute(
            "INSERT INTO partner_operations (company_id, customer_id) VALUES (%s, 501) RETURNING id",
            (company,),
        )
        operation_row = await cur.fetchone()
        assert operation_row is not None
        operation = int(operation_row[0])
        cur = await conn.execute(
            "INSERT INTO sales_quotes (number, customer_id, currency, created_by, operation_id) "
            "VALUES (%s, 501, 'USD', %s, %s) RETURNING id",
            (_QUOTE_NUMBER, ana.profile_id, operation),
        )
        quote_row = await cur.fetchone()
        assert quote_row is not None
        quote = int(quote_row[0])
        await kernel_store.grant(conn, ana.profile_id, "colaborador", OWNER, _SINCE)
        await conn.execute(
            "UPDATE k_people SET partner_company_id = %s WHERE profile_id = %s",
            (company, ana.profile_id),
        )
    card = await _card(chat, "Ana Ejemplo")

    [taken] = await _force_area(chat, card, "Quitar Colaborador")

    assert taken.rule_id == "AD-006"
    assert "Ana Ejemplo" in taken.text
    assert "Colaborador" in taken.text
    assert await _grants(chat, ana.profile_id) == []
    assert await _company_of(chat, ana.profile_id) is None
    assert await _audits(chat, ana.profile_id) == [("revoke", {"before": "colaborador", "via": "telegram"})]
    async with chat.pool.connection() as conn:
        cur = await conn.execute("SELECT state, operation_id FROM sales_quotes WHERE id = %s", (quote,))
        assert await cur.fetchone() == ("draft", operation)


async def test_colaborador_is_never_offered_by_invite_or_cover(chat: Chat) -> None:
    """R-PD1: colaborador is not in the invite choices and is not a cover area."""
    assert "colaborador" not in INVITE_AREAS
    assert "colaborador" not in COVER_AREAS
    [menu] = await chat.send("/admin")
    [people] = await chat.press(menu, "Personas")
    [asked] = await chat.press(people, "Invitar")
    assert asked.rule_id == "AD-008"
    [choices] = await chat.send("Eva Ejemplo")
    assert choices.rule_id == "AD-009"
    assert "Colaborador" not in titles(choices)


async def test_only_the_owner_or_a_config_admin_gives_colaborador(chat: Chat) -> None:
    """R-PD1: a database admin who is not a config admin cannot give colaborador; a config admin can."""
    admin = await _add(chat, "Admin Base", 900306)
    ana = await _add(chat, "Ana Ejemplo", 900307)
    async with chat.pool.connection() as conn:
        await kernel_store.grant(conn, admin.profile_id, "admin", OWNER, _SINCE)
    other = Chat(chat.pool, chat.front_door, "telegram", person=admin.profile_id)
    card = await _card(other, "Ana Ejemplo")

    [refused] = await _force_area(other, card, "Dar Colaborador")

    assert refused.rule_id == texts_es.PARTNER_ADMIN_ONLY
    assert await _grants(chat, ana.profile_id) == []
    await _company(chat, "Empresa Alfa")
    config_admin = Chat(chat.pool, chat.front_door, "telegram", person="asistente", role="admin")
    card = await _card(config_admin, "Ana Ejemplo")
    [question] = await _force_area(config_admin, card, "Dar Colaborador")
    assert question.rule_id == texts_es.PARTNER_COMPANY
