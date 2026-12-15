"""The admin's limits: at most 10 rows, a row title 20 characters (R-K16), how long a code works.

``tag_of`` is here too: it is what keeps a button's id within those sizes.
"""

from __future__ import annotations

import hashlib
from datetime import timedelta

LIST_ROWS = 10
#: One row of them stays free for a paging or closing row.
PAGE_ROWS = LIST_ROWS - 1
TITLE_MAX_CHARS = 20

#: How long an invite or link code works (E-D012, E-D215).
INVITE_TTL = timedelta(hours=24)

TAG_CHARS = 10


def tag_of(profile_id: str) -> str:
    """The short hash a button carries to name a person without their profile id."""
    return hashlib.sha256(profile_id.encode()).hexdigest()[:TAG_CHARS]
