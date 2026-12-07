"""The pieces of the expense screens: the values the ``GA-`` texts and titles are filled with (spec §4)."""

from __future__ import annotations

from collections.abc import Sequence

from invoicebot.modules.expenses import names
from invoicebot.modules.expenses.records import Expense, Payment
from invoicebot.modules.expenses.settings import Account
from invoicebot.modules.expenses.texts_es import PIECES

_TITLE_MAX = 20
_ACCOUNT_NAME_MAX = 14
_INVOICE = "factura"  # the name ``changes.lacking`` gives a missing invoice


def cut(text: str, limit: int = _TITLE_MAX) -> str:
    """Return ``text`` cut to ``limit`` characters, the most a button or row title holds."""
    return text[:limit].rstrip()


def payments_text(payments: Sequence[Payment], state: str) -> str:
    """Return GA-009's ``{payments}``: each amount and day, then the payment state, or ``ninguno``."""
    if not payments:
        return PIECES["no_payments"]
    entries = ", ".join(
        f"{names.money(p.amount, p.currency)} · {names.date_text(p.paid_on)}" for p in payments
    )
    return PIECES["payments_state"].format(payments=entries, state=state)


def invoice_text(expense: Expense) -> str:
    """Return GA-009's ``{invoice}``: the document and its total, ``falta`` or ``sin factura``."""
    if expense.invoice_state == "missing":
        return PIECES["invoice_missing"]
    if expense.invoice_state == "not_applicable":
        return PIECES["invoice_not_applicable"]
    parts = [expense.invoice_doc or ""]
    if expense.invoice_total is not None and expense.invoice_currency is not None:
        parts.append(names.money(expense.invoice_total, expense.invoice_currency))
    return " · ".join(parts)


def missing_text(missing: Sequence[str]) -> str:
    """Return GA-009's ``{missing}``; the invoice is left out, since its own line already says it."""
    documents = [name for name in missing if name != _INVOICE]
    return PIECES["missing"].format(documents=", ".join(documents)) if documents else ""


def account_title(account: Account) -> str:
    """Return an account's row title, ``Banco A · PEN``, at most 20 characters."""
    return f"{cut(account.name, _ACCOUNT_NAME_MAX)} · {account.currency}"


def record_name(number: str) -> str:
    """Return how the file question names an expense: ``el gasto G-2026-11-14``."""
    return PIECES["record"].format(number=number)
