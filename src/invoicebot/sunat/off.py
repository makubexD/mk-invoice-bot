"""The ``SunatPort`` of lookups the owner switched off: every call says there is no answer (R-A37).

Not the fake: its "not found" and its fixed rate would pass for SUNAT's own answers.
"""

from datetime import date
from decimal import Decimal

from invoicebot.sunat.port import DocKey, Fetched, SunatDownloadsOff, SunatUnavailable, Taxpayer


class OffPort:
    """Reaches nothing and costs nothing."""

    async def fetch_document(self, key: DocKey, kinds: frozenset[str]) -> Fetched:  # noqa: ARG002  # port signature
        """Refuse as a missing Perunio key does (E-D660)."""
        raise SunatDownloadsOff("SUNAT is switched off")

    async def lookup_ruc(self, ruc: str, conn: object | None = None) -> Taxpayer:  # noqa: ARG002  # port signature
        """Say SUNAT cannot be asked, so the caller offers the typed way (E-D661)."""
        raise SunatUnavailable(None)

    async def exchange_rate(self, day: date) -> Decimal:  # noqa: ARG002  # port signature
        """Say there is no rate."""
        raise SunatUnavailable(None)
