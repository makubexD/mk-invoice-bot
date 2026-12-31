"""The answer to "¿Es la constancia?" about a file of the owner's own mail reply (R-G79).

The tap names the ledger row of the file (``expenses_mail_proofs``) and the answer. "Sí" files the file as the
expense's payment proof, read again from the mail; "No" keeps it from being asked again and lets the chat
offer of the proof (GA-664) go out. A tap on a row no longer waiting for its answer is an old button's.
"""

from __future__ import annotations

import hashlib
import re
from typing import Final

from invoicebot.channels.base import InboundMessage
from invoicebot.kernel.files import kind_of
from invoicebot.kernel.registry import ModuleContext
from invoicebot.modules.expenses import api, capture_proof, changes, drive, expenses, mail_proof
from invoicebot.modules.expenses.screens import Seams, button, screen
from invoicebot.modules.expenses.screens_actions import allowed_expense
from invoicebot.modules.expenses.screens_proof import stale
from invoicebot.modules.expenses.texts_es import PIECES

_ARG: Final = re.compile(r"([0-9]{1,18})_([yn])")
_GONE: Final = "GA-757"
_HAVE: Final = "GA-758"


@screen(mail_proof.BUTTON)
async def _answer(ctx: ModuleContext, seams: Seams, msg: InboundMessage, arg: str) -> None:
    """Answer GA-753: "Sí" files the mail's file as the proof, "No" drops the question (R-G79)."""
    found = _ARG.fullmatch(arg)
    cur = (
        None
        if found is None
        else await ctx.conn.execute(
            "SELECT message_id, sha256, expense_id FROM expenses_mail_proofs "
            "WHERE id = %s AND state = 'asked' FOR UPDATE",
            (int(found[1]),),
        )
    )
    row = None if cur is None else await cur.fetchone()
    if found is None or row is None:
        await stale(ctx, seams, msg)
        return
    message_id, sha, expense_id = row
    expense = await allowed_expense(ctx, expense_id, "change")
    if expense is None:
        return
    waiting = any(
        d.kind == capture_proof.PROOF_KIND
        for d in changes.waiting(await expenses.documents(ctx.conn, expense_id))
    )
    if found[2] == "n":
        await ctx.conn.execute(
            "UPDATE expenses_mail_proofs SET state = 'refused' WHERE id = %s", (int(found[1]),)
        )
        await mail_proof.wake_thread(ctx.conn, expense_id)
        await _after_no(ctx, expense_id, expense.number, mail_proof.REFUSED, waiting=waiting)
        return
    taken = await ctx.conn.execute(
        "SELECT 1 FROM expenses_mail_proofs WHERE sha256 = %s AND state = 'filed'", (sha,)
    )
    if not waiting or await taken.fetchone() is not None:  # the proof came another way: an old question
        await ctx.conn.execute(
            "UPDATE expenses_mail_proofs SET state = 'not_proof' WHERE id = %s", (int(found[1]),)
        )
        await mail_proof.wake_thread(ctx.conn, expense_id)
        if waiting:
            await stale(ctx, seams, msg)
        else:
            await ctx.reply(_HAVE, record=expense.number, number=expense.number)
        return
    await mail_proof.wake_thread(ctx.conn, expense_id)
    await _file_it(ctx, seams, (int(found[1]), message_id, sha), expense.id, expense.number)


async def _after_no(ctx: ModuleContext, expense_id: int, number: str, code: str, *, waiting: bool) -> None:
    """Say (``code``) the file was not kept and, while the proof is expected, send the held chat offer."""
    cur = await ctx.conn.execute(
        "UPDATE expenses_mail_offers SET state = 'sent' WHERE expense_id = %s AND state = 'deferred'",
        (expense_id,),
    )
    send = button("capproof", ctx.texts[PIECES["capture_send_proof"]], str(expense_id))
    if code == _GONE and waiting:
        # the file is gone, so the person needs the way to send it, offer held or not
        await ctx.reply(code, record=number, buttons=(send,))
        return
    await ctx.reply(code, record=number)
    if waiting and cur.rowcount:
        await ctx.reply(capture_proof.OFFER, buttons=(send,), number=number)


async def _file_it(
    ctx: ModuleContext, seams: Seams, row: tuple[int, str, str], expense_id: int, number: str
) -> None:
    """Read the file again from the mail and file it as the proof; say so when the mail no longer has it."""
    row_id, message_id, sha = row
    mailbox = seams.company_mail
    env = seams.env(ctx.timezone)
    async with seams.slots.hold():  # the mail call holds a slot, not the pool alone
        data = None
        if mailbox is not None:
            data = next(
                (
                    one.data
                    for one in await mailbox.attachments(message_id, inline=True)
                    if hashlib.sha256(one.data).hexdigest() == sha
                ),
                None,
            )
        ext = None if data is None else kind_of(data)
        if data is None or ext is None:
            # The mail no longer holds the file: close the question; the chat offer (GA-757) goes out.
            await ctx.conn.execute(
                "UPDATE expenses_mail_proofs SET state = 'not_proof' WHERE id = %s", (row_id,)
            )
            await _after_no(ctx, expense_id, number, _GONE, waiting=True)
            return
        async with env.lock:
            if not await _still_expected(ctx, expense_id, sha):
                await ctx.conn.execute(
                    "UPDATE expenses_mail_proofs SET state = 'not_proof' WHERE id = %s", (row_id,)
                )
                await ctx.reply(_HAVE, record=number, number=number)
                return
            document = await api.file_document(
                ctx.conn,
                ctx.areas,
                env,
                person=ctx.person,
                expense_id=expense_id,
                kind=capture_proof.PROOF_KIND,
                label=None,
                data=data,
                ext=ext,
                mime=drive.EXTENSIONS[ext],
                invoice=None,
                now=ctx.now,
            )
    await ctx.conn.execute("UPDATE expenses_mail_proofs SET state = 'filed' WHERE id = %s", (row_id,))
    await ctx.conn.execute(
        "UPDATE expenses_mail_offers SET state = 'sent' WHERE expense_id = %s", (expense_id,)
    )
    await ctx.reply(
        mail_proof.FILED,
        record=number,
        number=number,
        path=drive.place_of(document.kind, document.file_name or ""),
    )


async def _still_expected(ctx: ModuleContext, expense_id: int, sha: str) -> bool:
    """Whether the proof is still expected and the file is not filed elsewhere, seen under the lock."""
    waiting = any(
        d.kind == capture_proof.PROOF_KIND
        for d in changes.waiting(await expenses.documents(ctx.conn, expense_id))
    )
    cur = await ctx.conn.execute(
        "SELECT 1 FROM expenses_mail_proofs WHERE sha256 = %s AND state = 'filed'", (sha,)
    )
    return waiting and await cur.fetchone() is None
