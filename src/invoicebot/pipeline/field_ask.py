"""Builds D215's per-field buttons, picker and BR-E09 prompt; no I/O."""

from __future__ import annotations

from collections.abc import Collection, Sequence

from invoicebot.channels.base import Button
from invoicebot.channels.buttons import button_id
from invoicebot.config.checks import BUTTON_TITLE_MAX
from invoicebot.config.models import Config
from invoicebot.extract.fields import REQUIRED, Reading
from invoicebot.pipeline.summary import shown_value
from invoicebot.rules.messages_es import (
    BUTTON_ASK,
    BUTTON_ASK_NAME,
    BUTTON_BACK,
    FIELD_DESC,
    FIELD_PICK,
    MESSAGES,
)

ASKABLE_FIELDS: tuple[str, ...] = (*REQUIRED, "num_doc_adq")
#: BR-E09: the prompt for one field the sender corrects (D215).
RULE_FIELD_ASK = "BR-E09"
ASK_ACTION = "ask"
VALUE_ACTION = "value"
EDIT_ACTION = "edit"
#: The picker's last button, which queues the summary again (R-K46).
SUMMARY_ACTION = "summary"
#: An ask press's menu is fixed; its choice is the field's index in ASKABLE_FIELDS.
ASK_MENU = 0
#: The flow-data keys BR-E09's likely values and their menu number live under; the routing
#: questions' ``choices``/``menu`` stay theirs alone, so one never makes the other stale.
FIELD_CHOICES_KEY = "field_choices"
FIELD_MENU_KEY = "field_menu"
#: The most values a BR-E09 prompt offers as buttons; with [Volver] the prompt stays 3 reply buttons (R-K46).
MAX_LIKELY_VALUES = 2
#: A BR-E09 value button; the copy is pending the owner's review (D215).
BUTTON_VALUE = "✅ {value}"
_MISSING_VALUE = "?"


def field_buttons(invoice_id: int, names: Sequence[str]) -> list[Button]:
    """Return one ask button per askable name in ``names``; other names are skipped (D215)."""
    return [
        Button(
            id=button_id(invoice_id, ASK_ACTION, ASKABLE_FIELDS.index(name), ASK_MENU),
            title=BUTTON_ASK.format(field=BUTTON_ASK_NAME.get(name, FIELD_DESC[name]))[:BUTTON_TITLE_MAX],
        )
        for name in names
        if name in ASKABLE_FIELDS
    ]


def picker(invoice_id: int, review: Sequence[str], back: bool = False) -> tuple[str, list[Button]]:
    """Return the field picker, the ``review`` fields first, plus [Volver] when ``back`` (D215, R-K46)."""
    rest = [name for name in ASKABLE_FIELDS if name not in review]
    buttons = field_buttons(invoice_id, [*review, *rest])
    if back:
        buttons.append(Button(id=button_id(invoice_id, SUMMARY_ACTION), title=BUTTON_BACK))
    return FIELD_PICK.format(id=invoice_id), buttons


def likely_values(name: str, reading: Reading, own_rucs: Collection[str], tipos: Sequence[str]) -> list[str]:
    """Return up to :data:`MAX_LIKELY_VALUES` values the sender may confirm for ``name`` (D215).

    The value read comes first, then the owner's RUCs (sorted) for ``num_doc_adq`` or the
    other tipos for ``tipo``, as they would be typed.
    """
    candidates: list[str] = []
    read = shown_value(reading, name)
    if read is not None:
        candidates.append(read)
    if name == "num_doc_adq":
        candidates.extend(sorted(own_rucs))
    elif name == "tipo":
        candidates.extend(tipos)
    return list(dict.fromkeys(candidates))[:MAX_LIKELY_VALUES]


def field_prompt(
    invoice_id: int, name: str, reading: Reading, values: Sequence[str], menu: int
) -> tuple[str, list[Button]]:
    """Return the BR-E09 prompt for ``name``, one confirm button per value, then [Volver] (D215, R-K46)."""
    text = MESSAGES["BR-E09"].format(
        id=invoice_id,
        field_desc=FIELD_DESC[name],
        value=shown_value(reading, name) or _MISSING_VALUE,
    )
    buttons = [
        Button(
            id=button_id(invoice_id, VALUE_ACTION, index, menu),
            title=BUTTON_VALUE.format(value=value)[:BUTTON_TITLE_MAX],
        )
        for index, value in enumerate(values)
    ]
    buttons.append(Button(id=button_id(invoice_id, EDIT_ACTION), title=BUTTON_BACK))
    return text, buttons


def own_rucs_of(cfg: Config, flows: Collection[str]) -> frozenset[str]:
    """Return the own RUCs (``owner.ruc``, ``work.ruc``) that the routing rules of ``flows`` name (D220)."""
    own = {cfg.owner.ruc, cfg.work.ruc}
    named = (
        value
        for rule in cfg.routing.rules
        if rule.flow in flows
        for value in rule.when.get("num_doc_adq", [])
    )
    return frozenset(value for value in named if value in own)
