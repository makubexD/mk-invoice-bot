"""A supplier's contacts and branches, on both channels, against real Postgres (R-C9)."""

from __future__ import annotations

from datetime import UTC, date, datetime
from decimal import Decimal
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
    Replies,
    clean_catalog_chat,
)
from integration.catalog_db import COMPANY_RUC, SEEDED_GROUPS
from invoicebot.kernel.setting_store import StoredSetting, save_setting
from invoicebot.kernel.wiring import ModuleDeps
from invoicebot.modules import AVAILABLE
from invoicebot.modules.catalog import api, parties
from invoicebot.sunat.fake import FakeSunat
from invoicebot.sunat.port import Taxpayer

pytestmark = pytest.mark.asyncio(loop_scope="session")

type Pool = AsyncConnectionPool[AsyncConnection[Any]]

FACTORIES = {**AVAILABLE, "catalog": api.build}
NOW = datetime(2026, 12, 1, 15, 0, tzinfo=UTC)


class _NoSunat(FakeSunat):
    """A port that fails the test when the picker calls it: the anexos come from the setting (R-C9)."""

    async def lookup_ruc(self, ruc: str, conn: object | None = None) -> Taxpayer:  # port signature
        raise AssertionError(f"the anexo picker called SUNAT for {ruc}")

    async def exchange_rate(self, day: date) -> Decimal:
        raise AssertionError(f"the anexo picker asked a rate for {day}")


def _chat(
    db_pool: Pool, tmp_path: Path, channel: Channel, anexos: tuple[tuple[str, str], ...] | None = None
) -> CatalogChat:
    deps = ModuleDeps(sunat=_NoSunat({}, {}), company_ruc=COMPANY_RUC)
    chat = CatalogChat(db_pool, tmp_path, channel, factories=FACTORIES, deps=deps, sender=OWNER)
    if anexos is not None:
        chat.company_anexos = anexos
    return chat


@pytest.fixture
def chat(db_pool: Pool, tmp_path: Path, channel: Channel) -> CatalogChat:
    return _chat(db_pool, tmp_path, channel)


async def _supplier(pool: Pool) -> int:
    async with pool.connection() as conn:
        group = next(g for g in await parties.groups(conn) if g.name == SEEDED_GROUPS[1])
        category = await parties.add_category(conn, group.id, "Bebidas", actor=OWNER, now=NOW)
        new = parties.NewSupplier(
            ruc="20000000010",
            short_name="Bebidas Ejemplo",
            legal_name="BEBIDAS EJEMPLO S.A.C.",
            estado="ACTIVO",
            condicion="HABIDO",
            address=None,
            verification="verified",
            checked_at=NOW,
            category_ids=[category.id],
        )
        return (await parties.add_supplier(conn, new, actor=OWNER, now=NOW)).id


async def _contacts(pool: Pool, party_id: int) -> list[tuple[str, str | None, str | None, str | None]]:
    async with pool.connection() as conn:
        found = await parties.contacts(conn, party_id)
    return [(c.name, c.role, c.email, c.phone) for c in found]


async def _branches(pool: Pool, party_id: int) -> list[parties.Branch]:
    async with pool.connection() as conn:
        return await parties.branches(conn, party_id)


async def _audit_rows(pool: Pool, action: str) -> int:
    async with pool.connection() as conn:
        cur = await conn.execute("SELECT count(*) FROM k_audit WHERE action = %s", (action,))
        row = await cur.fetchone()
        assert row is not None
        count: int = row[0]
        return count


def _rules(replies: Replies) -> list[str | None]:
    return [sent.rule_id for sent in replies]


def _base(button_id: str) -> str:
    """Return a choice button's id without its question token."""
    return button_id.rpartition("_")[0]


@pytest.mark.parametrize("channel", CHANNELS)
async def test_contact_with_email_and_phone_is_saved(chat: CatalogChat, db_pool: Pool) -> None:
    """R-C9: a contact is saved with the email and the phone sent one per line."""
    party_id = await _supplier(db_pool)
    [listed] = await chat.press(f"cat_contacts_{party_id}")
    await chat.press(f"cat_newcontact_{party_id}")
    await chat.send("Jorge")
    await chat.choose("cat_conrole_dispatch")

    refused = await chat.send("hola")
    saved = await chat.send("jorge@bebidas-ejemplo.example\n999 000 002")

    assert "Aún no hay contactos." in listed.text
    assert [b.title for b in listed.buttons] == ["Agregar contacto", "Volver"]
    assert _rules(refused) == ["CA-135"]
    assert _rules(saved) == ["CA-136", "CA-130"]
    assert "Contacto Jorge (despacho) guardado." in saved[0].text
    assert "Jorge (despacho) · jorge@bebidas-ejemplo.example · 999000002" in saved[1].text
    assert await _contacts(db_pool, party_id) == [
        ("Jorge", "Despacho", "jorge@bebidas-ejemplo.example", "999000002")
    ]
    assert await _audit_rows(db_pool, "contact_added") == 1


@pytest.mark.parametrize("channel", CHANNELS)
async def test_contact_with_typed_role_and_no_reach(chat: CatalogChat, db_pool: Pool) -> None:
    """R-C9: "Otro" takes a typed role, and "no" leaves the contact without email or phone."""
    party_id = await _supplier(db_pool)
    await chat.press(f"cat_newcontact_{party_id}")
    await chat.send("Eva")
    await chat.choose("cat_conrole_otro")
    await chat.send("Gerente")

    await chat.send("no")

    assert await _contacts(db_pool, party_id) == [("Eva", "Gerente", None, None)]


async def _to_services(chat: CatalogChat, party_id: int) -> Replies:
    await chat.press(f"cat_newbranch_{party_id}")
    await chat.send("Norte")
    return await chat.send("Av. Norte 1, Lima")


@pytest.mark.parametrize("channel", CHANNELS)
async def test_branch_takes_one_of_the_company_anexos(chat: CatalogChat, db_pool: Pool) -> None:
    """R-C9: the branch's anexo is picked from the setting's list, with no SUNAT call (CA-141)."""
    party_id = await _supplier(db_pool)
    [services] = await _to_services(chat, party_id)
    [marked] = await chat.choose("cat_brsvc_toggle1")

    [asked] = await chat.choose("cat_brsvc_done")
    saved = await chat.choose("cat_branexo_0002")
    [card] = await chat.press(f"cat_supplier_{party_id}")

    assert len(services.buttons) == 5
    assert services.buttons[-1].title == "Volver"
    assert marked.buttons[1].title == "✓ Paletizado"
    assert asked.rule_id == "CA-141"
    assert "0001 · AV. EJEMPLO 100, LIMA\n0002 · JR. EJEMPLO 200, CALLAO" in asked.text
    assert [_base(b.id) for b in asked.buttons[:3]] == [
        "cat_branexo_0001",
        "cat_branexo_0002",
        "cat_branexo_none",
    ]
    assert asked.buttons[-1].title == "Volver"
    assert _rules(saved) == ["CA-143", "CA-137"]
    assert "Norte (anexo 0002) · Paletizado" in saved[1].text
    [branch] = await _branches(db_pool, party_id)
    assert (branch.anexo_code, branch.address, branch.services) == (
        "0002",
        "Av. Norte 1, Lima",
        ("Paletizado",),
    )
    assert "Sedes: Norte (anexo 0002)" in card.text


@pytest.mark.parametrize("channel", CHANNELS)
async def test_branch_can_be_saved_without_an_anexo(chat: CatalogChat, db_pool: Pool) -> None:
    """R-C9: "Sin anexo aún" saves the branch without one, and no service is allowed."""
    party_id = await _supplier(db_pool)
    await _to_services(chat, party_id)
    await chat.choose("cat_brsvc_done")

    await chat.choose("cat_branexo_none")

    [branch] = await _branches(db_pool, party_id)
    assert (branch.anexo_code, branch.services) == (None, ())


@pytest.mark.parametrize("channel", CHANNELS)
async def test_branch_is_saved_without_asking_when_no_anexos_are_configured(
    db_pool: Pool, tmp_path: Path, channel: Channel
) -> None:
    """R-C9: with an empty company_anexos the branch is saved without a question."""
    chat = _chat(db_pool, tmp_path, channel, anexos=())
    party_id = await _supplier(db_pool)
    await _to_services(chat, party_id)

    saved = await chat.choose("cat_brsvc_done")

    assert _rules(saved) == ["CA-143", "CA-137"]
    [branch] = await _branches(db_pool, party_id)
    assert branch.anexo_code is None


@pytest.mark.parametrize("channel", CHANNELS)
async def test_typed_text_at_the_anexo_question_shows_it_again(chat: CatalogChat, db_pool: Pool) -> None:
    """R-C9: text at the anexo question asks it again and saves nothing."""
    party_id = await _supplier(db_pool)
    await _to_services(chat, party_id)
    await chat.choose("cat_brsvc_done")

    again = await chat.send("0001")

    assert _rules(again) == ["CA-141"]
    assert await _branches(db_pool, party_id) == []


async def _with_contact(pool: Pool) -> tuple[int, int]:
    party_id = await _supplier(pool)
    async with pool.connection() as conn:
        new = parties.NewContact("Jorge", "Despacho", "jorge@bebidas-ejemplo.example", "999000002")
        contact = await parties.add_contact(conn, party_id, new, actor=OWNER, now=NOW)
    return party_id, contact.id


@pytest.mark.parametrize("channel", CHANNELS)
async def test_contact_is_edited_in_place(chat: CatalogChat, db_pool: Pool) -> None:
    """R-C9: "Editar" asks the contact again and the last answer updates that row, adding none."""
    party_id, contact_id = await _with_contact(db_pool)
    [listed] = await chat.press(f"cat_contacts_{party_id}")
    [choose] = await chat.press(f"cat_conlist_{party_id}")
    [one] = await chat.press(f"cat_conone_{party_id}_{contact_id}")
    await chat.press(f"cat_conedit_{party_id}_{contact_id}")
    await chat.send("Jorge Ruiz")
    await chat.choose("cat_conrole_sales")

    saved = await chat.send("no")

    assert [b.title for b in listed.buttons] == ["Agregar contacto", "Editar o quitar", "Volver"]
    assert [b.title for b in choose.buttons] == ["Jorge (despacho)", "Volver"]
    assert "Jorge (despacho) · jorge@bebidas-ejemplo.example · 999000002" in one.text
    assert [b.title for b in one.buttons] == ["Editar", "Quitar", "Volver"]
    assert _rules(saved) == ["CA-121", "CA-130"]
    assert await _contacts(db_pool, party_id) == [("Jorge Ruiz", "Ventas", None, None)]
    assert await _audit_rows(db_pool, "contact_edited") == 1
    assert await _audit_rows(db_pool, "contact_added") == 1


@pytest.mark.parametrize("channel", CHANNELS)
async def test_contact_is_removed_only_after_the_confirmation(chat: CatalogChat, db_pool: Pool) -> None:
    """R-C9: "Quitar" asks first; "Cancelar" keeps the contact and the second "Quitar" removes it."""
    party_id, contact_id = await _with_contact(db_pool)
    [asked] = await chat.press(f"cat_condel_{party_id}_{contact_id}")
    [kept] = await chat.press(f"cat_contacts_{party_id}")
    still_there = await _contacts(db_pool, party_id)
    await chat.press(f"cat_condel_{party_id}_{contact_id}")

    removed = await chat.press(f"cat_conyes_{party_id}_{contact_id}")

    assert asked.rule_id == "CA-213"
    assert [b.title for b in asked.buttons] == ["Quitar", "Cancelar"]
    assert kept.rule_id == "CA-130"
    assert len(still_there) == 1
    assert _rules(removed) == ["CA-214", "CA-130"]
    assert "Aún no hay contactos." in removed[1].text
    assert await _contacts(db_pool, party_id) == []
    assert await _audit_rows(db_pool, "contact_removed") == 1


@pytest.mark.parametrize("channel", CHANNELS)
async def test_an_old_remove_confirmation_asks_again(chat: CatalogChat, db_pool: Pool) -> None:
    """R-C9: a "Quitar" kept from an earlier question removes nothing."""
    party_id, contact_id = await _with_contact(db_pool)
    await chat.press(f"cat_condel_{party_id}_{contact_id}")
    await chat.press(f"cat_newcontact_{party_id}")

    again = await chat.press(f"cat_conyes_{party_id}_{contact_id}")

    assert _rules(again) == ["CA-213"]
    assert len(await _contacts(db_pool, party_id)) == 1


@pytest.mark.parametrize("channel", CHANNELS)
async def test_a_contact_removed_meanwhile_shows_the_list(chat: CatalogChat, db_pool: Pool) -> None:
    """R-C9: a button, or the last answer of an edit, for a contact already removed is no error."""
    party_id, contact_id = await _with_contact(db_pool)
    await chat.press(f"cat_conedit_{party_id}_{contact_id}")
    await chat.send("Jorge Ruiz")
    await chat.choose("cat_conrole_sales")
    async with db_pool.connection() as conn:
        await parties.hide_contact(conn, party_id, contact_id, actor=OWNER, now=NOW)

    edited = await chat.send("no")
    pressed = await chat.press(f"cat_conone_{party_id}_{contact_id}")

    assert _rules(edited) == ["CA-225", "CA-130"]
    assert _rules(pressed) == ["CA-130"]
    assert await _contacts(db_pool, party_id) == []


async def _with_branch(pool: Pool, anexo: str | None = "0002") -> tuple[int, int]:
    party_id = await _supplier(pool)
    async with pool.connection() as conn:
        new = parties.NewBranch("Norte", "AV. EJEMPLO 1", ["Paletizado"], anexo)
        branch = await parties.add_branch(conn, party_id, new, actor=OWNER, now=NOW)
    return party_id, branch.id


async def _edit_to_services(chat: CatalogChat, party_id: int, branch_id: int) -> Replies:
    await chat.press(f"cat_bredit_{party_id}_{branch_id}")
    await chat.send("Sur")
    return await chat.send("no")


@pytest.mark.parametrize("channel", CHANNELS)
@pytest.mark.parametrize(
    ("stored", "pressed", "marked", "saved_code"),
    [
        ("0002", "cat_branexo_0002", "✓ 0002", "0002"),
        ("0002", "cat_branexo_0001", "✓ 0002", "0001"),
        ("0002", "cat_branexo_none", "✓ 0002", None),
        ("0009", "cat_branexo_keep", "Mantener 0009", "0009"),
    ],
    ids=["keep listed", "change", "remove", "keep unlisted"],
)
async def test_an_edit_marks_the_stored_anexo(
    chat: CatalogChat, db_pool: Pool, stored: str, pressed: str, marked: str, saved_code: str | None
) -> None:
    """R-C9: the stored anexo is marked, or "Mantener" is offered when the list lacks it."""
    party_id, branch_id = await _with_branch(db_pool, stored)
    await _edit_to_services(chat, party_id, branch_id)
    [asked] = await chat.choose("cat_brsvc_done")

    await chat.choose(pressed)

    assert any(b.title.startswith(marked) for b in asked.buttons)
    [branch] = await _branches(db_pool, party_id)
    assert (branch.name, branch.anexo_code) == ("Sur", saved_code)


@pytest.mark.parametrize("channel", CHANNELS)
async def test_an_edit_keeps_its_code_when_no_anexos_are_configured(
    db_pool: Pool, tmp_path: Path, channel: Channel
) -> None:
    """R-C9: with an empty company_anexos an edit is saved without asking and keeps its code."""
    chat = _chat(db_pool, tmp_path, channel, anexos=())
    party_id, branch_id = await _with_branch(db_pool, "0009")
    await _edit_to_services(chat, party_id, branch_id)

    saved = await chat.choose("cat_brsvc_done")

    assert _rules(saved) == ["CA-121", "CA-137"]
    [branch] = await _branches(db_pool, party_id)
    assert (branch.name, branch.anexo_code) == ("Sur", "0009")


@pytest.mark.parametrize("channel", CHANNELS)
async def test_an_anexo_button_of_another_question_asks_again(chat: CatalogChat, db_pool: Pool) -> None:
    """R-C9: a button kept from another branch's question shows the question and saves nothing."""
    party_id = await _supplier(db_pool)
    await _to_services(chat, party_id)
    [old] = await chat.choose("cat_brsvc_done")
    old_button = next(b.id for b in old.buttons if _base(b.id) == "cat_branexo_0001")
    await _to_services(chat, party_id)
    await chat.choose("cat_brsvc_done")

    again = await chat.press(old_button)

    assert _rules(again) == ["CA-141"]
    assert await _branches(db_pool, party_id) == []


@pytest.mark.parametrize("channel", CHANNELS)
async def test_branch_is_edited_in_place_and_may_lose_its_anexo(chat: CatalogChat, db_pool: Pool) -> None:
    """R-C9: "Editar" starts with the services marked, updates the row and may leave it without anexo."""
    party_id, branch_id = await _with_branch(db_pool)
    [listed] = await chat.press(f"cat_branches_{party_id}")
    [choose] = await chat.press(f"cat_brlist_{party_id}")
    [one] = await chat.press(f"cat_brone_{party_id}_{branch_id}")
    [services] = await _edit_to_services(chat, party_id, branch_id)
    await chat.choose("cat_brsvc_done")

    saved = await chat.choose("cat_branexo_none")

    assert [b.title for b in listed.buttons] == ["Agregar sede", "Editar o quitar", "Volver"]
    assert choose.rule_id == "CA-215"
    assert [b.title for b in one.buttons] == ["Editar", "Quitar", "Volver"]
    assert [b.title for b in services.buttons if "Paletizado" in b.title] != ["Paletizado"]
    assert _rules(saved) == ["CA-121", "CA-137"]
    [branch] = await _branches(db_pool, party_id)
    assert (branch.id, branch.name, branch.address) == (branch_id, "Sur", None)
    assert (branch.services, branch.anexo_code) == (("Paletizado",), None)
    assert await _audit_rows(db_pool, "branch_edited") == 1


@pytest.mark.parametrize("channel", CHANNELS)
async def test_branch_is_removed_only_after_the_confirmation(chat: CatalogChat, db_pool: Pool) -> None:
    """R-C9: "Quitar" asks first; "Cancelar" keeps the branch and the second "Quitar" removes it."""
    party_id, branch_id = await _with_branch(db_pool)
    [asked] = await chat.press(f"cat_brdel_{party_id}_{branch_id}")
    await chat.press(f"cat_branches_{party_id}")
    still_there = await _branches(db_pool, party_id)
    await chat.press(f"cat_brdel_{party_id}_{branch_id}")

    removed = await chat.press(f"cat_bryes_{party_id}_{branch_id}")

    assert asked.rule_id == "CA-216"
    assert [b.title for b in asked.buttons] == ["Quitar", "Cancelar"]
    assert len(still_there) == 1
    assert _rules(removed) == ["CA-217", "CA-137"]
    assert await _branches(db_pool, party_id) == []
    assert await _audit_rows(db_pool, "branch_removed") == 1


@pytest.mark.parametrize("channel", CHANNELS)
async def test_an_old_branch_confirmation_asks_again(chat: CatalogChat, db_pool: Pool) -> None:
    """R-C9: a "Quitar" kept from an earlier question removes nothing."""
    party_id, branch_id = await _with_branch(db_pool)
    await chat.press(f"cat_brdel_{party_id}_{branch_id}")
    await chat.press(f"cat_newbranch_{party_id}")

    again = await chat.press(f"cat_bryes_{party_id}_{branch_id}")

    assert _rules(again) == ["CA-216"]
    assert len(await _branches(db_pool, party_id)) == 1


@pytest.mark.parametrize("channel", CHANNELS)
async def test_a_branch_removed_meanwhile_shows_the_list(chat: CatalogChat, db_pool: Pool) -> None:
    """R-C9: a button, or the last answer of an edit, for a branch already removed is no error."""
    party_id, branch_id = await _with_branch(db_pool)
    await _edit_to_services(chat, party_id, branch_id)
    await chat.choose("cat_brsvc_done")
    async with db_pool.connection() as conn:
        await parties.hide_branch(conn, party_id, branch_id, actor=OWNER, now=NOW)

    edited = await chat.choose("cat_branexo_none")
    pressed = await chat.press(f"cat_brone_{party_id}_{branch_id}")

    assert _rules(edited) == ["CA-225", "CA-137"]
    assert _rules(pressed) == ["CA-137"]
    assert await _branches(db_pool, party_id) == []


async def _second_contact_at_role(chat: CatalogChat, party_id: int) -> str:
    """Leave contact "Ana"'s role question behind, ask contact "Beto"'s, and return the old "Ventas" id."""
    await chat.press(f"cat_newcontact_{party_id}")
    [first_role] = await chat.send("Ana")
    old = next(b.id for b in first_role.buttons if _base(b.id) == "cat_conrole_sales")
    await chat.press(f"cat_newcontact_{party_id}")
    await chat.send("Beto")
    return old


@pytest.mark.parametrize("channel", CHANNELS)
async def test_a_role_button_of_another_contact_asks_the_role_again(chat: CatalogChat, db_pool: Pool) -> None:
    """R-C22, R-C9: a role button of contact A pressed on contact B's question saves nothing."""
    party_id = await _supplier(db_pool)
    old = await _second_contact_at_role(chat, party_id)

    [again] = await chat.press(old)

    assert again.rule_id == "CA-132"
    assert await _contacts(db_pool, party_id) == []
    await chat.choose("cat_conrole_sales")
    saved = await chat.send("no")
    assert _rules(saved) == ["CA-136", "CA-130"]
    assert await _contacts(db_pool, party_id) == [("Beto", "Ventas", None, None)]


@pytest.mark.parametrize("channel", CHANNELS)
async def test_an_earlier_role_button_of_the_same_contact_still_works(
    chat: CatalogChat, db_pool: Pool
) -> None:
    """R-C22: a button of an earlier message of the same flow is still taken."""
    party_id = await _supplier(db_pool)
    await chat.press(f"cat_newcontact_{party_id}")
    [role] = await chat.send("Ana")
    await chat.press(next(b.id for b in role.buttons if _base(b.id) == "cat_conrole_dispatch"))
    await chat.send("no")

    assert await _contacts(db_pool, party_id) == [("Ana", "Despacho", None, None)]


@pytest.mark.parametrize("channel", CHANNELS)
async def test_a_service_toggle_of_another_branch_changes_nothing(chat: CatalogChat, db_pool: Pool) -> None:
    """R-C22, R-C9: a toggle of branch A pressed on branch B's services leaves B's marks as they are."""
    party_id = await _supplier(db_pool)
    [first] = await _to_services(chat, party_id)
    old = next(b.id for b in first.buttons if _base(b.id) == "cat_brsvc_toggle1")
    [second] = await _to_services(chat, party_id)
    [marked] = await chat.choose("cat_brsvc_toggle0")

    [again] = await chat.press(old)

    assert [b.title for b in again.buttons] == [b.title for b in marked.buttons]
    assert [b.title for b in second.buttons] != [b.title for b in again.buttons]


@pytest.mark.parametrize("channel", CHANNELS)
async def test_no_anexo_of_another_branch_does_not_save_the_branch(chat: CatalogChat, db_pool: Pool) -> None:
    """R-C22, R-C9: "Sin anexo aún" of branch A pressed on branch B's anexo question saves nothing."""
    party_id = await _supplier(db_pool)
    await _to_services(chat, party_id)
    [first] = await chat.choose("cat_brsvc_done")
    old = next(b.id for b in first.buttons if _base(b.id) == "cat_branexo_none")
    await _to_services(chat, party_id)
    await chat.choose("cat_brsvc_done")

    [again] = await chat.press(old)

    assert again.rule_id == "CA-141"
    assert await _branches(db_pool, party_id) == []


async def _contact_edit_at_role(chat: CatalogChat, party_id: int, contact_id: int) -> None:
    await chat.press(f"cat_conedit_{party_id}_{contact_id}")
    await chat.send("Jorge Ruiz")


@pytest.mark.parametrize("channel", CHANNELS)
async def test_editing_a_contact_shows_its_email_and_phone_before_asking(
    chat: CatalogChat, db_pool: Pool
) -> None:
    """R-C9, D3: the edit says what the contact has now, and says it again after a bad answer."""
    party_id, contact_id = await _with_contact(db_pool)
    await _contact_edit_at_role(chat, party_id, contact_id)

    asked = await chat.choose("cat_conrole_sales")
    refused = await chat.send("hola")

    assert _rules(asked) == ["CA-242", "CA-134"]
    assert "Ahora: jorge@bebidas-ejemplo.example · 999000002" in asked[0].text
    assert "Catálogo · Bebidas Ejemplo" in asked[0].text
    assert _rules(refused) == ["CA-242", "CA-135"]


@pytest.mark.parametrize("channel", CHANNELS)
async def test_a_new_contact_or_one_without_reach_shows_no_current_line(
    chat: CatalogChat, db_pool: Pool
) -> None:
    """R-C9, D3: nothing is shown while adding a contact, or when the edited one has no email or phone."""
    party_id = await _supplier(db_pool)
    await chat.press(f"cat_newcontact_{party_id}")
    await chat.send("Eva")
    adding = await chat.choose("cat_conrole_sales")
    async with db_pool.connection() as conn:
        bare = await parties.add_contact(
            conn, party_id, parties.NewContact("Luis", "Ventas", None, None), actor=OWNER, now=NOW
        )

    await _contact_edit_at_role(chat, party_id, bare.id)
    editing = await chat.choose("cat_conrole_sales")

    assert _rules(adding) == ["CA-134"]
    assert _rules(editing) == ["CA-134"]


@pytest.mark.parametrize("channel", CHANNELS)
async def test_editing_a_branch_shows_its_address_before_asking(chat: CatalogChat, db_pool: Pool) -> None:
    """R-C9, D3: the edit says what the branch has now, and says it again after a bad answer."""
    party_id, branch_id = await _with_branch(db_pool)
    await chat.press(f"cat_bredit_{party_id}_{branch_id}")

    asked = await chat.send("Sur")
    refused = await chat.send("x" * 201)

    assert _rules(asked) == ["CA-242", "CA-139"]
    assert "Ahora: AV. EJEMPLO 1" in asked[0].text
    assert _rules(refused) == ["CA-242", "CA-139"]


@pytest.mark.parametrize("channel", CHANNELS)
async def test_a_new_branch_or_one_without_address_shows_no_current_line(
    chat: CatalogChat, db_pool: Pool
) -> None:
    """R-C9, D3: nothing is shown while adding a branch, or when the edited one has no address."""
    party_id = await _supplier(db_pool)
    await chat.press(f"cat_newbranch_{party_id}")
    adding = await chat.send("Norte")
    async with db_pool.connection() as conn:
        bare = await parties.add_branch(
            conn, party_id, parties.NewBranch("Este", None, [], None), actor=OWNER, now=NOW
        )

    await chat.press(f"cat_bredit_{party_id}_{bare.id}")
    editing = await chat.send("Oeste")

    assert _rules(adding) == ["CA-139"]
    assert _rules(editing) == ["CA-139"]


@pytest.mark.parametrize("channel", CHANNELS)
async def test_branch_offers_the_anexos_as_admin_has_them(chat: CatalogChat, db_pool: Pool) -> None:
    """R-A26, R-C9: the stored list replaces the host file's."""
    stored = [{"code": "0007", "address": "AV. EJEMPLO 700, LIMA"}]
    async with db_pool.connection() as conn:
        await save_setting(conn, StoredSetting("catalog.company_anexos", stored, "ana", datetime.now(UTC)))
    party_id = await _supplier(db_pool)
    await _to_services(chat, party_id)

    [asked] = await chat.choose("cat_brsvc_done")

    offered = [b.id for b in asked.buttons if b.id.startswith("cat_branexo_0")]
    assert [button_id.rsplit("_", 1)[0] for button_id in offered] == ["cat_branexo_0007"]
    async with db_pool.connection() as conn:
        await conn.execute("DELETE FROM k_settings")


@pytest.mark.parametrize("channel", CHANNELS)
async def test_a_contact_can_have_no_role(chat: CatalogChat, db_pool: Pool) -> None:
    """R-C9: "Sin cargo" saves the contact without a role and says so."""
    party_id = await _supplier(db_pool)
    await chat.press(f"cat_newcontact_{party_id}")
    await chat.send("Jorge")
    await chat.choose("cat_conrole_sincargo")

    saved = await chat.send("no")

    assert saved[0].rule_id == "CA-575"
    assert "Contacto Jorge guardado." in saved[0].text
    assert await _contacts(db_pool, party_id) == [("Jorge", None, None, None)]


@pytest.mark.parametrize("channel", CHANNELS)
async def test_no_typed_as_another_role_leaves_the_role_empty(chat: CatalogChat, db_pool: Pool) -> None:
    """R-C9: "no" after "Otro" is no role, not a role called "no"."""
    party_id = await _supplier(db_pool)
    await chat.press(f"cat_newcontact_{party_id}")
    await chat.send("Jorge")
    await chat.choose("cat_conrole_otro")
    await chat.send("no")

    await chat.send("no")

    assert await _contacts(db_pool, party_id) == [("Jorge", None, None, None)]


@pytest.mark.parametrize("channel", CHANNELS)
async def test_new_contact_volver_asks_the_field_before_and_drops_later_answers(
    chat: CatalogChat, db_pool: Pool
) -> None:
    """R-K46: a new contact's "Volver" walks reach and role back, dropping later answers."""
    party_id = await _supplier(db_pool)
    first = await chat.press(f"cat_newcontact_{party_id}")
    role_asked = await chat.send("Jorge")
    reach = await chat.choose("cat_conrole_sales")

    back_to_role = await chat.press(reach[0].buttons[-1].id)
    role_again = await chat.choose("cat_conrole_dispatch")
    saved = await chat.send("no")

    assert first[0].rule_id == "CA-131"
    assert first[0].buttons[-1].title == "Volver"
    assert role_asked[0].rule_id == "CA-132"
    assert role_asked[0].buttons[-1].title == "Volver"
    assert reach[0].rule_id == "CA-134"
    assert reach[0].buttons[-1].title == "Volver"
    assert back_to_role[0].rule_id == "CA-132"
    assert role_again[0].rule_id == "CA-134"
    assert _rules(saved) == ["CA-136", "CA-130"]
    assert await _contacts(db_pool, party_id) == [("Jorge", "Despacho", None, None)]


@pytest.mark.parametrize("channel", CHANNELS)
async def test_typed_contact_role_and_reach_retries_keep_volver(chat: CatalogChat, db_pool: Pool) -> None:
    """R-K46: CA-133 and the CA-135 retry keep "Volver" to the field before."""
    party_id = await _supplier(db_pool)
    await chat.press(f"cat_newcontact_{party_id}")
    await chat.send("Eva")
    typed = await chat.choose("cat_conrole_otro")
    retried_role = await chat.send("x" * 41)
    back_to_role = await chat.press(retried_role[0].buttons[-1].id)
    await chat.choose("cat_conrole_sales")
    refused = await chat.send("hola")
    back_again = await chat.press(refused[0].buttons[-1].id)

    assert typed[0].rule_id == "CA-133"
    assert typed[0].buttons[-1].title == "Volver"
    assert _rules(retried_role) == ["CA-133"]
    assert retried_role[0].buttons[-1].title == "Volver"
    assert back_to_role[0].rule_id == "CA-132"
    assert _rules(refused) == ["CA-135"]
    assert refused[0].buttons[-1].title == "Volver"
    assert back_again[0].rule_id == "CA-132"
    assert await _contacts(db_pool, party_id) == []


@pytest.mark.parametrize("channel", CHANNELS)
async def test_new_contact_first_volver_opens_the_contacts_list(chat: CatalogChat, db_pool: Pool) -> None:
    """R-K46: CA-131's "Volver" opens the contacts list and a typed name then continues no flow."""
    party_id = await _supplier(db_pool)
    asked = await chat.press(f"cat_newcontact_{party_id}")

    listed = await chat.press(asked[0].buttons[-1].id)
    typed = await chat.send("Jorge")

    assert listed[0].rule_id == "CA-130"
    assert _rules(typed) == ["CA-120"]
    assert await _contacts(db_pool, party_id) == []


@pytest.mark.parametrize("channel", CHANNELS)
async def test_contact_edit_volver_asks_the_field_before_then_opens_the_list(
    chat: CatalogChat, db_pool: Pool
) -> None:
    """R-K46: an edited contact's "Volver" asks the name again, then opens the contacts list."""
    party_id, contact_id = await _with_contact(db_pool)
    asked = await chat.press(f"cat_conedit_{party_id}_{contact_id}")
    role = await chat.send("Jorge Ruiz")
    back_to_name = await chat.press(role[0].buttons[-1].id)
    listed = await chat.press(back_to_name[0].buttons[-1].id)

    assert asked[0].rule_id == "CA-131"
    assert asked[0].buttons[-1].title == "Volver"
    assert role[0].rule_id == "CA-132"
    assert back_to_name[0].rule_id == "CA-131"
    assert listed[0].rule_id == "CA-130"
    assert await _contacts(db_pool, party_id) == [
        ("Jorge", "Despacho", "jorge@bebidas-ejemplo.example", "999000002")
    ]


@pytest.mark.parametrize("channel", CHANNELS)
async def test_volver_on_a_deleted_contact_opens_the_contacts_list(chat: CatalogChat, db_pool: Pool) -> None:
    """R-K46: "Volver" to a contact hidden meanwhile opens the contacts list and edits nothing."""
    party_id, contact_id = await _with_contact(db_pool)
    await chat.press(f"cat_conedit_{party_id}_{contact_id}")
    role = await chat.send("Jorge Ruiz")
    async with db_pool.connection() as conn:
        await parties.hide_contact(conn, party_id, contact_id, actor=OWNER, now=NOW)

    listed = await chat.press(role[0].buttons[-1].id)

    assert _rules(listed) == ["CA-130"]
    assert await _contacts(db_pool, party_id) == []


@pytest.mark.parametrize("channel", CHANNELS)
async def test_a_stale_contact_volver_asks_the_open_question(chat: CatalogChat, db_pool: Pool) -> None:
    """R-K46: a second press of the reach question's "Volver" asks the open role question, not twice back."""
    party_id = await _supplier(db_pool)
    await chat.press(f"cat_newcontact_{party_id}")
    await chat.send("Jorge")
    reach = await chat.choose("cat_conrole_sales")
    pressed = reach[0].buttons[-1].id
    once = await chat.press(pressed)
    twice = await chat.press(pressed)

    assert once[0].rule_id == "CA-132"
    assert twice[0].rule_id == "CA-132"
    assert twice[0].buttons[-1].title == "Volver"


@pytest.mark.parametrize("channel", CHANNELS)
async def test_new_branch_volver_walks_back_to_the_first_field_and_the_list(
    chat: CatalogChat, db_pool: Pool
) -> None:
    """R-K46: a new branch's "Volver" walks anexo, services, address and name back to the list."""
    party_id = await _supplier(db_pool)
    first = await chat.press(f"cat_newbranch_{party_id}")
    address = await chat.send("Norte")
    services = await chat.send("Av. Norte 1, Lima")
    toggled = await chat.choose("cat_brsvc_toggle1")
    done = await chat.choose("cat_brsvc_done")
    back_to_services = await chat.press(done[0].buttons[-1].id)
    done_again = await chat.choose("cat_brsvc_done")
    back_to_address = await chat.press(done_again[0].buttons[-1].id)
    at_address = await chat.press(back_to_address[0].buttons[-1].id)
    services_again = await chat.send("Av. Sur 2, Lima")
    address_again = await chat.press(services_again[0].buttons[-1].id)
    name_again = await chat.press(address_again[0].buttons[-1].id)
    listed = await chat.press(name_again[0].buttons[-1].id)

    assert first[0].rule_id == "CA-138"
    assert first[0].buttons[-1].title == "Volver"
    assert address[0].rule_id == "CA-139"
    assert services[0].rule_id == "CA-140"
    assert toggled[0].buttons[1].title == "✓ Paletizado"
    assert done[0].rule_id == "CA-141"
    assert done[0].buttons[-1].title == "Volver"
    assert back_to_services[0].rule_id == "CA-140"
    assert back_to_address[0].rule_id == "CA-140"
    assert at_address[0].rule_id == "CA-139"
    assert services_again[0].rule_id == "CA-140"
    assert address_again[0].rule_id == "CA-139"
    assert name_again[0].rule_id == "CA-138"
    assert name_again[0].buttons[-1].title == "Volver"
    assert listed[0].rule_id == "CA-137"
    assert await _branches(db_pool, party_id) == []


@pytest.mark.parametrize("channel", CHANNELS)
async def test_branch_edit_volver_asks_the_field_before_then_opens_the_list(
    chat: CatalogChat, db_pool: Pool
) -> None:
    """R-K46: an edited branch's "Volver" asks its name again, then opens the branches list."""
    party_id, branch_id = await _with_branch(db_pool)
    asked = await chat.press(f"cat_bredit_{party_id}_{branch_id}")
    address = await chat.send("Sur")
    back_to_name = await chat.press(address[-1].buttons[-1].id)
    listed = await chat.press(back_to_name[0].buttons[-1].id)

    assert asked[0].rule_id == "CA-138"
    assert asked[0].buttons[-1].title == "Volver"
    assert _rules(address) == ["CA-242", "CA-139"]
    assert back_to_name[0].rule_id == "CA-138"
    assert listed[0].rule_id == "CA-137"
    [branch] = await _branches(db_pool, party_id)
    assert (branch.name, branch.address) == ("Norte", "AV. EJEMPLO 1")


@pytest.mark.parametrize("channel", CHANNELS)
async def test_volver_on_a_deleted_branch_opens_the_branches_list(chat: CatalogChat, db_pool: Pool) -> None:
    """R-K46: "Volver" to a branch hidden meanwhile opens the branches list and saves nothing."""
    party_id, branch_id = await _with_branch(db_pool)
    await chat.press(f"cat_bredit_{party_id}_{branch_id}")
    address = await chat.send("Sur")
    async with db_pool.connection() as conn:
        await parties.hide_branch(conn, party_id, branch_id, actor=OWNER, now=NOW)

    listed = await chat.press(address[-1].buttons[-1].id)

    assert _rules(listed) == ["CA-137"]
    assert await _branches(db_pool, party_id) == []
