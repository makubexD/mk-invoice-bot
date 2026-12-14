"""The config check judges what /admin stored on top of ``erp.yaml`` (admin spec R-A29, E-D520)."""

from __future__ import annotations

import asyncio
import importlib.util
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime
from pathlib import Path

import pytest

from invoicebot.kernel.setting_store import StoredSetting, save_setting
from invoicebot.store.db import Pool

SCRIPT = Path(__file__).parents[2] / "scripts" / "check_erp_config.py"

Check = Callable[[str, dict[str, object]], Awaitable[list[str]]]


@pytest.fixture
def check(
    empty_settings: None,
    db_pool: Pool,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> Check:
    """Store ``rows`` as /admin does, then run the script on an ``erp.yaml`` of ``text``."""
    monkeypatch.setenv("DATABASE_URL", db_pool.conninfo)

    async def run(text: str, rows: dict[str, object]) -> list[str]:
        async with db_pool.connection() as conn:
            await conn.execute("DELETE FROM k_settings")
            for key, value in rows.items():
                await save_setting(conn, StoredSetting(key, value, "owner", datetime.now(UTC)))
        path = tmp_path / "erp.yaml"
        path.write_text(text, encoding="utf-8")
        spec = importlib.util.spec_from_file_location("check_erp_config", SCRIPT)
        assert spec is not None
        assert spec.loader is not None
        script = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(script)
        capsys.readouterr()
        await asyncio.to_thread(script.main, [str(path)])
        return capsys.readouterr().out.splitlines()

    return run


@pytest.mark.parametrize(
    ("enabled", "rows", "named"),
    [
        ("[admin]", {"switch/results": True}, ["modules.results"]),
        ("[admin, results]", {"switch/results": False}, []),
    ],
    ids=["switched-on", "switched-off"],
)
async def test_check_judges_a_module_as_admin_switched_it(
    check: Check, enabled: str, rows: dict[str, object], named: list[str]
) -> None:
    """R-A29, E-D520 the switch stored by /admin wins over the file's ``enabled``."""
    lines = await check(f"enabled: {enabled}\n", rows)

    assert [line.split(":")[0] for line in lines if line != "ok"] == named


async def test_check_reads_a_value_chosen_in_datos(check: Check) -> None:
    """R-A29, E-D520 a value stored by "Datos" is checked in place of the file's."""
    text = "enabled: [admin, expenses]\nmodules: {expenses: {account: from_file}}\n"

    before = await check(text, {})
    after = await check(text, {"setup/modules.expenses.account": "from_datos"})

    assert any("from_file" in line for line in before)
    assert any("from_datos" in line for line in after)
    assert not any("from_file" in line for line in after)


async def test_check_accepts_a_bad_value_replaced_in_datos(check: Check) -> None:
    """R-A29, E-D520 a bad value of the file that a stored one replaces is no problem."""
    text = "enabled: [admin]\noperations_folder_id: 5\n"

    before = await check(text, {})
    after = await check(text, {"setup/operations_folder_id": "folder-from-datos"})

    assert any("operations_folder_id" in line for line in before)
    assert after == ["ok"]


async def test_check_names_only_the_keys_still_bad(check: Check) -> None:
    """R-A29, E-D520 with one bad value replaced, the error names the other one only."""
    text = "enabled: [admin]\noperations_folder_id: 5\nmail: 5\n"

    lines = await check(text, {"setup/operations_folder_id": "folder-from-datos"})

    assert [line.split(":")[0] for line in lines] == ["mail"]
