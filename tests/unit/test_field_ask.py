"""Tests for the per-field buttons, picker and BR-E09 prompt (D215)."""

from __future__ import annotations

from invoicebot.channels.buttons import parse_button_id
from invoicebot.extract.fields import Field, Reading
from invoicebot.pipeline.field_ask import (
    ASK_ACTION,
    ASK_MENU,
    ASKABLE_FIELDS,
    BUTTON_TITLE_MAX,
    VALUE_ACTION,
    field_buttons,
    field_prompt,
    likely_values,
    picker,
)

OWNER_RUC = "10000000001"
WORK_RUC = "20000000002"


def _reading(**values: str) -> Reading:
    """Return a reading holding ``values`` as QR fields."""
    return Reading(
        fields={name: Field(value, "qr", 1.0) for name, value in values.items()}, document_url=None
    )


def test_field_buttons_ids_round_trip() -> None:
    """D215: an ask button id parses back to the ask action, the field's index and the fixed menu."""
    buttons = field_buttons(7, ["total", "serie"])
    presses = [parse_button_id(button.id) for button in buttons]
    assert [(p.invoice_id, p.action, p.choice, p.menu) for p in presses if p] == [
        (7, ASK_ACTION, ASKABLE_FIELDS.index("total"), ASK_MENU),
        (7, ASK_ACTION, ASKABLE_FIELDS.index("serie"), ASK_MENU),
    ]


def test_field_button_title_is_cut_to_twenty_characters() -> None:
    """D215: a long button title is cut to the title limit."""
    _, (button,) = field_prompt(1, "total", _reading(), ["1234567890123456789012345"], 0)
    assert len(button.title) == 20


def test_picker_puts_review_fields_first() -> None:
    """D215: the picker lists the review fields first, then the rest in ASKABLE_FIELDS order."""
    text, buttons = picker(5, ["total", "fecha_emision"])
    expected = ["total", "fecha_emision", *(n for n in ASKABLE_FIELDS if n not in ("total", "fecha_emision"))]
    presses = [parse_button_id(button.id) for button in buttons]
    choices = [press.choice for press in presses if press is not None]
    assert choices == [ASKABLE_FIELDS.index(name) for name in expected]
    assert "#5" in text


def test_likely_values_for_work_buyer_gives_work_then_owner() -> None:
    """D215: a buyer read as the work RUC offers [work, owner] (own RUCs sorted, owner first, deduped)."""
    reading = _reading(num_doc_adq=WORK_RUC)
    assert likely_values("num_doc_adq", reading, {WORK_RUC, OWNER_RUC}, ()) == [WORK_RUC, OWNER_RUC]


def test_likely_values_for_total_is_the_read_value() -> None:
    """D215: a plain field offers only the value read."""
    assert likely_values("total", _reading(total="118.00"), {OWNER_RUC}, ("01", "03")) == ["118.00"]


def test_likely_values_for_tipo_adds_other_tipos() -> None:
    """D215: a tipo offers the value read, then the other tipos in order."""
    assert likely_values("tipo", _reading(tipo="03"), (), ("01", "03")) == ["03", "01"]


def test_likely_values_missing_gives_only_extras() -> None:
    """D215: a missing value leaves only the extra values."""
    assert likely_values("num_doc_adq", _reading(), {WORK_RUC, OWNER_RUC}, ()) == [OWNER_RUC, WORK_RUC]


def test_likely_values_are_capped_at_three() -> None:
    """D215: no more than three values are offered."""
    own = {"10000000001", "10000000002", "10000000003"}
    assert len(likely_values("num_doc_adq", _reading(num_doc_adq="20000000009"), own, ())) == 3


def test_field_prompt_text_and_buttons_show_fecha_as_typed() -> None:
    """D215: the prompt names the field and value; a fecha's button shows dd/mm/yyyy."""
    reading = _reading(fecha_emision="2026-03-05")
    text, buttons = field_prompt(9, "fecha_emision", reading, ["05/03/2026"], 2)
    assert "#9" in text
    assert "05/03/2026" in text
    assert [b.title for b in buttons] == ["✅ 05/03/2026"]
    press = parse_button_id(buttons[0].id)
    assert press is not None
    assert (press.action, press.choice, press.menu) == (VALUE_ACTION, 0, 2)


def test_field_prompt_missing_value_shows_question_mark() -> None:
    """D215: a missing value reads as ? in the prompt."""
    text, _ = field_prompt(9, "total", _reading(), [], 1)
    assert " ?." in text


def test_field_buttons_skip_igv() -> None:
    """D215: a name outside ASKABLE_FIELDS, such as igv, gets no button."""
    assert field_buttons(3, ["igv"]) == []


def test_field_buttons_never_cut_a_word() -> None:
    """R-3.4, D215: every ask button's title fits the channel's limit whole."""
    titles = [button.title for button in field_buttons(1, ASKABLE_FIELDS)]

    assert "✏️ tipo" in titles
    assert "✏️ cliente" in titles
    assert all(len(title) <= BUTTON_TITLE_MAX for title in titles)
