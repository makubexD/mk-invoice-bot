"""Booking, loading data and the load notice (R-E11, R-E12), against real Postgres."""

from __future__ import annotations

from datetime import date, time
from pathlib import Path

import pytest

from integration.catalog_chat import (
    CatalogChat,
    Channel,
    Replies,
    Sent,
    clean_catalog_chat,  # noqa: F401  autouse once imported
)
from integration.exports_chat import (
    accepted_quote,
    add_branch,
    add_supplier,
    clean_exports,  # noqa: F401  autouse once imported
    exports_chat,
)
from integration.purchases_chat import clean_purchases  # noqa: F401  autouse once imported
from invoicebot.modules.exports import records
from invoicebot.modules.exports.screens_load import load_day, load_time
from invoicebot.store.db import Pool

_LOOP = pytest.mark.asyncio(loop_scope="session")


def _one(replies: Replies, text_id: str) -> Sent:
    [message] = [reply for reply in replies if reply.rule_id == text_id]
    return message


async def _operation(pool: Pool) -> records.Operation:
    async with pool.connection() as conn:
        [operation] = await records.open_operations(conn)
    return operation


async def _confirmed(
    pool: Pool, tmp_path: Path, channel: Channel = "telegram", exports: dict[str, str] | None = None
) -> tuple[CatalogChat, int]:
    supplier = await add_supplier(pool, "Rosa", "Luis")
    await add_branch(pool, supplier, "Patio")
    chat = exports_chat(pool, tmp_path, channel)
    chat.company_anexos = [("0002", "Av. Ejemplo 1")]
    if exports:
        chat.erp_modules = {**chat.erp_modules, "exports": exports}
    quote_id = await accepted_quote(pool, "COT-2027-001")
    await chat.press(f"emb_ok_{quote_id}")
    return chat, (await _operation(pool)).id


async def _at_patio(chat: CatalogChat, op: int) -> None:
    """Choose the branch and Rosa through the card's "Datos de carga"."""
    places = _one(await chat.press(f"emb_load_{op}"), "EM-008")
    contacts = _one(await chat.press(places.buttons[0].id), "EM-010")
    await chat.press(contacts.buttons[0].id)


async def _filled(chat: CatalogChat, op: int) -> Sent:
    """Answer every loading question; return the notice."""
    await chat.press(f"emb_load_{op}")
    await chat.send("abc90000002")
    await chat.press(f"emb_hc_{op}")
    await chat.send("14/01")
    await chat.press(f"emb_usual_{op}")
    return _one(await chat.send("Valencia"), "EM-018")


@_LOOP
@pytest.mark.parametrize("channel", ["telegram", "whatsapp"])
async def test_the_questions_end_in_the_notice(db_pool: Pool, tmp_path: Path, channel: Channel) -> None:
    """R-E11, R-E12: one question per missing fact, then the text to copy."""
    chat, op = await _confirmed(db_pool, tmp_path, channel)
    await _at_patio(chat, op)

    notice = await _filled(chat, op)

    assert "Aviso de carga para Rosa (Alfa)" in notice.text
    assert "a las 19:00 en Av. Ejemplo 1. Contenedor 40' HC, booking ABC90000002." in notice.text
    assert [b.title for b in notice.buttons] == ["Ya avisé", "No avisar"]
    operation = await _operation(db_pool)
    assert (operation.load_time, operation.destination_port) == (time(19, 0), "Valencia")
    card = _one(await chat.press(notice.buttons[0].id), "EM-011")
    assert "✓ Carga\n→ Unidad" in card.text


@_LOOP
async def test_the_usual_hour_is_the_configured_one(db_pool: Pool, tmp_path: Path) -> None:
    """R-E11: ``exports.load_hour`` is what "La de siempre" notes."""
    chat, op = await _confirmed(db_pool, tmp_path, exports={"load_hour": "06:30"})
    await _at_patio(chat, op)

    notice = await _filled(chat, op)

    assert "a las 06:30 en " in notice.text
    assert (await _operation(db_pool)).load_time == time(6, 30)


@_LOOP
async def test_a_date_that_does_not_exist_is_refused(db_pool: Pool, tmp_path: Path) -> None:
    """R-E11: 31/02 gets EM-066 and the question stays open."""
    chat, op = await _confirmed(db_pool, tmp_path)
    await _at_patio(chat, op)
    await chat.press(f"emb_edit_{op}_date")

    refused = await chat.send("31/02")

    assert "Fecha de carga (dd/mm)" in refused.texts_with("EM-066")[0]
    assert (await _operation(db_pool)).load_date is None
    await chat.send("14/01")
    assert (await _operation(db_pool)).load_date is not None


@_LOOP
@pytest.mark.parametrize(("fact", "answer"), [("hour", "7:30"), ("date", "15/01")])
async def test_a_changed_date_or_hour_offers_the_notice_again(
    db_pool: Pool, tmp_path: Path, fact: str, answer: str
) -> None:
    """R-E11: what the contact was told changed, so the notice is due again."""
    chat, op = await _confirmed(db_pool, tmp_path)
    await _at_patio(chat, op)
    await chat.press((await _filled(chat, op)).buttons[1].id)
    assert (await _operation(db_pool)).noticed_at is not None
    await chat.press(f"emb_edit_{op}_{fact}")

    replies = await chat.send(answer)

    assert replies.texts_with("EM-018")
    assert (await _operation(db_pool)).noticed_at is None


@_LOOP
async def test_the_contact_and_the_type_can_be_changed(db_pool: Pool, tmp_path: Path) -> None:
    """R-E11: "Cambiar carga" edits any fact, the branch and the contact."""
    chat, op = await _confirmed(db_pool, tmp_path)
    await _at_patio(chat, op)
    await chat.press((await _filled(chat, op)).buttons[0].id)
    menu = _one(await chat.press(f"emb_reload_{op}"), "EM-111")
    assert [b.title for b in menu.buttons] == [
        "Booking",
        "Tipo contenedor",
        "Fecha de carga",
        "Hora de carga",
        "Puerto de destino",
        "Lugar de carga",
        "Contacto de carga",
        "Volver",
    ]

    contacts = _one(await chat.press(f"emb_edit_{op}_contact"), "EM-010")
    notice = _one(await chat.press(contacts.buttons[1].id), "EM-018")
    await chat.press(f"emb_edit_{op}_type")
    await chat.send("20' DV")

    assert "para Luis" in notice.text
    assert (await _operation(db_pool)).container_type == "20' DV"


@_LOOP
async def test_going_to_the_port_has_no_notice(db_pool: Pool, tmp_path: Path) -> None:
    """R-E12: there is nobody to tell."""
    chat, op = await _confirmed(db_pool, tmp_path)
    await chat.press(f"emb_port_{op}")
    await chat.press(f"emb_load_{op}")
    await chat.send("90000002")
    await chat.press(f"emb_hc_{op}")
    await chat.send("14/01")
    await chat.press(f"emb_usual_{op}")

    replies = await chat.send("Valencia")

    assert replies.texts_with("EM-018") == []
    assert replies.texts_with("EM-011")


@pytest.mark.parametrize(
    ("text", "today", "day"),
    [
        ("14/01", date(2026, 12, 8), date(2027, 1, 14)),
        ("1/12", date(2026, 12, 8), date(2026, 12, 1)),
        ("20/12", date(2026, 12, 8), date(2026, 12, 20)),
        ("29/02", date(2027, 12, 8), date(2028, 2, 29)),
        ("30/12", date(2027, 1, 3), date(2026, 12, 30)),
        ("28/12", date(2027, 1, 5), date(2026, 12, 28)),
        ("30/06", date(2027, 1, 3), date(2027, 6, 30)),
        ("31/02", date(2026, 12, 8), None),
        ("14-01", date(2026, 12, 8), None),
    ],
)
def test_a_day_over_six_months_past_is_next_years(text: str, today: date, day: date | None) -> None:
    """R-E11: dd/mm names the nearest sensible year, or nothing."""
    assert load_day(text, today) == day


@pytest.mark.parametrize(("text", "found"), [("19", time(19)), ("7:30", time(7, 30)), ("24:00", None)])
def test_an_hour_is_read_with_or_without_minutes(text: str, found: time | None) -> None:
    """R-E11: the hour is a time of day."""
    assert load_time(text) == found


@_LOOP
@pytest.mark.parametrize("answer", [0, 1], ids=["told", "not-to-tell"])
async def test_an_old_notice_button_does_not_answer_a_newer_one(
    db_pool: Pool, tmp_path: Path, answer: int
) -> None:
    """R-E12: the hour changed since, so the button shows the notice as it is now."""
    chat, op = await _confirmed(db_pool, tmp_path)
    await _at_patio(chat, op)
    old = await _filled(chat, op)
    await chat.press(f"emb_edit_{op}_hour")
    await chat.send("7:30")

    again = _one(await chat.press(old.buttons[answer].id), "EM-018")

    assert "07:30" in again.text
    assert (await _operation(db_pool)).noticed_at is None


@_LOOP
async def test_volver_leaves_the_question_and_what_is_typed_is_no_answer(
    db_pool: Pool, tmp_path: Path
) -> None:
    """R-K46: "Volver" opens the card and closes the question, so a later text answers nothing."""
    chat, op = await _confirmed(db_pool, tmp_path)
    await _at_patio(chat, op)
    _one(await chat.press(f"emb_load_{op}"), "EM-013")

    card = _one(await chat.press(f"emb_back_{op}"), "EM-011")

    assert "COT-2027-001" in card.text
    typed = await chat.send("abc90000002")
    assert [reply.rule_id for reply in typed if reply.rule_id.startswith("EM-01")] == []
    assert (await _operation(db_pool)).booking is None


@_LOOP
async def test_volver_with_a_bad_argument_opens_the_home(db_pool: Pool, tmp_path: Path) -> None:
    """R-K46: a "Volver" that names no operation shows the exports home."""
    chat, _ = await _confirmed(db_pool, tmp_path)

    replies = await chat.press("emb_back_x")

    assert [reply.rule_id for reply in replies] == ["EM-001"]


@_LOOP
async def test_a_type_ask_ends_in_volver_to_the_card(db_pool: Pool, tmp_path: Path) -> None:
    """R-K46: EM-035 ends in "Volver", which opens the operation's card."""
    chat, op = await _confirmed(db_pool, tmp_path)
    await _at_patio(chat, op)

    asked = _one(await chat.press(f"emb_edit_{op}_type"), "EM-035")
    assert asked.buttons[-1].id == f"emb_back_{op}"
    assert asked.buttons[-1].title == "Volver"
    again = _one(await chat.press(asked.buttons[-2].id), "EM-035")
    assert [b.id for b in again.buttons] == [f"emb_back_{op}"]

    card = _one(await chat.press(again.buttons[-1].id), "EM-011")
    assert "COT-2027-001" in card.text
