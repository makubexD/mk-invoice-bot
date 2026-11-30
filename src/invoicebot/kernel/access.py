"""Which areas a person holds, from their capture role and their grants (R-K11)."""

from invoicebot.channels.base import SenderRole
from invoicebot.kernel.registry import AREAS

_ADMIN_AREA = "admin"
_ALWAYS_ALL_AREAS: frozenset[SenderRole] = frozenset({"owner", "admin"})


def areas_for(role: SenderRole, granted: frozenset[str]) -> frozenset[str]:
    """The owner and config admins hold every area; anyone else holds what was granted."""
    if role in _ALWAYS_ALL_AREAS:
        return frozenset(AREAS)
    return granted


def may_revoke(target_role: SenderRole, area: str) -> bool:
    """False only for taking ``admin`` from the owner or a config admin, so nobody is locked out."""
    return not (area == _ADMIN_AREA and target_role in _ALWAYS_ALL_AREAS)
