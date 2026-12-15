"""Tests for the routing engine (R-3.1, BR-R01..BR-R08)."""

from __future__ import annotations

from pathlib import Path
from typing import Literal

import pytest

from invoicebot.config.loader import load_config
from invoicebot.config.models import Flow, Routing, RoutingRule
from invoicebot.extract.fields import Field, Reading
from invoicebot.extract.ocr import OcrText, OcrWord
from invoicebot.extract.ocr_parse import parse_ocr
from invoicebot.extract.parsing_rules import ParsingRules, load_rules
from invoicebot.routing.router import CompiledRule, RouteResult, compile_rules, route
from invoicebot.rules import MESSAGES

# Both values come from tests/synthetic_rucs.txt; no real RUC appears in this file.
OWNER_RUC = "20000000001"
WORK_RUC = "51900000000"
DNI = "12345678"

FLOW_A = "flow_a"
FLOW_B = "flow_b"
FLOW_C = "flow_c"

ROOT = Path(__file__).resolve().parents[2]
EXAMPLE = ROOT / "config" / "example.yaml"
RULES_PATH = ROOT / "config" / "parsing_rules.yaml"
OWNER_DNI = "40000000"
OTHER_DNI = "40000001"
OCR_CONFIDENCE = 0.95


@pytest.fixture(autouse=True)
def _synthetic_rule_message(monkeypatch: pytest.MonkeyPatch) -> None:
    """Give the synthetic BR-R10 rule a catalog message, as a real configured rule needs."""
    monkeypatch.setitem(MESSAGES, "BR-R10", "➡️ {flow.label}")


def _flow(accepted_tipos: list[str]) -> Flow:
    return Flow(
        label="Etiqueta",
        accepted_tipos=accepted_tipos,
        fetchers=[],
        required_docs=[],
        deliver_without_docs=False,
        sinks=[],
    )


def _flows() -> dict[str, Flow]:
    """Return three flows, so a third one can be added from config alone (D53)."""
    return {
        FLOW_A: _flow(["01", "03"]),
        FLOW_B: _flow(["01"]),
        FLOW_C: _flow(["01", "03"]),
    }


def _routing() -> Routing:
    """Return a routing config: owner -> A, work -> B, and a fake issuer rule -> C."""
    return Routing(
        confirm_mode="auto",
        unmatched="ask",
        rules=[
            RoutingRule(id="BR-R01", when={"num_doc_adq": [OWNER_RUC]}, flow=FLOW_A),
            RoutingRule(id="BR-R02", when={"num_doc_adq": [WORK_RUC]}, flow=FLOW_B),
            RoutingRule(id="BR-R10", when={"ruc_emisor": [OWNER_RUC]}, flow=FLOW_C),
        ],
    )


def _reading(
    *,
    num_doc_adq: str | None = None,
    ruc_emisor: str = WORK_RUC,
    tipo: str = "01",
    tipo_doc_adq: str | None = None,
) -> Reading:
    """Build a reading; ``num_doc_adq`` is left out when the buyer is missing."""
    fields = {
        "tipo": Field(value=tipo, source="qr", confidence=1.0),
        "ruc_emisor": Field(value=ruc_emisor, source="qr", confidence=1.0),
    }
    if num_doc_adq is not None:
        fields["num_doc_adq"] = Field(value=num_doc_adq, source="qr", confidence=1.0)
    if tipo_doc_adq is not None:
        fields["tipo_doc_adq"] = Field(value=tipo_doc_adq, source="qr", confidence=1.0)
    return Reading(fields=fields, document_url=None)


def _route(
    reading: Reading,
    *,
    profile_flows: list[str],
    routing: Routing | None = None,
    unmatched: Literal["ask", "reject"] = "ask",
    profile_id: str = "owner",
) -> RouteResult:
    return route(
        reading,
        profile_id,
        profile_flows,
        compile_rules(routing or _routing()),
        _flows(),
        unmatched,
    )


def test_compile_rules_interns_when_values_as_frozensets() -> None:
    """R-3.1: compiling keeps rule order and turns every when value into a frozenset."""
    rules = compile_rules(_routing())

    assert rules == (
        CompiledRule(id="BR-R01", flow=FLOW_A, when={"num_doc_adq": frozenset({OWNER_RUC})}),
        CompiledRule(id="BR-R02", flow=FLOW_B, when={"num_doc_adq": frozenset({WORK_RUC})}),
        CompiledRule(id="BR-R10", flow=FLOW_C, when={"ruc_emisor": frozenset({OWNER_RUC})}),
    )
    assert isinstance(rules[0].when["num_doc_adq"], frozenset)


@pytest.mark.parametrize("rule_id", ["BR-E02", "BR-R07", "BR-ZZZ"])
def test_compile_rules_rejects_a_rule_the_router_cannot_use(rule_id: str) -> None:
    """R-3.1: a rule with another rule's message, a router id or an unknown id fails startup."""
    routing = Routing(
        confirm_mode="auto",
        unmatched="ask",
        rules=[RoutingRule(id=rule_id, when={"num_doc_adq": [OWNER_RUC]}, flow=FLOW_A)],
    )

    with pytest.raises(ValueError, match=rf"routing rule 0 \({rule_id}\)"):
        compile_rules(routing)


def test_compile_rules_accepts_the_example_config_rules() -> None:
    """R-3.1: the routing rules shipped in config/example.yaml compile at startup."""
    rules = compile_rules(load_config(EXAMPLE).routing)

    assert [rule.id for rule in rules] == ["BR-R01", "BR-R02", "BR-R10"]


@pytest.mark.parametrize(
    ("buyer", "expected_flow", "expected_rule"),
    [
        (OWNER_RUC, FLOW_A, "BR-R01"),
        (WORK_RUC, FLOW_B, "BR-R02"),
    ],
)
def test_route_buyer_rule_picks_its_flow(buyer: str, expected_flow: str, expected_rule: str) -> None:
    """BR-R01, BR-R02: the buyer RUC rule routes the invoice to the configured flow."""
    result = _route(_reading(num_doc_adq=buyer), profile_flows=[FLOW_A, FLOW_B])

    assert result == RouteResult(flow=expected_flow, rule=expected_rule)


def test_route_issuer_rule_picks_the_fake_third_flow() -> None:
    """R-3.1, D53: a rule on ruc_emisor routes to a third flow with no engine change."""
    reading = _reading(num_doc_adq=DNI, ruc_emisor=OWNER_RUC)

    result = _route(reading, profile_flows=[FLOW_A, FLOW_B, FLOW_C])

    assert result == RouteResult(flow=FLOW_C, rule="BR-R10")


def test_route_first_matching_rule_wins() -> None:
    """R-3.1: when two rules match, the earlier configured rule decides."""
    reading = _reading(num_doc_adq=OWNER_RUC, ruc_emisor=OWNER_RUC)

    result = _route(reading, profile_flows=[FLOW_A, FLOW_B, FLOW_C])

    assert result == RouteResult(flow=FLOW_A, rule="BR-R01")


@pytest.mark.parametrize(
    ("sender", "expected"),
    [
        ("helper", RouteResult(flow=FLOW_C, rule="BR-R10")),
        ("owner", RouteResult(flow=FLOW_A, rule="BR-R01")),
    ],
    ids=["first-rule-wins", "another-profile"],
)
def test_route_a_profile_rule_matches_only_its_sender(sender: str, expected: RouteResult) -> None:
    """R-3.1: a ``profile`` key holds for that sender alone, and the first matching rule wins."""
    routing = Routing(
        confirm_mode="auto",
        unmatched="ask",
        rules=[
            RoutingRule(id="BR-R10", when={"profile": ["helper"]}, flow=FLOW_C),
            RoutingRule(id="BR-R01", when={"num_doc_adq": [OWNER_RUC]}, flow=FLOW_A),
        ],
    )

    result = _route(
        _reading(num_doc_adq=OWNER_RUC), profile_flows=[FLOW_A, FLOW_C], routing=routing, profile_id=sender
    )

    assert result == expected


def test_route_when_key_absent_from_reading_does_not_match() -> None:
    """R-3.1: a when key the reading does not carry cannot match, even when other keys do."""
    routing = Routing(
        confirm_mode="auto",
        unmatched="ask",
        rules=[
            RoutingRule(
                id="BR-R01",
                when={"num_doc_adq": [OWNER_RUC], "tipo_doc_adq": ["6"]},
                flow=FLOW_A,
            )
        ],
    )

    result = _route(_reading(num_doc_adq=OWNER_RUC), profile_flows=[FLOW_A], routing=routing)

    assert result == RouteResult(flow=None, rule="BR-R03")


@pytest.mark.parametrize(
    ("buyer", "unmatched", "expected_rule"),
    [
        (DNI, "ask", "BR-R03"),
        (DNI, "reject", "BR-R07"),
        (None, "ask", "BR-R03"),
        (None, "reject", "BR-R07"),
    ],
)
def test_route_unmatched_buyer_returns_the_configured_rule(
    buyer: str | None, unmatched: Literal["ask", "reject"], expected_rule: str
) -> None:
    """BR-R03, BR-R07: a DNI or missing buyer follows routing.unmatched."""
    reading = _reading(num_doc_adq=buyer, ruc_emisor=WORK_RUC)

    result = _route(reading, profile_flows=[FLOW_A, FLOW_B], unmatched=unmatched)

    assert result == RouteResult(flow=None, rule=expected_rule)


def test_route_flow_outside_profile_is_rejected() -> None:
    """BR-R05: a flow the sender's profile does not allow is refused, and named for the message."""
    result = _route(_reading(num_doc_adq=WORK_RUC), profile_flows=[FLOW_A])

    assert result == RouteResult(flow=FLOW_B, rule="BR-R05")


def _route_from_example(reading: Reading) -> RouteResult:
    """Route ``reading`` with the shipped example config, as startup would."""
    cfg = load_config(EXAMPLE)
    return route(
        reading,
        "yo",
        cfg.profiles["yo"].flows,
        compile_rules(cfg.routing),
        cfg.flows,
        cfg.routing.unmatched,
    )


def test_route_example_config_owner_dni_boleta_uses_br_r10() -> None:
    """BR-R10: a boleta with the owner's DNI and tipo_doc_adq 1 routes to personal_dni."""
    reading = _reading(num_doc_adq="40000000", tipo="03", tipo_doc_adq="1")

    result = _route_from_example(reading)

    assert result == RouteResult(flow="personal_dni", rule="BR-R10")


def test_route_example_config_another_dni_is_unmatched() -> None:
    """BR-R10: another buyer's DNI matches no rule, so the invoice is unmatched (BR-R03)."""
    reading = _reading(num_doc_adq="40000001", tipo="03", tipo_doc_adq="1")

    result = _route_from_example(reading)

    assert result == RouteResult(flow=None, rule="BR-R03")


@pytest.fixture(scope="module")
def parsing_rules() -> ParsingRules:
    """Return the checked-in parsing rules."""
    return load_rules(RULES_PATH)


def _ocr_reading(rules: ParsingRules, *lines: str) -> Reading:
    """Return the reading ``parse_ocr`` takes from OCR ``lines``."""
    text = OcrText(
        lines=tuple(
            tuple(OcrWord(text=word, confidence=OCR_CONFIDENCE) for word in line.split()) for line in lines
        )
    )
    return parse_ocr(text, rules).reading


@pytest.mark.parametrize(
    ("dni", "expected"),
    [
        (OWNER_DNI, RouteResult(flow="personal_dni", rule="BR-R10")),
        (OTHER_DNI, RouteResult(flow=None, rule="BR-R03")),
    ],
)
def test_route_example_config_ocr_dni_boleta_routes_by_buyer_dni(
    parsing_rules: ParsingRules, dni: str, expected: RouteResult
) -> None:
    """D232: BR-R10 routes an OCR boleta by the DNI read after the keyword; another DNI is unmatched."""
    reading = _ocr_reading(parsing_rules, f"RUC: {OWNER_RUC}", "BOLETA ELECTRONICA", f"DNI: {dni}")

    assert _route_from_example(reading) == expected


def test_route_example_config_owner_ruc_still_uses_br_r01() -> None:
    """BR-R10: the owner RUC rule still wins for a purchase made with the company RUC."""
    reading = _reading(num_doc_adq="20XXXXXXXXX", tipo="03")

    result = _route_from_example(reading)

    assert result == RouteResult(flow="personal_google", rule="BR-R01")


def test_route_tipo_outside_accepted_tipos_is_rejected() -> None:
    """BR-R08: a boleta routed to a flow that accepts only facturas is rejected."""
    reading = _reading(num_doc_adq=WORK_RUC, tipo="03")

    result = _route(reading, profile_flows=[FLOW_B])

    assert result == RouteResult(flow=FLOW_B, rule="BR-R08")
