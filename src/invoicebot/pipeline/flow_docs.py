"""The seam through which capture reads a flow's documents as the owner chose them (Q48).

App wiring passes a :data:`FlowResolver` that overlays the saved choice; without one, a flow is
what ``config.yaml`` says. ``pipeline/`` knows nothing of where the choice is kept.
"""

import time
from collections.abc import Awaitable, Callable
from typing import Any

from psycopg import AsyncConnection

from invoicebot.config.models import PERUNIO_FETCHER, Flow
from invoicebot.store.fetch_attempts import perunio_tries
from invoicebot.store.flow_b import (
    PERUNIO_CHOSEN,
    PERUNIO_INFLIGHT,
    PERUNIO_TRIED,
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


async def _sunat_accepted(conn: AsyncConnection[Any], invoice_id: int) -> bool:
    """Return whether SUNAT answered code 1 for the invoice, the one case Perunio may be called (D250)."""
    answer = await sunat_answer(conn, invoice_id)
    return accepted(None if answer is None else answer[0])


async def perunio_offerable(conn: AsyncConnection[Any], invoice_id: int) -> bool:
    """Return whether the sender may still choose Perunio for the XML (BR-F32, D261).

    Their digital PDF is in hand, SUNAT answered code 1 and the choice was not made yet or spent.
    """
    if not await holds_digital_pdf(conn, invoice_id):
        return False
    data = await load_flow_data(conn, invoice_id)
    if data.get(PERUNIO_CHOSEN) or data.get(PERUNIO_TRIED):
        return False
    return await _sunat_accepted(conn, invoice_id)


async def perunio_unconfirmed(conn: AsyncConnection[Any], invoice_id: int) -> bool:
    """Return whether a Perunio try ended ``missing_docs`` (maybe charged) and may be pressed again (R-S5).

    The one source for the retry line, the [Probar con Perunio] button and the press, in any round:
    the invoice's attempts, where a later ``not_found`` or ``timeout`` does not hide it. A press needs
    SUNAT's code 1 here as everywhere else (D250).
    """
    unconfirmed, _ = await perunio_tries(conn, invoice_id)
    return unconfirmed and await _sunat_accepted(conn, invoice_id)


async def perunio_retryable(conn: AsyncConnection[Any], invoice_id: int) -> bool:
    """Return whether the last Perunio try ended unconfirmed, so the sender may press once more (R-S5).

    The first try may have been charged, so the press is never silent: the message says so.
    """
    chosen = (await load_flow_data(conn, invoice_id)).get(PERUNIO_CHOSEN)
    return not chosen and await perunio_unconfirmed(conn, invoice_id)


async def without_unconfirmed_perunio(conn: AsyncConnection[Any], invoice_id: int, flow: Flow) -> Flow:
    """Return ``flow`` without Perunio in a round that follows an unconfirmed try (R-S5).

    A retry, ``/reprocesar`` or an edit never pays again unsaid: the [Probar con Perunio] press is the
    only way (``with_chosen_perunio`` puts Perunio back for it). A Perunio attempt of this round (it ran
    before this job) keeps the flow as it is.
    """
    unconfirmed, ran_this_round = await perunio_tries(conn, invoice_id)
    if not unconfirmed or ran_this_round:
        return flow
    return flow.model_copy(update={"fetchers": [name for name in flow.fetchers if name != PERUNIO_FETCHER]})


async def perunio_inflight_of_another_job(conn: AsyncConnection[Any], invoice_id: int, job_id: int) -> bool:
    """Return whether another job's Perunio call is still running: its marker is set and not past ``until``."""
    marker = (await load_flow_data(conn, invoice_id)).get(PERUNIO_INFLIGHT)
    if not isinstance(marker, dict) or marker.get("job") == job_id:
        return False
    return float(marker.get("until", 0)) > time.time()


async def without_inflight_perunio(
    conn: AsyncConnection[Any], invoice_id: int, flow: Flow, job_id: int
) -> Flow:
    """Return ``flow`` without Perunio while another job's Perunio call is still running (R-S5, D268).

    That call may end ``missing_docs`` (charged), so a round that starts meanwhile, a chosen one included,
    must not pay a second one. The job's own marker (a retry after a crash) and an expired one are ignored.
    """
    if not await perunio_inflight_of_another_job(conn, invoice_id, job_id):
        return flow
    return flow.model_copy(update={"fetchers": [name for name in flow.fetchers if name != PERUNIO_FETCHER]})
