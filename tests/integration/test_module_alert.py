"""The admins hear at start about a module that did not start (R-A29).

``results`` needs ``sales``, which is not enabled, and ``catalog`` has no SUNAT port here.
"""

from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import pytest
import pytest_asyncio
from code_key import CODE_KEY

from integration.admin_chat import Pool
from integration.settings_shop import EXAMPLE_CONFIG
from invoicebot import app as bot
from invoicebot.config.checks import Problem
from invoicebot.config.loader import load_config
from invoicebot.kernel.registry import ModuleProblem
from invoicebot.kernel.wiring import ModuleDeps, erp_wiring
from invoicebot.modules import AVAILABLE

pytestmark = [pytest.mark.asyncio(loop_scope="session"), pytest.mark.usefixtures("empty_settings")]


async def _alerts(pool: Pool) -> list[str]:
    async with pool.connection() as conn:
        cur = await conn.execute(
            "SELECT payload_json->>'text' FROM outbox "
            "WHERE payload_json->>'rule_id' LIKE 'AD-61%' ORDER BY id"
        )
        return [str(text) for (text,) in await cur.fetchall()]


@pytest_asyncio.fixture(loop_scope="session", autouse=True)
async def clean(db_pool: Pool) -> AsyncIterator[None]:
    """No alert queued and no window claimed, before and after."""

    async def wipe() -> None:
        async with db_pool.connection() as conn:
            await conn.execute("DELETE FROM outbox")
            await conn.execute(
                "DELETE FROM ops_state WHERE key LIKE 'module_off:%' OR key LIKE 'config_unused:%'"
            )

    await wipe()
    yield
    await wipe()


async def test_each_module_that_did_not_start_is_sent_once_with_its_card_text(
    db_pool: Pool, tmp_path: Path
) -> None:
    """R-A29: one alert for each, in the card's words; a restart inside the window adds none."""
    cfg = load_config(EXAMPLE_CONFIG)
    (tmp_path / "erp.yaml").write_text("enabled: [admin, catalog, results]\n", encoding="utf-8")
    erp = await erp_wiring(db_pool, tmp_path, cfg, AVAILABLE, code_key=CODE_KEY)
    assert erp is not None
    deps = ModuleDeps(_NoPort(), cfg.owner.ruc)

    await bot._tell_modules_off(db_pool, cfg, deps, erp)
    first = await _alerts(db_pool)
    await bot._tell_modules_off(db_pool, cfg, deps, erp)

    admins = sum(profile.admin for profile in cfg.profiles.values())
    assert len(first) == 2 * admins
    assert all(": con error." in text for text in first)
    assert await _alerts(db_pool) == first


async def test_with_no_module_running_a_dry_build_says_why(db_pool: Pool) -> None:
    """R-A29: every module failing leaves no wiring, and the admins are still told."""
    cfg = load_config(EXAMPLE_CONFIG)
    off = {"catalog": ModuleProblem("missing", ("modules.catalog.load",))}
    deps = ModuleDeps(_NoPort(), cfg.owner.ruc, control=_Control(off))

    await bot._tell_modules_off(db_pool, cfg, deps, None)

    [text] = set(await _alerts(db_pool))
    assert text.endswith("Faltan datos en la configuración del servidor: modules.catalog.load")


async def test_a_name_no_module_has_is_told_as_unknown(db_pool: Pool) -> None:
    """R-A29: a misspelled name in erp.yaml is named, not blamed on a key or a permission."""
    cfg = load_config(EXAMPLE_CONFIG)
    deps = ModuleDeps(_NoPort(), cfg.owner.ruc, control=_Control({"bnak": ModuleProblem("unknown")}))

    await bot._tell_modules_off(db_pool, cfg, deps, None)

    assert set(await _alerts(db_pool)) == {
        "bnak: con error. La configuración tiene datos que el bot no conoce: bnak"
    }


async def test_options_with_no_effect_are_told_once_by_their_keys(db_pool: Pool) -> None:
    """R-9.6, BR-E08: each admin gets AD-816 naming the keys; a restart inside the window adds none."""
    cfg = load_config(EXAMPLE_CONFIG)
    off_on_purpose = Problem("PORTAL_NOT_ACTIVE", "portals/x.yaml:status", "x", blocking=False)
    warnings = (
        Problem("LLM_FALLBACK_NOT_BUILT", "llm_fallback.flows.personal_google", "x", blocking=False),
        off_on_purpose,
    )

    await bot._tell_config_warnings(db_pool, cfg, warnings)
    await bot._tell_config_warnings(db_pool, cfg, warnings)
    await bot._tell_config_warnings(db_pool, cfg, (off_on_purpose,))

    async with db_pool.connection() as conn:
        cur = await conn.execute(
            "SELECT payload_json->>'text' FROM outbox WHERE payload_json->>'rule_id' = 'AD-816'"
        )
        texts = [str(text) for (text,) in await cur.fetchall()]
    assert len(texts) == sum(profile.admin for profile in cfg.profiles.values())
    assert all(": llm_fallback.flows.personal_google. " in text for text in texts)


class _NoPort:
    """A SUNAT port nothing calls."""


class _Control:
    """The dry build of ``ModuleControl``."""

    def __init__(self, off: dict[str, ModuleProblem]) -> None:
        self.off = off

    def would_be_off(self, stored: Any) -> dict[str, ModuleProblem]:
        return self.off
