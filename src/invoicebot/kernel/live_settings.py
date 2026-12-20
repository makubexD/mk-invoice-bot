"""The settings the admin can change, as the modules read them now (admin spec R-A16, E-D172).

A module declares its settings and holds one :class:`LiveSection`: the host file's section with
the stored changes on top, checked by the module's own model. A change is one value at a dotted
path of that section (E-D203); a part of the path may name the item of a list by its ``code``.
"""

from collections.abc import Awaitable, Callable, Iterable, Mapping, Sequence
from contextlib import AbstractAsyncContextManager
from dataclasses import dataclass
from datetime import UTC, date, datetime
from typing import Any

from psycopg import AsyncConnection
from pydantic import BaseModel

from invoicebot.channels.base import Attachment, ChannelName, Document
from invoicebot.kernel.capture_docs import is_docs_key
from invoicebot.kernel.module_setup import SUNAT_LOOKUPS, is_choice
from invoicebot.kernel.setting_store import StoredSetting
from invoicebot.kernel.storage import FileFacts

#: The last day of the month every month has; ``AD-097`` says it too.
DAY_OF_MONTH_MAX = 28
#: The biggest picture /admin takes, and its longest side; ``AD-606`` and ``AD-607`` say them too.
IMAGE_MAX_BYTES = 3 * 1024 * 1024
IMAGE_MAX_SIDE = 4000
#: Sorts a value being tried after every stored one.
_NEWEST = datetime.max.replace(tzinfo=UTC)

#: The groups Ajustes lists (R-A19): files and folders, times of day, the company, its bank
#: accounts, and each module's own.
FILES = "files"
COMPANY = "company"
ACCOUNTS = "accounts"
SCHEDULES = "schedules"
SALES = "sales"
PURCHASES = "purchases"
EXPENSES = "expenses"
EXPORTS = "exports"
PACKING_DESIGN = "packing_design"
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
    """A day of the month every month has; the module's model holds the range.

    ``monthly``: its task runs once a month, so a change may wait for the next one (E-D250).
    """

    monthly: bool = False


@dataclass(frozen=True)
class PercentKind:
    """A percent, stored as text such as ``"12.5"`` (E-D207)."""


@dataclass(frozen=True)
class TextKind:
    """A line of text; ``max_chars`` is for one longer than /admin's usual short line.

    ``falta_if_empty``: an empty value is shown as "falta" (a value the owner has yet to type, E-D610).
    """

    max_chars: int | None = None
    falta_if_empty: bool = False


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


@dataclass(frozen=True)
class PicksKind:
    """A set of ids, each added or removed with one press (R-W5, E-D461).

    Stored as a list; None means ``defaults``. ``options`` returns the ``(id, name)`` to pick from.
    Both only read through the caller's connection.
    """

    options: Callable[[AsyncConnection[Any]], Awaitable[Sequence[tuple[int, str]]]]
    defaults: Callable[[AsyncConnection[Any]], Awaitable[Sequence[int]]]


@dataclass(frozen=True)
class AccountKind:
    """One bank account's :data:`ACCOUNT_FIELDS`; its other keys are the host's (R-A27, E-D252)."""


#: What of an account /admin changes.
ACCOUNT_FIELDS = ("name", "sheet_code", "active", "by_mail")


@dataclass(frozen=True)
class AnexoKind:
    """The company's anexos, a list of ``{code, address}`` stored whole (R-A26)."""

    address_max: int


@dataclass(frozen=True)
class ImageKind:
    """A picture the module keeps itself: no stored setting and no host value (R-E39).

    ``read`` downloads an attachment and returns the bytes to keep, None when it is refused; it is
    called with no transaction open and raises ``MediaUnavailable``. ``save`` stores them as the
    person's change and ``stored`` returns who changed it and when, None with no picture; both use
    the caller's connection.
    """

    read: Callable[[ChannelName, Attachment], Awaitable[bytes | None]]
    save: Callable[[AsyncConnection[Any], bytes, str], Awaitable[None]]
    stored: Callable[[AsyncConnection[Any]], Awaitable[tuple[str, datetime] | None]]


@dataclass(frozen=True)
class StatusKind:
    """A row the admin only reads: "puesto" when ``put()`` is true, else "falta", never a value.

    It has no stored setting and no host value, and nothing can change it from /admin.
    """

    put: Callable[[], bool]


@dataclass(frozen=True)
class ActionDone:
    """What an :class:`ActionKind` did: the text that tells it, and the settings it changed.

    ``changed`` maps each changed setting's key to the detail the history keeps.
    """

    text_id: str
    values: Mapping[str, str]
    changed: Mapping[str, Mapping[str, Any]]


@dataclass(frozen=True)
class ActionKind:
    """A row that does one job when its button is pressed and keeps no value (R-E50).

    ``describe`` is the text id that says what the job reads. ``run`` is called with the caller's
    connection, the person who pressed and the texts; it changes only what it reports in
    ``ActionDone.changed``.
    """

    describe: str
    run: Callable[[AsyncConnection[Any], str, Mapping[str, str]], Awaitable[ActionDone]]


type SettingKind = (
    FolderKind
    | SheetKind
    | NumberKind
    | DayKind
    | PercentKind
    | TextKind
    | TimeKind
    | ChoiceKind
    | PairsKind
    | PicksKind
    | AccountKind
    | AnexoKind
    | ImageKind
    | StatusKind
    | ActionKind
)


class SampleRefused(Exception):
    """No sample can be made: the text that says why, with its values."""

    def __init__(self, text_id: str, **values: str) -> None:
        super().__init__(text_id)
        self.text_id = text_id
        self.values = values


@dataclass(frozen=True)
class Sample:
    """A file that shows what a setting changes, with invented data (R-E49).

    ``make`` gets the module's settings in use and the texts; it only reads through the
    caller's connection, returns the file and raises ``SampleRefused``. ``caption`` is its text id.
    """

    caption: str
    make: Callable[[AsyncConnection[Any], Any, Mapping[str, str]], Awaitable[Document]]


@dataclass(frozen=True)
class Setting:
    """One setting the admin can change.

    ``key`` is ``<module>.<path>``, ``label`` the text id of its name and ``refusal`` the text id
    that says what the module's model expects (R-A17). ``code`` fills ``{code}`` of the label when
    a module declares one setting per item. ``owner_value`` is the value only the owner may switch
    to (E-D226). Only the owner changes an ``owner_only`` setting at all. ``sample`` gives the
    card a "Ver PDF" button. ``admin_refuses`` says True for a value the models take but /admin
    must not save today; a stored or host value is never checked with it.
    """

    key: str
    group: str
    label: str
    kind: SettingKind
    refusal: str | None = None
    code: str = ""
    owner_value: str | None = None
    owner_only: bool = False
    sample: Sample | None = None
    admin_refuses: Callable[[Any, date], bool] | None = None


def _at(data: Any, part: str) -> Any:  # JSON
    """The value at ``part``: a key of a mapping, or the item of a list with that ``code``."""
    if isinstance(data, Mapping):
        return data.get(part)
    return next((item for item in data if item.get("code") == part), None)


def _applied(data: Any, path: Sequence[str], value: Any) -> Any:  # JSON
    """Return a copy of ``data`` with ``value`` at ``path``; a mapping value merges into the one there.

    A list with no item of that ``code`` stays as it is.
    """
    head, *rest = path
    old = _at(data, head)
    if rest:
        value = _applied(old or {}, rest, value)
    elif isinstance(value, Mapping):
        if not isinstance(data, Mapping):
            # A list item is an account: a stored row never reaches its other fields (E-D252).
            value = {name: value[name] for name in ACCOUNT_FIELDS if name in value}
        value = {**(old or {}), **value}
    if isinstance(data, Mapping):
        return {**data, head: value}
    return [value if item is old else item for item in data]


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
        follows: str | tuple[str, ...] | None = None,
    ) -> None:
        """Start from the host file's ``section``; ``parse`` is the module's own check of it.

        ``follows`` is the prefix, or prefixes, of another module's keys whose values this section holds too.

        Raises:
            ValueError: the host section does not pass ``parse``.
        """
        self.items = {item.key: item for item in items}
        self._host = dict(section)
        self._parse = parse
        self._follows = follows
        self._changes: dict[str, StoredSetting] = {}
        self.current = parse(self._host)

    def reads(self, key: str) -> bool:
        """Whether a row of ``key`` changes this section, declared here or followed."""
        return key in self.items or (self._follows is not None and key.startswith(self._follows))

    def load(self, rows: Iterable[StoredSetting]) -> list[str]:
        """Use the rows this section reads; return the keys the model no longer accepts."""
        self._changes = {row.key: row for row in rows if self.reads(row.key)}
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
        own = [row for row in stored if self.reads(row.key)]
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
            found = _at(found, part)
        if (item := self.items.get(key)) is not None and isinstance(item.kind, AccountKind):
            return {name: found[name] for name in ACCOUNT_FIELDS}  # nothing else is shown or audited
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
        self._all = tuple(sections)
        self._sections = {key: section for section in self._all for key in section.items}

    def items(self) -> tuple[Setting, ...]:
        """Return every setting in the order the modules declare them."""
        return tuple(section.items[key] for key, section in self._sections.items())

    def section(self, key: str) -> LiveSection[Any] | None:
        """Return the section that declares ``key``, or None."""
        return self._sections.get(key)

    def load(self, rows: Sequence[StoredSetting]) -> list[str]:
        """Use ``rows``; return the keys not in use: refused by a model or declared by no module."""
        skipped = [
            row.key
            for row in rows
            if not is_choice(row.key)
            and row.key != SUNAT_LOOKUPS
            and not is_docs_key(row.key)
            and not any(section.reads(row.key) for section in self._all)
        ]
        for section in self._all:
            skipped += section.load(rows)
        return skipped

    def put(self, key: str, row: StoredSetting | None) -> None:
        """Use ``row`` for ``key`` (None: the host file's value)."""
        for section in self._all:
            if section.reads(key):
                section.put(key, row)

    def candidate(self, stored: Sequence[StoredSetting], key: str, value: Any) -> BaseModel:  # JSON
        """Return the declaring section's settings with ``value`` for ``key``, as every reader accepts it.

        Raises:
            ValueError: the declaring module or a follower refuses it.
            KeyError: no module declares ``key``.
        """
        owner = self._sections[key]
        for section in self._all:
            if section is not owner and section.reads(key):
                section.candidate(stored, key, value)
        settings: BaseModel = owner.candidate(stored, key, value)
        return settings
