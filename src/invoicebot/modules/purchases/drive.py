"""The Drive folder of a request (R-Q55): the sale's, else one named after the request."""

from __future__ import annotations

import logging
from collections.abc import Callable, Sequence
from contextlib import AbstractAsyncContextManager
from typing import Any

from psycopg import AsyncConnection

from invoicebot.kernel import numbers
from invoicebot.kernel.storage import StorageUnavailable
from invoicebot.modules.purchases import records
from invoicebot.modules.purchases.audit import By
from invoicebot.modules.purchases.screens import Seams

logger = logging.getLogger(__name__)

type Transaction = Callable[[], AbstractAsyncContextManager[AsyncConnection[Any]]]


async def make_folders(
    transaction: Transaction, seams: Seams, by: By, made: Sequence[tuple[records.Request, str]]
) -> None:
    """Give each request with no sale and no folder one in the operations folder, or the one there.

    A sale's request files into the sale's folder, also when that is not made yet (R-Q58).

    ``made`` pairs each request with its supplier's short name. Runs after the requests are
    committed, so Drive is never called inside a transaction.
    """
    for request, supplier in made:
        if request.folder_id or request.from_sale:
            continue
        name = numbers.folder_name(request.number, supplier)
        try:
            folder_id = await seams.folders.ensure_folder(seams.operations_folder_id, name)
        except StorageUnavailable as err:
            # shortcut: nothing retries here; what later files into the request makes its folder.
            logger.warning("a purchase folder was not made", extra={"error_type": type(err).__name__})
            continue
        async with transaction() as conn:
            await records.set_folder(conn, by, request, folder_id)
