"""The inbox against odd input: empty, repeated, oversized, foreign, out of order (R-I2 to R-I9)."""

from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from mail_rig import FakeMail

from integration.inbox_chat import (
    Pool,
    _empty_inbox,  # noqa: F401  autouse
    arrive,
    buttons,
    chat_for,
    said,
    watching,
)
from invoicebot.kernel.mail import ReadMail
from invoicebot.modules.inbox import records
from invoicebot.modules.inbox.intake import Intake, entry_of

pytestmark = pytest.mark.asyncio(loop_scope="session")

BANK = "avisos@banco.example"


def _read(**fields: object) -> ReadMail:
    return ReadMail("m1", "t1", frozenset({"INBOX"}), datetime.now(UTC), **fields)


async def test_a_mail_with_nothing_in_it_is_listed_and_opened(db_pool: Pool, tmp_path: Path) -> None:
    """R-I2, R-I6: no sender, subject, text or files still shows, and offers only "Ya está visto"."""
    mail = FakeMail()
    chat = chat_for(db_pool, tmp_path, "telegram", mail)
    await watching(chat)
    mail.add("t1")
    await arrive(chat)

    listed = await chat.send("/correo")
    card = await chat.press(buttons(listed)["1"])

    assert "(1)" in said(listed)
    assert {"Ya está visto", "Volver"} <= set(buttons(card))
    assert "Ignorar remitente" not in buttons(card)
    assert "Vincular a un gasto" not in buttons(card)


async def test_the_same_mail_arriving_twice_is_kept_once(db_pool: Pool) -> None:
    """R-I2: a repeat of one message id adds no row, and is not said to be kept."""
    entry = entry_of(_read(sender=BANK, subject="Pago"))
    async with db_pool.connection() as conn:
        assert await Intake().keep(None, conn, _read(sender=BANK, subject="Pago"))
        assert not await Intake().keep(None, conn, _read(sender=BANK, subject="Otro"))
        shown, total = await records.page(conn, 0, 5)

    assert (total, [e.subject for e in shown]) == (1, [entry.subject])


async def test_an_oversized_mail_is_cut_to_what_a_chat_can_show() -> None:
    """R-I5: a huge subject, text and attachment list are bounded before they are stored."""
    kept = entry_of(
        _read(
            sender="a" * 300 + "@x.example",
            subject="asunto " * 100_000,
            snippet="texto " * 100_000,
            attachment_names=tuple(f"{'n' * 300}{n}.pdf" for n in range(500)),
        )
    )

    assert kept.sender == ""
    assert len(kept.subject) <= 80
    assert len(kept.snippet) <= 160
    assert len(kept.files.split(", ")) == 5
    assert all(len(name) <= 40 for name in kept.files.split(", "))
    assert all(name.endswith("․pdf") for name in kept.files.split(", "))


@pytest.mark.parametrize(
    "subject",
    [
        "Счёт-фактура № 5",
        "请款单 发票",
        "فاتورة ٣٤٥",
        "🧾 Pago 💸",
        "{0} {name} %s %(x)s {{}}",
        "a\x00b\ud800c",
    ],
)
async def test_a_subject_in_any_language_is_listed_and_opened(
    db_pool: Pool, tmp_path: Path, subject: str
) -> None:
    """R-I5: other alphabets, emoji, format braces and stray controls neither crash nor leak."""
    mail = FakeMail()
    chat = chat_for(db_pool, tmp_path, "telegram", mail)
    await watching(chat)
    mail.add("t1", subject=subject, snippet=subject, sender=BANK, attachment_names=(subject + ".pdf",))
    await arrive(chat)

    listed = await chat.send("/correo")
    card = await chat.press(buttons(listed)["1"])

    assert "(1)" in said(listed)
    assert BANK.replace(".", "․") in said(card)
    assert "\x00" not in said(card)


async def test_an_older_mail_arriving_later_is_listed_below_the_newer(db_pool: Pool) -> None:
    """R-I6: the list follows the received time; a mail over a month old is kept but unlisted."""
    now = datetime.now(UTC)
    mails = [("new", now), ("older", now - timedelta(days=2)), ("ancient", now - timedelta(days=45))]
    async with db_pool.connection() as conn:
        for name, at in mails:
            assert await records.keep(conn, records.NewEntry(name, f"t-{name}", BANK, name, "", "", True, at))
        shown, total = await records.page(conn, 0, 5)
        counted = await records.new_count(conn)

    assert ([e.subject for e in shown], total, counted) == (["new", "older"], 2, 2)


@pytest.mark.parametrize(
    "button_id",
    [
        "bz_open_abc",
        "bz_open_-1",
        "bz_open_",
        "bz_open_" + "9" * 40,
        "bz_open_٥",
        "bz_open_5_x",
        "bz_list_999",
        "bz_list_-3",
        "bz_list_x",
        "bz_ignored_999",
        "bz_ignored_-1",
        "bz_unign_999",
        "bz_unign_x",
        "bz_seen_999",
        "bz_ign_999",
        "bz_ignok_999",
        "bz_zzz_1",
        "bz_",
    ],
)
async def test_a_made_up_button_answers_and_leaves_the_list_as_it_was(
    db_pool: Pool, tmp_path: Path, button_id: str
) -> None:
    """R-I6, R-I8, R-I9: a stale or made-up button answers in words and leaves the list as it was."""
    mail = FakeMail()
    chat = chat_for(db_pool, tmp_path, "telegram", mail)
    await watching(chat)
    mail.add("t1", subject="Pago", sender=BANK)
    await arrive(chat)

    replies = await chat.press(button_id)
    listed = await chat.send("/correo")

    assert replies
    assert "(1)" in said(listed)


@pytest.mark.parametrize(
    "button_id", ["bz_link_999-999", "bz_link_x", "bz_pick_5", "bz_pick_-", "bz_inv_1-1", "bz_oth_1-1"]
)
async def test_a_filing_button_of_nothing_real_files_nothing(
    db_pool: Pool, tmp_path: Path, button_id: str
) -> None:
    """R-I10: with Gastos off, a stale filing button does nothing and breaks nothing."""
    mail = FakeMail()
    chat = chat_for(db_pool, tmp_path, "telegram", mail)
    await watching(chat)
    mail.add("t1", subject="Pago", sender=BANK, attachment_names=("a.pdf",))
    await arrive(chat)

    await chat.press(button_id)
    listed = await chat.send("/correo")

    assert "(1)" in said(listed)
    assert "Vincular a un gasto" not in buttons(await chat.press(buttons(listed)["1"]))


async def test_a_stale_page_of_ignored_addresses_shows_the_rest_not_an_empty_list(
    db_pool: Pool, tmp_path: Path
) -> None:
    """R-I9: after addresses are removed, the old "Más" button lands on a page that still has some."""
    mail = FakeMail()
    chat = chat_for(db_pool, tmp_path, "telegram", mail)
    await watching(chat)
    async with db_pool.connection() as conn:
        for n in range(6):
            await records.ignore(conn, f"a{n}@banco.example", "u", verified=True)

    first = await chat.press("bz_ignored_0")
    assert "Más" in buttons(first)
    async with db_pool.connection() as conn:
        await conn.execute("DELETE FROM inbox_ignored WHERE address = 'a5@banco.example'")
    stale = await chat.press(buttons(first)["Más"])

    assert "a0" in said(stale)


@pytest.mark.parametrize("name", ["ign", "ignok"])
async def test_ignoring_a_mail_without_a_sender_answers(db_pool: Pool, tmp_path: Path, name: str) -> None:
    """R-I9: a stale or made-up "ignore" press on a mail with no address is not met with silence."""
    mail = FakeMail()
    chat = chat_for(db_pool, tmp_path, "telegram", mail)
    await watching(chat)
    mail.add("t1")
    await arrive(chat)
    listed = await chat.send("/correo")
    card = await chat.press(buttons(listed)["1"])
    entry_id = buttons(card)["Ya está visto"].rsplit("_", 1)[1]

    replies = await chat.press(f"bz_{name}_{entry_id}")

    assert [r.rule_id for r in replies] == ["BZ-020"]  # the card, which offers no ignore button


async def test_ignoring_twice_and_removing_twice_changes_nothing_more(db_pool: Pool, tmp_path: Path) -> None:
    """R-I9: a second "Confirmar" finds the mail gone; a second "quitar" finds the address already free."""
    mail = FakeMail()
    chat = chat_for(db_pool, tmp_path, "telegram", mail)
    await watching(chat)
    mail.add("t1", subject="Pago", sender=BANK)
    await arrive(chat)
    card = await chat.press(buttons(await chat.send("/correo"))["1"])
    asked = await chat.press(buttons(card)["Ignorar remitente"])
    confirm = buttons(asked)["Confirmar"]

    await chat.press(confirm)
    again = await chat.press(confirm)

    assert "ya no está en la lista" in said(again)
    async with db_pool.connection() as conn:
        cur = await conn.execute("SELECT count(*), min(id) FROM inbox_ignored")
        row = await cur.fetchone()
    assert row is not None
    assert row[0] == 1
    removal = f"bz_unign_{row[1]}"
    assert "Volveré a mostrar" in said(await chat.press(removal))
    assert "No hay remitentes ignorados" in said(await chat.press(removal))
