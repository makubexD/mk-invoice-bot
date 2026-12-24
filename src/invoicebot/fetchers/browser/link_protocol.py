"""The JSON the bot and the link helper exchange (D254).

This is the one home of the link helper's wire format. It must never import Playwright, so
the bot can import it without loading a browser.
"""

from __future__ import annotations

import re
from enum import StrEnum
from typing import Annotated

from pydantic import BaseModel, ConfigDict, Field

from invoicebot.config.models import MediaMaxBytes
from invoicebot.fetchers.browser.protocol import ERROR_CLASS_PATTERN

#: The most links one page's report holds.
MAX_LINKS = 20
#: The longest link a report holds.
MAX_LINK_CHARS = 300

_VISIBLE_ASCII = re.compile(r"[!-~]+")


def is_link_text(text: str) -> bool:
    """Return whether ``text`` is at most ``MAX_LINK_CHARS`` visible ASCII characters.

    The helper checks each link with it, and the bot checks the helper's report again.
    """
    return len(text) <= MAX_LINK_CHARS and _VISIBLE_ASCII.fullmatch(text) is not None


class LinkOutcome(StrEnum):
    """How reading a link's page ended."""

    #: The page shows links on its own site.
    LINKS = "links"
    #: The page says it found nothing.
    NOT_FOUND = "not_found"
    #: The page shows neither, or ended on another site.
    NOTHING = "nothing"
    #: The page did not answer in time, or answered 429 or 5xx.
    BUSY = "busy"
    #: The guard proxy refused a host the page went to.
    GUARD_BLOCKED = "guard_blocked"
    TECHNICAL = "technical"


class LinkRequest(BaseModel):
    """The page the helper opens and how long it waits for it (D254)."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    url: str
    max_bytes: MediaMaxBytes
    page_timeout_ms: int = Field(gt=0)
    settle_ms: int = Field(gt=0)


class LinkReport(BaseModel):
    """The helper's one stdout line: the outcome and the page's links, nothing else of the page (D254)."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    outcome: LinkOutcome
    links: tuple[Annotated[str, Field(max_length=MAX_LINK_CHARS)], ...] = Field(
        default=(), max_length=MAX_LINKS
    )
    error_class: str | None = Field(default=None, pattern=ERROR_CLASS_PATTERN)
