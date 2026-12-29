"""The ERP module config file, ``config/erp.yaml`` (R-K17)."""

from __future__ import annotations

from datetime import time
from pathlib import Path
from typing import Annotated, Any

import yaml
from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    PrivateAttr,
    StringConstraints,
    ValidationError,
    field_validator,
    model_validator,
)

from invoicebot.config.models import GOOGLE_DRIVE_ROOT_ID, GOOGLE_ID_PATTERN
from invoicebot.kernel.mail_address import is_mail_address

ERP_CONFIG_FILE = "erp.yaml"
#: The modules whose Drive account is the expenses one (E-D120, E-D269).
DRIVE_ACCOUNT_USERS = ("bank", "sales", "purchases", "exports")
#: The keys a bad value of costs only itself, with the sections of ``modules`` (R-K17).
_DROPPABLE = ("telegram_bot_username", "whatsapp_bot_number", "mail", "operations_folder_id", "notices")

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
    #: Off unless set: with it off, every ERP send stops at a Gmail draft (question 38). The
    #: invoice mail has its own switch, ``mail.send_enabled`` of the main config.
    send_enabled: bool = False
    #: With the switch on, the only addresses a mail may go to; empty means no limit.
    send_only_to: tuple[str, ...] = ()

    @field_validator("send_only_to")
    @classmethod
    def _addresses(cls, value: tuple[str, ...]) -> tuple[str, ...]:
        bad = [address for address in value if not is_mail_address(address)]
        if bad:
            raise ValueError(f"send_only_to has {len(bad)} entry(ies) that are not a plain address")
        return tuple(address.lower() for address in value)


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
    #: How long a held file waits for an answer before capture takes it (R-G54).
    held_file_minutes: int = Field(default=15, ge=1, le=1440)
    #: How long after holding a file the module is asked what it is.
    held_file_check_minutes: int = Field(default=5, ge=2, le=60)
    #: The idle gap of R-K47: a conversation gets a warning after this many minutes of silence, a second one
    #: after twice that, and closes after three times.
    idle_minutes: int = Field(default=2, ge=1, le=120)
    #: The time "Necesito más tiempo" holds the clock for, before the two warnings start again (R-K47).
    idle_more_minutes: int = Field(default=2, ge=1, le=120)
    telegram_bot_username: str | None = Field(default=None, pattern=r"^[A-Za-z0-9_]{5,32}$")
    whatsapp_bot_number: str | None = Field(default=None, pattern=r"^[1-9][0-9]{7,14}$")
    join_requests: JoinLimits = Field(default_factory=JoinLimits)
    modules: dict[str, dict[str, Any]] = Field(default_factory=dict)
    mail: MailConfig | None = None
    #: The Drive folder that holds one folder per quotation and purchase (R-Q2, R-Q22).
    operations_folder_id: FolderId | None = None
    notices: NoticesConfig = Field(default_factory=NoticesConfig)
    _rejected: tuple[str, ...] = PrivateAttr(default=())

    @model_validator(mode="after")
    def _close_fits_the_focus(self) -> ErpConfig:
        """The close (3 gaps) must come before the focus timeout, or the warnings never all fire (R-K47)."""
        if 3 * self.idle_minutes + self.idle_more_minutes > self.focus_timeout_minutes:
            raise ValueError("3 * idle_minutes + idle_more_minutes must not exceed focus_timeout_minutes")
        return self

    @property
    def rejected(self) -> tuple[str, ...]:
        """The keys of the file that were left out for a bad value: ``mail``, ``modules.bank``."""
        return self._rejected

    @property
    def drive_account(self) -> str | None:
        """The ERP's Drive account, ``modules.expenses.account``; None when it is not set."""
        account = self.modules.get("expenses", {}).get("account")
        return account if isinstance(account, str) and account else None


def read_erp_config(path: Path) -> ErpConfig:
    """Read and validate one ERP config file with ``yaml.safe_load``.

    Raises:
        pydantic.ValidationError: the file does not match ``ErpConfig``.
    """
    return ErpConfig.model_validate(_document(path))


def load_erp_config(config_dir: Path) -> ErpConfig:
    """Load ``erp.yaml`` from the config directory; a missing file gives the defaults."""
    path = config_dir / ERP_CONFIG_FILE
    if not path.exists():
        return ErpConfig()
    return read_erp_config(path)


def load_usable_erp_config(config_dir: Path) -> ErpConfig:
    """As :func:`load_erp_config`, leaving out only the key a bad value is in (R-K17).

    ``rejected`` then names what was left out.

    Raises:
        pydantic.ValidationError: the file is wrong in a way no one key answers.
    """
    path = config_dir / ERP_CONFIG_FILE
    if not path.exists():
        return ErpConfig()
    return usable_erp_config(path)


def usable_erp_config(path: Path) -> ErpConfig:
    """:func:`load_usable_erp_config` for the file at ``path``."""
    document = _document(path)
    try:
        return ErpConfig.model_validate(document)
    except ValidationError as err:
        bad = _droppable(err)
        if bad is None:
            raise
    for key in bad:
        top, _, name = key.partition(".")
        if name:
            document[top] = {k: v for k, v in document[top].items() if k != name}
        else:
            del document[top]
    erp = ErpConfig.model_validate(document)
    erp._rejected = bad  # noqa: SLF001 -- the model's own attribute, set by its one reader
    return erp


def _document(path: Path) -> Any:  # the file's YAML
    document = yaml.safe_load(path.read_text(encoding="utf-8"))
    return {} if document is None else document


def _droppable(err: ValidationError) -> tuple[str, ...] | None:
    """The keys that, left out, answer every error of ``err``; None when one of them cannot be."""
    keys: dict[str, None] = {}
    for error in err.errors():
        loc = error["loc"]
        if loc and loc[0] in _DROPPABLE:
            keys[str(loc[0])] = None
        elif len(loc) > 1 and loc[0] == "modules" and isinstance(loc[1], str):
            keys[f"modules.{loc[1]}"] = None
        else:
            return None
    return tuple(keys)
