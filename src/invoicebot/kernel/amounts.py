"""How the ERP writes amounts in its chat texts: ``S/ 1,200.00``, ``USD 1,200.00``."""

from decimal import Decimal


def money(amount: Decimal, currency: str) -> str:
    """An amount with its currency, cents shown."""
    mark = "S/" if currency == "PEN" else currency
    return f"{mark} {amount:,.2f}"


def plain(value: Decimal) -> str:
    """A quantity, price or percent without idle zeros."""
    return f"{value.normalize():,f}"
