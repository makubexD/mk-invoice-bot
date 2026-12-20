"""Which areas a person holds, from their capture role and their grants (R-K11)."""

from dataclasses import dataclass

from invoicebot.channels.base import SenderRole
from invoicebot.channels.profiles import sender_role
from invoicebot.kernel.registry import AREAS

_ALWAYS_ALL_AREAS: frozenset[SenderRole] = frozenset({"owner", "admin"})


def areas_for(role: SenderRole, granted: frozenset[str]) -> frozenset[str]:
    """The owner and config admins hold every area; anyone else holds what was granted."""
    if role in _ALWAYS_ALL_AREAS:
        return frozenset(AREAS)
    return granted


def may_revoke(target_role: SenderRole, area: str) -> bool:
    """False when the role alone holds ``area``: the owner and config admins keep every area (R-K11)."""
    return area not in areas_for(target_role, frozenset())


@dataclass(frozen=True)
class Roles:
    """Capture's roles by profile id: the owner and the config admins, read once at startup."""

    owner_profile: str
    admin_profiles: frozenset[str]

    def of(self, profile_id: str) -> SenderRole:
        """Return the role ``profile_id`` has in capture (R-1.2)."""
        return sender_role(profile_id, self.owner_profile, self.admin_profiles)

    def may_link(self, actor: str, target: str) -> bool:
        """Whether ``actor`` may give ``target`` a link code (E-D215).

        A link code lets its sender act as the person, so for the owner or a config admin only
        that person or the owner may make one.
        """
        return self.of(target) == "sender" or actor in (target, self.owner_profile)

    def may_unlink(self, actor: str, target: str) -> bool:
        """Whether ``actor`` may remove a linked channel from ``target`` (E-D215).

        A linked channel acts as the person it is linked to, so for the owner or a config admin
        only that person or the owner may remove it.
        """
        return self.of(target) == "sender" or actor in (target, self.owner_profile)
