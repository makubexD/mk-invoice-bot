"""How a date is written in every document and notice: one /admin setting for every module.

The kernel declares it, so ``sales``, ``exports`` and ``expenses`` read one value and none imports
another. Capture's own dates (``pipeline/``, ``rules/``, ``sunat/``) are another thing and stay as they are.
File names that must sort (``YYYYMMDD``) do not use it.
"""

from collections.abc import Mapping, Sequence
from datetime import date
from typing import Final

from pydantic import BaseModel, ConfigDict, field_validator

from invoicebot.kernel import texts_es
from invoicebot.kernel.live_settings import COMPANY, ChoiceKind, LiveSection, LiveSettings, Setting

DATE_FORMAT_KEY: Final = "report.date_format"
DEFAULT_DATE_FORMAT: Final = "%d/%m/%Y"
#: What /admin stores and the history shows, and the ``strftime`` form each one stands for.
DATE_FORMATS: Final = {
    "dd/mm/aaaa": "%d/%m/%Y",
    "dd-mm-aaaa": "%d-%m-%Y",
    "dd.mm.aaaa": "%d.%m.%Y",
    "aaaa-mm-dd": "%Y-%m-%d",
}
DEFAULT_CHOICE: Final = "dd/mm/aaaa"
_TITLES: Final = {
    "dd/mm/aaaa": "31/12/2026 (día/mes/año)",
    "dd-mm-aaaa": "31-12-2026 (día-mes-año)",
    "dd.mm.aaaa": "31.12.2026 (día.mes.año)",
    "aaaa-mm-dd": "2026-12-31 (año-mes-día)",
}


class ReportSettings(BaseModel):
    """The date format in use, as one of :data:`DATE_FORMATS`."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    date_format: str = DEFAULT_CHOICE

    @field_validator("date_format")
    @classmethod
    def _listed(cls, value: str) -> str:
        if value not in DATE_FORMATS:
            raise ValueError(f"date_format is one of {', '.join(DATE_FORMATS)}")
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
    return list(_TITLES.items())


def date_format(settings: LiveSettings) -> str:
    """Return the date format in use."""
    section = settings.section(DATE_FORMAT_KEY)
    return DEFAULT_DATE_FORMAT if section is None else DATE_FORMATS[section.current.date_format]


def shown_date(settings: LiveSettings, day: date) -> str:
    """Return ``day`` as documents and notices write it."""
    return day.strftime(date_format(settings))
