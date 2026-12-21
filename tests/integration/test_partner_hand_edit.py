"""Integration tests for a hand edit of a guarded quotation after approval (R-PD10)."""

from __future__ import annotations

from collections.abc import AsyncIterator
from dataclasses import dataclass, replace
from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest
import pytest_asyncio
from psycopg import AsyncConnection
from psycopg_pool import AsyncConnectionPool

from integration.catalog_chat import OWNER, CatalogChat, Replies
from integration.catalog_db import clear_catalog
from integration.expenses_fakes import FakeFolders, FakeSheet
from integration.mail_rig import FakeMail, clear_mail_tables
from integration.sales_chat import OPERATIONS, sales_chat, sales_deps
from invoicebot.channels.base import OutboundMessage
from invoicebot.kernel import numbers
from invoicebot.kernel import store as kernel_store
from invoicebot.kernel.wiring import ModuleDeps
from invoicebot.modules.partner import ids, margin, store, texts_es
from invoicebot.modules.partner import module as partner_module
from invoicebot.modules.sales import api as sales_api
from invoicebot.modules.sales import approval, proforma
from invoicebot.modules.sales.approval import Rate
from invoicebot.sunat.fake import FakeSunat

pytestmark = pytest.mark.asyncio(loop_scope="session")

NOW = datetime(2027, 1, 14, 12, 0, tzinfo=UTC)
TODAY = date(2027, 1, 14)
SERIES = numbers.Series("COT", "America/Lima", ())
COMPANY = "Empresa Edición Inventada S.A.C."
CUSTOMER_NAME = "Cliente Edición SL"
CUSTOMER_EMAIL = "compras@example.com"
OPERATIONS_FOLDER = "example-operations-folder-id"
EXCHANGE_RATE = Decimal("3.75")
MANTEL = sales_api.Line("Mantel ejemplo", Decimal("3"), cost_pen=Decimal("3100"))
SERVILLETA = sales_api.Line("Servilleta ejemplo", Decimal("1"), cost_pen=Decimal("20"))
_TABLES = (
    "outbox",
    "k_grants",
    "k_audit",
    "k_focus",
    "k_people",
    "messages",
    "k_numbers",
    "partner_operations",
    "partner_emails",
    "partner_companies",
)
Pool = AsyncConnectionPool[AsyncConnection[Any]]


@dataclass(frozen=True)
class _Fakes:
    """The fake SUNAT, mail, Drive and Sheets the chats share."""

    mail: FakeMail
    folders: FakeFolders
    sheet: FakeSheet
    sunat: FakeSunat


@dataclass(frozen=True)
class _Quote:
    """One approved partner quotation and the version that was approved."""

    id: int
    number: str
    version_id: int


@dataclass(frozen=True)
class _Edited:
    """An approved guarded quotation whose proforma was just edited by hand."""

    fakes: _Fakes
    owner: CatalogChat
    quote: _Quote
    file_id: str
    old_digest: str
    old_terms: str


@pytest_asyncio.fixture(autouse=True, loop_scope="session")
async def clean(db_pool: Pool) -> AsyncIterator[None]:
    """Start each test with no quotation, partner data, grant, focus, outbox or catalog row."""

    async def wipe() -> None:
        await clear_mail_tables(db_pool)
        async with db_pool.connection() as conn:
            await conn.execute("TRUNCATE sales_quotes CASCADE")
            for table in _TABLES:
                await conn.execute(f"DELETE FROM {table}")  # noqa: S608  fixed table names above
            await conn.execute("DELETE FROM channel_windows")
            await conn.execute("DELETE FROM k_settings")
            await conn.execute("DELETE FROM k_texts")
            await clear_catalog(conn)
            await conn.commit()

    await wipe()
    yield
    await wipe()


def _deps(fakes: _Fakes) -> ModuleDeps:
    return replace(sales_deps(fakes.folders, fakes.sheet, fakes.mail), sunat=fakes.sunat)


def _open_chat(pool: Pool, path: Path, sender: str, fakes: _Fakes, *, partner: bool = True) -> CatalogChat:
    """A chat with admin, catalog, sales and, unless ``partner`` is false, the partner module."""
    path.mkdir(parents=True, exist_ok=True)
    chat = sales_chat(pool, path, "telegram", sender=sender, deps=_deps(fakes))
    if partner:
        chat.add_module("partner", partner_module.build)
    return chat


async def _press(chat: CatalogChat, button_id: str) -> Replies:
    chat.at(NOW)
    return await chat.press(button_id)


async def _sql(pool: Pool, statement: str, params: tuple[Any, ...] = ()) -> list[tuple[Any, ...]]:
    async with pool.connection() as conn:
        cur = await conn.execute(statement, params)
        return [] if cur.description is None else await cur.fetchall()


async def _outbox(pool: Pool, profile_id: str, rule_id: str) -> list[OutboundMessage]:
    """The queued messages for ``profile_id`` with ``rule_id``."""
    async with pool.connection() as conn:
        cur = await conn.execute('SELECT payload_json FROM outbox WHERE "to" = %s ORDER BY id', (profile_id,))
        rows = await cur.fetchall()
    found = [OutboundMessage.model_validate(row[0]) for row in rows]
    return [message for message in found if message.rule_id == rule_id]


async def _seed(pool: Pool) -> tuple[int, int]:
    """Create the company and a customer with an address."""
    async with pool.connection() as conn:
        company_id = await store.create_company(conn, COMPANY)
        cur = await conn.execute(
            "INSERT INTO catalog_parties (kind, short_name, currency, country, emails)"
            " VALUES ('customer', %s, 'USD', 'España', %s) RETURNING id",
            (CUSTOMER_NAME, [CUSTOMER_EMAIL]),
        )
        row = await cur.fetchone()
        assert row is not None
        await conn.commit()
    return company_id, int(row[0])


async def _approved(pool: Pool, chat: CatalogChat, company_id: int, customer_id: int) -> _Quote:
    """Grant ``ana`` colaborador, make a 15 % USD quotation, submit and approve it."""
    ana = await chat.ready()
    async with pool.connection() as conn:
        await conn.execute("DELETE FROM k_grants WHERE profile_id = %s", (ana,))
        await kernel_store.grant(conn, ana, ids.AREA, OWNER, NOW)
        await store.set_person_company(conn, ana, company_id)
        operation_id, _ = await store.create_operation(conn, company_id, customer_id)
        quote = await sales_api.start_quote(
            conn, ana, NOW, SERIES, customer_id=customer_id, operation_id=operation_id, lines=[MANTEL]
        )
        version = await sales_api.current_version(conn, quote.id)
        assert version is not None
        await sales_api.set_markup(conn, version.id, "on_total", Decimal("15"), [])
        assert await sales_api.move(conn, version.id, "draft", "pending_approval")
        lines = await sales_api.quote_lines(conn, quote.id)
        assert len(lines) == 1
        assert await sales_api.approve(
            conn,
            version.id,
            by=OWNER,
            rate=Rate(EXCHANGE_RATE, TODAY, "sunat"),
            prices=[(lines[0].id, Decimal("950.67"))],
            total=Decimal("2852.01"),
        )
        await conn.commit()
    return _Quote(quote.id, quote.number, version.id)


async def _approved_per_line(pool: Pool, chat: CatalogChat, company_id: int, customer_id: int) -> _Quote:
    """Grant ``ana`` colaborador, make a two-line per_line USD quotation and submit it."""
    ana = await chat.ready()
    async with pool.connection() as conn:
        await conn.execute("DELETE FROM k_grants WHERE profile_id = %s", (ana,))
        await kernel_store.grant(conn, ana, ids.AREA, OWNER, NOW)
        await store.set_person_company(conn, ana, company_id)
        operation_id, _ = await store.create_operation(conn, company_id, customer_id)
        quote = await sales_api.start_quote(
            conn,
            ana,
            NOW,
            SERIES,
            customer_id=customer_id,
            operation_id=operation_id,
            lines=[MANTEL, SERVILLETA],
        )
        version = await sales_api.current_version(conn, quote.id)
        assert version is not None
        await sales_api.set_markup(conn, version.id, "per_line", None, [Decimal("15"), Decimal("20")])
        assert await sales_api.move(conn, version.id, "draft", "pending_approval")
        await conn.commit()
    return _Quote(quote.id, quote.number, version.id)


async def _write_file(pool: Pool, owner: CatalogChat, quote_id: int) -> tuple[str, str]:
    """Have sales write the approved version's file and return its id and digest."""
    shown = await _press(owner, f"ven_card_{quote_id}")
    assert shown[-1].rule_id == "VE-032"
    rows = await _sql(
        pool,
        "SELECT file_id, file_digest FROM sales_versions WHERE quote_id = %s AND version = 1",
        (quote_id,),
    )
    assert len(rows) == 1
    file_id, digest = rows[0]
    assert file_id is not None
    assert digest is not None
    return str(file_id), str(digest)


def _edit_file(sheet: FakeSheet, file_id: str) -> None:
    """Edit the sheet by hand: five manteles and other terms."""
    rows = sheet.named[(file_id, proforma.LINES)]
    rows[0][0] = Decimal("5")
    rows[0][4] = rows[0][3] * Decimal("5")
    sheet.named[(file_id, proforma.TERMS)] = [["Escrito a mano"]]


async def _setup(pool: Pool, path: Path) -> tuple[_Fakes, CatalogChat, _Quote]:
    company_id, customer_id = await _seed(pool)
    fakes = _Fakes(FakeMail(), FakeFolders(OPERATIONS), FakeSheet(), FakeSunat({}, {}))
    fakes.folders.add_top_folder(OPERATIONS_FOLDER)
    owner = _open_chat(pool, path / "owner", OWNER, fakes)
    ana_chat = _open_chat(pool, path / "ana", "ana", fakes)
    quote = await _approved(pool, ana_chat, company_id, customer_id)
    return fakes, owner, quote


async def _edited_setup(pool: Pool, path: Path) -> _Edited:
    """An approved guarded quotation with its file written and then edited by hand."""
    fakes, owner, quote = await _setup(pool, path)
    file_id, old_digest = await _write_file(pool, owner, quote.id)
    old_terms = (await _sql(pool, "SELECT terms FROM sales_versions WHERE id = %s", (quote.version_id,)))[0][
        0
    ]
    _edit_file(fakes.sheet, file_id)
    return _Edited(fakes, owner, quote, file_id, old_digest, old_terms)


async def _versions(pool: Pool, quote_id: int) -> list[tuple[Any, ...]]:
    return await _sql(
        pool,
        "SELECT id, version, state, rate, rate_date, rate_source, approved_by, approved_at, total,"
        " terms, send_started_at, file_id, file_digest"
        " FROM sales_versions WHERE quote_id = %s ORDER BY version",
        (quote_id,),
    )


async def _lines(pool: Pool, version_id: int) -> list[tuple[Any, ...]]:
    return await _sql(
        pool,
        "SELECT quantity, text, cost_pen, price FROM sales_lines WHERE version_id = %s ORDER BY position",
        (version_id,),
    )


async def _assert_approved_intact(
    pool: Pool, old: tuple[Any, ...], file_id: str, old_digest: str, old_terms: str
) -> None:
    """R-PD10: the approved version is never rewritten."""
    assert old[1] == 1
    assert old[2] == "approved"
    assert old[3] == EXCHANGE_RATE
    assert old[6] == OWNER
    assert old[8] == Decimal("2852.01")
    assert old[9] == old_terms
    assert old[11] == file_id
    assert old[12] == old_digest
    assert await _lines(pool, old[0]) == [
        (Decimal("3"), "Mantel ejemplo", Decimal("3100"), Decimal("950.67"))
    ]


async def _assert_new_pending(pool: Pool, new: tuple[Any, ...], file_id: str) -> None:
    """R-PD10: one new pending version holds the edit, with no rate, date, source or approver."""
    assert new[1] == 2
    assert new[2] == "pending_approval"
    assert new[3] is None
    assert new[4] is None
    assert new[5] is None
    assert new[6] is None
    assert new[7] is None
    assert new[8] == Decimal("4753.35")
    assert new[9] == "Escrito a mano"
    assert new[10] is None
    assert new[11] == file_id
    assert new[12] is not None
    assert await _lines(pool, new[0]) == [
        (Decimal("5"), "Mantel ejemplo", Decimal("3100"), Decimal("950.67"))
    ]


async def _assert_split(pool: Pool, quote: _Quote, file_id: str, old_digest: str, old_terms: str) -> None:
    """R-PD10: the split left the approved version intact and one new pending version."""
    versions = await _versions(pool, quote.id)
    assert len(versions) == 2
    old, new = versions
    assert old[10] is None  # the send claim was released after the split
    await _assert_approved_intact(pool, old, file_id, old_digest, old_terms)
    await _assert_new_pending(pool, new, file_id)
    assert await _sql(pool, "SELECT state, current_version FROM sales_quotes WHERE id = %s", (quote.id,)) == [
        ("draft", 2)
    ]


def _assert_owner_notice(note: OutboundMessage, quote: _Quote, new_id: int) -> None:
    """R-PD10: the owner got one PD-041 for ``quote``'s new pending version."""
    assert "Ana" in note.text
    assert COMPANY in note.text
    assert quote.number in note.text
    assert "S/ 15,500.00" in note.text
    assert "15 % sobre el total" in note.text
    assert "USD 4,753.35" in note.text
    assert [button.title for button in note.buttons] == [
        texts_es.PARTNER.text(texts_es.DETAIL_BUTTON),
        texts_es.PARTNER.text(texts_es.APPROVE_BUTTON),
        texts_es.PARTNER.text(texts_es.RETURN_BUTTON),
        texts_es.PARTNER.text(texts_es.REJECT_BUTTON),
    ]
    assert all(button.id.startswith(ids.OWNER_PREFIX) for button in note.buttons)
    assert all(button.id.endswith(f"_{new_id}") for button in note.buttons)


async def test_hand_edit_after_approval_drops_the_approval(db_pool: Pool, tmp_path: Path) -> None:
    """R-PD10: a hand edit after approval makes a pending version, notifies the owner and sends nothing."""
    assert approval.OWNER_PREFIX == ids.OWNER_PREFIX
    edited = await _edited_setup(db_pool, tmp_path)
    quote = edited.quote

    replies = await _press(edited.owner, f"ven_send_{quote.id}")

    ve040 = next(reply for reply in replies if reply.rule_id == "VE-040")
    assert "Enviar así" not in [button.title for button in ve040.buttons]
    assert edited.fakes.mail.sent == []
    await _assert_split(db_pool, quote, edited.file_id, edited.old_digest, edited.old_terms)

    new_id = (await _versions(db_pool, quote.id))[1][0]
    [note] = await _outbox(db_pool, OWNER, texts_es.ASK_APPROVAL)
    _assert_owner_notice(note, quote, new_id)


@pytest.mark.parametrize("button_id", ["pdf", "card", "keep"])
async def test_hand_edit_then_other_writes_split(db_pool: Pool, tmp_path: Path, button_id: str) -> None:
    """R-PD10: Ver PDF, the card and keep after a hand edit each split and send the owner one PD-041."""
    edited = await _edited_setup(db_pool, tmp_path)

    replies = await _press(edited.owner, f"ven_{button_id}_{edited.quote.id}")

    assert [one.rule_id for one in replies] == ["PD-041", "VE-090"]
    assert edited.fakes.mail.sent == []
    await _assert_split(db_pool, edited.quote, edited.file_id, edited.old_digest, edited.old_terms)

    new_id = (await _versions(db_pool, edited.quote.id))[1][0]
    [note] = await _outbox(db_pool, OWNER, texts_es.ASK_APPROVAL)
    _assert_owner_notice(note, edited.quote, new_id)

    await _press(edited.owner, f"ven_{button_id}_{edited.quote.id}")

    assert len(await _outbox(db_pool, OWNER, texts_es.ASK_APPROVAL)) == 1
    assert len(await _versions(db_pool, edited.quote.id)) == 2
    assert edited.fakes.mail.sent == []


async def test_a_second_press_makes_no_third_version(db_pool: Pool, tmp_path: Path) -> None:
    """R-PD10: once the version waits for approval, a second Enviar is refused and splits nothing."""
    edited = await _edited_setup(db_pool, tmp_path)
    await _press(edited.owner, f"ven_send_{edited.quote.id}")

    replies = await _press(edited.owner, f"ven_send_{edited.quote.id}")

    assert [one.rule_id for one in replies] == ["VE-544"]
    assert len(await _versions(db_pool, edited.quote.id)) == 2
    assert edited.fakes.mail.sent == []


async def test_a_hand_edit_on_a_pending_version_is_not_taken(db_pool: Pool, tmp_path: Path) -> None:
    """R-PD10: a guarded version that waits for approval takes no hand edit (VE-545)."""
    fakes, owner, quote = await _setup(db_pool, tmp_path)
    file_id, _ = await _write_file(db_pool, owner, quote.id)
    async with db_pool.connection() as conn:
        assert await sales_api.move(conn, quote.version_id, "approved", "pending_approval")
        await conn.commit()
    _edit_file(fakes.sheet, file_id)

    await _press(owner, f"ven_card_{quote.id}")

    versions = await _versions(db_pool, quote.id)
    assert len(versions) == 1
    (only,) = versions
    assert only[2] == "pending_approval"
    assert await _lines(db_pool, only[0]) == [
        (Decimal("3"), "Mantel ejemplo", Decimal("3100"), Decimal("950.67"))
    ]
    assert fakes.mail.sent == []


async def test_unguarded_hand_edit_still_offers_enviar_asi(db_pool: Pool, tmp_path: Path) -> None:
    """R-PD10: an unguarded quotation keeps VE-040 with "Enviar así" and drops no approval."""
    fakes, owner, quote = await _setup(db_pool, tmp_path)
    file_id, _ = await _write_file(db_pool, owner, quote.id)
    await _sql(db_pool, "UPDATE sales_quotes SET operation_id = NULL WHERE id = %s", (quote.id,))
    _edit_file(fakes.sheet, file_id)

    replies = await _press(owner, f"ven_send_{quote.id}")

    assert [reply.rule_id for reply in replies] == ["VE-040"]
    assert "Enviar así" in [button.title for button in replies[0].buttons]
    assert await _outbox(db_pool, OWNER, texts_es.ASK_APPROVAL) == []
    assert await _sql(db_pool, "SELECT count(*) FROM sales_versions WHERE quote_id = %s", (quote.id,)) == [
        (1,)
    ]


async def test_partner_off_still_splits_and_says_it_waits(db_pool: Pool, tmp_path: Path) -> None:
    """R-PD10: without the partner module the split still happens, VE-545 says it waits, no PD-041."""
    company_id, customer_id = await _seed(db_pool)
    fakes = _Fakes(FakeMail(), FakeFolders(OPERATIONS), FakeSheet(), FakeSunat({}, {}))
    fakes.folders.add_top_folder(OPERATIONS_FOLDER)
    owner = _open_chat(db_pool, tmp_path / "owner", OWNER, fakes, partner=False)
    ana_chat = _open_chat(db_pool, tmp_path / "ana", "ana", fakes, partner=False)
    quote = await _approved(db_pool, ana_chat, company_id, customer_id)
    file_id, old_digest = await _write_file(db_pool, owner, quote.id)
    old_terms = (await _sql(db_pool, "SELECT terms FROM sales_versions WHERE id = %s", (quote.version_id,)))[
        0
    ][0]
    _edit_file(fakes.sheet, file_id)

    replies = await _press(owner, f"ven_send_{quote.id}")

    assert [one.rule_id for one in replies] == ["VE-545"]
    assert await _outbox(db_pool, OWNER, texts_es.ASK_APPROVAL) == []
    assert fakes.mail.sent == []
    await _assert_split(db_pool, quote, file_id, old_digest, old_terms)


async def test_failure_after_the_split_keeps_it_committed(
    db_pool: Pool, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """R-PD10: when the owner notice fails, the split is committed and the approved version is intact."""
    edited = await _edited_setup(db_pool, tmp_path)

    async def broken(conn: AsyncConnection[Any], quote_id: int, rate: Decimal | None) -> approval.OwnerNotice:
        raise LookupError(f"notice down for {quote_id}")

    monkeypatch.setattr(approval, "owner_notice", broken)

    await _press(edited.owner, f"ven_send_{edited.quote.id}")

    versions = await _versions(db_pool, edited.quote.id)
    assert len(versions) == 2
    old, new = versions
    await _assert_approved_intact(db_pool, old, edited.file_id, edited.old_digest, edited.old_terms)
    await _assert_new_pending(db_pool, new, edited.file_id)
    assert await _outbox(db_pool, OWNER, texts_es.ASK_APPROVAL) == []
    assert edited.fakes.mail.sent == []


async def test_sales_mirrors_of_the_partner_notice_match_the_partner_ids() -> None:
    """R-PD10: sales cannot import partner, so its copy of the owner prefix and PD ids must not drift."""
    assert approval.OWNER_PREFIX == ids.OWNER_PREFIX
    assert approval.APPROVAL_TEXT == texts_es.ASK_APPROVAL
    assert approval._OWNER_BUTTONS == (
        ("detail", texts_es.DETAIL_BUTTON),
        ("approve", texts_es.APPROVE_BUTTON),
        ("return", texts_es.RETURN_BUTTON),
        ("reject", texts_es.REJECT_BUTTON),
    )


async def test_reapproval_keeps_each_line_markup(db_pool: Pool, tmp_path: Path) -> None:
    """R-PD7: a hand-edited per_line quotation keeps both markups and re-approves at cost/rate."""
    company_id, customer_id = await _seed(db_pool)
    fakes = _Fakes(FakeMail(), FakeFolders(OPERATIONS), FakeSheet(), FakeSunat({}, {}))
    fakes.folders.add_top_folder(OPERATIONS_FOLDER)
    owner = _open_chat(db_pool, tmp_path / "owner", OWNER, fakes)
    ana_chat = _open_chat(db_pool, tmp_path / "ana", "ana", fakes)
    quote = await _approved_per_line(db_pool, ana_chat, company_id, customer_id)

    approved = await _press(owner, f"{ids.OWNER_PREFIX}approve_{quote.version_id}")
    assert texts_es.APPROVED_OWNER in [reply.rule_id for reply in approved]

    file_id, _ = await _write_file(db_pool, owner, quote.id)
    _edit_file(fakes.sheet, file_id)
    split = await _press(owner, f"ven_send_{quote.id}")
    assert texts_es.ASK_APPROVAL in [reply.rule_id for reply in split]

    versions = await _versions(db_pool, quote.id)
    assert len(versions) == 2
    new_id = versions[1][0]
    assert await _sql(
        db_pool, "SELECT markup_pct FROM sales_lines WHERE version_id = %s ORDER BY position", (new_id,)
    ) == [(Decimal("15.0"),), (Decimal("20.0"),)]

    reapproved = await _press(owner, f"{ids.OWNER_PREFIX}approve_{new_id}")
    assert texts_es.APPROVED_OWNER in [reply.rule_id for reply in reapproved]

    assert await _sql(
        db_pool, "SELECT markup_pct FROM sales_lines WHERE version_id = %s ORDER BY position", (new_id,)
    ) == [(Decimal("15.0"),), (Decimal("20.0"),)]
    expected = [
        margin.unit_price_usd(Decimal("3100"), Decimal("15"), EXCHANGE_RATE),
        margin.unit_price_usd(Decimal("20"), Decimal("20"), EXCHANGE_RATE),
    ]
    assert await _sql(
        db_pool, "SELECT price FROM sales_lines WHERE version_id = %s ORDER BY position", (new_id,)
    ) == [(price,) for price in expected]
    assert await _sql(db_pool, "SELECT state FROM sales_versions WHERE id = %s", (new_id,)) == [("approved",)]


@pytest.mark.parametrize("change", ["delete", "reorder"])
async def test_a_deleted_or_reordered_row_keeps_each_lines_cost_and_markup(
    db_pool: Pool, tmp_path: Path, change: str
) -> None:
    """R-PD10, R-PD7: each line follows its text when a sheet row is deleted or reordered."""
    company_id, customer_id = await _seed(db_pool)
    fakes = _Fakes(FakeMail(), FakeFolders(OPERATIONS), FakeSheet(), FakeSunat({}, {}))
    fakes.folders.add_top_folder(OPERATIONS_FOLDER)
    owner = _open_chat(db_pool, tmp_path / "owner", OWNER, fakes)
    ana_chat = _open_chat(db_pool, tmp_path / "ana", "ana", fakes)
    quote = await _approved_per_line(db_pool, ana_chat, company_id, customer_id)
    approved = await _press(owner, f"{ids.OWNER_PREFIX}approve_{quote.version_id}")
    assert texts_es.APPROVED_OWNER in [reply.rule_id for reply in approved]

    file_id, _ = await _write_file(db_pool, owner, quote.id)
    rows = fakes.sheet.named[(file_id, proforma.LINES)]
    if change == "delete":
        del rows[0]
    else:
        rows[0], rows[1] = rows[1], rows[0]
    split = await _press(owner, f"ven_send_{quote.id}")
    assert texts_es.ASK_APPROVAL in [reply.rule_id for reply in split]

    versions = await _versions(db_pool, quote.id)
    assert len(versions) == 2
    new_id = versions[1][0]
    servilleta = ("Servilleta ejemplo", Decimal("20"), Decimal("20"))
    mantel = ("Mantel ejemplo", Decimal("3100"), Decimal("15"))
    expected = [servilleta] if change == "delete" else [servilleta, mantel]
    stored = await _sql(
        db_pool,
        "SELECT text, cost_pen, markup_pct FROM sales_lines WHERE version_id = %s ORDER BY position",
        (new_id,),
    )
    assert stored == expected


async def test_a_row_added_by_hand_makes_approval_refuse(db_pool: Pool, tmp_path: Path) -> None:
    """R-PD10, R-PD8: a hand-added row has no cost, so Aprobar answers PD-028 and approves nothing."""
    company_id, customer_id = await _seed(db_pool)
    fakes = _Fakes(FakeMail(), FakeFolders(OPERATIONS), FakeSheet(), FakeSunat({}, {}))
    fakes.folders.add_top_folder(OPERATIONS_FOLDER)
    owner = _open_chat(db_pool, tmp_path / "owner", OWNER, fakes)
    ana_chat = _open_chat(db_pool, tmp_path / "ana", "ana", fakes)
    quote = await _approved_per_line(db_pool, ana_chat, company_id, customer_id)
    approved = await _press(owner, f"{ids.OWNER_PREFIX}approve_{quote.version_id}")
    assert texts_es.APPROVED_OWNER in [reply.rule_id for reply in approved]

    file_id, _ = await _write_file(db_pool, owner, quote.id)
    rows = fakes.sheet.named[(file_id, proforma.LINES)]
    rows[2] = [Decimal("1"), "caja", "Producto nuevo", Decimal("20"), Decimal("20")]
    split = await _press(owner, f"ven_send_{quote.id}")
    assert texts_es.ASK_APPROVAL in [reply.rule_id for reply in split]

    new_id = (await _versions(db_pool, quote.id))[1][0]
    refused = await _press(owner, f"{ids.OWNER_PREFIX}approve_{new_id}")

    assert [reply.rule_id for reply in refused] == [texts_es.NOTHING_TO_SUBMIT]
    assert await _sql(
        db_pool, "SELECT state, rate, approved_by FROM sales_versions WHERE id = %s", (new_id,)
    ) == [("pending_approval", None, None)]
    assert await _outbox(db_pool, "ana", texts_es.APPROVED_PARTNER) == []
