"""The hook for the company mail that nobody else takes (inbox spec R-I2, E-D640)."""

from __future__ import annotations

from typing import Any, Protocol, runtime_checkable

from psycopg import AsyncConnection

from invoicebot.kernel.mail import ReadMail
from invoicebot.kernel.registry import TaskContext


@runtime_checkable
class LeftoverKeeper(Protocol):
    """The optional hook of a mail handler, asked after the claimers, or alone when no claimer is asked.

    No claimer is asked for a mail of a registered thread whose module is off. It never sees the
    company's own mail or a delivery report, and everything in ``mail`` that :class:`~ReadMail`
    calls untrusted stays so.
    """

    async def keep(self, task: TaskContext, conn: AsyncConnection[Any], mail: ReadMail) -> bool:
        """Say whether the module kept the message, writing in the caller's transaction only if so."""
        ...
