"""A new proforma version for a confirmed container (R-E20), against real Postgres."""

from __future__ import annotations

from decimal import Decimal
from pathlib import Path

import pytest

from integration.catalog_chat import (
    DB_CHATTER,
    OWNER,
    CatalogChat,
    Replies,
    Sent,
    clean_catalog_chat,  # noqa: F401  autouse once imported
)
from integration.exports_chat import (
    accepted_quote,
    clean_exports,  # noqa: F401  autouse once imported
    exports_chat,
)
from integration.purchases_chat import clean_purchases  # noqa: F401  autouse once imported
from invoicebot.kernel import store
from invoicebot.modules.exports import documents, records
from invoicebot.modules.exports.audit import By
from invoicebot.modules.sales import api as sales_api
from invoicebot.modules.sales import records as sales_records
from invoicebot.store.db import Pool

pytestmark = pytest.mark.asyncio(loop_scope="session")

_NUMBER = "COT-2027-001"


def _one(replies: Replies, text_id: str) -> Sent:
    [message] = [reply for reply in replies if reply.rule_id == text_id]
    return message


def _titles(message: Sent) -> list[str]:
    return [b.title for b in message.buttons]


async def _operation(pool: Pool, chat: CatalogChat) -> tuple[int, int]:
    quote_id = await accepted_quote(pool, _NUMBER)
    await chat.press(f"emb_ok_{quote_id}")
    async with pool.connection() as conn:
        operation = await records.live_operation(conn, quote_id)
    assert operation is not None
    return operation.id, quote_id


async def _draft(pool: Pool, quote_id: int, *lines: sales_records.Line, pdf: str | None = "pdf-new") -> None:
    """Ventas' next version with ``lines`` (kept when none) and, unless None, its PDF."""
    async with pool.connection() as conn, conn.transaction():
        by = sales_api.By("ana", await store.db_now(conn))
        quote = await sales_records.get_quote(conn, quote_id, lock=True)
        assert quote is not None
        await sales_records.new_version(conn, by, quote)
        quote = await sales_records.get_quote(conn, quote_id)
        assert quote is not None
        if lines:
            await sales_records.replace_lines(conn, by, quote, lines)
        if pdf is not None:
            await sales_records.set_pdf(conn, quote, pdf, "v.pdf", stale=False)


def _line(text: str, quantity: int, price: int) -> sales_records.Line:
    return sales_records.Line(text, Decimal(quantity), price=Decimal(price))


async def _sale(pool: Pool, quote_id: int) -> sales_api.Sale:
    async with pool.connection() as conn:
        sale = await sales_api.sale(conn, quote_id)
    assert sale is not None
    return sale


async def test_version_without_pdf_is_not_offered(db_pool: Pool, tmp_path: Path) -> None:
    """R-E20: "Usar" needs the newer version's PDF."""
    chat = exports_chat(db_pool, tmp_path, "telegram")
    operation_id, quote_id = await _operation(db_pool, chat)
    await _draft(db_pool, quote_id, pdf=None)

    card = _one(await chat.press(f"emb_open_{operation_id}"), "EM-011")

    assert "Usar v2" not in _titles(card)


async def test_draft_edited_after_its_pdf_waits_for_a_new_one(db_pool: Pool, tmp_path: Path) -> None:
    """R-E20: a PDF older than the draft's last change is neither offered nor adopted."""
    chat = exports_chat(db_pool, tmp_path, "telegram")
    operation_id, quote_id = await _operation(db_pool, chat)
    await _draft(db_pool, quote_id)
    async with db_pool.connection() as conn, conn.transaction():
        by = sales_api.By("ana", await store.db_now(conn))
        quote = await sales_records.get_quote(conn, quote_id, lock=True)
        assert quote is not None
        await sales_records.set_terms(conn, by, quote, "Otro pago")

    card = _one(await chat.press(f"emb_open_{operation_id}"), "EM-011")
    await chat.press(f"emb_adopt_{operation_id}_2")

    assert "Usar v2" not in _titles(card)
    assert (await _sale(db_pool, quote_id)).agreed_version == 1
    async with db_pool.connection() as conn, conn.transaction():
        quote = await sales_records.get_quote(conn, quote_id, lock=True)
        assert quote is not None
        await sales_records.set_pdf(conn, quote, "pdf-again", "v.pdf", stale=False)
    card = _one(await chat.press(f"emb_open_{operation_id}"), "EM-011")
    assert "Usar v2" in _titles(card)


async def test_use_lists_added_removed_and_changed_lines(db_pool: Pool, tmp_path: Path) -> None:
    """R-E20: EM-031 says what changed and both totals."""
    chat = exports_chat(db_pool, tmp_path, "telegram")
    operation_id, quote_id = await _operation(db_pool, chat)
    await _draft(db_pool, quote_id, _line("Agua Ejemplo", 2, 1000), _line("Jugo Ejemplo", 3, 10))

    shown = _one(await chat.press(f"emb_use_{operation_id}"), "EM-031")
    await chat.press(f"emb_adopt_{operation_id}_2")
    await _draft(db_pool, quote_id, _line("Jugo Ejemplo", 3, 10), _line("Té Ejemplo", 1, 5))
    again = _one(await chat.press(f"emb_use_{operation_id}"), "EM-031")

    assert "v2: 5 cajas" in shown.text
    assert "2,030" in shown.text
    assert "1,000" in shown.text
    assert "Agua Ejemplo: 1 × " in shown.text
    assert " → 2 × " in shown.text
    assert "+ Jugo Ejemplo: 3 × " in shown.text
    assert "- Agua Ejemplo: 2 × " in again.text
    assert "+ Té Ejemplo: 1 × " in again.text
    assert "Jugo" not in again.text
    assert "Usar" in _titles(shown)


async def test_adopting_twice_is_harmless_and_freezes_the_version(db_pool: Pool, tmp_path: Path) -> None:
    """R-E20: the adopted version is the agreed one, with the forwarder's text, and never edited."""
    chat = exports_chat(db_pool, tmp_path, "telegram")
    operation_id, quote_id = await _operation(db_pool, chat)
    await _draft(db_pool, quote_id)

    first = _one(await chat.press(f"emb_adopt_{operation_id}_2"), "EM-032")
    second = await chat.press(f"emb_adopt_{operation_id}_2")

    assert "adjuntamos la proforma v2" in first.text
    assert "https://drive.google.com/file/d/pdf-new/view" in first.text
    _one(second, "EM-011")
    assert (await _sale(db_pool, quote_id)).agreed_version == 2
    async with db_pool.connection() as conn:
        assert not await sales_records.editable(conn, quote_id)


async def test_discard_keeps_the_agreed_version_and_the_number_is_not_reused(
    db_pool: Pool, tmp_path: Path
) -> None:
    """R-E20: a discarded draft's number is not used again."""
    chat = exports_chat(db_pool, tmp_path, "telegram")
    operation_id, quote_id = await _operation(db_pool, chat)
    await _draft(db_pool, quote_id)

    more = _one(await chat.press(f"emb_more_{operation_id}"), "EM-109")
    card = _one(await chat.press(f"emb_discard_{operation_id}_2"), "EM-011")
    asked = _one(await chat.press(f"emb_change_{operation_id}"), "EM-030")

    assert "Descartar versión" in _titles(more)
    change = next(b for b in more.buttons if b.title == "Cambiar proforma")
    assert change.id == sales_api.card_button(quote_id, "x").id
    assert "Usar v2" not in _titles(card)
    sale = await _sale(db_pool, quote_id)
    assert (sale.agreed_version, sale.current_version) == (1, 1)
    assert "v1" in asked.text
    assert "v3" in asked.text
    assert _titles(asked) == ["Crear v3", "Cancelar", "Volver"]


async def test_cancel_with_a_pending_draft_leaves_a_draft_quotation(db_pool: Pool, tmp_path: Path) -> None:
    """R-E20: the pending draft is kept and the quotation goes to "Borrador"."""
    chat = exports_chat(db_pool, tmp_path, "telegram")
    operation_id, quote_id = await _operation(db_pool, chat)
    await _draft(db_pool, quote_id)

    await chat.press(f"emb_drop_{operation_id}")

    sale = await _sale(db_pool, quote_id)
    assert (sale.state, sale.current_version, sale.agreed_version) == ("draft", 2, None)


@pytest.mark.parametrize("days_ago", [0, 3])
async def test_on_and_after_loading_day_a_version_is_still_adopted(
    db_pool: Pool, tmp_path: Path, days_ago: int
) -> None:
    """R-E20: the loading day closes nothing."""
    chat = exports_chat(db_pool, tmp_path, "telegram")
    operation_id, quote_id = await _operation(db_pool, chat)
    async with db_pool.connection() as conn:
        await conn.execute(
            "UPDATE exports_operations SET load_date = now()::date - %s WHERE id = %s",
            (days_ago, operation_id),
        )
    await _draft(db_pool, quote_id)

    _one(await chat.press(f"emb_adopt_{operation_id}_2"), "EM-032")


async def test_person_without_ventas_is_sent_to_ventas(db_pool: Pool, tmp_path: Path) -> None:
    """R-E2: versions are a Ventas action; others get EM-034."""
    owner = exports_chat(db_pool, tmp_path, "telegram")
    operation_id, quote_id = await _operation(db_pool, owner)
    await _draft(db_pool, quote_id)
    other = exports_chat(db_pool, tmp_path, "telegram", sender=DB_CHATTER)
    profile_id = await other.ready()
    async with db_pool.connection() as conn:
        await conn.execute("DELETE FROM k_grants WHERE profile_id = %s", (profile_id,))
        await store.grant(conn, profile_id, "embarques", OWNER, await store.db_now(conn))

    replies = await other.press(f"emb_adopt_{operation_id}_2")

    _one(replies, "EM-034")
    assert (await _sale(db_pool, quote_id)).agreed_version == 1


async def test_use_names_nine_changed_lines_then_how_many_more(db_pool: Pool, tmp_path: Path) -> None:
    """R-E20: spec §5, a list names nine and counts the rest."""
    chat = exports_chat(db_pool, tmp_path, "telegram")
    operation_id, quote_id = await _operation(db_pool, chat)
    await _draft(db_pool, quote_id, *(_line(f"Jugo {n:02d}", 1, 5) for n in range(1, 12)))

    shown = _one(await chat.press(f"emb_use_{operation_id}"), "EM-031")

    assert shown.text.count(" × ") == 9
    assert "y 3 más" in shown.text


@pytest.mark.parametrize("press", ["adopt_{}_2", "discard_{}_2"])
async def test_a_version_on_its_way_is_neither_adopted_nor_discarded(
    db_pool: Pool, tmp_path: Path, press: str
) -> None:
    """R-E20: EM-039 while the mail leaves, and the versions stay."""
    chat = exports_chat(db_pool, tmp_path, "telegram")
    operation_id, quote_id = await _operation(db_pool, chat)
    await _draft(db_pool, quote_id)
    async with db_pool.connection() as conn:
        await conn.execute(
            "UPDATE sales_versions SET send_started_at = clock_timestamp()"
            " WHERE quote_id = %s AND version = 2",
            (quote_id,),
        )

    replies = await chat.press("emb_" + press.format(operation_id))

    _one(replies, "EM-039")
    sale = await _sale(db_pool, quote_id)
    assert (sale.agreed_version, sale.current_version) == (1, 2)


async def _invoiced(
    pool: Pool, operation_id: int, quote_id: int, *, accepted: bool, total: Decimal | None = None
) -> None:
    """An invoice filed for ``total``, else version 1's, accepted by its check or not."""
    async with pool.connection() as conn, conn.transaction():
        lines = await sales_api.sale_lines(conn, quote_id, 1)
        total = total or sum(
            (sales_api.line_amount(line.quantity, line.price or Decimal(0)) for line in lines), Decimal(0)
        )
        operation = await records.get_operation(conn, operation_id)
        assert operation is not None
        by = By("ana", await store.db_now(conn))
        new = records.NewFile("invoice", "inv", "f.pdf", doc="F001-1", total=total)
        await records.add_file(conn, by, operation, new)
        if accepted:
            facts: dict[str, object] = {"invoice_ok_at": by.at, "invoice_ok_by": by.actor}
            await documents.save(conn, by, operation, facts)


@pytest.mark.parametrize(
    ("accepted", "other_total", "invoiced", "stands"),
    [
        (True, False, None, True),
        (True, True, None, False),
        (True, True, Decimal(6993), True),
        (False, False, None, False),
    ],
    ids=["same total", "other total", "invoiced the new total", "had failed"],
)
async def test_an_adopted_version_keeps_an_accepted_invoice_only_at_the_same_total(
    db_pool: Pool, tmp_path: Path, accepted: bool, other_total: bool, invoiced: Decimal | None, stands: bool
) -> None:
    """R-E20, E-D469: the check after a new version compares the total only."""
    chat = exports_chat(db_pool, tmp_path, "telegram")
    operation_id, quote_id = await _operation(db_pool, chat)
    await _invoiced(db_pool, operation_id, quote_id, accepted=accepted, total=invoiced)
    await _draft(db_pool, quote_id, *([_line("Agua Ejemplo", 7, 999)] if other_total else []))

    replies = await chat.press(f"emb_adopt_{operation_id}_2")

    async with db_pool.connection() as conn:
        noted = await documents.get(conn, operation_id)
    assert (noted.invoice_ok_at is not None) is stands
    assert any(reply.rule_id == "EM-052" for reply in replies) is (other_total and not stands)


async def test_an_older_version_with_a_pdf_is_not_offered_beside_a_newer_draft(
    db_pool: Pool, tmp_path: Path
) -> None:
    """Only the current version can be adopted, so v2 is not offered once v3 exists."""
    chat = exports_chat(db_pool, tmp_path, "telegram")
    operation_id, quote_id = await _operation(db_pool, chat)
    await _draft(db_pool, quote_id)
    await _draft(db_pool, quote_id, pdf=None)

    card = _one(await chat.press(f"emb_open_{operation_id}"), "EM-011")

    assert (await _sale(db_pool, quote_id)).current_version == 3
    assert not [title for title in _titles(card) if title.startswith("Usar")]


async def test_an_old_discard_press_leaves_a_newer_draft(db_pool: Pool, tmp_path: Path) -> None:
    """R-E20: "Descartar" names the draft it was shown for; after v2 is gone, its press does not drop v3."""
    chat = exports_chat(db_pool, tmp_path, "telegram")
    operation_id, quote_id = await _operation(db_pool, chat)
    await _draft(db_pool, quote_id)
    await chat.press(f"emb_discard_{operation_id}_2")
    await _draft(db_pool, quote_id)

    replies = await chat.press(f"emb_discard_{operation_id}_2")

    _one(replies, "EM-011")
    sale = await _sale(db_pool, quote_id)
    assert (sale.agreed_version, sale.current_version) == (1, 3)


async def test_a_discard_press_without_a_version_discards_nothing(db_pool: Pool, tmp_path: Path) -> None:
    """R-E20: a button from before the version was carried is stale, not "the newest"."""
    chat = exports_chat(db_pool, tmp_path, "telegram")
    operation_id, quote_id = await _operation(db_pool, chat)
    await _draft(db_pool, quote_id)

    _one(await chat.press(f"emb_discard_{operation_id}"), "EM-011")

    assert (await _sale(db_pool, quote_id)).current_version == 2


async def test_the_new_version_ask_ends_in_volver_to_the_card(db_pool: Pool, tmp_path: Path) -> None:
    """R-K46: EM-030 ends in "Volver", which opens the card with the focus closed."""
    chat = exports_chat(db_pool, tmp_path, "telegram")
    operation_id, _quote_id = await _operation(db_pool, chat)

    asked = _one(await chat.press(f"emb_change_{operation_id}"), "EM-030")

    assert asked.buttons[-1].id == f"emb_back_{operation_id}"
    assert asked.buttons[-1].title == "Volver"
    card = _one(await chat.press(asked.buttons[-1].id), "EM-011")
    assert "COT-2027-001" in card.text
    async with db_pool.connection() as conn:
        cur = await conn.execute("SELECT count(*) FROM k_focus")
        assert await cur.fetchone() == (0,)
