"""The port through which the admin turns a module on or off (R-A32).

A choice is stored by the caller and applies at the next start (E-D520). Only the app knows how
the modules are built and how the process restarts, so it implements this.
"""

from collections.abc import Callable, Mapping, Sequence
from contextlib import AbstractAsyncContextManager
from dataclasses import dataclass
from enum import Enum
from typing import Any, Protocol

from psycopg import AsyncConnection

from invoicebot.channels.base import Button
from invoicebot.kernel.capture_docs import CaptureFlow
from invoicebot.kernel.config import ErpConfig
from invoicebot.kernel.registry import ModuleProblem
from invoicebot.kernel.setting_store import StoredSetting
from invoicebot.kernel.storage import FileFacts

#: Opens a transaction.
type Tx = Callable[[], AbstractAsyncContextManager[AsyncConnection[Any]]]


@dataclass(frozen=True, slots=True)
class SunatFacts:
    """What the server says about SUNAT (R-A37)."""

    #: ``config.yaml`` names the real port.
    real: bool
    #: That port also has the Perunio key, so it downloads documents, which is paid.
    paid: bool
    #: The bot can start on the file alone, without the owner's switch.
    starts: bool
    #: ``sunat.perunio_low_credits``: at this many credits or fewer the admin is told (R-S13).
    low_credits: int


#: The admin's button that asks for a new link to one account; the account name follows.
CONNECT_PREFIX = "ad_g_connect_"
#: The label of that button.
CONNECT_LABEL = "AD-808"


def connect_button(account: str, label: str) -> Button:
    """The "Conectar" button of ``account``, with ``label`` already filled in."""
    return Button(id=f"{CONNECT_PREFIX}{account}", title=label)


class GoogleState(Enum):
    """Whether an account's stored Google grant works and covers what the bot needs (R-K44)."""

    OK = "ok"
    MISSING = "missing"
    #: Never signed in, or Google refused the token.
    SIGNED_OUT = "signed_out"
    #: Google could not be asked just now.
    UNKNOWN = "unknown"


@dataclass(frozen=True, slots=True)
class GoogleAccount:
    """One account of ``google.accounts`` and how its sign-in stands."""

    name: str
    mailbox: str
    state: GoogleState
    #: The scopes the stored grant lacks, as Google names them; empty unless ``state`` is MISSING.
    missing: tuple[str, ...] = ()


def cannot_start(name: str, off_after: Mapping[str, ModuleProblem]) -> ModuleProblem | None:
    """Why ``name`` would not start once the choices are stored, None when it would (R-A32)."""
    return off_after.get(name)


def would_stop(
    name: str,
    off_before: Mapping[str, ModuleProblem],
    off_after: Mapping[str, ModuleProblem],
    running: Mapping[str, object],
) -> list[str]:
    """The running modules other than ``name`` that the stored choices would stop.

    ``running`` maps each module to its state (``"on"`` for a running one); a module is stopped when it
    is running and the choices newly keep it from starting.
    """
    return [
        other
        for other in off_after
        if other not in off_before and other != name and running.get(other) == "on"
    ]


class ModuleControl(Protocol):
    """What the admin screens ask of the running app about its modules and their files.

    The file methods raise ``StorageUnavailable``, and ``SignInNeeded`` for an account without
    a token. They only read.
    """

    def in_use(self, stored: Sequence[StoredSetting]) -> ErpConfig | None:
        """The ERP config with ``stored`` on top, None when the file cannot be used."""
        ...

    def accounts(self) -> Sequence[str]:
        """The Google accounts a setting may name."""
        ...

    async def google_states(self, stored: Sequence[StoredSetting]) -> Sequence[GoogleAccount] | None:
        """How each account stands, asking Google; None when the chat sign-in is off (R-K44)."""
        ...

    async def google_link(
        self, conn: AsyncConnection[Any], account: str, channel: str, recipient: str
    ) -> tuple[str, str] | None:
        """Ask for a sign-in of ``account`` and return its mailbox and one-use consent address.

        The request is stored on ``conn`` for the person ``recipient``. None when the chat
        sign-in is off or ``account`` is not configured (R-K42).
        """
        ...

    def sunat_facts(self) -> SunatFacts:
        """What ``config.yaml`` and the secrets say about SUNAT, never a value."""
        ...

    async def perunio_credits(self, conn: AsyncConnection[Any]) -> int | None:
        """The Perunio credits the last download left, None when none was recorded (R-S7)."""
        ...

    async def perunio_unconfirmed(self, conn: AsyncConnection[Any]) -> bool:
        """Whether the latest Perunio try ended unconfirmed after the credits were last read (R-S5, R-S7)."""
        ...

    def capture_flows(self) -> Sequence[CaptureFlow]:
        """The flows whose downloads the owner may choose in Ajustes, Captura (Q48)."""
        ...

    def password_names(self) -> Sequence[str]:
        """The names of the statement passwords the server holds, never a value."""
        ...

    async def look(self, account: str, file_id: str) -> FileFacts | None:
        """What ``account`` may do with the file, None when it is in the bin."""
        ...

    async def tabs(self, account: str, spreadsheet_id: str) -> Sequence[str]:
        """The tabs of a spreadsheet."""
        ...

    async def copy_tab_refusal(self, account: str, tx: Tx, spreadsheet_id: str, tab: str) -> str | None:
        """The text id that refuses ``tab`` as the accountants' copy, or None."""
        ...

    def would_be_off(self, stored: Sequence[StoredSetting]) -> Mapping[str, ModuleProblem]:
        """Why each module that ``stored`` enables would not start.

        Builds them as startup does but reaches nothing outside, so what only the server knows
        (a password, a sign-in) is not seen here.
        """
        ...

    def restart(self) -> None:
        """Restart the bot so the stored choices apply; call only after they are committed."""
        ...
