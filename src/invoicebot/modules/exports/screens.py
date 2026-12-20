"""What the exports screens share: their seams, and how a button finds its screen."""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass
from hashlib import sha256
from typing import Any

from invoicebot.channels.base import Button
from invoicebot.kernel import screens as kernel_screens
from invoicebot.kernel.access import Roles
from invoicebot.kernel.files import FileReader, FileText, Media, SlowSlots
from invoicebot.kernel.live_settings import LiveSection
from invoicebot.kernel.mail import CompanyMail
from invoicebot.kernel.registry import ModuleContext
from invoicebot.kernel.storage import Folders, SheetValues
from invoicebot.kernel.wiring import MailSenderSlot
from invoicebot.modules.exports import ids, records
from invoicebot.modules.exports.settings import ExportsSettings
from invoicebot.sunat.issue_port import Issuer


@dataclass(frozen=True, slots=True)
class Seams:
    """What the screens need from outside a message."""

    roles: Roles
    settings: LiveSection[ExportsSettings]
    folders: Folders
    sheets: SheetValues
    operations_folder_id: str
    media: Media
    slots: SlowSlots
    reader: FileReader | None
    mail: CompanyMail | None = None
    mail_sender: MailSenderSlot | None = None
    company_address: str = ""
    issuer: Issuer | None = None  # None until the host builds one (R-E40)

    def issuer_for(self, environment: str) -> Issuer | None:
        """The issuer when the switch issues in ``environment``; None when none of it is on (R-E45)."""
        if self.issuer is None or self.settings.current.issuing.environment != environment:
            return None
        return self.issuer


#: This module's buttons (``emb_<name>[_<arg>]``) and the typed answers its focus steps wait for.
TABLE: kernel_screens.ScreenTable[Seams] = kernel_screens.ScreenTable(ids.PREFIX)
Screen = kernel_screens.Screen[Seams]
screen, step, button = TABLE.screen, TABLE.step, TABLE.button


@dataclass(frozen=True, slots=True)
class Upload:
    """A document just filed and what was read from it; empty when nothing could be (R-E16)."""

    file: records.File
    read: FileText


#: What takes a filed document, by its kind, and answers in place of the file list.
type Filed = Callable[[ModuleContext, Seams, records.Operation, Upload], Awaitable[None]]
FILED: dict[str, Filed] = {}


#: What each issued kind sends, as its own screen gathers it for EM-024 and EM-047 (R-E42).
type Gather = Callable[[ModuleContext, Seams, records.Operation], Awaitable[Any]]
GATHER: dict[str, Gather] = {}


#: R-E46's guard, ``screens_issue.waits``, for a screen that module imports itself (``screens_card``):
#: answers EM-098 and says True while an attempt of one of the kinds is unresolved.
type Wait = Callable[[ModuleContext, records.Operation, tuple[str, ...]], Awaitable[bool]]
WAIT: dict[str, Wait] = {}


def back_button(texts: Mapping[str, str], operation_id: int) -> Button:
    """The "Volver" of a question or result about an operation: its card, with the question closed (R-K46)."""
    return button("back", texts["EM-117"], operation_id)


def mark(shown: str) -> str:
    """A short stamp of what a message showed, so its button answers only that."""
    return sha256(shown.encode()).hexdigest()[:8]
