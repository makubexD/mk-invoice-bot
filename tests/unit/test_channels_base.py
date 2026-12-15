"""Tests for the channel port's profile resolution (R-1.9)."""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path

import pytest
from pydantic import ValidationError

from invoicebot.channels.base import (
    FILE_NAME_MAX,
    INBOUND_TEXT_MAX_CHARS,
    Attachment,
    Button,
    Document,
    InboundMessage,
    Link,
    OutboundMessage,
    clean_file_name,
    clean_name,
    split_lines,
)
from invoicebot.channels.profiles import ProfileIndex, sender_role
from invoicebot.config.loader import load_config
from invoicebot.config.models import Config
from invoicebot.pipeline.outgoing import safe_links

EXAMPLE = Path(__file__).resolve().parents[2] / "config" / "example.yaml"


@pytest.fixture(scope="module")
def cfg() -> Config:
    return load_config(EXAMPLE)


@pytest.fixture(scope="module")
def index(cfg: Config) -> ProfileIndex:
    return ProfileIndex.from_config(cfg)


def test_same_profile_on_both_channels(index: ProfileIndex) -> None:
    """R-1.9: a profile's WhatsApp number and Telegram id resolve to one profile_id."""
    assert index.resolve("whatsapp", "51999999999") == "yo"
    assert index.resolve("telegram", 100000001) == "yo"


def test_unknown_sender_resolves_to_none(index: ProfileIndex) -> None:
    """R-1.9: an id that is not in the allowlist resolves to None."""
    assert index.resolve("whatsapp", "51900000000") is None
    assert index.resolve("telegram", 999999999) is None


def test_replies_go_to_the_origin_channel(index: ProfileIndex) -> None:
    """R-1.9: a reply about an invoice keeps the channel the invoice came from."""
    assert index.reply_channel("whatsapp") == "whatsapp"
    assert index.reply_channel("telegram") == "telegram"


def test_admin_alerts_go_to_the_preferred_channel(index: ProfileIndex, cfg: Config) -> None:
    """R-1.9: admin alerts go to the owner profile's preferred_channel."""
    assert index.admin_channel(cfg.owner.profile) == "whatsapp"


def test_ids_do_not_cross_channels(index: ProfileIndex) -> None:
    """R-1.9: the same digits on the other channel must not match a profile."""
    assert index.resolve("whatsapp", "100000001") is None
    assert index.resolve("telegram", "51999999999") is None
    assert index.resolve("telegram", "100000001") == "yo"


def _fallback_to(profile_id: str) -> Callable[[str, str], str | None]:
    """Return a fallback that claims every sender as ``profile_id``."""
    return lambda _channel, _sender_id: profile_id


def test_config_profile_wins_over_the_fallback(cfg: Config) -> None:
    """R-K19: a config profile and a database person on one Telegram id resolve to the config profile."""
    index = ProfileIndex.from_config(cfg, fallback=_fallback_to("p-1"))

    assert index.resolve("telegram", 100000001) == "yo"


def test_fallback_resolves_a_sender_config_does_not_know(cfg: Config) -> None:
    """R-K19: a database person is resolved through the fallback, with the sender role."""
    index = ProfileIndex.from_config(cfg, fallback=_fallback_to("p-1"))

    profile_id = index.resolve("telegram", 999999999)

    assert profile_id == "p-1"
    assert sender_role(profile_id, cfg.owner.profile, frozenset({"yo"})) == "sender"


def test_fallback_gets_the_channel_and_the_sender_id_as_text(cfg: Config) -> None:
    """R-K19: the fallback is asked with the channel and the id compared as a string."""
    calls: list[tuple[str, str]] = []
    index = ProfileIndex.from_config(cfg, fallback=lambda channel, sender: calls.append((channel, sender)))

    assert index.resolve("telegram", 999999999) is None
    assert calls == [("telegram", "999999999")]


def test_link_accepts_an_https_url() -> None:
    """D194: a titled https URL with a host is accepted."""
    link = Link(title="x", url="https://onedrive.live.com/?id=1")

    assert link.title == "x"
    assert link.url == "https://onedrive.live.com/?id=1"


@pytest.mark.parametrize(
    "url",
    ["http://onedrive.live.com/?id=1", "javascript:alert(1)", "https:///x"],
)
def test_link_refuses_a_non_https_or_hostless_url(url: str) -> None:
    """D194: a link refuses a URL that is not https or has no host."""
    with pytest.raises(ValidationError):
        Link(title="x", url=url)


@pytest.mark.parametrize(
    "url",
    [
        "https://x.example/a\x00b",
        "https://x.example/a\nb",
        "https://x.example/a b",
        "https://x.example/a\x7fb",
        "https://user:pw@x.example/f",
        "https://user@x.example/f",
        "https://x.example:8443/f",
        "https://x.example/" + "a" * 2048,
    ],
)
def test_link_refuses_a_control_char_userinfo_odd_port_or_long_url(url: str) -> None:
    """D194: a link refuses control characters, credentials, a port other than 443 and over 2048 chars."""
    with pytest.raises(ValidationError):
        Link(title="x", url=url)


def test_link_accepts_the_https_port() -> None:
    """D194: an explicit 443 port is accepted."""
    assert Link(title="x", url="https://x.example:443/f").url == "https://x.example:443/f"


@pytest.mark.parametrize("title", ["a\nb", "a\x00b", "a\x7fb", "x" * 65])
def test_link_refuses_a_control_char_or_long_title(title: str) -> None:
    """D194: a link title refuses control characters and is capped at 64 characters."""
    with pytest.raises(ValidationError):
        Link(title=title, url="https://x.example/f")


@pytest.mark.parametrize(
    ("filename", "size"),
    [("a/b.pdf", 10), ("", 10), ("a.pdf", -1), ("a\nb.pdf", 10), ("a\x00.pdf", 10), (".", 10), ("..", 10)],
)
def test_document_refuses_a_bad_filename_or_size(filename: str, size: int) -> None:
    """D194: a document refuses a separator, a control char, a dot name, an empty name and a negative size."""
    with pytest.raises(ValidationError):
        Document(path="/data/mail/1/a.pdf", filename=filename, mime="application/pdf", size=size)


@pytest.mark.parametrize("mime", ["pdf", "application/", "a b/c", "text/plain\n", "text/plain; x=1", "a/b/c"])
def test_document_refuses_a_malformed_mime(mime: str) -> None:
    """D194: a document mime must look like type/subtype of token characters."""
    with pytest.raises(ValidationError):
        Document(path="/data/mail/1/a.pdf", filename="a.pdf", mime=mime, size=1)


def test_outbound_message_round_trips_links_and_document() -> None:
    """D194: links and a document survive the JSON dump and validate."""
    message = OutboundMessage(
        channel="telegram",
        recipient="yo",
        profile_id="yo",
        text="hola",
        links=[Link(title="📂 Abrir carpeta", url="https://x.example/1")],
        document=Document(
            path="/data/mail/1/factura.xlsx",
            filename="factura.xlsx",
            mime="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            size=10,
        ),
    )

    assert OutboundMessage.model_validate(message.model_dump(mode="json")) == message


def test_safe_links_drops_a_pair_the_validator_refuses() -> None:
    """D194: safe_links keeps the valid pair and drops the refused one."""
    links = safe_links([("a", "https://x.example/1"), ("b", "ftp://x")])

    assert links == [Link(title="a", url="https://x.example/1")]


def _inbound(text: str) -> InboundMessage:
    return InboundMessage(
        channel="whatsapp",
        external_id="m1",
        profile_id="owner",
        sender_role="owner",
        text=text,
        received_at=datetime(2026, 1, 1, tzinfo=UTC),
    )


def test_inbound_text_at_the_cap_builds() -> None:
    """R-1.9, D220: a message text of exactly 4096 characters is accepted."""
    assert len(_inbound("a" * INBOUND_TEXT_MAX_CHARS).text) == 4096


def test_inbound_text_over_the_cap_is_rejected() -> None:
    """R-1.9, D220: a message text of 4097 characters raises."""
    with pytest.raises(ValidationError, match="4096"):
        _inbound("a" * (INBOUND_TEXT_MAX_CHARS + 1))


def test_button_description_is_dumped_only_when_set() -> None:
    """R-G3, R-K16: a described button dumps its description; a plain one dumps exactly id and title."""
    described = Button(id="x", title="G-2026-11-14", description="Grifo Sur")

    assert described.model_dump(mode="json")["description"] == "Grifo Sur"
    assert Button(id="x", title="T").model_dump(mode="json") == {"id": "x", "title": "T"}
    assert Button.model_validate({"id": "x", "title": "T"}).description is None


def test_button_description_is_capped_at_72_characters() -> None:
    """R-G3: a 72-character description is valid and a 73-character one is a validation error."""
    assert Button(id="x", title="T", description="d" * 72).description == "d" * 72
    with pytest.raises(ValidationError):
        Button(id="x", title="T", description="d" * 73)


def test_split_lines_keeps_each_line_clean() -> None:
    """R-12.8: line breaks divide lines; no control character survives in one."""
    assert split_lines("200 gaseosa\r\n\n 5\u202e caja \n") == ("200 gaseosa", "5  caja")


def test_split_lines_of_one_line_is_empty() -> None:
    """R-12.8: a one-line message has only its ``text``."""
    assert split_lines("200 gaseosa\n") == ()


@pytest.mark.parametrize(
    ("raw", "cleaned"),
    [
        ("Certificado.pdf", "Certificado.pdf"),
        ("../../etc/passwd", "passwd"),
        ("a\\b\\c.pdf", "c.pdf"),
        ("uno\x00dos\n\u202e.pdf", "uno dos  .pdf"),
        ("..hidden.pdf", "hidden.pdf"),
        ("x" * 200 + ".pdf", "x" * (FILE_NAME_MAX - 4) + ".pdf"),
        ("a." + "x" * 200, "a." + "x" * (FILE_NAME_MAX - 2)),
        ("carpeta/", None),
        (" . ", None),
        (None, None),
    ],
)
def test_a_senders_file_name_is_cleaned(raw: str | None, cleaned: str | None) -> None:
    """D10: no path parts, unsafe characters or leading dots, and a capped length."""
    assert clean_file_name(raw) == cleaned


def test_a_stored_attachment_without_a_name_loads_and_stores_as_before() -> None:
    """R-9.13: the field is new, so it is neither required nor written when empty."""
    stored = {"kind": "pdf", "media_ref": "m1", "mime": "application/pdf", "size": 3}

    assert Attachment.model_validate(stored).model_dump(mode="json") == stored
    named = stored | {"name": "a.pdf"}
    assert Attachment.model_validate(named).model_dump(mode="json") == named


@pytest.mark.parametrize(
    ("raw", "kept"),
    [
        ("Soporte bcp-verifica.xyz/a", "Soporte bcp-verifica xyz a"),
        ("https://bcp.pe @soporte", "https bcp pe soporte"),
        ("José A. Pérez", "José A. Pérez"),
        ("bcp\u0301.pe bcp-.xyz a\uff0epe", "bc\u1e55 pe bcp- xyz a pe"),
    ],
)
def test_a_chosen_name_cannot_carry_a_link(raw: str, kept: str) -> None:
    """R-K31, E-D225: a stranger's name reaches the owner with no domain or @username to tap."""
    assert clean_name(raw) == kept
