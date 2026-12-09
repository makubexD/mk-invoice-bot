"""One module's bad configuration costs only that module (R-K17, admin spec R-A29)."""

from __future__ import annotations

import json
import logging
from pathlib import Path
from typing import Any, cast

import pytest

from invoicebot.config.loader import load_config
from invoicebot.config.models import Config
from invoicebot.kernel.config import load_usable_erp_config
from invoicebot.kernel.files import MediaSlot
from invoicebot.kernel.registry import ModuleProblem, Registry
from invoicebot.kernel.wiring import ModuleDeps, erp_registry
from invoicebot.modules import AVAILABLE

EXAMPLE = Path(__file__).parents[2] / "config" / "example.yaml"


@pytest.fixture(scope="module")
def cfg() -> Config:
    return load_config(EXAMPLE)


def _registry(cfg: Config, tmp_path: Path, document: dict[str, Any]) -> Registry:
    """The registry of ``document``, with every seam standing in."""
    (tmp_path / "erp.yaml").write_text(json.dumps(document), encoding="utf-8")
    seam = cast(Any, object())
    deps = ModuleDeps(
        seam,
        "20000000001",
        folders=seam,
        sheets=seam,
        media=MediaSlot(),
        data_dir=tmp_path,
        company_mail=seam,
        pdf_unlocker=seam,
        receipt_release=seam,
    )
    built = erp_registry(tmp_path, cfg, AVAILABLE, deps=deps)
    assert built is not None
    return built[0]


_SHEET = {"spreadsheet_id": "a" * 20, "tab": "R"}
_EXPENSES = {
    "account": "owner",
    "mailbox_account": "owner",
    "facturas_folder_id": "example-folder-id",
    "book": _SHEET,
}


@pytest.mark.parametrize(
    ("section", "problem"),
    [
        (None, ModuleProblem("missing", ("modules.expenses",))),
        (_EXPENSES, ModuleProblem("missing", ("modules.expenses.accountants_copy",))),
        (
            {
                **_EXPENSES,
                "facturas_folder_id": "https://example.com/x",
                "accountants_copy": {"spreadsheet_id": "b" * 20, "tab": "R"},
            },
            ModuleProblem("invalid", ("modules.expenses.facturas_folder_id",)),
        ),
        (
            {"nope": 1},
            ModuleProblem(
                "missing",
                tuple(
                    f"modules.expenses.{key}"
                    for key in (
                        "facturas_folder_id",
                        "book",
                        "account",
                        "mailbox_account",
                        "accountants_copy",
                    )
                ),
            ),
        ),
        ("a text", ModuleProblem("invalid", ("modules.expenses",))),
    ],
    ids=["no-section", "half", "pasted-link", "unknown-key", "not-a-mapping"],
)
def test_a_bad_section_leaves_only_its_module_off(
    cfg: Config, tmp_path: Path, section: Any, problem: ModuleProblem
) -> None:
    """R-A29 the others start, and the reason names keys."""
    modules = {} if section is None else {"expenses": section}
    registry = _registry(cfg, tmp_path, {"enabled": ["admin", "expenses", "catalog"], "modules": modules})

    assert registry.has("admin")
    assert registry.has("catalog")
    assert registry.off == {"expenses": problem}


def test_receipts_without_expenses_says_what_it_needs(cfg: Config, tmp_path: Path) -> None:
    """R-U2 the admin is told to turn Gastos on."""
    registry = _registry(cfg, tmp_path, {"enabled": ["admin", "receipts"]})

    assert registry.off == {"receipts": ModuleProblem("needs", ("expenses",))}


def test_an_unknown_module_name_is_left_out(cfg: Config, tmp_path: Path) -> None:
    """R-K17 a name that is no module's costs nothing else."""
    registry = _registry(cfg, tmp_path, {"enabled": ["admin", "nope"]})

    assert registry.has("admin")
    assert registry.off == {"nope": ModuleProblem("unknown")}


def test_a_module_that_needs_a_failed_one_says_so(cfg: Config, tmp_path: Path) -> None:
    """R-A29 what depends on a module that did not start does not start either."""
    registry = _registry(cfg, tmp_path, {"enabled": ["admin", "results", "sales"]})

    assert registry.off["sales"].kind == "missing"
    assert registry.off["results"] == ModuleProblem("needs", ("sales",))


@pytest.mark.parametrize(
    ("key", "value"),
    [
        ("mail", {"account": ""}),
        ("operations_folder_id", "https://drive.google.com/drive/folders/x"),
        ("notices", {"nope": 1}),
        ("telegram_bot_username", "@demo"),
        ("whatsapp_bot_number", "+51 999"),
    ],
)
def test_a_bad_shared_key_is_left_out_alone(
    cfg: Config, tmp_path: Path, caplog: pytest.LogCaptureFixture, key: str, value: Any
) -> None:
    """R-K17 /admin still starts, and the log names the key, never its value."""
    with caplog.at_level(logging.ERROR):
        registry = _registry(cfg, tmp_path, {"enabled": ["admin"], key: value})

    assert registry.has("admin")
    assert load_usable_erp_config(tmp_path).rejected == (key,)
    assert key in caplog.text
    assert "https://" not in caplog.text


def test_a_module_needing_a_rejected_key_calls_it_bad(cfg: Config, tmp_path: Path) -> None:
    """R-A29 a pasted link is a bad value, not a missing one."""
    document = {
        "enabled": ["admin", "purchases"],
        "operations_folder_id": "https://x",
        "mail": {"account": "company"},
    }

    registry = _registry(cfg, tmp_path, document)

    assert registry.off["purchases"] == ModuleProblem("invalid", ("operations_folder_id",))


@pytest.mark.parametrize("section", [{}, {"nope": "x"}])
@pytest.mark.parametrize("name", sorted(set(AVAILABLE) - {"admin"}))
def test_no_module_section_stops_admin(
    cfg: Config, tmp_path: Path, name: str, section: dict[str, Any]
) -> None:
    """R-A29 whatever a module's section holds, /admin starts."""
    registry = _registry(cfg, tmp_path, {"enabled": ["admin", name], "modules": {name: section}})

    assert registry.has("admin")
