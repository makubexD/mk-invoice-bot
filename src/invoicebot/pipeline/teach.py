"""BR-S06: a portal link taught in chat waits for the owner's approval (R-10.2, R-11.4).

:func:`teach` validates the sender's link with the request guard, stores it as
``proposed`` and asks the owner to approve or reject it. An approved link is
never replaced, an invalid one repeats BR-F02, and a newer, different link
replaces the one that waits and asks the owner again, while the same link again
only thanks the sender. :func:`handle_press` applies the owner's [Aprobar] or
[Rechazar] decision and puts an approved link on the gap's issue (D118); a press
on a replaced proposal answers BR-S06_stale (D192).
"""

from __future__ import annotations

import logging
import re
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from psycopg import AsyncConnection

from invoicebot.channels.base import Button, InboundMessage
from invoicebot.config.models import DEFAULT_TEACH_PROPOSALS_PER_HOUR, Profile
from invoicebot.gaps.kinds import portal_gap_fingerprint
from invoicebot.net.guard import Resolver
from invoicebot.net.taught_url import check_taught_url
from invoicebot.pipeline.failed import RULE_DEAD
from invoicebot.pipeline.link_learning import RULE_LINK_LEARNED
from invoicebot.pipeline.outgoing import (
    RULE_STALE_BUTTON,
    Addressee,
    queue_message,
)
from invoicebot.pipeline.person_only import close_gap_if_person_only
from invoicebot.pipeline.probe_report import add_probe_report
from invoicebot.pipeline.questions import RULE_DOCS_NEEDED, RULE_LINK_BLOCKED, RULE_REPROCESS
from invoicebot.pipeline.steps import PORTAL_PROBE_STEP
from invoicebot.queue import outbox
from invoicebot.queue.jobs import enqueue
from invoicebot.rules.messages_es import BUTTON_APPROVE, BUTTON_REJECT, MESSAGES, UNKNOWN_ISSUER
from invoicebot.states import DELIVERING, DONE, FETCHING_DOCS
from invoicebot.store import learned_portals, portal_probes, taught_links
from invoicebot.store.gaps import get_gap, set_hint
from invoicebot.store.invoices import (
    PROBEABLE_STATES,
    get_state,
    issuer_ruc,
    load_invoice_head,
    newest_waiting_invoice,
    probe_invoice,
)
from invoicebot.store.portal_proposals import take_slot
from invoicebot.store.taught_links import TaughtLink

logger = logging.getLogger(__name__)

#: The sender's message and the rule that owns the proposal (BR-S06).
RULE_TEACH = "BR-S06"
#: BR-S06's answer to a profile that made too many proposals this hour (D275).
RULE_LIMIT = "BR-S06_limit"
#: BR-S06's answer to a link taught for an issuer whose link is already approved (D270).
RULE_KNOWN = "BR-S06_known"
#: The question an invalid link repeats (BR-F02, R-11.4).
RULE_ASK_PORTAL = "BR-F02"
#: The answer when the sender does not know the issuer's portal, while the invoice still
#: fetches its documents; also the rule of both answers (BR-F02, R-11.4, D190).
RULE_DONT_KNOW = "BR-F02_dont_know"
#: The notice queued before a ticket's printed URL or strip is checked (BR-F14, D192).
RULE_PORTAL_CHECKING = "BR-F14_checking"
#: The answer when someone must add the issuer's portal by hand (BR-F02, D190).
MESSAGE_DONT_KNOW_MANUAL = "BR-F02_dont_know_manual"
#: [No sé] once the file is already filed: no PDF is asked for (D259).
MESSAGE_DONT_KNOW_FILED = "BR-F02_dont_know_filed"
_FILED_STATES = frozenset({DELIVERING, DONE})
#: Rules whose messages are never the question a typed answer or a BR-F14 press waits
#: on: BR-S02 answers a stale press, and BR-F13's buttons are gated by the invoice's
#: state, so a BR-F13 sent for another invoice must not hide a pending BR-F02 (D189).
#: BR-F02's "no sé" answer and BR-S03's notice ask nothing either, so a URL typed after
#: them still answers the pending BR-F02 (D190). BR-F14's checking notice asks nothing
#: either: the portal check answers it (D192), nor does /reprocesar's reply (D232). BR-F31
#: tells an admin about a link, maybe of someone else's invoice (D250). BR-S12 tells an admin
#: what the bot did by itself (D254).
NOT_QUESTIONS = frozenset(
    {
        RULE_STALE_BUTTON,
        RULE_DOCS_NEEDED,
        RULE_DONT_KNOW,
        RULE_DEAD,
        RULE_PORTAL_CHECKING,
        RULE_REPROCESS,
        RULE_LINK_BLOCKED,
        RULE_LINK_LEARNED,
    }
)
#: The admin's answer after [Aprobar] (BR-S06, D118).
RULE_APPROVED = "BR-S06_approved"
#: The admin's answer after [Aprobar] when a probe starts on a waiting invoice (BR-S06, D193).
RULE_APPROVED_PROBE = "BR-S06_approved_probe"
#: The admin's answer after [Rechazar] (BR-S06, D118).
RULE_REJECTED = "BR-S06_rejected"
#: The pressing admin's answer when a newer link replaced the proposal (BR-S06, D192).
RULE_DECISION_STALE = "BR-S06_stale"
#: The pressing admin's answer when the proposal was already decided or no longer exists (BR-S06, D226).
RULE_DECISION_DECIDED = "BR-S06_decided"
#: The proposer's notice when the owner approves their link (BR-S06, D190).
RULE_SENDER_APPROVED = "BR-S06_sender_approved"
#: The proposer's notice when the owner rejects their link (BR-S06, D190).
RULE_SENDER_REJECTED = "BR-S06_sender_rejected"
#: A link that waits for the owner's decision (BR-S06).
STATE_PROPOSED = "proposed"
#: An approved link is used as it is and is never replaced (BR-S06).
STATE_APPROVED = "approved"
#: BR-S06's button ids: ``t<ruc>v<version>:ok`` and ``t<ruc>v<version>:no`` (D118, D137).
BUTTON_ID_PREFIX = "t"
BUTTON_VERSION_INFIX = "v"
BUTTON_OK_SUFFIX = "ok"
BUTTON_NO_SUFFIX = "no"
#: The whole id of a BR-S06 decision press: ``t<ruc>v<version>:ok`` or ``t<ruc>v<version>:no`` (D118, D137).
_PRESS_PATTERN = (
    rf"{BUTTON_ID_PREFIX}([0-9]{{11}}){BUTTON_VERSION_INFIX}([0-9]{{1,9}})"
    rf":({BUTTON_OK_SUFFIX}|{BUTTON_NO_SUFFIX})"
)


@dataclass(frozen=True)
class TeachSetup:
    """What teaching a link needs from the runtime: the profiles, the owner, the resolver and the ops repo.

    ``github_repo`` is the issue tracker an approved link is commented onto; None means
    GitHub is disabled, so the link only reaches a pending ``create_issue`` row.
    """

    profiles: Mapping[str, Profile]
    owner_profile: str
    resolver: Resolver
    github_repo: str | None = None
    proposals_per_hour: int = DEFAULT_TEACH_PROPOSALS_PER_HOUR


@dataclass(frozen=True)
class TeachContext:
    """Who teaches, who decides and how a taught link is validated."""

    profiles: Mapping[str, Profile]
    owner_profile: str
    sender: Addressee
    resolver: Resolver
    proposals_per_hour: int = DEFAULT_TEACH_PROPOSALS_PER_HOUR


#: The states an owner's decision can still move a learned entry out of (D219).
_DECIDABLE_STATES = (learned_portals.TRIAL, learned_portals.WORKED)


async def teach(
    conn: AsyncConnection[Any],
    ctx: TeachContext,
    ruc_emisor: int,
    razon_social: str | None,
    raw_url: str,
) -> bool:
    """Propose a taught portal link and ask the owner to approve it (BR-S06).

    An approved link answers that one is already approved and changes nothing (D270); an invalid
    one raises ``TaughtUrlError``. A profile that is neither admin nor the owner may propose
    ``ctx.proposals_per_hour`` times an hour; the next answers BR-S06_limit, does nothing and returns False
    (every other outcome returns True).
    A newer, different link replaces the one waiting for the owner and asks the owner
    again, while the same link again only thanks the sender. The caller owns the
    transaction, so the link and both messages commit together.
    """
    existing = await taught_links.get(conn, ruc_emisor)
    if existing is not None and existing.state == STATE_APPROVED:
        await queue_message(conn, ctx.sender, MESSAGES[RULE_KNOWN], rule_id=RULE_TEACH)
        return True
    sender_profile = ctx.profiles.get(ctx.sender.profile_id)
    exempt = ctx.sender.profile_id == ctx.owner_profile or (
        sender_profile is not None and sender_profile.admin
    )
    if not exempt and not await take_slot(conn, ctx.sender.profile_id, ctx.proposals_per_hour):
        await queue_message(conn, ctx.sender, MESSAGES[RULE_LIMIT], rule_id=RULE_TEACH)
        return False
    url = await check_taught_url(raw_url, ctx.resolver)
    proposed = await taught_links.propose(conn, ruc_emisor, url, ctx.sender.profile_id)
    await queue_message(conn, ctx.sender, MESSAGES[RULE_TEACH], rule_id=RULE_TEACH)
    if proposed is not None:
        await _start_probe(conn, ruc_emisor, proposed, ctx.sender.profile_id)
        await _ask_owner(
            conn,
            ctx,
            _owner_text(ctx, razon_social, ruc_emisor, url),
            _decision_buttons(ruc_emisor, proposed),
        )
    return True


async def _ask_owner(
    conn: AsyncConnection[Any], ctx: TeachContext, text: str, buttons: tuple[Button, Button]
) -> None:
    """Queue the decision question to the owner alone, admin flag or not (R-10.2)."""
    owner = ctx.profiles.get(ctx.owner_profile)
    if owner is None or owner.preferred_channel is None:
        logger.warning("portal link question skipped: the owner has no preferred_channel")
        return
    addressee = Addressee(owner.preferred_channel, ctx.owner_profile)
    await queue_message(conn, addressee, text, rule_id=RULE_TEACH, buttons=buttons)


async def _start_probe(conn: AsyncConnection[Any], ruc_emisor: int, version: int, proposer: str) -> None:
    """Probe the proposed link at once on the newest waiting invoice, else a filed one of the proposer (D273).

    A new version replaces the earlier probe row. The caller owns the transaction.
    """
    invoice_id = await probe_invoice(conn, ruc_emisor, profile_id=proposer)
    if invoice_id is None:
        return
    await portal_probes.start(conn, ruc_emisor, version, invoice_id)
    await enqueue(conn, invoice_id, PORTAL_PROBE_STEP)


def _dont_know_key(state: str | None) -> str:
    """Return the message key [No sé] answers in ``state`` (BR-F02, D190, D259)."""
    if state == FETCHING_DOCS:
        return RULE_DONT_KNOW
    if state in _FILED_STATES:
        return MESSAGE_DONT_KNOW_FILED
    return MESSAGE_DONT_KNOW_MANUAL


async def dont_know_reply(
    conn: AsyncConnection[Any],
    addressee: Addressee,
    invoice_id: int,
) -> None:
    """Answer [No sé] with the text that is true for the invoice's state (BR-F02, D190).

    An invoice still fetching its documents answers ``BR-F02_dont_know``; in any other
    state someone must add the issuer's portal, so it answers ``BR-F02_dont_know_manual``.
    The caller owns the transaction.
    """
    head = await load_invoice_head(conn, invoice_id)
    ruc = await issuer_ruc(conn, invoice_id)
    if ruc is not None:
        await outbox.release_issue(conn, portal_gap_fingerprint(ruc))
    key = _dont_know_key(head.state if head is not None else None)
    await queue_message(
        conn,
        addressee,
        MESSAGES[key],
        invoice_id=invoice_id,
        rule_id=RULE_DONT_KNOW,
    )


async def handle_press(
    conn: AsyncConnection[Any],
    msg: InboundMessage,
    setup: TeachSetup,
) -> None:
    """Decide a proposed portal link from the owner's [Aprobar] or [Rechazar] (BR-S06, D118).

    Only the owner's press counts (R-10.2): a malformed id or any other profile is logged
    and changes nothing. A press on a proposal a newer link replaced answers
    BR-S06_stale; any other press with no proposed link at its version, such as a
    second press, answers BR-S06_decided and changes nothing (D226). Approval stores the link as the
    PORTAL_MISSING gap's hint and puts it on the gap's issue, as a comment when the
    issue exists and in the pending ``create_issue`` row's fields when it does not.
    Every decision answers the pressing admin with BR-S06_approved or BR-S06_rejected,
    and tells the proposer when someone else pressed and the proposer has a preferred
    channel. The caller owns the transaction.

    An approval also queues the report a finished probe held back (§3).
    """
    match = None if msg.button_id is None else re.fullmatch(_PRESS_PATTERN, msg.button_id)
    if match is None or msg.profile_id != setup.owner_profile:
        logger.info("ignored BR-S06 press", extra={"profile_id": msg.profile_id})
        return
    ruc_emisor = int(match.group(1))
    version = int(match.group(2))
    approved = match.group(3) == BUTTON_OK_SUFFIX
    link = await taught_links.decide(conn, ruc_emisor, version, approved)
    if link is None:
        await _answer_stale_press(conn, msg, ruc_emisor)
        return
    rule_id = await _apply_decision(conn, setup, link, approved)
    await queue_message(
        conn,
        Addressee(msg.channel, msg.profile_id),
        MESSAGES[rule_id].format(ruc_emisor=ruc_emisor),
        rule_id=rule_id,
    )
    await _notify_proposer(conn, setup, link, msg.profile_id, ruc_emisor, approved)


async def _apply_decision(
    conn: AsyncConnection[Any],
    setup: TeachSetup,
    link: TaughtLink,
    approved: bool,
) -> str:
    """Act on a decided link and return the rule id of the admin's answer (BR-S06, D193).

    Rejection releases the gap's held issue. Approval records the hint, then starts the
    probe on the issuer's newest waiting invoice, else a filed one (BR-S06_approved_probe, D273), or, with
    none, releases the issue (BR-S06_approved). A probe already at the link's version (started by
    :func:`teach`, D219) is not started again and answers BR-S06_approved; the probe's own
    end releases the issue, unless it is a look queued on a filed receipt while another waits: it is queued
    again on the waiting one (D273). The caller owns the transaction.

    An approval also queues the report a finished probe held back (§3).
    """
    ruc_emisor = link.ruc_emisor
    if not approved:
        await learned_portals.set_state(
            conn,
            ruc_emisor,
            link.version,
            (*_DECIDABLE_STATES, learned_portals.APPROVED),
            learned_portals.REJECTED,
        )
        await outbox.release_issue(conn, portal_gap_fingerprint(ruc_emisor))
        return RULE_REJECTED
    await _record_hint(conn, setup, ruc_emisor, link.url)
    await _approve_learned_entry(conn, link)
    await _post_probe_report(conn, setup, link)
    await close_gap_if_person_only(conn, link, setup.github_repo)
    invoice_id = await probe_invoice(conn, ruc_emisor)
    if invoice_id is None:
        await outbox.release_issue(conn, portal_gap_fingerprint(ruc_emisor))
        return RULE_APPROVED
    probe = await portal_probes.get(conn, ruc_emisor)
    if (
        probe is not None
        and probe.link_version == link.version
        and not await _look_overtaken(conn, probe, invoice_id)
    ):
        return RULE_APPROVED
    await portal_probes.start(conn, ruc_emisor, link.version, invoice_id)
    await enqueue(conn, invoice_id, PORTAL_PROBE_STEP)
    return RULE_APPROVED_PROBE


async def _look_overtaken(
    conn: AsyncConnection[Any], probe: portal_probes.PortalProbe, invoice_id: int
) -> bool:
    """Return True when ``probe`` waits on a filed receipt while ``invoice_id`` is a waiting one (D273).

    A look must not use up the version's only probe: the waiting receipt is the one to file. Does not commit.
    """
    if probe.state != "queued" or probe.invoice_id is None or probe.invoice_id == invoice_id:
        return False
    looked = await get_state(conn, probe.invoice_id)
    if looked is None or looked[0] not in PROBEABLE_STATES:
        return False
    return await newest_waiting_invoice(conn, probe.ruc_emisor) == invoice_id


async def _answer_stale_press(
    conn: AsyncConnection[Any],
    msg: InboundMessage,
    ruc_emisor: int,
) -> None:
    """Answer a press that decided nothing (BR-S06, D192, D226).

    A newer proposal still waiting for the owner answers BR-S06_stale; a decided link,
    or none, answers BR-S06_decided. Nothing else changes. The caller owns the transaction.
    """
    link = await taught_links.get(conn, ruc_emisor)
    rule_id = (
        RULE_DECISION_STALE if link is not None and link.state == STATE_PROPOSED else RULE_DECISION_DECIDED
    )
    await queue_message(
        conn,
        Addressee(msg.channel, msg.profile_id),
        MESSAGES[rule_id].format(ruc_emisor=ruc_emisor),
        rule_id=rule_id,
    )


async def _notify_proposer(
    conn: AsyncConnection[Any],
    setup: TeachSetup,
    link: TaughtLink,
    pressing_profile_id: str,
    ruc_emisor: int,
    approved: bool,
) -> None:
    """Tell a proposer someone else decided their link, if it has a preferred channel (BR-S06, D190).

    A proposer who pressed the button already got the decision, an unknown profile
    has no channel, and a profile without ``preferred_channel`` is unreachable, so
    each of those queues nothing. The caller owns the transaction.
    """
    if link.profile_id == pressing_profile_id:
        return
    proposer = setup.profiles.get(link.profile_id)
    channel = None if proposer is None else proposer.preferred_channel
    if channel is None:
        return
    sender_rule_id = RULE_SENDER_APPROVED if approved else RULE_SENDER_REJECTED
    await queue_message(
        conn,
        Addressee(channel, link.profile_id),
        MESSAGES[sender_rule_id].format(ruc_emisor=ruc_emisor),
        rule_id=sender_rule_id,
    )


async def _record_hint(
    conn: AsyncConnection[Any],
    setup: TeachSetup,
    ruc_emisor: int,
    url: str,
) -> None:
    """Store an approved link as the portal gap's hint and put it on the gap's issue (D118).

    One of three outcomes: a pending ``create_issue`` row takes the hint in its fields,
    so it reaches the issue body; a gap whose issue URL is known gets a ``comment`` row
    with that URL; otherwise nothing is queued and the hint waits on the gap for the
    next ``create_issue``.

    The outbox row comes first: the sender holds a ``create_issue`` row while its issue
    callback updates the gap, so locking the gap before waiting on that row would hang
    both on separate connections, where Postgres sees no deadlock. Once the wait ends,
    the gap read sees the issue URL the callback committed.
    """
    issue_key = portal_gap_fingerprint(ruc_emisor)
    hint_in_pending_issue = await outbox.set_pending_issue_hint(conn, issue_key, url) > 0
    await set_hint(conn, issue_key, url)
    if hint_in_pending_issue:
        return
    await _add_issue_row(conn, setup, issue_key, {"op": "comment", "hint_url": url})


async def _add_issue_row(
    conn: AsyncConnection[Any],
    setup: TeachSetup,
    issue_key: str,
    payload: dict[str, Any],
) -> None:
    """Queue ``payload`` for the gap's issue when its URL is known and GitHub is on; else nothing."""
    gap = await get_gap(conn, issue_key)
    if gap is None or gap.issue_url is None or setup.github_repo is None:
        return
    await outbox.add(
        conn,
        "github",
        setup.github_repo,
        {**payload, "fingerprint": issue_key, "issue_url": gap.issue_url},
    )


async def _approve_learned_entry(conn: AsyncConnection[Any], link: TaughtLink) -> None:
    """Approve the learned entry at the link's version (D219).

    A ``trial`` entry is approved too: the owner vouches for it. A row at another version, or
    already approved or rejected, is left as it is.
    """
    await learned_portals.set_state(
        conn, link.ruc_emisor, link.version, _DECIDABLE_STATES, learned_portals.APPROVED
    )


async def _post_probe_report(conn: AsyncConnection[Any], setup: TeachSetup, link: TaughtLink) -> None:
    """Queue the report a finished probe of this version held back until approval (§3, D193).

    A probe still running queues its own. Without a gap yet, the report waits for the issue
    the gap opens later.
    """
    # shortcut: a gap first raised in a transaction still open here gets no report, as it gets
    # no hint; the gap normally exists long before the probe ends.
    probe = await portal_probes.get(conn, link.ruc_emisor)
    if probe is None or probe.link_version != link.version or probe.report is None:
        return
    issue_key = portal_gap_fingerprint(link.ruc_emisor)
    if setup.github_repo is None or await get_gap(conn, issue_key) is None:
        return
    await add_probe_report(conn, setup.github_repo, link.ruc_emisor, link.version, probe.report)


def _owner_text(
    ctx: TeachContext,
    razon_social: str | None,
    ruc_emisor: int,
    url: str,
) -> str:
    """Return BR-S06's owner message for one proposal."""
    return MESSAGES["BR-S06_owner"].format(
        sender=ctx.profiles[ctx.sender.profile_id].name,
        razon_social=razon_social or UNKNOWN_ISSUER,
        ruc_emisor=ruc_emisor,
        url=url,
    )


def _decision_buttons(ruc_emisor: int, version: int) -> tuple[Button, Button]:
    """Return BR-S06's [Aprobar] and [Rechazar] buttons for one proposal version (D118, D137)."""
    base = f"{BUTTON_ID_PREFIX}{ruc_emisor}{BUTTON_VERSION_INFIX}{version}"
    return (
        Button(id=f"{base}:{BUTTON_OK_SUFFIX}", title=BUTTON_APPROVE),
        Button(id=f"{base}:{BUTTON_NO_SUFFIX}", title=BUTTON_REJECT),
    )
