"""The file question (R-G26, D1-D3): what to do with a file a person sends at a step that takes none.

The kernel keeps the pending file in the focus state under ``k_file`` and asks. A press of "Adjuntar" hands
the stored message to the module at its attach step; "Descartar" forgets it. Capture is touched
only when the focus ended as the front door chose to ask (R-K47).
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from psycopg import AsyncConnection

from invoicebot.channels.base import Button, InboundMessage
from invoicebot.kernel.context import KernelContext, capture_copy, fit, fit_buttons, heading
from invoicebot.kernel.registry import (
    K_FILE,
    PRESS_ATTACH,
    PRESS_CAPTURE,
    PRESS_DROP,
    FileSteps,
    Focus,
)
from invoicebot.kernel.texts_es import (
    BUTTON_ATTACH,
    BUTTON_ATTACH_HERE,
    BUTTON_DISCARD,
    BUTTON_IS_INVOICE,
    FILE_OTHER,
    FILE_PHOTO,
)
from invoicebot.pipeline.outgoing import Addressee, queue_message

KERNEL_PRESSES = frozenset({PRESS_ATTACH, PRESS_CAPTURE, PRESS_DROP})

_QUESTION = "K-010"
_QUESTION_WITH_RECORD = "K-011"
_PENDING_SQL = "SELECT payload_json FROM messages WHERE channel = %s AND external_id = %s"


async def ask(ctx: KernelContext, msg: InboundMessage, files: FileSteps) -> None:
    """Remember ``msg`` as the pending file and ask what to do with it (R-G26)."""
    if ctx.focus is None:
        # R-K47: the sweep closed the focus after the front door chose to ask; the file is a fresh start.
        if ctx.services.capture is not None and not ctx.services.db_senders.is_db(ctx.person):
            await ctx.services.capture(ctx.conn, capture_copy(msg))  # D4: the stored message is a duplicate
        return
    record = files.record(ctx.focus)
    pending = {"channel": msg.channel, "external_id": msg.external_id, "record": record}
    await ctx.set_focus(ctx.focus.step, {**ctx.focus.state, K_FILE: pending})
    shown = record if record is None or files.named is None else files.named(record, ctx.texts)
    is_db = ctx.services.db_senders.is_db(ctx.person)
    text_id = _QUESTION_WITH_RECORD if record is not None and is_db else _QUESTION
    kind = ctx.texts[FILE_PHOTO if msg.attachments and msg.attachments[0].kind == "photo" else FILE_OTHER]
    text = ctx.texts[text_id].format(area=heading(ctx.module.area), file=kind, record=shown)
    buttons = fit_buttons(answer_buttons(ctx.texts, has_record=record is not None, is_db=is_db))
    await queue_message(
        ctx.conn,
        Addressee(ctx.channel, ctx.person),
        fit(f"{heading(ctx.module.area)}\n{text}", buttons),
        rule_id=text_id,
        buttons=buttons,
    )


def answer_buttons(texts: Mapping[str, str], *, has_record: bool, is_db: bool) -> tuple[Button, ...]:
    """The answers offered: a database person never gets "Es una factura" (D2)."""
    if has_record and is_db:
        return (
            Button(id=PRESS_ATTACH, title=texts[BUTTON_ATTACH]),
            Button(id=PRESS_DROP, title=texts[BUTTON_DISCARD]),
        )
    if has_record:
        return (
            Button(id=PRESS_ATTACH, title=texts[BUTTON_ATTACH_HERE]),
            Button(id=PRESS_CAPTURE, title=texts[BUTTON_IS_INVOICE]),
        )
    if is_db:
        return (Button(id=PRESS_DROP, title=texts[BUTTON_DISCARD]),)
    return (
        Button(id=PRESS_CAPTURE, title=texts[BUTTON_IS_INVOICE]),
        Button(id=PRESS_DROP, title=texts[BUTTON_DISCARD]),
    )


def sent_elsewhere(focus: Focus | None, files: FileSteps) -> bool:
    """Say whether the pending file was sent at another record than the focus's, or at none (R-G26)."""
    if focus is None or K_FILE not in focus.state:
        return False
    record = focus.state[K_FILE].get("record")  # a file kept by "Es una factura" alone has none
    return record is None or record != files.record(focus)


async def take_pending(ctx: KernelContext) -> InboundMessage | None:
    """Remove ``k_file`` from the focus and return the stored message it names, or None when nothing waits."""
    focus = ctx.focus
    if focus is None or K_FILE not in focus.state:
        return None
    pending = focus.state[K_FILE]
    state = {key: value for key, value in focus.state.items() if key != K_FILE}
    ctx.focus = Focus(focus.module, focus.step, state, focus.last_activity_at)
    await ctx.set_focus(focus.step, state)
    return await stored_message(ctx.conn, pending)


async def stored_message(conn: AsyncConnection[Any], pending: Mapping[str, Any]) -> InboundMessage | None:
    """Return the stored message a pending file names, or None when it is gone."""
    cur = await conn.execute(_PENDING_SQL, (pending["channel"], pending["external_id"]))
    row = await cur.fetchone()
    return None if row is None else InboundMessage.model_validate(row[0])
