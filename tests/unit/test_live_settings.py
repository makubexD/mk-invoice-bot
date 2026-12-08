"""The live settings view (admin spec R-A16, R-A17, E-D203)."""

from collections.abc import Mapping
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from pydantic import BaseModel, ConfigDict, Field, model_validator

from invoicebot.kernel.live_settings import FILES, LiveSection, LiveSettings, NumberKind, Setting
from invoicebot.kernel.setting_store import StoredSetting

WHEN = datetime(2026, 12, 7, tzinfo=UTC)


class Book(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    tab: str
    first_row: int = Field(7, ge=7)


class Shop(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    book: Book
    copy_tab: str = "copy"

    @model_validator(mode="after")
    def _apart(self) -> "Shop":
        if self.book.tab == self.copy_tab:
            raise ValueError("the copy is the book")
        return self


HOST: Mapping[str, Any] = {"book": {"tab": "2026", "first_row": 9}}
ITEMS = tuple(
    Setting(key, FILES, "X-1", NumberKind()) for key in ("shop.book", "shop.book.first_row", "shop.copy_tab")
)


def _section() -> LiveSection[Shop]:
    return LiveSection(HOST, Shop.model_validate, ITEMS)


def _row(key: str, value: object, minutes: int = 0) -> StoredSetting:
    return StoredSetting(key, value, "ana", WHEN + timedelta(minutes=minutes))


def test_section_without_stored_rows_gives_host_values_and_model_defaults() -> None:
    """R-A16: the host file's value, else the code default."""
    section = _section()

    assert section.value("shop.book.first_row") == 9
    assert section.value("shop.copy_tab") == "copy"
    assert section.change("shop.copy_tab") is None


def test_put_uses_the_stored_value_and_removing_it_restores_the_host_value() -> None:
    """R-A16: the stored value wins; without it the host's comes back."""
    section = _section()

    section.put("shop.book", _row("shop.book", {"tab": "2027"}))
    assert section.current.book == Book(tab="2027", first_row=9)
    assert section.change("shop.book") is not None

    section.put("shop.book", None)
    assert section.current.book.tab == "2026"


@pytest.mark.parametrize(
    ("key", "value"), [("shop.book.first_row", 3), ("shop.copy_tab", "2026"), ("shop.book", {"x": 1})]
)
def test_candidate_refused_by_the_model_raises_and_changes_nothing(key: str, value: object) -> None:
    """R-A17: the module's own model checks the change, cross-field checks included."""
    section = _section()

    with pytest.raises(ValueError, match="validation error"):
        section.candidate((), key, value)

    assert section.current == Shop.model_validate(HOST)


def test_candidate_without_a_value_drops_the_stored_row() -> None:
    """R-A16: "Original" is the host value over the other stored ones."""
    rows = (_row("shop.copy_tab", "other"), _row("shop.book", {"tab": "2027"}))

    found = _section().candidate(rows, "shop.book", None)

    assert (found.book.tab, found.copy_tab) == ("2026", "other")


def test_candidate_that_would_knock_out_another_change_is_refused() -> None:
    """R-A17: "Original" is refused when another stored change only fits beside the current value."""
    rows = (_row("shop.book", {"tab": "2027"}), _row("shop.copy_tab", "2026", 1))

    with pytest.raises(ValueError, match="the copy is the book"):
        _section().candidate(rows, "shop.book", None)


def test_load_skips_a_row_the_model_no_longer_accepts_and_keeps_the_others() -> None:
    """R-A16: a stored value that no longer passes is not used (E-D203)."""
    section = _section()

    skipped = section.load([_row("shop.book.first_row", 2), _row("shop.copy_tab", "other", 1)])

    assert skipped == ["shop.book.first_row"]
    assert (section.current.book.first_row, section.current.copy_tab) == (9, "other")
    assert section.change("shop.book.first_row") is None


def test_load_applies_changes_oldest_first() -> None:
    """R-A16: two changes that are only valid in the order they were saved both apply."""
    section = _section()

    skipped = section.load([_row("shop.copy_tab", "2027", 1), _row("shop.book", {"tab": "x"}, 2)])

    assert skipped == []
    assert (section.current.book.tab, section.current.copy_tab) == ("x", "2027")


def test_settings_report_a_key_no_module_declares() -> None:
    """R-A16: a row of an unknown key is left out and named (E-D203)."""
    section = _section()
    settings = LiveSettings([section])

    skipped = settings.load([_row("gone.key", 1), _row("shop.copy_tab", "z")])

    assert skipped == ["gone.key"]
    assert settings.section("shop.copy_tab") is section
    assert settings.section("gone.key") is None
    assert [item.key for item in settings.items()] == [item.key for item in ITEMS]


@pytest.mark.parametrize("saved_at", [-5, 5])
def test_saving_an_older_key_again_keeps_the_ones_that_relied_on_it(saved_at: int) -> None:
    """R-A17: the copy took the host book's tab; a later book change must not drop that, in any order."""
    section = _section()
    rows = [_row("shop.book", {"tab": "2027"}), _row("shop.copy_tab", "2026", 1)]
    section.load(rows)
    assert section.candidate(rows, "shop.book", {"tab": "2028"}).copy_tab == "2026"

    section.put("shop.book", _row("shop.book", {"tab": "2028"}, saved_at))

    assert (section.current.book.tab, section.current.copy_tab) == ("2028", "2026")


def test_two_changes_that_only_fit_together_are_both_used() -> None:
    """R-A17: a book and a copy that swapped tabs are used, though neither fits the host alone."""
    section = LiveSection({"book": {"tab": "2026"}, "copy_tab": "copy"}, Shop.model_validate, ITEMS)

    skipped = section.load([_row("shop.book", {"tab": "copy"}), _row("shop.copy_tab", "2026", 1)])

    assert skipped == []
    assert (section.current.book.tab, section.current.copy_tab) == ("copy", "2026")


class Item(BaseModel):
    model_config = ConfigDict(frozen=True)

    code: str
    name: str


class Items(BaseModel):
    model_config = ConfigDict(frozen=True)

    items: tuple[Item, ...]


class Cash(BaseModel):
    model_config = ConfigDict(frozen=True)

    items: tuple[Item, ...]
    cash: str = "Efectivo"

    @model_validator(mode="after")
    def _cash_is_no_item(self) -> "Cash":
        if any(item.name == self.cash for item in self.items):
            raise ValueError("an item is named like cash")
        return self


LISTED: Mapping[str, Any] = {"items": [{"code": "A", "name": "uno"}, {"code": "B", "name": "dos"}]}
OF_B = "bank.items.B"


def _two_readers() -> tuple[LiveSection[Items], LiveSection[Cash], LiveSettings]:
    owner = LiveSection(LISTED, Items.model_validate, (Setting(OF_B, FILES, "X-1", NumberKind()),))
    cash = Setting("other.cash", FILES, "X-2", NumberKind())
    follower = LiveSection(LISTED, Cash.model_validate, (cash,), follows="bank.items.")
    return owner, follower, LiveSettings((owner, follower))


def test_a_listed_item_is_changed_by_its_code_for_every_reader() -> None:
    """R-A27, E-D253: the follower holds the change too, and removing it restores both."""
    owner, follower, settings = _two_readers()

    settings.put(OF_B, _row(OF_B, {"name": "nuevo"}))

    assert [item.name for item in owner.current.items] == ["uno", "nuevo"]
    assert [item.name for item in follower.current.items] == ["uno", "nuevo"]
    assert owner.value(OF_B) == {"code": "B", "name": "nuevo"}
    settings.put(OF_B, None)
    assert follower.current.items[1].name == "dos"


def test_a_change_a_follower_refuses_is_refused() -> None:
    """R-A27: both modules' models check it."""
    _owner, _follower, settings = _two_readers()

    with pytest.raises(ValueError, match="named like cash"):
        settings.candidate((), OF_B, {"name": "Efectivo"})


def test_a_row_of_an_item_no_longer_listed_changes_nothing() -> None:
    """R-A7, R-A27: an account taken off the host file leaves its row harmless."""
    _owner, follower, settings = _two_readers()

    skipped = settings.load([_row("bank.items.Z", {"name": "x"})])

    assert skipped == []
    assert follower.current == Cash.model_validate(LISTED)


def test_a_listed_items_row_changes_only_an_accounts_fields() -> None:
    """E-D252: a stored row with another key, such as the code, does not reach the item."""
    owner, follower, settings = _two_readers()

    settings.load([_row(OF_B, {"name": "nuevo", "code": "A"})])

    assert [(i.code, i.name) for i in owner.current.items] == [("A", "uno"), ("B", "nuevo")]
    assert follower.current.items == owner.current.items
