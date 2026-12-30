"""The questions the pipeline asks and their buttons (BR-R03, BR-R04, BR-R09, BR-D06, D125).

Each builder is pure: it returns the es-PE text from the catalog and the buttons that
carry the answer back, with ids ``"<invoice_id>:<action>[:<choice>:<menu>]"`` (R-3.5).
"""

from __future__ import annotations

import hashlib
from collections.abc import Awaitable, Callable, Collection, Mapping, Sequence
from decimal import Decimal
from pathlib import Path
from typing import Any

from psycopg import AsyncConnection

from invoicebot.channels.base import MENU_MAX, Button, ButtonPress, InboundMessage
from invoicebot.channels.buttons import button_id, command_button_id
from invoicebot.config.models import Config, Flow, Store
from invoicebot.extract.fields import REQUIRED, Reading
from invoicebot.extract.ubl import invoice_buyer
from invoicebot.extract.validate import buyer_document_type
from invoicebot.pipeline.field_ask import EDIT_ACTION, field_buttons
from invoicebot.routing.router import RULE_ASK
from invoicebot.rules.messages_es import (
    BUTTON_CANCEL,
    BUTTON_CHANGE,
    BUTTON_CONFIRM,
    BUTTON_CONTINUE,
    BUTTON_DONT_KNOW,
    BUTTON_EDIT,
    BUTTON_FIX,
    BUTTON_FIX_BUYER,
    BUTTON_LATER,
    BUTTON_PERUNIO,
    BUTTON_RETRY,
    BUTTON_SEND_PDF,
    BUTTON_TEACH_PORTAL,
    BUTTON_THIS_ONE,
    BUTTON_VOID,
    BUTTON_WRITE_PORTAL,
    BUTTON_YES,
    BUYER_DOC_LABEL,
    DEFAULT_BUYER_DOC_LABEL,
    MESSAGES,
    buyer_desc,
    tipo_phrase,
)
from invoicebot.text import replace_unsafe_chars

#: The button actions routing asks with (R-3.5); the actions that answer them import these.
PICK_ACTION = "pick"
YES_ACTION = "yes"
CHANGE_ACTION = "change"
#: BR-R11's [Corregir cliente]: it asks for the buyer's document (D246).
FIX_BUYER_ACTION = "fix_buyer"
BRAND_ACTION = "brand"
CONTINUE_ACTION = "continue"
CANCEL_ACTION = "cancel"
#: D206: the [📎 Ver documentos] button's action: it posts the documents the flow kept.
DOCS_ACTION = "docs"
#: The [Ver #{id}] button's action: it answers like ``/estado {id}`` (D188).
STATUS_ACTION = "status"
#: The [Sí] that accepts a BR-V02/BR-V06 comprobante (D125).
INVALID_OK_ACTION = "invalid_ok"
#: D126's [Confirmar]: the sender accepts the routed summary before validation.
CONFIRM_ACTION = "confirm"
#: BR-F13's offered actions: send the PDF or teach the portal (D189). A [⏳] press answers
#: ``WAIT_MAIL_ACTION`` only from a message sent before D190.
SEND_PDF_ACTION = "send_pdf"
TEACH_PORTAL_ACTION = "teach_portal"
WAIT_MAIL_ACTION = "wait_mail"
#: R-K46: "Después" leaves any question open and changes nothing.
LATER_ACTION = "later"
#: BR-F13: the question asking the sender for the documents no fetcher could get.
RULE_DOCS_NEEDED = "BR-F13"
#: /reprocesar's reply, kept on the invoice: a later fetch round sends BR-F13 again (D232).
RULE_REPROCESS = "REPROCESS_STARTED"
#: The admins' notice with a QR link ``qr_url`` did not follow (BR-F31, D250). It asks nothing.
RULE_LINK_BLOCKED = "BR-F31"
#: The rule ids of the questions only routing asks.
RULE_BUYER = "BR-R04"
RULE_BRAND = "BR-R09"
RULE_OTHER_COMPANY = "BR-R11"
RULE_TIPO = "BR-R12"
#: BR-D09: the documents the invoice still lacks.
RULE_MISSING_DOCS = "BR-D09"
RULE_CAP = "BR-D06"
#: BR-F30: the stored XML names another buyer, asked at delivery (D246).
RULE_XML_BUYER = "BR-F30"
#: BR-F30's [Sí].
XML_OK_ACTION = "xml_ok"
#: Answer keys for BR-F30 (D246): the XML buyer the sender accepted, and the buyer of an XML
#: the fetch dropped for want of the PDF.
XML_BUYER_KEY = "xml_buyer"
XML_SEEN_KEY = "xml_seen"
#: The stored answers of BR-D06: the total the sender accepted, and the total asked about
#: at delivery, whose [Continuar] goes back to delivery (R-7.13).
CAP_TOTAL_KEY = "cap_total"
CAP_ASKED_KEY = "cap_asked"
#: The confirmation question's rule when BR-E03's date check did not ask it (D126).
RULE_CONFIRM = "BR-S10"
#: The sources whose field was read from the printed document (D189): a required field
#: from one of these makes the summary doubtful and worth its buttons.
PRINTED_SOURCES = frozenset({"ocr", "llm"})
#: BR-F14, BR-F02 and BR-F15's button ids: ``u<invoice_id>:yes``, ``u<invoice_id>:fix``
#: and ``u<invoice_id>:dk`` (D191). ``u`` starts no other id: invoice ids start with a
#: digit, payments with ``p`` and BR-S06 with ``t``.
OFFER_BUTTON_PREFIX = "u"
BUTTON_YES_SUFFIX = "yes"
BUTTON_FIX_SUFFIX = "fix"
BUTTON_DONT_KNOW_SUFFIX = "dk"

#: An action applied to its invoice in the caller's transaction; the resolved press carries
#: the choice and its menu. It returns the photo files whose rows it cleared, for the
#: caller to delete after commit (R-9.7).
type Action = Callable[
    [AsyncConnection[Any], int, InboundMessage, ButtonPress, frozenset[str]],
    Awaitable[tuple[Path, ...]],
]


def candidate_flows(
    profile_flows: Collection[str], flows: Mapping[str, Flow], tipo: str
) -> list[tuple[str, Flow]]:
    """Return the sender's flows that accept ``tipo``, in config order (BR-R03)."""
    return [
        (flow_id, flow)
        for flow_id, flow in flows.items()
        if flow_id in profile_flows and tipo in flow.accepted_tipos
    ]


def flow_question(
    invoice_id: int,
    reading: Reading,
    candidates: Sequence[tuple[str, Flow]],
    menu: int,
    buyer_name: str | None = None,
) -> tuple[str, list[Button]]:
    """Return BR-R03's question, one [pick] button per candidate flow, then [Cancelar].

    ``buyer_name`` is the padrón's razón social for the buyer's RUC, when it is known.

    Menu number ``menu`` tells a press on this question apart from one on an older ask (R-3.5).
    """
    buyer = buyer_desc(
        reading.value("tipo") or "",
        reading.value("tipo_doc_adq") or "",
        reading.value("num_doc_adq") or "",
        buyer_name,
    )
    buttons = [
        Button(id=button_id(invoice_id, PICK_ACTION, choice, menu), title=flow.label)
        for choice, (_flow_id, flow) in enumerate(candidates)
    ]
    buttons.append(Button(id=button_id(invoice_id, CANCEL_ACTION), title=BUTTON_CANCEL))
    return MESSAGES[RULE_ASK].format(buyer_desc=buyer), buttons


def other_company_question(
    invoice_id: int, reading: Reading, buyer_name: str | None = None
) -> tuple[str, list[Button]]:
    """Return BR-R11's question and its [Corregir cliente] / [Cancelar] buttons; no flow is offered (D246).

    ``buyer_name`` is the padrón's razón social for the buyer's RUC, when it is known.
    """
    buyer = buyer_desc(
        reading.value("tipo") or "",
        reading.value("tipo_doc_adq") or "",
        reading.value("num_doc_adq") or "",
        buyer_name,
    )
    buttons = [
        Button(id=button_id(invoice_id, FIX_BUYER_ACTION), title=BUTTON_FIX_BUYER),
        Button(id=button_id(invoice_id, CANCEL_ACTION), title=BUTTON_CANCEL),
    ]
    return MESSAGES[RULE_OTHER_COMPANY].format(buyer_desc=buyer), buttons


def buyer_question(
    invoice_id: int, reading: Reading, flow: Flow | None, menu: int
) -> tuple[str, list[Button]]:
    """Return BR-R04's question and its [Sí] / [Cambiar] / [Cancelar] buttons.

    With no ``flow`` it names none, so no tap can pick a flow past a refusal (D246).

    [Sí] and [Cambiar] carry menu number ``menu``, so a press on an older ask is told apart
    and never confirms a buyer number this question did not show (D220, D226).
    """
    doc_label = BUYER_DOC_LABEL.get(reading.value("tipo_doc_adq") or "", DEFAULT_BUYER_DOC_LABEL)
    key = RULE_BUYER if flow is not None else f"{RULE_BUYER}_buyer"
    text = MESSAGES[key].format(
        doc_label=doc_label, num_doc_adq=reading.value("num_doc_adq") or "", flow=flow
    )
    return text, _yes_change_buttons(invoice_id, menu)


def tipo_question(invoice_id: int, tipo: str, menu: int) -> tuple[str, list[Button]]:
    """Return BR-R12's question about an inferred ``tipo`` and its [Sí] / [Cambiar] / [Cancelar] (D246)."""
    return MESSAGES[RULE_TIPO].format(tipo_desc=tipo_phrase(tipo)), _yes_change_buttons(invoice_id, menu)


def _yes_change_buttons(invoice_id: int, menu: int) -> list[Button]:
    """Return [Sí] and [Cambiar] of menu ``menu``, then [Cancelar]."""
    return [
        Button(id=button_id(invoice_id, YES_ACTION, 0, menu), title=BUTTON_YES),
        Button(id=button_id(invoice_id, CHANGE_ACTION, 0, menu), title=BUTTON_CHANGE),
        Button(id=button_id(invoice_id, CANCEL_ACTION), title=BUTTON_CANCEL),
    ]


def brand_question(invoice_id: int, store: Store, menu: int) -> tuple[str, list[Button]]:
    """Return BR-R09's question for the issuer's store, one [brand] button per comercio, then [Cancelar].

    Menu number ``menu`` tells a press on this question apart from one on an older ask (R-3.5).
    """
    buttons = [
        Button(id=button_id(invoice_id, BRAND_ACTION, choice, menu), title=brand.comercio)
        for choice, brand in enumerate(store.brands)
    ]
    buttons.append(Button(id=button_id(invoice_id, CANCEL_ACTION), title=BUTTON_CANCEL))
    return MESSAGES[RULE_BRAND].format(razon_social=store.razon_social), buttons


def cap_question(total: Decimal | None, flow: Flow, invoice_id: int) -> tuple[str, list[Button]] | None:
    """Return BR-D06's question and its two buttons when the total is above the cap (R-7.13)."""
    if flow.reimbursement is None:
        return None
    if total is None or total <= flow.reimbursement.cap:
        return None
    cap = f"{flow.reimbursement.cap:.2f}"
    buttons = [
        Button(id=button_id(invoice_id, CONTINUE_ACTION), title=BUTTON_CONTINUE),
        Button(id=button_id(invoice_id, CANCEL_ACTION), title=BUTTON_CANCEL),
    ]
    return MESSAGES[RULE_CAP].format(total=f"{total:.2f}", cap=cap), buttons


def other_xml_buyer(cfg: Config, reading: Reading, data: bytes) -> str | None:
    """Return the buyer the XML names when it is not the invoice's (BR-F30, D246).

    A reading with no buyer is compared with our own documents. An XML naming no buyer, or a
    placeholder of zeros and dashes, names nobody else.

    Raises:
        XmlRejected: as :func:`invoice_buyer` does.
    """
    return other_buyer(cfg, reading, replace_unsafe_chars(invoice_buyer(data) or "").strip())


def names_nobody(number: str) -> bool:
    """Return whether a buyer number is empty or a placeholder of zeros and dashes."""
    return not number.strip("0-")


def other_buyer(cfg: Config, reading: Reading, found: str) -> str | None:
    """Return ``found``, a buyer a document names, when it is not the invoice's (BR-F30)."""
    if names_nobody(found):
        return None
    buyer = reading.value("num_doc_adq")
    expected = (buyer,) if buyer else (cfg.owner.ruc, cfg.work.ruc, cfg.owner.dni)
    return None if found in expected else found


def xml_buyer_question(invoice_id: int, tipo: str, buyer: str, menu: int) -> tuple[str, list[Button]]:
    """Return BR-F30's question naming the XML's ``buyer``, with [Sí] and [Cancelar] (D246)."""
    desc = buyer_desc(tipo, buyer_document_type(buyer) or "", buyer)
    buttons = [
        Button(id=button_id(invoice_id, XML_OK_ACTION, 0, menu), title=BUTTON_YES),
        Button(id=button_id(invoice_id, CANCEL_ACTION), title=BUTTON_CANCEL),
    ]
    return MESSAGES[RULE_XML_BUYER].format(buyer_desc=desc), buttons


def invalid_question(invoice_id: int, rule_id: str) -> tuple[str, list[Button]]:
    """Return BR-V02/BR-V06's question and its [Sí] / [Cancelar] buttons (D125)."""
    buttons = [
        Button(id=button_id(invoice_id, INVALID_OK_ACTION), title=BUTTON_YES),
        Button(id=button_id(invoice_id, CANCEL_ACTION), title=BUTTON_CANCEL),
    ]
    return MESSAGES[rule_id], buttons


def summary_buttons(invoice_id: int, reading: Reading, review: Sequence[str]) -> list[Button]:
    """Return the moving summary's field buttons, [✏️ Corregir] and [✖️ Anular], or none (R-3.4, D189, D215).

    The buttons appear only when a required field (R-2.13) was read from the printed
    text. Then there is one ``✏️ {field_desc}`` button per field of ``⚠️ Revisa`` (``review``,
    from ``review_fields``), in its order, before the two. A summary whose required fields
    all came from the QR, an XML, the padrón or the sender is not asking the sender for
    anything, so it carries no buttons; ``/cancelar {id}`` still works. A reading SUNAT
    confirmed keeps them while ``review`` names anything (D244).
    """
    sources = {field.source for name in REQUIRED if (field := reading.fields.get(name)) is not None}
    printed = bool(sources & PRINTED_SOURCES)
    if not printed and not (review and "sunat" in sources):
        return []
    return [*field_buttons(invoice_id, review), *_edit_cancel(invoice_id, BUTTON_FIX, BUTTON_VOID)]


def unreadable_buttons(invoice_id: int) -> list[Button]:
    """Return BR-E01's [Editar] and [Cancelar] buttons (BR-E01, D188)."""
    return _edit_cancel(invoice_id, BUTTON_EDIT, BUTTON_CANCEL)


def confirm_buttons(invoice_id: int) -> list[Button]:
    """Return the confirmation's [Confirmar], [Editar] and [Cancelar] buttons (D126, R-3.4)."""
    return [
        Button(id=button_id(invoice_id, CONFIRM_ACTION), title=BUTTON_CONFIRM),
        *_edit_cancel(invoice_id, BUTTON_EDIT, BUTTON_CANCEL),
    ]


def docs_needed_buttons(invoice_id: int, offer_portal: bool, *, perunio: bool = False) -> list[Button]:
    """Return BR-F13's [🔗] first when offered, then [📎], [🔎] when Perunio may be tried again, [Después].

    D190, R-K46, R-S5.
    """
    buttons: list[Button] = []
    if offer_portal:
        buttons.append(Button(id=button_id(invoice_id, TEACH_PORTAL_ACTION), title=BUTTON_TEACH_PORTAL))
    buttons.append(Button(id=button_id(invoice_id, SEND_PDF_ACTION), title=BUTTON_SEND_PDF))
    if perunio:
        buttons.append(Button(id=command_button_id("perunio", str(invoice_id)), title=BUTTON_PERUNIO))
    buttons.append(later_button(invoice_id))
    return buttons


def later_button(invoice_id: int) -> Button:
    """Return [Después], which leaves the question open and changes nothing (R-K46)."""
    return Button(id=button_id(invoice_id, LATER_ACTION), title=BUTTON_LATER)


#: Hex characters of the offered URL's SHA-256 in [Sí]'s id (D191).
URL_DIGEST_CHARS = 12


def offer_press_id(invoice_id: int, suffix: str) -> str:
    """Return a BR-F14, BR-F02 or BR-F15 press id: ``u<invoice_id>:<suffix>`` (D191)."""
    return f"{OFFER_BUTTON_PREFIX}{invoice_id}:{suffix}"


def dont_know_button(invoice_id: int) -> Button:
    """Return the [No sé] button BR-F14, BR-F02 and BR-F15's questions carry (D191)."""
    return Button(id=offer_press_id(invoice_id, BUTTON_DONT_KNOW_SUFFIX), title=BUTTON_DONT_KNOW)


def yes_press_suffix(url: str) -> str:
    """Return [Sí]'s suffix, which names the offered URL so an older offer's [Sí] is stale (D191)."""
    return f"{BUTTON_YES_SUFFIX}:{hashlib.sha256(url.encode()).hexdigest()[:URL_DIGEST_CHARS]}"


def offer_buttons(invoice_id: int, url: str) -> list[Button]:
    """Return BR-F14's [✅ Sí, es este], [✏️ Corregir] and [No sé] buttons, in that order (D191)."""
    return [
        Button(id=offer_press_id(invoice_id, yes_press_suffix(url)), title=BUTTON_THIS_ONE),
        Button(id=offer_press_id(invoice_id, BUTTON_FIX_SUFFIX), title=BUTTON_FIX),
        dont_know_button(invoice_id),
    ]


def ask_portal_buttons(invoice_id: int) -> list[Button]:
    """Return BR-F02's [✏️ Lo escribo] and [No sé] buttons, in that order (D191)."""
    return [
        Button(id=offer_press_id(invoice_id, BUTTON_FIX_SUFFIX), title=BUTTON_WRITE_PORTAL),
        dont_know_button(invoice_id),
    ]


def _edit_cancel(invoice_id: int, edit_title: str, cancel_title: str) -> list[Button]:
    """Return the edit and cancel buttons with the given titles; the actions never change."""
    return [
        Button(id=button_id(invoice_id, EDIT_ACTION), title=edit_title),
        Button(id=button_id(invoice_id, CANCEL_ACTION), title=cancel_title),
    ]


def retry_button(invoice_id: int) -> Button:
    """Return [🔄 Reintentar], which runs ``/reprocesar <invoice_id>`` (BR-F07, BR-D03, BR-S03, D190)."""
    return Button(id=command_button_id("reprocesar", str(invoice_id)), title=BUTTON_RETRY)


def next_menu(flow_data: Mapping[str, Any], menu_key: str = "menu") -> int:
    """Return the menu number of the question about to be asked (R-3.5).

    It is the menu stored under ``menu_key`` plus one, so a press on an older menu is recognisably stale; an
    invoice that has not asked yet, or whose stored menu is not an int, starts at 0. It
    wraps after ``MENU_MAX`` so the button id stays valid.
    """
    menu = flow_data.get(menu_key)
    if isinstance(menu, bool) or not isinstance(menu, int):
        return 0
    return (menu + 1) % (MENU_MAX + 1)
