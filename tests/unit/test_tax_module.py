"""R-TX1, R-TX11: the tax module's registration, needs and settings."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any, cast

import pytest
from pydantic import ValidationError

from invoicebot.kernel.access import Roles
from invoicebot.kernel.config import ErpConfig
from invoicebot.kernel.registry import MenuEntry, ModuleOff, ModuleProblem
from invoicebot.kernel.wiring import ModuleDeps
from invoicebot.modules.tax import ids, module, texts_es
from invoicebot.modules.tax.settings import TaxSettings

_FOLDER = "example-folder-id"


async def _look(_folder_id: str) -> None:
    return None


def _deps(*, folders: bool = True, media: bool = True) -> ModuleDeps:
    seam = cast(Any, SimpleNamespace(look=_look))
    return cast(
        ModuleDeps,
        SimpleNamespace(folders=seam if folders else None, media=seam if media else None, reader=None),
    )


def _erp(*, enabled: tuple[str, ...] = ("expenses", "tax"), **section: Any) -> ErpConfig:
    return ErpConfig(enabled=enabled, modules={"tax": {"folder_id": _FOLDER, **section}})


def test_the_module_needs_expenses() -> None:
    """R-TX1: without expenses it does not start and says what it needs."""
    with pytest.raises(ModuleOff) as caught:
        module.build(_erp(enabled=("tax",)), Roles("owner", frozenset()), _deps())

    assert caught.value.problem == ModuleProblem("needs", ("expenses",))


@pytest.mark.parametrize(
    "deps",
    [None, _deps(folders=False), _deps(media=False)],
    ids=["no-deps", "no-folders", "no-media"],
)
def test_the_module_needs_drive_and_media(deps: ModuleDeps | None) -> None:
    """R-TX1: without Drive folders or the media seam it does not start."""
    with pytest.raises(ModuleOff) as caught:
        module.build(_erp(), Roles("owner", frozenset()), deps)

    assert caught.value.problem.kind == "server"


def test_the_module_builds_with_its_seams() -> None:
    """R-TX1, R-TX11: it registers its name, area, command, prefix, catalog and settings."""
    built = module.build(_erp(), Roles("owner", frozenset()), _deps())

    assert built.name == ids.NAME == "tax"
    assert built.area == ids.AREA == "admin"
    assert built.button_prefix == ids.PREFIX == "imp_"
    assert built.commands == (MenuEntry(ids.COMMAND, "IM-101"),)
    assert built.catalog is texts_es.TAX
    assert built.settings is not None
    assert set(built.settings.items) == {
        "tax.folder_id",
        "tax.first_month",
        "tax.mail_senders",
        "tax.mail_subject_words",
        "tax.payment_name",
    }
    assert built.settings.current.first_month == "2026-01"
    assert built.settings.current.first == (2026, 1)


@pytest.mark.parametrize("first_month", ["2026-13", "0206-01", "2206-01", "2026-1"])
def test_a_bad_first_month_is_rejected(first_month: str) -> None:
    """R-TX11: the first month is year-month with a real month."""
    with pytest.raises(ValidationError, match="first_month"):
        TaxSettings.from_erp(_erp(first_month=first_month))


def test_the_first_month_defaults_to_2026_01() -> None:
    """R-TX11, E-D773: the first month defaults to 2026-01."""
    settings = TaxSettings.from_erp(_erp())

    assert settings.first_month == "2026-01"
    assert settings.first == (2026, 1)


def test_a_missing_tax_section_is_refused() -> None:
    """R-TX11: ``modules.tax`` is required to know the Drive folder."""
    with pytest.raises(ValueError, match=r"modules\.tax is missing"):
        TaxSettings.from_erp(ErpConfig(enabled=("expenses", "tax")))
