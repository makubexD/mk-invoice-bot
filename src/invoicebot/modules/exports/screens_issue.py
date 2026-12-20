""" "Emitir": the confirmation of what SUNAT will get, and the tap that spends a number (R-E42, R-E43).

Nothing here calls the issuer's ``send``: the tap stores one ``waiting`` attempt and a later task sends it.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from typing import NamedTuple
from zoneinfo import ZoneInfo

from invoicebot.channels.base import Button, InboundMessage
from invoicebot.kernel.context import fit, heading
from invoicebot.kernel.registry import ModuleContext
from invoicebot.modules.exports import ids, issue_codec, issue_data, issue_rules, issues, records, rights
from invoicebot.modules.exports.audit import By, audit_change
from invoicebot.modules.exports.issue_data import Missing
from invoicebot.modules.exports.issues import Kind
from invoicebot.modules.exports.screens import GATHER, WAIT, Seams, back_button, button, screen
from invoicebot.modules.exports.screens_card import card
from invoicebot.modules.exports.screens_home import home
from invoicebot.modules.exports.screens_place import workable
from invoicebot.modules.exports.settings import SERIES_FIELDS
from invoicebot.modules.sales import api as sales_api
from invoicebot.sunat.issue_port import CreditNote, Guide, Invoice, Issuer

#: A kind as a button carries it: ``credit_note`` holds the ``_`` that splits a button's parts.
_CODES: dict[str, Kind] = {"g": "guide", "i": "invoice", "c": "credit_note"}
_CODE_OF = {kind: code for code, kind in _CODES.items()}
#: The number is taken when the attempt is stored; a document built to be shown or digested has none yet.
_NO_NUMBER = 0
#: The most characters of data one message without buttons carries, under the channels' limit.
_DATA_CHARS = 3500


class _Tap(NamedTuple):
    """What "Emitir ahora" carries: the operation, the kind, the digest and the last attempt shown."""

    operation: str
    kind: Kind
    digest: str
    last: int


@dataclass(frozen=True, slots=True)
class _Draft:
    """What "Emitir" would send now: the document, or what is missing for it."""

    kind: Kind
    series: str
    digest: str
    last: int  # the id of the kind's last attempt on the operation; 0 when none
    document: Guide | Invoice | CreditNote | Missing


def _doc(issue: issues.Issue) -> str:
    return f"{issue.series}-{issue.number}"


async def waits(ctx: ModuleContext, operation: records.Operation, kinds: tuple[str, ...]) -> bool:
    """R-E46's one guard: while an attempt of one of ``kinds`` is unresolved, answer EM-098 and say True.

    The caller then changes nothing. A kind no attempt can be of (a booking) never waits.
    """
    for kind in kinds:
        if (issue := await issues.unresolved(ctx.conn, operation.id, kind)) is not None:
            await ctx.reply("EM-098", record=operation.number, doc=_doc(issue))
            return True
    return False


WAIT["issue"] = waits


def _listed(seams: Seams, kind: Kind) -> Issuer | None:
    """The issuer, when the switch lists ``kind`` (R-E40); None leaves every screen as it was."""
    if seams.issuer is None or kind not in seams.settings.current.issuing.kinds:
        return None
    return seams.issuer


def _reversing(history: Iterable[issues.Issue]) -> set[tuple[str, str]]:
    """The invoices an accepted credit note of the bot reverses, as (environment, document).

    Each environment numbers its series from 1, so a bare document number could name a test and a
    production invoice alike (R-E47).
    """
    return {
        (issue.environment, str(issue.data["invoice_doc"]))
        for issue in history
        if issue.kind == "credit_note" and issue.state == "accepted"
    }


async def _filed(
    ctx: ModuleContext, operation: records.Operation, history: list[issues.Issue]
) -> tuple[issue_rules.Filed, ...]:
    """The documents filed on the operation, and whether the bot issued each (E-D609).

    shortcut: a filed document is the bot's when an accepted attempt of its kind has its number; step 10
    files an issued document under that number.
    """
    accepted = {
        (issue.kind, issue.environment, _doc(issue)): issue for issue in history if issue.state == "accepted"
    }
    reversed_docs = _reversing(history)
    filed = []
    files = await records.files_of(ctx.conn, operation.id)
    for file in files:
        if file.kind not in _CODE_OF:
            continue
        # Both environments number from 1, so a filed document is the production attempt's first.
        own = accepted.get((file.kind, "production", file.doc or "")) or accepted.get(
            (file.kind, "test", file.doc or "")
        )
        done = own is not None and file.kind == "invoice" and (own.environment, _doc(own)) in reversed_docs
        filed.append(issue_rules.Filed(file.kind, own is not None, own.environment if own else None, done))
    # A test document is never filed (R-E47), yet it stands or is reversed like any other (R-E41).
    on_file = {(file.kind, file.doc or "") for file in files}
    for kind, environment, doc in accepted:
        if kind == "invoice" and environment == "test" and (kind, doc) not in on_file:
            filed.append(issue_rules.Filed(kind, True, "test", (environment, doc) in reversed_docs))
    return tuple(filed)


async def _offered(
    ctx: ModuleContext,
    seams: Seams,
    issuer: Issuer,
    operation: records.Operation,
    kind: Kind,
    history: list[issues.Issue],
) -> bool:
    """Whether R-E41 offers ``kind`` on the operation now."""
    settings = seams.settings.current
    sale = await sales_api.sale(ctx.conn, operation.quote_id)
    facts = issue_rules.Facts(
        is_admin=rights.allowed(ctx.areas, "issue"),
        closed=operation.state == "closed",
        cancelled=operation.state == "cancelled",
        sale_cancelled=sale is None or sale.state == "cancelled",
        kinds=frozenset(settings.issuing.kinds),
        environment=settings.issuing.environment,
        issuer_kinds=issuer.kinds(),
        series=getattr(settings, SERIES_FIELDS[kind]),
        now=ctx.now,
    )
    attempts = tuple(
        issue_rules.Attempt(issue.state, issue.duplicate, issue.given_up_at)
        for issue in history
        if issue.kind == kind
    )
    filed = await _filed(ctx, operation, history)
    if kind == "credit_note":
        return issue_rules.credit_note_offered(facts, attempts, filed)
    if kind == "invoice":
        return issue_rules.invoice_offered(facts, attempts, filed, payment_terms=settings.payment_terms)
    noted = await records.get_unit(ctx.conn, operation.id)
    done = noted is not None and noted.guide_done_at is not None
    return issue_rules.guide_offered(
        facts, attempts, filed, guide_done=done, to_port=operation.load_mode == "port"
    )


async def issue_button(
    ctx: ModuleContext, seams: Seams, operation: records.Operation, kind: Kind
) -> tuple[Button, ...]:
    """ "Emitir" for EM-024, EM-047 or EM-050 when R-E41 offers it; nothing while the switch is off."""
    if (issuer := _listed(seams, kind)) is None:
        return ()
    history = await issues.of_operation(ctx.conn, operation.id)
    if not await _offered(ctx, seams, issuer, operation, kind, history):
        return ()
    return (button("issue", ctx.texts["EM-543"], f"{operation.id}_{_CODE_OF[kind]}"),)


def _standing_invoice(history: list[issues.Issue], environment: str) -> issues.Issue | None:
    """The invoice the bot issued in ``environment``, accepted and not yet reversed."""
    reversed_docs = _reversing(history)
    standing = [
        issue
        for issue in history
        if issue.kind == "invoice"
        and issue.state == "accepted"
        and issue.environment == environment
        and (issue.environment, _doc(issue)) not in reversed_docs
    ]
    return standing[-1] if standing else None


async def _draft(ctx: ModuleContext, seams: Seams, operation: records.Operation, kind: Kind) -> _Draft | None:
    """The document "Emitir" would send now; None when R-E41 does not offer it."""
    if (issuer := _listed(seams, kind)) is None:
        return None
    history = await issues.of_operation(ctx.conn, operation.id)
    if not await _offered(ctx, seams, issuer, operation, kind, history):
        return None
    settings = seams.settings.current
    environment, series = settings.issuing.environment, str(getattr(settings, SERIES_FIELDS[kind]))
    day = ctx.now.astimezone(ZoneInfo(ctx.timezone)).date()
    document: Guide | Invoice | CreditNote | Missing
    match kind:
        case "guide":
            facts = await GATHER[kind](ctx, seams, operation)
            document = issue_data.build_guide(facts, series, _NO_NUMBER, ctx.now)
        case "invoice":
            facts = await GATHER[kind](ctx, seams, operation)
            document = issue_data.build_invoice(facts, series, _NO_NUMBER, day)
        case "credit_note":
            if (standing := _standing_invoice(history, environment)) is None:
                return None
            original = issue_codec.decode("invoice", standing.series, standing.number, standing.data)
            if not isinstance(original, Invoice):
                raise RuntimeError("an invoice attempt stored another kind of document")
            facts = original
            document = issue_data.build_credit_note(original, _doc(standing), series, _NO_NUMBER, day)
    last = max((issue.id for issue in history if issue.kind == kind), default=0)
    digest = issue_data.digest(kind, environment, series, facts)
    return _Draft(kind, series, digest, last, document)


def _chunks(lines: list[str]) -> Iterable[str]:
    """``lines`` in messages of at most ``_DATA_CHARS`` characters; a longer line is cut."""
    chunk: list[str] = []
    for whole in lines:
        for line in (whole[at : at + _DATA_CHARS] for at in range(0, max(len(whole), 1), _DATA_CHARS)):
            if chunk and sum(len(each) + 1 for each in chunk) + len(line) > _DATA_CHARS:
                yield "\n".join(chunk)
                chunk = []
            chunk.append(line)
    if chunk:
        yield "\n".join(chunk)


async def _show(ctx: ModuleContext, seams: Seams, operation: records.Operation, draft: _Draft) -> None:
    """EM-090 with every value to be sent, or EM-099 naming what is missing."""
    if isinstance(draft.document, Missing):
        await ctx.reply("EM-099", record=operation.number, missing="\n".join(draft.document.names))
        return
    shown = issue_data.render(draft.document)
    tail = [ctx.texts["EM-547"]] if seams.settings.current.issuing.environment == "test" else []
    tap = f"{operation.id}_{_CODE_OF[draft.kind]}_{draft.digest}_{draft.last}"
    buttons = (
        button("issuego", ctx.texts["EM-544"], tap),
        button("open", ctx.texts["EM-174"], operation.id),
        back_button(ctx.texts, operation.id),
    )
    data = "\n".join([*shown, *tail])
    body = f"{heading(ids.AREA, operation.number)}\n{ctx.texts['EM-090'].format(data=data)}"
    if fit(body, buttons) != body:  # too long for a message with buttons: the data goes first
        for chunk in _chunks(shown):
            await ctx.reply("EM-534", record=operation.number, lines=chunk)
        data = "\n".join([shown[0], *tail])
    await ctx.reply("EM-090", record=operation.number, buttons=buttons, data=data)


@screen("issue")
async def _issue(ctx: ModuleContext, seams: Seams, _msg: InboundMessage, arg: str) -> None:
    """ "Emitir": show what would be sent, for a second tap to confirm."""
    operation_id, _, code = arg.partition("_")
    if (operation := await workable(ctx, operation_id)) is None:
        return
    kind = _CODES.get(code)
    draft = None if kind is None else await _draft(ctx, seams, operation, kind)
    if draft is None:
        await card(ctx, seams, operation.id)
        return
    await _show(ctx, seams, operation, draft)


def _tap(arg: str) -> _Tap | None:
    """The parts of "Emitir ahora"'s argument; None when it is not one."""
    parts = arg.split("_")
    if len(parts) != len(_Tap._fields) or parts[1] not in _CODES or not parts[3].isdecimal():
        return None
    return _Tap(parts[0], _CODES[parts[1]], parts[2], int(parts[3]))


async def _store(
    ctx: ModuleContext,
    seams: Seams,
    operation: records.Operation,
    draft: _Draft,
    document: Guide | Invoice | CreditNote,
) -> None:
    """Take the next number, store the attempt, write the audit row (no XML) and answer EM-091 (R-E43)."""
    environment = seams.settings.current.issuing.environment
    issue = await issues.reserve(
        ctx.conn,
        operation.id,
        draft.kind,
        issues.Series(environment, draft.series),
        issue_codec.encode(document),
        ctx.person,
    )
    await audit_change(ctx.conn, By(ctx.person, ctx.now), "issue", operation.number, issues.detail(issue))
    await ctx.reply("EM-091", record=operation.number, doc=_doc(issue))


@screen("issuego")
async def _issue_now(ctx: ModuleContext, seams: Seams, _msg: InboundMessage, arg: str) -> None:
    """ "Emitir ahora": in this one transaction, with the operation locked, R-E41 is checked again and
    a number is spent; a button whose data or last attempt differs from now's confirms nothing (R-E42)."""
    if (tap := _tap(arg)) is None:
        await home(ctx)
        return
    if (operation := await workable(ctx, tap.operation)) is None:
        return
    if not rights.allowed(ctx.areas, "issue"):
        await card(ctx, seams, operation.id)
        return
    if await waits(ctx, operation, (tap.kind,)):
        return
    draft = await _draft(ctx, seams, operation, tap.kind)
    if draft is None or (draft.digest, draft.last) != (tap.digest, tap.last):
        await ctx.reply("EM-097", record=operation.number)
        if draft is None:
            await card(ctx, seams, operation.id)
        else:
            await _show(ctx, seams, operation, draft)
        return
    if isinstance(draft.document, Missing):
        await _show(ctx, seams, operation, draft)
        return
    await _store(ctx, seams, operation, draft, draft.document)


#: The states EM-096 is sent in, so its buttons still count (R-E45).
_WARNED = ("ticketed", "unclear", "absent")


async def _warned(
    ctx: ModuleContext, seams: Seams, arg: str
) -> tuple[records.Operation, issues.Issue] | None:
    """The attempt EM-096 names, locked, for an admin while that message's buttons count; else answer, None.

    Only the attempt is locked, and not the operation: a sale cancelled meanwhile does not stop these taps.
    """
    if not arg.isdecimal() or not rights.allowed(ctx.areas, "issue"):
        await home(ctx)
        return None
    issue = await issues.lock(ctx.conn, int(arg))
    operation = None if issue is None else await records.get_operation(ctx.conn, issue.operation_id)
    if issue is None or operation is None:
        await home(ctx)
        return None
    if issue.state not in _WARNED or issue.warned_at is None:  # tapped already, or no EM-096 for this send
        if issue.state in issues.UNRESOLVED:
            await ctx.reply("EM-098", record=operation.number, doc=_doc(issue))
        else:
            await card(ctx, seams, operation.id)
        return None
    return operation, issue


@screen("issueretry")
async def _retry(ctx: ModuleContext, seams: Seams, _msg: InboundMessage, arg: str) -> None:
    """EM-096's "Reintentar": the task sends the same stored XML with the same number (R-E45, E-D605).

    Refused, with EM-096 again and only "La haré en SOL", while no issuer of the attempt's environment is on.
    """
    if (found := await _warned(ctx, seams, arg)) is None:
        return
    operation, issue = found
    if seams.issuer_for(issue.environment) is None:
        give_up = (button("issuesol", ctx.texts["EM-546"], issue.id),)
        await ctx.reply("EM-096", record=operation.number, buttons=give_up, doc=_doc(issue))
        return
    await issues.retry(ctx.conn, issue.id)
    detail = issues.detail(issue)
    await audit_change(ctx.conn, By(ctx.person, ctx.now), "issue_retry", operation.number, detail)
    await ctx.reply("EM-091", record=operation.number, doc=_doc(issue))


@screen("issuesol")
async def _give_up(ctx: ModuleContext, seams: Seams, _msg: InboundMessage, arg: str) -> None:
    """EM-096's "La haré en SOL": only ``giving_up``; the task asks once more and tells the end (R-E45)."""
    if (found := await _warned(ctx, seams, arg)) is None:
        return
    operation, issue = found
    await issues.give_up(ctx.conn, issue.id)
    detail = issues.detail(issue)
    await audit_change(ctx.conn, By(ctx.person, ctx.now), "issue_giving_up", operation.number, detail)
    await card(ctx, seams, operation.id)
