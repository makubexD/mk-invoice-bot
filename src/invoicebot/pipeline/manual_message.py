"""Build BR-F07's text for an invoice no fetcher could complete (BR-F07, S7.4).

The message names the fetchers that failed, in the order they were first tried, and
says which documents the sender can supply by hand. Store facts (the comercio's name and
whether a taught portal exists) come from the store directory and the caller; the flow
decides whether SUNAT's "not applicable" line belongs in the list.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date, datetime

from invoicebot.config.checks import MANUAL_PORTAL
from invoicebot.config.models import PERUNIO_FETCHER, Flow, FlowInbox, Portal, Store, StoreDirectory
from invoicebot.extract.fields import Reading
from invoicebot.fetchers.base import TECHNICAL_REASONS, FetchReason
from invoicebot.fetchers.chain import Attempt
from invoicebot.rules.messages_es import (
    FETCH_AUTH_LINE,
    FETCH_BLOCKED_LINE,
    FETCH_NO_PORTAL_LINE,
    FETCH_NOT_FOUND_LINE,
    FETCH_PERUNIO_UNCONFIRMED_LINE,
    FETCH_PORTAL_TODO_LINE,
    FETCH_TAUGHT_PORTAL_LINE,
    FETCH_TECHNICAL_LINE,
    MAILBOX_DESC,
    MESSAGES,
    PERSON_ONLY_REQUEST,
    SEARCHED_HEADER,
    STORE_FALLBACK,
    STORE_FALLBACK_OF,
    STORE_OF,
    docs_desc,
    fetcher_desc,
    when_desc,
)
from invoicebot.sunat_origins import SUNAT_SOL

#: BR-F07: the rule that reports an invoice nobody could fetch.
RULE_EXHAUSTED = "BR-F07"
#: BR-F07's text for a receipt SUNAT confirmed, which Gastos registers with its photo (D260).
TEXT_REGISTERED = "BR-F07_photo"

#: The fetcher whose retry schedule comes from the store's portal (D65); BR-F03 names it.
PORTAL_FETCHER = "portal_registry"

#: The BR-F message of a fetcher's chain-final reason (spec 06 §1, BR-F07).
_REASON_RULES: dict[FetchReason, str] = {
    FetchReason.XML_MISMATCH: "BR-F06",
    FetchReason.GUARD_BLOCKED: "BR-F08",
    FetchReason.XML_INVALID: "BR-F09",
}


@dataclass(frozen=True)
class StoreFacts:
    """What the bullets know about the issuer's store and the buyer (BR-F07, BR-F13, D208)."""

    directory: StoreDirectory
    #: The issuer has an approved taught link (D208).
    taught_portal: bool
    #: The portal is broken: its technical failure bullet is BR-F03's line (BR-F03).
    portal_broken: bool = False
    #: The invoice is the owner's own company's: the SUNAT line is left out (BR-F01, D153).
    own_company: bool = False
    #: The approved taught link's page only a person can use: its bullet is BR-F04's (D270).
    person_only: bool = False
    #: BR-F13 offers [🔗 Abrir el portal], so a person-only bullet also asks for the PDF (D270).
    ask_pdf: bool = False


def manual_message(
    reading: Reading,
    flow: Flow,
    attempts: Sequence[Attempt],
    facts: StoreFacts,
    gap_line: str = "",
    registered: bool = False,
) -> str:
    """Return BR-F07's message for an invoice no fetcher could complete (BR-F07).

    With ``registered`` (SUNAT confirmed a receipt of the company, which Gastos registers with its photo)
    the text says so and no longer asks for the document as a task (D260).

    With ``facts.portal_broken``, the portal fetcher's technical failure bullet is
    BR-F03's line instead of the plain technical one (BR-F03). With
    ``facts.taught_portal``, a missing portal reads as taught but unsupported (D208).
    With ``facts.own_company``, BR-F01's SUNAT line is left out (D153). A taught link only a person
    can use reads as BR-F04's bullet (``facts.person_only``, D270).
    """
    store = _store_for(reading, facts.directory)
    lines = fetcher_lines(attempts, store, facts)
    if SUNAT_SOL not in flow.fetchers and not facts.own_company:
        lines = "\n".join(line for line in (lines, MESSAGES["BR-F01"]) if line)
    return (
        MESSAGES[TEXT_REGISTERED if registered else RULE_EXHAUSTED]
        .format(
            serie=reading.value("serie") or "",
            numero=reading.value("numero") or "",
            fetcher_lines=lines,
            manual_docs_desc=docs_desc(flow.required_docs),
            gap_line=gap_line,
        )
        .rstrip()
    )


@dataclass(frozen=True)
class LookTimes:
    """The last inbox look in the owner's timezone, and the owner's date (D190)."""

    last_at: datetime
    today: date


def docs_needed_text(
    invoice_id: int,
    reading: Reading,
    flow: Flow,
    attempts: Sequence[Attempt],
    facts: StoreFacts,
    looks: LookTimes,
) -> str:
    """Return BR-F13's text asking for the documents no fetcher could get (BR-F13, D190).

    ``looks`` gives the last inbox look, which ``when_desc`` words against the owner's date.
    ``facts`` gives the store directory and whether the issuer has a taught portal (D208).

    Raises:
        ValueError: when the flow has no ``email_inbox``, since only the mailbox fetcher
            sends BR-F13.
    """
    inbox = flow.email_inbox
    if inbox is None:
        raise ValueError("BR-F13 needs a flow with an email_inbox")
    store = _store_for(reading, facts.directory)
    bullets = fetcher_lines(attempts, store, facts)
    searched_lines = "\n".join((SEARCHED_HEADER, bullets)) if bullets else ""
    text = MESSAGES["BR-F13"].format(
        id=invoice_id,
        docs_desc=docs_desc(flow.required_docs),
        searched_lines=searched_lines,
        mailbox_desc=_mailbox_desc(inbox),
        last_desc=when_desc(looks.last_at, looks.today),
    )
    return text if searched_lines else text.replace("\n\n", "\n")


def _mailbox_desc(inbox: FlowInbox) -> str:
    """Name the kinds of mailbox the flow searches, once each (BR-F13, D278)."""
    return " y ".join(dict.fromkeys(MAILBOX_DESC[mailbox.provider] for mailbox in inbox.mailboxes))


def _store_for(reading: Reading, directory: StoreDirectory) -> Store | None:
    """Return the issuer's store, or None when the directory does not know it (R-5.8)."""
    return directory.stores.get(reading.value("ruc_emisor") or "")


def fetcher_lines(
    attempts: Sequence[Attempt],
    store: Store | None,
    facts: StoreFacts,
) -> str:
    """Return one bullet per fetcher in first-attempt order, from its last reason (BR-F07, BR-F13)."""
    last: dict[str, FetchReason] = {attempt.fetcher: attempt.reason for attempt in attempts}
    lines = (_reason_line(fetcher, reason, store, facts) for fetcher, reason in last.items())
    return "\n".join(line for line in lines if line)


#: BR-F07 bullets that name no store-specific value (S7.4).
_FIXED_LINES: dict[FetchReason, str] = {
    FetchReason.NO_PORTAL: FETCH_NO_PORTAL_LINE,
    FetchReason.AUTH_REQUIRED: FETCH_AUTH_LINE,
}


def _reason_line(
    fetcher: str,
    reason: FetchReason,
    store: Store | None,
    facts: StoreFacts,
) -> str:
    """Return the BR-F07 bullet for one fetcher's final reason (BR-F07, BR-F03, D208)."""
    if reason is FetchReason.NO_URL:
        return ""
    if reason is FetchReason.NO_PORTAL and facts.taught_portal:
        return _person_only_line(store, facts) if facts.person_only else FETCH_TAUGHT_PORTAL_LINE
    if facts.portal_broken and fetcher == PORTAL_FETCHER and reason in TECHNICAL_REASONS:
        return MESSAGES["BR-F03"].format(portal=_portal_desc(store))
    if reason in PORTAL_REASON_RULES:
        return _portal_line(reason, store, facts)
    if reason is FetchReason.NO_WEBSITE:
        return MESSAGES["BR-F11"].format(comercio=_comercio(store))
    return _fetcher_line(fetcher, reason)


#: The rule of the BR-F07 bullet of each reason that names the store's portal (BR-F07, BR-F29), and
#: so the reasons for which the portal is known but not queried (D208); None is the non-catalog
#: ``FETCH_PORTAL_TODO_LINE``.
PORTAL_REASON_RULES: dict[FetchReason, str | None] = {
    FetchReason.PORTAL_INACTIVE: None,
    FetchReason.CAPTCHA_UNSOLVABLE: "BR-F04",
    FetchReason.CAPTCHA_TIMEOUT: "BR-F29",
}


def _portal_line(reason: FetchReason, store: Store | None, facts: StoreFacts) -> str:
    """Return a BR-F07 bullet that names the store's portal (BR-F07)."""
    if reason is FetchReason.CAPTCHA_UNSOLVABLE:
        return _person_only_line(store, facts)
    rule_id = PORTAL_REASON_RULES[reason]
    template = FETCH_PORTAL_TODO_LINE if rule_id is None else MESSAGES[rule_id]
    return template.format(portal=_portal_desc(store))


def _person_only_line(store: Store | None, facts: StoreFacts) -> str:
    """Return BR-F04's bullet, with the request for the PDF when BR-F13 offers the link (BR-F04, D270)."""
    line = MESSAGES["BR-F04"].format(portal=_portal_desc(store))
    return f"{line}. {PERSON_ONLY_REQUEST}" if facts.ask_pdf else line


def _fetcher_line(fetcher: str, reason: FetchReason) -> str:
    """Return a BR-F07 bullet that names the fetcher or its rule (BR-F07)."""
    if reason in TECHNICAL_REASONS:
        return FETCH_TECHNICAL_LINE.format(fetcher=fetcher_desc(fetcher))
    if reason is FetchReason.PROVIDER_BLOCKED:
        return FETCH_BLOCKED_LINE.format(fetcher=fetcher_desc(fetcher))
    if fetcher == PERUNIO_FETCHER and reason is FetchReason.MISSING_DOCS:
        return FETCH_PERUNIO_UNCONFIRMED_LINE
    fixed = _FIXED_LINES.get(reason)
    if fixed is not None:
        return fixed
    rule_id = _REASON_RULES.get(reason)
    if rule_id is None:
        return FETCH_NOT_FOUND_LINE.format(fetcher=fetcher_desc(fetcher))
    return MESSAGES[rule_id].format(fetcher=fetcher_desc(fetcher))


def _comercio(store: Store | None) -> str:
    """Return BR-F11's ``{comercio}``: the store's first brand, or a generic name (BR-F07)."""
    return STORE_FALLBACK if store is None else store.brands[0].comercio


def _portal_desc(store: Store | None) -> str:
    """Return ``{portal}``: ``de`` and the comercio's name, else a generic name (BR-F07, D208).

    Never the portal's host: a chat app turns a bare host into a link to the site's root,
    which may not answer; D208's [🔗 Abrir el portal] is the one way to open it.
    """
    return STORE_FALLBACK_OF if store is None else STORE_OF.format(comercio=_comercio(store))


def portal_for(ruc_emisor: str, directory: StoreDirectory) -> Portal | None:
    """Return the issuer's configured portal, or None when it has none (R-5.8)."""
    store = directory.stores.get(ruc_emisor)
    if store is None or store.portal is None or store.portal == MANUAL_PORTAL:
        return None
    return directory.portals.get(store.portal)
