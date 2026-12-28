"""Admin → Ajustes: the percent, text, time and choice kinds (admin spec R-A17 to R-A19)."""

from collections.abc import AsyncIterator, Mapping, Sequence
from datetime import UTC, datetime, time
from decimal import Decimal
from pathlib import Path

import pytest
import pytest_asyncio
from pydantic import BaseModel, ConfigDict, Field

from integration.admin_chat import OWNER, Chat, Pool, titles
from integration.settings_shop import Shop, start
from integration.test_admin_settings_change import Owner
from invoicebot.channels.base import OutboundMessage
from invoicebot.kernel.access import Roles
from invoicebot.kernel.config import ErpConfig
from invoicebot.kernel.live_settings import (
    EXPENSES,
    PURCHASES,
    SALES,
    SCHEDULES,
    ChoiceKind,
    DayKind,
    LiveSection,
    PercentKind,
    Setting,
    TextKind,
    TimeKind,
)
from invoicebot.kernel.registry import Module
from invoicebot.kernel.setting_store import StoredSetting, save_setting
from invoicebot.kernel.text_check import LABEL
from invoicebot.kernel.texts import Catalog
from invoicebot.kernel.wiring import ModuleDeps
from invoicebot.modules.admin import settings_screens

pytestmark = [pytest.mark.asyncio(loop_scope="session"), pytest.mark.usefixtures("empty_settings")]

TRADE_YAML = """
enabled: [admin, shop]
modules:
  shop: {}
"""
_LABELS = {
    "SH-1": "Margen",
    "SH-2": "Prefijo",
    "SH-3": "Hora resumen",
    "SH-4": "Código efectivo",
    "SH-5": "Cuenta habitual",
    "SH-6": "Día de cierre",
    "SH-7": "Día de revisión",
    "SH-8": "Nota",
}
CATALOG = Catalog("SH-", _LABELS, title="Tienda", kinds=dict.fromkeys(_LABELS, LABEL))


class TradeSettings(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    margin_pct: Decimal = Field(Decimal(10), ge=0, le=100)
    prefix: str = "COT"
    summary_at: time = time(8, 0)
    cash_code: str = "Efectivo"
    note: str = ""
    account: str | None = None
    close_day: int = Field(3, ge=1, le=28)
    check_day: int = Field(3, ge=1, le=28)


#: Ten made-up accounts, so the list needs a second page.
ACCOUNTS = tuple((f"ACC{n}", f"Cuenta {n}") for n in range(1, 11))


def _accounts(_texts: Mapping[str, str]) -> Sequence[tuple[str, str]]:
    return ACCOUNTS


def _items() -> tuple[Setting, ...]:
    return (
        Setting("shop.margin_pct", SALES, "SH-1", PercentKind()),
        Setting("shop.prefix", PURCHASES, "SH-2", TextKind()),
        Setting("shop.summary_at", SCHEDULES, "SH-3", TimeKind()),
        Setting("shop.cash_code", EXPENSES, "SH-4", TextKind()),
        Setting("shop.account", SALES, "SH-5", ChoiceKind(_accounts)),
        Setting("shop.close_day", SCHEDULES, "SH-6", DayKind()),
        Setting("shop.check_day", SCHEDULES, "SH-7", DayKind(monthly=True)),
        Setting("shop.note", SALES, "SH-8", TextKind(60)),
    )


class Trade(Shop):
    """A made-up module with one setting of each of A4's single-value kinds."""

    def build(self, erp: ErpConfig, roles: Roles, deps: ModuleDeps | None) -> Module:
        self.section = LiveSection(erp.modules["shop"], TradeSettings.model_validate, _items())
        return Module(
            name="shop",
            area="admin",
            title="Tienda",
            commands=(),
            button_prefix="sh_",
            handle=_ignore,
            catalog=CATALOG,
            settings=self.section,
        )


async def _ignore(*_args: object) -> None:
    return None


@pytest_asyncio.fixture(loop_scope="session")
async def owner(db_pool: Pool, tmp_path: Path) -> AsyncIterator[Owner]:
    trade = Trade()
    yield Owner(await start(db_pool, tmp_path, trade, yaml_text=TRADE_YAML), trade)
    async with db_pool.connection() as conn:
        await conn.execute("DELETE FROM channel_windows WHERE recipient = %s", (OWNER,))


async def _save(owner: Owner, key: str, typed: str) -> OutboundMessage:
    await owner.change(key)
    [preview] = await owner.say(typed)
    assert preview.rule_id == "AD-076", preview.text
    [done] = await owner.press(preview, "Guardar")
    return done


@pytest.mark.parametrize(
    ("key", "saved", "restored"),
    [("shop.close_day", "AD-084", "AD-085"), ("shop.check_day", "AD-601", "AD-602")],
)
async def test_a_day_says_when_it_applies(owner: Owner, key: str, saved: str, restored: str) -> None:
    """R-A25, E-D250: a daily day may wait for tomorrow, the month's one for next month."""
    done = await _save(owner, key, "7")
    assert done.rule_id == saved
    [card] = await owner.say(button_id=f"ad_s_card_{key}")
    [question] = await owner.press(card, "Original")

    [back] = await owner.press(question, "Sí, volver")

    assert back.rule_id == restored
    assert await owner.rows() == {}


@pytest.mark.parametrize(
    ("typed", "stored"), [("12", "12"), ("12,5", "12.5"), ("12.50%", "12.50"), ("0 %", "0")]
)
async def test_a_percent_is_saved_with_its_decimals(owner: Owner, typed: str, stored: str) -> None:
    """R-A17, E-D207: up to two decimals, a comma or a point, and an optional % sign."""
    done = await _save(owner, "shop.margin_pct", typed)

    assert done.rule_id == "AD-077"
    assert await owner.rows() == {"shop.margin_pct": stored}


@pytest.mark.parametrize(
    ("key", "typed", "refusal"),
    [
        ("shop.margin_pct", "-1", "AD-080"),
        ("shop.margin_pct", "abc", "AD-080"),
        ("shop.margin_pct", "1.234", "AD-080"),
        ("shop.margin_pct", "101", "AD-080"),
        ("shop.prefix", "una\nlinea mas", "AD-081"),
        ("shop.prefix", "x" * 41, "AD-081"),
        ("shop.note", "x" * 61, "AD-081"),
        ("shop.summary_at", "24:00", "AD-082"),
        ("shop.summary_at", "8", "AD-082"),
        ("shop.summary_at", "08:60", "AD-082"),
    ],
)
async def test_a_refused_value_saves_nothing_and_keeps_the_step(
    owner: Owner, key: str, typed: str, refusal: str
) -> None:
    """R-A17: the bot says what it expects and the next answer is still taken."""
    await owner.change(key)

    [refused] = await owner.say(typed)

    assert refused.rule_id == refusal
    assert await owner.rows() == {}
    [preview] = await owner.say("9:30" if key == "shop.summary_at" else "5")
    assert preview.rule_id == "AD-076"


async def test_a_setting_with_its_own_limit_takes_a_longer_text(owner: Owner) -> None:
    """R-A17, R-E31: a list of addresses is longer than the usual short line, and the ask says so."""
    ask = await owner.change("shop.note")
    assert "60" in ask.text

    await _save(owner, "shop.note", "x" * 60)

    assert "x" * 60 in str(await owner.rows())


async def test_a_text_is_saved_trimmed_even_when_it_is_a_command_word(owner: Owner) -> None:
    """R-A17, R-A23: "gastos" typed here is the value, not the command."""
    await _save(owner, "shop.prefix", "  gastos  ")

    assert await owner.rows() == {"shop.prefix": "gastos"}


async def test_one_admin_saving_the_same_text_again_keeps_who_and_when(owner: Owner) -> None:
    """R-G50: saving the same value keeps the first admin's row, yet audits the second admin."""
    await _save(owner, "shop.prefix", "gastos")
    async with owner.chat.pool.connection() as conn:
        cur = await conn.execute(
            "SELECT changed_by, changed_at FROM k_settings WHERE key = %s", ("shop.prefix",)
        )
        stored = await cur.fetchone()
        await conn.execute(
            "INSERT INTO k_grants (profile_id, area, granted_by) VALUES ('ana', 'admin', 'yo')"
        )
    assert stored is not None
    ana = Owner(Chat(owner.chat.pool, owner.chat.front_door, "telegram", person="ana"), owner.shop)

    await _save(ana, "shop.prefix", "gastos")

    async with owner.chat.pool.connection() as conn:
        cur = await conn.execute(
            "SELECT changed_by, changed_at FROM k_settings WHERE key = %s", ("shop.prefix",)
        )
        kept = await cur.fetchone()
        cur = await conn.execute(
            "SELECT actor_profile_id, action, subject, at FROM k_audit "
            "WHERE action = 'setting_changed' ORDER BY id"
        )
        audits = await cur.fetchall()
        await conn.execute("DELETE FROM channel_windows WHERE recipient = 'ana'")
    assert kept == stored
    assert [(actor, action, subject) for actor, action, subject, _at in audits] == [
        (OWNER, "setting_changed", "shop.prefix"),
        ("ana", "setting_changed", "shop.prefix"),
    ]
    assert audits[1][3] > stored[1]


@pytest.mark.parametrize("typed", ["7:05", "07:05"])
async def test_a_time_is_saved_and_says_when_it_applies(owner: Owner, typed: str) -> None:
    """R-A18, E-D208: a time's confirmation names tomorrow, and the card shows hour and minute."""
    done = await _save(owner, "shop.summary_at", typed)

    assert done.rule_id == "AD-084"
    assert await owner.rows() == {"shop.summary_at": "07:05"}
    [card] = await owner.say(button_id="ad_s_card_shop.summary_at")
    assert card.text.endswith("07:05")

    [question] = await owner.press(card, "Original")
    [restored] = await owner.press(question, "Sí, volver")
    assert restored.rule_id == "AD-085"
    assert await owner.rows() == {}


async def test_ajustes_lists_the_groups_that_hold_a_setting_in_order(owner: Owner) -> None:
    """R-A19: only groups with a setting, in the spec's order, each row with its value."""
    [home] = await owner.say(button_id="ad_s_home")

    assert titles(home) == [
        "Horarios",
        "Ventas",
        "Compras",
        "Gastos",
        "WhatsApp",
        "Google",
        "Captura",
        "Historial",
        "Volver",
    ]
    [sales] = await owner.press(home, "Ventas")
    assert [b.description for b in sales.buttons][:1] == ["10%"]


async def test_ajustes_pages_its_groups_when_historial_does_not_fit(
    owner: Owner, monkeypatch: pytest.MonkeyPatch
) -> None:
    """R-A40: a list holds LIST_ROWS rows; what does not fit with "Volver" is on a second list."""
    monkeypatch.setattr(settings_screens, "LIST_ROWS", 5)

    [first] = await owner.say(button_id="ad_s_home")
    assert titles(first) == ["Horarios", "Ventas", "Compras", "Más", "Volver"]

    [second] = await owner.press(first, "Más")
    assert titles(second) == ["Gastos", "WhatsApp", "Google", "Captura", "Historial", "Volver"]


async def test_a_choice_is_picked_by_button_saved_and_audited(owner: Owner) -> None:
    """R-A17, R-A18, E-D206: the options come from the module; no value shows "ninguno"."""
    [card] = await owner.say(button_id="ad_s_card_shop.account")
    assert card.text.endswith("ninguno")
    [options] = await owner.press(card, "Cambiar")
    assert options.rule_id == "AD-083"
    assert titles(options)[-3:] == ["Cuenta 8", "Más", "Cancelar"]

    [second] = await owner.press(options, "Más")
    assert titles(second) == ["Cuenta 9", "Cuenta 10", "Más", "Cancelar"]
    [preview] = await owner.press(second, "Cuenta 10")
    assert preview.text.endswith("Cuenta 10")
    [done] = await owner.press(preview, "Guardar")

    assert done.rule_id == "AD-077"
    assert await owner.rows() == {"shop.account": "ACC10"}
    assert await owner.audits() == [("setting_changed", "shop.account", {"before": None, "after": "ACC10"})]


async def test_an_older_guardar_does_not_save_a_newer_value(owner: Owner) -> None:
    """R-A18: "Guardar" saves only the value its own message showed."""
    await owner.change("shop.margin_pct")
    [older] = await owner.say("12")
    await owner.change("shop.margin_pct")
    [newer] = await owner.say("15")

    [card] = await owner.press(older, "Guardar")

    assert card.rule_id == "AD-066"
    assert await owner.rows() == {}
    [stale] = await owner.press(newer, "Guardar")  # the card closed the newer preview too
    assert stale.rule_id == "AD-066"
    assert await owner.rows() == {}


async def test_an_older_option_does_not_pick_from_another_list(owner: Owner) -> None:
    """R-A17: an option of a list no longer open only shows the card."""
    [card] = await owner.say(button_id="ad_s_card_shop.account")
    [options] = await owner.press(card, "Cambiar")
    await owner.change("shop.prefix")

    [shown] = await owner.say(button_id=options.buttons[0].id)

    assert shown.rule_id == "AD-066"
    assert await owner.rows() == {}


async def test_a_choice_is_picked_by_its_typed_name(owner: Owner) -> None:
    """R-A17: a typed title picks the option; an unknown one keeps the step."""
    await owner.change("shop.account")
    [unknown] = await owner.say("Cuenta 99")
    assert unknown.rule_id == "AD-083"

    [preview] = await owner.say("cuenta 3")
    await owner.press(preview, "Guardar")

    assert await owner.rows() == {"shop.account": "ACC3"}


async def test_a_choice_with_no_original_value_can_be_restored(owner: Owner) -> None:
    """R-A16: restoring to no value is not a refusal."""
    await owner.change("shop.account")
    [preview] = await owner.say("Cuenta 3")
    await owner.press(preview, "Guardar")
    [card] = await owner.say(button_id="ad_s_card_shop.account")
    [question] = await owner.press(card, "Original")

    [restored] = await owner.press(question, "Sí, volver")

    assert restored.rule_id == "AD-079"
    assert await owner.rows() == {}


async def test_an_old_option_button_after_cancel_changes_nothing(owner: Owner) -> None:
    """R-A18: a list left behind only shows a screen."""
    options = await owner.change("shop.account")
    await owner.press(options, "Cancelar")

    await owner.press(options, "Cuenta 1")

    assert await owner.rows() == {}


async def test_a_value_no_longer_offered_shows_as_itself(owner: Owner) -> None:
    """R-A19: an account taken out of the list is still named on the card."""
    async with owner.chat.pool.connection() as conn:
        await save_setting(conn, StoredSetting("shop.account", "OLD", "ana", datetime.now(UTC)))
    assert owner.shop.section is not None
    owner.shop.section.load([StoredSetting("shop.account", "OLD", "ana", datetime.now(UTC))])

    [card] = await owner.say(button_id="ad_s_card_shop.account")

    assert card.text.endswith("OLD")


@pytest.mark.parametrize("typed", ["0", "29", "mañana"])
async def test_a_day_the_month_may_not_have_is_refused(owner: Owner, typed: str) -> None:
    """R-A17, R-A25: a day of the month is asked for as one, and only 1 to 28 is taken."""
    [card] = await owner.say(button_id="ad_s_card_shop.close_day")
    [asked] = await owner.press(card, "Cambiar")
    assert asked.rule_id == "AD-097"

    [refused] = await owner.say(typed)

    assert refused.rule_id == "AD-097"
    assert await owner.rows() == {}


async def test_a_day_of_the_month_is_saved_and_says_when_it_applies(owner: Owner) -> None:
    """R-A18, R-A25: a day is stored as a number."""
    done = await _save(owner, "shop.close_day", "5")

    assert done.rule_id == "AD-084"
    assert await owner.rows() == {"shop.close_day": 5}


async def test_a_value_typed_on_the_open_card_is_taken_as_a_change(owner: Owner) -> None:
    """R-A42: typing on a card without "Cambiar" gets the same preview, then "Guardar" stores it."""
    await owner.say(button_id="ad_s_card_shop.close_day")

    [preview] = await owner.say("5")

    assert preview.rule_id == "AD-076"
    assert await owner.rows() == {}
    [done] = await owner.press(preview, "Guardar")
    assert done.rule_id == "AD-084"
    assert await owner.rows() == {"shop.close_day": 5}


async def test_a_bad_value_typed_on_the_open_card_is_refused(owner: Owner) -> None:
    """R-A42: the same check as after "Cambiar"."""
    await owner.say(button_id="ad_s_card_shop.close_day")

    [refused] = await owner.say("mañana")

    assert refused.rule_id == "AD-097"
    assert await owner.rows() == {}


async def test_text_typed_on_a_choice_card_says_to_tap_cambiar(owner: Owner) -> None:
    """R-A42: a kind that needs its buttons answers with AD-892 and the card, never the home."""
    await owner.say(button_id="ad_s_card_shop.account")

    answered = await owner.say("Cuenta 2")

    assert [m.rule_id for m in answered] == ["AD-892", "AD-066"]
    assert await owner.rows() == {}


@pytest.mark.parametrize("card", ["", "ad_s_card_shop.close_day"])
async def test_the_admin_command_typed_on_a_screen_opens_the_menu(owner: Owner, card: str) -> None:
    """R-A42: "admin" on a setting card or any other settings screen is the command, never a value."""
    await owner.say(button_id=card) if card else await owner.say("/admin")

    [menu] = await owner.say("admin")

    assert menu.rule_id == "AD-001"
    assert await owner.rows() == {}
