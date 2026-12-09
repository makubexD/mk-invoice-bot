"""R-G3: the reply-shape guard of the integration tests really refuses what WhatsApp would refuse."""

from typing import Any

import pytest

from integration.reply_shapes import refusal


def _payload(buttons: list[dict[str, str]], rule_id: str = "CP-061") -> dict[str, Any]:
    return {
        "channel": "whatsapp",
        "recipient": "x",
        "profile_id": "p",
        "rule_id": rule_id,
        "text": "t",
        "buttons": buttons,
    }


def _buttons(count: int, title: str = "Sí") -> list[dict[str, str]]:
    return [{"id": f"b{n}", "title": title} for n in range(count)]


@pytest.mark.parametrize(
    "buttons",
    [[], _buttons(1), _buttons(3, "a" * 20), _buttons(10, "a" * 20)],
    ids=["no buttons", "one", "three of 20 characters", "ten rows"],
)
def test_a_reply_within_the_limits_is_accepted(buttons: list[dict[str, str]]) -> None:
    """R-G3: up to 3 buttons, or up to 10 rows, with titles that fit, pass."""
    assert refusal("p", _payload(buttons)) is None


@pytest.mark.parametrize(
    ("buttons", "word"),
    [
        (_buttons(11), "list rows"),
        (_buttons(4, "a" * 25), "row title"),
        (_buttons(1, "a" * 21), "button title"),
    ],
    ids=["eleven rows", "row title over 24", "button title over 20"],
)
def test_a_reply_over_a_limit_is_refused_with_its_text_id_and_module(
    buttons: list[dict[str, str]], word: str
) -> None:
    """R-G3: the refusal names the text id and the module prefix, so the offending reply can be found."""
    found = refusal("p", _payload(buttons))

    assert found is not None
    assert found.startswith("CP-061 (module CP): ")
    assert word in found
