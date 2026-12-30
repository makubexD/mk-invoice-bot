"""Tests for the learned link file and the issue that carries it (R-5.11, D255, D256)."""

from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from typing import Any

import pytest
from pydantic import ValidationError

from invoicebot.fetchers.link_template import LinkFormat, LinkParam, LinkTemplate
from invoicebot.github.learned_link_file import (
    MAX_FILE_CHARS,
    LinkFile,
    changed_at_moment,
    changed_at_text,
    file_text,
    parse_file,
    render_link_issue,
)

# From tests/synthetic_rucs.txt.
RUC = "20000000001"
PERSON_RUC = "10000000006"
BASE = "https://portal.example.pe/doc"
CHANGED_AT = "2026-12-24T22:20:00.123456Z"

SERIE = LinkParam(name="s", fmt=LinkFormat.SERIE)
NUMERO = LinkParam(name="n", fmt=LinkFormat.NUMERO)
#: 300 characters that take 3,600 once the file escapes them.
WIDE_VALUE = "\U0001f600" * 300


def _template(*extra: LinkParam, base: str = BASE) -> LinkTemplate:
    return LinkTemplate(base=base, params=(SERIE, NUMERO, *extra))


def _approved(**changes: Any) -> LinkFile:
    fields: dict[str, Any] = {
        "format": 1,
        "ruc": RUC,
        "state": "approved",
        "proofs": 2,
        "last_receipt": "01-F001-119",
        "changed_at": CHANGED_AT,
        "template": _template(),
    }
    return LinkFile(**(fields | changes))


def _rejected() -> LinkFile:
    return _approved(state="rejected", proofs=0, last_receipt=None, template=None)


def _wide(count: int) -> LinkTemplate:
    return _template(*(LinkParam(name=f"k{index}", literal=WIDE_VALUE) for index in range(count)))


def test_file_text_is_stable_sorted_and_ends_with_one_newline() -> None:
    """R-5.11: the same link always gives the same text, keys sorted, one final newline."""
    text = file_text(_approved())

    assert text == file_text(_approved())
    assert text.endswith("}\n")
    assert not text.endswith("\n\n")
    data = json.loads(text)
    assert list(data) == sorted(data)
    assert list(data["template"]["params"][0]) == ["fmt", "literal", "name"]


@pytest.mark.parametrize("link", [_approved(), _rejected()], ids=["approved", "rejected"])
def test_parse_file_reads_back_what_file_text_wrote(link: LinkFile) -> None:
    """R-5.11: an approved link and a veto both survive the file."""
    assert parse_file(file_text(link)) == link


def test_link_approved_at_its_first_proof_is_filed_and_reads_back() -> None:
    """D256, R-5.11: an approved link with one proof, a receipt and a template of formats only is a file."""
    link = _approved(proofs=1, template=LinkTemplate(base=BASE, params=(SERIE, NUMERO)))

    assert parse_file(file_text(link)) == link


def test_changed_at_is_written_in_utc_and_read_back() -> None:
    """R-5.11: the time of the change has one UTC form and reads back as the same instant."""
    lima = timezone(timedelta(hours=-5))
    moment = datetime(2026, 12, 24, 17, 20, 0, 500000, tzinfo=lima)

    text = changed_at_text(moment)

    assert text == "2026-12-24T22:20:00.500000Z"
    assert changed_at_moment(text) == moment
    assert changed_at_moment(text).utcoffset() == timedelta(0)


def test_render_link_issue_gives_the_title_the_marker_and_one_json_block() -> None:
    """R-5.11: the issue names the issuer and its state and carries the file in one json block."""
    link = _approved()

    title, body = render_link_issue(link)

    assert title == "learned link 20000000001: approved"
    assert body.splitlines()[0] == "<!-- learned-link:20000000001 -->"
    assert body.count("```json\n") == 1
    assert body.split("```json\n")[1].split("```")[0] == file_text(link)


def test_render_link_issue_golden_body_is_unchanged() -> None:
    """R-5.11, D256: a normal link renders byte for byte as before."""
    _, body = render_link_issue(_approved())

    assert body == f"<!-- learned-link:{RUC} -->\n\n```json\n{file_text(_approved())}```\n"
    assert body.count("`") == 6


@pytest.mark.parametrize(
    ("changes", "reason"),
    [
        ({"ruc": PERSON_RUC}, "natural person"),
        ({"template": _template(LinkParam(name="doc", literal=PERSON_RUC))}, "natural person"),
        (
            {"template": _template(LinkParam(name="doc", literal="%31%30" + PERSON_RUC[2:]))},
            "natural person",
        ),
        ({"template": _template(LinkParam(name="doc", literal="12345678"))}, "document or mail address"),
        (
            {"template": _template(LinkParam(name="m", literal="ana%40example.pe"))},
            "document or mail address",
        ),
        ({"ruc": "20000000002"}, "not a RUC"),
        ({"state": "worked"}, "not a state that is filed"),
        ({"state": "rejected"}, "a template exactly when approved"),
        ({"template": None}, "a template exactly when approved"),
        ({"proofs": 0}, "approved without a proof or a receipt"),
        ({"changed_at": "2026-12-24T22:20:00Z"}, "not the UTC form"),
        ({"changed_at": "2026-12-24T22:20:00.123456+00:00"}, "not the UTC form"),
        ({"changed_at": "2026-13-24T22:20:00.123456Z"}, "does not match format"),
        ({"last_receipt": "01-F001-119\n"}, "not a receipt number"),
        ({"template": _template(LinkParam(name="a", literal="x`y"))}, "a backtick"),
        ({"template": _template(LinkParam(name="a`b", literal="x"))}, "a backtick"),
        ({"template": _template(base="https://portal.example.pe/d`oc")}, "a backtick"),
        ({"template": _template(base="https://user@portal.example.pe/doc")}, "plain https host"),
        ({"template": _template(base="https://portal.example.pe:8443/doc")}, "plain https host"),
        ({"template": _template(base="https://portal.example.pe/doc\\x")}, "plain https host"),
        ({"template": LinkTemplate(base=BASE, params=(NUMERO,))}, "no serie or no number"),
        ({"template": LinkTemplate(base=BASE, params=(SERIE,))}, "no serie or no number"),
        ({"template": _wide(18)}, "over the size limit"),
    ],
    ids=[
        "person-ruc",
        "person-ruc-in-a-literal",
        "person-ruc-percent-encoded",
        "dni-in-a-literal",
        "mail-address-percent-encoded",
        "bad-check-digit",
        "state-worked",
        "rejected-with-a-template",
        "approved-without-a-template",
        "approved-with-no-proof",
        "no-fraction",
        "offset",
        "month-13",
        "receipt-ends-in-a-newline",
        "backtick-in-a-literal",
        "backtick-in-a-name",
        "backtick-in-the-base",
        "user-info",
        "port",
        "backslash",
        "no-serie",
        "no-number",
        "64,800-characters",
    ],
)
def test_link_file_refuses_what_must_not_be_filed(changes: dict[str, Any], reason: str) -> None:
    """R-5.11: a person's RUC, DNI or mail address, an odd base, a bad state or time, no proof: refused."""
    with pytest.raises(ValidationError, match=reason):
        _approved(**changes)


def test_link_file_under_the_size_limit_is_accepted() -> None:
    """R-5.11: ten escaped literals of 300 characters stay under the size limit."""
    assert len(file_text(_approved(template=_wide(10)))) <= MAX_FILE_CHARS


def _with_literal(written: str) -> str:
    """Return a valid file whose one literal entry, key and comma included, is written another way."""
    text = file_text(_approved(template=_template(LinkParam(name="k", literal="constant"))))
    return text.replace('"literal": "constant",', written)


@pytest.mark.parametrize(
    "text",
    [
        file_text(_approved()).replace('"format": 1,', '"format": 1,\n  "format": 1,'),
        file_text(_approved()).replace('"proofs": 2', '"proofs": NaN'),
        "[" * 50000,
        file_text(_approved()) + " " * MAX_FILE_CHARS,
        _with_literal('"literal": "\\ud800",'),
        _with_literal(""),
    ],
    ids=[
        "duplicate-key",
        "nan",
        "nested-too-deep",
        "over-the-size-limit",
        "lone-surrogate",
        "no-literal-key",
    ],
)
def test_parse_file_gives_none_for_a_text_the_rules_refuse(text: str) -> None:
    """R-5.11: a text that is not plain, complete JSON of the file gives no link."""
    assert parse_file(text) is None
