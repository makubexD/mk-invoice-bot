"""What a thread mail will say, and "Enviar": nothing leaves without that tap (E-D376)."""

from __future__ import annotations

import json
from collections.abc import Mapping
from dataclasses import dataclass, field
from hashlib import sha256

from invoicebot.channels.base import InboundMessage
from invoicebot.kernel.mail import MailDraft
from invoicebot.kernel.registry import ModuleContext
from invoicebot.modules.purchases import thread_mail
from invoicebot.modules.purchases.screens import (
    SCREENS,
    Seams,
    button,
    screen,
    state_at,
    visible_request,
)
from invoicebot.modules.purchases.send import SHOWN_CHARS

_READY = "mailready"


@dataclass(frozen=True)
class Proposed:
    """A follow-up waiting for "Enviar": its kind, its text and what fills it."""

    kind: str
    text_id: str
    values: Mapping[str, str] = field(default_factory=dict)


async def hold(ctx: ModuleContext, thread: thread_mail.Thread, mail: Proposed) -> str:
    """Keep ``mail`` for "Enviar"; returns the argument of its buttons.

    The argument names what the mail says, so an older button never sends a newer mail.
    """
    values = dict(mail.values)
    said = json.dumps([mail.kind, mail.text_id, values], sort_keys=True)
    arg = f"{thread.request.id}_{sha256(said.encode()).hexdigest()[:12]}"
    await ctx.set_focus(_READY, {"arg": arg, "kind": mail.kind, "text": mail.text_id, "values": values})
    return arg


async def draft_of(ctx: ModuleContext, thread: thread_mail.Thread, mail: Proposed) -> MailDraft:
    """The mail as it would leave now."""
    return await thread_mail.compose(ctx, thread, mail.text_id, **mail.values)


async def _held(
    ctx: ModuleContext, seams: Seams, msg: InboundMessage, arg: str
) -> tuple[thread_mail.Thread, Proposed] | None:
    """The proposed mail ``arg`` names with its thread; an old button shows the card."""
    request_id = arg.partition("_")[0]
    request = await visible_request(ctx, request_id, lock=True)
    state = state_at(ctx, _READY)
    thread = None
    if request is not None and request.state != "cancelled":
        thread = await thread_mail.of(ctx, request)
    if thread is None or state is None or state["arg"] != arg:
        await SCREENS["card"](ctx, seams, msg, request_id)
        return None
    return thread, Proposed(state["kind"], state["text"], state["values"])


@screen("postmail")
async def _send(ctx: ModuleContext, seams: Seams, msg: InboundMessage, arg: str) -> None:
    if (held := await _held(ctx, seams, msg, arg)) is None:
        return
    thread, mail = held
    draft = await draft_of(ctx, thread, mail)
    if await thread_mail.post(ctx, seams, thread, mail.kind, draft):
        await ctx.close_focus()


@screen("seemail")
async def _show(ctx: ModuleContext, seams: Seams, msg: InboundMessage, arg: str) -> None:
    """ "Ver correo": the whole mail, with "Enviar" again."""
    if (held := await _held(ctx, seams, msg, arg)) is None:
        return
    thread, mail = held
    draft = await draft_of(ctx, thread, mail)
    buttons = (
        button("postmail", ctx.texts["CP-115"], arg),
        button("card", ctx.texts["CP-112"], thread.request.id),
    )
    await ctx.reply("CP-010", record=thread.heading, mail=draft.body[:SHOWN_CHARS], buttons=buttons)
