"""Integration tests for building the ERP front door and kernel services at startup (R-K17, R-K19)."""

import logging
from collections.abc import AsyncIterator
from dataclasses import replace
from datetime import UTC, datetime, time
from functools import partial
from pathlib import Path
from typing import Any, cast

import pytest
import pytest_asyncio
from code_key import CODE_KEY
from mail_rig import FakeMail, Records
from psycopg import AsyncConnection
from psycopg_pool import AsyncConnectionPool

from invoicebot.channels.base import InboundMessage
from invoicebot.config.loader import load_config
from invoicebot.kernel.access import Roles
from invoicebot.kernel.config import ErpConfig
from invoicebot.kernel.notices import SUMMARY_AT
from invoicebot.kernel.question_sweep import QuestionWindows
from invoicebot.kernel.registry import MenuEntry, Module, ModuleContext
from invoicebot.kernel.setting_store import StoredSetting
from invoicebot.kernel.store import add_db_person, db_now
from invoicebot.kernel.text_store import StoredText, save_text, stored_texts
from invoicebot.kernel.texts import Catalog
from invoicebot.kernel.texts_es import KERNEL
from invoicebot.kernel.wiring import ErpWiring, ModuleDeps, ModuleFactory, erp_wiring
from invoicebot.modules import AVAILABLE as SHIPPED_MODULES
from invoicebot.store import ops_state
from invoicebot.sunat.fake import FakeSunat

pytestmark = pytest.mark.asyncio(loop_scope="session")

EXAMPLE_CONFIG = Path(__file__).resolve().parents[2] / "config" / "example.yaml"
#: A synthetic Telegram user id no example profile uses.
DB_TELEGRAM_ID = 900_000_001
#: A synthetic WhatsApp number a test gives to both a config profile and a database person.
SHARED_NUMBER = "51944444444"
SHADOWED_MESSAGE = "erp database person shadowed by config"


async def _ignore(ctx: ModuleContext, msg: InboundMessage) -> None:
    """A handler the wiring tests never call."""


def _demo(erp: ErpConfig, roles: Roles, deps: ModuleDeps | None) -> Module:
    return Module("demo", "ventas", "Demo", (MenuEntry("demo", "Demo"),), "de_", _ignore, Catalog("DE-", {}))


AVAILABLE: dict[str, ModuleFactory] = {"demo": _demo}


@pytest_asyncio.fixture(autouse=True, loop_scope="session")
async def no_people(db_pool: AsyncConnectionPool[AsyncConnection[Any]]) -> AsyncIterator[None]:
    """Start each test with an empty ``k_people``."""
    async with db_pool.connection() as conn:
        await conn.execute("DELETE FROM k_people")
    yield


async def _people(pool: AsyncConnectionPool[AsyncConnection[Any]]) -> dict[str, str]:
    async with pool.connection() as conn:
        cur = await conn.execute("SELECT profile_id, display_name FROM k_people WHERE active")
        return {row[0]: row[1] for row in await cur.fetchall()}


async def _wire(pool: AsyncConnectionPool[AsyncConnection[Any]], config_dir: Path) -> ErpWiring | None:
    return await erp_wiring(pool, config_dir, load_config(EXAMPLE_CONFIG), AVAILABLE, code_key=CODE_KEY)


async def test_missing_erp_yaml_turns_erp_off(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Path
) -> None:
    """R-K17 a missing erp.yaml means no module is enabled and the database is untouched."""
    assert await _wire(db_pool, tmp_path) is None
    assert await _people(db_pool) == {}


async def test_unknown_module_turns_erp_off_with_an_error(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    """R-K17 a file naming an unknown module is logged as an error and every module stays off."""
    (tmp_path / "erp.yaml").write_text("enabled: [nope]\n", encoding="utf-8")

    with caplog.at_level(logging.ERROR, logger="invoicebot.kernel.wiring"):
        assert await _wire(db_pool, tmp_path) is None

    assert any(r.levelno == logging.ERROR and "nope" in r.getMessage() for r in caplog.records)


async def test_invalid_erp_yaml_turns_erp_off_with_an_error(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    """R-K17 a file that fails validation is logged as an error and every module stays off."""
    (tmp_path / "erp.yaml").write_text("enabled: [demo]\nfocus_timeout_minutes: 0\n", encoding="utf-8")

    with caplog.at_level(logging.ERROR, logger="invoicebot.kernel.wiring"):
        assert await _wire(db_pool, tmp_path) is None

    assert any(r.levelno == logging.ERROR for r in caplog.records)
    assert await _people(db_pool) == {}


async def test_enabled_module_builds_the_front_door_and_mirrors_profiles(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Path
) -> None:
    """R-K17 an enabled module gives a front door, and k_people holds the config profiles."""
    (tmp_path / "erp.yaml").write_text("enabled: [demo]\n", encoding="utf-8")
    cfg = load_config(EXAMPLE_CONFIG)

    erp = await _wire(db_pool, tmp_path)

    assert erp is not None
    assert erp.front_door.registry.by_name("demo").area == "ventas"
    assert await _people(db_pool) == {pid: profile.name for pid, profile in cfg.profiles.items()}


async def test_enabled_module_loads_database_people_into_the_senders(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Path
) -> None:
    """R-K19 a stored database person resolves by Telegram id through the wired services."""
    (tmp_path / "erp.yaml").write_text("enabled: [demo]\n", encoding="utf-8")
    async with db_pool.connection() as conn:
        now = await db_now(conn)
        person = await add_db_person(conn, "Ana Demo", telegram_user_id=DB_TELEGRAM_ID, now=now)

    erp = await _wire(db_pool, tmp_path)

    assert erp is not None
    assert erp.services.db_senders.resolve("telegram", str(DB_TELEGRAM_ID)) == person.profile_id


@pytest.mark.parametrize(
    "deps", [ModuleDeps(FakeSunat({}, {}), "20999999990"), None], ids=["given", "omitted"]
)
async def test_factory_receives_the_callers_deps(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Path, deps: ModuleDeps | None
) -> None:
    """R-K2 a module factory gets the very deps the caller passed, or None when it passes none."""
    (tmp_path / "erp.yaml").write_text("enabled: [demo]\n", encoding="utf-8")
    seen: list[ModuleDeps | None] = []

    def recording(erp: ErpConfig, roles: Roles, received: ModuleDeps | None) -> Module:
        seen.append(received)
        return _demo(erp, roles, received)

    kwargs = {} if deps is None else {"deps": deps}
    erp = await erp_wiring(
        db_pool, tmp_path, load_config(EXAMPLE_CONFIG), {"demo": recording}, **kwargs, code_key=CODE_KEY
    )

    assert erp is not None
    assert len(seen) == 1
    assert seen[0] is deps


async def test_a_failing_only_module_leaves_erp_off_with_an_error(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    """R-K17 a module whose factory raises is logged and left off; with none left, capture runs alone."""
    (tmp_path / "erp.yaml").write_text("enabled: [demo]\n", encoding="utf-8")

    def needy(erp: ErpConfig, roles: Roles, deps: ModuleDeps | None) -> Module:
        if deps is None:
            raise ValueError("needs deps")
        return _demo(erp, roles, deps)

    with caplog.at_level(logging.ERROR, logger="invoicebot.kernel.module_health"):
        erp = await erp_wiring(
            db_pool, tmp_path, load_config(EXAMPLE_CONFIG), {"demo": needy}, code_key=CODE_KEY
        )

    assert erp is None
    assert any(r.levelno == logging.ERROR and "demo stays off" in r.getMessage() for r in caplog.records)
    assert await _people(db_pool) == {}


@pytest.mark.parametrize(("channel", "address"), [("whatsapp", SHARED_NUMBER), ("telegram", DB_TELEGRAM_ID)])
@pytest.mark.parametrize("shared", [True, False])
async def test_a_database_address_a_config_profile_holds_is_logged(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
    shared: bool,
    channel: str,
    address: str | int,
) -> None:
    """R-K19 a shared address is one error naming both ids and the channel, never the address."""
    (tmp_path / "erp.yaml").write_text("enabled: [demo]\n", encoding="utf-8")
    cfg = load_config(EXAMPLE_CONFIG)
    owner_id = cfg.owner.profile
    field = {"whatsapp": "whatsapp", "telegram": "telegram_user_id"}[channel]
    if shared:
        owner = cfg.profiles[owner_id].model_copy(update={field: address})
        cfg = cfg.model_copy(update={"profiles": {**cfg.profiles, owner_id: owner}})
    async with db_pool.connection() as conn:
        now = await db_now(conn)
        person = await add_db_person(conn, "Ana Demo", now=now, **{field: address})

    with caplog.at_level(logging.DEBUG):
        assert await erp_wiring(db_pool, tmp_path, cfg, AVAILABLE, code_key=CODE_KEY) is not None

    errors = [r for r in caplog.records if r.levelno >= logging.ERROR]
    expected = [(SHADOWED_MESSAGE, person.profile_id, owner_id, channel)] if shared else []
    assert [
        (r.getMessage(), r.__dict__["profile_id"], r.__dict__["config_profile_id"], r.__dict__["channel"])
        for r in errors
    ] == expected
    assert all(str(address) not in str(r.__dict__) for r in caplog.records)


@pytest.mark.parametrize(
    ("section", "at"),
    [("", time(7, 0)), ('modules: {catalog: {recheck_at: "06:30"}}\n', time(6, 30))],
    ids=["default", "configured"],
)
async def test_enabled_catalog_gives_its_recheck_as_a_daily_task(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Path, section: str, at: time
) -> None:
    """R-C21 the shipped catalog gives one recheck task, at 07:00 or the time erp.yaml sets."""
    (tmp_path / "erp.yaml").write_text(f"enabled: [catalog]\n{section}", encoding="utf-8")
    deps = ModuleDeps(FakeSunat({}, {}), "20999999990")

    erp = await erp_wiring(
        db_pool, tmp_path, load_config(EXAMPLE_CONFIG), SHIPPED_MODULES, deps=deps, code_key=CODE_KEY
    )

    assert erp is not None
    [task] = erp.daily_tasks
    assert callable(task.at)
    assert (task.key, task.at()) == ("erp_catalog_recheck", at)


async def test_without_expenses_or_a_notice_template_nothing_of_the_notices_is_on(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Path
) -> None:
    """R-Q8, R-Q5: with only admin there is no holder, no summary loop and no notice setting."""
    (tmp_path / "erp.yaml").write_text("enabled: [admin]\n", encoding="utf-8")
    deps = ModuleDeps(FakeSunat({}, {}), "20999999990")

    erp = await erp_wiring(
        db_pool, tmp_path, load_config(EXAMPLE_CONFIG), SHIPPED_MODULES, deps=deps, code_key=CODE_KEY
    )

    assert erp is not None
    assert erp.notice is None
    names = [getattr(loop, "args", ("",))[0] for loop in erp.periodic]
    assert names == ["held_files", "question_sweep"]  # the held files' release (R-G54) and R-K47's sweep
    assert erp.front_door.registry.settings.section(SUMMARY_AT) is None


async def test_enabled_catalog_without_deps_turns_erp_off(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    """R-K17 the shipped catalog refuses to build without deps, and every module stays off."""
    (tmp_path / "erp.yaml").write_text("enabled: [catalog]\n", encoding="utf-8")

    with caplog.at_level(logging.ERROR, logger="invoicebot.kernel.wiring"):
        erp = await erp_wiring(
            db_pool, tmp_path, load_config(EXAMPLE_CONFIG), SHIPPED_MODULES, code_key=CODE_KEY
        )

    assert erp is None
    assert any("catalog needs the SUNAT port" in r.getMessage() for r in caplog.records)


@pytest.mark.parametrize(
    ("body", "expected"),
    [("Algo falló, perdona.", "Algo falló, perdona."), ("Falta {algo}", KERNEL.entries["K-001"])],
)
async def test_wiring_uses_a_stored_text_that_still_fits(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
    tmp_path: Path,
    empty_texts: None,
    body: str,
    expected: str,
) -> None:
    """R-A3, R-A7: startup loads the stored texts; one that no longer fits stays stored and unused."""
    (tmp_path / "erp.yaml").write_text("enabled: [demo]\n", encoding="utf-8")
    async with db_pool.connection() as conn:
        await save_text(conn, StoredText("K-001", body, "admin", await db_now(conn)))

    erp = await _wire(db_pool, tmp_path)

    assert erp is not None
    assert erp.front_door.texts["K-001"] == expected
    assert erp.front_door.texts is erp.front_door.registry.texts
    async with db_pool.connection() as conn:
        assert [row.body for row in await stored_texts(conn)] == [body]


async def test_wiring_uses_a_stored_daily_time_from_the_first_look(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Path
) -> None:
    """R-A25, R-A16: after a restart the task runs at the time stored in the database."""
    (tmp_path / "erp.yaml").write_text("enabled: [catalog]\n", encoding="utf-8")
    deps = ModuleDeps(FakeSunat({}, {}), "20999999990")
    async with db_pool.connection() as conn:
        await conn.execute(
            "INSERT INTO k_settings (key, value, changed_by, changed_at)"
            " VALUES ('catalog.recheck_at', '\"06:15\"', 'ana', now())"
        )
    try:
        erp = await erp_wiring(
            db_pool, tmp_path, load_config(EXAMPLE_CONFIG), SHIPPED_MODULES, deps=deps, code_key=CODE_KEY
        )
    finally:
        async with db_pool.connection() as conn:
            await conn.execute("DELETE FROM k_settings WHERE key = 'catalog.recheck_at'")

    assert erp is not None
    [task] = erp.daily_tasks
    assert callable(task.at)
    assert task.at() == time(6, 15)


@pytest.mark.parametrize(("sends_mail", "loops"), [(True, 1), (False, 0)])
async def test_the_mail_is_watched_only_for_a_module_that_has_a_handler(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Path, sends_mail: bool, loops: int
) -> None:
    """R-Q10: a mail section alone starts no watch."""
    (tmp_path / "erp.yaml").write_text("enabled: [demo]\nmail: {account: company}\n", encoding="utf-8")

    def module(erp: ErpConfig, roles: Roles, deps: ModuleDeps | None) -> Module:
        return replace(_demo(erp, roles, deps), mail=Records() if sends_mail else None)

    deps = ModuleDeps(FakeSunat({}, {}), "20999999990", company_mail=FakeMail())
    erp = await erp_wiring(
        db_pool, tmp_path, load_config(EXAMPLE_CONFIG), {"demo": module}, code_key=CODE_KEY, deps=deps
    )

    assert erp is not None
    names = [getattr(loop, "args", ("",))[0] for loop in erp.periodic]
    assert names.count("mail_watch") == loops
    watches = [
        cast(partial[Any], loop) for loop in erp.periodic if getattr(loop, "args", ("",))[0] == "mail_watch"
    ]
    assert all(watch.args[3] is not None for watch in watches)  # BR-O08: the watch needs its stuck hook


async def test_wiring_alerts_a_job_an_earlier_run_never_finished(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Path
) -> None:
    """D5, K-033: a marker found while wiring becomes one alert and is removed."""
    (tmp_path / "erp.yaml").write_text("enabled: [admin]\n", encoding="utf-8")
    deps = ModuleDeps(FakeSunat({}, {}), "20999999990")
    async with db_pool.connection() as conn:
        await conn.execute("DELETE FROM outbox WHERE payload_json->>'rule_id' = 'K-033'")
        await conn.execute("DELETE FROM ops_state WHERE key = 'K-033:admin'")
        await ops_state.stamp(conn, "after_running:admin:left")

    erp = await erp_wiring(
        db_pool, tmp_path, load_config(EXAMPLE_CONFIG), SHIPPED_MODULES, deps=deps, code_key=CODE_KEY
    )

    assert erp is not None
    async with db_pool.connection() as conn:
        cur = await conn.execute("SELECT count(*) FROM outbox WHERE payload_json->>'rule_id' = 'K-033'")
        row = await cur.fetchone()
        assert row is not None
        assert row[0] > 0
        assert await ops_state.last(conn, "after_running:admin:left") is None
        await conn.execute("DELETE FROM outbox WHERE payload_json->>'rule_id' = 'K-033'")


async def test_question_sweep_loop_takes_the_configured_windows(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Path
) -> None:
    """R-K47: the sweep loop runs with the focus and idle minutes of erp.yaml."""
    (tmp_path / "erp.yaml").write_text("enabled: [admin]\nidle_minutes: 4\n", encoding="utf-8")
    deps = ModuleDeps(FakeSunat({}, {}), "20999999990")

    erp = await erp_wiring(
        db_pool, tmp_path, load_config(EXAMPLE_CONFIG), SHIPPED_MODULES, deps=deps, code_key=CODE_KEY
    )

    assert erp is not None
    (loop,) = (cast(partial[Any], p) for p in erp.periodic if p.args[0] == "question_sweep")
    assert loop.args[2].args[3]() == QuestionWindows(focus=120, idle=4)
    stored = StoredSetting("idle.minutes", 6, "owner", datetime(2026, 12, 29, tzinfo=UTC))
    erp.front_door.registry.settings.put("idle.minutes", stored)
    assert loop.args[2].args[3]() == QuestionWindows(focus=120, idle=6)
