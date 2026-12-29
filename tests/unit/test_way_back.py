"""R-K47: the table port gives a module's place per step and falls back to its default phrase."""

import ast
import asyncio
import importlib
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, cast

import pytest
from psycopg import AsyncConnection

from invoicebot.kernel.registry import Focus, WayBack, WayBackFn
from invoicebot.kernel.text_check import SUMMARY_LINE
from invoicebot.kernel.texts import Catalog
from invoicebot.kernel.way_back import by_step

_NOCONN = cast("AsyncConnection[Any]", None)
TEXTS = {
    "K-046": "escribe /{command}",
    "K-047": "abre el Menú",
    "X-1": "la pantalla de venta",
    "X-2": "el inicio",
}


def _focus(step: str) -> Focus:
    return Focus("sales", step, {}, datetime(2026, 12, 29, tzinfo=UTC))


async def _ask(give: WayBackFn, step: str) -> WayBack | None:
    return await give(_NOCONN, _focus(step), TEXTS)


def test_a_listed_step_gives_its_place_and_the_command() -> None:
    """R-K47: a step in the table is named, with the module's command as the way back."""
    give = by_step({"sale": "X-1"}, "X-2", "ventas")
    way = asyncio.run(_ask(give, "sale"))
    assert way is not None
    assert (way.place, way.back) == ("la pantalla de venta", "escribe /ventas")


def test_an_unlisted_step_gives_the_default_place() -> None:
    """R-K47: any other step of the module gets its default phrase, never an error."""
    give = by_step({"sale": "X-1"}, "X-2", "ventas")
    way = asyncio.run(_ask(give, "other"))
    assert way is not None
    assert way.place == "el inicio"


_MODULES = [
    "admin",
    "bank",
    "catalog",
    "exports",
    "expenses",
    "inbox",
    "partner",
    "purchases",
    "receipts",
    "results",
    "sales",
    "tax",
]


def _catalog_of(name: str) -> Catalog:
    texts = importlib.import_module(f"invoicebot.modules.{name}.texts_es")
    return next(v for v in vars(texts).values() if isinstance(v, Catalog) and v.entries)


@pytest.mark.parametrize("name", _MODULES)
def test_every_module_gives_its_places_from_its_own_catalog(name: str) -> None:
    """R-K47: each module's place texts are in its catalog, one line, so the owner can reword them."""
    way = importlib.import_module(f"invoicebot.modules.{name}.way")
    catalog = _catalog_of(name)
    for text_id in {way.DEFAULT, *way.PLACES.values()}:
        assert text_id in catalog.entries
        assert catalog.kinds[text_id] is SUMMARY_LINE
        assert "\n" not in catalog.entries[text_id]


def test_a_module_with_no_command_says_to_open_the_menu() -> None:
    """R-K47: a module with no command (bank) sends the person to the Menú."""
    give = by_step({}, "X-2", None)
    way = asyncio.run(_ask(give, "any"))
    assert way is not None
    assert way.back == TEXTS["K-047"]


def _literals_of(name: str) -> set[str]:
    """Every string literal in the module's source except its own way table."""
    root = Path(importlib.import_module(f"invoicebot.modules.{name}").__file__ or "").parent
    found: set[str] = set()
    for path in root.glob("*.py"):
        if path.name in {"way.py", "texts_es.py"}:
            continue
        for node in ast.walk(ast.parse(path.read_text())):
            if isinstance(node, ast.Constant) and isinstance(node.value, str):
                found.add(node.value)
    return found


@pytest.mark.parametrize("name", _MODULES)
def test_every_way_table_key_is_a_step_the_module_uses(name: str) -> None:
    """R-K47: a step name that no code of the module spells (a typo or a renamed step) would silently fall to the default."""
    way = importlib.import_module(f"invoicebot.modules.{name}.way")
    assert set(way.PLACES) <= _literals_of(name)
