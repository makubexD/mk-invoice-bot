"""Tests for BR-F07's manual-required message (BR-F07, S7.4)."""

from __future__ import annotations

from collections.abc import Sequence
from datetime import UTC, date, datetime
from typing import Literal

import pytest

from invoicebot.config.models import (
    PERUNIO_FETCHER,
    Brand,
    Flow,
    FlowInbox,
    InboxAccount,
    Portal,
    Store,
    StoreDirectory,
)
from invoicebot.extract.fields import Field, Reading
from invoicebot.fetchers.base import FetchReason
from invoicebot.fetchers.chain import Attempt
from invoicebot.pipeline.manual_message import LookTimes, StoreFacts, docs_needed_text, manual_message
from invoicebot.rules.messages_es import (
    FETCH_AUTH_LINE,
    FETCH_NO_PORTAL_LINE,
    FETCH_NOT_FOUND_LINE,
    FETCH_PERUNIO_UNCONFIRMED_LINE,
    FETCH_PORTAL_TODO_LINE,
    FETCH_TAUGHT_PORTAL_LINE,
    FETCH_TECHNICAL_LINE,
    MESSAGES,
    PERSON_ONLY_REQUEST,
    fetcher_desc,
)

STORE_RUC = "20000000001"
PORTAL_KEY = "synthetic_portal"
PORTAL_HOST = "portal.example"
PORTAL_URL = f"https://{PORTAL_HOST}/consulta"
COMERCIO = "Comercio Sintético"
PORTAL_FETCHER = "portal_registry"
ALL_FETCHERS = (PORTAL_FETCHER, "sunat_sol")


def _flow(fetchers: Sequence[str] = ALL_FETCHERS, *, inbox: FlowInbox | None = None) -> Flow:
    return Flow(
        label="Trabajo",
        accepted_tipos=["01"],
        fetchers=list(fetchers),
        required_docs=["pdf", "xml"],
        deliver_without_docs=False,
        email_inbox=inbox,
        sinks=[],
    )


def _inbox(provider: Literal["gmail", "graph"] = "gmail") -> FlowInbox:
    return FlowInbox(provider=provider, account="bot", retry_schedule=["5m", "1h", "6h", "24h"])


def _store(*, portal: str | None = PORTAL_KEY, comercio: str = COMERCIO) -> Store:
    return Store(
        ruc=STORE_RUC,
        razon_social="COMERCIO DE PRUEBA S.A.C.",
        tipo="01",
        brands=[Brand(comercio=comercio)],
        portal=portal,
    )


def _portal(url: str | None = PORTAL_URL) -> Portal:
    return Portal(key=PORTAL_KEY, adapter="generic_form", url=url)


def _directory(store: Store | None = None, portal: Portal | None = None) -> StoreDirectory:
    """Return a directory holding the given store and portal, or empty ones."""
    return StoreDirectory(
        stores={} if store is None else {store.ruc: store},
        portals={} if portal is None else {portal.key: portal},
    )


def _with_store() -> StoreDirectory:
    return _directory(_store(), _portal())


def _reading(ruc_emisor: str = STORE_RUC) -> Reading:
    return Reading(
        fields={
            "ruc_emisor": Field(value=ruc_emisor, source="qr", confidence=1.0),
            "serie": Field(value="F001", source="qr", confidence=1.0),
            "numero": Field(value="4321", source="qr", confidence=1.0),
        },
        document_url=None,
    )


def _bullets(
    reason: FetchReason,
    *,
    flow: Flow | None = None,
    directory: StoreDirectory | None = None,
    taught_portal: bool = False,
) -> list[str]:
    """Return the bullets of the message for one fetcher's final ``reason``."""
    text = manual_message(
        _reading(),
        flow or _flow(),
        [Attempt(PORTAL_FETCHER, reason)],
        StoreFacts(directory or _with_store(), taught_portal),
    )
    return [line for line in text.splitlines() if line.startswith("•")]


@pytest.mark.parametrize(
    ("reason", "bullet"),
    [
        (FetchReason.NOT_FOUND_YET, FETCH_NOT_FOUND_LINE),
        (FetchReason.NOT_FOUND, FETCH_NOT_FOUND_LINE),
        (FetchReason.MISSING_DOCS, FETCH_NOT_FOUND_LINE),
        (FetchReason.NO_URL, None),
        (FetchReason.NO_PORTAL, FETCH_NO_PORTAL_LINE),
        (FetchReason.NO_WEBSITE, MESSAGES["BR-F11"]),
        (FetchReason.PORTAL_INACTIVE, FETCH_PORTAL_TODO_LINE),
        (FetchReason.CAPTCHA_UNSOLVABLE, MESSAGES["BR-F04"]),
        (FetchReason.CAPTCHA_TIMEOUT, MESSAGES["BR-F29"]),
        (FetchReason.TECHNICAL, FETCH_TECHNICAL_LINE),
        (FetchReason.TIMEOUT, FETCH_TECHNICAL_LINE),
        (FetchReason.GUARD_BLOCKED, MESSAGES["BR-F08"]),
        (FetchReason.XML_INVALID, MESSAGES["BR-F09"]),
        (FetchReason.XML_MISMATCH, MESSAGES["BR-F06"]),
        (FetchReason.AUTH_REQUIRED, FETCH_AUTH_LINE),
    ],
)
def test_each_reason_renders_its_table_bullet(reason: FetchReason, bullet: str | None) -> None:
    """BR-F07 (S7.4): each final reason renders the bullet the step's table gives it."""
    expected = [] if bullet is None else [bullet.format(**_placeholders())]

    assert _bullets(reason) == expected


def test_captcha_timeout_bullet_wins_over_a_broken_portal() -> None:
    """BR-F29, BR-F03: a broken portal's technical line does not replace the captcha timeout bullet."""
    text = manual_message(
        _reading(),
        _flow(),
        [Attempt(PORTAL_FETCHER, FetchReason.CAPTCHA_TIMEOUT)],
        StoreFacts(_with_store(), False, portal_broken=True),
    )

    assert MESSAGES["BR-F29"].format(portal=f"de {COMERCIO}") in text


def _placeholders() -> dict[str, str]:
    """Return the synthetic values the BR-F templates fill in."""
    return {"fetcher": fetcher_desc(PORTAL_FETCHER), "portal": f"de {COMERCIO}", "comercio": COMERCIO}


def test_br_f01_is_added_when_the_flow_lacks_sunat_sol() -> None:
    """BR-F07 (S7.4): a flow without sunat_sol adds BR-F01's bullet after the fetcher bullets."""
    bullets = _bullets(FetchReason.NOT_FOUND, flow=_flow((PORTAL_FETCHER,)))

    assert bullets[-1] == MESSAGES["BR-F01"]


def test_br_f01_is_absent_on_the_owners_own_company_invoice() -> None:
    """BR-F01, D153: an invoice of the owner's own company never gets the "no aplica" SUNAT line."""
    text = manual_message(
        _reading(),
        _flow((PORTAL_FETCHER,)),
        [Attempt(PORTAL_FETCHER, FetchReason.NOT_FOUND)],
        StoreFacts(_with_store(), taught_portal=False, own_company=True),
    )

    assert MESSAGES["BR-F01"] not in text


def test_a_registered_receipt_gets_the_photo_text_that_asks_for_nothing() -> None:
    """BR-F07, D260: a receipt capture registered with its photo says so and offers the PDF, no task."""
    attempts = [Attempt(PORTAL_FETCHER, FetchReason.NOT_FOUND)]
    facts = StoreFacts(_with_store(), taught_portal=False)

    plain = manual_message(_reading(), _flow(), attempts, facts)
    registered = manual_message(_reading(), _flow(), attempts, facts, registered=True)

    assert "lo registré con su foto" in registered
    assert "lo registré con su foto" not in plain
    assert "aún puedes enviarme" in registered
    assert "Portal del comercio: no encontré el comprobante" in registered


def test_br_f01_is_absent_when_the_flow_has_sunat_sol() -> None:
    """BR-F07 (S7.4): a flow with sunat_sol does not add BR-F01's bullet."""
    bullets = _bullets(FetchReason.NOT_FOUND)

    assert MESSAGES["BR-F01"] not in bullets


def test_two_attempts_of_one_fetcher_give_one_bullet_from_the_last_reason() -> None:
    """BR-F07 (S7.4): two attempts of one fetcher give one bullet, from its last reason."""
    attempts = [
        Attempt(PORTAL_FETCHER, FetchReason.NOT_FOUND_YET),
        Attempt(PORTAL_FETCHER, FetchReason.XML_INVALID),
    ]

    text = manual_message(_reading(), _flow(), attempts, StoreFacts(_with_store(), taught_portal=False))

    bullets = [line for line in text.splitlines() if line.startswith("•")]
    assert bullets == [MESSAGES["BR-F09"].format(fetcher=fetcher_desc(PORTAL_FETCHER))]


def test_bullet_order_follows_each_fetcher_first_attempt() -> None:
    """BR-F07 (S7.4): bullets follow the order in which each fetcher was first tried."""
    attempts = [
        Attempt("email_inbox", FetchReason.AUTH_REQUIRED),
        Attempt(PORTAL_FETCHER, FetchReason.NO_PORTAL),
        Attempt("email_inbox", FetchReason.AUTH_REQUIRED),
    ]

    text = manual_message(_reading(), _flow(), attempts, StoreFacts(_with_store(), taught_portal=False))

    bullets = [line for line in text.splitlines() if line.startswith("•")]
    assert bullets == [FETCH_AUTH_LINE, FETCH_NO_PORTAL_LINE]


@pytest.mark.parametrize(
    ("directory", "portal"),
    [
        (_directory(_store(), _portal()), f"de {COMERCIO}"),
        (_directory(_store(), _portal(url=None)), f"de {COMERCIO}"),
        (_directory(_store(portal=None), None), f"de {COMERCIO}"),
        (_directory(None, None), "del comercio"),
    ],
)
def test_portal_placeholder_names_the_comercio_never_the_host(directory: StoreDirectory, portal: str) -> None:
    """D208, BR-F07: {portal} is "de" and the comercio, else "del comercio"; never the portal's host."""
    bullets = _bullets(FetchReason.PORTAL_INACTIVE, directory=directory)

    assert bullets == [FETCH_PORTAL_TODO_LINE.format(portal=portal)]
    assert PORTAL_HOST not in bullets[0]


def test_docs_needed_text_names_the_docs_the_fetcher_bullets_and_the_mailbox() -> None:
    """D190, BR-F13: the text names the missing docs, the bullets tried, the mailbox and the offer."""
    attempts = [
        Attempt("qr_url", FetchReason.NO_URL),
        Attempt(PORTAL_FETCHER, FetchReason.NO_PORTAL),
    ]

    text = docs_needed_text(
        7,
        _reading(),
        _flow(inbox=_inbox()),
        attempts,
        StoreFacts(_with_store(), taught_portal=False),
        LookTimes(datetime(2026, 1, 2, 14, 5, tzinfo=UTC), date(2026, 1, 1)),
    )

    assert text == (
        "⏳ Comprobante #7: no pude descargar el PDF y el XML.\n"
        "Ya busqué:\n"
        "• Portal del comercio: no lo conozco\n"
        "Mientras tanto, reviso tu Gmail hasta mañana a las 14:05 por si el comercio te lo envió; "
        "si llega, lo archivo solo y te aviso.\n"
        "¿Cómo seguimos?"
    )


@pytest.mark.parametrize(
    ("also", "expected"),
    [("graph", "reviso tu Gmail y tu Outlook hasta"), ("gmail", "reviso tu Gmail hasta")],
)
def test_docs_needed_text_names_each_kind_of_mailbox_once(
    also: Literal["gmail", "graph"], expected: str
) -> None:
    """BR-F13, D278: a flow with two mailboxes names both kinds, and one kind only once."""
    inbox = _inbox().model_copy(update={"also": (InboxAccount(provider=also, account="second"),)})

    text = docs_needed_text(
        7,
        _reading(),
        _flow(inbox=inbox),
        [],
        StoreFacts(_with_store(), taught_portal=False),
        LookTimes(datetime(2026, 1, 2, 14, 5, tzinfo=UTC), date(2026, 1, 1)),
    )

    assert expected in text


def test_docs_needed_text_drops_the_search_line_without_a_bullet() -> None:
    """D190, BR-F13: only a qr_url with no link leaves no "Ya busqué:" line and no blank line."""
    text = docs_needed_text(
        7,
        _reading(),
        _flow(inbox=_inbox()),
        [Attempt("qr_url", FetchReason.NO_URL)],
        StoreFacts(_with_store(), taught_portal=False),
        LookTimes(datetime(2026, 1, 2, 14, 5, tzinfo=UTC), date(2026, 1, 1)),
    )

    assert "Ya busqué:" not in text
    assert "\n\n" not in text
    assert text == (
        "⏳ Comprobante #7: no pude descargar el PDF y el XML.\n"
        "Mientras tanto, reviso tu Gmail hasta mañana a las 14:05 por si el comercio te lo envió; "
        "si llega, lo archivo solo y te aviso.\n"
        "¿Cómo seguimos?"
    )


@pytest.mark.parametrize(
    ("last_at", "today", "last_desc"),
    [
        (datetime(2026, 11, 24, 14, 5, tzinfo=UTC), date(2026, 11, 24), "hoy a las 14:05"),
        (datetime(2026, 11, 25, 12, 20, tzinfo=UTC), date(2026, 11, 24), "mañana a las 12:20"),
        (datetime(2026, 11, 26, 9, 0, tzinfo=UTC), date(2026, 11, 24), "el 26/11 a las 09:00"),
    ],
)
def test_docs_needed_text_words_the_last_look_against_the_owner_date(
    last_at: datetime, today: date, last_desc: str
) -> None:
    """D190, BR-F13: the last look reads hoy, mañana or a date, and the offer closes the text."""
    text = docs_needed_text(
        7,
        _reading(),
        _flow(inbox=_inbox()),
        [Attempt(PORTAL_FETCHER, FetchReason.NO_PORTAL)],
        StoreFacts(_with_store(), taught_portal=False),
        LookTimes(last_at, today),
    )

    assert text.startswith("⏳ Comprobante #7: no pude descargar el PDF y el XML.")
    assert "Próxima revisión" not in text
    assert f"Mientras tanto, reviso tu Gmail hasta {last_desc} por si el comercio te lo envió" in text
    assert text.splitlines()[-1] == "¿Cómo seguimos?"


def test_docs_needed_text_names_outlook_for_a_graph_inbox() -> None:
    """D190, BR-F13: a graph inbox reads "tu Outlook"."""
    text = docs_needed_text(
        7,
        _reading(),
        _flow(inbox=_inbox("graph")),
        [Attempt(PORTAL_FETCHER, FetchReason.NO_PORTAL)],
        StoreFacts(_with_store(), taught_portal=False),
        LookTimes(
            datetime(2026, 11, 25, 12, 20, tzinfo=UTC),
            date(2026, 11, 24),
        ),
    )

    assert "Mientras tanto, reviso tu Outlook hasta mañana a las 12:20" in text


def test_docs_needed_text_needs_a_flow_with_an_inbox() -> None:
    """D190, BR-F13: a flow without email_inbox raises ValueError."""
    with pytest.raises(ValueError, match="BR-F13 needs a flow with an email_inbox"):
        docs_needed_text(
            7,
            _reading(),
            _flow(),
            [Attempt(PORTAL_FETCHER, FetchReason.NO_PORTAL)],
            StoreFacts(_with_store(), taught_portal=False),
            LookTimes(
                datetime(2026, 11, 25, 12, 20, tzinfo=UTC),
                date(2026, 11, 24),
            ),
        )


def test_br_f11_uses_a_generic_comercio_without_a_store() -> None:
    """BR-F07 (S7.4): BR-F11 names the store's first brand, or a generic comercio without a store."""
    assert _bullets(FetchReason.NO_WEBSITE, directory=_directory(None, None)) == [
        MESSAGES["BR-F11"].format(comercio="el comercio")
    ]


def test_a_taught_portal_changes_the_no_portal_bullet_in_br_f07() -> None:
    """D208, BR-F07: NO_PORTAL with an approved taught link says the portal was taught."""
    assert _bullets(FetchReason.NO_PORTAL, taught_portal=True) == [FETCH_TAUGHT_PORTAL_LINE]


def test_a_taught_portal_changes_the_no_portal_bullet_in_br_f13() -> None:
    """D208, BR-F13: NO_PORTAL with an approved taught link says the portal was taught."""
    text = docs_needed_text(
        7,
        _reading(),
        _flow(inbox=_inbox()),
        [Attempt(PORTAL_FETCHER, FetchReason.NO_PORTAL)],
        StoreFacts(_with_store(), taught_portal=True),
        LookTimes(datetime(2026, 1, 2, 14, 5, tzinfo=UTC), date(2026, 1, 1)),
    )

    assert FETCH_TAUGHT_PORTAL_LINE in text.splitlines()
    assert FETCH_NO_PORTAL_LINE not in text


def test_no_taught_portal_keeps_the_fixed_no_portal_bullet() -> None:
    """D208, BR-F07: NO_PORTAL without a taught link still says the portal is unknown."""
    assert _bullets(FetchReason.NO_PORTAL, taught_portal=False) == [FETCH_NO_PORTAL_LINE]


def test_perunio_missing_docs_says_technical_and_maybe_charged_not_not_found() -> None:
    """BR-F07, R-S5: a Perunio failure after the request left is told as technical, never as "not found"."""
    text = manual_message(
        _reading(),
        _flow(),
        [Attempt(PERUNIO_FETCHER, FetchReason.MISSING_DOCS)],
        StoreFacts(_with_store(), False),
    )

    assert FETCH_PERUNIO_UNCONFIRMED_LINE in text
    assert "no encontré el comprobante" not in text


def test_a_portal_missing_docs_stays_not_found() -> None:
    """BR-F07: only Perunio's missing_docs gets the charged-maybe bullet."""
    assert _bullets(FetchReason.MISSING_DOCS) == [FETCH_NOT_FOUND_LINE.format(**_placeholders())]


def _br_f13(facts: StoreFacts, reason: FetchReason = FetchReason.NO_PORTAL) -> str:
    """Return BR-F13's text for one portal attempt that ended in ``reason``."""
    return docs_needed_text(
        7,
        _reading(),
        _flow(inbox=_inbox()),
        [Attempt(PORTAL_FETCHER, reason)],
        facts,
        LookTimes(datetime(2026, 1, 2, 14, 5, tzinfo=UTC), date(2026, 1, 1)),
    )


def test_a_person_only_taught_portal_says_so_in_br_f07() -> None:
    """BR-F04, D270: an approved link whose page only a person can use reads as BR-F04, not "todavía"."""
    facts = StoreFacts(_directory(), taught_portal=True, person_only=True)
    text = manual_message(_reading(), _flow(), [Attempt(PORTAL_FETCHER, FetchReason.NO_PORTAL)], facts)

    assert [line for line in text.splitlines() if line.startswith("•")] == [
        "• Portal del comercio: solo lo puede usar una persona"
    ]
    assert "todavía" not in text
    assert PERSON_ONLY_REQUEST not in text


def test_a_not_yet_taught_portal_keeps_the_todavia_bullet() -> None:
    """D208, D270: a taught link that is not person-only still reads "todavía no sé consultarlo"."""
    facts = StoreFacts(_directory(), taught_portal=True, person_only=False, ask_pdf=True)
    text = _br_f13(facts)

    assert FETCH_TAUGHT_PORTAL_LINE in text.splitlines()
    assert PERSON_ONLY_REQUEST not in text


def test_a_person_only_taught_portal_asks_for_the_pdf_in_br_f13_with_the_link() -> None:
    """BR-F13, D270: with the link button the bullet also asks to open it and send the PDF."""
    text = _br_f13(StoreFacts(_directory(), taught_portal=True, person_only=True, ask_pdf=True))

    assert (
        f"• Portal del comercio: solo lo puede usar una persona. {PERSON_ONLY_REQUEST}" in text.splitlines()
    )


def test_a_person_only_taught_portal_asks_nothing_in_br_f13_without_the_link() -> None:
    """BR-F13, D270: with no link button the request has nothing to point at, so it is left out."""
    text = _br_f13(StoreFacts(_directory(), taught_portal=True, person_only=True, ask_pdf=False))

    assert "• Portal del comercio: solo lo puede usar una persona" in text.splitlines()
    assert PERSON_ONLY_REQUEST not in text


def test_a_card_with_recaptcha_reads_like_a_person_only_taught_link() -> None:
    """BR-F04, D270: a store card's reCAPTCHA gives the same bullet wording, with the request in BR-F13."""
    assert _bullets(FetchReason.CAPTCHA_UNSOLVABLE) == [MESSAGES["BR-F04"].format(portal=f"de {COMERCIO}")]
    text = _br_f13(StoreFacts(_with_store(), False, ask_pdf=True), FetchReason.CAPTCHA_UNSOLVABLE)

    expected = f"{MESSAGES['BR-F04'].format(portal=f'de {COMERCIO}')}. {PERSON_ONLY_REQUEST}"
    assert expected in text.splitlines()


def test_the_photo_text_keeps_asking_nothing_for_a_person_only_store() -> None:
    """BR-F07_photo, D260, D270: the registered text never asks for the PDF, even for a person-only page."""
    facts = StoreFacts(_directory(), taught_portal=True, person_only=True, own_company=True)
    text = manual_message(
        _reading(), _flow(), [Attempt(PORTAL_FETCHER, FetchReason.NO_PORTAL)], facts, registered=True
    )

    assert "solo lo puede usar una persona" in text
    assert PERSON_ONLY_REQUEST not in text
