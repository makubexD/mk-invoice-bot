"""Saying a paper is missing, or no longer is, in both chats (R-G11, R-G13, E-D063)."""

from __future__ import annotations

from pathlib import Path

import pytest

from integration.catalog_chat import (  # noqa: F401
    CHANNELS,
    DB_CHATTER,
    Channel,
    Replies,
    clean_catalog_chat,
)
from integration.test_expenses_attach_channels import (  # noqa: F401  _no_expenses is autouse once imported
    OPENED,
    PDF,
    PENDING_FOLDER,
    CatalogChat,
    Pool,
    _chat,
    _expense,
    _Fakes,
    _no_expenses,
)
from invoicebot.modules.expenses import changes, expenses
from invoicebot.modules.expenses.records import Expense

pytestmark = pytest.mark.asyncio(loop_scope="session")


async def _missing(pool: Pool, expense: Expense) -> tuple[str, ...]:
    async with pool.connection() as conn:
        return await changes.missing(conn, expense.id)


async def _name_it(chat: CatalogChat, expense: Expense, name: str) -> Replies:
    """Record ``name`` as a missing document through the two questions."""
    await chat.press(f"gas_expect_{expense.id}")
    await chat.choose("gas_what_other")
    return await chat.send(name)


def _rules(replies: Replies) -> list[str]:
    return [r.rule_id for r in replies]


def _titles(replies: Replies) -> list[str]:
    return [b.title for b in replies[-1].buttons]


@pytest.mark.parametrize("channel", CHANNELS)
async def test_a_missing_guia_is_recorded_once_and_stays_pending(
    db_pool: Pool, tmp_path: Path, channel: Channel
) -> None:
    """R-G11, R-G13: GA-051 then the card; a second press says GA-053; "Pendientes" lists the expense."""
    expense = await _expense(db_pool)
    chat = _chat(db_pool, tmp_path, channel)

    card = await chat.press(f"gas_card_{expense.id}")
    asked = await chat.press(f"gas_expect_{expense.id}")
    typed = await chat.send("una guía")
    noted = await chat.choose("gas_what_guia")
    await chat.press(f"gas_expect_{expense.id}")
    again = await chat.choose("gas_what_guia")
    await chat.press(f"gas_noinv_{expense.id}")
    pending = await chat.press("gas_pending")

    assert "Falta un documento" in _titles(card)
    assert "Ya no falta" not in _titles(card)
    assert _rules(asked) == _rules(typed) == ["GA-050"]
    assert _titles(asked) == ["Guía", "Otro documento", "Volver"]
    assert _rules(noted) == ["GA-051", "GA-009"]
    assert "Falta: guía" in noted[-1].text
    assert "Ya no falta" in _titles(noted)
    assert _rules(again) == ["GA-053", "GA-009"]
    assert expense.number in _titles(pending)
    assert await _missing(db_pool, expense) == ("guía",)


@pytest.mark.parametrize("name", ["  ", "guia", "FACTURA", "Cotización", "...", "Volver", "otro documento"])
async def test_a_name_that_is_empty_or_our_own_word_is_asked_again(
    db_pool: Pool, tmp_path: Path, name: str
) -> None:
    """R-G13: GA-052 again, and nothing is recorded."""
    expense = await _expense(db_pool)
    chat = _chat(db_pool, tmp_path, "telegram")

    replies = await _name_it(chat, expense, name)

    assert _rules(replies) == ["GA-052"]
    assert await _missing(db_pool, expense) == ("factura",)


@pytest.mark.parametrize("channel", CHANNELS)
async def test_adjuntar_lists_an_expected_name_and_files_under_it(
    db_pool: Pool, tmp_path: Path, channel: Channel
) -> None:
    """R-G11, R-G13, D10: the name's own row files the PDF under that name and clears "falta"."""
    expense = await _expense(db_pool)
    fakes = _Fakes()
    chat = _chat(db_pool, tmp_path, channel, fakes=fakes)
    noted = await _name_it(chat, expense, "Certificado de origen largo")
    async with db_pool.connection() as conn:
        (waiting,) = changes.waiting(await expenses.documents(conn, expense.id))

    kinds = await chat.press(f"gas_attach_{expense.id}")
    asked = await chat.choose(f"gas_kind_doc{waiting.id}")
    await chat.send_file("scan.pdf", "application/pdf", PDF)

    assert _rules(noted) == ["GA-051", "GA-009"]
    assert _titles(kinds)[0] == "Certificado de orige"
    assert _titles(kinds)[-1] == "Volver"
    assert _rules(asked) == ["GA-011"]
    saved = fakes.folders.files_in(fakes.folders.mkdir(PENDING_FOLDER))
    assert any("Certificado de orige" in name for name in saved), saved
    assert await _missing(db_pool, expense) == ("factura",)


async def test_adjuntar_lists_at_most_four_names(db_pool: Pool, tmp_path: Path) -> None:
    """R-C22: a WhatsApp list holds 10 rows: four names, the five kinds and "Volver"."""
    expense = await _expense(db_pool)
    chat = _chat(db_pool, tmp_path, "whatsapp")
    for name in ("Uno", "Dos", "Tres", "Cuatro", "Cinco"):
        await _name_it(chat, expense, name)

    kinds = await chat.press(f"gas_attach_{expense.id}")

    assert _titles(kinds)[:4] == ["Uno", "Dos", "Tres", "Cuatro"]
    assert len(_titles(kinds)) == 10


@pytest.mark.parametrize("channel", CHANNELS)
async def test_ya_no_falta_drops_the_chosen_document(db_pool: Pool, tmp_path: Path, channel: Channel) -> None:
    """R-G13, R-C22: GA-054 lists what is expected; the press drops it and an old button does nothing."""
    expense = await _expense(db_pool)
    chat = _chat(db_pool, tmp_path, channel)
    await _name_it(chat, expense, "Certificado")
    async with db_pool.connection() as conn:
        (waiting,) = changes.waiting(await expenses.documents(conn, expense.id))

    asked = await chat.press(f"gas_unexpect_{expense.id}")
    old = chat.button_for(f"gas_undo_{waiting.id}")
    card = await chat.press(old)
    again = await _name_it(chat, expense, "Certificado")
    repeated = await _name_it(chat, expense, "certificado")
    await chat.press(f"gas_unexpect_{expense.id}")
    stale = await chat.press(old)

    assert _rules(asked) == ["GA-054"]
    assert _titles(asked) == ["Certificado", "Volver"]
    assert _rules(card) == ["GA-009"]
    assert "Ya no falta" not in _titles(card)
    assert _rules(again) == ["GA-051", "GA-009"]
    assert _rules(repeated) == ["GA-053", "GA-009"]
    assert _rules(stale) == ["GA-054"]
    assert await _missing(db_pool, expense) == ("factura", "Certificado")


@pytest.mark.parametrize("channel", CHANNELS)
async def test_an_expected_proof_shows_on_the_card_and_ya_no_falta_drops_it(
    db_pool: Pool, tmp_path: Path, channel: Channel
) -> None:
    """R-G12, R-G69: the card names the missing proof; GA-054 lists "Constancia de pago" and drops it."""
    expense = await _expense(db_pool)
    async with db_pool.connection() as conn:
        await changes.expect_document(conn, expense.id, "payment_proof", None, actor="ana", now=OPENED)
        (waiting,) = changes.waiting(await expenses.documents(conn, expense.id))
    chat = _chat(db_pool, tmp_path, channel)

    card = await chat.press(f"gas_card_{expense.id}")
    asked = await chat.press(f"gas_unexpect_{expense.id}")
    dropped = await chat.choose(f"gas_undo_{waiting.id}")

    assert "Falta: constancia de pago" in card[-1].text
    assert "Ya no falta" in _titles(card)
    assert _rules(asked) == ["GA-054"]
    assert _titles(asked) == ["Constancia de pago", "Volver"]
    assert _rules(dropped) == ["GA-009"]
    assert "constancia de pago" not in dropped[-1].text
    assert "Ya no falta" not in _titles(dropped)
    assert await _missing(db_pool, expense) == ("factura",)


@pytest.mark.parametrize("button_id", ["gas_expect_{}", "gas_unexpect_{}"])
async def test_another_persons_expense_takes_no_missing_document(
    db_pool: Pool, tmp_path: Path, button_id: str
) -> None:
    """R-G23: a ``gastos`` person who may not see the expense gets "not found" and nothing is written."""
    expense = await _expense(db_pool)
    chat = _chat(db_pool, tmp_path, "telegram", sender=DB_CHATTER)

    replies = await chat.press(button_id.format(expense.id))

    assert _rules(replies) == ["GA-017"]
    assert await _missing(db_pool, expense) == ("factura",)


async def test_a_file_at_the_name_question_is_not_taken_as_a_name(db_pool: Pool, tmp_path: Path) -> None:
    """R-G26: the file question answers, and no document is recorded from it."""
    expense = await _expense(db_pool)
    chat = _chat(db_pool, tmp_path, "telegram")
    await chat.press(f"gas_expect_{expense.id}")
    await chat.choose("gas_what_other")

    replies = await chat.send_file("scan.pdf", "application/pdf", PDF)

    assert not {"GA-051", "GA-052"} & set(_rules(replies))
    assert await _missing(db_pool, expense) == ("factura",)


async def test_a_named_row_dropped_meanwhile_asks_the_kind_again(db_pool: Pool, tmp_path: Path) -> None:
    """R-C22: GA-010's row of a document no longer expected files nothing and lists again."""
    expense = await _expense(db_pool)
    chat = _chat(db_pool, tmp_path, "telegram")
    await _name_it(chat, expense, "Certificado")
    await chat.press(f"gas_attach_{expense.id}")
    async with db_pool.connection() as conn:
        (waiting,) = changes.waiting(await expenses.documents(conn, expense.id))
    row = chat.button_for(f"gas_kind_doc{waiting.id}")
    async with db_pool.connection() as conn:
        await changes.drop_expected(conn, expense.id, waiting.id, actor="ana", now=OPENED)

    replies = await chat.press(row)

    assert _rules(replies) == ["GA-010"]
    assert "Certificado" not in _titles(replies)
