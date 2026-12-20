"""R-A25: the modules' daily tasks follow the times set in Ajustes, with no restart."""

from datetime import UTC, datetime, time
from pathlib import Path

import pytest

from integration.catalog_db import catalog_fake_sunat
from integration.expenses_fakes import SETTINGS, FakeFolders, FakeMedia, FakeSheet
from invoicebot.kernel.access import Roles
from invoicebot.kernel.config import ErpConfig
from invoicebot.kernel.live_settings import SCHEDULES, LiveSettings
from invoicebot.kernel.registry import Module
from invoicebot.kernel.setting_store import StoredSetting
from invoicebot.kernel.wiring import ModuleDeps
from invoicebot.modules.bank import api as bank
from invoicebot.modules.catalog import api as catalog
from invoicebot.modules.expenses import module as expenses
from invoicebot.pdfunlock.unlock import HelperUnlocker
from invoicebot.queue.worker import HEAVY

_ACCOUNT = {
    "code": "BA-PEN",
    "name": "Banco A",
    "currency": "PEN",
    "last4": "1234",
    "bank_folder": "Banco A",
    "currency_folder": "Soles",
    "format": "range",
    "first_month": "2026-11",
    "sheet_code": "BA",
}
_ERP = ErpConfig(
    enabled=("catalog", "bank", "expenses"),
    modules={
        "expenses": SETTINGS,
        "bank": {"statements_folder_id": "statements-folder", "accounts": [_ACCOUNT]},
    },
)


def _build(tmp_path: Path) -> dict[str, Module]:
    deps = ModuleDeps(
        sunat=catalog_fake_sunat(),
        company_ruc="20999999990",
        folders=FakeFolders("root"),
        sheets=FakeSheet(),
        media=FakeMedia(),
        pdf_unlocker=HelperUnlocker(read_password=lambda _name: None, slot=HEAVY),
        data_dir=tmp_path,
    )
    roles = Roles("ana", frozenset())
    factories = (catalog.build, bank.build, expenses.build)
    return {built.name: built for built in (build(_ERP, roles, deps) for build in factories)}


@pytest.mark.parametrize(
    ("name", "key", "task_key", "default"),
    [
        ("catalog", "catalog.recheck_at", "recheck", time(7, 0)),
        ("bank", "bank.reminder_at", "statements", time(9, 0)),
        ("bank", "bank.reminder_at_2", "statements_second", time(18, 0)),
        ("expenses", "expenses.daily_at", "daily", time(8, 0)),
    ],
)
def test_daily_task_changed_time_is_the_one_it_reads(
    tmp_path: Path, name: str, key: str, task_key: str, default: time
) -> None:
    """R-A25, R-A18: the task reads the setting in use, and "Original" goes back."""
    module = _build(tmp_path)[name]
    assert module.settings is not None
    [task] = [task for task in module.daily if task.key == task_key]
    assert callable(task.at)
    assert task.at() == default

    module.settings.put(key, StoredSetting(key, "06:30", "ana", datetime(2026, 12, 7, tzinfo=UTC)))
    assert task.at() == time(6, 30)

    module.settings.put(key, None)
    assert task.at() == default


def test_horarios_holds_every_schedule_of_the_modules(tmp_path: Path) -> None:
    """R-A25, R-A19: each daily time and day of the month is in Horarios."""
    found = {
        item.key
        for module in _build(tmp_path).values()
        if module.settings is not None
        for item in module.settings.items.values()
        if item.group == SCHEDULES
    }

    assert found == {
        "catalog.recheck_at",
        "bank.reminder_at",
        "bank.reminder_at_2",
        "bank.reminder_day",
        "expenses.daily_at",
        "expenses.month_check_day",
    }


@pytest.mark.parametrize(
    ("name", "key"),
    [
        ("catalog", "catalog.recheck_at"),
        ("bank", "bank.reminder_at"),
        ("bank", "bank.reminder_at_2"),
        ("expenses", "expenses.daily_at"),
    ],
)
def test_daily_time_near_midnight_is_refused(tmp_path: Path, name: str, key: str) -> None:
    """R-A25, R-A17: a time the sweep could miss is not taken."""
    live = _build(tmp_path)[name].settings
    assert live is not None

    with pytest.raises(ValueError, match="less than or equal"):
        live.candidate((), key, "23:51")


def test_gastos_follows_the_accounts_and_both_check_a_change(tmp_path: Path) -> None:
    """R-A27, E-D253: Gastos holds the new book code, and cash's own code is refused."""
    built = _build(tmp_path)
    bank_section, expense_section = built["bank"].settings, built["expenses"].settings
    assert bank_section is not None
    assert expense_section is not None
    settings = LiveSettings((bank_section, expense_section))
    key = "bank.accounts.BA-PEN"
    change = {"name": "Banco Z", "sheet_code": "NEW", "active": False, "by_mail": False}

    settings.put(key, StoredSetting(key, change, "ana", datetime.now(UTC)))

    [account] = expense_section.current.model_dump()["accounts"]
    assert (account["name"], account["sheet_code"], account["active"]) == ("Banco Z", "NEW", False)
    assert bank_section.value(key) == change
    with pytest.raises(ValueError, match="cash"):
        settings.candidate((), key, {**change, "sheet_code": "efectivo"})
