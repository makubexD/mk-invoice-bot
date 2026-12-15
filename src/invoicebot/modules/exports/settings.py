"""What ``modules.exports`` and /admin say about export operations (mvp3 spec §3)."""

from __future__ import annotations

import re
import unicodedata
from datetime import time
from typing import Annotated, Any, Literal

from pydantic import AfterValidator, BaseModel, ConfigDict, Field, field_validator, model_validator

from invoicebot.kernel.config import LATEST_TIME, ErpConfig
from invoicebot.kernel.mail_address import is_mail_address
from invoicebot.modules.catalog import api as catalog_api
from invoicebot.modules.exports.packing_pdf import (
    Design,
    FontChoice,
    LogoSide,
    LogoSize,
    Margin,
    Shade,
    SignaturePlace,
    SignatureSize,
    TextSize,
)

_TimeOfDay = Annotated[str, Field(pattern=r"^([01]\d|2[0-3]):[0-5]\d$")]


def _not_late(value: str) -> str:
    """``value``, unless it is later than a task can be looked for (admin spec R-A25)."""
    if time.fromisoformat(value) > LATEST_TIME:
        raise ValueError(f"a start time is at most {LATEST_TIME:%H:%M}")
    return value


#: A time something starts at: up to 23:50, as ``AD-082`` says; a window's end may be later.
_StartTime = Annotated[_TimeOfDay, AfterValidator(_not_late)]
_Word = Annotated[str, Field(min_length=1, max_length=60)]
#: The longest list of forwarder addresses, as typed in /admin.
FORWARDERS_MAX_CHARS = 300
#: What the bot may issue through SUNAT (R-E40); a document kind, as the issuer port names it.
IssuingKind = Literal["guide", "invoice", "credit_note"]
#: The series of each kind: ``F`` and 3 characters, or ``T`` and 3 digits for a guide (R-E40).
SERIES_FORMATS: dict[IssuingKind, str] = {
    "guide": r"^T[0-9]{3}$",
    "invoice": r"^F[A-Z0-9]{3}$",
    "credit_note": r"^F[A-Z0-9]{3}$",
}
#: The setting field that holds each kind's series (E-D610).
SERIES_FIELDS: dict[IssuingKind, str] = {kind: f"issuing_series_{kind}" for kind in SERIES_FORMATS}


class IssuingConfig(BaseModel):
    """``modules.exports.issuing``: the switch of R-E40, read from the host file and never from /admin."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    kinds: frozenset[IssuingKind] = frozenset()
    environment: Literal["test", "production"] = "test"


#: Who besides the admin sees the amount collected: nobody, or whoever holds ``embarques``.
CollectedVisibleTo = Literal["admin", "embarques"]


#: The (start, end) settings of each reminder window; ``Window.holds`` needs the start before the end.
WINDOW_FIELDS = (("guide_from", "guide_until"), ("bl_from", "bl_until"))


class ExportsSettings(BaseModel):
    """The /admin settings of §3, and the company's anexos the catalog holds (R-E6)."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    load_hour: _StartTime = "19:00"
    guide_gross_kg: int = Field(24000, ge=1, le=100000)
    guide_from: _StartTime = "07:00"
    guide_until: _TimeOfDay = "23:00"
    payment_terms: _Word = "Contado"
    incoterm: _Word = "FOB"
    loading_port: _Word = "CALLAO"
    documents_at: _StartTime = "18:00"
    bl_from: _StartTime = "08:00"
    bl_until: _TimeOfDay = "20:00"
    collected_visible_to: CollectedVisibleTo = "admin"
    #: The look of the packing list (R-E49); each default is the page without a choice.
    packing_font: FontChoice = "mixed"
    packing_text_size: TextSize = "normal"
    packing_logo_size: LogoSize = "normal"
    packing_logo_side: LogoSide = "left"
    packing_signature_size: SignatureSize = "normal"
    packing_signature_place: SignaturePlace = "same"
    packing_accent: Shade = "teal"
    packing_link: Shade = "blue"
    packing_margin: Margin = "normal"
    #: The forwarder's addresses, comma separated: one text in /admin, a list or text in the host file.
    forwarder_emails: str = Field("", max_length=FORWARDERS_MAX_CHARS)
    #: The offers all unverified forwarder mails may raise in a day (question 40).
    unverified_offers_per_day: int = Field(20, ge=1, le=1000)
    company_anexos: tuple[catalog_api.CompanyAnexo, ...] = ()
    #: The switch is the host file's alone: no /admin item or stored row reaches it (R-E40, E-D602).
    issuing: IssuingConfig = IssuingConfig()
    #: Empty until the owner types it: "falta" (E-D610).
    issuing_series_guide: str = ""
    issuing_series_invoice: str = ""
    issuing_series_credit_note: str = ""

    @field_validator(
        "issuing_series_guide", "issuing_series_invoice", "issuing_series_credit_note", mode="before"
    )
    @classmethod
    def _series_upper(cls, value: object) -> object:
        return unicodedata.normalize("NFKC", value).strip().upper() if isinstance(value, str) else value

    @model_validator(mode="after")
    def _windows_fit(self) -> ExportsSettings:
        """A reminder window ends after it starts, or its reminders never go out (R-E6)."""
        for start_field, end_field in WINDOW_FIELDS:
            if getattr(self, start_field) >= getattr(self, end_field):
                raise ValueError(f"{start_field} must be before {end_field}")
        return self

    @model_validator(mode="after")
    def _series_fit(self) -> ExportsSettings:
        taken: set[str] = set()
        for kind, field in SERIES_FIELDS.items():
            series: str = getattr(self, field)
            if not series:
                continue
            if not re.fullmatch(SERIES_FORMATS[kind], series):
                raise ValueError(f"{field} does not fit the series format of a {kind}")
            if series in taken:
                raise ValueError(f"{field} is already the series of another kind")
            taken.add(series)
        return self

    @field_validator("forwarder_emails", mode="before")
    @classmethod
    def _addresses(cls, value: object) -> str:
        parts = value.replace(";", ",").split(",") if isinstance(value, str) else value
        if not isinstance(parts, list) or not all(isinstance(part, str) for part in parts):
            raise ValueError("forwarder_emails is a list of mail addresses")
        found = dict.fromkeys(part.strip().lower() for part in parts if part.strip())
        if not all(is_mail_address(address) for address in found):
            raise ValueError("forwarder_emails holds something that is not a mail address")
        return ", ".join(found)

    @property
    def design(self) -> Design:
        """How the packing list is drawn (R-E49)."""
        return Design(
            font=self.packing_font,
            text_size=self.packing_text_size,
            logo_size=self.packing_logo_size,
            logo_side=self.packing_logo_side,
            signature_size=self.packing_signature_size,
            signature_place=self.packing_signature_place,
            accent=self.packing_accent,
            link=self.packing_link,
            margin=self.packing_margin,
        )

    @property
    def forwarders(self) -> frozenset[str]:
        """The forwarder's addresses, lower-cased (R-E31)."""
        return frozenset(self.forwarder_emails.split(", ")) - {""}


def exports_section(erp: ErpConfig) -> dict[str, Any]:  # the host file's YAML
    """What the model checks: ``modules.exports`` with the catalog's anexos.

    Raises:
        ValueError: the section holds the anexos, which belong to the catalog.
    """
    section = erp.modules.get("exports", {})
    if "company_anexos" in section:
        raise ValueError("company_anexos belongs in modules.catalog, not modules.exports")
    return {**section, "company_anexos": catalog_api.host_anexos(erp)}
