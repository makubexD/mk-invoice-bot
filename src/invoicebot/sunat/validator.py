"""The port that asks SUNAT whether a reading's document exists (R-4.4)."""

from typing import Protocol

from invoicebot.extract.fields import Reading
from invoicebot.store.invoices import CpStatus


class Validator(Protocol):
    """Ask SUNAT about one reading.

    An implementer never raises for a failed check (the job queue must not retry and pay
    again) and returns ``None`` when there is no usable answer. Cancellation passes through.
    """

    async def check(self, reading: Reading) -> CpStatus | None:
        """Return what SUNAT says about ``reading``'s document, or ``None`` when it did not say."""
        ...
