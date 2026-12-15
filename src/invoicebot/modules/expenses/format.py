"""The pieces of the expense screens: the values the ``GA-`` texts and titles are filled with (spec §4)."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from decimal import Decimal

from invoicebot.kernel.report_format import DEFAULT_DATE_FORMAT
from invoicebot.modules.expenses import names
from invoicebot.modules.expenses.records import Expense, Payment
from invoicebot.modules.expenses.settings import Account
from invoicebot.modules.expenses.texts_es import PIECES

_TITLE_MAX = 20
_ACCOUNT_NAME_MAX = 14
_INVOICE = "factura"  # the name ``changes.lacking`` gives a missing invoice
#: The names ``changes.lacking`` gives that are words of ours; any other is a label a person typed.
_DOCUMENT_WORDS = {_INVOICE: "doc_invoice", "guía": "doc_guia", "cotización": "doc_quote"}


def cut(text: str, limit: int = _TITLE_MAX) -> str:
    """Return ``text`` cut to ``limit`` characters, the most a button or row title holds."""
    return text[:limit].rstrip()


#: Marks money that came back among the payments (R-Q16).
_BACK = "−"


def payment_state(
    paid: Decimal, currency: str, invoice_total: Decimal | None, texts: Mapping[str, str]
) -> str:
    """Return what the payments amount to against the invoice (R-G14), in the catalog's words."""
    if invoice_total is None:
        return texts[PIECES["paid_sum"]].format(amount=names.money(paid, currency))
    if paid < invoice_total:
        return texts[PIECES["paid_part"]]
    return texts[PIECES["paid_full" if paid == invoice_total else "paid_more"]]


def payments_text(
    payments: Sequence[Payment], state: str, texts: Mapping[str, str], date_format: str = DEFAULT_DATE_FORMAT
) -> str:
    """Return GA-009's ``{payments}``: each amount and day, then the payment state, or ``ninguno``."""
    if not payments:
        return texts[PIECES["no_payments"]]
    entries = ", ".join(
        f"{_BACK if p.direction == 'in' else ''}{names.money(p.amount, p.currency)}"
        f" · {p.paid_on.strftime(date_format)}"
        for p in payments
    )
    return texts[PIECES["payments_state"]].format(payments=entries, state=state)


def invoice_text(expense: Expense, texts: Mapping[str, str]) -> str:
    """Return GA-009's ``{invoice}``: the document and its total, ``falta`` or ``sin factura``."""
    if expense.invoice_state == "missing":
        return texts[PIECES["invoice_missing"]]
    if expense.invoice_state == "not_applicable":
        return texts[PIECES["invoice_not_applicable"]]
    parts = [expense.invoice_doc or ""]
    if expense.invoice_total is not None and expense.invoice_currency is not None:
        parts.append(names.money(expense.invoice_total, expense.invoice_currency))
    return " · ".join(parts)


def document_word(name: str, texts: Mapping[str, str]) -> str:
    """Return what to call a missing document now (R-A3)."""
    return texts[PIECES[_DOCUMENT_WORDS[name]]] if name in _DOCUMENT_WORDS else name


def missing_text(missing: Sequence[str], texts: Mapping[str, str]) -> str:
    """Return GA-009's ``{missing}``; the invoice is left out, since its own line already says it."""
    documents = [name for name in missing if name != _INVOICE]
    if not documents:
        return ""
    return "\n" + texts[PIECES["missing"]].format(
        documents=", ".join(document_word(name, texts) for name in documents)
    )


def account_title(account: Account) -> str:
    """Return an account's row title, ``Banco A · PEN``, at most 20 characters."""
    return f"{cut(account.name, _ACCOUNT_NAME_MAX)} · {account.currency}"


def record_name(number: str, texts: Mapping[str, str]) -> str:
    """Return how the file question names an expense: ``el gasto G-2026-11-14``."""
    return texts[PIECES["record"]].format(number=number)
