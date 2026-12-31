"""The admin's yes or no for a listed sender's mail the mailbox could not verify (R-I23).

Only mail from an address a catalog party lists is ever asked about, once, in a yes/no question that
names the sender, the date, the subject and the first file (untrusted, made plain). A yes marks that one
mail for the scan; it never vouches for the sender, and the invoice must still be SUNAT-confirmed and
issued by the party that lists the address (R-I22).
"""

from __future__ import annotations

import logging
from zoneinfo import ZoneInfo

from invoicebot.channels.base import InboundMessage
from invoicebot.kernel import shown
from invoicebot.kernel.registry import ModuleContext, TaskContext
from invoicebot.modules.inbox import records, screens, texts_es
from invoicebot.modules.inbox.records import Conn

logger = logging.getLogger(__name__)

_SHOWN_MAX = 80
_ARG_YES = "y"
_ARG_NO = "n"


async def ask(task: TaskContext, conn: Conn, message_id: str) -> bool:
    """Ask the admin about the kept mail ``message_id`` once; False when it may not be asked (R-I23)."""
    found = await records.ask_vouch(conn, message_id)
    if found is None:
        return False
    first = found.files.partition(", ")[0]
    when = found.received_at.astimezone(ZoneInfo(task.timezone))
    await task.notify(
        conn,
        task.owner,
        texts_es.VOUCH_ASK,
        record=task.texts[texts_es.TITLE],
        buttons=(
            screens.button("vouch", task.texts[texts_es.VOUCH_YES], f"{found.id}_{_ARG_YES}"),
            screens.button("vouch", task.texts[texts_es.VOUCH_NO], f"{found.id}_{_ARG_NO}"),
        ),
        sender=shown.address(found.sender, _SHOWN_MAX),
        date=f"{when:%d/%m/%Y}",
        subject=shown.line(found.subject, _SHOWN_MAX),
        file=shown.line(first, _SHOWN_MAX),
    )
    logger.info("inbox: mail %s from a listed sender is unproven, asked the admin", found.id)
    return True


async def sweep(task: TaskContext, days: int) -> None:
    """Ask about mail that was not asked when it arrived: the cap was full, or the scan was off (R-I23)."""
    async with task.transaction() as conn:
        waiting = await records.unasked(conn, days, records.MAX_OPEN_VOUCH * 4)
    for message_id in waiting:
        async with task.transaction() as conn:
            if not await ask(task, conn, message_id):
                break


async def _answer(ctx: ModuleContext, _msg: InboundMessage, arg: str) -> None:
    """The admin's tap on one of the two buttons; a question no longer open changes nothing."""
    entry, _, choice = arg.partition("_")
    if choice not in {_ARG_YES, _ARG_NO} or screens.number(entry) < 0:
        await screens.reply(ctx, texts_es.VOUCH_STALE)
        return
    yes = choice == _ARG_YES
    if not await records.answer_vouch(ctx.conn, screens.number(entry), yes=yes):
        await screens.reply(ctx, texts_es.VOUCH_STALE)
        return
    await ctx.audit("inbox_vouch", entry, {"yes": yes})
    await screens.reply(ctx, texts_es.VOUCH_YES_DONE if yes else texts_es.VOUCH_NO_DONE)


#: The button the questions carry, by the word after ``bz_``.
SCREENS: dict[str, screens.Screen] = {"vouch": _answer}
