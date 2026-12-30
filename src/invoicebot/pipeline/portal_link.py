"""Choose the link BR-F07 and BR-F13 offer to a portal the bot cannot query (D208)."""

from __future__ import annotations

from collections.abc import Sequence
from decimal import Decimal

from invoicebot.channels.base import Link
from invoicebot.config.models import Portal
from invoicebot.extract.fields import Reading
from invoicebot.fetchers.base import FetchReason
from invoicebot.fetchers.chain import Attempt
from invoicebot.pipeline.manual_message import PORTAL_FETCHER, PORTAL_REASON_RULES
from invoicebot.pipeline.outgoing import safe_links
from invoicebot.rules.messages_es import LINK_OPEN_PORTAL, MESSAGES, TIPO_DESC


def _last_portal_reason(attempts: Sequence[Attempt]) -> FetchReason | None:
    """Return the reason of the last portal attempt, or None when there was none."""
    reasons = [attempt.reason for attempt in attempts if attempt.fetcher == PORTAL_FETCHER]
    return reasons[-1] if reasons else None


def _candidate_urls(reason: FetchReason | None, portal: Portal | None, taught_url: str | None) -> list[str]:
    """Return the URLs D208 (2) may offer for this reason, the preferred one first."""
    if reason in PORTAL_REASON_RULES:  # the portal is known but not queried (D208 (2))
        candidates = [portal.url if portal is not None else None, taught_url]
    elif reason is FetchReason.NO_PORTAL:
        candidates = [taught_url]
    else:
        candidates = []
    return [url for url in candidates if url is not None]


def open_portal_link(
    attempts: Sequence[Attempt], portal: Portal | None, taught_url: str | None
) -> Link | None:
    """Return the "open the portal" link, or None when D208 (2) offers none.

    The portal entry's URL comes first and the approved taught link second; ``Link`` takes
    only a plain https URL (D194), so an http portal falls back to the taught link.
    """
    pairs = [
        (LINK_OPEN_PORTAL, url) for url in _candidate_urls(_last_portal_reason(attempts), portal, taught_url)
    ]
    links = safe_links(pairs)
    return links[0] if links else None


#: BR-F21's separator between the values; a part with a missing value is dropped whole.
_VALUE_SEPARATOR = " · "
#: Where BR-F21's heading ends and its values begin.
_HEADING_END = ": "
_DISPLAY_DATE = "%d/%m/%Y"
_RUC_LENGTH = 11


def _values(reading: Reading) -> dict[str, str | None]:
    """Return the BR-F21 placeholders the reading fills; a value it lacks is None."""
    serie, numero = reading.value("serie"), reading.value("numero")
    tipo = reading.value("tipo")
    fecha, total = reading.fecha(), reading.amount("total")
    buyer = reading.value("num_doc_adq")
    return {
        "ruc_emisor": reading.value("ruc_emisor"),
        # Only a RUC (11 digits) is the buyer's to copy; a boleta's DNI adds nothing.
        "num_doc_adq": buyer
        if buyer is not None and len(buyer) == _RUC_LENGTH and buyer.isascii() and buyer.isdigit()
        else None,
        "tipo_label": None if tipo is None else TIPO_DESC.get(tipo, tipo),
        "serie": serie,
        "numero": numero,
        "fecha": None if fecha is None else fecha.strftime(_DISPLAY_DATE),
        "total": None if total is None else f"{total.quantize(Decimal('0.01'))}",
    }


def copy_values_line(reading: Reading) -> str:
    """Return BR-F21's line with the invoice's values to copy, or "" when none is known (D219)."""
    values = _values(reading)
    heading, _, template = MESSAGES["BR-F21"].partition(_HEADING_END)
    parts = []
    for part in template.split(_VALUE_SEPARATOR):
        fields = [name for name in values if "{" + name + "}" in part]
        if all(values[name] is not None for name in fields):
            parts.append(part.format(**values))
    return f"{heading}{_HEADING_END}{_VALUE_SEPARATOR.join(parts)}" if parts else ""


def with_values_line(text: str, links: Sequence[Link], reading: Reading) -> tuple[str, Sequence[Link]]:
    """Return ``text`` with BR-F21's line after it when a portal link goes with it, and the links (D219)."""
    line = copy_values_line(reading) if links else ""
    return (f"{text}\n{line}" if line else text), links


def portal_offer(
    text: str, attempts: Sequence[Attempt], portal: Portal | None, taught_url: str | None, reading: Reading
) -> tuple[str, Sequence[Link]]:
    """Return ``text`` and the links BR-F07 and BR-F13 offer: the portal link and BR-F21's line (D219)."""
    link = open_portal_link(attempts, portal, taught_url)
    return with_values_line(text, () if link is None else (link,), reading)
