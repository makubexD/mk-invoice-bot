"""The file that keeps a learned link in the ops repo, and the issue that carries it (D255, R-5.11).

The file is data: an approved link or a veto of one issuer, as JSON that the ops
repo's workflow validates again before it writes anything. A link the rules here
refuse (a natural person's RUC, a kept value that can be a person's document or
mail address, a port in the base, over the size limit) is not filed.
"""

from __future__ import annotations

import json
import re
from datetime import UTC, datetime
from typing import Any, Self
from urllib.parse import unquote

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from invoicebot.fetchers.link_template import LinkParam, LinkTemplate, is_learnable
from invoicebot.gaps.privacy import has_person_ruc
from invoicebot.ruc import is_valid_ruc

FORMAT_VERSION = 1
LEARNED_LINK_LABEL = "learned-link"
#: The states a file can hold: a link is filed when it is approved, with one proof or more (D256).
STATES = ("approved", "rejected")
_APPROVED, _REJECTED = STATES
#: The most characters a file holds, under GitHub's limit for an issue body.
MAX_FILE_CHARS = 60_000
MAX_PROOFS = 1_000_000
#: The one way a time is written, so two values compare as text.
CHANGED_AT_FORMAT = "%Y-%m-%dT%H:%M:%S.%fZ"

_RUC = re.compile(r"[0-9]{11}")
_RECEIPT = re.compile(r"[0-9A-Za-z-]{1,40}")
_CHANGED_AT = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}\.[0-9]{6}Z")
#: A plain https host and a path of printable ASCII: no user info, no port.
_BASE = re.compile(r"https://[A-Za-z0-9.-]+(/[!-~]*)?")
_BASE_REFUSED = ("?", "#", "\\")
#: A run of exactly 8 digits, which a DNI is: a value kept as read that holds one is not filed (D233).
_DNI = re.compile(r"(?<![0-9])[0-9]{8}(?![0-9])")
#: In a value kept as read it can only mean a mail address.
_MAIL_SIGN = "@"
_FENCE_CHAR = "`"
_TEMPLATE_KEYS = frozenset(LinkTemplate.model_fields)
_PARAM_KEYS = frozenset(LinkParam.model_fields)


class LinkFile(BaseModel):
    """One issuer's learned link as it is filed: an approved template, or the owner's veto."""

    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)

    format: int
    ruc: str
    state: str
    proofs: int = Field(ge=0, le=MAX_PROOFS)
    last_receipt: str | None
    changed_at: str
    template: LinkTemplate | None

    @field_validator("format")
    @classmethod
    def _known_format(cls, value: int) -> int:
        if value != FORMAT_VERSION:
            raise ValueError("unknown format")
        return value

    @field_validator("ruc")
    @classmethod
    def _valid_ruc(cls, value: str) -> str:
        if not _RUC.fullmatch(value) or not is_valid_ruc(value):
            raise ValueError("not a RUC")
        return value

    @field_validator("state")
    @classmethod
    def _filed_state(cls, value: str) -> str:
        if value not in STATES:
            raise ValueError("not a state that is filed")
        return value

    @field_validator("last_receipt")
    @classmethod
    def _receipt_number(cls, value: str | None) -> str | None:
        if value is not None and not _RECEIPT.fullmatch(value):
            raise ValueError("not a receipt number")
        return value

    @field_validator("changed_at")
    @classmethod
    def _one_utc_form(cls, value: str) -> str:
        if not _CHANGED_AT.fullmatch(value):
            raise ValueError("not the UTC form")
        changed_at_moment(value)
        return value

    @field_validator("template", mode="before")
    @classmethod
    def _every_template_key(cls, value: object) -> object:
        """Refuse a template read from JSON that leaves a key to its default."""
        if isinstance(value, dict):
            params = value.get("params")
            if set(value) != _TEMPLATE_KEYS or not isinstance(params, list):
                raise ValueError("template keys")
            if any(not isinstance(param, dict) or set(param) != _PARAM_KEYS for param in params):
                raise ValueError("parameter keys")
        return value

    @field_validator("template")
    @classmethod
    def _plain_learnable_link(cls, value: LinkTemplate | None) -> LinkTemplate | None:
        if value is None:
            return None
        # ``LinkTemplate`` alone allows user info and a port.
        if not _BASE.fullmatch(value.base) or any(char in value.base for char in _BASE_REFUSED):
            raise ValueError("base is not a plain https host and path")
        if not is_learnable(value):
            raise ValueError("no serie or no number")
        # A backtick could close the markdown fence of the issue body (``render_link_issue``).
        params = value.params
        shown = (value.base, *(param.name for param in params), *(param.literal or "" for param in params))
        if any(_FENCE_CHAR in text for text in shown):
            raise ValueError("a backtick")
        literals = [unquote(param.literal) for param in value.params if param.literal is not None]
        names = [unquote(param.name) for param in value.params]
        # Read as a browser sends them: a percent-encoded digit is still that digit.
        if any(has_person_ruc(text) for text in (unquote(value.base), *names, *literals)):
            raise ValueError("a natural person's RUC")
        if any(_DNI.search(literal) is not None or _MAIL_SIGN in literal for literal in literals):
            raise ValueError("a value that can be a person's document or mail address")
        return value

    @model_validator(mode="after")
    def _state_and_text(self) -> Self:
        if (self.template is None) != (self.state == _REJECTED):
            raise ValueError("a template exactly when approved")
        if self.state == _APPROVED and (self.proofs < 1 or self.last_receipt is None):
            raise ValueError("approved without a proof or a receipt")
        text = file_text(self)
        if has_person_ruc(text):
            raise ValueError("a natural person's RUC")
        # Checked on the text: non-ASCII values grow when escaped.
        if len(text) > MAX_FILE_CHARS:
            raise ValueError("over the size limit")
        return self


def changed_at_text(moment: datetime) -> str:
    """Return ``moment`` in the file's one UTC form."""
    return moment.astimezone(UTC).strftime(CHANGED_AT_FORMAT)


def changed_at_moment(text: str) -> datetime:
    """Return the aware UTC instant that ``text`` is the file's form of."""
    return datetime.strptime(text, CHANGED_AT_FORMAT).replace(tzinfo=UTC)


def file_text(link: LinkFile) -> str:
    """Return the file: sorted keys, 2 spaces, ASCII and one trailing newline."""
    return json.dumps(link.model_dump(mode="json"), sort_keys=True, indent=2) + "\n"


def parse_file(text: str) -> LinkFile | None:
    """Return the link that ``text`` files, None for anything the rules refuse."""
    if len(text) > MAX_FILE_CHARS:
        return None
    try:
        data = json.loads(text, object_pairs_hook=_no_duplicate_key, parse_constant=_no_constant)
        # A lone surrogate is valid JSON and no text a file can hold.
        json.dumps(data, ensure_ascii=False).encode("utf-8")
        return LinkFile.model_validate(data)
    except (ValueError, RecursionError):
        # ValueError covers a text that is not JSON, the two hooks, the encoding and the model.
        return None


def render_link_issue(link: LinkFile) -> tuple[str, str]:
    """Return the title and the body of the issue that carries ``link``."""
    title = f"learned link {link.ruc}: {link.state}"
    body = f"<!-- learned-link:{link.ruc} -->\n\n```json\n{file_text(link)}```\n"
    return title, body


def _no_duplicate_key(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    found = dict(pairs)
    if len(found) != len(pairs):
        raise ValueError("duplicate key")
    return found


def _no_constant(name: str) -> None:
    raise ValueError(f"{name} is not JSON")
