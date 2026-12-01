"""The catalog's section of ``erp.yaml``: matcher, dictionary, recheck time and company anexos."""

from __future__ import annotations

from datetime import time
from pathlib import Path
from typing import Annotated, Final, Self

from pydantic import BaseModel, ConfigDict, StringConstraints, model_validator

from invoicebot.kernel.config import ErpConfig

#: The picker shows 8 rows beside "Mantener" and "Sin anexo aún" in a list of 10 (R-C22).
MAX_COMPANY_ANEXOS: Final = 8
ANEXO_CODE_PATTERN: Final = r"^[0-9]{4}$"
ANEXO_ADDRESS_MAX: Final = 120


class CompanyAnexo(BaseModel):
    """One of the company's own branches: its four-digit SUNAT anexo code and its address (R-C9)."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    code: Annotated[str, StringConstraints(pattern=ANEXO_CODE_PATTERN)]
    address: Annotated[
        str, StringConstraints(strip_whitespace=True, min_length=1, max_length=ANEXO_ADDRESS_MAX)
    ]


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
    recheck_at: time = time(7, 0)
    company_anexos: tuple[CompanyAnexo, ...] = ()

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
