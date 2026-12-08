"""The ERP module config file, ``config/erp.yaml`` (R-K17)."""

from __future__ import annotations

from pathlib import Path
from typing import Annotated, Any

import yaml
from pydantic import BaseModel, ConfigDict, Field, StringConstraints

from invoicebot.config.models import GOOGLE_DRIVE_ROOT_ID, GOOGLE_ID_PATTERN

ERP_CONFIG_FILE = "erp.yaml"

#: A spreadsheet id, as the Google adapters accept it: a pasted link or a placeholder is not one.
GoogleId = Annotated[str, StringConstraints(pattern=GOOGLE_ID_PATTERN.pattern)]
#: A Drive folder id; ``root`` is the top of My Drive.
FolderId = Annotated[str, StringConstraints(pattern=f"^{GOOGLE_DRIVE_ROOT_ID}$|{GOOGLE_ID_PATTERN.pattern}")]


class JoinLimits(BaseModel):
    """How many requests to join may wait or arrive, and for how long one waits (R-K32)."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    max_pending: int = Field(default=10, ge=0, le=50)
    max_per_day: int = Field(default=20, ge=0, le=200)
    expire_days: int = Field(default=7, ge=1, le=30)


class ErpConfig(BaseModel):
    """Enabled modules, the focus timeout, the bot's Telegram username and per-module sections.

    ``telegram_bot_username`` builds invite links (E-D012); without it the admin cannot invite
    by Telegram. ``whatsapp_bot_number`` (digits with country code) turns WhatsApp codes into
    ``wa.me`` links (R-K27).
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    enabled: tuple[str, ...] = ()
    focus_timeout_minutes: int = Field(default=120, ge=1, le=1440)
    telegram_bot_username: str | None = Field(default=None, pattern=r"^[A-Za-z0-9_]{5,32}$")
    whatsapp_bot_number: str | None = Field(default=None, pattern=r"^[1-9][0-9]{7,14}$")
    join_requests: JoinLimits = Field(default_factory=JoinLimits)
    modules: dict[str, dict[str, Any]] = Field(default_factory=dict)


def read_erp_config(path: Path) -> ErpConfig:
    """Read and validate one ERP config file with ``yaml.safe_load``.

    Raises:
        pydantic.ValidationError: the file does not match ``ErpConfig``.
    """
    document = yaml.safe_load(path.read_text(encoding="utf-8"))
    return ErpConfig.model_validate({} if document is None else document)


def load_erp_config(config_dir: Path) -> ErpConfig:
    """Load ``erp.yaml`` from the config directory; a missing file gives the defaults."""
    path = config_dir / ERP_CONFIG_FILE
    if not path.exists():
        return ErpConfig()
    return read_erp_config(path)
