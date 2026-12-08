"""Resolve channel senders to config profiles (R-1.9).

Profiles live in config: each one links at most one WhatsApp number and one
Telegram user id. Lookups are kept per channel so the same digits on another
channel never match. People added in the bot are found through an optional
fallback, asked only when no config profile matches (R-K19).
"""

from __future__ import annotations

import re
from collections.abc import Callable

from invoicebot.channels.base import ChannelName, SenderRole
from invoicebot.config.models import Config, Profile


def sender_role(profile_id: str, owner_profile: str, admin_profiles: frozenset[str]) -> SenderRole:
    """Return the role a profile has in the pipeline: owner, admin or sender (R-1.2)."""
    if profile_id == owner_profile:
        return "owner"
    if profile_id in admin_profiles:
        return "admin"
    return "sender"


#: Looks up a sender among database people: ``(channel, sender_id) -> profile_id``.
SenderFallback = Callable[[str, str], str | None]


class ProfileIndex:
    """Map a WhatsApp number or Telegram user id to its profile id (P6).

    ``invite_pattern`` is the one text an unknown sender of the channel may send: a
    code that is checked against open invites (E-D011, E-D215). ``person_exists`` says
    whether an id is a database person, who may have no number at all.
    """

    def __init__(
        self,
        profiles: dict[str, Profile],
        *,
        fallback: SenderFallback | None = None,
        invite_pattern: re.Pattern[str] | None = None,
        person_exists: Callable[[str], bool] | None = None,
    ) -> None:
        self._person_exists = person_exists
        self._profiles = profiles
        self._fallback = fallback
        self.invite_pattern = invite_pattern
        self._ids: dict[ChannelName, dict[str, str]] = {"whatsapp": {}, "telegram": {}}
        for profile_id, profile in profiles.items():
            for channel in self._ids:
                sender_id = profile.sender_id(channel)
                if sender_id is not None:
                    self._ids[channel][sender_id] = profile_id

    @classmethod
    def from_config(
        cls,
        cfg: Config,
        *,
        fallback: SenderFallback | None = None,
        invite_pattern: re.Pattern[str] | None = None,
        person_exists: Callable[[str], bool] | None = None,
    ) -> ProfileIndex:
        """Build the index from the loaded runtime config."""
        return cls(
            cfg.profiles, fallback=fallback, invite_pattern=invite_pattern, person_exists=person_exists
        )

    def resolve(self, channel: ChannelName, sender_id: str | int) -> str | None:
        """Return the profile id for a sender, or ``None`` when not allowlisted.

        Ids are compared as strings, but only within the sender's own channel. A
        config profile always wins; the fallback is asked only on a miss (R-K19).
        """
        key = str(sender_id)
        profile_id = self._ids[channel].get(key)
        if profile_id is None and self._fallback is not None:
            return self._fallback(channel, key)
        return profile_id

    def exists(self, profile_id: str) -> bool:
        """Return whether ``profile_id`` is a config profile or a database person."""
        if profile_id in self._profiles:
            return True
        return self._person_exists is not None and self._person_exists(profile_id)

    def holds(self, profile_id: str, number: str | None) -> bool:
        """Return whether a WhatsApp user id bound to ``profile_id`` still names it (E-D214).

        A binding learned with ``number`` lasts while that number is the profile's; one
        linked by a code has no number and lasts while the profile exists.
        """
        if number is None:
            return self.exists(profile_id)
        return self.resolve("whatsapp", number) == profile_id

    def reply_channel(self, invoice_origin_channel: ChannelName) -> ChannelName:
        """Replies about an invoice always go back to its origin channel."""
        return invoice_origin_channel

    def admin_channel(self, owner_profile: str) -> ChannelName:
        """Admin alerts go to the owner profile's preferred channel."""
        profile = self._profiles[owner_profile]
        if profile.preferred_channel is None:
            raise ValueError(f"profile {owner_profile!r} has no preferred_channel")
        return profile.preferred_channel
