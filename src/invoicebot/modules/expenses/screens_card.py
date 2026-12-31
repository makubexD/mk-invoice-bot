"""Finding an expense and its card: "Pendientes", "Buscar gasto" and GA-009 (R-G3, R-G12, R-G22, R-G23)."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from decimal import Decimal
from typing import Final
from zoneinfo import ZoneInfo

from invoicebot.channels.base import Button, InboundMessage
from invoicebot.kernel.button_ids import number_in
from invoicebot.kernel.registry import Focus, ModuleContext
from invoicebot.kernel.report_format import date_format
from invoicebot.kernel.screens import page_turns
from invoicebot.modules.catalog import api as catalog
from invoicebot.modules.expenses import changes, expenses, names, queries, rights
from invoicebot.modules.expenses.expenses import Conn
from invoicebot.modules.expenses.format import invoice_text, missing_text, payment_state, payments_text
from invoicebot.modules.expenses.records import Document, Expense, Payment
from invoicebot.modules.expenses.screens import PREFIX, SCREENS, Seams, button, screen, step
from invoicebot.modules.expenses.texts_es import PIECES

CARD_STEP: Final = "ficha"
_SEARCH_STEP: Final = "buscar"
_PAGE: Final = 8
_DESCRIPTION_MAX: Final = 72  # what a WhatsApp list row holds (R-G3)
_QUERY_MAX: Final = 60
# shortcut: the payees of a search are taken from the catalog's first hits only; a text that matches
# more records than this is too vague to list anyway.
_PAYEE_HITS: Final = 50
_PAYEE_KINDS: Final = frozenset({"supplier", "vendor"})


def row_id(arg: str) -> int | None:
    return number_in(arg)


def _back(texts: Mapping[str, str]) -> Button:
    return button("home", texts[PIECES["back"]])


async def _list(ctx: ModuleContext, found: Sequence[queries.PendingRow], start: int, name: str) -> None:
    """GA-034 with a row per expense; ``name`` carries "Más" and "Volver" back to offset 0 (R-K45).

    Page 1's "Volver" opens the menu instead (R-K46).
    """
    rows = [
        Button(
            id=f"{PREFIX}card_{row.expense_id}",
            title=row.number,
            description=row.short_name[:_DESCRIPTION_MAX],
        )
        for row in found[:_PAGE]
    ]
    turns = page_turns(
        start,
        len(found) > _PAGE,
        button(f"{name}_{start + _PAGE}", ctx.texts[PIECES["more"]]),
        button(f"{name}_0", ctx.texts[PIECES["back"]]),
    )
    menu = (_back(ctx.texts),) if start == 0 else ()
    await ctx.reply("GA-034", buttons=(*rows, *turns, *menu))


@screen("pending")
async def _pending(ctx: ModuleContext, _seams: Seams, _msg: InboundMessage, arg: str) -> None:
    offset = row_id(arg) or 0
    scope = await queries.scope(ctx.conn, ctx.person, ctx.areas)
    found = await queries.pending(ctx.conn, scope, offset=offset, limit=_PAGE + 1)
    await ctx.set_focus("home", {})
    if not found:
        await ctx.reply("GA-035", buttons=(_back(ctx.texts),))
        return
    await _list(ctx, found, offset, "pending")


@screen("search")
async def _ask_search(ctx: ModuleContext, _seams: Seams, _msg: InboundMessage, _arg: str) -> None:
    await ctx.set_focus(_SEARCH_STEP, {})
    await ctx.reply("GA-033", buttons=(_back(ctx.texts),))


@step(_SEARCH_STEP)
async def _searched(ctx: ModuleContext, _seams: Seams, _msg: InboundMessage, text: str) -> None:
    """Open the expense of a typed number, else list the matching payees' expenses (R-G22)."""
    query = text[:_QUERY_MAX].strip()
    if not query:
        await ctx.reply("GA-033", buttons=(_back(ctx.texts),))
        return
    parts = names.number_query(query, ctx.now.astimezone(ZoneInfo(ctx.timezone)).date())
    expense = None if parts is None else await expenses.by_number(ctx.conn, *parts)
    if expense is None:  # no such number: it may be part of a payee's name ("Tienda 24")
        await _results(ctx, query, 0)
        return
    await show_card(ctx, expense.id, query)


@screen("found")
async def _more_results(ctx: ModuleContext, seams: Seams, msg: InboundMessage, arg: str) -> None:
    offset = row_id(arg)
    if offset is None or ctx.focus is None or ctx.focus.step != _SEARCH_STEP or "q" not in ctx.focus.state:
        await SCREENS["home"](ctx, seams, msg, "")
        return
    await _results(ctx, ctx.focus.state["q"], offset)


async def _results(ctx: ModuleContext, query: str, offset: int) -> None:
    hits = await catalog.search(ctx.conn, ctx.areas, query, limit=_PAYEE_HITS)
    parties = [hit.id for hit in hits if hit.kind in _PAYEE_KINDS]
    scope = await queries.scope(ctx.conn, ctx.person, ctx.areas)
    found = await queries.of_parties(ctx.conn, scope, parties, offset=offset, limit=_PAGE + 1)
    await ctx.set_focus(_SEARCH_STEP, {"q": query})
    if not found:
        await ctx.reply("GA-017", buttons=(_back(ctx.texts),), text=query)
        return
    await _list(ctx, found, offset, "found")


@screen("card")
async def _picked(ctx: ModuleContext, _seams: Seams, _msg: InboundMessage, arg: str) -> None:
    await show_card(ctx, row_id(arg), arg[:_QUERY_MAX])


async def show_card(
    ctx: ModuleContext, expense_id: int | None, asked: str, *, every_action: bool = False
) -> None:
    """Show the card; an expense the person may not see answers like one that does not exist.

    A complete card offers "Más opciones" and "Volver" only, unless ``every_action`` (R-G12).
    """
    scope = await queries.scope(ctx.conn, ctx.person, ctx.areas)
    expense = None if expense_id is None else await queries.visible(ctx.conn, scope, expense_id)
    if expense is None:
        await ctx.reply("GA-017", buttons=(_back(ctx.texts),), text=asked)
        return
    paid = await expenses.payments(ctx.conn, expense.id)
    vendor, category = await queries.labels(ctx.conn, expense)
    documents = await expenses.documents(ctx.conn, expense.id)
    await ctx.set_focus(CARD_STEP, {"expense_id": expense.id, "number": expense.number})
    refundable = await changes.paid_over(ctx.conn, expense) is not None
    buttons = _actions(
        ctx, expense, scope, paid, expected=bool(changes.waiting(documents)), refundable=refundable
    )
    if not every_action and await card_is_complete(ctx, expense, documents):
        buttons = _short(ctx, expense, buttons)
    payments = payments_text(paid, await _state(ctx, expense), ctx.texts, date_format(ctx.settings))
    kept = await _joined_into(ctx, expense)
    if kept is not None:
        closed = ctx.texts[PIECES["cancelled"]]
        line = ctx.texts[PIECES["joined_line"]].format(kept=kept.number)
        await ctx.reply(
            "GA-706",
            buttons=buttons,
            record=expense.number,
            vendor=vendor,
            category=category,
            payments=payments,
            missing=f"\n{closed}\n{line}",
        )
        return
    await ctx.reply(
        "GA-009",
        buttons=buttons,
        record=expense.number,
        vendor=vendor,
        category=category,
        payments=payments,
        invoice=invoice_text(expense, ctx.texts),
        missing=await _tail(ctx, expense, documents),
    )


async def _tail(ctx: ModuleContext, expense: Expense, documents: Sequence[Document]) -> str:
    """Return the card's last lines: ``Anulado``, what is missing, or that nothing is left (R-G12)."""
    if expense.state == "cancelled":
        return "\n" + ctx.texts[PIECES["cancelled"]]
    lacking = changes.lacking(expense, documents)
    if lacking:
        return missing_text(lacking, ctx.texts)
    if await card_is_complete(ctx, expense, documents):
        return "\n" + ctx.texts[PIECES["complete"]]
    return ""


async def card_is_complete(ctx: ModuleContext, expense: Expense, documents: Sequence[Document]) -> bool:
    """Say whether the card ends with GA-711: open, nothing lacking and the payments settle it (R-G12)."""
    if expense.state == "cancelled" or changes.lacking(expense, documents):
        return False
    return await settled(ctx.conn, expense)


async def is_complete(conn: Conn, focus: Focus) -> bool:
    """Say whether the open card is of an expense with nothing lacking and settled (GA-711, R-G26)."""
    number = focus.state.get("expense_id")
    if focus.step != CARD_STEP or number is None:
        return False
    expense = await expenses.get(conn, int(number))
    if expense is None or expense.state == "cancelled":
        return False
    if changes.lacking(expense, await expenses.documents(conn, expense.id)):
        return False  # the same two tests as the card's last line (_tail)
    return await settled(conn, expense)


async def settled(conn: Conn, expense: Expense) -> bool:
    """Say whether payments settle the expense: the invoice total paid (R-G14), else net money out."""
    sums = await changes.paid(conn, expense.id)
    if expense.invoice_state == "not_applicable":
        amounts = [amount for amount in sums.values() if amount]
        return bool(amounts) and all(amount > 0 for amount in amounts)
    total, currency = expense.invoice_total, expense.invoice_currency
    if total is None or currency is None or set(sums) != {currency}:
        return False
    return sums[currency] - (expense.tip or Decimal(0)) == total


async def _joined_into(ctx: ModuleContext, expense: Expense) -> Expense | None:
    """The expense a closed one was joined into (R-G74), or None."""
    if expense.state != "cancelled":
        return None
    kept_id = await expenses.joined_into(ctx.conn, expense.id)
    return None if kept_id is None else await expenses.get(ctx.conn, kept_id)


async def _state(ctx: ModuleContext, expense: Expense) -> str:
    """Return R-G14's payment state; payments in another currency than the invoice's are only added up.

    A confirmed tip is left out of what is compared with the invoice (R-G59).
    """
    sums: dict[str, Decimal] = await changes.paid(ctx.conn, expense.id)
    total, currency = expense.invoice_total, expense.invoice_currency
    if total is not None and currency is not None and set(sums) == {currency}:
        return payment_state(sums[currency] - (expense.tip or Decimal(0)), currency, total, ctx.texts)
    return ", ".join(payment_state(amount, code, None, ctx.texts) for code, amount in sorted(sums.items()))


def _short(ctx: ModuleContext, expense: Expense, actions: tuple[Button, ...]) -> tuple[Button, ...]:
    """Return a complete card's rows: "Más opciones" when the person has any action, and "Volver"."""
    if len(actions) == 1:
        return actions
    return (button(f"more_{expense.id}", ctx.texts[PIECES["more_options"]]), _back(ctx.texts))


@screen("more")
async def _more_options(ctx: ModuleContext, _seams: Seams, _msg: InboundMessage, arg: str) -> None:
    """The card of a complete expense with every action the person may take (R-G12)."""
    await show_card(ctx, row_id(arg), arg[:_QUERY_MAX], every_action=True)


def may(ctx: ModuleContext, action: rights.Action, expense: Expense, scope: queries.Scope) -> bool:
    """Say whether the person may do ``action`` on an expense of their ``scope`` (R-G23)."""
    return rights.allowed(
        ctx.areas, action, person=ctx.person, created_by=expense.created_by, covered=scope.creators
    )


def _actions(
    ctx: ModuleContext,
    expense: Expense,
    scope: queries.Scope,
    paid: Sequence[Payment],
    *,
    expected: bool,
    refundable: bool = False,
) -> tuple[Button, ...]:
    """Return the card's rows: what the person may still do with this expense (R-G12, R-G23)."""

    offered = (
        ("pay", "add_payment", may(ctx, "change", expense, scope)),
        ("refund", "add_refund", may(ctx, "change", expense, scope) and refundable),
        ("attach", "attach", may(ctx, "change", expense, scope)),
        ("recat", "change_category", may(ctx, "change_category", expense, scope)),
        ("noinv", "no_invoice", may(ctx, "change", expense, scope) and expense.invoice_state == "missing"),
        ("join", "join", may(ctx, "cancel", expense, scope)),
        ("void", "cancel", may(ctx, "cancel", expense, scope) and not paid),
        ("expect", "missing_document", may(ctx, "change", expense, scope)),
        ("unexpect", "no_longer_missing", may(ctx, "change", expense, scope) and expected),
    )
    open_ = expense.state != "cancelled"
    rows = [
        button(f"{name}_{expense.id}", ctx.texts[PIECES[title]])
        for name, title, shown in offered
        if shown and open_
    ]
    return (*rows, _back(ctx.texts))
