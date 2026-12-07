"""The issue comment a portal probe leaves: outcome, field table and a draft portal YAML (D193, R-11.12).

Only typed report fields reach the text: the probe's selectors, labels and option
names are already reduced to an allow-list, and the invoice data appears by name
(``serie``), never by value. A natural person's RUC in a URL or a label is hidden (D235).
"""

from __future__ import annotations

from typing import Any

import yaml
from pydantic import BaseModel

from invoicebot.fetchers.browser.probe_protocol import ProbedField, ProbeReport
from invoicebot.fetchers.portal_draft import draft_portal, field_entry
from invoicebot.gaps.privacy import hide_person_rucs
from invoicebot.github.issue_text import safe_url

#: Characters a table cell must not carry: they would break the row, open code or mention someone.
_CELL_STRIP = str.maketrans("", "", "|`@")
_NO_DATA = "sin dato"
#: Stands for the issuer's RUC in the draft's key, which the YAML does not carry (it is the file name).
_DRAFT_RUC = "<ruc>"


def render_probe(url: str, report: ProbeReport) -> str | None:
    """Render the probe comment, or None when the URL or the YAML fails R-11.12.

    Fields the probe could not tie to an invoice value are listed in the table
    as ``sin dato`` and left out of the YAML draft, which would need a template
    for them that nobody can guess. A report that cannot make a full portal entry
    gets a partial ``status: todo`` draft of what was found.
    """
    reduced = safe_url(url)
    if not reduced:
        return None
    # Hidden before the dump, so the parse-back below checks the YAML that is posted (R-11.12, D235).
    draft = yaml.safe_load(hide_person_rucs(yaml.safe_dump(_draft(reduced, report), sort_keys=False)))
    dumped = yaml.safe_dump(draft, sort_keys=False)
    if yaml.safe_load(dumped) != draft:
        return None
    lines = [_outcome_line(report), ""]
    if report.fields:
        lines += ["| Etiqueta | Tipo | Dato |", "| --- | --- | --- |"]
        lines += [_row(field) for field in report.fields]
        lines.append("")
    lines += ["Borrador de `config/portals/<clave>.yaml`:", "", "```yaml", dumped.rstrip("\n"), "```"]
    return hide_person_rucs("\n".join(lines))


def _outcome_line(report: ProbeReport) -> str:
    """Return the comment's first line: the outcome and, when it has one, the field it stopped at (D193)."""
    line = f"**Sonda del portal:** {report.outcome.value}"
    stopped_at = (report.stopped_at or "").translate(_CELL_STRIP).strip()
    return f"{line} en «{stopped_at}»" if stopped_at else line


def _row(field: ProbedField) -> str:
    """Return the table row of one field, its label stripped of ``|``, backticks and ``@``."""
    label = field.label.translate(_CELL_STRIP).strip()
    return f"| {label} | {field.kind} | {field.value_name or _NO_DATA} |"


def _draft(url: str, report: ProbeReport) -> dict[str, Any]:
    """Return the portal draft as plain data: the full entry, else the partial ``todo`` one."""
    portal = draft_portal(report, url, _DRAFT_RUC)
    if portal is not None:
        return portal.model_dump(mode="json", exclude={"key"}, exclude_defaults=True)
    return _partial_draft(url, report)


def _partial_draft(url: str, report: ProbeReport) -> dict[str, Any]:
    """Return what the probe found; ``submit`` and ``downloads`` appear only when known."""
    entries = {field.selector: field_entry(field) for field in report.fields}
    draft: dict[str, Any] = {
        "url": url,
        "adapter": "generic_form",
        "captcha": report.captcha,
        "status": "todo",
        "fields": {
            selector: entry.model_dump() if isinstance(entry, BaseModel) else entry
            for selector, entry in entries.items()
            if entry is not None
        },
    }
    if report.submit is not None:
        draft["submit"] = report.submit
    downloads = {"pdf": report.pdf, "xml": report.xml}
    present = {kind: selector for kind, selector in downloads.items() if selector is not None}
    if present:
        draft["downloads"] = present
    return draft
