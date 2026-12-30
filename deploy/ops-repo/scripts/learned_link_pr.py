"""Decide what an issue that carries a learned link does to the issuer's file (D255, R-5.11).

It runs in the ops repo with the standard library only. It cannot import the
bot, so the bot's rules for the file (``github/learned_link_file.py`` and
``fetchers/link_template.py``) are written here again; a test in the bot's repo
feeds both the same texts. Its one job is to read an issue body and decide: it
runs nothing and writes nothing.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any
from urllib.parse import unquote

FORMAT_VERSION = 1
#: The states a file can hold: a link is filed when it is approved, with one proof or more (D256).
STATES = ("approved", "rejected")
_APPROVED, _REJECTED = STATES
#: The ways a receipt value is written in a link: the bot's ``LinkFormat``.
FORMATS = frozenset(
    {
        "ruc_emisor",
        "tipo",
        "serie",
        "numero",
        "numero_8",
        "fecha_iso",
        "fecha_dmy_slash",
        "fecha_dmy_dash",
        "total_2",
        "total_short",
        "total_2_comma",
        "total_short_comma",
        "num_doc_adq",
    }
)
#: The one way a time is written, so two values compare as text.
CHANGED_AT_FORMAT = "%Y-%m-%dT%H:%M:%S.%fZ"
MAX_FILE_CHARS = 60_000
MAX_PROOFS = 1_000_000
MAX_PARAMS = 20
MAX_NAME_CHARS = 80
#: The most characters of a base and of a value kept as read.
MAX_VALUE_CHARS = 300
#: GitHub's limit for an issue body.
MAX_BODY_CHARS = 65_536

MERGE = "merge"
UNCHANGED = "unchanged"
STALE = "stale"
IN_DOUBT = "in_doubt"
INVALID = "invalid"

COMMENT_INVALID = "This issue does not hold a valid learned link file. Nothing was written."
COMMENT_NEW = "There is no file of this issuer yet: this one is written."
COMMENT_UNCHANGED = "The file already says this. Nothing to write."
COMMENT_VETO = "The owner's veto is written over the file of this issuer."
COMMENT_VETO_STANDS = "The file of this issuer is the owner's veto, and the veto stands. Nothing was written."
COMMENT_NOT_LATER = "The file holds a change that is not earlier than this one. Nothing was written."
COMMENT_SAME_LINK = "The file holds this link with an earlier change: it is updated."
COMMENT_FILE_INVALID = (
    "`learned_links/{ruc}.json` does not validate, so nothing merges by itself:"
    " check the file's history for a veto before merging."
)
COMMENT_OTHER_LINK = "The file of this issuer holds another link, so nothing merges by itself."

_LINK_KEYS = frozenset({"format", "ruc", "state", "proofs", "last_receipt", "changed_at", "template"})
_TEMPLATE_KEYS = frozenset({"base", "params"})
_PARAM_KEYS = frozenset({"name", "literal", "fmt"})
_NUMBER_FORMATS = frozenset({"numero", "numero_8"})
_RUC = re.compile(r"[0-9]{11}")
_RUC_WEIGHTS = (5, 4, 3, 2, 7, 6, 5, 4, 3, 2)
_RECEIPT = re.compile(r"[0-9A-Za-z-]{1,40}")
_CHANGED_AT = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}\.[0-9]{6}Z")
#: A plain https host and a path of printable ASCII: no user info, no port, no control character.
_BASE = re.compile(r"https://[A-Za-z0-9.-]+(/[!-~]*)?")
_BASE_REFUSED = ("?", "#", "\\")
_LAST_CONTROL_CHAR = "\x1f"
_DELETE_CHAR = "\x7f"
#: A natural person's RUC: ``10``, the DNI and a check digit, with no digit before it.
_PERSON_RUC = re.compile(r"(?<![0-9])10[0-9]{9}")
#: The same split around the DNI, or ending a longer run of digits: refused when its check digit is right.
_LOOSE_PERSON_RUC = re.compile(r"10[-._ ]?[0-9]{8}[-._ ]?[0-9](?![0-9])")
#: A run of exactly 8 digits, which a DNI is: a value kept as read that holds one is not filed.
_DNI = re.compile(r"(?<![0-9])[0-9]{8}(?![0-9])")
#: In a value kept as read it can only mean a mail address.
_MAIL_SIGN = "@"
_MARKER = re.compile(r"<!-- learned-link:([0-9]{11}) -->")
_FENCE = "```"
_OPENING = "```json"


@dataclass(frozen=True)
class Decision:
    """What an issue does to its issuer's file.

    ``text`` is the file the issue carries, in its one written form. ``ruc``,
    ``state``, ``changed_at`` and ``text`` are None for ``invalid``, whose
    comment copies nothing from the issue.
    """

    verdict: str
    ruc: str | None
    state: str | None
    changed_at: str | None
    text: str | None
    comment: str


def canonical(link: dict[str, Any]) -> str:
    """Return the file of ``link``: sorted keys, 2 spaces, ASCII and one trailing newline."""
    return json.dumps(link, sort_keys=True, indent=2) + "\n"


def validate(text: str) -> dict[str, Any] | None:
    """Return the link that ``text`` files, None for anything the rules refuse."""
    if len(text) > MAX_FILE_CHARS:
        return None
    try:
        link = json.loads(text, object_pairs_hook=_no_duplicate_key, parse_constant=_no_constant)
        # A lone surrogate is valid JSON and no text a file can hold.
        json.dumps(link, ensure_ascii=False).encode("utf-8")
        _check_link(link)
    except (ValueError, RecursionError):
        # ValueError covers a text that is not JSON, the two hooks, the encoding and every rule.
        return None
    checked: dict[str, Any] = link
    return checked


def read_body(body: str) -> dict[str, Any] | None:
    """Return the link an issue body carries, None for a body that is not exactly a marker and a file.

    The body holds one marker line with the issuer's RUC and one ``json`` block
    with the file of that same RUC.
    """
    if len(body) > MAX_BODY_CHARS:
        return None
    lines = body.replace("\r\n", "\n").split("\n")
    fences = [number for number, line in enumerate(lines) if line.startswith(_FENCE)]
    markers = [found for found in map(_MARKER.fullmatch, lines) if found is not None]
    if len(fences) != len((_OPENING, _FENCE)) or len(markers) != 1:
        return None
    opening, closing = fences
    if lines[opening] != _OPENING or lines[closing] != _FENCE:
        return None
    link = validate("\n".join(lines[opening + 1 : closing]))
    if link is None or link["ruc"] != markers[0][1]:
        return None
    return link


def decide(body: str, existing: str | None) -> Decision:
    """Return what the issue ``body`` does to the issuer's file ``existing``, None when there is no file."""
    link = read_body(body)
    if link is None:
        return Decision(INVALID, None, None, None, None, COMMENT_INVALID)
    text = canonical(link)
    verdict, comment = _verdict(link, text, existing)
    return Decision(verdict, link["ruc"], link["state"], link["changed_at"], text, comment)


def _verdict(link: dict[str, Any], text: str, existing: str | None) -> tuple[str, str]:
    """Return the verdict and its comment; the first rule that holds decides."""
    if existing is None:
        return MERGE, COMMENT_NEW
    if existing == text:
        return UNCHANGED, COMMENT_UNCHANGED
    if link["state"] == _REJECTED:
        return MERGE, COMMENT_VETO
    filed = validate(existing)
    if filed is None:
        # The file is named, not copied: it may hold anything.
        return IN_DOUBT, COMMENT_FILE_INVALID.format(ruc=link["ruc"])
    return _over_valid_file(link, filed)


def _over_valid_file(link: dict[str, Any], filed: dict[str, Any]) -> tuple[str, str]:
    """Return what an approved link does to the valid file ``filed``."""
    if filed["state"] == _REJECTED:
        return STALE, COMMENT_VETO_STANDS
    # Both times are in the one UTC form, so they compare as text.
    if link["changed_at"] <= filed["changed_at"]:
        return STALE, COMMENT_NOT_LATER
    if link["template"] == filed["template"]:
        return MERGE, COMMENT_SAME_LINK
    return IN_DOUBT, _other_link_comment(link, filed)


def _other_link_comment(link: dict[str, Any], filed: dict[str, Any]) -> str:
    """Return the comment that shows both links and both times, each from a validated file."""
    lines = [COMMENT_OTHER_LINK]
    for title, shown in (("In the file", filed), ("In this issue", link)):
        template = json.dumps(shown["template"], sort_keys=True, indent=2)
        lines += ["", f"{title} ({shown['changed_at']}):", "", _OPENING, template, _FENCE]
    return "\n".join(lines) + "\n"


def _require(holds: bool) -> None:
    """Refuse the file unless the rule ``holds``."""
    if not holds:
        raise ValueError("refused")


def _check_link(link: Any) -> None:
    """Refuse a value that is not a link's file."""
    _require(type(link) is dict and set(link) == _LINK_KEYS)
    _check_facts(link)
    template = link["template"]
    if template is not None:
        _check_template(template)
    _require((template is None) == (link["state"] == _REJECTED))
    if link["state"] == _APPROVED:
        _require(link["proofs"] >= 1 and link["last_receipt"] is not None)
    # Checked on the written form, not on the text as received, where a digit can hide as ``\u0031``.
    text = canonical(link)
    _require(len(text) <= MAX_FILE_CHARS and not _has_person_ruc(text))
    # A backtick could close the markdown fence of the issue body; the bot refuses it too.
    _require("`" not in text)


def _check_facts(link: dict[str, Any]) -> None:
    """Refuse a file whose format, RUC, state, proofs, receipt or time breaks its rule."""
    ruc, receipt, changed_at = link["ruc"], link["last_receipt"], link["changed_at"]
    _require(type(link["format"]) is int and link["format"] == FORMAT_VERSION)
    _require(type(ruc) is str and _RUC.fullmatch(ruc) is not None and _is_valid_ruc(ruc))
    _require(type(link["state"]) is str and link["state"] in STATES)
    _require(type(link["proofs"]) is int and 0 <= link["proofs"] <= MAX_PROOFS)
    _require(receipt is None or (type(receipt) is str and _RECEIPT.fullmatch(receipt) is not None))
    _require(type(changed_at) is str and _CHANGED_AT.fullmatch(changed_at) is not None)
    # The pattern lets a month 13 through; the parse does not.
    datetime.strptime(changed_at, CHANGED_AT_FORMAT).replace(tzinfo=UTC)


def _check_template(template: Any) -> None:
    """Refuse a template that is not a plain https link naming one receipt by its serie and number."""
    _require(type(template) is dict and set(template) == _TEMPLATE_KEYS)
    base, params = template["base"], template["params"]
    _require(type(base) is str and len(base) <= MAX_VALUE_CHARS)
    _require(_BASE.fullmatch(base) is not None and not any(char in base for char in _BASE_REFUSED))
    _require(not _has_person_ruc(unquote(base)))
    _require(type(params) is list and len(params) <= MAX_PARAMS)
    for param in params:
        _check_param(param)
    formats = {param["fmt"] for param in params}
    _require("serie" in formats and bool(formats & _NUMBER_FORMATS))


def _check_param(param: Any) -> None:
    """Refuse a parameter that is not a name with either its value as read or a known format."""
    _require(type(param) is dict and set(param) == _PARAM_KEYS)
    name, literal, fmt = param["name"], param["literal"], param["fmt"]
    _require(type(name) is str and 1 <= len(name) <= MAX_NAME_CHARS and not _has_control_char(name))
    _require(not _has_person_ruc(unquote(name)))
    _require((literal is None) != (fmt is None))
    if fmt is None:
        _require(type(literal) is str and len(literal) <= MAX_VALUE_CHARS)
        _require(not _has_control_char(literal) and not _can_be_a_person(unquote(literal)))
    else:
        _require(type(fmt) is str and fmt in FORMATS)


def _has_control_char(text: str) -> bool:
    return any(char <= _LAST_CONTROL_CHAR or char == _DELETE_CHAR for char in text)


def _is_valid_ruc(digits: str) -> bool:
    """Whether 11 digits end in SUNAT's check digit."""
    total = sum(int(digit) * weight for digit, weight in zip(digits[:10], _RUC_WEIGHTS, strict=True))
    check = 11 - (total % 11)
    return {10: 0, 11: 1}.get(check, check) == int(digits[10])


def _has_person_ruc(text: str) -> bool:
    """Whether ``text`` holds a natural person's RUC, plain or split around the DNI."""
    if _PERSON_RUC.search(text) is not None:
        return True
    split = (re.sub(r"[^0-9]", "", found[0]) for found in _LOOSE_PERSON_RUC.finditer(text))
    return any(_is_valid_ruc(digits) for digits in split)


def _can_be_a_person(value: str) -> bool:
    """Whether a value kept as read, percent-decoded, can be a person's RUC, DNI or mail address."""
    return _has_person_ruc(value) or _DNI.search(value) is not None or _MAIL_SIGN in value


def _no_duplicate_key(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    found = dict(pairs)
    if len(found) != len(pairs):
        raise ValueError("duplicate key")
    return found


def _no_constant(name: str) -> None:
    raise ValueError(f"{name} is not JSON")
