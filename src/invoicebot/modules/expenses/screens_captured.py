"""A captured receipt's question: its payment, then a missing category and a new vendor's name (R-G58, R-G60).

The first two buttons carry the receipt and its bank line, so they need no focus and an old message
never acts on another line. The expense itself is opened by ``capture_open``, after the commit.
"""

from __future__ import annotations

import logging
import re
from dataclasses import replace
from typing import Final

from invoicebot.channels.base import Button, InboundMessage
from invoicebot.kernel.registry import ModuleContext, TaskContext
from invoicebot.kernel.screens import HOME
from invoicebot.kernel.storage import StorageUnavailable
from invoicebot.modules.catalog import api as catalog
from invoicebot.modules.expenses import (
    capture_open,
    capture_pick,
    capture_store,
    capture_task,
    names,
    queries,
    reconcile,
    rights,
)
from invoicebot.modules.expenses.after import Job
from invoicebot.modules.expenses.capture_store import Captured
from invoicebot.modules.expenses.records import ExpensesEnv
from invoicebot.modules.expenses.screens import SCREENS, Seams, ask_at, button, choice, screen, step
from invoicebot.modules.expenses.screens_new import categories, category_page
from invoicebot.modules.expenses.screens_proof import REASK, Draft, draft_of, new_draft, pressed, stale
from invoicebot.modules.expenses.texts_es import PIECES

logger = logging.getLogger(__name__)

_FLOW: Final = "captured"
_CATEGORY_STEP: Final = "capcategory"
_NAME_STEP: Final = "capname"
_NOT_THIS: Final = "GA-624"
_TAKEN: Final = "GA-625"
_ALREADY: Final = "GA-626"
_NO_RUC: Final = "GA-619"
#: ``<invoice id>_<CODE:YYYY-MM:NN>``; the id is bounded because a button's id comes from the channel.
_ARG: Final = re.compile(r"([0-9]{1,18})_(.+)")
#: A receipt in one of these states has no expense yet and may still get another payment.
_SEEKING: Final = ("waiting", "asked")


async def _asked(ctx: ModuleContext, arg: str) -> Captured | None:
    """Return the receipt a pressed question is about, its row locked, while the press may answer it.

    The row must be ``asked`` with the very line the button names, and the presser the person asked,
    still holding the area, or an admin.
    """
    found = _ARG.fullmatch(arg)
    key = reconcile.parse_difference(found[2]) if found else None
    if found is None or key is None:
        return None
    row = await capture_store.get(ctx.conn, int(found[1]), lock=True)
    if row is None or row.state != "asked" or row.line != key:
        return None
    # "change" is the creator's right, or an admin's: the creator here is the person asked.
    if not rights.allowed(ctx.areas, "change", person=ctx.person, created_by=row.person):
        return None
    return row


@screen("capno")
async def _not_this_payment(ctx: ModuleContext, seams: Seams, msg: InboundMessage, arg: str) -> None:
    """ "No es ese pago": the line is never proposed again for this receipt, which waits (R-G58)."""
    row = await _asked(ctx, arg)
    if row is None:
        await stale(ctx, seams, msg)
        return
    await _wait(ctx, replace(row, refused=(*row.refused, _line_text(row))), _NOT_THIS)


@screen("cap")
async def _is_the_payment(ctx: ModuleContext, seams: Seams, msg: InboundMessage, arg: str) -> None:
    """ "Registrar" or "Sí, con propina": ask what the expense still lacks, else open it (R-G60)."""
    row = await _asked(ctx, arg)
    if row is None:
        await stale(ctx, seams, msg)
        return
    if not await capture_task.line_still_free(seams.env(ctx.timezone), ctx.conn, row):
        await _wait(ctx, row, _TAKEN)
        return
    draft = {**new_draft(_FLOW), "invoice_id": row.invoice_id, "line": _line_text(row)}
    await _go_on(ctx, seams, draft, row)


async def _go_on(ctx: ModuleContext, seams: Seams, draft: Draft, row: Captured) -> None:
    """Ask for the category, then for a new vendor's name; with neither missing, finish (R-G60).

    A party that already holds the RUC is the vendor, whatever its kind: the catalog would answer
    with it if it were added again.
    """
    vendor = await catalog.vendor_by_ruc(ctx.conn, ctx.areas, row.ruc)
    category_id = draft.get("category_id")
    if category_id is None and vendor is not None:
        category_id = await _usual_category(ctx, vendor.id)
    if category_id is None:
        await _ask_category(ctx, seams, draft)
    elif vendor is None:
        issuer = row.issuer_name or row.ruc
        proposed = capture_pick.proposed_name(row.issuer_name)
        await _ask_name(ctx, seams, {**draft, "category_id": category_id, "issuer": issuer, "name": proposed})
    else:
        await _finish(ctx, seams, row, category_id)


async def _usual_category(ctx: ModuleContext, party_id: int) -> int | None:
    """Return the category of the vendor's last expense while it is still listed, else None."""
    last = await queries.last_category(ctx.conn, party_id)
    listed = {category_id for category_id, _, _ in await categories(ctx)}
    return last if last in listed else None


# --- The category (R-G6's list) ---


async def _ask_category(ctx: ModuleContext, _seams: Seams, draft: Draft) -> None:
    """GA-007 with the first page of categories and "Después" as its last row."""
    await ask_at(ctx, _CATEGORY_STEP, draft)
    await ctx.reply("GA-007", buttons=await _category_rows(ctx, 0, draft))


async def _category_rows(ctx: ModuleContext, start: int, draft: Draft) -> tuple[Button, ...]:
    return await category_page(ctx, start, draft["ask"], "capcat", "capcats", root=_later_button(ctx))


# --- "Después" once the payment is confirmed ---


def _later_button(ctx: ModuleContext) -> Button:
    """The "Después" of the category and the name: unlike the shared one, it ends the draft."""
    return button("caplater", ctx.texts[PIECES["later"]])


@screen("caplater")
async def _later(ctx: ModuleContext, _seams: Seams, _msg: InboundMessage, _arg: str) -> None:
    """GA-601, and text written next is no longer read as the vendor's name (R-G60).

    The receipt stays asked: the buttons of its first message start the questions again.
    """
    if _flow_receipt(ctx) is not None:
        await ctx.close_focus()
    await ctx.reply("GA-601")


@step(_CATEGORY_STEP)
async def _typed_at_category(ctx: ModuleContext, seams: Seams, _msg: InboundMessage, _text: str) -> None:
    await _ask_category(ctx, seams, draft_of(ctx))


@screen("capcats")
async def _category_list(ctx: ModuleContext, seams: Seams, msg: InboundMessage, arg: str) -> None:
    value = pressed(ctx, _CATEGORY_STEP, arg)
    if value is None or not value.isdecimal():
        await stale(ctx, seams, msg)
        return
    await ctx.reply("GA-007", buttons=await _category_rows(ctx, int(value), draft_of(ctx)))


@screen("capcat")
async def _picked_category(ctx: ModuleContext, seams: Seams, msg: InboundMessage, arg: str) -> None:
    value = pressed(ctx, _CATEGORY_STEP, arg)
    listed = {category_id for category_id, _, _ in await categories(ctx)}
    if value is None or not value.isdecimal() or int(value) not in listed:
        await stale(ctx, seams, msg)
        return
    draft = {**draft_of(ctx), "category_id": int(value)}
    row = await _still_asked(ctx, seams, msg, draft)
    if row is not None:
        await _go_on(ctx, seams, draft, row)


# --- A new vendor's short name ---


async def _ask_name(ctx: ModuleContext, _seams: Seams, draft: Draft) -> None:
    """Ask the short name: GA-614 with a button for the one proposed, else GA-028; "Después" is last."""
    await ask_at(ctx, _NAME_STEP, draft)
    later = _later_button(ctx)
    if draft["name"] is None:
        await ctx.reply("GA-028", buttons=(later,))
        return
    use = choice("capuse", "si", draft["ask"], ctx.texts[PIECES["capture_name"]])
    await ctx.reply("GA-614", buttons=(use, later), issuer=draft["issuer"], name=draft["name"])


@screen("capuse")
async def _use_proposed(ctx: ModuleContext, seams: Seams, msg: InboundMessage, arg: str) -> None:
    """ "Usar ese nombre": the vendor takes the name GA-614 proposed."""
    draft = draft_of(ctx)
    if pressed(ctx, _NAME_STEP, arg) is None or draft.get("name") is None:
        await stale(ctx, seams, msg)
        return
    await _add_vendor(ctx, seams, msg, draft, draft["name"])


@step(_NAME_STEP)
async def _typed_name(ctx: ModuleContext, seams: Seams, msg: InboundMessage, text: str) -> None:
    draft = draft_of(ctx)
    name = names.clean_short_name(text)
    if name is None:
        await _ask_name(ctx, seams, draft)
        return
    await _add_vendor(ctx, seams, msg, draft, name)


async def _add_vendor(ctx: ModuleContext, seams: Seams, msg: InboundMessage, draft: Draft, name: str) -> None:
    """Add the issuer to the catalog as ``name`` and finish; a RUC SUNAT refuses ends it with GA-619.

    The receipt's row is locked only after SUNAT answered: the periodic run waits for that lock while
    it holds the module's own, so a slow lookup would stop every other task of Gastos.
    """
    seen = await _still_asked(ctx, seams, msg, draft, lock=False)
    if seen is None:
        return
    async with seams.slots.hold():
        result = await catalog.create_vendor(
            ctx.conn,
            ctx.areas,
            seams.sunat,
            catalog.VendorRequest(name, seen.ruc),
            actor=ctx.person,
            now=ctx.now,
        )
    row = await _still_asked(ctx, seams, msg, draft)
    if row is None:
        return
    if isinstance(result, catalog.VendorCreated | catalog.VendorExisting):
        await _finish(ctx, seams, row, draft["category_id"])
        return
    # The periodic run leaves a receipt told GA-619 alone: it is registered by hand, without the RUC.
    await _wait(ctx, row, _NO_RUC)


REASK[_CATEGORY_STEP] = _ask_category
REASK[_NAME_STEP] = _ask_name


# --- The end of the question ---


async def _still_asked(
    ctx: ModuleContext, seams: Seams, msg: InboundMessage, draft: Draft, *, lock: bool = True
) -> Captured | None:
    """Return the draft's receipt, its row locked, while this person is still asked the draft's line.

    Else the question is over and None is returned: GA-625 when the receipt looks for another payment,
    GA-626 when Gastos has it, and the home when the receipt is gone or is now asked to someone else.
    """
    row = await capture_store.get(ctx.conn, draft["invoice_id"], lock=lock)
    if row is None:
        await SCREENS[HOME](ctx, seams, msg, "")
        return None
    asked = row.state == "asked" and row.line is not None and _line_text(row) == draft["line"]
    # The same right as the first buttons: the question may have gone to another person meanwhile.
    if asked and rights.allowed(ctx.areas, "change", person=ctx.person, created_by=row.person):
        return row
    await ctx.close_focus()
    if asked:
        await SCREENS[HOME](ctx, seams, msg, "")
    else:
        await ctx.reply(_TAKEN if row.state in _SEEKING else _ALREADY, kind=row.kind, doc=row.doc)
    return None


async def _finish(ctx: ModuleContext, seams: Seams, row: Captured, category_id: int) -> None:
    """Make the receipt ready, for the person who tapped; its expense is opened after the commit (R-G60).

    That person is told the outcome. A job that fails leaves the receipt ready or opened, and the
    periodic run finishes it.
    """
    ready = replace(row, state="ready", person=ctx.person, category_id=category_id, tapped=True)
    await capture_store.save(ctx.conn, ready)
    ctx.after_commit(_open_job(seams.env(ctx.timezone), row.invoice_id))
    await _close_flow(ctx, row.invoice_id)


def _open_job(env: ExpensesEnv, invoice_id: int) -> Job:
    """Return the after-commit job that opens the ready receipt of ``invoice_id``."""

    async def job(task: TaskContext) -> None:
        try:
            await capture_open.open_ready(env, task, invoice_id)
        except (StorageUnavailable, capture_open.LineTaken) as err:
            logger.warning(
                "captured receipt %s left for the periodic run (%s)", invoice_id, type(err).__name__
            )

    return job


async def _wait(ctx: ModuleContext, row: Captured, text_id: str) -> None:
    """Set the receipt waiting with no line and answer the tap with ``text_id``, the last text told."""
    await capture_store.save(ctx.conn, replace(row, state="waiting", line=None, tapped=False, told=text_id))
    await ctx.reply(text_id, kind=row.kind, doc=row.doc, issuer=row.issuer_name or row.ruc)
    await _close_flow(ctx, row.invoice_id)


async def _close_flow(ctx: ModuleContext, invoice_id: int) -> None:
    """Close the person's focus when it is this receipt's question; another flow of theirs stays open."""
    if _flow_receipt(ctx) == invoice_id:
        await ctx.close_focus()


def _flow_receipt(ctx: ModuleContext) -> int | None:
    """Return the receipt whose category or name the person's focus is asking, or None."""
    focus = ctx.focus
    if focus is None or focus.module != ctx.module.name or focus.state.get("flow") != _FLOW:
        return None
    found = focus.state.get("invoice_id")
    return found if isinstance(found, int) else None


def _line_text(row: Captured) -> str:
    """Return the ``CODE:YYYY-MM:NN`` of the line the receipt holds."""
    if row.line is None:
        raise ValueError(f"receipt {row.invoice_id} holds no bank line")
    return reconcile.line_key(*row.line)
