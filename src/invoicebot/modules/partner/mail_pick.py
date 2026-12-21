"""The owner's partner mail screens: Elegir operación, Ignorar, No es de esta operación (R-PD11).

The screens live in ``screens_owner.py``; this module reads the held mail's row, offers the
company's open operations and once chosen files the mail onto its operation. A stale or malformed
tap answers PD-049 and changes nothing.
"""

from __future__ import annotations

from invoicebot.channels.base import Button
from invoicebot.kernel.registry import ModuleContext
from invoicebot.modules.partner import ids, store, texts_es
from invoicebot.modules.partner.approve import owner_button

#: Open operations a picker offers at once (R-PD11).
_PAGE = 8
#: A message id from a button argument is at most this long (R-PD11).
_MAIL_ID_MAX = 64
#: More digits than this overflow the database's bigint (R-PD11).
_DIGITS_MAX = 18


def _mail_id(value: str) -> str | None:
    """The message id in a button argument, capped at 64 safe ASCII characters (R-PD11)."""
    if not 1 <= len(value) <= _MAIL_ID_MAX or not value.isascii() or not value.isprintable():
        return None
    return None if any(char.isspace() for char in value) else value


def _operation_id(value: str) -> int | None:
    """The operation id in a button argument, or None when it is not one (R-PD11)."""
    if not (value.isascii() and value.isdecimal() and len(value) <= _DIGITS_MAX):
        return None
    return int(value)


def _split_setop(arg: str) -> tuple[str, int] | None:
    """The message id and operation id of a ``setop`` argument, or None when malformed (R-PD11)."""
    mail_part, separator, operation_part = arg.rpartition("-")
    message_id = _mail_id(mail_part)
    operation_id = _operation_id(operation_part) if separator else None
    if message_id is None or operation_id is None:
        return None
    return message_id, operation_id


def _setop_button(message_id: str, operation: store.Operation) -> Button:
    """One open operation's button, titled with its number and carrying both ids (R-PD11)."""
    base = owner_button("setop", 0, operation.number)
    return base.model_copy(update={"id": f"{ids.OWNER_PREFIX}setop_{message_id}-{operation.id}"})


async def _held(ctx: ModuleContext, message_id: str) -> store.MailRow | None:
    """The mail row when it is still held, else None after answering PD-049 (R-PD11)."""
    row = await store.mail_row(ctx.conn, message_id)
    if row is None or row.state != "held":
        await ctx.reply(texts_es.ALREADY_DECIDED)
        return None
    return row


async def _valid_setop(ctx: ModuleContext, arg: str) -> tuple[store.MailRow, store.Operation] | None:
    """The held mail and the company's open operation of a ``setop`` tap, else None (R-PD11)."""
    split = _split_setop(arg)
    if split is None:
        await ctx.reply(texts_es.ALREADY_DECIDED)
        return None
    row = await _held(ctx, split[0])
    if row is None:
        return None
    operation_id = split[1]
    if not await store.operation_in_company(ctx.conn, operation_id, row.company_id):
        await ctx.reply(texts_es.ALREADY_DECIDED)
        return None
    operation = await store.get_operation(ctx.conn, operation_id)
    if operation is None or operation.closed:
        await ctx.reply(texts_es.ALREADY_DECIDED)
        return None
    return row, operation


async def pickop(ctx: ModuleContext, arg: str) -> None:
    """Elegir operación: offer the mail's company's open operations or say there are none (R-PD11)."""
    message_id = _mail_id(arg)
    if message_id is None:
        await ctx.reply(texts_es.ALREADY_DECIDED)
        return
    row = await _held(ctx, message_id)
    if row is None:
        return
    operations = await store.operations_open(ctx.conn, row.company_id, _PAGE, 0)
    if not operations:
        await ctx.reply(texts_es.NO_OPERATIONS)
        return
    buttons = tuple(_setop_button(message_id, one) for one in operations)
    await ctx.reply(
        texts_es.PICK_OPERATION,
        buttons=buttons,
        lines="\n".join(one.number for one in operations),
    )


async def setop(ctx: ModuleContext, arg: str) -> None:
    """File the held mail onto the chosen open operation of its company (R-PD11)."""
    valid = await _valid_setop(ctx, arg)
    if valid is None:
        return
    row, operation = valid
    await store.file_mail(ctx.conn, row.message_id, row.thread_id, row.company_id, operation.id)
    if row.thread_id is not None and operation.thread_id is None:
        await store.set_thread(ctx.conn, operation.id, row.thread_id)
    await ctx.reply(texts_es.MAIL_DECIDED)


async def ignore(ctx: ModuleContext, arg: str) -> None:
    """Ignore a held mail; any other state answers PD-049 (R-PD11)."""
    message_id = _mail_id(arg)
    if message_id is None:
        await ctx.reply(texts_es.ALREADY_DECIDED)
        return
    if await _held(ctx, message_id) is None:
        return
    await store.ignore_mail(ctx.conn, message_id)
    await ctx.reply(texts_es.MAIL_DECIDED)


async def notop(ctx: ModuleContext, arg: str) -> None:
    """No es de esta operación: ignore a filed mail, keeping its thread, files and draft (R-PD11)."""
    message_id = _mail_id(arg)
    if message_id is None:
        await ctx.reply(texts_es.ALREADY_DECIDED)
        return
    row = await store.mail_row(ctx.conn, message_id)
    if row is None or row.state != "filed":
        await ctx.reply(texts_es.ALREADY_DECIDED)
        return
    await store.ignore_mail(ctx.conn, message_id)
    await ctx.reply(texts_es.MAIL_DECIDED)
