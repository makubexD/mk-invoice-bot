"""R-G12, E-D872: a complete card with nothing the person may do offers only "Volver"."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any, cast

from invoicebot.channels.base import Button
from invoicebot.kernel.registry import ModuleContext
from invoicebot.modules.expenses import screens_card
from invoicebot.modules.expenses.texts_es import PIECES


def _ctx() -> ModuleContext:
    texts = {PIECES["more_options"]: "Más opciones", PIECES["back"]: "Volver"}
    return cast(ModuleContext, SimpleNamespace(texts=texts))


def test_no_action_leaves_only_back() -> None:
    """R-G12: a person with no action gets no "Más opciones" row."""
    back = Button(id="gas_home", title="Volver")
    expense = cast(Any, SimpleNamespace(id=7))

    assert screens_card._short(_ctx(), expense, (back,)) == (back,)


def test_any_action_gives_more_options_and_back() -> None:
    """R-G12: with actions the complete card has "Más opciones" and "Volver"."""
    pay = Button(id="gas_pay_7", title="Registrar pago")
    back = Button(id="gas_home", title="Volver")
    expense = cast(Any, SimpleNamespace(id=7))

    rows = screens_card._short(_ctx(), expense, (pay, back))

    assert [(b.id, b.title) for b in rows] == [("gas_more_7", "Más opciones"), ("gas_home", "Volver")]
