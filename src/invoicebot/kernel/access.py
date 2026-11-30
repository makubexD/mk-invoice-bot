"""Which areas a person holds, from their capture role and their grants (R-K11)."""

from dataclasses import dataclass

from invoicebot.channels.base import SenderRole
from invoicebot.channels.profiles import sender_role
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


@dataclass(frozen=True)
class Roles:
    """Capture's roles by profile id: the owner and the config admins, read once at startup."""

    owner_profile: str
    admin_profiles: frozenset[str]

    def of(self, profile_id: str) -> SenderRole:
        """Return the role ``profile_id`` has in capture (R-1.2)."""
        return sender_role(profile_id, self.owner_profile, self.admin_profiles)
