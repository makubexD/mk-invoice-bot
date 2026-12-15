"""How a date is written in every document and notice: one /admin setting for every module.

The kernel declares it, so ``sales``, ``exports`` and ``expenses`` read one value and none imports
another. Capture's own dates (``pipeline/``, ``rules/``, ``sunat/``) are another thing and stay as they are.
File names that must sort (``YYYYMMDD``) do not use it.
"""

import re
from collections.abc import Mapping, Sequence
from datetime import date
from typing import Final

from pydantic import BaseModel, ConfigDict, field_validator

from invoicebot.kernel import texts_es
from invoicebot.kernel.live_settings import COMPANY, ChoiceKind, LiveSection, LiveSettings, Setting

DATE_FORMAT_KEY: Final = "report.date_format"
DEFAULT_DATE_FORMAT: Final = "%d/%m/%Y"
#: The formats /admin offers; the model accepts any other made of day, month and year and one separator.
DATE_FORMATS: Final = ("%d/%m/%Y", "%d-%m-%Y", "%d.%m.%Y", "%Y-%m-%d")
_SHAPE: Final = re.compile(r"^%[dm]([/.-])%[dm]\1%[Yy]$|^%[Yy]([/.-])%[dm]\2%[dm]$")
_EXAMPLE: Final = date(2026, 12, 31)


class ReportSettings(BaseModel):
    """The date format in use."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    date_format: str = DEFAULT_DATE_FORMAT

    @field_validator("date_format")
    @classmethod
    def _shape(cls, value: str) -> str:
        if _SHAPE.match(value) is None:
            raise ValueError("date_format takes the day, the month and the year, split by one / - or .")
        return value


def report_section() -> LiveSection[ReportSettings]:
    """Return the setting; the host file holds none of it."""
    item = Setting(
        DATE_FORMAT_KEY,
        COMPANY,
        texts_es.DATE_FORMAT_LABEL,
        ChoiceKind(_options),
        texts_es.DATE_FORMAT_REFUSED,
    )
    return LiveSection({}, ReportSettings.model_validate, (item,))


def _options(_texts: Mapping[str, str]) -> Sequence[tuple[str, str]]:
    return [(form, _EXAMPLE.strftime(form)) for form in DATE_FORMATS]


def date_format(settings: LiveSettings) -> str:
    """Return the date format in use."""
    section = settings.section(DATE_FORMAT_KEY)
    return DEFAULT_DATE_FORMAT if section is None else str(section.current.date_format)


def shown_date(settings: LiveSettings, day: date) -> str:
    """Return ``day`` as documents and notices write it."""
    return day.strftime(date_format(settings))
