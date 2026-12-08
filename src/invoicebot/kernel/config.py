"""The ERP module config file, ``config/erp.yaml`` (R-K17)."""

from __future__ import annotations

from datetime import time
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


#: The latest time of day a setting takes: tasks are looked for every few minutes and a day ends at
#: midnight, so a later one could be missed (R-A25). ``AD-082`` says it too.
LATEST_TIME = time(23, 50)
#: A time of day a module's task runs from.
TimeOfDay = Annotated[time, Field(le=LATEST_TIME)]


class JoinLimits(BaseModel):
    """How many requests to join may wait or arrive, and for how long one waits (R-K32)."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    max_pending: int = Field(default=10, ge=0, le=50)
    max_per_day: int = Field(default=20, ge=0, le=200)
    expire_days: int = Field(default=7, ge=1, le=30)


class MailConfig(BaseModel):
    """The company mailbox (R-Q2): the Google account the bot holds a token for, and how often it looks.

    ``account`` is pinned in ``google.accounts`` (P4, E-D091).
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    account: str = Field(min_length=1)
    poll_minutes: int = Field(default=5, ge=1)


class NoticeTemplate(BaseModel):
    """The WhatsApp template Meta registered for "you have notices" (R-Q8, P7)."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    name: str = Field(pattern=r"^[a-z0-9_]{1,512}$")
    language: str = Field(pattern=r"^[a-z]{2}(_[A-Z]{2})?$")


class NoticesConfig(BaseModel):
    """Host settings of the notices; their routes and hour are /admin settings (R-Q2)."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    whatsapp_template: NoticeTemplate | None = None


class ErpConfig(BaseModel):
    """Enabled modules, the focus timeout, the bot's Telegram username and per-module sections.

    ``telegram_bot_username`` builds invite links (E-D012); without it the admin cannot invite
    by Telegram. ``whatsapp_bot_number`` (digits with country code) turns WhatsApp codes into
    ``wa.me`` links (R-K27). Without ``mail`` the bot asks no mail scope and watches no mailbox.
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    enabled: tuple[str, ...] = ()
    focus_timeout_minutes: int = Field(default=120, ge=1, le=1440)
    telegram_bot_username: str | None = Field(default=None, pattern=r"^[A-Za-z0-9_]{5,32}$")
    whatsapp_bot_number: str | None = Field(default=None, pattern=r"^[1-9][0-9]{7,14}$")
    join_requests: JoinLimits = Field(default_factory=JoinLimits)
    modules: dict[str, dict[str, Any]] = Field(default_factory=dict)
    mail: MailConfig | None = None
    #: The Drive folder that holds one folder per quotation and purchase (R-Q2, R-Q22).
    operations_folder_id: FolderId | None = None
    notices: NoticesConfig = Field(default_factory=NoticesConfig)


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
