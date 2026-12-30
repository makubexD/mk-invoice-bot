"""Admin → SUNAT: the owner's switch of the real lookups, over ``config.yaml`` (R-A37)."""

from collections.abc import AsyncIterator
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, cast

import pytest
import pytest_asyncio
from code_key import CODE_KEY
from fastapi import FastAPI

from integration.admin_chat import OWNER, Channel, Chat, Pool, titles
from integration.settings_shop import EXAMPLE_CONFIG
from invoicebot import app
from invoicebot.channels.base import OutboundMessage
from invoicebot.config.loader import load_config
from invoicebot.erp_seams import LateSeams
from invoicebot.kernel.module_control import SunatFacts
from invoicebot.kernel.module_setup import SUNAT_LOOKUPS
from invoicebot.kernel.setting_store import StoredSetting, delete_setting, save_setting, stored_settings
from invoicebot.kernel.wiring import ModuleDeps, erp_wiring
from invoicebot.modules import AVAILABLE
from invoicebot.settings import Settings
from invoicebot.store import kv
from invoicebot.store.fetch_attempts import record_attempt
from invoicebot.store.invoices import create_invoice
from invoicebot.store.retention import prune
from invoicebot.sunat.credits import CREDITS_KEY, record_credits

pytestmark = pytest.mark.usefixtures("empty_settings")
_ASYNC = pytest.mark.asyncio(loop_scope="session")


class _Control:
    """The port's fake: only what the SUNAT screen asks."""

    def __init__(self) -> None:
        self.facts = SunatFacts(real=True, paid=False, starts=True, low_credits=20)
        self.restarts = 0
        self.credits: int | None = None
        self.unconfirmed = False

    def sunat_facts(self) -> SunatFacts:
        return self.facts

    async def perunio_credits(self, conn: Any) -> int | None:
        return self.credits

    async def perunio_unconfirmed(self, conn: Any) -> bool:
        return self.unconfirmed

    def restart(self) -> None:
        self.restarts += 1


@pytest.fixture
def control() -> _Control:
    return _Control()


@pytest_asyncio.fixture(loop_scope="session", params=["telegram", "whatsapp"])
async def chat(
    db_pool: Pool, tmp_path: Path, control: _Control, request: pytest.FixtureRequest
) -> AsyncIterator[Chat]:
    """The owner's chat with the admin alone."""
    channel: Channel = request.param
    async with db_pool.connection() as conn:
        for table in ("outbox", "k_grants", "k_audit", "k_focus", "k_people"):
            await conn.execute(f"DELETE FROM {table}")  # noqa: S608 - fixed table names
    (tmp_path / "erp.yaml").write_text("enabled: [admin]\n", encoding="utf-8")
    cfg = load_config(EXAMPLE_CONFIG)
    deps = ModuleDeps(cast(Any, object()), cfg.owner.ruc, control=cast(Any, control))
    erp = await erp_wiring(db_pool, tmp_path, cfg, AVAILABLE, code_key=CODE_KEY, deps=deps)
    assert erp is not None
    yield Chat(db_pool, erp.front_door, channel)
    async with db_pool.connection() as conn:
        await conn.execute("DELETE FROM channel_windows WHERE recipient = %s", (OWNER,))


async def _card(chat: Chat) -> OutboundMessage:
    [menu] = await chat.send("/admin")
    assert len(menu.buttons) <= 10
    [card] = await chat.press(menu, "SUNAT")
    return card


async def _stored(db_pool: Pool) -> dict[str, object]:
    async with db_pool.connection() as conn:
        return {row.key: row.value for row in await stored_settings(conn)}


async def _confirmed(chat: Chat, button: str) -> OutboundMessage:
    [question] = await chat.press(await _card(chat), button)
    [done] = await chat.press(question, "Confirmar")
    await chat.settle()
    return done


@_ASYNC
@pytest.mark.parametrize(
    ("facts", "state", "downloads"),
    [
        (
            SunatFacts(real=False, paid=False, starts=True, low_credits=20),
            "SUNAT: de prueba",
            "Descargas ahora: apagadas.",
        ),
        (
            SunatFacts(real=True, paid=False, starts=True, low_credits=20),
            "SUNAT: encendidas.",
            "Descargas ahora: apagadas.",
        ),
        (
            SunatFacts(real=True, paid=True, starts=True, low_credits=20),
            "SUNAT: encendidas.",
            "Descargas ahora: activas y se pagan.",
        ),
    ],
    ids=["fake", "free", "paid"],
)
async def test_the_card_says_what_is_free_and_what_is_paid(
    chat: Chat, control: _Control, facts: SunatFacts, state: str, downloads: str
) -> None:
    """R-A37: the state from ``config.yaml``, that a lookup is free and a download paid."""
    control.facts = facts

    card = await _card(chat)

    assert card.rule_id == "AD-660"
    assert state in card.text
    assert downloads in card.text
    assert "gratis" in card.text
    assert "Original" not in titles(card)


@_ASYNC
@pytest.mark.parametrize(
    ("paid", "stored", "shown", "warns"),
    [
        (True, 150, "Créditos de Perunio: 150.", False),
        (True, 21, "Créditos de Perunio: 21.", False),
        (True, 20, "Créditos de Perunio: 20.", True),
        (True, 5, "Créditos de Perunio: 5.", True),
        (True, None, "aún no se leyó ninguno", False),
        (False, 5, "", False),
        (False, None, "", False),
    ],
    ids=["plenty", "just_above", "at_threshold", "below", "paid_never_read", "no_key_old_reading", "no_key"],
)
async def test_the_card_shows_perunio_credits_and_warns_when_low(
    chat: Chat, control: _Control, paid: bool, stored: int | None, shown: str, warns: bool
) -> None:
    """R-S13, R-A37: with the key, the credits left and the warning at ``low_credits`` or fewer."""
    control.facts = SunatFacts(real=True, paid=paid, starts=True, low_credits=20)
    control.credits = stored

    card = await _card(chat)

    assert ("Créditos de Perunio" in card.text) is bool(shown)
    assert shown in card.text
    assert ("Quedan pocos créditos (el aviso salta con 20 o menos)" in card.text) is warns


@_ASYNC
async def test_the_app_control_reads_the_stored_credits(db_pool: Pool) -> None:
    """R-S7, R-A37: the running app's control gives the credits the last download recorded."""
    control = app._AppModuleControl(
        FastAPI(),
        load_config(EXAMPLE_CONFIG),
        Settings(config_path=EXAMPLE_CONFIG, data_dir=EXAMPLE_CONFIG.parent),
        cast(Any, object()),
        cast(Any, object()),
        cast(Any, object()),
        (),
        SunatFacts(real=True, paid=True, starts=True, low_credits=20),
        LateSeams(),
        None,
    )
    async with db_pool.connection() as conn:
        await kv.delete(conn, CREDITS_KEY)
        assert await control.perunio_credits(conn) is None
        await record_credits(conn, 42, datetime.now(UTC))
        assert await control.perunio_credits(conn) == 42
        await kv.delete(conn, CREDITS_KEY)


@_ASYNC
async def test_the_card_marks_the_credits_when_the_last_try_is_unconfirmed(
    chat: Chat, control: _Control
) -> None:
    """AD-674, R-S5, R-S7: the credits figure says the last Perunio try is unconfirmed, maybe charged."""
    control.facts = SunatFacts(real=True, paid=True, starts=True, low_credits=20)
    control.credits = 150
    control.unconfirmed = True

    card = await _card(chat)

    assert "Créditos de Perunio: 150 (último intento sin confirmar, quizá cobrado)." in card.text


@_ASYNC
async def test_the_app_control_flags_an_unconfirmed_try_newer_than_the_credits(db_pool: Pool) -> None:
    """R-S5, R-S7: a `missing_docs` try after the stored credits makes the figure unconfirmed, always."""
    control = app._AppModuleControl(
        FastAPI(),
        load_config(EXAMPLE_CONFIG),
        Settings(config_path=EXAMPLE_CONFIG, data_dir=EXAMPLE_CONFIG.parent),
        cast(Any, object()),
        cast(Any, object()),
        cast(Any, object()),
        (),
        SunatFacts(real=True, paid=True, starts=True, low_credits=20),
        LateSeams(),
        None,
    )
    async with db_pool.connection() as conn, conn.transaction(force_rollback=True):
        # A clean slate for the one case that needs it, undone at the end: no table-wide delete stays.
        await kv.delete(conn, CREDITS_KEY)
        await conn.execute("DELETE FROM fetch_attempts WHERE fetcher = 'perunio'")
        assert await control.perunio_unconfirmed(conn) is False
    created: list[int] = []
    try:
        async with db_pool.connection() as conn, conn.transaction():
            created.append(await create_invoice(conn, f"admin-{datetime.now(UTC).timestamp()}", "whatsapp"))
            await record_credits(conn, 42, datetime.now(UTC))
        invoice_id = created[0]
        async with db_pool.connection() as conn, conn.transaction():
            await record_attempt(conn, invoice_id, "perunio", None, "not_found", 1)
            assert await control.perunio_unconfirmed(conn) is False
        async with db_pool.connection() as conn, conn.transaction():
            await record_attempt(conn, invoice_id, "perunio", None, "missing_docs", 1)
            assert await control.perunio_unconfirmed(conn) is True
        async with db_pool.connection() as conn, conn.transaction():
            # A later attempt of any invoice that ended otherwise does not hide the unconfirmed try (R-S5).
            created.append(await create_invoice(conn, f"admin-{datetime.now(UTC).timestamp()}", "whatsapp"))
            await record_attempt(conn, created[1], "perunio", None, "not_found", 1)
            assert await control.perunio_unconfirmed(conn) is True
        async with db_pool.connection() as conn, conn.transaction():
            await record_credits(conn, 41, datetime.now(UTC))
        async with db_pool.connection() as conn:
            assert await control.perunio_unconfirmed(conn) is False
    finally:
        async with db_pool.connection() as conn, conn.transaction():
            await kv.delete(conn, CREDITS_KEY)
            await conn.execute("DELETE FROM fetch_attempts WHERE invoice_id = ANY(%s)", (created,))
            await conn.execute("DELETE FROM invoices WHERE id = ANY(%s)", (created,))
            cur = await conn.execute(
                "SELECT count(*) FROM fetch_attempts WHERE invoice_id = ANY(%s)", (created,)
            )
            assert await cur.fetchone() == (0,)


@_ASYNC
async def test_a_confirmed_switch_is_stored_audited_and_restarts(
    chat: Chat, control: _Control, db_pool: Pool
) -> None:
    """R-A37: asked twice, stored with its audit row, then one restart; paid shows off with it."""
    control.facts = SunatFacts(real=True, paid=True, starts=True, low_credits=20)
    [question] = await chat.press(await _card(chat), "Apagar")
    assert question.rule_id == "AD-667"
    assert await _stored(db_pool) == {}

    [done] = await chat.press(question, "Confirmar")
    await chat.settle()

    assert done.rule_id == "AD-622"
    assert await _stored(db_pool) == {SUNAT_LOOKUPS: False}
    assert control.restarts == 1
    card = await _card(chat)
    assert "Descargas ahora: apagadas." in card.text
    assert titles(card) == ["Encender", "Original", "Volver"]
    async with db_pool.connection() as conn:
        cur = await conn.execute("SELECT subject FROM k_audit WHERE action = 'sunat_switched'")
        assert await cur.fetchall() == [(SUNAT_LOOKUPS,)]
    [again] = await chat.press(question, "Confirmar")  # the old button
    assert again.rule_id == "AD-660"
    assert control.restarts == 1


@_ASYNC
@pytest.mark.parametrize(("paid", "rule_id"), [(False, "AD-668"), (True, "AD-669")], ids=["free", "paid"])
async def test_original_gives_the_choice_back_to_the_file(
    chat: Chat, control: _Control, db_pool: Pool, paid: bool, rule_id: str
) -> None:
    """R-A37: "Original" says when the file pays, removes the row and restarts; "on" never pays."""
    control.facts = SunatFacts(real=True, paid=paid, starts=True, low_credits=20)
    await _confirmed(chat, "Apagar")
    await _confirmed(chat, "Encender")
    assert "Descargas ahora: apagadas." in (await _card(chat)).text
    [question] = await chat.press(await _card(chat), "Original")
    assert question.rule_id == rule_id

    [done] = await chat.press(question, "Confirmar")
    await chat.settle()

    assert done.rule_id == "AD-654"
    assert await _stored(db_pool) == {}
    assert control.restarts == 3
    [again] = await chat.press(question, "Confirmar")  # the old button
    assert again.rule_id == "AD-660"
    assert control.restarts == 3


@_ASYNC
async def test_original_is_refused_while_the_file_alone_cannot_start(
    chat: Chat, control: _Control, db_pool: Pool
) -> None:
    """R-A37: removing the switch would leave a bot that does not start, so the row stays."""
    await _confirmed(chat, "Apagar")
    control.facts = SunatFacts(real=True, paid=False, starts=False, low_credits=20)

    [refused] = await chat.press(await _card(chat), "Original")

    assert refused.rule_id == "AD-670"
    assert await _stored(db_pool) == {SUNAT_LOOKUPS: False}
    assert control.restarts == 1


@_ASYNC
async def test_the_file_s_test_port_can_be_switched_either_way(chat: Chat, control: _Control) -> None:
    """R-A37: neither on nor off, so both switches are offered."""
    control.facts = SunatFacts(real=False, paid=False, starts=True, low_credits=20)

    assert titles(await _card(chat)) == ["Encender", "Apagar", "Volver"]


@_ASYNC
async def test_another_admin_only_looks(chat: Chat, control: _Control, db_pool: Pool) -> None:
    """R-A37, R-A35: no switch for another admin, and an open one's button does nothing."""
    [question] = await chat.press(await _card(chat), "Apagar")
    chat.role = "admin"

    [refused] = await chat.press(question, "Confirmar")
    await chat.settle()

    assert refused.rule_id == "AD-156"
    assert titles(await _card(chat)) == ["Volver"]
    assert await _stored(db_pool) == {}
    assert control.restarts == 0


async def _store(db_pool: Pool, value: bool | None) -> None:
    """Change the stored switch behind the owner's back, as a second chat or a restart would."""
    async with db_pool.connection() as conn:
        if value is None:
            await delete_setting(conn, SUNAT_LOOKUPS)
        else:
            await save_setting(conn, StoredSetting(SUNAT_LOOKUPS, value, OWNER, datetime.now(UTC)))


@_ASYNC
async def test_a_switch_made_since_the_question_changes_nothing(
    chat: Chat, control: _Control, db_pool: Pool
) -> None:
    """R-A37: the same switch stored since the question is not stored again, nor restarted."""
    [question] = await chat.press(await _card(chat), "Apagar")
    await _store(db_pool, False)

    [card] = await chat.press(question, "Confirmar")

    assert card.rule_id == "AD-660"
    assert await _stored(db_pool) == {SUNAT_LOOKUPS: False}
    assert control.restarts == 0


@_ASYNC
@pytest.mark.parametrize("changed", [True, None], ids=["other-value", "deleted"])
async def test_original_confirmed_after_the_choice_changed_keeps_the_row(
    chat: Chat, control: _Control, db_pool: Pool, changed: bool | None
) -> None:
    """R-A37: a stale "Confirmar" never deletes a row that changed since the question."""
    await _confirmed(chat, "Apagar")
    [question] = await chat.press(await _card(chat), "Original")
    await _store(db_pool, changed)

    [card] = await chat.press(question, "Confirmar")

    assert card.rule_id == "AD-660"
    assert await _stored(db_pool) == ({} if changed is None else {SUNAT_LOOKUPS: changed})
    assert control.restarts == 1


@_ASYNC
async def test_original_confirmed_after_the_file_stopped_starting_keeps_the_row(
    chat: Chat, control: _Control, db_pool: Pool
) -> None:
    """R-A37: the file alone could not start any more at "Confirmar", so the row stays."""
    await _confirmed(chat, "Apagar")
    [question] = await chat.press(await _card(chat), "Original")
    control.facts = SunatFacts(real=True, paid=False, starts=False, low_credits=20)

    [refused] = await chat.press(question, "Confirmar")

    assert refused.rule_id == "AD-670"
    assert await _stored(db_pool) == {SUNAT_LOOKUPS: False}
    assert control.restarts == 1


@_ASYNC
async def test_the_history_shows_a_switch_with_its_values_and_channel(chat: Chat, db_pool: Pool) -> None:
    """R-A40: the owner reads who switched what, from which value to which, and on which channel."""
    await _confirmed(chat, "Apagar")
    [history] = await chat.send(button_id="ad_s_hist_0")
    assert history.rule_id == "AD-691"
    assert "(1)" in history.text
    assert "cambió las búsquedas SUNAT" in history.text
    assert f"{SUNAT_LOOKUPS}: — → no · {chat.channel}" in history.text
    async with db_pool.connection() as conn:
        cur = await conn.execute("SELECT detail FROM k_audit WHERE action = 'sunat_switched'")
        assert await cur.fetchall() == [({"before": None, "after": False, "via": chat.channel},)]


@_ASYNC
async def test_the_history_is_empty_and_owner_only(chat: Chat) -> None:
    """R-A40: nothing yet says so; a person who is not the owner is refused."""
    [empty] = await chat.send(button_id="ad_s_hist_0")
    assert empty.rule_id == "AD-692"
    chat.role = "admin"
    [refused] = await chat.send(button_id="ad_s_hist_0")
    assert refused.rule_id == "AD-693"


@_ASYNC
async def test_the_history_keeps_fifty_rows_whole_in_pages_and_a_year(chat: Chat, db_pool: Pool) -> None:
    """R-A40: the newest 50, newest first, each page whole (no cut line); older than 12 months is dropped."""
    long = "x" * 38
    async with db_pool.connection() as conn:
        await conn.execute(
            "INSERT INTO k_audit (at, actor_profile_id, module, action, subject, detail) "
            "SELECT now() - make_interval(mins => n), %s, 'admin', 'text_changed', 'row' || n, "
            "jsonb_build_object('before', %s::text, 'after', %s::text, 'via', 'telegram') "
            "FROM generate_series(1, 60) n",
            (OWNER, long, long),
        )
        await conn.execute(
            "INSERT INTO k_audit (at, actor_profile_id, module, action, subject) "
            "VALUES (now() - interval '13 months', %s, 'admin', 'grant', 'old'), "
            "(now() - interval '13 months', %s, 'expenses', 'grant', 'other')",
            (OWNER, OWNER),
        )
    seen: list[str] = []
    [page] = await chat.send(button_id="ad_s_hist_0")
    while True:
        assert "…" not in page.text
        assert len(page.text) <= 1024
        seen += [word.removesuffix(":") for word in page.text.split() if word.startswith("row")]
        more = [b for b in page.buttons if b.title == "Más"]
        if not more:
            break
        [page] = await chat.send(button_id=more[0].id)
    assert seen == [f"row{n}" for n in range(1, 51)]
    [clamped] = await chat.send(button_id="ad_s_hist_99")
    assert "row50:" in clamped.text
    async with db_pool.connection() as conn:
        await prune(conn, load_config(EXAMPLE_CONFIG).ops.retention_days)
        cur = await conn.execute("SELECT module, subject FROM k_audit WHERE subject IN ('old', 'other')")
        assert await cur.fetchall() == [("expenses", "other")]
