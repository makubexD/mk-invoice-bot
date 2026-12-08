"""The catalog's text formats, button ids and screen registry (R-C22)."""

from __future__ import annotations

from datetime import date
from decimal import Decimal

import pytest

from invoicebot.channels.base import InboundMessage
from invoicebot.modules.catalog import handler, ids
from invoicebot.modules.catalog.format import currency_word, day, money, month, numbered, row_title, strike
from invoicebot.modules.catalog.texts_es import CATALOG

# A record id far past what the database will reach.
_HUGE_ID = 10**12


def test_row_title_long_text_is_cut_to_20() -> None:
    """R-C22: a title over 20 characters is cut to 20, ending in an ellipsis."""
    title = row_title("Distribuidora Ejemplo Este")

    assert len(title) == 20
    assert title.endswith("…")


def test_row_title_20_characters_is_unchanged() -> None:
    """R-C22: a title that fits is left as it is."""
    assert row_title("a" * 20) == "a" * 20


@pytest.mark.parametrize(
    ("amount", "currency", "written"),
    [("31.2", "PEN", "S/ 31.20"), ("1234.5", "USD", "US$ 1,234.50"), ("10", "EUR", "€ 10.00")],
)
def test_money_writes_symbol_and_two_decimals(amount: str, currency: str, written: str) -> None:
    """R-C11: a price shows its currency and two decimals."""
    assert money(Decimal(amount), currency) == written


@pytest.mark.parametrize(("code", "word"), [("PEN", "soles"), ("USD", "dólares"), ("EUR", "euros")])
def test_currency_word_is_the_spanish_plural(code: str, word: str) -> None:
    """R-C11: a currency is named in Spanish."""
    assert currency_word(CATALOG.entries, code) == word


def test_month_and_day_use_numbers() -> None:
    """R-C11: dates show as month/year and day/month."""
    assert month(date(2026, 9, 3)) == "09/2026"
    assert day(date(2026, 11, 28)) == "28/11"


def test_strike_marks_every_character() -> None:
    """R-C22: every character carries the combining strike, so plain text shows it struck."""
    struck = strike("S/ 1")

    assert len(struck) == 8
    assert struck == "".join(f"{character}̶" for character in "S/ 1")


def test_numbered_starts_at_one() -> None:
    """R-C4: listed records are numbered."""
    assert numbered(["a", "b"]) == "1. a\n2. b"


@pytest.mark.parametrize(
    ("screen", "action", "record"),
    [("home", None, None), ("supplier", None, _HUGE_ID), ("supplier", "establishments", _HUGE_ID)],
)
def test_button_id_fits_telegram_and_has_the_prefix(
    screen: str, action: str | None, record: int | None
) -> None:
    """R-C22: an id stays under Telegram's 64 bytes, even for a huge record id."""
    built = ids.button_id(screen, action, record)

    assert built.startswith("cat_")
    assert len(built.encode()) <= 64


def test_button_id_splits_back_into_screen_and_rest() -> None:
    """R-C22: a pressed id gives its screen and the rest."""
    assert ids.parse(ids.button_id("supplier", "edit", 7)) == ("supplier", "edit_7")
    assert ids.parse("cat_open") == ("open", "")


@pytest.mark.parametrize(
    ("screen", "action"), [("a_b", None), ("supplier", "Edit"), ("x" * 61, None)], ids=["sep", "case", "long"]
)
def test_button_id_refuses_what_it_could_not_parse_or_send(screen: str, action: str | None) -> None:
    """R-C22: a part with the separator, or an id over the cap, is refused."""
    with pytest.raises(ValueError, match="button id"):
        ids.button_id(screen, action)


@pytest.mark.parametrize(("decorator", "table"), [("screen", "SCREENS"), ("step", "STEPS")])
def test_registering_a_name_twice_fails(monkeypatch: pytest.MonkeyPatch, decorator: str, table: str) -> None:
    """R-C22: two functions for one screen or step fail at import, naming it."""
    monkeypatch.setattr(handler, table, {})
    register = getattr(handler, decorator)

    async def first(ctx: handler.CatalogContext, msg: InboundMessage, arg: str) -> None: ...

    register("x", handler.INSIDE)(first)
    with pytest.raises(ValueError, match="'x'"):
        register("x", handler.INSIDE)(first)
