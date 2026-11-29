"""Decide and type the invoice values for a form the probe has read (D193).

:func:`plan_fills` decides every value before anything is typed, so a form that cannot
be filled completely is never touched. :func:`apply_fills` then types them. No invoice
value is logged or put in an exception message here.
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass
from decimal import Decimal
from typing import Literal

from playwright.async_api import Error as PlaywrightError
from playwright.async_api import Locator, Page
from playwright.async_api import TimeoutError as PlaywrightTimeoutError

from invoicebot.fetchers.base import FetchInvoice
from invoicebot.fetchers.browser.field_match import (
    DOC_ADQ_CODES,
    TIPO_CODES,
    date_text,
    doc_adq_option,
    tipo_option,
)
from invoicebot.fetchers.browser.form import click_calendar_day
from invoicebot.fetchers.browser.probe_controls import MAX_OPTIONS
from invoicebot.fetchers.browser.probe_protocol import (
    CALENDAR_CELL_TEMPLATE,
    CALENDAR_PREV_SELECTOR,
    DOC_ADQ_ITEM_OPTION_TEMPLATE,
    DOC_ADQ_OPTION_TEMPLATE,
    MAX_FIELD_OPTIONS,
    TIPO_ITEM_OPTION_TEMPLATE,
    TIPO_OPTION_TEMPLATE,
    ProbedField,
    ValueName,
    safe_text,
)

#: What a text ``fecha`` input gets when it shows no placeholder (D193).
_DEFAULT_DATE_PLACEHOLDER = "dd/mm/yyyy"
#: The formats ``date_text`` and a date input give, ISO first (D219).
_DATE_FORMATS = ("%Y-%m-%d", "%d-%m-%Y", "%d/%m/%Y")
_CENTS = Decimal("0.01")
#: How long a custom dropdown may take to show its options (D219).
_OPTIONS_WAIT_MS = 2000
_OPTION_ROLE: Literal["option"] = "option"
#: The option templates of each value a select or pick chooses by a code, in the order a pick
#: tries them: by role and text, then rc-select's item by title (D219, specs/spikes/portal-generic.md).
_OPTION_TEMPLATES: dict[ValueName, tuple[str, ...]] = {
    "tipo": (TIPO_OPTION_TEMPLATE, TIPO_ITEM_OPTION_TEMPLATE),
    "doc_adq_label": (DOC_ADQ_OPTION_TEMPLATE, DOC_ADQ_ITEM_OPTION_TEMPLATE),
}
#: An element id the probe may put in an attribute selector: no quote, bracket or space.
_PLAIN_ID = re.compile(r"[A-Za-z][\w:.-]{0,200}")
_VISIBLE = " >> visible=true"
#: Any shown day cell of a date picker; its ``title`` must be an ISO date (D219).
_ANY_DAY_CELL = "td[title] >> visible=true"
_ISO_DATE = re.compile(r"\d{4}-\d{2}-\d{2}")


@dataclass(frozen=True)
class Fill:
    """One control and what goes into it (D193).

    ``kind`` ``text`` types ``text``; ``select`` picks the option at ``index``; ``pick``
    opens a custom dropdown and clicks the option ``text`` selects; ``calendar`` opens a
    date picker, steps back with ``prev`` until the day cell ``text`` shows and clicks it (D219).
    """

    selector: str
    kind: Literal["text", "select", "pick", "calendar"]
    text: str = ""
    index: int = 0
    prev: str = ""

    def __repr__(self) -> str:
        """Keep the typed value out of logs and tracebacks."""
        return f"Fill(selector={self.selector!r}, kind={self.kind!r})"


@dataclass(frozen=True)
class FillPlan:
    """The fills of a form, or the first field that cannot be filled (D193).

    ``blocked`` is None when every field with a value name has its fill in ``fills``;
    otherwise ``fills`` is empty and nothing may be typed. ``fields`` are the planned
    fields with what the plan learned: a ``tipo`` select or pick has its ``labels``,
    a pick also its ``options`` and ``option`` template (D219); empty when blocked.
    """

    fills: tuple[Fill, ...] = ()
    blocked: ProbedField | None = None
    fields: tuple[ProbedField, ...] = ()


@dataclass(frozen=True)
class _Planned:
    """One planned fill and the field as the plan leaves it (D219)."""

    fill: Fill
    field: ProbedField


async def plan_fills(page: Page, fields: Sequence[ProbedField], invoice: FetchInvoice) -> FillPlan:
    """Decide the fill of every field that has a value name, typing nothing (D193).

    Stops at the first such field that cannot be filled and names it in ``blocked``.
    Fields with no value name are left alone, including a select with one real option.

    Raises:
        PlaywrightError: the page could not be read.
    """
    fills: list[Fill] = []
    planned_fields: list[ProbedField] = []
    for field in fields:
        if field.value_name is None:
            planned_fields.append(field)
            continue
        planned = await _plan_one(page, field, field.value_name, invoice)
        if planned is None:
            return FillPlan(blocked=field)
        fills.append(planned.fill)
        planned_fields.append(planned.field)
    return FillPlan(fills=tuple(fills), fields=tuple(planned_fields))


async def apply_fills(page: Page, fills: Sequence[Fill]) -> None:
    """Type the planned values into the page, in order; nothing is submitted (D193).

    Raises:
        PlaywrightError: a control could not be filled, or a calendar never showed the day.
    """
    for fill in fills:
        if fill.kind == "select":
            await page.locator(fill.selector).select_option(index=fill.index)
        elif fill.kind == "pick":
            await _open_options(page, fill.selector)
            await page.locator(_visible(fill.text)).click()
        elif fill.kind == "calendar":
            if not await click_calendar_day(page, fill.selector, fill.text, fill.prev):
                raise PlaywrightError("the calendar never showed the invoice's day")
        else:
            await page.locator(fill.selector).fill(fill.text)


async def _plan_one(
    page: Page, field: ProbedField, name: ValueName, invoice: FetchInvoice
) -> _Planned | None:
    """Return the fill of one field with the field as planned, or None when it has no fitting value (D193)."""
    if field.kind == "select":
        return await _plan_select(page, field, name, invoice)
    if field.kind == "pick":
        return await _plan_pick(page, field, name, invoice)
    if name == "tipo" or (name == "num_doc_adq" and invoice.num_doc_adq is None):
        return None
    if name == "fecha":
        return await _plan_fecha(page, field, invoice)
    return _Planned(Fill(field.selector, "text", _plain_text(name, invoice)), field)


async def _plan_select(
    page: Page, field: ProbedField, name: ValueName, invoice: FetchInvoice
) -> _Planned | None:
    """Pick the select's option by index from its raw texts (D193).

    ``tipo`` uses :func:`tipo_option` and the buyer type :func:`doc_adq_option`; ``labels``
    records the option of every code the select names, not only the invoice's (D219). Any
    other value needs the option whose stripped text equals the value exactly (case and
    accents count); none equal gives None.
    """
    options = await _option_texts(page, field.selector)
    if name in _OPTION_TEMPLATES:
        coded = _coded_option(name, options, invoice)
        if coded is None:
            return None
        chosen, labels = coded
        fill = Fill(field.selector, "select", index=options.index(chosen))
        return _Planned(fill, field.model_copy(update={"labels": labels}))
    wanted = _plain_text(name, invoice)
    for index, text in enumerate(options):
        if text.strip() == wanted:
            return _Planned(Fill(field.selector, "select", index=index), field)
    return None


def _coded_option(
    name: ValueName, options: Sequence[str], invoice: FetchInvoice
) -> tuple[str, dict[str, str]] | None:
    """Return the option naming the invoice's ``tipo`` or buyer type, and every code's label (D219).

    The labels map each SUNAT code an option names to that option as safe text, so a
    learned entry also serves the issuer's next invoice of another code. An option whose
    safe text differs from its text is left out: the fetch would type a label the portal
    does not show. None when the invoice has no such code or its option is left out.
    """
    code = invoice.tipo if name == "tipo" else invoice.tipo_doc_adq
    find = tipo_option if name == "tipo" else doc_adq_option
    by_code = {
        known: chosen
        for known in (TIPO_CODES if name == "tipo" else DOC_ADQ_CODES)
        if (chosen := find(options, known)) is not None and safe_text(chosen) == " ".join(chosen.split())
    }
    if code is None or code not in by_code:
        return None
    return by_code[code], {known: safe_text(chosen) for known, chosen in by_code.items()}


async def _plan_pick(
    page: Page, field: ProbedField, name: ValueName, invoice: FetchInvoice
) -> _Planned | None:
    """Open a custom dropdown, read its options and choose the ``tipo`` or buyer type one (D219).

    Only those two are picked; the dropdown is closed again and nothing is chosen here. The
    option template is the first of the value's templates that names exactly one visible
    option. No options within the wait, none that names the code, or no fitting template
    gives None.
    """
    templates = _OPTION_TEMPLATES.get(name)
    if templates is None:
        return None
    try:
        texts = await _pick_option_texts(page, field.selector)
    except PlaywrightTimeoutError:
        return None
    coded = _coded_option(name, texts, invoice)
    if coded is None:
        return None
    chosen, labels = coded
    label = safe_text(chosen)
    try:
        template = await _option_template(page, field.selector, templates, label)
    except PlaywrightTimeoutError:
        return None
    if template is None:
        return None
    seen = tuple(text for text in (safe_text(option) for option in texts) if text)[:MAX_FIELD_OPTIONS]
    update = {"options": seen, "option": template, "labels": labels}
    fill = Fill(field.selector, "pick", text=_rendered(template, label))
    return _Planned(fill, field.model_copy(update=update))


async def _open_options(page: Page, selector: str) -> Locator:
    """Open a custom dropdown unless it is open, wait until its first option shows, return its options (D219).

    The options are those of the listbox the control's ``aria-controls`` names, so two
    dropdowns on one page never mix; such a listbox may keep its options hidden (rc-select's
    accessibility list), so they need only be attached. A control that names none uses the
    page's options, which must show.
    """
    control = page.locator(selector)
    listbox = await control.get_attribute("aria-controls")
    scoped = bool(listbox) and _PLAIN_ID.fullmatch(listbox or "") is not None
    options = (page.locator(f"[id='{listbox}']") if scoped else page).get_by_role(_OPTION_ROLE)
    if await control.get_attribute("aria-expanded") != "true" and not await options.first.is_visible():
        await control.click()
    await options.first.wait_for(state="attached" if scoped else "visible", timeout=_OPTIONS_WAIT_MS)
    return options


async def _pick_option_texts(page: Page, selector: str) -> list[str]:
    """Open a custom dropdown, read its option labels, capped, and close it again (D219).

    A control with ``aria-activedescendant`` is an ARIA combobox: rc-select's ``role=option``
    list holds the values and only a few at a time, so its labels are read by stepping the
    active option. Otherwise the options' texts are read.
    """
    options = await _open_options(page, selector)
    control = page.locator(selector)
    try:
        if await control.get_attribute("aria-activedescendant"):
            return await _walk_labels(page, control)
        return (await options.all_text_contents())[:MAX_OPTIONS]
    finally:
        await page.keyboard.press("Escape")


async def _walk_labels(page: Page, control: Locator) -> list[str]:
    """Step an open ARIA combobox with ArrowDown and read each active option's label (D219).

    The label is the option's ``aria-label``, else its text. The walk stops when an id
    repeats (the list wrapped or ended) or at ``MAX_OPTIONS``.
    """
    labels: list[str] = []
    seen: set[str] = set()
    while len(labels) < MAX_OPTIONS:
        active = await control.get_attribute("aria-activedescendant")
        if not active or active in seen or not _PLAIN_ID.fullmatch(active):
            break
        seen.add(active)
        option = page.locator(f"[id='{active}']")
        labels.append(await option.get_attribute("aria-label") or await option.text_content() or "")
        await page.keyboard.press("ArrowDown")
    return labels


async def _option_template(page: Page, selector: str, templates: Sequence[str], label: str) -> str | None:
    """Return the first template whose rendered selector names exactly one visible option (D219)."""
    await _open_options(page, selector)
    try:
        for template in templates:
            if await page.locator(_visible(_rendered(template, label))).count() == 1:
                return template
        return None
    finally:
        await page.keyboard.press("Escape")


def _rendered(template: str, label: str) -> str:
    """Return an option template with its placeholder replaced by ``label`` (D219)."""
    return template.format(tipo_label=label, doc_adq_label=label)


def _visible(selector: str) -> str:
    """Return ``selector`` narrowed to visible elements, once (D219)."""
    return selector if selector.endswith(_VISIBLE) else selector + _VISIBLE


async def _option_texts(page: Page, selector: str) -> list[str]:
    """Read the select's raw option texts from the page, capped (D193)."""
    texts = await page.locator(selector).locator("option").all_text_contents()
    return texts[:MAX_OPTIONS]


async def _plan_fecha(page: Page, field: ProbedField, invoice: FetchInvoice) -> _Planned | None:
    """Plan a date: a read-only text field by its calendar, any other by typing (D193, D219)."""
    if field.kind == "text" and await page.locator(field.selector).get_attribute("readonly") is not None:
        return await _plan_calendar(page, field, invoice)
    text = await _fecha_text(page, field, invoice)
    dated = field.model_copy(update={"date_format": _date_format(invoice, text)})
    return _Planned(Fill(field.selector, "text", text), dated)


async def _plan_calendar(page: Page, field: ProbedField, invoice: FetchInvoice) -> _Planned | None:
    """Open a read-only date's picker and plan to click the invoice's day (D219).

    The picker counts only when, within the wait, it shows a day cell whose ``title`` is
    an ISO date and exactly one previous-month button; it is closed again and nothing is
    chosen here. Otherwise None.
    """
    await page.locator(field.selector).click()
    try:
        first_day = page.locator(_ANY_DAY_CELL).first
        try:
            await first_day.wait_for(state="visible", timeout=_OPTIONS_WAIT_MS)
        except PlaywrightTimeoutError:
            return None
        if not _ISO_DATE.fullmatch(await first_day.get_attribute("title") or ""):
            return None
        if await page.locator(CALENDAR_PREV_SELECTOR).count() != 1:
            return None
    finally:
        await page.keyboard.press("Escape")
    cell = CALENDAR_CELL_TEMPLATE.format(fecha=invoice.fecha)
    learned = field.model_copy(update={"cell": CALENDAR_CELL_TEMPLATE, "prev": CALENDAR_PREV_SELECTOR})
    return _Planned(Fill(field.selector, "calendar", cell, prev=CALENDAR_PREV_SELECTOR), learned)


async def _fecha_text(page: Page, field: ProbedField, invoice: FetchInvoice) -> str:
    """Return the date as the control wants it: ISO for a date input, else by placeholder (D193)."""
    if field.kind == "date":
        return invoice.fecha.isoformat()
    placeholder = await page.locator(field.selector).get_attribute("placeholder") or ""
    return date_text(invoice.fecha, placeholder.strip() or _DEFAULT_DATE_PLACEHOLDER)


def _date_format(invoice: FetchInvoice, text: str) -> str:
    """Return the ``strftime`` format that turns the invoice date into *text* (D219)."""
    # shortcut: the format is found by trying the three ``date_text`` can produce, not returned by it.
    return next(fmt for fmt in _DATE_FORMATS if invoice.fecha.strftime(fmt) == text)


def _plain_text(name: ValueName, invoice: FetchInvoice) -> str:
    """Return the string form of a non-tipo value (D193).

    ``total`` is a plain decimal with two places (``118.00``); ``fecha`` is ISO (only
    reached for a select). A name with no plain text, such as ``doc_adq_label``, gives ``""``.
    """
    if name == "total":
        return f"{invoice.total.quantize(_CENTS):f}"
    if name == "fecha":
        return invoice.fecha.isoformat()
    texts = {
        "ruc_emisor": invoice.ruc_emisor,
        "tipo": invoice.tipo,
        "serie": invoice.serie,
        "numero": invoice.numero,
        "num_doc_adq": invoice.num_doc_adq or "",
    }
    return texts.get(name, "")
