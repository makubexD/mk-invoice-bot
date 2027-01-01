"""A Gastos vendor's invoice address, from the catalog to the inbox's claim (E-D888, R-I22)."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
from psycopg import AsyncConnection
from psycopg_pool import AsyncConnectionPool

from integration import catalog_chat
from integration.catalog_chat import (  # noqa: F401  clean_catalog_chat is autouse once imported
    CHANNELS,
    OWNER,
    CatalogChat,
    Channel,
    clean_catalog_chat,
)
from integration.catalog_db import COMPANY_RUC, catalog_fake_sunat
from invoicebot.kernel import store
from invoicebot.kernel.wiring import ModuleDeps
from invoicebot.modules import AVAILABLE
from invoicebot.modules.catalog import api, history, parties, restore, vendor_mail
from invoicebot.modules.catalog.rights import CatalogDenied, allowed
from invoicebot.modules.inbox import records

pytestmark = pytest.mark.asyncio(loop_scope="session")

type Pool = AsyncConnectionPool[AsyncConnection[Any]]

FACTORIES = {**AVAILABLE, "catalog": api.build}
NOW = datetime(2026, 12, 31, 15, 0, tzinfo=UTC)
URBINA_RUC = "20100000017"


@pytest.fixture
def chat(db_pool: Pool, tmp_path: Path, channel: Channel) -> CatalogChat:
    deps = ModuleDeps(sunat=catalog_fake_sunat(), company_ruc=COMPANY_RUC)
    return CatalogChat(db_pool, tmp_path, channel, factories=FACTORIES, deps=deps, sender=OWNER)


async def _vendor(pool: Pool, name: str = "Urbina Consultores", ruc: str | None = URBINA_RUC) -> int:
    async with pool.connection() as conn:
        return (await parties.add_vendor(conn, parties.NewVendor(name, ruc=ruc), actor=OWNER, now=NOW)).id


async def _emails(pool: Pool, party_id: int) -> tuple[str, ...]:
    async with pool.connection() as conn:
        party = await parties.get_party(conn, party_id)
    assert party is not None
    return party.emails


async def _quote_email(pool: Pool, party_id: int) -> str | None:
    async with pool.connection() as conn:
        party = await parties.get_party(conn, party_id)
    assert party is not None
    return party.quote_email


@pytest.mark.parametrize("channel", CHANNELS)
async def test_the_admin_lists_adds_and_removes_a_vendors_addresses(chat: CatalogChat, db_pool: Pool) -> None:
    """E-D888, E-D890: listed in lower case, a second added, one picked off; each a history row."""
    vendor_id = await _vendor(db_pool)
    home = await chat.press("cat_home")
    assert "Correos de facturas" in [b.title for b in home[-1].buttons]

    [listing] = await chat.press("cat_vmails")
    [card] = await chat.press(f"cat_vmail_{vendor_id}")
    asked = await chat.press(f"cat_vmailset_{vendor_id}")
    refused = await chat.send("no-es-correo")
    two = await chat.send("a@urbina.example b@urbina.example")
    saved = await chat.send("Facturas@Urbina.Example")

    assert [b.title for b in listing.buttons] == ["Urbina Consultores", "Volver"]
    assert "Correos de facturas: —" in card.text
    assert [b.title for b in card.buttons] == ["Poner correo", "Volver"]
    assert [s.rule_id for s in asked] == ["CA-246"]
    assert [s.rule_id for s in refused] == ["CA-123"]
    assert [s.rule_id for s in two] == ["CA-123"]
    assert [s.rule_id for s in saved] == ["CA-247", "CA-244"]
    assert "facturas@urbina.example" in saved[0].text
    assert [b.title for b in saved[1].buttons] == ["Agregar otro correo", "Quitar correo", "Volver"]
    assert await _emails(db_pool, vendor_id) == ("facturas@urbina.example",)
    assert await _quote_email(db_pool, vendor_id) is None

    await chat.press(f"cat_vmailset_{vendor_id}")
    added = await chat.send("cuentas@urbina.example")
    assert [s.rule_id for s in added] == ["CA-247", "CA-244"]
    assert "facturas@urbina.example, cuentas@urbina.example" in added[1].text
    assert await _emails(db_pool, vendor_id) == ("facturas@urbina.example", "cuentas@urbina.example")

    [which] = await chat.press(f"cat_vmaildel_{vendor_id}")
    assert which.rule_id == "CA-256"
    assert [b.title for b in which.buttons] == [
        "Quitar 1",
        "Quitar 2",
        "Volver",
    ]
    assert "1. facturas@urbina.example\n2. cuentas@urbina.example" in which.text
    removed = await chat.press(which.buttons[0].id)
    assert [s.rule_id for s in removed] == ["CA-248", "CA-244"]
    assert "facturas@urbina.example" in removed[0].text
    assert await _emails(db_pool, vendor_id) == ("cuentas@urbina.example",)

    last = await chat.press(removed[1].buttons[1].id)
    assert [s.rule_id for s in last] == ["CA-248", "CA-244"]
    assert await _emails(db_pool, vendor_id) == ()
    async with db_pool.connection() as conn:
        cur = await conn.execute(
            "SELECT count(*) FROM k_audit WHERE action = 'vendor_edited' AND detail ? 'fields'"
        )
        row = await cur.fetchone()
    assert row is not None
    assert row[0] >= 3


@pytest.mark.parametrize("channel", CHANNELS)
async def test_an_address_already_listed_is_said_so_and_nothing_changes(
    chat: CatalogChat, db_pool: Pool
) -> None:
    """E-D890: the same address typed again, in any case, writes nothing (CA-255)."""
    vendor_id = await _vendor(db_pool)
    await chat.press(f"cat_vmailset_{vendor_id}")
    await chat.send("facturas@urbina.example")
    await chat.press(f"cat_vmailset_{vendor_id}")

    again = await chat.send("FACTURAS@urbina.example")

    assert [s.rule_id for s in again] == ["CA-255", "CA-244"]
    assert await _emails(db_pool, vendor_id) == ("facturas@urbina.example",)


@pytest.mark.parametrize("channel", CHANNELS)
async def test_at_the_cap_the_question_is_not_asked_and_a_late_address_is_refused(
    chat: CatalogChat, db_pool: Pool
) -> None:
    """E-D890: nine addresses is the most; CA-254 says so before the question and after a typed one."""
    vendor_id = await _vendor(db_pool)
    eight = tuple(f"a{n}@urbina.example" for n in range(8))
    async with db_pool.connection() as conn:
        await parties.update_party(conn, vendor_id, {"emails": eight}, actor=OWNER, now=NOW)
    [asked] = await chat.press(f"cat_vmailset_{vendor_id}")
    tenth = await chat.send("a8@urbina.example")
    full = await chat.press(f"cat_vmailset_{vendor_id}")
    async with db_pool.connection() as conn:
        with pytest.raises(vendor_mail.TooManyAddresses):
            await api.add_vendor_email(
                conn, {"admin"}, vendor_id, "late@urbina.example", actor=OWNER, now=NOW
            )

    assert asked.rule_id == "CA-246"
    assert [s.rule_id for s in tenth] == ["CA-247", "CA-244"]
    assert [s.rule_id for s in full] == ["CA-254", "CA-244"]
    assert len(await _emails(db_pool, vendor_id)) == 9


async def test_two_admins_adding_at_once_lose_neither_address(db_pool: Pool) -> None:
    """E-D890: the vendor row is locked while the list is read and written."""
    vendor_id = await _vendor(db_pool)

    async def add(address: str) -> None:
        async with db_pool.connection() as conn:
            await api.add_vendor_email(conn, {"admin"}, vendor_id, address, actor=OWNER, now=NOW)

    await asyncio.gather(*(add(f"p{n}@urbina.example") for n in range(4)))

    assert sorted(await _emails(db_pool, vendor_id)) == [f"p{n}@urbina.example" for n in range(4)]


async def test_removing_an_address_leaves_the_others_and_a_stale_pick_changes_nothing(
    db_pool: Pool,
) -> None:
    """E-D890: the api removes one address; one not listed (already gone) answers False."""
    vendor_id = await _vendor(db_pool)
    async with db_pool.connection() as conn:
        for address in ("a@b.example", "c@d.example"):
            await api.add_vendor_email(conn, {"admin"}, vendor_id, address, actor=OWNER, now=NOW)
        gone = await api.remove_vendor_email(conn, {"admin"}, vendor_id, "A@B.example", actor=OWNER, now=NOW)
        again = await api.remove_vendor_email(conn, {"admin"}, vendor_id, "a@b.example", actor=OWNER, now=NOW)
        with pytest.raises(CatalogDenied):
            await api.remove_vendor_email(conn, {"gastos"}, vendor_id, "c@d.example", actor=OWNER, now=NOW)

    assert (gone, again) == (True, False)
    assert await _emails(db_pool, vendor_id) == ("c@d.example",)


@pytest.mark.parametrize("channel", CHANNELS)
async def test_volver_leaves_the_question_for_the_vendor(chat: CatalogChat, db_pool: Pool) -> None:
    """R-K46: "Volver" under the address question reopens the vendor, with nothing changed."""
    vendor_id = await _vendor(db_pool)
    [asked] = await chat.press(f"cat_vmailset_{vendor_id}")

    back = await chat.press(asked.buttons[-1].id)

    assert [s.rule_id for s in back] == ["CA-244"]
    assert await _emails(db_pool, vendor_id) == ()


@pytest.mark.parametrize("channel", CHANNELS)
async def test_a_vendor_without_a_ruc_is_never_asked(chat: CatalogChat, db_pool: Pool) -> None:
    """R-I22 matches by RUC, so an address on a vendor with none would do nothing, in silence."""
    vendor_id = await _vendor(db_pool, "Sin RUC", None)

    [card] = await chat.press(f"cat_vmail_{vendor_id}")
    after = await chat.press(f"cat_vmailset_{vendor_id}")

    assert card.rule_id == "CA-245"
    assert [b.title for b in card.buttons] == ["Volver"]
    assert [s.rule_id for s in after] == ["CA-245"]


async def test_only_the_admin_may_list_an_address(db_pool: Pool) -> None:
    """E-D888: gastos, catalogo and compras are refused, in the rights and in the api."""
    vendor_id = await _vendor(db_pool)

    assert [allowed({area}, "edit_vendor_email") for area in ("admin", "gastos", "catalogo", "compras")] == [
        True,
        False,
        False,
        False,
    ]
    async with db_pool.connection() as conn:
        for area in ("gastos", "catalogo", "compras"):
            with pytest.raises(CatalogDenied):
                await api.add_vendor_email(conn, {area}, vendor_id, "a@b.example", actor=OWNER, now=NOW)
        await api.add_vendor_email(conn, {"admin"}, vendor_id, "A@B.example", actor=OWNER, now=NOW)
        with pytest.raises(ValueError, match="not an email"):
            await api.add_vendor_email(
                conn, {"admin"}, vendor_id, "a@b.example, c@d.example", actor=OWNER, now=NOW
            )
    assert await _emails(db_pool, vendor_id) == ("a@b.example",)


async def test_the_api_takes_only_a_vendor_with_a_ruc(db_pool: Pool) -> None:
    """A supplier is not a vendor, and a vendor with no RUC cannot hold an address."""
    bare = await _vendor(db_pool, "Sin RUC", None)
    async with db_pool.connection() as conn:
        with pytest.raises(ValueError, match="no RUC"):
            await api.add_vendor_email(conn, {"admin"}, bare, "a@b.example", actor=OWNER, now=NOW)
        with pytest.raises(ValueError, match="not a vendor"):
            await api.add_vendor_email(conn, {"admin"}, 999_999, "a@b.example", actor=OWNER, now=NOW)


async def test_a_listed_address_lets_the_scan_claim_its_mail_and_count_the_rest(db_pool: Pool) -> None:
    """R-I22: the mail is claimed and its sender is the issuer's once listed; before, it is only counted."""
    vendor_id = await _vendor(db_pool)
    async with db_pool.connection() as conn:
        await conn.execute("TRUNCATE inbox_mail, inbox_scan_attempts RESTART IDENTITY")
        for message_id, sender in (("a", "facturas@urbina.example"), ("b", "otro@stranger.example")):
            new = records.NewEntry(message_id, f"t-{message_id}", sender, "Factura", "", "x.pdf", True, NOW)
            await records.keep(conn, new, scan=True)
        before = await records.claim_scan(conn, listed_only=True)
        unlisted_before = await records.count_unlisted(conn, 30)
        await api.add_vendor_email(
            conn, {"admin"}, vendor_id, "Facturas@Urbina.example", actor=OWNER, now=NOW
        )
        claimed = await records.claim_scan(conn, listed_only=True)
        listed = await records.issuer_is_sender(conn, "facturas@urbina.example", URBINA_RUC)
        other = await records.issuer_is_sender(conn, "otro@stranger.example", URBINA_RUC)
        unlisted_after = await records.count_unlisted(conn, 30)

    assert before is None
    assert unlisted_before == 2
    assert claimed is not None
    assert claimed.message_id == "a"
    assert listed
    assert not other
    assert unlisted_after == 1


@pytest.mark.parametrize("channel", CHANNELS)
@pytest.mark.parametrize("area", ["gastos", "catalogo", "compras"])
async def test_a_person_without_the_admin_right_gets_no_button_and_a_refusal(
    db_pool: Pool, tmp_path: Path, channel: Channel, area: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """E-D888: no home button, a pressed vendor-mail id is refused, nothing is written."""
    vendor_id = await _vendor(db_pool)
    async with db_pool.connection() as conn:
        await api.add_vendor_email(conn, {"admin"}, vendor_id, "keep@urbina.example", actor=OWNER, now=NOW)
    async with db_pool.connection() as conn:
        person = await store.add_db_person(
            conn, "Eva Ejemplo", telegram_user_id=45, whatsapp="51900000045", now=NOW
        )
        await store.grant(conn, person.profile_id, area, OWNER, NOW)
    monkeypatch.setitem(catalog_chat._CHANNEL_IDS, person.profile_id, ("51900000045", 45))
    deps = ModuleDeps(sunat=catalog_fake_sunat(), company_ruc=COMPANY_RUC)
    other = CatalogChat(db_pool, tmp_path, channel, factories=FACTORIES, deps=deps, sender=person.profile_id)

    if area != "gastos":
        home = await other.press("cat_home")
        assert "Correos de facturas" not in [b.title for b in home[-1].buttons]
    refused = [
        await other.press("cat_vmails"),
        await other.press(f"cat_vmail_{vendor_id}"),
        await other.press(f"cat_vmailset_{vendor_id}"),
        await other.press(f"cat_vmaildel_{vendor_id}"),
        await other.press(f"cat_vmaildel_xffffffffff_{vendor_id}"),
    ]
    await other.send("intruso@urbina.example")

    # Only catalogo opens the catalog and meets CA-219; gastos and compras are turned away (K-002).
    expected = "CA-219" if area == "catalogo" else "K-002"
    assert [replies[0].rule_id for replies in refused] == [expected] * 5
    assert await _emails(db_pool, vendor_id) == ("keep@urbina.example",)


async def test_one_vendors_address_does_not_satisfy_another_vendors_ruc(db_pool: Pool) -> None:
    """R-I22: the sender must be listed on the party with the invoice's own RUC."""
    mine = await _vendor(db_pool)
    await _vendor(db_pool, "Otro Proveedor", "20100000025")
    async with db_pool.connection() as conn:
        await api.add_vendor_email(conn, {"admin"}, mine, "facturas@urbina.example", actor=OWNER, now=NOW)
        own = await records.issuer_is_sender(conn, "facturas@urbina.example", URBINA_RUC)
        wrong = await records.issuer_is_sender(conn, "facturas@urbina.example", "20100000025")

    assert own
    assert not wrong


async def test_restoring_a_vendor_version_never_brings_back_an_address(db_pool: Pool) -> None:
    """E-D888: only the admin's screen sets a vendor's address, so a restore leaves ``emails`` alone."""
    vendor_id = await _vendor(db_pool)
    async with db_pool.connection() as conn:
        await api.add_vendor_email(
            conn, {"admin"}, vendor_id, "facturas@urbina.example", actor=OWNER, now=NOW
        )
        await api.remove_vendor_email(
            conn, {"admin"}, vendor_id, "facturas@urbina.example", actor=OWNER, now=NOW
        )
        versions = await history.latest(conn, "vendor", vendor_id)
        with_address = next(v for v in versions if v.after["emails"])
        await restore.restore_version(conn, with_address, actor=OWNER, now=NOW, with_bank=True)

    assert await _emails(db_pool, vendor_id) == ()


async def test_restoring_a_vendor_version_keeps_the_ruc_of_a_listed_address(db_pool: Pool) -> None:
    """E-D888: a restore cannot move the RUC an admin-listed address registers for."""
    vendor_id = await _vendor(db_pool)
    async with db_pool.connection() as conn:
        await api.add_vendor_email(
            conn, {"admin"}, vendor_id, "facturas@urbina.example", actor=OWNER, now=NOW
        )
        [original, *_] = await history.latest(conn, "vendor", vendor_id)
        await conn.execute("UPDATE catalog_parties SET ruc = '20100000025' WHERE id = %s", (vendor_id,))
        await restore.restore_version(conn, original, actor=OWNER, now=NOW, with_bank=True)
        party = await parties.get_party(conn, vendor_id)

    assert party is not None
    assert party.ruc == "20100000025"
    assert party.emails == ("facturas@urbina.example",)


@pytest.mark.parametrize("channel", CHANNELS)
async def test_the_pick_screen_fits_a_whatsapp_list_at_the_cap(chat: CatalogChat, db_pool: Pool) -> None:
    """E-D890: nine addresses give nine "Quitar n" rows and "Volver", ten rows, which WhatsApp accepts."""
    vendor_id = await _vendor(db_pool)
    nine = tuple(f"a{n}@urbina.example" for n in range(9))
    async with db_pool.connection() as conn:
        await parties.update_party(conn, vendor_id, {"emails": nine}, actor=OWNER, now=NOW)

    [which] = await chat.press(f"cat_vmaildel_{vendor_id}")

    assert len(which.buttons) == 10
    assert which.buttons[-1].title == "Volver"


@pytest.mark.parametrize("channel", CHANNELS)
async def test_a_stale_or_forged_remove_button_changes_nothing(chat: CatalogChat, db_pool: Pool) -> None:
    """E-D890: the single-address card button names its address; a stale or forged tag removes nothing."""
    vendor_id = await _vendor(db_pool)
    async with db_pool.connection() as conn:
        await api.add_vendor_email(conn, {"admin"}, vendor_id, "a@urbina.example", actor=OWNER, now=NOW)
    [card] = await chat.press(f"cat_vmail_{vendor_id}")
    remove_a = card.buttons[1].id
    async with db_pool.connection() as conn:
        await api.add_vendor_email(conn, {"admin"}, vendor_id, "b@urbina.example", actor=OWNER, now=NOW)
        await api.remove_vendor_email(conn, {"admin"}, vendor_id, "a@urbina.example", actor=OWNER, now=NOW)

    stale = await chat.press(remove_a)
    forged = await chat.press(f"cat_vmaildel_xffffffffff_{vendor_id}")
    untagged = await chat.press(f"cat_vmaildel_{vendor_id}")

    assert [s.rule_id for s in stale] == ["CA-244"]
    assert [s.rule_id for s in forged] == ["CA-244"]
    assert [s.rule_id for s in untagged] == ["CA-256"]
    assert await _emails(db_pool, vendor_id) == ("b@urbina.example",)


async def test_listing_for_a_receipt_needs_the_admin_and_a_visible_vendor(db_pool: Pool) -> None:
    """E-D894: the admin's act; a vendor with no RUC lists, a hidden one or a bad address does not."""
    vendor_id = await _vendor(db_pool, "Nube Sur", ruc=None)
    hidden_id = await _vendor(db_pool, "Oculto")
    async with db_pool.connection() as conn:
        await conn.execute("UPDATE catalog_parties SET hidden_at = %s WHERE id = %s", (NOW, hidden_id))

        async def act(areas: set[str], party: int, address: str) -> str:
            return await api.list_receipt_address(
                conn, areas, party, address, actor=OWNER, now=NOW, via="pickup", detail={"mail": 1}
            )

        with pytest.raises(CatalogDenied):
            await act({"gastos"}, vendor_id, "billing@nube-sur.example")
        with pytest.raises(ValueError, match="not a vendor"):
            await act({"admin"}, hidden_id, "billing@nube-sur.example")
        with pytest.raises(ValueError, match="not an email"):
            await act({"admin"}, vendor_id, "no es un correo")
        assert await act({"admin"}, vendor_id, "Billing@Nube-Sur.example") == api.ADDRESS_LISTED
        assert await act({"admin"}, vendor_id, "billing@nube-sur.example") == api.ADDRESS_ALREADY
    assert await _emails(db_pool, vendor_id) == ("billing@nube-sur.example",)
    async with db_pool.connection() as conn:
        cur = await conn.execute("SELECT count(*) FROM catalog_vendor_mail_listed")
        assert await cur.fetchone() == (1,)


async def test_a_vendor_with_a_ruc_is_never_listed_by_a_receipt_and_the_refusal_is_audited(
    db_pool: Pool,
) -> None:
    """R-G81: a name printed in a paper must not widen the list the invoice scan trusts (R-I22)."""
    vendor_id = await _vendor(db_pool, "Urbina Consultores")
    async with db_pool.connection() as conn:
        result = await api.list_receipt_address(
            conn,
            {"admin"},
            vendor_id,
            "fake@attacker.example",
            actor=OWNER,
            now=NOW,
            via="abroad_mail",
            detail={"mail": 1},
        )
        cur = await conn.execute("SELECT count(*) FROM k_audit WHERE action = 'vendor_mail_not_listed'")
        audited = await cur.fetchone()
    assert result == api.ADDRESS_HAS_RUC
    assert await _emails(db_pool, vendor_id) == ()
    assert audited == (1,)


async def test_an_address_that_leaves_the_list_by_any_path_takes_its_moment_and_comes_back_new(
    db_pool: Pool,
) -> None:
    """E-D894: a correction of the vendor's addresses drops the listing; listing again starts a new moment."""
    vendor_id = await _vendor(db_pool, "Nube Sur", ruc=None)
    later = datetime(2027, 1, 10, 9, 0, tzinfo=UTC)
    async with db_pool.connection() as conn:
        await api.list_receipt_address(
            conn,
            {"admin"},
            vendor_id,
            "billing@nube-sur.example",
            actor=OWNER,
            now=NOW,
            via="pickup",
            detail={},
        )
        await parties.update_party(conn, vendor_id, {"emails": ()}, actor=OWNER, now=NOW)
        cur = await conn.execute("SELECT count(*) FROM catalog_vendor_mail_listed")
        assert await cur.fetchone() == (0,)
        await api.list_receipt_address(
            conn,
            {"admin"},
            vendor_id,
            "billing@nube-sur.example",
            actor=OWNER,
            now=later,
            via="pickup",
            detail={},
        )
        cur = await conn.execute("SELECT listed_at FROM catalog_vendor_mail_listed")
        assert await cur.fetchone() == (later,)
        # A stale row with the address not on the list is replaced, not kept, when the address is put back.
        await conn.execute("UPDATE catalog_parties SET emails = '{}' WHERE id = %s", (vendor_id,))
        await api.list_receipt_address(
            conn,
            {"admin"},
            vendor_id,
            "billing@nube-sur.example",
            actor=OWNER,
            now=NOW,
            via="pickup",
            detail={},
        )
        cur = await conn.execute("SELECT listed_at FROM catalog_vendor_mail_listed")
        assert await cur.fetchone() == (NOW,)
