"""Notice types and their routes (mvp2b spec R-Q3, R-Q4)."""

from datetime import UTC, datetime, time

import pytest

from invoicebot.kernel.live_settings import LiveSettings
from invoicebot.kernel.notices import (
    TYPES,
    NoticeSettings,
    admins,
    notice_section,
    notice_settings,
    route_of,
    send_notice,
)
from invoicebot.kernel.setting_store import StoredSetting

WHEN = datetime(2027, 1, 4, 12, tzinfo=UTC)
DEFAULTS = {
    "quote_sent": "now",
    "reply": "now",
    "to_pay": "now",
    "payment": "now",
    "merma": "now",
    "lapsed": "summary",
    "expenses_missing": "summary",
}


def _settings(**stored: str) -> LiveSettings:
    live = LiveSettings([notice_section()])
    live.load([StoredSetting(f"notices.{key}", value, "owner", WHEN) for key, value in stored.items()])
    return live


async def _sent(
    settings: LiveSettings, key: str, recipients: list[str], actor: str | None = None
) -> list[str]:
    queued: list[str] = []

    async def queue(profile_id: str) -> None:
        queued.append(profile_id)

    await send_notice(settings, key, recipients, queue, actor=actor)
    return queued


@pytest.mark.parametrize(("key", "route"), DEFAULTS.items())
def test_each_type_has_its_default_route(key: str, route: str) -> None:
    """R-Q3: lapsed and missing expenses go to the summary, the rest go at once."""
    assert route_of(_settings(), key) == route


def test_the_types_are_the_seven_of_the_spec() -> None:
    """R-Q3: the kernel fixes the types."""
    assert [notice.key for notice in TYPES] == list(DEFAULTS)


def test_a_stored_route_wins() -> None:
    """R-Q3, R-Q6: the admin's choice replaces the default."""
    assert route_of(_settings(payment="summary"), "payment") == "summary"


@pytest.mark.parametrize(("key", "route"), [("reply", "off"), ("lapsed", "now"), ("merma", "summary")])
def test_a_route_the_type_does_not_offer_is_ignored(key: str, route: str) -> None:
    """R-Q3: a type offers only the routes it has a text for."""
    settings = _settings(**{key: route, "payment": "off"})

    assert route_of(settings, key) == DEFAULTS[key]
    assert route_of(settings, "payment") == "off"


def test_the_summary_hour_is_read_and_changed() -> None:
    """R-Q5, R-Q6: 08:00 until the admin changes it."""
    assert notice_settings(_settings()).summary_at == time(8, 0)
    assert notice_settings(_settings(summary_at="18:30")).summary_at == time(18, 30)


async def test_a_notice_reaches_each_person_once() -> None:
    """R-Q4: a person who would get the same notice twice gets it once."""
    assert await _sent(_settings(), "payment", ["ana", "owner", "ana"]) == ["ana", "owner"]


async def test_the_actor_gets_none() -> None:
    """R-Q4: never the person who registered it."""
    assert await _sent(_settings(), "payment", ["ana", "owner"], actor="ana") == ["owner"]


@pytest.mark.parametrize("route", ["summary", "off"])
async def test_summary_and_off_queue_nothing(route: str) -> None:
    """R-Q3: only ``now`` sends at once."""
    assert await _sent(_settings(payment=route), "payment", ["ana"]) == []


def test_the_admin_is_the_owner_and_the_config_admins() -> None:
    """R-Q4: each once."""
    assert admins("owner", frozenset({"owner", "boss"})) == ("owner", "boss")


def test_the_reply_window_is_an_hour_and_stays_between_a_minute_and_a_day() -> None:
    """E-D720: ``notices.reply_gap_minutes`` defaults to 60 and refuses 0 and more than 1440."""
    assert NoticeSettings.model_validate({}).reply_gap_minutes == 60
    for bad in (0, 1441):
        with pytest.raises(ValueError, match="reply_gap_minutes"):
            NoticeSettings.model_validate({"reply_gap_minutes": bad})
