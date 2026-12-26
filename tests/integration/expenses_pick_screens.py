"""Screens the tests register: each opens the draft of a picked line with ``go_on`` (R-G64, R-G65).

A screen's name is registered once, and pytest runs a test file again when another test file imports
it, so they live here: this module is only ever imported as ``integration.expenses_pick_screens``.
"""

from __future__ import annotations

from typing import Any

from invoicebot.channels.base import InboundMessage
from invoicebot.kernel.registry import ModuleContext
from invoicebot.modules.expenses import capture_store, screens_captured
from invoicebot.modules.expenses.screens import Seams, screen
from invoicebot.modules.expenses.screens_proof import new_draft


def _opens_a_pick_draft(*, hand: bool) -> Any:
    """Return a screen that opens the draft of a picked line with ``go_on``, as the list's screens do.

    Its arg is ``<invoice id>_<CODE:YYYY-MM:NN>``. It is registered for the tests only: no text carries
    its button.
    """

    async def opened(ctx: ModuleContext, seams: Seams, _msg: InboundMessage, arg: str) -> None:
        found = screens_captured.ARG.fullmatch(arg)
        assert found is not None
        row = await capture_store.get(ctx.conn, int(found[1]), lock=True)
        assert row is not None
        draft = {**new_draft(screens_captured.FLOW), "invoice_id": row.invoice_id, "pick": found[2]}
        await screens_captured.go_on(ctx, seams, {**draft, "hand": True} if hand else draft, row)

    return opened


screen("testpick")(_opens_a_pick_draft(hand=False))
screen("testhand")(_opens_a_pick_draft(hand=True))
