"""The payment told to the supplier: "Enviar" mails the proof in the thread (R-Q64)."""

from __future__ import annotations

from dataclasses import replace
from typing import Any

from invoicebot.channels.base import Attachment, Button, InboundMessage
from invoicebot.kernel.files import MediaFile, MediaUnavailable
from invoicebot.kernel.registry import ModuleContext
from invoicebot.modules.purchases import thread_mail
from invoicebot.modules.purchases.screens import (
    SCREENS,
    Seams,
    button,
    screen,
    sent_file,
    state_at,
    visible_request,
)

_STEP = "paymail"


async def hold(
    ctx: ModuleContext, msg: InboundMessage, request_id: int, payment_id: int | None, amount: str, name: str
) -> tuple[Button, ...]:
    """Keep where the proof is in the chat until the tap, and give the two buttons.

    ``msg`` is the one that brought the proof; ``name`` is what it is filed as.
    """
    key = f"{request_id}_{payment_id or 0}"
    kept = {"channel": msg.channel, "attachment": msg.attachments[0].model_dump(mode="json")}
    await ctx.set_focus(_STEP, {"key": key, "amount": amount, "name": name, **kept})
    return (button("paysend", ctx.texts["CP-115"], key), button("paykeep", ctx.texts["CP-140"], request_id))


def _held(ctx: ModuleContext, key: str) -> dict[str, Any] | None:
    state = state_at(ctx, _STEP)
    return None if state is None or state["key"] != key else state


@screen("paykeep")
async def _keep(ctx: ModuleContext, seams: Seams, msg: InboundMessage, arg: str) -> None:
    """ "Solo guardar": drop the held proof; an old button leaves other work in progress alone."""
    state = state_at(ctx, _STEP)
    if state is not None and state["key"].partition("_")[0] == arg:
        await ctx.close_focus()
    await SCREENS["card"](ctx, seams, msg, arg)


@screen("paysend")
async def _send(ctx: ModuleContext, seams: Seams, msg: InboundMessage, arg: str) -> None:
    """Mail CP-205 with the proof read again; an old or second tap shows the card."""
    request_arg = arg.partition("_")[0]
    state = _held(ctx, arg)
    request = await visible_request(ctx, request_arg, lock=True)
    thread = None if request is None else await thread_mail.of(ctx, request)
    if state is None or thread is None:
        await SCREENS["card"](ctx, seams, msg, request_arg)
        return
    attachment = Attachment.model_validate(state["attachment"])
    kept = msg.model_copy(update={"channel": state["channel"], "attachments": [attachment]})
    try:
        file = await sent_file(seams, kept)
    except MediaUnavailable:
        await ctx.reply("CP-177", record=thread.heading)
        return
    await ctx.close_focus()
    if file is None:
        await ctx.reply("CP-200", record=thread.heading)
        return
    draft = await thread_mail.compose(ctx, thread, "CP-205", amount=state["amount"])
    proof = MediaFile(file.data, file.mime, state["name"])
    # CP-064 is said once the mail has left.
    await thread_mail.post(ctx, seams, thread, thread_mail.PAYMENT, replace(draft, files=(proof,)))
