"""Unit tests for the ops repo's rules script, ``learned_link_pr.py`` (D255, D256, R-5.11)."""

from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest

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
OTHER_RUC = "20000000010"
T0 = "2026-12-24T10:00:00.000000Z"
T1 = "2026-12-24T11:00:00.000000Z"
T2 = "2026-12-24T12:00:00.000000Z"
BASE = "https://portal.example.pe/doc"
VETO_STANDS = "the veto stands"
CHECK_HISTORY = "check the file's history for a veto before merging"


def _template(base: str = BASE, kept: str = "abc", number: str = "numero") -> dict[str, Any]:
    """Return a learnable template: serie, the number in format ``number`` and ``kept`` as read."""
    params = [
        {"name": "s", "literal": None, "fmt": "serie"},
        {"name": "n", "literal": None, "fmt": number},
        {"name": "k", "literal": kept, "fmt": None},
    ]
    return {"base": base, "params": params}


def _approved(changed_at: str = T1, **changes: Any) -> dict[str, Any]:
    """Return an approved link's file with 2 proofs, changed by ``changes``."""
    link = {
        "format": 1,
        "ruc": RUC,
        "state": "approved",
        "proofs": 2,
        "last_receipt": "01-F001-119",
        "changed_at": changed_at,
        "template": _template(),
    }
    return {**link, **changes}


def _veto(changed_at: str) -> dict[str, Any]:
    """Return the file of the owner's veto."""
    return _approved(changed_at, state="rejected", template=None)


def _first_proof(changed_at: str) -> dict[str, Any]:
    """Return the file of a link approved at its first proof: 1 proof and a template of formats only."""
    formats = [param for param in _template()["params"] if param["literal"] is None]
    return _approved(changed_at, proofs=1, template={"base": BASE, "params": formats})


def _body(text: str, ruc: str = RUC) -> str:
    """Return the issue body the bot writes for the file ``text``."""
    return f"<!-- learned-link:{ruc} -->\n\n```json\n{text}```\n"


def _issue(link: dict[str, Any]) -> str:
    return _body(learned_link_pr.canonical(link))


#: The other links an issue can bring: another base, another value kept as read, another format.
OTHER_TEMPLATES = [
    pytest.param(_template(base="https://portal.example.pe/otra"), id="base"),
    pytest.param(_template(kept="xyz"), id="literal"),
    pytest.param(_template(number="numero_8"), id="fmt"),
]
FILED = learned_link_pr.canonical(_approved())


def test_issue_with_no_file_yet_merges_its_file() -> None:
    """R-5.11, D255: an issuer's first file merges, and the text is the file the body carries."""
    link = _approved()

    decision = learned_link_pr.decide(_issue(link), None)

    assert decision == learned_link_pr.Decision(
        "merge", RUC, "approved", T1, learned_link_pr.canonical(link), learned_link_pr.COMMENT_NEW
    )
    assert decision.text == FILED


def test_link_approved_at_its_first_proof_merges_when_the_issuer_has_no_file() -> None:
    """D256, D255: one proof is enough for an approved link's file to merge."""
    link = _first_proof(T1)

    decision = learned_link_pr.decide(_issue(link), None)

    assert (decision.verdict, decision.text) == ("merge", learned_link_pr.canonical(link))


def test_link_approved_at_its_first_proof_is_in_doubt_over_another_template() -> None:
    """D256, D255: a first-proof link never replaces another link the file already holds."""
    assert learned_link_pr.decide(_issue(_first_proof(T2)), FILED).verdict == "in_doubt"


def test_issue_that_says_what_the_file_says_is_unchanged() -> None:
    """R-5.11, D255: a repeated issue writes nothing."""
    decision = learned_link_pr.decide(_issue(_approved()), FILED)

    assert (decision.verdict, decision.comment) == ("unchanged", learned_link_pr.COMMENT_UNCHANGED)


@pytest.mark.parametrize(
    ("link", "verdict"),
    [
        pytest.param(_approved(T2, proofs=3), "merge", id="later"),
        pytest.param(_approved(T0, proofs=3), "stale", id="earlier"),
        pytest.param(_approved(T1, last_receipt="01-F001-120"), "stale", id="same-time"),
    ],
)
def test_the_files_own_template_merges_only_when_later(link: dict[str, Any], verdict: str) -> None:
    """R-5.11, D255: the file's own link is updated by a later change, and by no other."""
    assert learned_link_pr.decide(_issue(link), FILED).verdict == verdict


@pytest.mark.parametrize("template", OTHER_TEMPLATES)
def test_another_template_that_is_later_is_in_doubt(template: dict[str, Any]) -> None:
    """R-5.11, D255: another link never merges by itself, and the comment shows both links and both times."""
    decision = learned_link_pr.decide(_issue(_approved(T2, template=template)), FILED)

    assert decision.verdict == "in_doubt"
    for shown in (template, _template()):
        assert json.dumps(shown, sort_keys=True, indent=2) in decision.comment
    assert f"In the file ({T1}):" in decision.comment
    assert f"In this issue ({T2}):" in decision.comment


@pytest.mark.parametrize("template", OTHER_TEMPLATES)
def test_another_template_that_is_earlier_is_stale(template: dict[str, Any]) -> None:
    """R-5.11, D255: an earlier change is closed whatever its link."""
    decision = learned_link_pr.decide(_issue(_approved(T0, template=template)), FILED)

    assert (decision.verdict, decision.comment) == ("stale", learned_link_pr.COMMENT_NOT_LATER)


@pytest.mark.parametrize("changed_at", [T2, T0])
def test_veto_merges_over_an_approved_file_whatever_its_time(changed_at: str) -> None:
    """R-5.11, D255: the owner's veto is written over an approved file, with no template."""
    decision = learned_link_pr.decide(_issue(_veto(changed_at)), FILED)

    assert (decision.verdict, decision.state) == ("merge", "rejected")
    assert decision.text is not None
    assert json.loads(decision.text)["template"] is None


def test_approved_link_over_a_vetoed_file_is_stale() -> None:
    """R-5.11, D255: no later issue lifts a veto, and the comment says the veto stands."""
    vetoed = learned_link_pr.canonical(_veto(T1))

    decision = learned_link_pr.decide(_issue(_approved(T2)), vetoed)

    assert decision.verdict == "stale"
    assert VETO_STANDS in decision.comment


def test_veto_over_a_vetoed_file_merges() -> None:
    """R-5.11, D255: a veto is written over an earlier veto."""
    vetoed = learned_link_pr.canonical(_veto(T1))

    assert learned_link_pr.decide(_issue(_veto(T2)), vetoed).verdict == "merge"


def test_approved_link_over_a_file_that_does_not_validate_is_in_doubt() -> None:
    """R-5.11, D255: a file that does not validate may have been a veto: it is named, not copied."""
    decision = learned_link_pr.decide(_issue(_approved(T2)), "{not json")

    assert decision.verdict == "in_doubt"
    assert CHECK_HISTORY in decision.comment
    assert f"learned_links/{RUC}.json" in decision.comment
    assert "not json" not in decision.comment


def test_veto_over_a_file_that_does_not_validate_merges() -> None:
    """R-5.11, D255: the owner's veto is written over a file that does not validate."""
    assert learned_link_pr.decide(_issue(_veto(T2)), "{not json").verdict == "merge"


@pytest.mark.parametrize(
    "body",
    [
        pytest.param(f"<!-- learned-link:{RUC} -->\n\n{FILED}", id="no-block"),
        pytest.param(_body(FILED) + f"\n```json\n{FILED}```\n", id="two-blocks"),
        pytest.param(f"```json\n{FILED}```\n", id="no-marker"),
        pytest.param(f"<!-- learned-link:{RUC} -->\n" + _body(FILED), id="two-markers"),
        pytest.param(_body(FILED, OTHER_RUC), id="marker-of-another-ruc"),
        pytest.param(_body(FILED) + " " * learned_link_pr.MAX_BODY_CHARS, id="over-the-size-limit"),
        pytest.param(_body("{not json\n"), id="bad-file"),
        pytest.param(_issue(_approved(state="worked")), id="state-worked"),
        pytest.param(_issue(_approved(proofs=0)), id="approved-with-no-proof"),
        pytest.param(_body(learned_link_pr.canonical(_approved(ruc="../x")), "../x"), id="ruc-is-a-path"),
    ],
)
def test_body_that_is_not_a_marker_and_a_valid_file_is_invalid(body: str) -> None:
    """R-5.11, D255: an invalid body decides nothing, and its comment holds nothing of the body."""
    decision = learned_link_pr.decide(body, FILED)

    assert decision == learned_link_pr.Decision(
        "invalid", None, None, None, None, learned_link_pr.COMMENT_INVALID
    )


def test_crlf_body_is_read_as_its_lf_form() -> None:
    """R-5.11, D255: a body whose lines end in CRLF carries the same file."""
    body = _issue(_approved())

    assert learned_link_pr.decide(body.replace("\n", "\r\n"), None) == learned_link_pr.decide(body, None)
    assert learned_link_pr.decide(body.replace("\n", "\r\n"), None).text == FILED
