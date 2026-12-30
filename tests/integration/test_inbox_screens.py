"""``/correo``: the list, a mail, seen and ignored senders (R-I1, R-I6 to R-I9)."""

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


@pytest.mark.parametrize("oversized", [True, False])
async def test_a_mail_too_big_to_read_says_so(db_pool: Pool, tmp_path: Path, oversized: bool) -> None:
    """R-I7: an oversized mail's card names no text, no files and offers no link; a normal one does."""
    mail = FakeMail()
    chat = chat_for(db_pool, tmp_path, "telegram", mail)
    await watching(chat)
    mail.add("t1", sender=BANK, subject="Nueva cuenta", oversized=oversized)
    await arrive(chat)
    card = await chat.press(buttons(await chat.send("/correo"))["1"])

    if oversized:
        assert "muy grande" in said(card)
        assert "Adjuntos" not in said(card)
        assert "(sin texto)" not in said(card)
        assert "Vincular a un gasto" not in buttons(card)
    else:
        assert "Adjuntos" in said(card)
        assert "muy grande" not in said(card)


async def test_the_card_warns_of_an_unverified_sender(db_pool: Pool, tmp_path: Path) -> None:
    """R-I7: what it says of the mail, and the warning only when nobody vouches for the sender."""
    mail = FakeMail()
    chat = chat_for(db_pool, tmp_path, "telegram", mail)
    await watching(chat)
    mail.add("t1", subject="Nueva cuenta", sender=BANK, snippet="Estimados", attachment_names=("c.pdf",))
    await arrive(chat)

    listed = await chat.send("/correo")
    card = await chat.press(buttons(listed)["1"])

    assert "Nueva cuenta" in said(card)
    assert "Estimados" in said(card)
    assert "No pude verificar" in said(card)


async def test_a_seen_mail_leaves_and_a_second_press_says_so(db_pool: Pool, tmp_path: Path) -> None:
    """R-I8: off the list; the old button finds nothing."""
    mail = FakeMail()
    chat = chat_for(db_pool, tmp_path, "telegram", mail)
    await watching(chat)
    mail.add("t1", subject="Pago", sender=BANK, verified=True)
    await arrive(chat)
    card = await chat.press(buttons(await chat.send("/correo"))["1"])
    assert "No pude verificar" not in said(card)

    after = await chat.press(buttons(card)["Ya está visto"])
    again = await chat.press(buttons(card)["Ya está visto"])

    assert "No hay correo sin atender" in said(after)
    assert "ya no está en la lista" in said(again)


async def test_an_ignored_sender_is_not_listed_until_removed(db_pool: Pool, tmp_path: Path) -> None:
    """R-I3, R-I9: confirmed first; removed from the list under /correo."""
    mail = FakeMail()
    chat = chat_for(db_pool, tmp_path, "telegram", mail)
    await watching(chat)
    mail.add("t1", subject="Oferta", sender=BANK)
    await arrive(chat)
    card = await chat.press(buttons(await chat.send("/correo"))["1"])
    asked = await chat.press(buttons(card)["Ignorar remitente"])
    assert BANK.replace(".", "․") in said(asked)

    await chat.press(buttons(asked)["Confirmar"])
    mail.add("t2", subject="Otra", sender=BANK)
    await arrive(chat)
    listed = await chat.send("/correo")
    ignored = await chat.press(buttons(listed)["Ignorados"])

    assert "No hay correo sin atender" in said(listed)
    assert BANK.replace(".", "․") in said(ignored)
    assert "Volveré a mostrar" in said(await chat.press(buttons(ignored)["1"]))


async def test_the_list_pages_by_five(db_pool: Pool, tmp_path: Path) -> None:
    """R-K45, R-I6: five to a page, "Más", and "Volver" on page 2 back to the first."""
    mail = FakeMail()
    chat = chat_for(db_pool, tmp_path, "telegram", mail)
    await watching(chat)
    for n in range(6):
        mail.add(f"t{n}", subject=f"asunto {n}", sender=BANK)
    await arrive(chat)

    first = await chat.send("/correo")
    second = await chat.press(buttons(first)["Más"])
    back = await chat.press(buttons(second)["Volver"])

    assert "(6)" in said(first)
    assert "asunto 0" not in said(first)
    assert "asunto 0" in said(second)
    assert len(first[-1].buttons) <= 10
    assert "Volver" in buttons(second)
    assert len(second[-1].buttons) <= 10
    assert [b.id for b in back[-1].buttons] == [b.id for b in first[-1].buttons]


async def test_a_colleague_without_admin_sees_no_mail(db_pool: Pool, tmp_path: Path) -> None:
    """R-I1: only the admin."""
    mail = FakeMail()
    chat = chat_for(db_pool, tmp_path, "telegram", mail, sender=SENDER)
    await watching(chat)
    mail.add("t1", subject="Secreto del banco", sender=BANK)
    await arrive(chat)

    replies = await chat.send("/correo")

    assert "Secreto del banco" not in said(replies)


async def _kept_pdf_mail(db_pool: Pool, tmp_path: Path) -> tuple[object, dict[str, str]]:
    """Keep one mail with a PDF and return the chat and the list's buttons."""
    mail = FakeMail()
    chat = chat_for(db_pool, tmp_path, "telegram", mail)
    await watching(chat)
    mail.add("t1", subject="Factura F001-1", sender=BANK, verified=True, attachment_names=("c.pdf",))
    await arrive(chat)
    return chat, buttons(await chat.send("/correo"))  # type: ignore[attr-defined]  # the chat is a CatalogChat


@pytest.mark.parametrize(
    ("note", "line"),
    [("unconfirmed", "SUNAT no la confirma"), ("sunat_down", "No pude consultar a SUNAT")],
)
async def test_the_card_of_a_mail_the_scan_left_says_why_and_keeps_its_buttons(
    db_pool: Pool, tmp_path: Path, note: str, line: str
) -> None:
    """R-I16: the card ends with the note and still offers Ya está visto and Ignorar remitente."""
    chat, listed = await _kept_pdf_mail(db_pool, tmp_path)
    async with db_pool.connection() as conn:
        await conn.execute("UPDATE inbox_mail SET scan_note = %s", (note,))

    card = await chat.press(listed["1"])  # type: ignore[attr-defined]  # the chat is a CatalogChat

    assert line in said(card)
    assert {"Ya está visto", "Ignorar remitente"} <= set(buttons(card))


async def test_a_registered_mail_is_off_the_list_and_its_old_card_names_the_receipt(
    db_pool: Pool, tmp_path: Path
) -> None:
    """R-I19: a press on the old card says "Registrada como #NNN"; a press to file it files nothing."""
    chat, listed = await _kept_pdf_mail(db_pool, tmp_path)
    async with db_pool.connection() as conn:
        await conn.execute("UPDATE inbox_mail SET state = 'seen', capture_id = 412")
        mail_id = (await (await conn.execute("SELECT id FROM inbox_mail")).fetchone())[0]  # type: ignore[index]

    card = await chat.press(listed["1"])  # type: ignore[attr-defined]  # the chat is a CatalogChat
    link = await chat.press(f"bz_link_{mail_id}")  # type: ignore[attr-defined]  # the chat is a CatalogChat

    assert "Registrada como #412" in said(card)
    assert "Volver" not in said(card)
    assert "Registrada como #412" in said(link)  # the filing screens fall back to the card: nothing is filed
    async with db_pool.connection() as conn:
        row = await (await conn.execute("SELECT state, expense_id FROM inbox_mail")).fetchone()
    assert row == ("seen", None)
    assert "No hay correo sin atender" in said(await chat.send("/correo"))  # type: ignore[attr-defined]  # a CatalogChat
