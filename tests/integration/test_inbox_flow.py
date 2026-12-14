"""``/correo`` walked from the first message to the last, with wrong turns (R-I1, R-I6 to R-I9)."""

from pathlib import Path

import pytest
from mail_rig import FakeMail

from integration.catalog_chat import SENDER
from integration.inbox_chat import (
    Pool,
    _empty_inbox,  # noqa: F401  autouse
    arrive,
    buttons,
    chat_for,
    said,
    watching,
)

pytestmark = pytest.mark.asyncio(loop_scope="session")

BANK = "avisos@banco.example"


async def _rows(pool: Pool) -> list[tuple[str, str]]:
    async with pool.connection() as conn:
        cur = await conn.execute("SELECT subject, state FROM inbox_mail ORDER BY id")
        return await cur.fetchall()


async def _ignored(pool: Pool) -> list[str]:
    async with pool.connection() as conn:
        cur = await conn.execute("SELECT address FROM inbox_ignored ORDER BY address")
        return [row[0] for row in await cur.fetchall()]


async def test_the_whole_walk_with_back_cancel_and_repeats(db_pool: Pool, tmp_path: Path) -> None:
    """R-I6, R-I8, R-I9: list, card, back, cancel, confirm twice, remove twice."""
    mail = FakeMail()
    chat = chat_for(db_pool, tmp_path, "telegram", mail)
    await watching(chat)
    mail.add("t1", subject="Oferta", sender=BANK)
    await arrive(chat)

    card = await chat.press(buttons(await chat.send("/correo"))["1"])
    listed = await chat.press(buttons(card)["Volver"])
    assert "(1)" in said(listed)

    asked = await chat.press(buttons(card)["Ignorar remitente"])
    back = await chat.press(buttons(asked)["Cancelar"])
    assert "Oferta" in said(back)
    assert await _ignored(db_pool) == []
    await chat.send("hola")

    asked = await chat.press(buttons(back)["Ignorar remitente"])
    done = await chat.press(buttons(asked)["Confirmar"])
    again = await chat.press(buttons(asked)["Confirmar"])
    assert "No hay correo sin atender" in said(done)
    assert "ya no está en la lista" in said(again)
    assert await _rows(db_pool) == [("Oferta", "ignored")]

    ignored = await chat.press(buttons(done)["Ignorados"])
    removed = await chat.press(buttons(ignored)["1"])
    twice = await chat.press(buttons(ignored)["1"])
    assert "Volveré a mostrar" in said(removed)
    assert "No hay remitentes ignorados" in said(twice)


async def test_a_mail_back_after_a_lost_filing_can_be_ignored(db_pool: Pool, tmp_path: Path) -> None:
    """R-I9, E-D649: a filing that never ended puts the mail back, and ignoring its sender takes it off."""
    mail = FakeMail()
    chat = chat_for(db_pool, tmp_path, "telegram", mail)
    await watching(chat)
    mail.add("t1", subject="Pago", sender=BANK)
    await arrive(chat)
    async with db_pool.connection() as conn:
        await conn.execute(
            "UPDATE inbox_mail SET state = 'linking', decided_at = now() - interval '11 minutes'"
        )

    card = await chat.press(buttons(await chat.send("/correo"))["1"])
    asked = await chat.press(buttons(card)["Ignorar remitente"])
    done = await chat.press(buttons(asked)["Confirmar"])

    assert "No hay correo sin atender" in said(done)
    assert await _rows(db_pool) == [("Pago", "ignored")]


async def test_a_colleague_cannot_act_on_the_admins_buttons(db_pool: Pool, tmp_path: Path) -> None:
    """R-I1: a button id of the admin's card, pressed by someone else, shows and changes nothing."""
    mail = FakeMail()
    chat = chat_for(db_pool, tmp_path, "telegram", mail)
    await watching(chat)
    mail.add("t1", subject="Secreto del banco", sender=BANK)
    await arrive(chat)
    opened = buttons(await chat.send("/correo"))["1"]
    card = buttons(await chat.press(opened))
    other = chat_for(db_pool, tmp_path, "telegram", mail, sender=SENDER)

    replies = [
        await other.press(button)
        for button in (opened, card["Ya está visto"], card["Ignorar remitente"], "bz_list_0")
    ]

    assert all("Secreto del banco" not in said(r) and BANK not in said(r) for r in replies)
    assert await _rows(db_pool) == [("Secreto del banco", "pending")]
    assert await _ignored(db_pool) == []
