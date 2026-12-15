"""What other modules may ask of results (design R-K2): who sees it and the button that opens it."""

from invoicebot.channels.base import Button
from invoicebot.kernel.registry import ModuleContext
from invoicebot.modules.results import ids
from invoicebot.modules.results.screens import button


def sees_results(ctx: ModuleContext) -> bool:
    """Only the owner sees results (R-W2)."""
    return ctx.role == "owner"


def card_button(ctx: ModuleContext, quote_id: int, title: str) -> Button | None:
    """The button that opens one container's result, or None where it must not show (R-W1, R-W2)."""
    if not ctx.module_on(ids.NAME) or not sees_results(ctx):
        return None
    return button("card", title, quote_id)
