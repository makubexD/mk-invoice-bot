"""[Aprobar] and [Rechazar] on a pending claim, with the real catalog and expenses (R-U13, R-U14).

The owner ``o`` decides; ``marta`` is the sender. Drive and the sheet are the expenses fakes.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest
import pytest_asyncio

from integration.catalog_chat import (
    DB_CHATTER,
    DB_PERSON,
    OWNER,
    CatalogChat,
    Channel,
    clean_catalog_chat,  # noqa: F401  autouse once imported
)
from integration.catalog_db import COMPANY_RUC, catalog_fake_sunat
from integration.expenses_db import clear_expenses
from integration.expenses_fakes import SETTINGS, FakeFolders, FakeMedia, FakeSheet
from integration.purchases_chat import BANK
from invoicebot.kernel.registry import ReadReceipt
from invoicebot.kernel.store import db_now, grant
from invoicebot.kernel.wiring import ModuleDeps
from invoicebot.modules import AVAILABLE
from invoicebot.modules.receipts import claims
from invoicebot.modules.receipts.screens import REASON_MAX
from invoicebot.store.db import Pool

pytestmark = pytest.mark.asyncio(loop_scope="session")

_RUC = "20000000001"


@pytest_asyncio.fixture(loop_scope="session", autouse=True)
async def clean_money(db_pool: Pool) -> AsyncIterator[None]:
    """No claims or expenses before or after."""
    async with db_pool.connection() as conn:
        await clear_expenses(conn)
    yield
    async with db_pool.connection() as conn:
        await clear_expenses(conn)


class _World:
    """The fakes one test's approval writes into, and the chat that presses."""

    def __init__(
        self, pool: Pool, tmp_path: Path, sender: str = OWNER, channel: Channel = "telegram"
    ) -> None:
        self.pool = pool
        self.tmp_path = tmp_path
        self.folders = FakeFolders()
        self.sheet = FakeSheet()
        self.released: list[int] = []
        self.fail_release_of: int | None = None
        self.folders.add_top_folder(SETTINGS["facturas_folder_id"])
        deps = ModuleDeps(
            sunat=catalog_fake_sunat(),
            company_ruc=COMPANY_RUC,
            folders=self.folders,
            sheets=self.sheet,
            media=FakeMedia(),
            data_dir=tmp_path,
            receipt_release=self._release,
        )
        factories = {name: AVAILABLE[name] for name in ("catalog", "expenses", "receipts")}
        self._factories = factories
        self._deps = deps
        self.chat = self._chat(channel, sender)

    def _chat(self, channel: Channel, sender: str) -> CatalogChat:
        chat = CatalogChat(
            self.pool, self.tmp_path, channel, factories=self._factories, deps=self._deps, sender=sender
        )
        chat.erp_modules = {"expenses": SETTINGS, "receipts": {}, "bank": BANK}
        return chat

    def owner_chat(self, channel: Channel) -> CatalogChat:
        """A second chat, the owner's, over the same fakes."""
        return self._chat(channel, OWNER)

    async def _release(self, conn: Any, invoice_id: int) -> None:
        if invoice_id == self.fail_release_of:
            raise LookupError(invoice_id)
        self.released.append(invoice_id)

    async def claim(self, invoice_id: int, *, numero: str = "1", paid: bool = True) -> int:
        """A pending claim of ``marta`` with its kept file."""
        name = f"{invoice_id}.jpg"
        (self.tmp_path / "receipts").mkdir(exist_ok=True)
        (self.tmp_path / "receipts" / name).write_bytes(b"synthetic")
        receipt = ReadReceipt(
            invoice_id=invoice_id,
            sender=DB_PERSON,
            ruc=_RUC,
            tipo="01",
            serie="F001",
            numero=numero,
            vendor="CAJAS EJEMPLO S.A.C.",
            total=Decimal("45.00"),
            currency="PEN",
            sha256=f"digest-{invoice_id}",
            file_name=name,
            mime="image/jpeg",
            seen_in_capture=False,
        )
        await self.chat.ready()
        async with self.pool.connection() as conn:
            await claims.add(conn, receipt)
            cur = await conn.execute("SELECT id FROM receipts_claims WHERE invoice_id = %s", (invoice_id,))
            row = await cur.fetchone()
            assert row is not None
            await claims.set_paid(conn, int(row[0]), paid)
            await claims.submit(conn, int(row[0]), "Cinta")
        return int(row[0])

    async def approve(self, claim_id: int) -> list[str | None]:
        """Press [Aprobar] and the first category; return the rule ids of the answers."""
        replies = await self.chat.press(f"rc_ok_{claim_id}")
        categories = [b.id for sent in replies for b in sent.buttons if b.id.startswith("rc_cat_")]
        assert categories, [sent.rule_id for sent in replies]
        return [sent.rule_id for sent in await self.chat.press(categories[0])]

    async def rows(self, sql: str, params: tuple[object, ...] | None = None) -> list[tuple[Any, ...]]:
        async with self.pool.connection() as conn:
            cur = await conn.execute(sql, params)  # type: ignore[arg-type]  # fixed test queries
            return await cur.fetchall()


async def test_approval_makes_an_expense_with_the_document_and_no_payment(
    db_pool: Pool, tmp_path: Path
) -> None:
    """R-U13: folder, invoice file, history line; nothing paid and no book row; the sender is told."""
    world = _World(db_pool, tmp_path)
    claim_id = await world.claim(1)

    answers = await world.approve(claim_id)

    assert answers == ["RC-017", "RC-019"]
    assert await world.rows("SELECT state, expense_id IS NOT NULL FROM receipts_claims") == [
        ("approved", True)
    ]
    assert await world.rows("SELECT folder_id IS NOT NULL FROM expenses_expenses") == [(True,)]
    assert await world.rows("SELECT kind FROM expenses_documents") == [("invoice",)]
    assert await world.rows("SELECT count(*) FROM expenses_payments") == [(0,)]
    assert await world.rows("SELECT count(*) FROM expenses_book_rows") == [(0,)]
    [(history,)] = await world.rows(
        "SELECT string_agg(detail::text, ' ') FROM k_audit WHERE module = 'expenses'"
    )
    assert "Por reembolsar a Marta" in history
    again = await world.chat.press(f"rc_ok_{claim_id}")
    assert [sent.rule_id for sent in again] == ["RC-008"]


async def test_approval_of_a_claim_not_paid_by_the_sender_closes_it(db_pool: Pool, tmp_path: Path) -> None:
    """R-U18: an ordinary expense with no repayment mark."""
    world = _World(db_pool, tmp_path)
    claim_id = await world.claim(1, paid=False)

    assert await world.approve(claim_id) == ["RC-018", "RC-020"]
    assert await world.rows("SELECT state FROM receipts_claims") == [("closed",)]


async def test_the_vendor_is_added_once_and_then_reused(db_pool: Pool, tmp_path: Path) -> None:
    """R-U13: one vendor per RUC."""
    world = _World(db_pool, tmp_path)
    first = await world.claim(1, numero="1")
    second = await world.claim(2, numero="2")

    await world.approve(first)
    await world.approve(second)

    assert await world.rows("SELECT count(DISTINCT party_id), count(*) FROM expenses_expenses") == [(1, 2)]
    assert await world.rows("SELECT count(*) FROM catalog_parties WHERE ruc = '20000000001'") == [(1,)]


async def test_a_document_already_on_an_expense_cannot_be_approved(db_pool: Pool, tmp_path: Path) -> None:
    """R-U17: with the first claim gone, the expense itself still refuses it."""
    world = _World(db_pool, tmp_path)
    await world.approve(await world.claim(1))
    async with db_pool.connection() as conn:
        await conn.execute("DELETE FROM receipts_claims")
    second = await world.claim(2)

    assert await world.approve(second) == ["RC-016"]
    assert await world.rows("SELECT count(*) FROM expenses_expenses") == [(1,)]
    assert await world.rows("SELECT state FROM receipts_claims") == [("pending",)]


async def test_a_storage_failure_leaves_the_claim_pending(db_pool: Pool, tmp_path: Path) -> None:
    """R-U13: RC-031 and nothing recorded."""
    world = _World(db_pool, tmp_path)
    claim_id = await world.claim(1)
    world.folders.fail("put_file", times=3)

    assert await world.approve(claim_id) == ["RC-031"]
    assert await world.rows("SELECT state FROM receipts_claims") == [("pending",)]
    assert await world.rows("SELECT count(*) FROM expenses_expenses") == [(0,)]


async def test_a_database_admin_cannot_approve(db_pool: Pool, tmp_path: Path) -> None:
    """E-D491: only the owner and config admins decide."""
    world = _World(db_pool, tmp_path, sender=DB_CHATTER)
    claim_id = await world.claim(1)
    person = await world.chat.ready()
    async with db_pool.connection() as conn:
        for area in ("admin", "recibos"):
            await grant(conn, person, area, OWNER, await db_now(conn))

    replies = await world.chat.press(f"rc_ok_{claim_id}")

    assert [sent.rule_id for sent in replies] == ["RC-008"]


@pytest.mark.parametrize(("typed", "told"), [("No es del trabajo", "No es del trabajo"), (None, "")])
async def test_rejection_frees_the_document_and_tells_the_sender(
    db_pool: Pool, tmp_path: Path, typed: str | None, told: str
) -> None:
    """R-U14: a short reason that may be skipped; nothing is filed."""
    world = _World(db_pool, tmp_path)
    claim_id = await world.claim(1)
    asked = await world.chat.press(f"rc_no_{claim_id}")
    assert [sent.rule_id for sent in asked] == ["RC-021"]

    if typed is None:
        replies = await world.chat.press(f"rc_noreason_{claim_id}")
    else:
        replies = await world.chat.send(typed)

    assert [sent.rule_id for sent in replies] == ["RC-024", "RC-023"]
    assert told in replies[1].text
    assert world.released == [1]
    assert await world.rows("SELECT state FROM receipts_claims") == [("rejected",)]
    assert await world.rows("SELECT count(*) FROM expenses_expenses") == [(0,)]


async def test_a_document_already_approved_cannot_be_approved_again(db_pool: Pool, tmp_path: Path) -> None:
    """R-U17: the second card of one document is refused at [Aprobar] and at the category."""
    world = _World(db_pool, tmp_path)
    first = await world.claim(1, numero="7")
    second = await world.claim(2, numero="7")
    offered = await world.chat.press(f"rc_ok_{second}")
    category = next(b.id for sent in offered for b in sent.buttons if b.id.startswith("rc_cat_"))
    await world.approve(first)

    at_button = await world.chat.press(f"rc_ok_{second}")
    at_category = await world.chat.press(category)

    assert [sent.rule_id for sent in at_button] == ["RC-016"]
    assert [sent.rule_id for sent in at_category] == ["RC-016"]
    assert await world.rows("SELECT count(*) FROM expenses_expenses") == [(1,)]


async def test_a_photo_invoice_keeps_its_extension(db_pool: Pool, tmp_path: Path) -> None:
    """E-D494: a photo is not named as a PDF."""
    world = _World(db_pool, tmp_path)
    await world.approve(await world.claim(1))

    assert await world.rows("SELECT file_name FROM expenses_documents") == [("Factura_F001-1.jpg",)]


async def test_more_categories_pages_the_list(db_pool: Pool, tmp_path: Path) -> None:
    """R-U13: a list holds eight categories and "Más categorías", which brings the next ones."""
    world = _World(db_pool, tmp_path)
    claim_id = await world.claim(1)

    [first] = await world.chat.press(f"rc_ok_{claim_id}")
    assert len(first.buttons) == 10
    more = next(b.id for b in first.buttons if b.title == "Más categorías")
    [second] = await world.chat.press(more)
    answers = await world.chat.press(second.buttons[0].id)

    assert second.buttons[0].id not in [b.id for b in first.buttons]
    assert [sent.rule_id for sent in answers] == ["RC-017", "RC-019"]


async def test_approving_with_no_categories_says_so_and_keeps_the_claim_pending(
    db_pool: Pool, tmp_path: Path
) -> None:
    """R-U13, RC-042: no expense category gives a hint, not a question with no buttons; claim stays open."""
    world = _World(db_pool, tmp_path)
    claim_id = await world.claim(1)
    hide = (
        "UPDATE catalog_categories SET hidden_at = now() WHERE hidden_at IS NULL AND group_id IN "
        "(SELECT id FROM catalog_groups WHERE purpose IN ('expenses', 'catalog'))"
    )
    ids: list[int] = []
    try:
        async with db_pool.connection() as conn:
            hidden = await conn.execute(hide + " RETURNING id")
            ids += [row[0] for row in await hidden.fetchall()]
        assert ids

        [reply] = await world.chat.press(f"rc_ok_{claim_id}")

        assert (reply.rule_id, reply.buttons) == ("RC-042", ())
        assert await world.rows("SELECT state, expense_id IS NULL FROM receipts_claims") == [
            ("pending", True)
        ]
    finally:
        async with db_pool.connection() as conn:
            await conn.execute("UPDATE catalog_categories SET hidden_at = NULL WHERE id = ANY(%s)", (ids,))

    assert await world.approve(claim_id) == ["RC-017", "RC-019"]


async def test_buttons_of_a_rejected_claim_do_nothing_when_pressed_again(
    db_pool: Pool, tmp_path: Path
) -> None:
    """R-U14, E-D491: after a rejection every old button answers RC-008 and changes nothing."""
    world = _World(db_pool, tmp_path)
    claim_id = await world.claim(1)
    await world.chat.press(f"rc_no_{claim_id}")
    await world.chat.press(f"rc_noreason_{claim_id}")

    stale = [
        f"rc_ok_{claim_id}",
        f"rc_more_{claim_id}_9",
        f"rc_cat_{claim_id}_1",
        f"rc_no_{claim_id}",
        f"rc_noreason_{claim_id}",
    ]
    answers = [[sent.rule_id for sent in await world.chat.press(button)] for button in stale]

    assert answers == [["RC-008"]] * len(stale)
    assert world.released == [1]
    assert await world.rows("SELECT state FROM receipts_claims") == [("rejected",)]
    assert await world.rows("SELECT count(*) FROM expenses_expenses") == [(0,)]


async def test_a_reason_that_is_too_long_is_asked_again_and_may_still_be_skipped(
    db_pool: Pool, tmp_path: Path
) -> None:
    """R-U14: a refused line keeps the question open, with "Sin motivo" still on offer."""
    world = _World(db_pool, tmp_path)
    claim_id = await world.claim(1)
    await world.chat.press(f"rc_no_{claim_id}")

    again = await world.chat.send("x" * (REASON_MAX + 1))

    assert [sent.rule_id for sent in again] == ["RC-021"]
    assert [b.id for b in again[0].buttons] == [f"rc_noreason_{claim_id}", f"rc_card_{claim_id}"]
    assert await world.rows("SELECT state FROM receipts_claims") == [("pending",)]


async def test_approving_while_the_rejection_question_is_open_drops_the_question(
    db_pool: Pool, tmp_path: Path
) -> None:
    """R-U13, R-U14: a wrong turn (Rechazar, then Aprobar): the next typed line rejects nothing."""
    world = _World(db_pool, tmp_path)
    claim_id = await world.claim(1)
    await world.chat.press(f"rc_no_{claim_id}")
    assert await world.approve(claim_id) == ["RC-017", "RC-019"]

    await world.chat.send("No es del trabajo")

    assert await world.rows("SELECT state FROM receipts_claims") == [("approved",)]
    assert world.released == []


async def test_a_rejected_document_sent_again_can_be_approved(db_pool: Pool, tmp_path: Path) -> None:
    """R-U14, E-D495: reject, the sender sends it again, the second claim is approved; one expense."""
    world = _World(db_pool, tmp_path)
    first = await world.claim(1)
    await world.chat.press(f"rc_no_{first}")
    await world.chat.press(f"rc_noreason_{first}")
    second = await world.claim(2)

    assert await world.approve(second) == ["RC-017", "RC-019"]

    assert await world.rows("SELECT id, state FROM receipts_claims ORDER BY id") == [
        (first, "rejected"),
        (second, "approved"),
    ]
    assert await world.rows("SELECT count(*) FROM expenses_expenses") == [(1,)]


async def test_a_cancel_command_drops_the_open_rejection_question(db_pool: Pool, tmp_path: Path) -> None:
    """R-U14: /cancelar while the reason is asked: the next line is not taken as the reason."""
    world = _World(db_pool, tmp_path)
    claim_id = await world.claim(1)
    await world.chat.press(f"rc_no_{claim_id}")

    await world.chat.send("/cancelar")
    await world.chat.send("hola")

    assert await world.rows("SELECT state FROM receipts_claims") == [("pending",)]


async def test_aprobar_after_rechazar_drops_the_question_before_the_category_is_picked(
    db_pool: Pool, tmp_path: Path
) -> None:
    """R-U13, R-U14: Rechazar, then Aprobar: a line typed at the category list rejects nothing."""
    world = _World(db_pool, tmp_path)
    claim_id = await world.claim(1)
    await world.chat.press(f"rc_no_{claim_id}")
    offered = await world.chat.press(f"rc_ok_{claim_id}")
    assert [sent.rule_id for sent in offered] == ["RC-015"]

    await world.chat.send("Cajas")

    assert await world.rows("SELECT state FROM receipts_claims") == [("pending",)]
    assert world.released == []


async def test_a_category_that_cannot_be_saved_still_drops_the_question(
    db_pool: Pool, tmp_path: Path
) -> None:
    """R-U13, R-U14: the approval fails on storage: a line typed afterwards rejects nothing."""
    world = _World(db_pool, tmp_path)
    claim_id = await world.claim(1)
    [first] = await world.chat.press(f"rc_ok_{claim_id}")
    await world.chat.press(f"rc_no_{claim_id}")
    world.folders.fail("put_file", times=3)
    failed = await world.chat.press(first.buttons[0].id)
    assert [sent.rule_id for sent in failed] == ["RC-031"]

    await world.chat.send("Cajas")

    assert await world.rows("SELECT state FROM receipts_claims") == [("pending",)]
    assert world.released == []


async def test_aprobar_on_another_claim_keeps_the_rejection_question(db_pool: Pool, tmp_path: Path) -> None:
    """R-U14: approving one card leaves the question about another, whose reason still rejects it."""
    world = _World(db_pool, tmp_path)
    first = await world.claim(1)
    second = await world.claim(2)
    await world.chat.press(f"rc_no_{first}")
    await world.chat.press(f"rc_ok_{second}")

    await world.chat.send("Duplicado")

    assert await world.rows("SELECT id, state FROM receipts_claims ORDER BY id") == [
        (first, "rejected"),
        (second, "pending"),
    ]


async def test_more_categories_after_rechazar_drops_the_question(db_pool: Pool, tmp_path: Path) -> None:
    """R-U13, R-U14: Rechazar, then "Más categorías" on the earlier list: a typed line rejects nothing."""
    world = _World(db_pool, tmp_path)
    claim_id = await world.claim(1)
    [first] = await world.chat.press(f"rc_ok_{claim_id}")
    await world.chat.press(f"rc_no_{claim_id}")
    await world.chat.press(first.buttons[-1].id)

    await world.chat.send("Cajas")

    assert await world.rows("SELECT state FROM receipts_claims") == [("pending",)]
