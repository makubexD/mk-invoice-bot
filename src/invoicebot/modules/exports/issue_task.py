"""The task that sends a ``waiting`` attempt to SUNAT and records what came back (R-E43).

A document must never leave twice: the signed XML is stored and the attempt marked ``sent`` in a transaction
that commits before the issuer's ``send`` is called, and no transaction is open during the call.
"""

from __future__ import annotations

import asyncio
from datetime import timedelta

from invoicebot.kernel.live_settings import LiveSection
from invoicebot.kernel.registry import TaskContext
from invoicebot.modules.exports import issue_codec, issue_filed, issues, records
from invoicebot.modules.exports.audit import By, audit_change
from invoicebot.modules.exports.screens import Seams
from invoicebot.modules.exports.settings import ExportsSettings
from invoicebot.modules.sales import api as sales_api
from invoicebot.sunat.issue_port import Answer, IssueNotSent, Issuer, IssueUnclear, Prepared

#: How often the task runs.
EVERY = timedelta(seconds=30)
#: How long an attempt may wait for the task before it is refused (R-E43).
WAIT_LIMIT = timedelta(minutes=15)
#: The text of what an issuer's refusal says, by reason.
_REASONS = {"unavailable": "EM-548", "access": "EM-549", "data": "EM-550"}
_DATA = "data"


async def run(
    task: TaskContext, settings: LiveSection[ExportsSettings], issuer: Issuer | None, seams: Seams
) -> None:
    """Send the waiting attempts, then file what was accepted; without an issuer nothing is sent."""
    if issuer is not None:
        while await _one(task, settings.current, issuer):
            pass
    while await issue_filed.file_one(task, seams):
        pass


async def _one(task: TaskContext, settings: ExportsSettings, issuer: Issuer) -> bool:
    """Take one waiting attempt and send it; False when none is left."""
    async with task.transaction() as conn:
        if (issue := await issues.take_waiting(conn)) is None:
            return False
        operation = await records.get_operation(conn, issue.operation_id, lock=True)
        if operation is None:
            raise RuntimeError("an attempt names an operation that does not exist")
        if (
            reason := await _refusal(task, conn, settings, issue, operation.state, operation.quote_id)
        ) is not None:
            await _not_sent(task, conn, issue, operation.number, reason)
            return True
        document = issue_codec.decode(issue.kind, issue.series, issue.number, issue.data)
        prepared = issuer.prepare(document)
        await issues.mark_sent(conn, issue.id, prepared.xml)
        await audit_change(conn, _by(task), "issue_sent", operation.number, _detail(issue))
        number = operation.number
    await _send(task, issuer, issue, prepared, number)
    return True


def _by(task: TaskContext) -> By:
    return By("exports", task.now())


def _detail(issue: issues.Issue) -> dict[str, str | int]:
    """What an audit row says of an attempt: never the XML."""
    return {
        "kind": issue.kind,
        "environment": issue.environment,
        "series": issue.series,
        "number": issue.number,
    }


async def _refusal(
    task: TaskContext,
    conn: issues.Conn,
    settings: ExportsSettings,
    issue: issues.Issue,
    operation_state: str,
    quote_id: int,
) -> str | None:
    """The reason the attempt may not go out now, or None.

    It repeats the checks of R-E41 that can change between the tap and the task: the switch, the environment,
    the operation and the sale. The facts the tap already proved (the data, the other documents) are not
    recomputed.
    """
    if issue.kind not in settings.issuing.kinds or issue.environment != settings.issuing.environment:
        return _DATA
    if operation_state != "open":
        return _DATA
    sale = await sales_api.sale(conn, quote_id)
    if sale is None or sale.state == "cancelled":
        return _DATA
    waited = task.now() - issue.approved_at
    return _DATA if waited > WAIT_LIMIT else None


async def _not_sent(
    task: TaskContext, conn: issues.Conn, issue: issues.Issue, number: str, reason: str
) -> None:
    """End the attempt as ``not_sent`` and tell who approved it (EM-094)."""
    await issues.close(conn, issue.id, "not_sent", reason)
    await audit_change(conn, _by(task), "issue_not_sent", number, _detail(issue) | {"reason": reason})
    await task.notify(conn, issue.approved_by, "EM-094", record=number, reason=task.texts[_REASONS[reason]])


async def _send(
    task: TaskContext, issuer: Issuer, issue: issues.Issue, prepared: Prepared, number: str
) -> None:
    """Call SUNAT outside any transaction, then record the outcome in one."""
    try:
        answer = await asyncio.to_thread(issuer.send, prepared)
    except IssueNotSent as error:
        async with task.transaction() as conn:
            await _not_sent(task, conn, issue, number, error.reason)
    except IssueUnclear as error:
        async with task.transaction() as conn:
            await _unclear(task, conn, issue, number, error.ticket, duplicate=error.duplicate)
    else:
        async with task.transaction() as conn:
            await _answered(task, conn, issue, number, answer)


async def _unclear(
    task: TaskContext, conn: issues.Conn, issue: issues.Issue, number: str, ticket: str, *, duplicate: bool
) -> None:
    """The document may have left: ``unclear``, and EM-095 to who approved it."""
    await issues.unclear(conn, issue.id, ticket, duplicate=duplicate)
    await audit_change(conn, _by(task), "issue_unclear", number, _detail(issue))
    await task.notify(conn, issue.approved_by, "EM-095", record=number, doc=f"{issue.series}-{issue.number}")


async def _answered(
    task: TaskContext, conn: issues.Conn, issue: issues.Issue, number: str, answer: Answer
) -> None:
    """Record a returned answer: a ticket waits, an accepted or rejected one is kept for filing (R-E44)."""
    match answer.state:
        case "pending":
            await issues.ticket(conn, issue.id, answer.ticket)
            await audit_change(conn, _by(task), "issue_ticketed", number, _detail(issue))
        case "accepted" | "rejected":
            reply = issues.Reply(
                answer.code, answer.message, "\n".join(answer.notes) or None, answer.cdr, answer.pdf
            )
            await issues.answer(conn, issue.id, answer.state, reply)
            await audit_change(conn, _by(task), f"issue_{answer.state}", number, _detail(issue))
            if answer.state == "rejected":
                reason = issue_filed.rejection(answer.code, answer.message)
                await task.notify(
                    conn,
                    issue.approved_by,
                    "EM-093",
                    record=number,
                    doc=issue_filed.doc_of(issue),
                    reason=reason,
                )
        case "absent":
            await _unclear(task, conn, issue, number, answer.ticket, duplicate=False)
