"""The files a mail brought, saved in ``5_Correos`` after the watch's commit (R-E34, R-E35).

Names and bytes are a stranger's: the saved name is ours and the content decides what is kept. A mail
whose files could not be saved stays waiting and is tried again, a few times (E-D482).
"""

from __future__ import annotations

import logging
from collections.abc import Mapping
from typing import Any, Final

from psycopg import AsyncConnection

from invoicebot.channels.base import Button
from invoicebot.kernel.drive_links import file_url
from invoicebot.kernel.files import MediaFile, MediaRefused, MediaUnavailable, kind_of
from invoicebot.kernel.log_where import error_where
from invoicebot.kernel.mail import CompanyMail, ReadMail
from invoicebot.kernel.registry import TaskContext, TaskDegraded
from invoicebot.kernel.sale_folder import MAX_BYTES
from invoicebot.kernel.shown import address, file_name
from invoicebot.kernel.storage import SignInNeeded, StorageRefused, StorageUnavailable
from invoicebot.modules.catalog import api as catalog_api
from invoicebot.modules.exports import drive, ids, mail_in, mail_text, records, rights
from invoicebot.modules.exports.audit import By
from invoicebot.modules.exports.screens import Seams, button
from invoicebot.modules.exports.screens_files import KINDS
from invoicebot.modules.sales import api as sales_api

logger = logging.getLogger(__name__)

#: The most files of one mail that are kept.
_MAX_FILES: Final = 5
#: The tries of a mail that cannot be reached, spread over about three quarters of an hour.
_MAX_ATTEMPTS: Final = 10
_NAME_SHOWN: Final = 60
_WORD: Final = "correo"
MIMES: Final[Mapping[str, str]] = {"pdf": "application/pdf", "jpg": "image/jpeg", "png": "image/png"}
#: The kinds a file is offered as, by its words.
OFFERED: Final = ("booking", "ticket", "bl_draft", "bl_final", "dam")


async def run(task: TaskContext, seams: Seams) -> None:
    """Read every waiting mail; one that fails is tried again until it is given up.

    Raises:
        TaskDegraded: the mailbox needs signing in, which only the owner can do, or it could not be reached.
    """
    if (mailbox := seams.mail) is None:
        return
    async with task.transaction() as conn:
        waiting = await records.waiting_mail(conn)
    unreachable = broken = 0
    for row in waiting:
        try:
            await _read_mail(task, seams, mailbox, row)
        except SignInNeeded:
            logger.warning("exports mail: not read until the account is signed in again")
            raise TaskDegraded("the mailbox needs signing in") from None
        except (StorageUnavailable, StorageRefused) as err:
            logger.warning(
                "exports mail %s: not read: %s at %s", row.message_id, type(err).__name__, error_where(err)
            )
            unreachable += isinstance(err, StorageUnavailable) and not isinstance(err, StorageRefused)
            await _failed(task, row, refused=isinstance(err, StorageRefused))
        except Exception as err:  # one odd mail must not starve the ones after it (EM-088)
            logger.warning(
                "exports mail %s: failed unexpectedly: %s at %s",
                row.message_id,
                type(err).__name__,
                error_where(err),
            )
            broken += 1
            await _failed(task, row, refused=False)
    if unreachable:
        raise TaskDegraded("the mailbox could not be reached; the mails wait")
    if broken:
        raise TaskDegraded("a mail failed unexpectedly; it is tried again, then given up")


async def _failed(task: TaskContext, row: records.MailRow, *, refused: bool) -> None:
    """Count the failure; a refusal, or one too many, is not tried again and is told (EM-088).

    A mail of an operation that is no longer open is dropped without a word, as a read one is.
    """
    async with task.transaction() as conn:
        tried = await records.count_attempt(conn, row.message_id)
        operation = await records.get_operation(conn, row.operation_id or 0)
    if operation is None or operation.state != "open":
        async with task.transaction() as conn:
            await records.set_mail_kind(conn, row.message_id, "linked")
    elif refused or tried >= _MAX_ATTEMPTS:
        await _give_up(task, operation, row.message_id, "EM-088")


async def _read_mail(task: TaskContext, seams: Seams, mailbox: CompanyMail, row: records.MailRow) -> None:
    mail = await mailbox.read(row.message_id)
    async with task.transaction() as conn:
        operation = await records.get_operation(conn, row.operation_id or 0)
    if mail is None or operation is None or operation.state != "open":
        async with task.transaction() as conn:
            await records.set_mail_kind(conn, row.message_id, "linked")
        return
    theirs = row.kind == "receipt"
    forwarder = mail.sender in seams.settings.current.forwarders
    if row.kind == "unread" and forwarder:
        async with task.transaction() as conn:
            await mail_in.offer(task, conn, operation, mail, seams.settings.current.unverified_offers_per_day)
            await records.set_mail_kind(conn, row.message_id, "files")
    if mail.oversized and (theirs or forwarder):
        await _give_up(task, operation, row.message_id, "EM-087", sender=mail.sender)
        return
    found = await mailbox.attachments(row.message_id) if theirs or forwarder else ()
    # The index in the mail stays in the dedup key, so a retry saves nothing twice.
    usable = [(part, file) for part, file in enumerate(found) if _extension(file)]
    for part, file in usable[:_MAX_FILES]:
        await _keep(task, seams, operation, (f"{row.message_id}:{part}", mail), file, theirs)
    async with task.transaction() as conn:
        await records.set_mail_kind(conn, row.message_id, "linked")
        if len(usable) > _MAX_FILES:
            await _tell(task, conn, operation, "EM-100", sender=mail.sender, count=_MAX_FILES)


async def _give_up(
    task: TaskContext, operation: records.Operation, message_id: str, text_id: str, sender: str = ""
) -> None:
    """Tell that the mail has to be opened in Gmail, and read it no more, in one transaction."""
    async with task.transaction() as conn:
        await records.set_mail_kind(conn, message_id, "linked")
        await _tell(task, conn, operation, text_id, sender)


async def _tell(
    task: TaskContext,
    conn: AsyncConnection[Any],
    operation: records.Operation,
    text_id: str,
    sender: str,
    count: int = 0,
) -> None:
    for person in sorted(await task.holders(conn, ids.AREA)):
        await task.notify(conn, person, text_id, record=operation.number, sender=address(sender), count=count)


def _extension(file: MediaFile) -> str | None:
    """The extension a mail's file is saved with, or None for one too big or of another type."""
    return None if len(file.data) > MAX_BYTES else kind_of(file.data)


async def _keep(
    task: TaskContext,
    seams: Seams,
    operation: records.Operation,
    source: tuple[str, ReadMail],
    file: MediaFile,
    theirs: bool,
) -> None:
    """Save one file and tell of it, once; one too big or of another type is not saved."""
    message_part, mail = source
    if (ext := _extension(file)) is None:
        return
    async with task.transaction() as conn:
        if any(f.source_message_id == message_part for f in await records.files_of(conn, operation.id)):
            return
        sale = await sales_api.sale(conn, operation.quote_id)
        customer = await catalog_api.get_customer(conn, frozenset({"admin"}), operation.customer_id)
    if sale is None:
        # No foreign key ties an operation to its quotation, so this means a deleted quote; the mail is still
        # marked linked by the caller, since a retry could not find the sale either.
        logger.warning("mail file of operation %d not saved: its quotation is gone", operation.id)
        return
    short = "" if customer is None else customer.short_name
    filing = drive.Filing(sale, short, drive.MAIL_KIND, _WORD, ext, MIMES[ext])
    file_id, name = await drive.save(seams.folders, seams.operations_folder_id, filing, file.data)
    words = None if theirs else await _words(seams, MediaFile(file.data, MIMES[ext], name))
    new = records.NewFile(drive.MAIL_KIND, file_id, name, source_message_id=message_part)
    async with task.transaction() as conn:
        added = await records.add_file(conn, By(task.owner, task.now()), operation, new)
        if not mail.verified:
            for person in sorted(await task.holders(conn, ids.AREA)):
                await task.notify(conn, person, "EM-081")
        if theirs:
            await _ask_payment(task, conn, operation, mail, file_url(file_id))
        else:
            kind = None if words is None else mail_text.document_kind(words)
            await _announce(task, conn, operation, added, file_name(file.name, _NAME_SHOWN), kind)


async def _words(seams: Seams, media: MediaFile) -> str | None:
    """What the file says, or None when it cannot be read: it is saved all the same."""
    if seams.reader is None:
        return None
    try:
        async with seams.slots.hold():
            return (await seams.reader.read(media)).text
    except (MediaUnavailable, MediaRefused):
        return None


async def _announce(
    task: TaskContext,
    conn: AsyncConnection[Any],
    operation: records.Operation,
    added: records.File,
    shown: str,
    kind: str | None,
) -> None:
    """EM-082 with "Usar" for a recognised document, else EM-075."""
    for person in sorted(await task.holders(conn, ids.AREA)):
        if kind is None:
            await task.notify(conn, person, "EM-075", record=operation.number, file=shown)
            continue
        buttons = (
            button("muse", task.texts["EM-181"], f"{operation.id}_{added.id}_{kind}"),
            button("open", task.texts["EM-154"], operation.id),
        )
        word = task.texts[KINDS[kind]]
        await task.notify(
            conn, person, "EM-082", record=operation.number, buttons=buttons, file=shown, kind=word
        )


async def _ask_payment(
    task: TaskContext,
    conn: AsyncConnection[Any],
    operation: records.Operation,
    mail: ReadMail,
    link: str,
) -> None:
    """EM-076; "Registrar pago" only for who may change the quotation, and only for a verified sender.

    An unverified sender's mail may be forged: it offers "Es del cliente" to the admin instead, whose tap
    gives the payment button (R-E35, question 39).
    """
    sellers = frozenset(await task.holders(conn, "ventas"))
    admins = frozenset(await task.holders(conn, "admin"))
    for person in sorted(await task.holders(conn, ids.AREA)):
        areas = frozenset(a for a, held in (("ventas", sellers), ("admin", admins)) if person in held)
        buttons: tuple[Button, ...] = (button("open", task.texts["EM-153"], operation.id),)
        if not mail.verified:
            if rights.allowed(areas, "accept"):
                buttons = (button("mpay", task.texts["EM-610"], operation.id), *buttons)
        elif await sales_api.may_change(conn, person, areas, task.now(), operation.quote_id):
            pay = sales_api.payment_button(operation.quote_id, task.texts["EM-152"])
            buttons = (pay, *buttons)
        await task.notify(
            conn,
            person,
            "EM-076",
            record=operation.number,
            buttons=buttons,
            sender=address(mail.sender),
            link=link,
        )
