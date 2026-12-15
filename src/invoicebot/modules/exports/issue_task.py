"""The task that sends an attempt to SUNAT, asks about one whose outcome is unknown and records what came
back (R-E43 to R-E45).

A document must never leave twice: the signed XML is stored and the attempt marked ``sent`` in a transaction
that commits before the issuer's ``send`` is called, and no transaction is open during a call. After that,
``send`` is called again only for a person's "Reintentar", with the same stored XML; otherwise SUNAT is only
asked.
"""

from __future__ import annotations

import asyncio
import hashlib
import logging
from dataclasses import replace
from datetime import datetime, timedelta

from invoicebot.kernel import store
from invoicebot.kernel.live_settings import LiveSection
from invoicebot.kernel.log_where import error_where
from invoicebot.kernel.registry import TaskContext
from invoicebot.modules.exports import issue_codec, issue_filed, issue_rules, issues, records
from invoicebot.modules.exports.audit import By, audit_change
from invoicebot.modules.exports.screens import Seams, button
from invoicebot.modules.exports.settings import ExportsSettings
from invoicebot.modules.sales import api as sales_api
from invoicebot.sunat.issue_port import Answer, IssueError, IssueNotSent, Issuer, IssueUnclear, Prepared

#: How often the task runs.
EVERY = timedelta(seconds=30)
#: How long an attempt may wait for the task before it is refused (R-E43).
WAIT_LIMIT = timedelta(minutes=15)
#: How often SUNAT is asked about an unclear or absent attempt (R-E45).
ASK_EVERY = timedelta(minutes=5)
#: Longer than any call the issuer makes: an attempt still ``sent`` this long after its send has no call
#: running any more (R-E45). The real issuer's time-out must stay under it.
CALL_LIMIT = timedelta(minutes=5)
#: SUNAT saying it has no such document this long after the send gets EM-096 (R-E45).
ABSENT_LIMIT = timedelta(minutes=15)
#: SUNAT not answering, or a ticket still processing, this long: EM-096, or unclear (R-E44, R-E45).
SILENCE_LIMIT = timedelta(minutes=30)
#: The text of what an issuer's refusal says, by reason.
_REASONS = {"unavailable": "EM-548", "access": "EM-549", "data": "EM-550"}
_DATA = "data"
logger = logging.getLogger(__name__)
#: Why an attempt given up ended: SUNAT said it has no such document, or it could not say (R-E45).
_NOT_THERE, _UNKNOWN = "EM-551", "EM-552"


async def run(
    task: TaskContext, settings: LiveSection[ExportsSettings], issuer: Issuer | None, seams: Seams
) -> None:
    """Ask about what is unclear, send again what a person asked to, send what waits, then file.

    Asking comes first, so an attempt that turns unclear in this run is first asked in the next one. It
    runs without an issuer too: what cannot be asked is told at once (R-E45).
    """
    await _ask_due(task, seams)
    await _stale(task)
    while await _resend_one(task, seams):
        pass
    while await _one(task, settings.current, issuer):
        pass
    while await issue_filed.file_one(task, seams):
        pass


async def _one(task: TaskContext, settings: ExportsSettings, issuer: Issuer | None) -> bool:
    """Take one waiting attempt and send it; False when none is left.

    With no issuer nothing can leave, so the attempt is ended at once as not sent (R-E43, R-E45).
    """
    async with task.transaction() as conn:
        if (issue := await issues.take_waiting(conn)) is None:
            return False
        operation = await records.get_operation(conn, issue.operation_id, lock=True)
        if operation is None:
            raise RuntimeError("an attempt names an operation that does not exist")
        if issuer is None:
            await _not_sent(task, conn, issue, operation.number, "unavailable")
            return True
        if (reason := await _refusal(task, conn, settings, issue, operation)) is not None:
            await _not_sent(task, conn, issue, operation.number, reason)
            return True
        try:
            document = issue_codec.decode(issue.kind, issue.series, issue.number, issue.data)
            prepared = issuer.prepare(document)
        except IssueNotSent as error:
            await _not_sent(task, conn, issue, operation.number, error.reason)
            return True
        except Exception as error:
            # Left alone it would fail every run and hold up every attempt behind it. "data" is approximate.
            # The class only: the error text can hold the document's values (R-E48, R-9.16).
            logger.error(
                "exports: attempt %s could not be built; ended as not sent",
                issue.id,
                extra={"error_type": type(error).__name__, "where": error_where(error)},
            )
            await _not_sent(task, conn, issue, operation.number, _DATA)
            return True
        sent_at = await issues.mark_sent(conn, issue.id, prepared.xml)
        await audit_change(conn, _by(task), "issue_sent", operation.number, issues.detail(issue))
        number = operation.number
    await _send(task, issuer, replace(issue, sent_at=sent_at), prepared, number, retry=False)
    return True


def _by(task: TaskContext) -> By:
    return By("exports", task.now())


def _prepared(issue: issues.Issue) -> Prepared:
    """The attempt as it was signed and sent: its stored XML, never built again (R-E45, E-D605)."""
    xml = bytes(issue.signed_xml or b"")
    return Prepared(
        doc=issue_filed.doc_of(issue),
        kind=issue.kind,
        environment=issue.environment,
        xml=xml,
        sha256=hashlib.sha256(xml).hexdigest(),
    )


async def _number(conn: issues.Conn, issue: issues.Issue) -> str:
    """The number of the attempt's operation, for the heading and the audit row."""
    operation = await records.get_operation(conn, issue.operation_id)
    if operation is None:
        raise RuntimeError("an attempt names an operation that does not exist")
    return operation.number


async def _refusal(
    task: TaskContext,
    conn: issues.Conn,
    settings: ExportsSettings,
    issue: issues.Issue,
    operation: records.Operation,
) -> str | None:
    """The reason the attempt may not go out now, or None.

    It repeats the checks of R-E41 that can change between the tap and the task: the switch, the environment,
    the operation, the sale, a guide's loading place and an invoice's payment terms. The facts the tap already
    proved (the data, the other documents) are not recomputed.
    """
    if issue.kind not in settings.issuing.kinds or issue.environment != settings.issuing.environment:
        return _DATA
    if operation.state != "open":
        return _DATA
    if issue.kind == "guide" and operation.load_mode == "port":
        return _DATA
    if issue.kind == "invoice" and settings.payment_terms != issue_rules.PAYMENT_TERMS:
        return _DATA
    sale = await sales_api.sale(conn, operation.quote_id)
    if sale is None or sale.state == "cancelled":
        return _DATA
    waited = task.now() - issue.approved_at
    return _DATA if waited > WAIT_LIMIT else None


async def _not_sent(
    task: TaskContext, conn: issues.Conn, issue: issues.Issue, number: str, reason: str
) -> None:
    """End the attempt as ``not_sent`` and tell who approved it (EM-094)."""
    await issues.close(conn, issue.id, "not_sent", reason)
    await audit_change(conn, _by(task), "issue_not_sent", number, issues.detail(issue) | {"reason": reason})
    await task.notify(conn, issue.approved_by, "EM-094", record=number, reason=task.texts[_REASONS[reason]])


async def _send(
    task: TaskContext, issuer: Issuer, issue: issues.Issue, prepared: Prepared, number: str, *, retry: bool
) -> None:
    """Call SUNAT outside any transaction, then record the outcome in one.

    The outcome is dropped when the attempt is no longer this send's: a later run found the call too old
    and made it unclear, and asking goes on from there.
    """
    outcome: Answer | IssueError
    try:
        outcome = await asyncio.to_thread(issuer.send, prepared)
    except (IssueNotSent, IssueUnclear) as error:
        outcome = error
    async with task.transaction() as conn:
        current = await issues.lock(conn, issue.id)
        if current is None or current.state != "sent" or current.sent_at != issue.sent_at:
            return
        await _sent(task, conn, current, number, outcome, retry=retry)


async def _sent(
    task: TaskContext,
    conn: issues.Conn,
    issue: issues.Issue,
    number: str,
    outcome: Answer | IssueError,
    *,
    retry: bool,
) -> None:
    """Record what a send returned or raised."""
    if isinstance(outcome, IssueUnclear):
        await _unclear(task, conn, issue, number, outcome.ticket, duplicate=outcome.duplicate)
    elif isinstance(outcome, IssueNotSent) and retry:
        # The same XML may have left the first time: still unclear, and SUNAT could not be reached.
        await _unclear(task, conn, issue, number, "", duplicate=False)
        await issues.unanswered(conn, issue.id)
    elif isinstance(outcome, IssueNotSent):
        await _not_sent(task, conn, issue, number, outcome.reason)
    elif isinstance(outcome, Answer):
        await _answered(task, conn, issue, number, outcome)


async def _unclear(
    task: TaskContext, conn: issues.Conn, issue: issues.Issue, number: str, ticket: str, *, duplicate: bool
) -> None:
    """The document may have left: ``unclear``, and EM-095 to who approved it."""
    await issues.unclear(conn, issue.id, ticket, duplicate=duplicate)
    await audit_change(conn, _by(task), "issue_unclear", number, issues.detail(issue))
    await task.notify(conn, issue.approved_by, "EM-095", record=number, doc=issue_filed.doc_of(issue))


async def _answered(
    task: TaskContext, conn: issues.Conn, issue: issues.Issue, number: str, answer: Answer
) -> None:
    """Record a returned answer: a ticket waits, an accepted or rejected one is kept for filing (R-E44)."""
    match answer.state:
        case "pending":
            await issues.ticket(conn, issue.id, answer.ticket)
            await audit_change(conn, _by(task), "issue_ticketed", number, issues.detail(issue))
        case "accepted":
            await _accepted(task, conn, issue, number, answer)
        case "rejected":
            await _rejected(task, conn, issue, number, answer)
        case "absent":
            await _unclear(task, conn, issue, number, answer.ticket, duplicate=False)


def _matches(issue: issues.Issue, answer: Answer) -> bool:
    """Whether an acceptance may be filed: never when SUNAT's record differs from the stored XML, and on a
    ``duplicate`` attempt only when it is known to match (R-E44)."""
    return answer.matches is True if issue.duplicate else answer.matches is not False


async def _accepted(
    task: TaskContext, conn: issues.Conn, issue: issues.Issue, number: str, answer: Answer
) -> None:
    """Keep an acceptance for filing; one that may be another document files nothing and tells EM-555."""
    if not _matches(issue, answer):
        await issues.abandon(conn, issue.id, duplicate=True)
        await audit_change(conn, _by(task), "issue_duplicate", number, issues.detail(issue))
        await task.notify(conn, issue.approved_by, "EM-555", record=number, doc=issue_filed.doc_of(issue))
        return
    reply = issues.Reply(answer.code, answer.message, "\n".join(answer.notes) or None, answer.cdr, answer.pdf)
    await issues.answer(conn, issue.id, "accepted", reply)
    await audit_change(conn, _by(task), "issue_accepted", number, issues.detail(issue))


async def _rejected(
    task: TaskContext, conn: issues.Conn, issue: issues.Issue, number: str, answer: Answer
) -> None:
    """Record a rejection and tell who approved it SUNAT's code and text, in one line (EM-093)."""
    await issues.answer(conn, issue.id, "rejected", issues.Reply(answer.code, answer.message))
    await audit_change(conn, _by(task), "issue_rejected", number, issues.detail(issue))
    reason = issue_filed.rejection(answer.code, answer.message)
    await task.notify(
        conn, issue.approved_by, "EM-093", record=number, doc=issue_filed.doc_of(issue), reason=reason
    )


async def _stale(task: TaskContext) -> None:
    """An attempt still ``sent`` after its call can no longer be running is unclear (EM-095)."""
    async with task.transaction() as conn:
        for issue in await issues.stale_sent(conn, CALL_LIMIT):
            await _unclear(task, conn, issue, await _number(conn, issue), "", duplicate=False)


async def _resend_one(task: TaskContext, seams: Seams) -> bool:
    """Send again the stored XML of one attempt a person asked to (R-E45); False when none is left.

    With no issuer of its environment any more it is unclear again, and the asking tells EM-096 at once.
    """
    async with task.transaction() as conn:
        if (issue := await issues.take_retry(conn)) is None:
            return False
        number = await _number(conn, issue)
        if (issuer := seams.issuer_for(issue.environment)) is None or issue.signed_xml is None:
            await _unclear(task, conn, issue, number, "", duplicate=False)
            return True
        sent_at = await issues.mark_sent(conn, issue.id, bytes(issue.signed_xml))
        await audit_change(conn, _by(task), "issue_resent", number, issues.detail(issue))
    await _send(task, issuer, replace(issue, sent_at=sent_at), _prepared(issue), number, retry=True)
    return True


async def _ask_due(task: TaskContext, seams: Seams) -> None:
    """Ask SUNAT about each attempt that is due, one at a time (R-E45)."""
    async with task.transaction() as conn:
        due = await issues.due_to_ask(conn, ASK_EVERY)
    for issue in due:
        await _ask(task, seams, issue)


async def _ask(task: TaskContext, seams: Seams, issue: issues.Issue) -> None:
    """Ask in the attempt's own environment outside any transaction, then record the answer in one.

    The answer is dropped when a tap or another run changed the attempt meanwhile; it is asked again.
    """
    issuer = seams.issuer_for(issue.environment)
    said: Answer | None = None
    if issuer is not None and issue.signed_xml is not None:
        try:
            said = await asyncio.to_thread(issuer.status, _prepared(issue), issue.ticket or "")
        except IssueError as error:
            # The class and place only: the error text can hold the document's values (R-E48, R-9.16).
            logger.warning(
                "exports: attempt %s status not read: %s at %s",
                issue.id,
                type(error).__name__,
                error_where(error),
            )
            said = None
    async with task.transaction() as conn:
        current = await issues.lock(conn, issue.id)
        if current is None or (current.state, current.sent_at) != (issue.state, issue.sent_at):
            return
        number = await _number(conn, current)
        if current.state == "giving_up":
            await _end_giving_up(task, conn, current, number, said)
        elif current.state == "abandoned":
            if said is not None and said.state == "accepted":
                await _accepted(task, conn, current, number, said)
        elif said is None:
            await _unanswered(task, conn, current, number, at_once=issuer is None)
        else:
            await _heard(task, conn, current, number, said)


async def _heard(
    task: TaskContext, conn: issues.Conn, issue: issues.Issue, number: str, said: Answer
) -> None:
    """What SUNAT said of a ticketed, unclear or absent attempt."""
    match said.state:
        case "accepted":
            await _accepted(task, conn, issue, number, said)
        case "rejected":
            await _rejected(task, conn, issue, number, said)
        case "absent":
            await issues.absent(conn, issue.id)
            if issue.state != "absent":  # the answer that changes the state is audited, not each repeat
                await audit_change(conn, _by(task), "issue_absent", number, issues.detail(issue))
            await _warn_after(task, conn, issue, number, issue.sent_at, ABSENT_LIMIT)
        case "pending":
            await issues.heard(conn, issue.id)
            if issue.state == "ticketed":
                await _ticket_waited(task, conn, issue, number)
            else:
                await _warn_after(task, conn, issue, number, issue.unclear_at, SILENCE_LIMIT)


async def _unanswered(
    task: TaskContext, conn: issues.Conn, issue: issues.Issue, number: str, *, at_once: bool
) -> None:
    """SUNAT could not be asked: EM-096 after 30 minutes of that, or at once with no issuer to ask."""
    since = await issues.unanswered(conn, issue.id)
    if issue.state == "ticketed":
        await _ticket_waited(task, conn, issue, number)
    if at_once:
        await _warn(task, conn, issue, number)
    else:
        await _warn_after(task, conn, issue, number, since, SILENCE_LIMIT)


async def _ticket_waited(task: TaskContext, conn: issues.Conn, issue: issues.Issue, number: str) -> None:
    """A ticket with no answer 30 minutes after the send is unclear (R-E44)."""
    if issue.sent_at is not None and await _since(conn, issue.sent_at) >= SILENCE_LIMIT:
        await _unclear(task, conn, issue, number, issue.ticket or "", duplicate=False)


async def _since(conn: issues.Conn, then: datetime) -> timedelta:
    """How long ago ``then`` was, by the database clock."""
    return await store.db_now(conn) - then


async def _warn_after(
    task: TaskContext,
    conn: issues.Conn,
    issue: issues.Issue,
    number: str,
    since: datetime | None,
    limit: timedelta,
) -> None:
    """EM-096 once ``limit`` has passed since ``since``."""
    if since is not None and await _since(conn, since) >= limit:
        await _warn(task, conn, issue, number)


async def _warn(task: TaskContext, conn: issues.Conn, issue: issues.Issue, number: str) -> None:
    """EM-096 with "Reintentar" and "La haré en SOL", once for each send (R-E45)."""
    if issue.warned_at is not None:
        return
    await issues.warned(conn, issue.id)
    buttons = (
        button("issueretry", task.texts["EM-545"], issue.id),
        button("issuesol", task.texts["EM-546"], issue.id),
    )
    doc = issue_filed.doc_of(issue)
    await task.notify(conn, issue.approved_by, "EM-096", record=number, buttons=buttons, doc=doc)


async def _end_giving_up(
    task: TaskContext, conn: issues.Conn, issue: issues.Issue, number: str, said: Answer | None
) -> None:
    """ "La haré en SOL" always leaves its state when asked: filed, rejected, or given up (R-E45)."""
    if said is not None and said.state == "accepted":
        await _accepted(task, conn, issue, number, said)
        return
    if said is not None and said.state == "rejected":
        await _rejected(task, conn, issue, number, said)
        return
    reason = _NOT_THERE if said is not None and said.state == "absent" else _UNKNOWN
    await issues.abandon(conn, issue.id)
    await audit_change(conn, _by(task), "issue_given_up", number, issues.detail(issue) | {"reason": reason})
    await task.notify(conn, issue.approved_by, "EM-094", record=number, reason=task.texts[reason])
