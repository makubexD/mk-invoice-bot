"""What ``modules.exports`` and /admin say about export operations (mvp3 spec §3)."""

from __future__ import annotations

from typing import Annotated

from pydantic import BaseModel, ConfigDict, Field

_TimeOfDay = Annotated[str, Field(pattern=r"^([01]\d|2[0-3]):[0-5]\d$")]
_Word = Annotated[str, Field(min_length=1, max_length=60)]


class ExportsSettings(BaseModel):
    """The /admin settings of §3."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    load_hour: _TimeOfDay = "19:00"
    guide_gross_kg: int = Field(24000, ge=1, le=100000)
    guide_from: _TimeOfDay = "07:00"
    guide_until: _TimeOfDay = "23:00"
    payment_terms: _Word = "Contado"
    incoterm: _Word = "FOB"
    loading_port: _Word = "CALLAO"
    documents_at: _TimeOfDay = "18:00"
    bl_from: _TimeOfDay = "08:00"
    bl_until: _TimeOfDay = "20:00"
