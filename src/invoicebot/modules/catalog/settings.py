"""The catalog's section of ``erp.yaml``: matcher, dictionary, recheck, company anexos, first load."""

from __future__ import annotations

from datetime import time
from pathlib import Path
from typing import Annotated, Final, Literal, Self

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, model_validator

from invoicebot.kernel.config import ErpConfig, TimeOfDay

#: The picker shows 8 rows beside "Mantener" and "Sin anexo aún" in a list of 10 (R-C22).
MAX_COMPANY_ANEXOS: Final = 8
ANEXO_CODE_PATTERN: Final = r"^[0-9]{4}$"
ANEXO_ADDRESS_MAX: Final = 120
SOURCE_NAME_MAX: Final = 40
SOURCE_PATH_MAX: Final = 200
MAIL_LIMIT_MAX: Final = 5000
RUC_PATTERN: Final = r"^[0-9]{11}$"

type ListedRuc = Annotated[str, StringConstraints(pattern=RUC_PATTERN)]


class CompanyAnexo(BaseModel):
    """One of the company's own branches: its four-digit SUNAT anexo code and its address (R-C9)."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    code: Annotated[str, StringConstraints(pattern=ANEXO_CODE_PATTERN)]
    address: Annotated[
        str, StringConstraints(strip_whitespace=True, min_length=1, max_length=ANEXO_ADDRESS_MAX)
    ]


class LoadSource(BaseModel):
    """One place the first load reads under the Drive root (R-C23): UBL invoice XMLs or sheets.

    ``columns`` maps a ``LoadRow`` field to the header name of a sheet; ``currency`` is used when the
    sheet has no currency column. ``category`` overrides the load's category for this source (E-D062).
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    name: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=SOURCE_NAME_MAX)]
    path: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=SOURCE_PATH_MAX)]
    kind: Literal["invoice_xml", "sheet"]
    columns: dict[Literal["ruc", "supplier", "description", "unit", "amount", "currency", "date"], str] = {}
    includes_igv: bool = False
    currency: Literal["PEN", "USD", "EUR"] | None = None
    category: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1)] | None = None

    @model_validator(mode="after")
    def _columns_fit_the_kind(self) -> Self:
        if self.kind == "invoice_xml" and self.columns:
            raise ValueError("an invoice_xml source reads UBL and takes no columns")
        if self.kind == "sheet" and "description" not in self.columns:
            raise ValueError("a sheet source needs a description column")
        return self


class LoadSettings(BaseModel):
    """The first load's section, ``modules.catalog.load`` (R-C23, E-D062).

    ``account`` names the Google account holding the read scopes; ``category`` and ``category_group`` are
    where loaded suppliers and products go unless a source names its own category. A ``service_rucs`` supplier
    is saved but its lines are no products; nothing of an ``ignored_rucs`` one is saved (E-D076).
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    account: str | None = None
    sources: tuple[LoadSource, ...] = ()
    mail_query: str | None = None
    mail_limit: Annotated[int, Field(ge=1, le=MAIL_LIMIT_MAX)] = 500
    category: str = "Por clasificar"
    category_group: str = "Alimentos y bebidas"
    service_rucs: frozenset[ListedRuc] = frozenset()
    ignored_rucs: frozenset[ListedRuc] = frozenset()

    @model_validator(mode="after")
    def _a_ruc_is_in_one_list(self) -> Self:
        if self.service_rucs & self.ignored_rucs:
            raise ValueError("a RUC cannot be in both service_rucs and ignored_rucs")
        return self

    @model_validator(mode="after")
    def _source_names_are_unique(self) -> Self:
        names = [source.name for source in self.sources]
        if len(set(names)) != len(names):
            raise ValueError("load sources must not repeat a name")
        return self


class CatalogSettings(BaseModel):
    """Catalog settings (E-D025); ``dictionary`` is the normaliser's word file, if any.

    ``word_threshold`` (E-D058) is the character ratio from which two words count as the same word.
    ``company_anexos`` lists the company's own branches, entered once in the live config (R-C9); empty means a
    branch is saved without an anexo.
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    alias_threshold: float = 0.9
    doubt_threshold: float = 0.7
    word_threshold: float = 0.9
    dictionary: Path | None = None
    recheck_at: TimeOfDay = time(7, 0)
    company_anexos: tuple[CompanyAnexo, ...] = ()
    load: LoadSettings = LoadSettings()

    @model_validator(mode="after")
    def _thresholds_are_ordered(self) -> Self:
        if not 0 < self.doubt_threshold < self.alias_threshold <= 1:
            raise ValueError("thresholds must satisfy 0 < doubt_threshold < alias_threshold <= 1")
        if not 0 < self.word_threshold <= 1:
            raise ValueError("word_threshold must satisfy 0 < word_threshold <= 1")
        return self

    @model_validator(mode="after")
    def _company_anexos_are_usable(self) -> Self:
        if len(self.company_anexos) > MAX_COMPANY_ANEXOS:
            raise ValueError(f"company_anexos holds at most {MAX_COMPANY_ANEXOS} entries")
        codes = [anexo.code for anexo in self.company_anexos]
        if len(set(codes)) != len(codes):
            raise ValueError("company_anexos must not repeat a code")
        return self

    @classmethod
    def from_erp(cls, erp: ErpConfig) -> Self:
        """Validate ``modules.catalog``; a missing section gives the defaults.

        Raises:
            pydantic.ValidationError: the section has an unknown key or a bad value.
        """
        return cls.model_validate(erp.modules.get("catalog", {}))
