"""The catalog's section of ``erp.yaml``: matcher thresholds, dictionary and recheck time."""

from __future__ import annotations

from datetime import time
from pathlib import Path
from typing import Self

from pydantic import BaseModel, ConfigDict, model_validator

from invoicebot.kernel.config import ErpConfig


class CatalogSettings(BaseModel):
    """Catalog settings (E-D025); ``dictionary`` is the normaliser's word file, if any.

    ``word_threshold`` (E-D058) is the character ratio from which two words count as the same word.
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    alias_threshold: float = 0.9
    doubt_threshold: float = 0.7
    word_threshold: float = 0.9
    dictionary: Path | None = None
    recheck_at: time = time(7, 0)

    @model_validator(mode="after")
    def _thresholds_are_ordered(self) -> Self:
        if not 0 < self.doubt_threshold < self.alias_threshold <= 1:
            raise ValueError("thresholds must satisfy 0 < doubt_threshold < alias_threshold <= 1")
        if not 0 < self.word_threshold <= 1:
            raise ValueError("word_threshold must satisfy 0 < word_threshold <= 1")
        return self

    @classmethod
    def from_erp(cls, erp: ErpConfig) -> Self:
        """Validate ``modules.catalog``; a missing section gives the defaults.

        Raises:
            pydantic.ValidationError: the section has an unknown key or a bad value.
        """
        return cls.model_validate(erp.modules.get("catalog", {}))
