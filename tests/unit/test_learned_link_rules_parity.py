"""Unit tests that the bot and the ops repo's script give one verdict on a learned link's file (D255, R-5.11).

The script cannot import the bot, so it holds the bot's rules for the file a second
time. These tests feed both the same texts: a rule changed on one side only fails here.
"""

from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest

from invoicebot.fetchers import link_template
from invoicebot.fetchers.link_template import LinkFormat
from invoicebot.github import learned_link_file
from invoicebot.github.learned_link_file import MAX_FILE_CHARS, file_text, parse_file, render_link_issue
from invoicebot.store.learned_links import APPROVED, REJECTED

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / "deploy" / "ops-repo" / "scripts" / "learned_link_pr.py"


def _load_script() -> ModuleType:
    spec = importlib.util.spec_from_file_location("learned_link_pr", SCRIPT)
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    # A dataclass in a module loaded by path looks its module up by name.
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


learned_link_pr = _load_script()

#: From tests/synthetic_rucs.txt; no real RUC may appear here.
RUC = "20000000001"
PERSON_RUC = "10000000006"
#: The person's RUC with its first two digits written as JSON escapes.
ESCAPED_PERSON_RUC = "\\u0031\\u0030" + PERSON_RUC[2:]
#: The person's RUC split after its ``10``, and the same shape with a wrong check digit. Neither holds a
#: run of exactly 8 digits, so only the check digit decides.
SPLIT_PERSON_RUC = "10-000000006"
SPLIT_NOT_A_RUC = "10-000000005"
#: The person's RUC with its first two digits percent-encoded, as a link can carry it.
ENCODED_PERSON_RUC = "%31%30" + PERSON_RUC[2:]
#: The person's RUC where the escaped text shows a digit before it (``\u00f1``) and one after.
HIDDEN_PERSON_RUC = "ñ" + PERSON_RUC + "5"
#: A synthetic DNI: any run of exactly 8 digits.
DNI = "12345678"
PLACEHOLDER = "PLACEHOLDER"
CHANGED_AT = "2026-12-24T11:00:00.000000Z"
BASE = "https://portal.example.pe/doc"
EMOJI_LITERAL = "\U0001f600" * link_template.MAX_VALUE_CHARS

SERIE: dict[str, Any] = {"name": "s", "literal": None, "fmt": "serie"}
NUMERO: dict[str, Any] = {"name": "n", "literal": None, "fmt": "numero"}
NUMERO_8: dict[str, Any] = {"name": "n", "literal": None, "fmt": "numero_8"}


def _kept(literal: str, name: str = "k") -> dict[str, Any]:
    """Return a parameter whose value is kept as read."""
    return {"name": name, "literal": literal, "fmt": None}


def _approved(**changes: Any) -> dict[str, Any]:
    """Return an approved link's file with 2 proofs, changed by ``changes``."""
    link = {
        "format": 1,
        "ruc": RUC,
        "state": "approved",
        "proofs": 2,
        "last_receipt": "01-F001-119",
        "changed_at": CHANGED_AT,
        "template": {"base": BASE, "params": [SERIE, NUMERO]},
    }
    return {**link, **changes}


def _veto(**changes: Any) -> dict[str, Any]:
    """Return the file of the owner's veto, changed by ``changes``."""
    return _approved(**{"state": "rejected", "template": None, **changes})


def _with_params(*params: dict[str, Any]) -> dict[str, Any]:
    """Return an approved link's file whose template holds exactly ``params``."""
    return _approved(template={"base": BASE, "params": list(params)})


def _with_base(base: str) -> dict[str, Any]:
    """Return an approved link's file whose template starts at ``base``."""
    return _approved(template={"base": base, "params": [SERIE, NUMERO]})


def _without(key: str) -> dict[str, Any]:
    """Return an approved link's file that lacks ``key``."""
    return {name: value for name, value in _approved().items() if name != key}


def _text(link: Any, *, escaped: bool = True) -> str:
    """Return ``link`` as JSON, with non-ASCII characters as they are unless ``escaped``."""
    return json.dumps(link, ensure_ascii=escaped)


def _emoji_text(literals: int) -> str:
    """Return a file with ``literals`` parameters of 300 emoji, which grow twelvefold when escaped."""
    kept = [_kept(EMOJI_LITERAL, f"k{number}") for number in range(literals)]
    return _text(_with_params(SERIE, NUMERO, *kept), escaped=False)


ACCEPTED: dict[str, str] = {
    "approved": _text(_approved()),
    "rejected with no proof and no receipt": _text(_veto(proofs=0, last_receipt=None)),
    "rejected with 2 proofs": _text(_veto()),
    "a literal parameter": _text(_with_params(SERIE, NUMERO, _kept("abc"))),
    "a split number that is no person's RUC": _text(_with_params(SERIE, NUMERO, _kept(SPLIT_NOT_A_RUC))),
    "a literal of 7 digits": _text(_with_params(SERIE, NUMERO, _kept(DNI[:7]))),
    "a literal of 9 digits": _text(_with_params(SERIE, NUMERO, _kept(DNI + "9"))),
    "8 digits in a name": _text(_with_params(SERIE, NUMERO, _kept("abc", DNI))),
    "numero_8": _text(_with_params(SERIE, NUMERO_8)),
    "a non-ASCII literal": _text(_with_params(SERIE, NUMERO, _kept("ñandú")), escaped=False),
    "10 literals of 300 emoji": _emoji_text(10),
    "proofs at the maximum": _text(_approved(proofs=learned_link_file.MAX_PROOFS)),
    "base of 300 characters": _text(_with_base(BASE.ljust(link_template.MAX_VALUE_CHARS, "a"))),
    "20 parameters": _text(
        _with_params(
            SERIE, NUMERO, *(_kept("abc", f"k{number}") for number in range(link_template.MAX_PARAMS - 2))
        )
    ),
    "a name of 80 characters": _text(
        _with_params(SERIE, NUMERO, _kept("abc", "k" * link_template.MAX_NAME_CHARS))
    ),
}

REFUSED: dict[str, str] = {
    "not JSON": "not json",
    "a list": _text([_approved()]),
    "an extra key": _text(_approved(note="x")),
    "a missing key": _text(_without("proofs")),
    "a duplicate key": '{"format": 1, ' + _text(_approved())[1:],
    "format 2": _text(_approved(format=2)),
    "format true": _text(_approved(format=True)),
    "format 1.0": _text(_approved(format=1.0)),
    "RUC of 10 digits": _text(_approved(ruc=RUC[:10])),
    "RUC with a bad check digit": _text(_approved(ruc="20000000002")),
    "RUC as a number": _text(_approved(ruc=int(RUC))),
    "a person's RUC": _text(_approved(ruc=PERSON_RUC)),
    "a person's RUC in a literal": _text(_with_params(SERIE, NUMERO, _kept(PERSON_RUC))),
    "a person's RUC in a literal, escaped": _text(_with_params(SERIE, NUMERO, _kept(PLACEHOLDER))).replace(
        PLACEHOLDER, ESCAPED_PERSON_RUC
    ),
    "a person's RUC in a literal, split after its 10": _text(
        _with_params(SERIE, NUMERO, _kept(SPLIT_PERSON_RUC))
    ),
    "a person's RUC in a literal, after another digit": _text(
        _with_params(SERIE, NUMERO, _kept("9" + PERSON_RUC))
    ),
    "a person's RUC in a literal, percent-encoded": _text(
        _with_params(SERIE, NUMERO, _kept(ENCODED_PERSON_RUC))
    ),
    "a person's RUC in a literal, after a non-ASCII letter and before a digit": _text(
        _with_params(SERIE, NUMERO, _kept(HIDDEN_PERSON_RUC))
    ),
    "a person's RUC in a name, percent-encoded": _text(
        _with_params(SERIE, NUMERO, _kept("abc", ENCODED_PERSON_RUC))
    ),
    "a person's RUC in the base, percent-encoded": _text(_with_base(f"{BASE}/{ENCODED_PERSON_RUC}")),
    "a DNI in a literal": _text(_with_params(SERIE, NUMERO, _kept(DNI))),
    "a DNI inside a literal": _text(_with_params(SERIE, NUMERO, _kept(f"dni-{DNI}-x"))),
    "a DNI in a literal, percent-encoded": _text(_with_params(SERIE, NUMERO, _kept("%31" + DNI[1:]))),
    "a mail address in a literal": _text(_with_params(SERIE, NUMERO, _kept("ana@example.pe"))),
    "a mail address in a literal, percent-encoded": _text(
        _with_params(SERIE, NUMERO, _kept("ana%40example.pe"))
    ),
    "state other": _text(_approved(state="other")),
    "state worked": _text(_approved(state="worked")),
    "proofs -1": _text(_approved(proofs=-1)),
    "proofs true": _text(_approved(proofs=True)),
    'proofs "1"': _text(_approved(proofs="1")),
    "proofs over the maximum": _text(_approved(proofs=learned_link_file.MAX_PROOFS + 1)),
    "approved with proofs 0": _text(_approved(proofs=0)),
    "approved with no receipt": _text(_approved(last_receipt=None)),
    "a receipt with a space": _text(_approved(last_receipt="01-F001 119")),
    "a receipt ending in a newline": _text(_approved(last_receipt="01-F001-119\n")),
    "changed_at missing": _text(_without("changed_at")),
    "changed_at without the fraction": _text(_approved(changed_at="2026-12-24T11:00:00Z")),
    "changed_at with +00:00": _text(_approved(changed_at="2026-12-24T11:00:00.000000+00:00")),
    "changed_at of month 13": _text(_approved(changed_at="2026-13-24T11:00:00.000000Z")),
    "changed_at ending in a newline": _text(_approved(changed_at=CHANGED_AT + "\n")),
    "approved with a null template": _text(_approved(template=None)),
    "rejected with a template": _text(_approved(state="rejected")),
    "base http": _text(_with_base("http://portal.example.pe/doc")),
    "base with a query": _text(_with_base(BASE + "?a=1")),
    "base with a fragment": _text(_with_base(BASE + "#top")),
    "base with user info": _text(_with_base("https://user@portal.example.pe/doc")),
    "base with a backtick": _text(_with_base("https://portal.example.pe/d`oc")),
    "literal with a backtick": _text(_with_params(SERIE, NUMERO, _kept("x`y"))),
    "base with a port": _text(_with_base("https://portal.example.pe:8443/doc")),
    "base with a backslash": _text(_with_base(BASE + "\\x")),
    "base with a non-ASCII character": _text(_with_base(BASE + "/ñ"), escaped=False),
    "base of 301 characters": _text(_with_base(BASE.ljust(link_template.MAX_VALUE_CHARS + 1, "a"))),
    "no serie": _text(_with_params(NUMERO, _kept("abc"))),
    "no number": _text(_with_params(SERIE, _kept("abc"))),
    "a parameter with both": _text(
        _with_params(SERIE, NUMERO, {"name": "k", "literal": "abc", "fmt": "tipo"})
    ),
    "a parameter with neither": _text(
        _with_params(SERIE, NUMERO, {"name": "k", "literal": None, "fmt": None})
    ),
    "a parameter without the literal key": _text(_with_params(SERIE, NUMERO, {"name": "k", "fmt": "tipo"})),
    "a parameter with an unknown fmt": _text(
        _with_params(SERIE, NUMERO, {"name": "k", "literal": None, "fmt": "total_3"})
    ),
    "21 parameters": _text(
        _with_params(
            SERIE,
            NUMERO,
            *(_kept("abc", f"k{number}") for number in range(link_template.MAX_PARAMS - 1)),
        )
    ),
    "a name of 81 characters": _text(
        _with_params(SERIE, NUMERO, _kept("abc", "k" * (link_template.MAX_NAME_CHARS + 1)))
    ),
    "a literal of 301 characters": _text(
        _with_params(SERIE, NUMERO, _kept("a" * (link_template.MAX_VALUE_CHARS + 1)))
    ),
    "a control character in a literal": _text(_with_params(SERIE, NUMERO, _kept("a\x01b"))),
    "the delete character in a literal": _text(_with_params(SERIE, NUMERO, _kept("a\x7fb"))),
    "a literal written as a lone surrogate": _text(_with_params(SERIE, NUMERO, _kept("\ud800"))),
    "18 literals of 300 emoji": _emoji_text(18),
    "NaN": _text(_approved(proofs=float("nan"))),
    "a text over the size limit": _text(_approved()) + " " * MAX_FILE_CHARS,
    "nested too deep": "[" * 50000,
}

CASES = [pytest.param(text, True, id=name) for name, text in ACCEPTED.items()] + [
    pytest.param(text, False, id=name) for name, text in REFUSED.items()
]
ACCEPTED_CASES = [pytest.param(text, id=name) for name, text in ACCEPTED.items()]


@pytest.mark.parametrize(("text", "accepted"), CASES)
def test_bot_and_script_give_the_same_verdict(text: str, accepted: bool) -> None:
    """R-5.11: the bot's ``parse_file`` and the script's ``validate`` accept and refuse the same texts."""
    assert (parse_file(text) is not None) is accepted
    assert (learned_link_pr.validate(text) is not None) is accepted


def test_table_texts_reach_the_rule_they_name() -> None:
    """R-5.11: the escaped and the over-long cases are refused by their own rule, not by the text's size."""
    assert PERSON_RUC not in REFUSED["a person's RUC in a literal, escaped"]
    assert ESCAPED_PERSON_RUC in REFUSED["a person's RUC in a literal, escaped"]
    assert "\\ud800" in REFUSED["a literal written as a lone surrogate"]
    assert len(REFUSED["18 literals of 300 emoji"]) <= MAX_FILE_CHARS
    assert len(REFUSED["nested too deep"]) <= MAX_FILE_CHARS


@pytest.mark.parametrize(
    ("bot_module", "name"),
    [
        (learned_link_file, "FORMAT_VERSION"),
        (learned_link_file, "STATES"),
        (learned_link_file, "CHANGED_AT_FORMAT"),
        (learned_link_file, "MAX_FILE_CHARS"),
        (learned_link_file, "MAX_PROOFS"),
        (link_template, "MAX_PARAMS"),
        (link_template, "MAX_NAME_CHARS"),
        (link_template, "MAX_VALUE_CHARS"),
    ],
)
def test_script_constant_equals_the_bots(bot_module: ModuleType, name: str) -> None:
    """R-5.11: each limit the script writes again has the bot's value."""
    assert getattr(learned_link_pr, name) == getattr(bot_module, name)


def test_script_formats_are_the_bots_link_formats() -> None:
    """R-5.11: the script knows exactly the formats of ``LinkFormat``."""
    assert {fmt.value for fmt in LinkFormat} == learned_link_pr.FORMATS


def test_filed_states_are_the_stores_approved_and_rejected() -> None:
    """R-5.11: both sides file the store's ``approved`` and ``rejected``, in that order."""
    assert learned_link_file.STATES == (APPROVED, REJECTED)
    assert learned_link_pr.STATES == (APPROVED, REJECTED)


@pytest.mark.parametrize("text", ACCEPTED_CASES)
def test_accepted_text_is_written_the_same_by_both(text: str) -> None:
    """R-5.11: the script's ``canonical`` of an accepted text is the bot's ``file_text`` of it."""
    link = parse_file(text)
    checked = learned_link_pr.validate(text)
    assert link is not None
    assert checked is not None

    assert learned_link_pr.canonical(checked) == file_text(link)


@pytest.mark.parametrize("text", ACCEPTED_CASES)
def test_script_merges_the_issue_the_bot_renders(text: str) -> None:
    """R-5.11: with no file yet, the body from ``render_link_issue`` merges as the bot's own file text."""
    link = parse_file(text)
    assert link is not None
    _, body = render_link_issue(link)

    decision = learned_link_pr.decide(body, None)

    assert decision.verdict == learned_link_pr.MERGE
    assert decision.text == file_text(link)
