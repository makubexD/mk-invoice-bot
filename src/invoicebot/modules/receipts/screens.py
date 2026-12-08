"""The sender's two questions about a claim, and the card the admins decide on (R-U10, R-U11)."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import timedelta
from pathlib import Path
from typing import Any

from psycopg import AsyncConnection

from invoicebot.channels.base import Button, Document, InboundMessage
from invoicebot.kernel import screens as kernel_screens
from invoicebot.kernel import store
from invoicebot.kernel.amounts import money
from invoicebot.kernel.registry import RECEIPTS_FOLDER, ModuleContext, TaskContext
from invoicebot.kernel.texts import LiveTexts
from invoicebot.kernel.wiring import SeamSlot
from invoicebot.modules.receipts import claims
from invoicebot.modules.receipts import texts_es as t
from invoicebot.sunat.port import SunatPort

PREFIX = "rc_"
#: The focus step at which the next typed line is "¿Para qué fue?".
REASON_STEP = "reason"
REASON_MAX = 200
#: How often the unasked claims are looked for.
ASK_EVERY = timedelta(seconds=5)
_KINDS = {"01": "Factura", "03": "Boleta"}


@dataclass(frozen=True)
class Seams:
    """What the screens need beyond the kernel."""

    data_dir: Path
    #: Who decides a claim: the owner and the config admins (E-D491).
    admins: tuple[str, ...]
    sunat: SunatPort
    #: Where ``expenses`` leaves what filing needs; read at run time, once it is built.
    expenses: SeamSlot
    #: Cancels capture's invoice of a rejected claim (E-D495).
    release: Callable[[AsyncConnection[Any], int], Awaitable[None]]


TABLE: kernel_screens.ScreenTable[Seams] = kernel_screens.ScreenTable(PREFIX)


def document_of(claim: claims.Claim) -> str:
    """Name the claim's document as the messages do."""
    return f"{_KINDS.get(claim.tipo, 'Comprobante')} {claim.serie}-{claim.numero}"


def values_of(claim: claims.Claim) -> dict[str, Any]:
    """The text placeholders every message about a claim takes."""
    return {
        "documento": document_of(claim),
        "proveedor": claim.vendor,
        "total": money(claim.total, claim.currency),
    }


def _paid_buttons(texts: LiveTexts, claim_id: int) -> tuple[Button, ...]:
    return (
        TABLE.button("paid", texts[t.BUTTON_PAID], claim_id),
        TABLE.button("notpaid", texts[t.BUTTON_NOT_PAID], claim_id),
    )


async def ask(ctx: TaskContext, *, wait: timedelta) -> None:
    """Ask "¿La pagaste tú?", one open claim per sender at a time (R-U9, E-D500)."""
    async with ctx.transaction() as conn:
        for claim in await claims.to_ask(conn, wait):
            await ctx.notify(
                conn,
                claim.sender,
                t.ASK_PAID,
                buttons=_paid_buttons(ctx.texts, claim.id),
                **values_of(claim),
            )
            await claims.mark_asked(conn, claim.id)


async def _own(ctx: ModuleContext, claim_id: str) -> claims.Claim | None:
    """Return the claim when it is this person's own."""
    if not claim_id.isdecimal():
        return None
    claim = await claims.get(ctx.conn, int(claim_id))
    return claim if claim is not None and claim.sender == ctx.person else None


async def _answer(ctx: ModuleContext, arg: str, *, paid: bool) -> None:
    claim = await _own(ctx, arg)
    if claim is None or not await claims.set_paid(ctx.conn, claim.id, paid):
        await ctx.reply(t.SETTLED)
        return
    await ctx.set_focus(REASON_STEP, {"claim": claim.id})
    await ctx.reply(t.ASK_REASON)


@TABLE.screen("paid")
async def _paid(ctx: ModuleContext, _seams: Seams, _msg: InboundMessage, arg: str) -> None:
    await _answer(ctx, arg, paid=True)


@TABLE.screen("notpaid")
async def _not_paid(ctx: ModuleContext, _seams: Seams, _msg: InboundMessage, arg: str) -> None:
    await _answer(ctx, arg, paid=False)


@TABLE.screen(kernel_screens.HOME)
async def _home(ctx: ModuleContext, _seams: Seams, _msg: InboundMessage, _arg: str) -> None:
    await ctx.reply(t.SETTLED)


@TABLE.step(REASON_STEP)
async def _reason(ctx: ModuleContext, seams: Seams, _msg: InboundMessage, text: str) -> None:
    """Take the typed line and send the claim to the admins (R-U10)."""
    assert ctx.focus is not None  # noqa: S101  # a step is only reached through its focus
    state = ctx.focus.state
    claim = await _own(ctx, str(state["claim"]))
    line = " ".join(text.split())
    if claim is not None and claim.state == claims.ASKING and not 0 < len(line) <= REASON_MAX:
        await ctx.set_focus(REASON_STEP, state)
        await ctx.reply(t.ASK_REASON)
        return
    await ctx.close_focus()
    if claim is None or not await claims.submit(ctx.conn, claim.id, line):
        await ctx.reply(t.SETTLED)
        return
    await ctx.audit("receipt_submitted", f"claim:{claim.id}", {})
    await ctx.reply(t.SENT)
    await _send_card(ctx, seams, claim, line)


async def _warning(ctx: ModuleContext, claim: claims.Claim) -> str:
    """The card's duplicate flag, or nothing (R-U17)."""
    others = await claims.others(ctx.conn, claim)
    if others:
        names = await store.person_names(ctx.conn)
        sender = others[0].sender
        return "\n" + ctx.texts[t.WARN_SENT_BY].format(persona=names.get(sender, sender))
    return "\n" + ctx.texts[t.WARN_REGISTERED] if claim.seen_in_capture else ""


async def _send_card(ctx: ModuleContext, seams: Seams, claim: claims.Claim, reason: str) -> None:
    """Send each admin the file, then the card with [Aprobar] [Rechazar] (R-U11, E-D497)."""
    path = (seams.data_dir / RECEIPTS_FOLDER / claim.file_name).resolve()
    size = (await asyncio.to_thread(path.stat)).st_size
    document = Document(path=str(path), filename=claim.file_name, mime=claim.mime, size=size)
    names = await store.person_names(ctx.conn)
    warning = await _warning(ctx, claim)
    buttons = (
        TABLE.button("ok", ctx.texts[t.BUTTON_APPROVE], claim.id),
        TABLE.button("no", ctx.texts[t.BUTTON_REJECT], claim.id),
    )
    for admin in seams.admins:
        await ctx.send_file(admin, t.ROW_TO_APPROVE, document)
        await ctx.notify(
            admin,
            t.CARD if claim.paid_by_sender is not False else t.CARD_NOT_PAID,
            buttons=buttons,
            persona=names.get(claim.sender, claim.sender),
            motivo=reason,
            aviso=warning,
            **values_of(claim),
        )
