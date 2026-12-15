"""The notice types, the route each one takes and the one way a module sends one (mvp2b spec R-Q3).

A route is the setting ``notices.<type>``; the summary's hour is ``notices.summary_at``. A notice that
says something failed and needs a person has no type and does not pass through here. Who the
recipients are (R-Q4) is the calling module's business.
"""

from collections.abc import Awaitable, Callable, Iterable, Mapping
from dataclasses import dataclass
from datetime import time
from functools import partial
from typing import Any

from psycopg import AsyncConnection
from pydantic import BaseModel, ConfigDict, Field, model_validator

from invoicebot.kernel import notice_holds, texts_es
from invoicebot.kernel.config import TimeOfDay
from invoicebot.kernel.live_settings import (
    SCHEDULES,
    ChoiceKind,
    LiveSection,
    LiveSettings,
    NumberKind,
    Setting,
    TimeKind,
)

NOW = "now"
SUMMARY = "summary"
OFF = "off"
#: Each route's button and its word inside a sentence.
ROUTE_LABELS = {
    NOW: texts_es.ROUTE_NOW,
    SUMMARY: texts_es.ROUTE_SUMMARY,
    OFF: texts_es.ROUTE_OFF,
}
ROUTE_WORDS = {NOW: "K-508", SUMMARY: "K-509", OFF: "K-510"}
#: The settings group of the routes: Ajustes does not list it, Admin → Avisos edits them (R-Q6).
ROUTES_GROUP = "notices"
_SECTION = "notices"
SUMMARY_AT = f"{_SECTION}.summary_at"
REPLY_GAP = f"{_SECTION}.reply_gap_minutes"


@dataclass(frozen=True)
class NoticeType:
    """One kind of notice: its name, the text id of its label and the routes it has a text for."""

    key: str
    label: str
    routes: tuple[str, ...]
    default: str = NOW

    @property
    def setting(self) -> str:
        """The key of the setting that holds this type's route."""
        return f"{_SECTION}.{self.key}"


_ALL = (NOW, SUMMARY, OFF)
TYPES = (
    NoticeType("quote_sent", "K-102", _ALL),
    NoticeType("reply", "K-103", (NOW,)),
    NoticeType("to_pay", "K-104", (NOW,)),
    NoticeType("payment", "K-105", _ALL),
    NoticeType("merma", "K-106", (NOW, OFF)),
    NoticeType("lapsed", "K-107", (SUMMARY, OFF), SUMMARY),
    NoticeType("expenses_missing", "K-108", _ALL, SUMMARY),
)
BY_KEY = {notice.key: notice for notice in TYPES}


class NoticeSettings(BaseModel):
    """The routes in use, one field per type of :data:`TYPES`, and the summary's hour."""

    model_config = ConfigDict(extra="allow", frozen=True)

    summary_at: TimeOfDay = time(8, 0)
    #: Minutes between the reply notices of one request; the ones between wait for a summary (question 42).
    reply_gap_minutes: int = Field(60, ge=1, le=1440)

    @model_validator(mode="before")
    @classmethod
    def _defaults(cls, data: Mapping[str, Any]) -> dict[str, Any]:
        return {**{notice.key: notice.default for notice in TYPES}, **data}

    @model_validator(mode="after")
    def _offered(self) -> "NoticeSettings":
        for key, route in (self.model_extra or {}).items():
            if key not in BY_KEY or route not in BY_KEY[key].routes:
                raise ValueError(f"notice {key!r} does not offer that route")
        return self

    def route(self, key: str) -> str:
        """Return the route of the notice type ``key``."""
        return str((self.model_extra or {})[key])


def _options(notice: NoticeType, texts: Mapping[str, str]) -> list[tuple[str, str]]:
    return [(route, texts[ROUTE_LABELS[route]]) for route in notice.routes]


def notice_section() -> LiveSection[NoticeSettings]:
    """Return the kernel's own settings; the host file holds none of them (R-Q2)."""
    routes = tuple(
        Setting(notice.setting, ROUTES_GROUP, notice.label, ChoiceKind(partial(_options, notice)))
        for notice in TYPES
    )
    hour = Setting(SUMMARY_AT, SCHEDULES, texts_es.SUMMARY_AT_LABEL, TimeKind())
    gap = Setting(REPLY_GAP, SCHEDULES, texts_es.REPLY_GAP_LABEL, NumberKind())
    return LiveSection({}, NoticeSettings.model_validate, (hour, gap, *routes))


def notice_settings(settings: LiveSettings) -> NoticeSettings:
    """Return the notice settings in use; the defaults when no enabled module has notices."""
    section = settings.section(SUMMARY_AT)
    return NoticeSettings.model_validate({}) if section is None else section.current


def route_of(settings: LiveSettings, key: str) -> str:
    """Return how the notice type ``key`` goes out now."""
    return notice_settings(settings).route(key)


async def send_notice(
    settings: LiveSettings,
    key: str,
    recipients: Iterable[str],
    queue: Callable[[str], Awaitable[None]],
    *,
    actor: str | None = None,
) -> None:
    """Queue a notice of type ``key`` once to each recipient, when its route is ``now`` (R-Q3, R-Q4).

    ``queue`` writes the message for one profile id, in the caller's transaction. ``actor``, the
    person whose action this is about, gets none. A ``summary`` notice is covered by the module's
    summary lines and an ``off`` one is dropped.
    """
    if route_of(settings, key) != NOW:
        return
    for profile_id in dict.fromkeys(recipients):
        if profile_id != actor:
            await queue(profile_id)


def admins(owner: str, admin_profiles: frozenset[str]) -> tuple[str, ...]:
    """Return "the admin" of R-Q4: the owner and every ``admin: true`` profile, each once."""
    return tuple(dict.fromkeys((owner, *sorted(admin_profiles))))


async def send_reply_notice(
    conn: AsyncConnection[Any],
    settings: LiveSettings,
    record: str,
    recipients: Iterable[str],
    queue: Callable[[str], Awaitable[None]],
) -> None:
    """Send a ``reply`` notice about ``record`` now, or count it for the summary of its window (question 42).

    The first notice of a record goes at once; the ones that follow within ``reply_gap_minutes`` wait.
    """
    if route_of(settings, "reply") != NOW:
        return
    if await notice_holds.admit(conn, record, notice_settings(settings).reply_gap_minutes):
        await send_notice(settings, "reply", recipients, queue)
