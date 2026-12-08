"""The settings the admin can change, as the modules read them now (admin spec R-A16, E-D172).

A module declares its settings and holds one :class:`LiveSection`: the host file's section with
the stored changes on top, checked by the module's own model. A change is one value at a dotted
path of that section (E-D203).
"""

from collections.abc import Awaitable, Callable, Iterable, Mapping, Sequence
from contextlib import AbstractAsyncContextManager
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from psycopg import AsyncConnection
from pydantic import BaseModel

from invoicebot.kernel.setting_store import StoredSetting
from invoicebot.kernel.storage import FileFacts

#: The last day of the month every month has; ``AD-097`` says it too.
DAY_OF_MONTH_MAX = 28
#: Sorts a value being tried after every stored one.
_NEWEST = datetime.max.replace(tzinfo=UTC)

#: The groups Ajustes lists (R-A19): files and folders, times of day, and each module's own.
FILES = "files"
SCHEDULES = "schedules"
SALES = "sales"
PURCHASES = "purchases"
EXPENSES = "expenses"
MESSAGING = "messaging"


@dataclass(frozen=True)
class FolderKind:
    """A Drive folder id; ``look`` returns its facts, None when it is in the bin (R-A20)."""

    look: Callable[[str], Awaitable[FileFacts | None]]


#: Given a way to open a transaction, a file and a tab: the text id that refuses the tab, or None.
#: It only reads, and is called with no transaction open.
type TabRefusal = Callable[
    [Callable[[], AbstractAsyncContextManager[AsyncConnection[Any]]], str, str], Awaitable[str | None]
]


@dataclass(frozen=True)
class SheetKind:
    """A spreadsheet and a tab, stored as ``spreadsheet_id`` and ``tab``.

    ``tabs_of`` lists its tabs and ``look`` returns the file's facts, None when it is in the bin (R-A20).
    A setting whose tab the bot overwrites gives ``tab_refusal``.
    """

    tabs_of: Callable[[str], Awaitable[Sequence[str]]]
    look: Callable[[str], Awaitable[FileFacts | None]]
    tab_refusal: TabRefusal | None = None


@dataclass(frozen=True)
class NumberKind:
    """A whole number."""


@dataclass(frozen=True)
class DayKind:
    """A day of the month every month has; the module's model holds the range."""


@dataclass(frozen=True)
class PercentKind:
    """A percent, stored as text such as ``"12.5"`` (E-D207)."""


@dataclass(frozen=True)
class TextKind:
    """A short line of text."""


@dataclass(frozen=True)
class TimeKind:
    """A time of day, stored as ``"HH:MM"``."""


@dataclass(frozen=True)
class ChoiceKind:
    """One of a few values, an account among them (E-D206).

    ``options`` returns ``(value, title)`` pairs; it gets the texts in use, for titles that are texts.
    """

    options: Callable[[Mapping[str, str]], Sequence[tuple[str, str]]]


@dataclass(frozen=True)
class PairsKind:
    """A list of ``[first id, second id]`` pairs, changed one pair at a time (R-A21, E-D209).

    ``first`` and ``second`` are the text ids that name the sides. ``search`` returns the
    ``(id, title)`` matches of side 0 or 1, and ``names`` the title of each id it still knows.
    Both only read through the caller's connection.
    """

    first: str
    second: str
    search: Callable[[AsyncConnection[Any], int, str], Awaitable[Sequence[tuple[str, str]]]]
    names: Callable[[AsyncConnection[Any], Sequence[str]], Awaitable[Mapping[str, str]]]


type SettingKind = (
    FolderKind | SheetKind | NumberKind | DayKind | PercentKind | TextKind | TimeKind | ChoiceKind | PairsKind
)


@dataclass(frozen=True)
class Setting:
    """One setting the admin can change.

    ``key`` is ``<module>.<path>``, ``label`` the text id of its name and ``refusal`` the text id
    that says what the module's model expects (R-A17). ``owner_value`` is the value only the owner
    may switch to (E-D226).
    """

    key: str
    group: str
    label: str
    kind: SettingKind
    refusal: str | None = None
    owner_value: str | None = None


def _applied(data: Mapping[str, Any], path: Sequence[str], value: Any) -> dict[str, Any]:  # JSON
    """Return a copy of ``data`` with ``value`` at ``path``; a mapping value merges into the one there."""
    head, *rest = path
    if rest:
        value = _applied(data.get(head) or {}, rest, value)
    elif isinstance(value, Mapping):
        value = {**(data.get(head) or {}), **value}
    return {**data, head: value}


def _path(key: str) -> list[str]:
    return key.split(".")[1:]


def _oldest_first(rows: Iterable[StoredSetting]) -> list[StoredSetting]:
    return sorted(rows, key=lambda row: (row.changed_at, row.key))


class LiveSection[M: BaseModel]:
    """One module's settings as they are now; one instance is shared by every reader."""

    def __init__(
        self,
        section: Mapping[str, Any],
        parse: Callable[[Mapping[str, Any]], M],
        items: Sequence[Setting],
    ) -> None:
        """Start from the host file's ``section``; ``parse`` is the module's own check of it.

        Raises:
            ValueError: the host section does not pass ``parse``.
        """
        self.items = {item.key: item for item in items}
        self._host = dict(section)
        self._parse = parse
        self._changes: dict[str, StoredSetting] = {}
        self.current = parse(self._host)

    def load(self, rows: Iterable[StoredSetting]) -> list[str]:
        """Use the rows of this section's settings; return the keys the model no longer accepts."""
        self._changes = {row.key: row for row in rows if row.key in self.items}
        data, used = self._usable(self._changes.values())
        self.current = self._parse(data)
        return [key for key in self._changes if key not in used]

    def put(self, key: str, row: StoredSetting | None) -> None:
        """Use ``row`` for ``key``, or the host file's value when ``row`` is None."""
        rows = {name: kept for name, kept in self._changes.items() if name != key}
        if row is not None:
            rows[key] = row
        self.load(rows.values())

    def change(self, key: str) -> StoredSetting | None:
        """Return the stored change of ``key`` that is in use, or None."""
        row = self._changes.get(key)
        return row if row is not None and key in self._usable(self._changes.values())[1] else None

    def candidate(self, stored: Iterable[StoredSetting], key: str, value: Any) -> M:  # JSON
        """Return the settings as they would be with ``value`` for ``key`` (None: the host's) (R-A17).

        Every other change in use now stays: a value that would knock one out is refused.

        Raises:
            ValueError: the module's model refuses them.
        """
        own = [row for row in stored if row.key in self.items]
        wanted = self._usable(own)[1] - {key}
        after = [row for row in own if row.key != key]
        if value is not None:
            after.append(StoredSetting(key, value, "", _NEWEST))
            wanted.add(key)
        data, used = self._usable(after)
        if not wanted <= used:
            data = self._with(after)  # refused as a whole, so the model says why
        return self._parse(data)

    def value(self, key: str, settings: M | None = None) -> Any:  # JSON
        """Return the value of ``key`` in ``settings``, by default the ones in use, as JSON."""
        found: Any = (self.current if settings is None else settings).model_dump(mode="json")
        for part in _path(key):
            found = found[part]
        return found

    def _usable(self, rows: Iterable[StoredSetting]) -> tuple[dict[str, Any], set[str]]:
        """Return the host section with the ``rows`` the model accepts, and which those are.

        Rows are taken together, whatever order they were saved in: two may only fit as a pair.
        When the whole set is refused, they are added oldest first and a refused one is tried
        again after the others.
        """
        pending = _oldest_first(rows)
        data = self._with(pending)
        if self._accepts(data):
            return data, {row.key for row in pending}
        data, used = self._host, set[str]()
        added = True
        while added:
            added = False
            for row in pending:
                tried = _applied(data, _path(row.key), row.value)
                if row.key not in used and self._accepts(tried):
                    data, added = tried, True
                    used.add(row.key)
        return data, used

    def _with(self, rows: Iterable[StoredSetting]) -> dict[str, Any]:
        data = self._host
        for row in _oldest_first(rows):
            data = _applied(data, _path(row.key), row.value)
        return data

    def _accepts(self, data: Mapping[str, Any]) -> bool:
        try:
            self._parse(data)
        except ValueError:
            return False
        return True


class LiveSettings:
    """Every enabled module's settings, for the admin screens; it knows no module's model."""

    def __init__(self, sections: Iterable[LiveSection[Any]]) -> None:
        """Gather ``sections`` in module order."""
        self._sections = {key: section for section in sections for key in section.items}

    def items(self) -> tuple[Setting, ...]:
        """Return every setting in the order the modules declare them."""
        return tuple(section.items[key] for key, section in self._sections.items())

    def section(self, key: str) -> LiveSection[Any] | None:
        """Return the section that declares ``key``, or None."""
        return self._sections.get(key)

    def load(self, rows: Sequence[StoredSetting]) -> list[str]:
        """Use ``rows``; return the keys not in use: refused by a model or declared by no module."""
        skipped = [row.key for row in rows if row.key not in self._sections]
        for section in dict.fromkeys(self._sections.values()):
            skipped += section.load(rows)
        return skipped

    def put(self, key: str, row: StoredSetting | None) -> None:
        """Use ``row`` for ``key`` (None: the host file's value)."""
        if (section := self._sections.get(key)) is not None:
            section.put(key, row)
