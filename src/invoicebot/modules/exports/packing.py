"""The packing list's weights: a typed net weight, and the gross spread of the ticket (R-E22, R-E23). Pure."""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Sequence
from decimal import ROUND_HALF_UP, Decimal

from invoicebot.modules.catalog.api import NET_WEIGHT_LIMIT_KG

_CENT = Decimal("0.01")
#: The decimals the weight columns hold.
_TYPED = re.compile(r"([0-9]{1,4}(?:\.[0-9]{1,3})?)(?: ?kg)?")


def typed_net_weight(text: str) -> Decimal | None:
    """The kilograms of one unit a person typed, with a decimal point and with or without "kg", or None."""
    if (found := _TYPED.fullmatch(unicodedata.normalize("NFKC", text).strip().lower())) is None:
        return None
    kg = Decimal(found[1])
    return kg if 0 < kg < NET_WEIGHT_LIMIT_KG else None


def spread(nets: Sequence[Decimal], ticket_kg: Decimal) -> list[Decimal]:
    """Each line's gross weight: its share of the ticket's weight by net weight, in the lines' order.

    A share is ``net * ticket / total net`` rounded half up to 2 decimals; the last line takes the
    difference, so the gross weights add up to ``ticket_kg``.

    Raises:
        ValueError: there is no line, or the net total is not above 0 and at most ``ticket_kg``.
    """
    total = sum(nets, Decimal(0))
    if not 0 < total <= ticket_kg:
        raise ValueError(f"cannot spread {ticket_kg} kg over a net total of {total} kg")
    gross = [(net * ticket_kg / total).quantize(_CENT, rounding=ROUND_HALF_UP) for net in nets[:-1]]
    return [*gross, ticket_kg - sum(gross, Decimal(0))]
