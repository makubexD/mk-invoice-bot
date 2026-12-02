"""Ties a choice button to the question it was shown in (R-C22).

A choice button carries the token of the question it was shown in. A flow gets its token once and
carries it in its draft, so the same flow keeps its buttons and any other flow refuses them.
"""

from __future__ import annotations

import secrets
from collections.abc import Mapping
from typing import Any, Final

from invoicebot.modules.catalog import ids

_TOKEN_MAX: Final = 10**9


def stamped(draft: dict[str, Any]) -> dict[str, Any]:
    """Return ``draft`` as it is when it has a token (``"ask"``), else a copy with a new one."""
    if "ask" in draft:
        return draft
    return {**draft, "ask": secrets.randbelow(_TOKEN_MAX) + 1}


def choice_id(screen: str, choice: str | None, draft: Mapping[str, Any]) -> str:
    """Return the id of a choice button of ``screen`` carrying the token of ``draft``."""
    return ids.button_id(screen, choice, draft["ask"])


def choice_of(arg: str, draft: Mapping[str, Any]) -> str | None:
    """Return a pressed button's choice word (``""`` if none), or None if its token is not the draft's."""
    if "ask" not in draft:
        return None
    choice, _, token = arg.rpartition("_")
    return choice if token == str(draft["ask"]) else None
