"""Tests for the choice buttons' question token."""

from __future__ import annotations

from typing import Any

import pytest

from invoicebot.modules.catalog import ids
from invoicebot.modules.catalog.choices import choice_id, choice_of, stamped


def test_stamped_adds_a_token_and_leaves_the_argument_unchanged() -> None:
    """R-C22: a draft without a token gets one from 1 to 10**9, in a copy."""
    draft: dict[str, Any] = {}

    result = stamped(draft)

    assert draft == {}
    assert 1 <= result["ask"] <= 10**9


def test_stamped_keeps_a_stamped_draft_as_it_is() -> None:
    """R-C22: a draft that has its token comes back unchanged, the same one."""
    draft = {"ask": 7, "name": "x"}

    assert stamped(draft) is draft


@pytest.mark.parametrize(("choice", "expected"), [(None, ""), ("caja", "caja")])
def test_choice_of_reads_the_choice_of_its_own_button(choice: str | None, expected: str) -> None:
    """R-C22: a button built from a draft is read back by the same draft, with or without a choice word."""
    draft = {"ask": 123}
    screen = "supkeep" if choice is None else "prodbuy"

    _, arg = ids.parse(choice_id(screen, choice, draft))

    assert choice_of(arg, draft) == expected


@pytest.mark.parametrize(
    ("arg", "draft"),
    [
        ("caja_123", {"ask": 456}),
        ("caja", {"ask": 123}),
        ("", {"ask": 123}),
        ("caja_123", {}),
    ],
)
def test_choice_of_refuses_another_question(arg: str, draft: dict[str, Any]) -> None:
    """R-C22: another token, no token, an empty id or a draft without a token answer None."""
    assert choice_of(arg, draft) is None


def test_the_longest_choice_id_fits_telegrams_cap() -> None:
    """R-C22: a choice id with the largest token is within the 64-byte cap."""
    assert len(choice_id("prodexport", "master", {"ask": 10**9}).encode()) <= ids.MAX_BYTES
