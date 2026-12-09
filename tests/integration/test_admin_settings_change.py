"""Admin → Ajustes: change and restore a setting (admin spec R-A16 to R-A18, R-A20)."""

from collections.abc import AsyncIterator
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

import pytest
import pytest_asyncio

from integration.admin_chat import OWNER, Chat, Pool, titles
from integration.settings_shop import FOLDER_A, FOLDER_B, SHEET_A, SHEET_B, Shop, start
from invoicebot.channels.base import OutboundMessage
from invoicebot.kernel import store
from invoicebot.kernel.setting_store import stored_settings
from invoicebot.kernel.storage import FileFacts, StorageUnavailable
from invoicebot.queue.outbox import OutboxSender

_SINCE = datetime(2026, 1, 1, tzinfo=UTC)
pytestmark = [pytest.mark.asyncio(loop_scope="session"), pytest.mark.usefixtures("empty_settings")]

FOLDER_LINK = f"https://drive.google.com/drive/folders/{FOLDER_B}"
SHEET_LINK = f"https://docs.google.com/spreadsheets/d/{SHEET_B}/edit"


@dataclass
class Owner:
    """The admin's chat and the module whose settings it changes."""

    chat: Chat
    shop: Shop

    async def say(self, text: str = "", button_id: str | None = None) -> list[OutboundMessage]:
        """Send one message, let the file checks finish and return everything it answered."""
        before = len(self.chat.fake.sent)
        await self.chat.send(text, button_id)
        await self.chat.settle()
        await OutboxSender(self.chat.pool, {"telegram": self.chat.fake.transport()}).send_pending()
        return self.chat.fake.sent[before:]

    async def press(self, reply: OutboundMessage, title: str) -> list[OutboundMessage]:
        [button] = [b for b in reply.buttons if b.title == title]
        return await self.say(button_id=button.id)

    async def change(self, key: str) -> OutboundMessage:
        """Open the card of ``key`` and press "Cambiar"."""
        [card] = await self.say(button_id=f"ad_s_card_{key}")
        [question] = await self.press(card, "Cambiar")
        return question

    async def rows(self) -> dict[str, object]:
        async with self.chat.pool.connection() as conn:
            return {row.key: row.value for row in await stored_settings(conn)}

    async def audits(self) -> list[tuple[str, str, dict[str, object]]]:
        async with self.chat.pool.connection() as conn:
            cur = await conn.execute(
                "SELECT action, subject, detail - 'channel' FROM k_audit "
                "WHERE action LIKE 'setting%' ORDER BY id"
            )
            return await cur.fetchall()


@pytest_asyncio.fixture(loop_scope="session")
async def owner(db_pool: Pool, tmp_path: Path) -> AsyncIterator[Owner]:
    shop = Shop()
    yield Owner(await start(db_pool, tmp_path, shop), shop)
    async with db_pool.connection() as conn:
        await conn.execute("DELETE FROM channel_windows WHERE recipient = %s", (OWNER,))


async def test_a_folder_link_is_checked_confirmed_and_saved(owner: Owner) -> None:
    """R-A20, R-A18: the folder's name is shown, and the new folder is used from now."""
    question = await owner.change("shop.folder_id")
    assert question.rule_id == "AD-067"

    [preview] = await owner.say(FOLDER_LINK)
    assert preview.rule_id == "AD-076"
    assert "Ejemplo B" in preview.text
    assert await owner.rows() == {}

    [done] = await owner.press(preview, "Guardar")

    assert done.rule_id == "AD-077"
    assert "desde ahora" in done.text
    assert owner.shop.current.folder_id == FOLDER_B
    assert await owner.rows() == {"shop.folder_id": FOLDER_B}
    assert await owner.audits() == [
        ("setting_changed", "shop.folder_id", {"before": FOLDER_A, "after": FOLDER_B})
    ]


@pytest.mark.parametrize(
    ("text", "rule_id"),
    [
        ("la carpeta de siempre", "AD-070"),
        (f"https://drive.google.com/drive/folders/{SHEET_A}", "AD-070"),
        ("https://drive.google.com/drive/folders/folder-zzzzzzzz", "AD-072"),
    ],
    ids=["not a link", "not a folder", "cannot open"],
)
async def test_a_folder_that_cannot_be_used_is_not_saved(owner: Owner, text: str, rule_id: str) -> None:
    """R-A20: what is wrong is said and the step stays."""
    await owner.change("shop.folder_id")

    [answer] = await owner.say(text)

    assert answer.rule_id == rule_id
    assert await owner.rows() == {}
    [preview] = await owner.say(FOLDER_LINK)
    assert preview.rule_id == "AD-076"


async def test_an_unreachable_drive_says_try_again(owner: Owner) -> None:
    """R-A20: a failure a retry may fix is told apart from a refusal."""
    await owner.change("shop.folder_id")
    owner.shop.drive.failure = StorageUnavailable("down")

    [answer] = await owner.say(FOLDER_LINK)

    assert answer.rule_id == "AD-073"


def _facts(*, folder: bool, owned: bool = True, writable: bool = True) -> FileFacts:
    return FileFacts("Ajena", is_folder=folder, owned=owned, writable=writable)


@pytest.mark.parametrize(
    ("key", "target", "link", "facts", "rule_id"),
    [
        ("shop.folder_id", FOLDER_B, FOLDER_LINK, _facts(folder=True, owned=False), "AD-093"),
        ("shop.folder_id", FOLDER_B, FOLDER_LINK, _facts(folder=True, writable=False), "AD-094"),
        ("shop.folder_id", FOLDER_B, FOLDER_LINK, None, "AD-070"),
        ("shop.book", SHEET_B, SHEET_LINK, _facts(folder=False, owned=False), "AD-093"),
        ("shop.book", SHEET_B, SHEET_LINK, _facts(folder=False, writable=False), "AD-094"),
        ("shop.book", SHEET_B, SHEET_LINK, None, "AD-071"),
        ("shop.book", SHEET_A, "-", _facts(folder=False, owned=False), "AD-093"),
    ],
    ids=[
        "folder of another",
        "folder read only",
        "folder in the bin",
        "sheet of another",
        "sheet read only",
        "sheet in the bin",
        "the same sheet",
    ],
)
async def test_a_file_the_bot_may_not_use_is_not_saved(
    owner: Owner, key: str, target: str, link: str, facts: FileFacts | None, rule_id: str
) -> None:
    """R-A20, E-D211: only the account's own file that it can write in; the step stays."""
    owner.shop.drive.facts[target] = facts
    await owner.change(key)

    [answer] = await owner.say(link)

    assert answer.rule_id == rule_id
    assert facts is None or "Ajena" in answer.text
    assert titles(answer) == ["Cancelar"]
    assert await owner.rows() == {}
    owner.shop.drive.facts.clear()
    [next_step] = await owner.say(link)
    assert next_step.rule_id in {"AD-074", "AD-076"}


async def test_a_new_sheet_asks_which_of_its_tabs(owner: Owner) -> None:
    """R-A20, E-D203: file and tab change together, the tab picked from the file's own."""
    await owner.change("shop.book")

    [tabs] = await owner.say(SHEET_LINK)
    assert tabs.rule_id == "AD-074"
    assert titles(tabs) == ["2027", "Cancelar"]
    [preview] = await owner.press(tabs, "2027")
    assert "Pestaña «2027»" in preview.text
    assert "Hoja ejemplo" in preview.text
    await owner.press(preview, "Guardar")

    assert (owner.shop.current.book.spreadsheet_id, owner.shop.current.book.tab) == (SHEET_B, "2027")
    assert owner.shop.current.book.first_row == 7


async def test_a_dash_keeps_the_file_and_the_tab_can_be_typed(owner: Owner) -> None:
    """R-A20: the yearly tab changes without pasting the link again."""
    await owner.change("shop.book")
    await owner.say("-")

    [unknown] = await owner.say("2031")
    assert unknown.rule_id == "AD-075"
    [preview] = await owner.say("2027")
    await owner.press(preview, "Guardar")

    assert (owner.shop.current.book.spreadsheet_id, owner.shop.current.book.tab) == (SHEET_A, "2027")


async def test_many_tabs_come_in_pages(owner: Owner) -> None:
    """R-A15: eight tabs to a page, then "Más"."""
    owner.shop.drive.sheets[SHEET_B] = [f"T{n}" for n in range(1, 11)]
    await owner.change("shop.book")

    [first] = await owner.say(SHEET_LINK)
    assert titles(first) == [*(f"T{n}" for n in range(1, 9)), "Más", "Cancelar"]
    [second] = await owner.press(first, "Más")

    assert titles(second) == ["T9", "T10", "Más", "Cancelar"]


async def test_a_value_the_model_refuses_is_not_saved(owner: Owner) -> None:
    """R-A17: the module's own check, with its own words."""
    await owner.change("shop.book")
    await owner.say("-")

    [refused] = await owner.say("Copia")

    assert refused.rule_id == "SH-5"
    assert await owner.rows() == {}


@pytest.mark.parametrize("text", ["siete", "3", "9999999"])
async def test_a_bad_number_says_what_is_expected(owner: Owner, text: str) -> None:
    """R-A17: not a number, under the minimum and over-long are all refused."""
    await owner.change("shop.book.first_row")

    [answer] = await owner.say(text)

    assert answer.rule_id == "SH-6"
    assert await owner.rows() == {}


async def test_original_removes_the_stored_value(owner: Owner) -> None:
    """R-A16: "Original" goes back to the host file's value."""
    await owner.change("shop.book.first_row")
    [preview] = await owner.say("9")
    await owner.press(preview, "Guardar")
    [card] = await owner.say(button_id="ad_s_card_shop.book.first_row")
    assert "cambiado el" in card.text

    [question] = await owner.press(card, "Original")
    [done] = await owner.press(question, "Sí, volver")

    assert done.rule_id == "AD-079"
    assert owner.shop.current.book.first_row == 7
    assert await owner.rows() == {}
    assert (await owner.audits())[-1] == (
        "setting_restored",
        "shop.book.first_row",
        {"before": 9, "after": 7},
    )


async def test_saving_the_original_value_stores_nothing(owner: Owner) -> None:
    """R-A16: only changes are stored."""
    await owner.change("shop.folder_id")
    [preview] = await owner.say(f"https://drive.google.com/drive/folders/{FOLDER_A}")
    await owner.press(preview, "Guardar")

    assert await owner.rows() == {}


async def test_an_original_that_now_clashes_is_refused(owner: Owner) -> None:
    """R-A17: restoring is checked like any change."""
    for tab_key, tab in (("shop.book", "2027"), ("shop.copy_book", "2026")):
        await owner.change(tab_key)
        await owner.say("-")
        [preview] = await owner.say(tab)
        await owner.press(preview, "Guardar")
    [card] = await owner.say(button_id="ad_s_card_shop.book")
    [question] = await owner.press(card, "Original")

    [refused] = await owner.press(question, "Sí, volver")

    assert refused.rule_id == "SH-5"
    assert owner.shop.current.book.tab == "2027"


async def test_cancel_and_an_old_guardar_change_nothing(owner: Owner) -> None:
    """R-A18: only the confirmation that is on screen saves."""
    await owner.change("shop.book.first_row")
    [preview] = await owner.say("9")
    await owner.press(preview, "Cancelar")

    [card] = await owner.press(preview, "Guardar")

    assert card.rule_id == "AD-066"
    assert await owner.rows() == {}


async def test_a_check_that_ends_after_the_person_left_says_nothing(owner: Owner) -> None:
    """R-A20: a slow check never moves someone who has gone elsewhere."""
    await owner.change("shop.folder_id")
    owner.shop.drive.answering.clear()
    await owner.chat.send(FOLDER_LINK)
    [card] = await owner.chat.send(button_id="ad_s_cancel_shop.folder_id")
    sent = len(owner.chat.fake.sent)

    owner.shop.drive.answering.set()
    await owner.chat.settle()
    await OutboxSender(owner.chat.pool, {"telegram": owner.chat.fake.transport()}).send_pending()

    assert card.rule_id == "AD-066"
    assert owner.chat.fake.sent[sent:] == []


async def test_a_command_word_is_a_tab_name_while_asked(owner: Owner) -> None:
    """R-A23: a typed answer goes to the step even when it is a command word."""
    await owner.change("shop.book")
    await owner.say("-")

    [answer] = await owner.say("admin")

    assert answer.rule_id == "AD-075"


async def test_a_check_that_ends_after_admin_was_taken_away_says_nothing(owner: Owner) -> None:
    """R-A20, R-K11: the answer to a link goes only to someone who still holds admin."""
    async with owner.chat.pool.connection() as conn:
        person = await store.add_db_person(conn, "Ana Ejemplo", telegram_user_id=900001, now=_SINCE)
        await store.grant(conn, person.profile_id, "admin", "yo", _SINCE)
    helper = Owner(Chat(owner.chat.pool, owner.chat.front_door, "telegram", person.profile_id), owner.shop)
    await helper.change("shop.folder_id")
    owner.shop.drive.answering.clear()
    await helper.chat.send(FOLDER_LINK)
    async with owner.chat.pool.connection() as conn:
        assert await store.revoke(conn, person.profile_id, "admin")
    sent = len(helper.chat.fake.sent)

    owner.shop.drive.answering.set()
    await helper.chat.settle()
    await OutboxSender(helper.chat.pool, {"telegram": helper.chat.fake.transport()}).send_pending()

    assert helper.chat.fake.sent[sent:] == []


@pytest.mark.parametrize("typed", [False, True], ids=["tapped", "typed"])
async def test_a_tab_in_use_is_not_taken_for_an_overwritten_setting(owner: Owner, typed: bool) -> None:
    """R-A20, E-D211: the refusal names the tab, saves nothing and waits for a new address."""
    owner.shop.drive.used.add("2027")
    await owner.change("shop.copy_book")
    [tabs] = await owner.say(SHEET_LINK)

    [answer] = await (owner.say("2027") if typed else owner.press(tabs, "2027"))

    assert answer.rule_id == "AD-075"
    assert "2027" in answer.text
    assert titles(answer) == ["Cancelar"]
    assert await owner.rows() == {}
    owner.shop.drive.used.clear()
    [tabs] = await owner.say(SHEET_LINK)
    [preview] = await owner.press(tabs, "2027")
    await owner.press(preview, "Guardar")
    assert owner.shop.current.copy_book.spreadsheet_id == SHEET_B


async def test_a_tab_that_cannot_be_read_is_not_saved(owner: Owner) -> None:
    """R-A20: an unchecked tab is never offered to be saved."""
    await owner.change("shop.copy_book")
    [tabs] = await owner.say(SHEET_LINK)
    owner.shop.drive.failure = StorageUnavailable("down")

    [answer] = await owner.press(tabs, "2027")

    assert answer.rule_id == "AD-073"
    assert await owner.rows() == {}


async def test_the_models_refusal_comes_before_the_tabs_content(owner: Owner) -> None:
    """R-A17, R-A20: the book's own tab is refused as the book, not as a tab in use."""
    book = owner.shop.current.book.tab
    owner.shop.drive.used.add(book)
    await owner.change("shop.copy_book")
    await owner.say("-")

    [answer] = await owner.say(book)

    assert answer.rule_id == "SH-5"


async def test_a_very_long_file_name_is_cut_in_the_answer(owner: Owner) -> None:
    """R-A20: the answer still fits one message."""
    long_name = "n" * 5000
    owner.shop.drive.facts[FOLDER_B] = FileFacts(long_name, is_folder=True, owned=False, writable=True)
    await owner.change("shop.folder_id")

    [answer] = await owner.say(FOLDER_LINK)

    assert answer.rule_id == "AD-093"
    assert len(answer.text) < 300


async def test_a_page_turn_drops_the_tab_check_still_running(owner: Owner) -> None:
    """R-A20: no preview arrives over a list the person has moved on to."""
    owner.shop.drive.sheets[SHEET_B] = [f"T{n}" for n in range(1, 11)]
    await owner.change("shop.copy_book")
    [first] = await owner.say(SHEET_LINK)
    [tab] = [button for button in first.buttons if button.title == "T1"]
    [more] = [button for button in first.buttons if button.title == "Más"]
    owner.shop.drive.answering.clear()
    await owner.chat.send(button_id=tab.id)
    [second] = await owner.chat.send(button_id=more.id)
    sent = len(owner.chat.fake.sent)

    owner.shop.drive.answering.set()
    await owner.chat.settle()
    await OutboxSender(owner.chat.pool, {"telegram": owner.chat.fake.transport()}).send_pending()

    assert titles(second) == ["T9", "T10", "Más", "Cancelar"]
    assert owner.chat.fake.sent[sent:] == []
    assert await owner.rows() == {}
    [preview] = await owner.press(second, "T9")
    assert preview.rule_id == "AD-076"


async def test_a_second_tab_pressed_during_a_check_wins(owner: Owner) -> None:
    """R-A20: the list stays usable while a tab is checked, and the last pick is previewed."""
    owner.shop.drive.sheets[SHEET_B] = ["T1", "T2"]
    await owner.change("shop.copy_book")
    [tabs] = await owner.say(SHEET_LINK)
    first, second = tabs.buttons[:2]
    owner.shop.drive.answering.clear()
    await owner.chat.send(button_id=first.id)
    await owner.chat.send(button_id=second.id)
    sent = len(owner.chat.fake.sent)

    owner.shop.drive.answering.set()
    await owner.chat.settle()
    await OutboxSender(owner.chat.pool, {"telegram": owner.chat.fake.transport()}).send_pending()

    [preview] = owner.chat.fake.sent[sent:]
    assert preview.rule_id == "AD-076"
    assert "«T2»" in preview.text


async def test_a_tab_list_opened_before_the_file_name_still_previews(owner: Owner) -> None:
    """R-A20: a list left open across the release shows the tab, with no title line."""
    await owner.change("shop.book")
    [tabs] = await owner.say(SHEET_LINK)
    async with owner.chat.pool.connection() as conn:
        await conn.execute("UPDATE k_focus SET state = state - 'name'")

    [preview] = await owner.press(tabs, "2027")

    assert preview.rule_id == "AD-076"
    assert "Hoja ejemplo" not in preview.text
    assert "Pestaña «2027»" in preview.text
