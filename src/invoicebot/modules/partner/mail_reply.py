"""The reply draft of a filed partner mail and the owner's notices (R-PD11).

The bot only writes a Gmail draft in the mail's thread: the owner writes the body and sends it from
Gmail. A row is marked done only after the draft exists, in one transaction with the notices that
carry its link and the files saved or left out.
"""

from __future__ import annotations

import logging
import uuid
from typing import Any, Final

from psycopg import AsyncConnection

from invoicebot.channels.base import Button
from invoicebot.kernel.access import Roles
from invoicebot.kernel.mail import MailDraft
from invoicebot.kernel.registry import TaskContext, TaskDegraded
from invoicebot.kernel.sale_folder import MAX_BYTES
from invoicebot.kernel.screens import ScreenTable
from invoicebot.kernel.shown import file_name
from invoicebot.kernel.storage import SignInNeeded, StorageRefused, StorageUnavailable
from invoicebot.modules.partner import ids, store, texts_es
from invoicebot.modules.partner.mail_files import Filed, FilesSeams, file_mail_attachments
from invoicebot.modules.sales import replies

logger = logging.getLogger(__name__)

Conn = AsyncConnection[Any]
#: How much of each untrusted file name a notice shows (R-PD11).
_SHOWN_NAME: Final = 60
#: Bytes in a megabyte, for the size limit PD-063 names in whole MB.
_MB: Final = 1024 * 1024


async def run_mail_job(task: TaskContext, seams: FilesSeams, roles: Roles, account: str) -> None:
    """File each waiting partner mail's attachments and draft its reply (R-PD11).

    Raises:
        TaskDegraded: the mailbox needed signing in or refused a draft, after the other rows were tried.
    """
    async with task.transaction() as conn:
        rows = await store.mail_to_do(conn)
    degraded = False
    for row in rows:
        try:
            await _reply_to(task, seams, roles, account, row)
        except (SignInNeeded, StorageRefused) as err:
            logger.warning("partner mail %s: skipped: %s", row.message_id, type(err).__name__)
            degraded = True
        except StorageUnavailable as err:
            logger.warning("partner mail %s: left for the next run: %s", row.message_id, type(err).__name__)
    if degraded:
        raise TaskDegraded("the partner mailbox needs signing in or refused the draft")


async def _reply_to(
    task: TaskContext, seams: FilesSeams, roles: Roles, account: str, row: store.Mail
) -> None:
    """File one mail's attachments, save its draft reply and tell the owner (R-PD11)."""
    filed = await file_mail_attachments(
        task, seams.folders, seams.company_mail, seams.operations_folder_id, row
    )
    if filed is None:
        return
    mail = await seams.company_mail.read(row.message_id)
    if mail is None:
        return
    saved = await seams.company_mail.save_draft(
        MailDraft(to=(mail.sender,), body="", thread_id=row.thread_id or mail.thread_id),
        send_id=uuid.uuid4().hex,
    )
    await _finish(task, roles, account, row, filed, saved.thread_id)


async def _operation(conn: Conn, row: store.Mail) -> store.Operation | None:
    """The operation a filed mail belongs to, or None when it is gone."""
    if row.operation_id is None:
        return None
    return await store.get_operation(conn, row.operation_id)


async def _finish(
    task: TaskContext,
    roles: Roles,
    account: str,
    row: store.Mail,
    filed: Filed,
    thread_id: str,
) -> None:
    """Mark the mail done and queue PD-060, PD-062 and PD-063 in one transaction (R-PD11)."""
    async with task.transaction() as conn:
        await store.mark_done(conn, row.message_id)
        operation = await _operation(conn, row)
        if operation is None:
            return
        company = await store.get_company(conn, operation.company_id)
        await task.notify(
            conn,
            roles.owner_profile,
            texts_es.INCOMING_QUOTE,
            buttons=_not_operation_button(task, row.message_id),
            company="" if company is None else company.name,
            operation=operation.number,
            link=replies.thread_link(account, thread_id),
        )
        if filed.saved:
            await task.notify(conn, roles.owner_profile, texts_es.FILES_FILED, files=_shown(filed.saved))
        if filed.left_out:
            await task.notify(
                conn,
                roles.owner_profile,
                texts_es.FILES_LEFT_OUT,
                files=_shown(filed.left_out),
                mb=MAX_BYTES // _MB,
            )


def _not_operation_button(task: TaskContext, message_id: str) -> tuple[Button, ...]:
    """PD-060's single button, carrying the mail's id and no untrusted text (R-PD11)."""
    table: ScreenTable[object] = ScreenTable(ids.OWNER_PREFIX)
    return (table.button("notop", task.texts[texts_es.NOT_THIS_OPERATION], message_id),)


def _shown(names: tuple[str, ...]) -> str:
    """The names shown in a notice, each cut to 60 characters (R-PD11)."""
    return ", ".join(file_name(name, _SHOWN_NAME) for name in names)
