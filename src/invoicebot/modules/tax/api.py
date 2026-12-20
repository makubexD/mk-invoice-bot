"""What the inbox may ask of the tax module: the closed months and saving a mail's files (R-TX10, E-D776)."""

from __future__ import annotations

from collections.abc import Collection, Sequence
from dataclasses import dataclass
from datetime import date
from typing import Any

from psycopg import AsyncConnection

from invoicebot.kernel.files import MediaFile, kind_of
from invoicebot.kernel.live_settings import LiveSection
from invoicebot.kernel.storage import Folders
from invoicebot.kernel.wiring import SeamSlot
from invoicebot.modules.bank import api as bank_api
from invoicebot.modules.tax import files as tax_files
from invoicebot.modules.tax import records, state, texts_es
from invoicebot.modules.tax.settings import TaxSettings

#: The two kinds a mail may be filed as; a refund is never offered from the mailbox (E-D777).
GUIDE = "guide"
PROOF = "proof"
KINDS = frozenset({GUIDE, PROOF})
#: The tax texts the inbox shows: the month prompt and the two kind labels (R-TX10).
MONTHS_TEXT = "IM-027"
GUIDE_TEXT = texts_es.GUIDE
PROOF_TEXT = texts_es.PROOF


@dataclass(frozen=True)
class Seams:
    """What the inbox needs of the tax module: its live settings and its Drive folders (R-TX11)."""

    live: LiveSection[TaxSettings]
    folders: Folders

    @property
    def settings(self) -> TaxSettings:
        """The tax settings as they are now (R-TX11)."""
        return self.live.current


@dataclass(frozen=True)
class MonthButton:
    """One closed tax month the inbox may file a mail into (R-TX3, R-TX10)."""

    year: int
    month: int
    name: str

    @property
    def key(self) -> str:
        """The ``YYYYMM`` argument that names the month in a button."""
        return f"{self.year:04d}{self.month:02d}"

    @property
    def title(self) -> str:
        """The month's capitalised Spanish name, as a button shows it."""
        return self.name.capitalize()


@dataclass(frozen=True)
class Target:
    """Where a mail's files go: a closed tax month and whether they are its guide or proof (R-TX10)."""

    year: int
    month: int
    kind: str


def seams_from(slot: SeamSlot) -> Seams:
    """Return the tax seams the inbox was given.

    Raises:
        RuntimeError: ``tax`` is not built; ask ``ctx.module_on`` first.
    """
    if not isinstance(slot.held, Seams):
        raise RuntimeError("tax is not built")
    return slot.held


def months_buttons(seams: Seams, today: date) -> tuple[MonthButton, ...]:
    """Return the closed tax months to pick from, newest first (R-TX3, R-TX10)."""
    return tuple(
        MonthButton(year, month, bank_api.month_name(month))
        for year, month in state.closed_months(today, seams.settings.first)
    )


async def upload_mail_files(
    seams: Seams,
    target: Target,
    attachments: Sequence[MediaFile],
    recorded: Collection[str],
) -> list[tax_files.Uploaded]:
    """Put each PDF, JPG or PNG of a mail in Drive and return them (R-TX10, R-TX6).

    Files of any other type are left out. No transaction is open while Drive runs.
    ``recorded`` are the Drive ids already stored (``recorded_ids``), which are never reused.

    Raises:
        ValueError: ``target.kind`` is not guide or proof.
        StorageUnavailable: Drive failed; none should be recorded.
    """
    if target.kind not in KINDS:
        raise ValueError(f"a mail is not filed as {target.kind!r}")
    folder_id = seams.settings.folder_id
    uploaded: list[tax_files.Uploaded] = []
    for attachment in attachments:
        if kind_of(attachment.data) is None:
            continue
        where = (seams.folders, folder_id, target.year, target.month, target.kind, attachment.data)
        used = {*recorded, *(done.drive_id for done in uploaded)}
        one = await tax_files.find_same(*where, used) or await tax_files.upload(*where)
        uploaded.append(one)
    return uploaded


async def recorded_ids(conn: AsyncConnection[Any]) -> set[str]:
    """Return the Drive ids of the tax files already stored (R-TX6)."""
    return await records.recorded_drive_ids(conn)


async def record_mail_files(
    conn: AsyncConnection[Any],
    uploaded: Sequence[tax_files.Uploaded],
    target: Target,
    person: str,
) -> list[str]:
    """Record the uploaded mail files in ``conn`` and return their names (R-TX10, R-TX6)."""
    for one in uploaded:
        await tax_files.record(conn, one, person, year=target.year, month=target.month)
    return [one.name for one in uploaded]
