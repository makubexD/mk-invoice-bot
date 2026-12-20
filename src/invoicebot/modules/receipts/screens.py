"""The sender's two questions about a claim, and the card the admins decide on (R-U10, R-U11)."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, replace
from datetime import timedelta
from functools import partial
from pathlib import Path
from typing import Any

from psycopg import AsyncConnection

from invoicebot.channels.base import Button, Document, InboundMessage
from invoicebot.kernel import screens as kernel_screens
from invoicebot.kernel import shown, store
from invoicebot.kernel.amounts import money
from invoicebot.kernel.button_ids import number_in
from invoicebot.kernel.log import error_where
from invoicebot.kernel.registry import RECEIPTS_FOLDER, ModuleContext, TaskContext, TaskDegraded
from invoicebot.kernel.texts import LiveTexts
from invoicebot.kernel.wiring import SeamSlot
from invoicebot.modules.receipts import claims
from invoicebot.modules.receipts import texts_es as t
from invoicebot.sunat.port import SunatPort

PREFIX = "rc_"
#: The focus step at which the next typed line is "¿Para qué fue?".
REASON_STEP = "reason"
REASON_MAX = 200
VENDOR_SHOWN_MAX = 100
#: How often the unasked claims are looked for.
ASK_EVERY = timedelta(seconds=5)
_KINDS = {"01": "Factura", "03": "Boleta"}

logger = logging.getLogger(__name__)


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


def admin_values(claim: claims.Claim) -> dict[str, Any]:
    """The placeholders of an admin's card: the reason and the vendor lose their links (R-I5)."""
    return {
        **values_of(claim),
        "proveedor": shown.line(claim.vendor, VENDOR_SHOWN_MAX),
        "motivo": shown.line(claim.reason or "", REASON_MAX),
    }


def later_button(texts: LiveTexts, claim_id: int) -> Button:
    """The button that leaves a question about the claim pending for later (R-K46)."""
    return TABLE.button("later", texts[t.BUTTON_LATER], claim_id)


def paid_buttons(texts: LiveTexts, claim_id: int) -> tuple[Button, ...]:
    """The two answers to "¿La pagaste tú?", and the one that leaves it pending (R-K46)."""
    return (
        TABLE.button("paid", texts[t.BUTTON_PAID], claim_id),
        TABLE.button("notpaid", texts[t.BUTTON_NOT_PAID], claim_id),
        later_button(texts, claim_id),
    )


async def _close_question_of(ctx: ModuleContext, claim_id: int) -> None:
    """End the open typed question when it is about this claim, so a later line is not taken by it (R-K46)."""
    focus = ctx.focus
    if focus is not None and focus.state.get("claim") == claim_id:
        await ctx.close_focus()


@TABLE.screen("later")
async def _later(ctx: ModuleContext, seams: Seams, _msg: InboundMessage, arg: str) -> None:
    """Leave the claim's question pending: end its typed question, undo nothing (R-K46)."""
    number = number_in(arg)
    claim = await claims.get(ctx.conn, number) if number is not None else None
    asked = claim is not None and claim.sender == ctx.person and claim.state == claims.ASKING
    deciding = claim is not None and ctx.person in seams.admins and claim.state == claims.PENDING
    if claim is None or not (asked or deciding):
        await ctx.reply(t.SETTLED)
        return
    await _close_question_of(ctx, claim.id)
    await ctx.reply(t.LATER)


async def for_each_claim(
    ctx: TaskContext,
    due: Callable[[AsyncConnection[Any]], Awaitable[list[claims.Claim]]],
    act: Callable[[AsyncConnection[Any], claims.Claim], Awaitable[None]],
) -> None:
    """Run ``act`` on each claim of ``due`` in its own transaction, so one failure holds no other.

    Raises:
        TaskDegraded: some claim failed, after the others were done.
    """
    async with ctx.transaction() as conn:
        found = await due(conn)
    failed = 0
    for claim in found:
        try:
            async with ctx.transaction() as conn:
                await act(conn, claim)
        # The job runner's boundary: the claim is tried again on the next tick.
        except Exception as err:
            failed += 1
            logger.error("receipt claim %d failed: %s at %s", claim.id, type(err).__name__, error_where(err))
    if failed:
        raise TaskDegraded(f"{failed} claim(s) failed")


async def ask(ctx: TaskContext, *, wait: timedelta) -> None:
    """Ask "¿La pagaste tú?", one open claim per sender at a time (R-U9, E-D500)."""

    async def one(conn: AsyncConnection[Any], claim: claims.Claim) -> None:
        await ctx.notify(
            conn, claim.sender, t.ASK_PAID, buttons=paid_buttons(ctx.texts, claim.id), **values_of(claim)
        )
        await claims.mark_asked(conn, claim.id)

    await for_each_claim(ctx, partial(claims.to_ask, wait=wait), one)


async def _own(ctx: ModuleContext, claim_id: str) -> claims.Claim | None:
    """Return the claim when it is this person's own."""
    if (number := number_in(claim_id)) is None:
        return None
    claim = await claims.get(ctx.conn, number)
    return claim if claim is not None and claim.sender == ctx.person else None


async def _ask_reason(ctx: ModuleContext, claim_id: int) -> None:
    """Ask "¿Para qué fue?" with its way back to the paid question (R-K46)."""
    back = TABLE.button("askpaid", ctx.texts[t.BUTTON_BACK], claim_id)
    await ctx.reply(t.ASK_REASON, buttons=(back,))


async def _answer(ctx: ModuleContext, arg: str, *, paid: bool) -> None:
    claim = await _own(ctx, arg)
    if claim is None or not await claims.set_paid(ctx.conn, claim.id, paid):
        await ctx.reply(t.SETTLED)
        return
    await ctx.set_focus(REASON_STEP, {"claim": claim.id})
    await _ask_reason(ctx, claim.id)


@TABLE.screen("askpaid")
async def _ask_paid(ctx: ModuleContext, _seams: Seams, _msg: InboundMessage, arg: str) -> None:
    """Ask "¿La pagaste tú?" again after stepping back from the reason (R-K46)."""
    claim = await _own(ctx, arg)
    if claim is None or claim.state != claims.ASKING:
        await ctx.reply(t.SETTLED)
        return
    await _close_question_of(ctx, claim.id)
    await ctx.reply(t.ASK_PAID, buttons=paid_buttons(ctx.texts, claim.id), **values_of(claim))


@TABLE.screen("paid")
async def _paid(ctx: ModuleContext, _seams: Seams, _msg: InboundMessage, arg: str) -> None:
    await _answer(ctx, arg, paid=True)


@TABLE.screen("notpaid")
async def _not_paid(ctx: ModuleContext, _seams: Seams, _msg: InboundMessage, arg: str) -> None:
    await _answer(ctx, arg, paid=False)


@TABLE.step(REASON_STEP)
async def _reason(ctx: ModuleContext, seams: Seams, _msg: InboundMessage, text: str) -> None:
    """Take the typed line and send the claim to the admins (R-U10)."""
    assert ctx.focus is not None  # noqa: S101  # nosec B101  # a step is only reached through its focus
    state = ctx.focus.state
    claim = await _own(ctx, str(state["claim"]))
    line = " ".join(text.split())
    if claim is not None and claim.state == claims.ASKING and not 0 < len(line) <= REASON_MAX:
        await ctx.set_focus(REASON_STEP, state)
        await _ask_reason(ctx, claim.id)
        return
    await ctx.close_focus()
    if claim is None or not await claims.submit(ctx.conn, claim.id, line):
        await ctx.reply(t.SETTLED)
        return
    await ctx.audit("receipt_submitted", f"claim:{claim.id}", {})
    await ctx.reply(t.SENT)
    await send_card(ctx, seams, replace(claim, reason=line), seams.admins)


async def _warning(ctx: ModuleContext, claim: claims.Claim) -> str:
    """Every flag the admin should see before deciding, or nothing (R-U17, E-D501)."""
    found = []
    others = await claims.others(ctx.conn, claim)
    if others:
        names = await store.person_names(ctx.conn)
        sender = others[0].sender
        found.append(ctx.texts[t.WARN_SENT_BY].format(persona=names.get(sender, sender)))
    elif claim.seen_in_capture:
        found.append(ctx.texts[t.WARN_REGISTERED])
    if claim.typed_by_sender:
        found.append(ctx.texts[t.WARN_TYPED])
    if claim.sunat_unconfirmed:
        found.append(ctx.texts[t.WARN_UNCONFIRMED])
    return "".join("\n" + line for line in found)


async def send_card(ctx: ModuleContext, seams: Seams, claim: claims.Claim, to: tuple[str, ...]) -> None:
    """Send each of ``to`` the file, then the card with [Aprobar] [Rechazar] [Después] (R-U11, E-D497)."""
    path = (seams.data_dir / RECEIPTS_FOLDER / claim.file_name).resolve()
    size = (await asyncio.to_thread(path.stat)).st_size
    document = Document(path=str(path), filename=claim.file_name, mime=claim.mime, size=size)
    names = await store.person_names(ctx.conn)
    warning = await _warning(ctx, claim)
    buttons = (
        TABLE.button("ok", ctx.texts[t.BUTTON_APPROVE], claim.id),
        TABLE.button("no", ctx.texts[t.BUTTON_REJECT], claim.id),
        later_button(ctx.texts, claim.id),
    )
    for admin in to:
        await ctx.send_file(admin, t.ROW_TO_APPROVE, document)
        await ctx.notify(
            admin,
            t.CARD if claim.paid_by_sender is not False else t.CARD_NOT_PAID,
            buttons=buttons,
            persona=names.get(claim.sender, claim.sender),
            aviso=warning,
            **admin_values(claim),
        )
