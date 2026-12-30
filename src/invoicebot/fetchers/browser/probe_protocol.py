"""The JSON the bot and the portal probe helper exchange (D193, R-11.12).

This is the one home of the probe's wire format. It must never import Playwright, so
the bot can import it without loading a browser.
"""

from __future__ import annotations

import re
import unicodedata
from enum import StrEnum
from pathlib import Path
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field

from invoicebot.config.models import MediaMaxBytes
from invoicebot.fetchers.base import FetchInvoice
from invoicebot.fetchers.browser.protocol import ERROR_CLASS_PATTERN, HelperFile
from invoicebot.net.guard import GuardReason

#: A form control found by id, by name, as the page's one unnamed submit, as a link or button by its
#: short visible text, or (an image captcha) as its one ``img`` whose ``src`` holds ``captcha``,
#: ASCII only (D193, D219, R-11.12).
SELECTOR_PATTERN = (
    r"^(#[A-Za-z][A-Za-z0-9_-]{0,79}"
    r"|\[name='[A-Za-z0-9_$:.-]{1,80}'\]"
    r"|(a|button):has-text\('[A-Za-z0-9 ]{1,40}'\)"
    r"|button\[type='submit'\]"
    r"|input\[type='submit'\]"
    r"|img\[src\*='captcha' i\]"
    r")$"
)
#: The option of a custom dropdown, by role and text or as rc-select's item by its title, with
#: the visible text left as a placeholder (D219, specs/spikes/portal-generic.md).
OPTION_TEMPLATE_PATTERN = (
    r"^(\[role='option'\]:text-is\('\{(tipo|doc_adq)_label\}'\)"
    r"|\[class\*='-item-option'\]\[title='\{(tipo|doc_adq)_label\}'\]) >> visible=true$"
)
#: The portals' not-found texts, lower case; the last two come from the D219 sites
#: (specs/spikes/portal-activate.md). One home: the probe reads them, a draft entry matches them.
NOT_FOUND_PHRASES = ("no se encontr", "no existe", "no hay registros", "no encontramos")
#: How long a safe label or option may be (D193, R-11.12).
_SAFE_TEXT_MAX_LENGTH = 60
#: The characters a label or option keeps, one home for the pattern and ``safe_text`` (D193, R-11.12).
SAFE_TEXT_CHARS = r"A-Za-z0-9ÁÉÍÓÚÜÑáéíóúüñ .,()/°-"
#: A label or option reduced to the allow-list of characters (D193, R-11.12).
SAFE_TEXT_PATTERN = rf"^[{SAFE_TEXT_CHARS}]{{0,{_SAFE_TEXT_MAX_LENGTH}}}$"
#: The form's path on the approved host, never its query (D193, R-11.12).
FORM_PATH_PATTERN = r"^/[A-Za-z0-9._~/-]{0,200}$"

_DISALLOWED_TEXT = re.compile(f"[^{SAFE_TEXT_CHARS}]")

#: The ``strftime`` format a date field was filled with: ``%Y``, ``%m``, ``%d`` and ``-`` or ``/`` (D219).
DATE_FORMAT_PATTERN = r"^(%[Ymd][-/]){2}%[Ymd]$"

#: A SUNAT code a label is kept under: a ``tipo`` (``01``) or a buyer document type (``6``) (D219, R-11.12).
SUNAT_CODE_PATTERN = r"^[0-9A-Z]{1,2}$"

#: A report never carries more fields than this (D193).
MAX_REPORT_FIELDS = 20
#: A select never carries more option labels than this (D193).
MAX_FIELD_OPTIONS = 20

#: A control the probe can point the helper at, by id, by name or as an unnamed submit (D193, R-11.12).
Selector = Annotated[str, Field(pattern=SELECTOR_PATTERN)]
#: A label or option reduced to the allow-list of characters (D193, R-11.12).
SafeText = Annotated[str, Field(pattern=SAFE_TEXT_PATTERN)]
#: The SUNAT code a label is kept under (D219, R-11.12).
SunatCode = Annotated[str, Field(pattern=SUNAT_CODE_PATTERN)]
#: The option selector a custom dropdown was clicked with, its visible text replaced by a placeholder (D219).
OptionTemplate = Annotated[str, Field(pattern=OPTION_TEMPLATE_PATTERN)]
#: The option template of a ``tipo`` pick (D219).
TIPO_OPTION_TEMPLATE = "[role='option']:text-is('{tipo_label}') >> visible=true"
#: The option template of a buyer document type pick (D219).
DOC_ADQ_OPTION_TEMPLATE = "[role='option']:text-is('{doc_adq_label}') >> visible=true"
#: rc-select's (Ant Design's) item of a ``tipo`` pick: its ``role=option`` list holds the codes (D219).
TIPO_ITEM_OPTION_TEMPLATE = "[class*='-item-option'][title='{tipo_label}'] >> visible=true"
#: rc-select's item of a buyer document type pick (D219).
DOC_ADQ_ITEM_OPTION_TEMPLATE = "[class*='-item-option'][title='{doc_adq_label}'] >> visible=true"

#: A read-only date picker's day cell, by its ISO ``title`` with the date left as a placeholder (D219).
CALENDAR_CELL_TEMPLATE = "td[title='{fecha:%Y-%m-%d}'] >> visible=true"
#: A read-only date picker's previous-month button, as Ant's (rc-picker's) header shows it (D219).
CALENDAR_PREV_SELECTOR = "[class*='-picker-header-prev-btn'] >> visible=true"
#: The only calendar cell template the probe may report (D219, R-11.12).
CALENDAR_CELL_PATTERN = r"^td\[title='\{fecha:%Y-%m-%d\}'\] >> visible=true$"
#: The only previous-month selector the probe may report (D219, R-11.12).
CALENDAR_PREV_PATTERN = r"^\[class\*='-picker-header-prev-btn'\] >> visible=true$"

FieldKind = Literal["text", "select", "date", "pick"]
ValueName = Literal["ruc_emisor", "tipo", "serie", "numero", "fecha", "total", "num_doc_adq", "doc_adq_label"]
CaptchaKind = Literal["none", "image", "recaptcha", "hcaptcha"]


def safe_text(text: str) -> str:
    """Return *text* cut to the characters the wire format allows (D193, R-11.12).

    The text is NFC normalised, every character outside ``SAFE_TEXT_CHARS`` becomes
    a space, runs of whitespace collapse, and the result is at most 60 characters,
    stripped at both ends. It always matches ``SAFE_TEXT_PATTERN``.
    """
    allowed = _DISALLOWED_TEXT.sub(" ", unicodedata.normalize("NFC", text))
    collapsed = " ".join(allowed.split())
    return collapsed[:_SAFE_TEXT_MAX_LENGTH].strip()


class ProbeOutcome(StrEnum):
    """How one probe ended (D193, R-11.12)."""

    OK = "ok"
    CAPTCHA = "captcha"
    UNMATCHED_FIELD = "unmatched_field"
    NO_SUBMIT = "no_submit"
    LOGIN_ONLY = "login_only"
    NO_FORM = "no_form"
    OTHER_HOST = "other_host"
    NOT_FOUND = "not_found"
    NO_DOWNLOAD = "no_download"
    BUSY = "busy"
    GUARD_BLOCKED = "guard_blocked"
    TECHNICAL = "technical"


class ProbeRequest(BaseModel):
    """The probe the helper performs (D193, R-11.12)."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    url: str
    invoice: FetchInvoice
    out_dir: Path
    max_bytes: MediaMaxBytes
    page_timeout_ms: int = Field(gt=0)


class ProbedField(BaseModel):
    """One form field the probe read, with its label and never its value (D193, R-11.12).

    ``cell`` and ``prev`` are set together, on a read-only ``fecha`` the plan fills by
    clicking its calendar (D219).
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    selector: Selector
    kind: FieldKind
    label: SafeText
    value_name: ValueName | None = None
    options: tuple[SafeText, ...] = Field(default=(), max_length=MAX_FIELD_OPTIONS)
    option: OptionTemplate | None = None
    labels: dict[SunatCode, SafeText] = Field(default={}, max_length=MAX_FIELD_OPTIONS)
    date_format: str | None = Field(default=None, pattern=DATE_FORMAT_PATTERN)
    cell: str | None = Field(default=None, pattern=CALENDAR_CELL_PATTERN)
    prev: str | None = Field(default=None, pattern=CALENDAR_PREV_PATTERN)


class ProbeReport(BaseModel):
    """The helper's one stdout line for a probe (D193, R-11.12).

    ``stopped_at`` names the field that ended an ``unmatched_field`` probe, or the field
    that leaves a ``captcha`` probe's form incomplete (D219), as safe text; None when that
    field has no usable name or the probe ended otherwise.
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    outcome: ProbeOutcome
    form_path: str | None = Field(default=None, pattern=FORM_PATH_PATTERN)
    captcha: CaptchaKind = "none"
    fields: tuple[ProbedField, ...] = Field(default=(), max_length=MAX_REPORT_FIELDS)
    submit: Selector | None = None
    captcha_image: Selector | None = None
    captcha_input: Selector | None = None
    pdf: Selector | None = None
    xml: Selector | None = None
    files: tuple[HelperFile, ...] = ()
    error_class: str | None = Field(default=None, pattern=ERROR_CLASS_PATTERN)
    stopped_at: SafeText | None = None
    guard_reason: GuardReason | None = None


class PersonOnly(StrEnum):
    """Why a store's page can only be used by a person, the word BR-F22 names (D270)."""

    CAPTCHA = "captcha"
    NO_HTTPS = "no_https"


#: The captcha kinds no solver or sender can pass: a person must open the page (D270).
_PERSON_CAPTCHAS = frozenset({"recaptcha", "hcaptcha"})


def person_only(report: ProbeReport) -> PersonOnly | None:
    """Return why the probed page can only be used by a person, or None (D270).

    A ``captcha`` outcome of kind reCAPTCHA or hCaptcha, or a ``guard_blocked`` outcome the guard
    refused as ``http_not_allowed`` (the page leaves the secure connection). Every other outcome,
    ``login_only`` and the other guard reasons included, stays "not yet".
    """
    if report.outcome is ProbeOutcome.CAPTCHA and report.captcha in _PERSON_CAPTCHAS:
        return PersonOnly.CAPTCHA
    if report.outcome is ProbeOutcome.GUARD_BLOCKED and report.guard_reason is GuardReason.HTTP_NOT_ALLOWED:
        return PersonOnly.NO_HTTPS
    return None
