"""The two idle numbers of R-K47 as /admin settings; the host file's values are their defaults (E-D231)."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from invoicebot.kernel import texts_es
from invoicebot.kernel.live_settings import SCHEDULES, LiveSection, LiveSettings, NumberKind, Setting

MINUTES = "idle.minutes"
MORE_MINUTES = "idle.more_minutes"


@dataclass(frozen=True)
class IdleHost:
    """What ``erp.yaml`` says: the two defaults and the focus timeout the close must come before."""

    minutes: int
    more_minutes: int
    focus_timeout_minutes: int


class IdleSettings(BaseModel):
    """The idle gap and the extra time, 1 to 120 minutes each."""

    model_config = ConfigDict(frozen=True)

    minutes: int = Field(2, ge=1, le=120)
    more_minutes: int = Field(2, ge=1, le=120)


def idle_section(host: IdleHost) -> LiveSection[IdleSettings]:
    """Return the settings; a pair that would close after the focus timeout is refused (R-K47)."""

    def parse(data: Mapping[str, Any]) -> IdleSettings:
        found = IdleSettings.model_validate(data)
        if 3 * found.minutes + found.more_minutes > host.focus_timeout_minutes:
            raise ValueError("3 * idle minutes + more minutes must not exceed the focus timeout")
        return found

    items = (
        Setting(MINUTES, SCHEDULES, texts_es.IDLE_MINUTES_LABEL, NumberKind(), texts_es.IDLE_REFUSED),
        Setting(MORE_MINUTES, SCHEDULES, texts_es.IDLE_MORE_LABEL, NumberKind(), texts_es.IDLE_REFUSED),
    )
    return LiveSection({"minutes": host.minutes, "more_minutes": host.more_minutes}, parse, items)


def idle_settings(settings: LiveSettings) -> IdleSettings:
    """Return the numbers in use now; the model's defaults when the registry holds no idle section."""
    section = settings.section(MINUTES)
    return IdleSettings.model_validate({}) if section is None else section.current
