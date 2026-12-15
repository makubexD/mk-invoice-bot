"""People helpers: sender index for database people, WhatsApp numbers and invite codes (R-K19)."""

from __future__ import annotations

import hashlib
import hmac
import re
import secrets
from collections.abc import Iterable, Mapping
from types import MappingProxyType

from invoicebot.kernel.store import DbPerson

INVITE_ALPHABET = "ABCDEFGHJKMNPQRSTUVWXYZ23456789"
INVITE_CODE_LENGTH = 8
INVITE_PATTERN = re.compile(rf"/start inv-([{INVITE_ALPHABET}]{{{INVITE_CODE_LENGTH}}})")
#: On WhatsApp the person sends the code itself, as their whole message (E-D215).
WHATSAPP_CODE_PATTERN = re.compile(rf"inv-([{INVITE_ALPHABET}]{{{INVITE_CODE_LENGTH}}})", re.IGNORECASE)
WHATSAPP_NUMBER = re.compile(r"[1-9][0-9]{7,14}")
#: What a number is pasted with: any white space (a no-break one too), dashes, dots and brackets.
_WHATSAPP_NOISE = re.compile(r"[\s\-.()]")
#: A Peruvian mobile typed without the country code 51, which would bind a number that is not theirs.
_PE_MOBILE_WITHOUT_CODE = re.compile(r"9[0-9]{8}")


class DbSenders:
    """Resolve a channel sender to a database person; the dicts are refilled in place so views stay live."""

    def __init__(self) -> None:
        self._people: dict[str, DbPerson] = {}
        self._telegram: dict[str, int] = {}
        self._whatsapp: dict[str, str] = {}
        #: Live read-only views, profile id to Telegram user id or WhatsApp number.
        self.telegram_ids: Mapping[str, int] = MappingProxyType(self._telegram)
        self.whatsapp_numbers: Mapping[str, str] = MappingProxyType(self._whatsapp)
        self._by_channel: dict[str, Mapping[str, int | str]] = {
            "telegram": self.telegram_ids,
            "whatsapp": self.whatsapp_numbers,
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
        for profile_id, address in self._by_channel.get(channel, {}).items():
            if str(address) == sender_id:
                return profile_id
        return None

    def is_db(self, profile_id: str) -> bool:
        """Return whether ``profile_id`` is a known database person."""
        return profile_id in self._people

    def get(self, profile_id: str) -> DbPerson | None:
        """Return the database person with this id, or None."""
        return self._people.get(profile_id)


def normalize_whatsapp(text: str) -> str | None:
    """Return the digits of a WhatsApp number typed by a person, or None when it is not one."""
    cleaned = _WHATSAPP_NOISE.sub("", text)
    cleaned = cleaned.removeprefix("+")
    if _PE_MOBILE_WITHOUT_CODE.fullmatch(cleaned):
        return None
    return cleaned if WHATSAPP_NUMBER.fullmatch(cleaned) else None


def assumed_peru_number(text: str) -> str | None:
    """Return ``51`` and a number written as a Peruvian mobile without it, else None (E-D700).

    The caller must have it confirmed before it gives anyone access.
    """
    cleaned = _WHATSAPP_NOISE.sub("", text)
    return f"51{cleaned}" if _PE_MOBILE_WITHOUT_CODE.fullmatch(cleaned) else None


def telegram_link_text(code: str) -> str:
    """Return what is hashed for a Telegram link code.

    Not the code alone: an image from before the ``channel`` column must never take it as a WhatsApp code.
    """
    return f"telegram:{code}"


def new_invite_code() -> str:
    """Return a fresh random invite code (E-D012)."""
    return "".join(secrets.choice(INVITE_ALPHABET) for _ in range(INVITE_CODE_LENGTH))


def hash_code(key: str, code: str) -> str:
    """Return the keyed digest stored instead of the code (E-D222)."""
    return hmac.new(key.encode("utf-8"), f"code:{code}".encode(), hashlib.sha256).hexdigest()
