"""The seam through which capture reads a flow's documents as the owner chose them (Q48).

App wiring passes a :data:`FlowResolver` that overlays the saved choice; without one, a flow is
what ``config.yaml`` says. ``pipeline/`` knows nothing of where the choice is kept.
"""

from collections.abc import Awaitable, Callable
from typing import Any

from psycopg import AsyncConnection

from invoicebot.config.models import PERUNIO_FETCHER, Flow
from invoicebot.store.flow_b import (
    PERUNIO_CHOSEN,
    PERUNIO_TRIED,
    PERUNIO_UNCONFIRMED,
    SENT_PDF_DIGITAL,
    load_flow_data,
)
from invoicebot.store.invoices import get_file_path, sunat_answer
from invoicebot.sunat.verdict import accepted

#: Given a connection, the flow's name and the flow of ``config.yaml``: the flow to use now.
type FlowResolver = Callable[[AsyncConnection[Any], str, Flow], Awaitable[Flow]]


async def as_configured(_conn: AsyncConnection[Any], _flow_name: str, flow: Flow) -> Flow:
    """The default resolver: the flow of ``config.yaml``, unchanged."""
    return flow


async def holds_digital_pdf(conn: AsyncConnection[Any], invoice_id: int) -> bool:
    """Return whether the invoice arrived as a PDF read from its text layer and that PDF is stored (D261)."""
    if not (await load_flow_data(conn, invoice_id)).get(SENT_PDF_DIGITAL):
        return False
    return await get_file_path(conn, invoice_id, "pdf") is not None


async def without_held_pdf(conn: AsyncConnection[Any], invoice_id: int, flow: Flow) -> Flow:
    """Return ``flow`` without the PDF in its required documents when the sender's digital PDF is it (D261).

    The chain then looks only for what is still missing, and no message asks for the PDF again.
    """
    if "pdf" not in flow.required_docs or not await holds_digital_pdf(conn, invoice_id):
        return flow
    return flow.model_copy(update={"required_docs": [kind for kind in flow.required_docs if kind != "pdf"]})


async def with_chosen_perunio(conn: AsyncConnection[Any], invoice_id: int, flow: Flow) -> Flow:
    """Return ``flow`` running Perunio alone when the sender chose it for this invoice (BR-F32, D261).

    The round then asks nothing else again: the mailbox and the portals were already tried.
    """
    if not (await load_flow_data(conn, invoice_id)).get(PERUNIO_CHOSEN):
        return flow
    return flow.model_copy(update={"fetchers": [PERUNIO_FETCHER]})


async def perunio_offerable(conn: AsyncConnection[Any], invoice_id: int) -> bool:
    """Return whether the sender may still choose Perunio for the XML (BR-F32, D261).

    Their digital PDF is in hand, SUNAT answered code 1 and the choice was not made yet or spent.
    """
    if not await holds_digital_pdf(conn, invoice_id):
        return False
    data = await load_flow_data(conn, invoice_id)
    if data.get(PERUNIO_CHOSEN) or data.get(PERUNIO_TRIED):
        return False
    answer = await sunat_answer(conn, invoice_id)
    return accepted(None if answer is None else answer[0])


async def perunio_retryable(conn: AsyncConnection[Any], invoice_id: int) -> bool:
    """Return whether the last Perunio try ended unconfirmed, so the sender may press once more (R-S5).

    The first try may have been charged, so the press is never silent: BR-F07 says so.
    """
    data = await load_flow_data(conn, invoice_id)
    return bool(data.get(PERUNIO_UNCONFIRMED)) and not data.get(PERUNIO_CHOSEN)
