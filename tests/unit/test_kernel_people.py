"""R-K19, E-D012: unit tests for the sender index, WhatsApp numbers and invite codes."""

import hashlib

import pytest

from invoicebot.kernel.people import (
    INVITE_ALPHABET,
    INVITE_CODE_LENGTH,
    INVITE_PATTERN,
    DbSenders,
    hash_code,
    new_invite_code,
    normalize_whatsapp,
)
from invoicebot.kernel.store import DbPerson


def test_resolve_telegram_as_string_and_other_channel_none() -> None:
    """R-K19: a Telegram id resolves as a string; the same digits are not a WhatsApp number."""
    senders = DbSenders()
    senders.load([DbPerson("p-1", "Luis", 123, None)])
    assert senders.resolve("telegram", "123") == "p-1"
    assert senders.resolve("whatsapp", "123") is None
    assert senders.resolve("sms", "123") is None


def test_add_updates_live_view_and_load_empties_it() -> None:
    """R-K19: a view taken before add or load stays live."""
    senders = DbSenders()
    senders.load([DbPerson("p-1", "Luis", 123, None)])
    view = senders.whatsapp_numbers
    senders.add(DbPerson("p-2", "Ana", None, "51987654321"))
    assert senders.resolve("whatsapp", "51987654321") == "p-2"
    assert view["p-2"] == "51987654321"
    senders.load([])
    assert len(view) == 0


def test_remove_drops_address() -> None:
    """R-K19: a removed person no longer resolves."""
    senders = DbSenders()
    senders.add(DbPerson("p-2", "Ana", None, "51987654321"))
    senders.remove("p-2")
    assert senders.resolve("whatsapp", "51987654321") is None
    assert senders.get("p-2") is None


def test_is_db() -> None:
    """R-K19: only loaded people are database people."""
    senders = DbSenders()
    senders.load([DbPerson("p-1", "Luis", 123, None)])
    assert senders.is_db("p-1")
    assert not senders.is_db("ana")


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("+51 987-654-321", "51987654321"),
        ("(51) 987 654 321", "51987654321"),
        ("0987654321", None),
        ("1234567", None),
        ("51 98a", None),
        ("987654321", None),
        ("51987654321", "51987654321"),
        ("+51 987 654 321", "51987654321"),
        ("12345678", "12345678"),
    ],
)
def test_normalize_whatsapp(text: str, expected: str | None) -> None:
    """R-K19, R-K22: numbers are reduced to digits and checked."""
    assert normalize_whatsapp(text) == expected


def test_new_invite_code_matches_pattern() -> None:
    """E-D012: a new code uses only the alphabet and matches the start pattern."""
    code = new_invite_code()
    assert len(code) == INVITE_CODE_LENGTH
    assert set(code) <= set(INVITE_ALPHABET)
    assert INVITE_PATTERN.fullmatch("/start inv-" + code)


@pytest.mark.parametrize(
    "text",
    ["/start inv-abcdefgh", "/start inv-ABCDEFG", "/start inv-ABCDEFGHJ", "/start inv-ABCDEFGL"],
)
def test_invite_pattern_rejects(text: str) -> None:
    """E-D012: wrong case, length or a letter outside the alphabet is rejected."""
    assert INVITE_PATTERN.fullmatch(text) is None


def test_hash_code_is_keyed() -> None:
    """E-D222: the stored digest needs the key and is not the plain SHA-256 of the code."""
    stored = hash_code("key", "ABCDEFGH")
    assert stored != hashlib.sha256(b"ABCDEFGH").hexdigest()
    assert stored != hash_code("other key", "ABCDEFGH")
    assert stored == hash_code("key", "ABCDEFGH")
