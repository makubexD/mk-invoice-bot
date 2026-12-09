"""Telling the admin, once per start, what keeps issuing off while a kind is listed (R-E40).

The module still runs: documents already sent are asked about (R-E45), and the manual path stays.
"""

from __future__ import annotations

from dataclasses import dataclass

from invoicebot.kernel.registry import TaskContext


@dataclass(slots=True)
class OffNotice:
    """EM-099 to each admin naming ``reasons``: secret names, ``env: production`` or ``issuer``."""

    admins: tuple[str, ...]
    reasons: tuple[str, ...]
    told: bool = False

    async def tell(self, task: TaskContext) -> None:
        """Queue the notice the first time it runs; the flag is set once the transaction commits."""
        if self.told:
            return
        async with task.transaction() as conn:
            for admin in self.admins:
                await task.notify(conn, admin, "EM-099", missing="\n".join(self.reasons))
        self.told = True
