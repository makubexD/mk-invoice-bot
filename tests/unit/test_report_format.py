"""The date format of documents and notices: one /admin setting, default as today (report config, slice 2)."""

from datetime import UTC, date, datetime

import pytest
from pydantic import ValidationError

from invoicebot.kernel.live_settings import LiveSettings
from invoicebot.kernel.registry import Registry
from invoicebot.kernel.report_format import (
    DATE_FORMAT_KEY,
    DATE_FORMATS,
    ReportSettings,
    date_format,
    report_section,
    shown_date,
)
from invoicebot.kernel.setting_store import StoredSetting

DAY = date(2026, 1, 4)


def _live(value: str | None) -> LiveSettings:
    live = LiveSettings([report_section()])
    if value is not None:
        live.load([StoredSetting(DATE_FORMAT_KEY, value, "owner", datetime(2026, 1, 1, tzinfo=UTC))])
    return live


def test_without_the_setting_a_date_is_written_as_before() -> None:
    assert shown_date(LiveSettings(()), DAY) == "04/01/2026"


def test_the_default_of_the_declared_setting_is_the_old_format() -> None:
    assert shown_date(_live(None), DAY) == "04/01/2026"


@pytest.mark.parametrize(
    ("form", "text"),
    [("dd-mm-aaaa", "04-01-2026"), ("dd.mm.aaaa", "04.01.2026"), ("aaaa-mm-dd", "2026-01-04")],
)
def test_another_format_changes_every_date(form: str, text: str) -> None:
    assert shown_date(_live(form), DAY) == text


@pytest.mark.parametrize("bad", ["", "%d/%m/%Y", "%d/%d/%Y", "%m/%d/%Y", "dd/mm/aa", "dd/mm/aaaa\n", "hoy"])
def test_a_format_that_is_not_a_date_is_refused(bad: str) -> None:
    with pytest.raises(ValidationError):
        ReportSettings(date_format=bad)


def test_a_refused_stored_format_leaves_the_default_in_use() -> None:
    live = _live(None)
    skipped = live.load([StoredSetting(DATE_FORMAT_KEY, "hoy", "owner", datetime(2026, 1, 1, tzinfo=UTC))])
    assert skipped == [DATE_FORMAT_KEY]
    assert date_format(live) == "%d/%m/%Y"


def test_every_offered_format_is_accepted() -> None:
    for form in DATE_FORMATS:
        assert ReportSettings(date_format=form).date_format == form
        assert shown_date(_live(form), DAY) == DAY.strftime(DATE_FORMATS[form])


def test_the_section_is_declared_only_for_a_module_that_asks() -> None:
    assert Registry.build([], frozenset()).settings.section(DATE_FORMAT_KEY) is None
