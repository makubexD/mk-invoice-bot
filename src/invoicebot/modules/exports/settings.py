"""What ``modules.exports`` and /admin say about export operations (mvp3 spec §3)."""

from __future__ import annotations

from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

from invoicebot.kernel.config import ErpConfig
from invoicebot.kernel.mail_address import is_mail_address
from invoicebot.modules.catalog import api as catalog_api

_TimeOfDay = Annotated[str, Field(pattern=r"^([01]\d|2[0-3]):[0-5]\d$")]
_Word = Annotated[str, Field(min_length=1, max_length=60)]
#: The longest list of forwarder addresses, as typed in /admin.
FORWARDERS_MAX_CHARS = 300


#: Who besides the admin sees the amount collected: nobody, or whoever holds ``embarques``.
CollectedVisibleTo = Literal["admin", "embarques"]


class ExportsSettings(BaseModel):
    """The /admin settings of §3, and the company's anexos the catalog holds (R-E6)."""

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
    collected_visible_to: CollectedVisibleTo = "admin"
    #: The forwarder's addresses, comma separated: one text in /admin, a list or text in the host file.
    forwarder_emails: str = Field("", max_length=FORWARDERS_MAX_CHARS)
    company_anexos: tuple[catalog_api.CompanyAnexo, ...] = ()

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
