"""The buttons under a supplier's reply (R-Q57): wait, set it aside, or read what it said.

None of them changes the request.
"""

from __future__ import annotations

from invoicebot.channels.base import InboundMessage
from invoicebot.kernel.registry import ModuleContext
from invoicebot.kernel.shown import line as unlinked
from invoicebot.modules.purchases import mail_records
from invoicebot.modules.purchases.mail_events import SNIPPET_CHARS
from invoicebot.modules.purchases.screens import (
    SCREENS,
    Seams,
    button,
    number_in,
    screen,
    supplier_name,
    visible_request,
)


async def _answer(
    ctx: ModuleContext, seams: Seams, msg: InboundMessage, arg: str, text_id: str, mail: str = ""
) -> None:
    """Reply about the request ``arg`` names; one this person may not see opens the home.

    CP-010 ("Ver correo") carries "Volver" to the request card (R-K46).
    """
    if (request := await visible_request(ctx, arg)) is None:
        await SCREENS["home"](ctx, seams, msg, "")
        return
    record = f"{request.number} · {await supplier_name(ctx, request.supplier_id) or ''}"
    buttons = (button("card", ctx.texts["CP-112"], request.id),) if text_id == "CP-010" else ()
    await ctx.reply(text_id, record=record, mail=mail, buttons=buttons)


@screen("wait")
async def _wait(ctx: ModuleContext, seams: Seams, msg: InboundMessage, arg: str) -> None:
    await _answer(ctx, seams, msg, arg, "CP-032")


@screen("ignore")
async def _ignore(ctx: ModuleContext, seams: Seams, msg: InboundMessage, arg: str) -> None:
    """ "No es cotización" and "Otra cosa": the mail stays in its thread."""
    await _answer(ctx, seams, msg, arg, "CP-031")


@screen("inbox")
async def _read(ctx: ModuleContext, seams: Seams, msg: InboundMessage, arg: str) -> None:
    """ "Ver correo": the start of the reply, as it was kept."""
    request_arg, _, event = arg.partition("_")
    found = await mail_records.reply(ctx.conn, number_in(request_arg), number_in(event))
    if found is None:
        await SCREENS["card"](ctx, seams, msg, request_arg)
        return
    await _answer(ctx, seams, msg, request_arg, "CP-010", mail=unlinked(found[0], SNIPPET_CHARS))
