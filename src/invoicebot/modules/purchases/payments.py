"""A supplier payment written once: the expense it opens or feeds, and the purchase's own row (R-Q65)."""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal

from invoicebot.kernel.registry import ModuleContext
from invoicebot.modules.catalog import api as catalog_api
from invoicebot.modules.expenses import api as expenses_api
from invoicebot.modules.purchases import records
from invoicebot.modules.purchases.audit import By


@dataclass(frozen=True, slots=True)
class Paid:
    """What a person said they paid: ``amount`` credits the request, the account pays its own currency."""

    amount: Decimal
    account: expenses_api.Account
    account_amount: Decimal
    proof: bytes
    ext: str


class ExpenseCancelled(Exception):
    """The request's expense is cancelled, so it takes no more money."""


async def category_of(ctx: ModuleContext, request: records.Request) -> int:
    """The category of the first line's product in the final version (R-Q65).

    Raises:
        ValueError: the request has no ordered line with a product in the catalog.
    """
    version = await records.shown_version(ctx.conn, request)
    for line in [] if version is None else await records.version_lines(ctx.conn, version.id):
        if product := await catalog_api.get_product(ctx.conn, ctx.areas, line.product_id):
            return product.category_id
    raise ValueError(f"request {request.id} has no product to take a category from")


async def open_expense(
    ctx: ModuleContext,
    env: expenses_api.ExpensesEnv,
    request: records.Request,
    payment: expenses_api.NewPayment | None = None,
    proof: bytes | None = None,
) -> tuple[int, expenses_api.StagedFile | None]:
    """Open the request's expense, with its first payment or with none (R-G4, R-Q65).

    The caller holds the request's lock and has seen it has no expense.

    Raises:
        ExpensesDenied: this person may not open expenses.
        StorageUnavailable: Drive cannot be read; nothing is written.
    """
    supplier = await catalog_api.get_supplier(ctx.conn, ctx.areas, request.supplier_id)
    if supplier is None:
        raise ValueError(f"request {request.id} has no supplier")
    expense, staged = await expenses_api.create_expense(
        ctx.conn,
        ctx.areas,
        env,
        person=ctx.person,
        opened_at=ctx.now,
        party_id=request.supplier_id,
        short_name=expenses_api.short_name(supplier.short_name),
        category_id=await category_of(ctx, request),
        payment=payment,
        proof=proof,
        now=ctx.now,
    )
    await records.set_expense(ctx.conn, By(ctx.person, ctx.now), request, expense.id)
    return expense.id, staged


async def record(
    ctx: ModuleContext, env: expenses_api.ExpensesEnv, request: records.Request, paid: Paid
) -> expenses_api.PaymentShown:
    """Write the payment in the expense and on the purchase, in the caller's transaction (R-Q65).

    The caller holds the request's lock. The proof is staged before the commit and filed after it.

    Raises:
        ExpenseCancelled: the request's expense is cancelled.
        ExpensesDenied: this person may not change the expense.
        StorageUnavailable: Drive cannot be read; nothing is written.
    """
    paid_on = ctx.now.astimezone(env.tz).date()
    payment = expenses_api.NewPayment(
        paid.account_amount, paid.account.currency, paid_on, paid.account, paid.ext
    )
    if request.expense_id is None:
        expense_id, staged = await open_expense(ctx, env, request, payment, paid.proof)
        added = None
    else:
        expense_id = request.expense_id
        if (await expenses_api.shown(ctx.conn, expense_id)).cancelled:
            raise ExpenseCancelled(request.number)
        try:
            added, staged = await expenses_api.add_payment(
                ctx.conn,
                ctx.areas,
                env,
                person=ctx.person,
                expense_id=expense_id,
                payment=payment,
                proof=paid.proof,
                now=ctx.now,
            )
        except expenses_api.ExpenseMoved as err:
            raise ExpenseCancelled(request.number) from err
    said = await expenses_api.shown(ctx.conn, expense_id, added)
    row = records.Payment(paid.amount, paid_on, paid.account.code, paid.account_amount, said.payment_id)
    await records.add_payment(ctx.conn, By(ctx.person, ctx.now), request, row)
    await expenses_api.settle(ctx, env, expense_id, staged)
    return said


async def refund(
    ctx: ModuleContext, env: expenses_api.ExpensesEnv, request: records.Request, paid: Paid
) -> expenses_api.PaymentShown:
    """Write money that came back on the expense and on the purchase, in one transaction (R-Q70).

    The caller holds the request's lock and has seen that money was paid on it.

    Raises:
        ExpenseCancelled: the request's expense is cancelled.
        ExpensesDenied: this person may not change the expense.
        StorageUnavailable: Drive cannot be read; nothing is written.
        ValueError: the request has no expense.
    """
    if (expense_id := request.expense_id) is None:
        raise ValueError(f"request {request.id} has no expense to return money to")
    if (await expenses_api.shown(ctx.conn, expense_id)).cancelled:
        raise ExpenseCancelled(request.number)
    paid_on = ctx.now.astimezone(env.tz).date()
    payment = expenses_api.NewPayment(
        paid.account_amount, paid.account.currency, paid_on, paid.account, paid.ext
    )
    try:
        added, staged = await expenses_api.add_refund(
            ctx.conn,
            ctx.areas,
            env,
            person=ctx.person,
            expense_id=expense_id,
            payment=payment,
            proof=paid.proof,
            now=ctx.now,
        )
    except expenses_api.ExpenseMoved as err:
        raise ExpenseCancelled(request.number) from err
    said = await expenses_api.shown(ctx.conn, expense_id, added)
    row = records.Payment(
        paid.amount, paid_on, paid.account.code, paid.account_amount, said.payment_id, direction="in"
    )
    await records.add_payment(ctx.conn, By(ctx.person, ctx.now), request, row)
    await expenses_api.settle(ctx, env, expense_id, staged)
    return said
