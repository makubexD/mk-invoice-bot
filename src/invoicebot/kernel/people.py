"""People helpers: sender index for database people, WhatsApp numbers and invite codes (R-K19)."""

from __future__ import annotations

import hashlib
import re
import secrets
from collections.abc import Iterable, Mapping
from types import MappingProxyType

from invoicebot.kernel.store import DbPerson

INVITE_ALPHABET = "ABCDEFGHJKMNPQRSTUVWXYZ23456789"
INVITE_CODE_LENGTH = 8
INVITE_PATTERN = re.compile(rf"/start inv-([{INVITE_ALPHABET}]{{{INVITE_CODE_LENGTH}}})")
WHATSAPP_NUMBER = re.compile(r"[1-9][0-9]{7,14}")
_WHATSAPP_NOISE = " -()"
_EMPTY: Mapping[str, int | str] = MappingProxyType({})


class DbSenders:
    """Resolve a channel sender to a database person; the dicts are refilled in place so views stay live."""

    def __init__(self) -> None:
        self._people: dict[str, DbPerson] = {}
        self._telegram: dict[str, int | str] = {}
        self._whatsapp: dict[str, int | str] = {}
        self._views: dict[str, Mapping[str, int | str]] = {
            "telegram": MappingProxyType(self._telegram),
            "whatsapp": MappingProxyType(self._whatsapp),
        }

    def load(self, people: Iterable[DbPerson]) -> None:
        """Replace every person with ``people``, keeping the address views live."""
        self._people.clear()
        self._telegram.clear()
        self._whatsapp.clear()
        for person in people:
            self.add(person)

    def add(self, person: DbPerson) -> None:
        """Add or replace one person and their channel address."""
        self.remove(person.profile_id)
        self._people[person.profile_id] = person
        if person.telegram_user_id is not None:
            self._telegram[person.profile_id] = person.telegram_user_id
        if person.whatsapp is not None:
            self._whatsapp[person.profile_id] = person.whatsapp

    def remove(self, profile_id: str) -> None:
        """Forget a person; unknown ids are ignored."""
        self._people.pop(profile_id, None)
        self._telegram.pop(profile_id, None)
        self._whatsapp.pop(profile_id, None)

    def resolve(self, channel: str, sender_id: str) -> str | None:
        """Return the profile id whose address on ``channel`` is ``sender_id``, or None."""
        for profile_id, address in self.addresses(channel).items():
            if str(address) == sender_id:
                return profile_id
        return None

    def is_db(self, profile_id: str) -> bool:
        """Return whether ``profile_id`` is a known database person."""
        return profile_id in self._people

    def get(self, profile_id: str) -> DbPerson | None:
        """Return the database person with this id, or None."""
        return self._people.get(profile_id)

    def addresses(self, channel: str) -> Mapping[str, int | str]:
        """Return a live read-only view of profile id to address on ``channel``."""
        return self._views.get(channel, _EMPTY)


def normalize_whatsapp(text: str) -> str | None:
    """Return the digits of a WhatsApp number typed by a person, or None when it is not one."""
    cleaned = text.translate({ord(c): None for c in _WHATSAPP_NOISE})
    cleaned = cleaned.removeprefix("+")
    return cleaned if WHATSAPP_NUMBER.fullmatch(cleaned) else None


def new_invite_code() -> str:
    """Return a fresh random invite code (E-D012)."""
    return "".join(secrets.choice(INVITE_ALPHABET) for _ in range(INVITE_CODE_LENGTH))


def hash_code(code: str) -> str:
    """Return the SHA-256 hex digest stored instead of the code (E-D012)."""
    return hashlib.sha256(code.encode("utf-8")).hexdigest()
