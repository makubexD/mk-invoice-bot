"""The IGV rate the ERP works with: one /admin setting for every module that needs it (E-D268).

The kernel declares it, so ``sales`` and ``purchases`` read one value and neither imports the other.
Capture's ``extraction.igv_rates`` is another thing: the rates it accepts on a document.
"""

from decimal import Decimal

from pydantic import BaseModel, ConfigDict, Field

from invoicebot.kernel import texts_es
from invoicebot.kernel.live_settings import PURCHASES, LiveSection, LiveSettings, PercentKind, Setting

IGV_KEY = "purchases.igv_pct"


class IgvSettings(BaseModel):
    """The IGV percent in use."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    igv_pct: Decimal = Field(Decimal(18), ge=0, lt=100)


def igv_section() -> LiveSection[IgvSettings]:
    """Return the setting; the host file holds none of it."""
    item = Setting(IGV_KEY, PURCHASES, texts_es.IGV_LABEL, PercentKind(), texts_es.IGV_REFUSED)
    return LiveSection({}, IgvSettings.model_validate, (item,))


def igv_pct(settings: LiveSettings) -> Decimal:
    """Return the IGV percent in use."""
    section = settings.section(IGV_KEY)
    settings_now: IgvSettings = IgvSettings.model_validate({}) if section is None else section.current
    return settings_now.igv_pct
