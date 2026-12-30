"""The admin's BR-S06 answer by probe verdict: a person-only page is not a failure (D270)."""

from __future__ import annotations

import pytest

from invoicebot.fetchers.browser.probe_protocol import ProbeOutcome, ProbeReport
from invoicebot.net.guard import GuardReason
from invoicebot.pipeline.portal_probe import (
    RULE_PROBE_FAILED,
    RULE_PROBE_PERSON_ONLY,
    _answer,
)

_NAME = "CORPORACION VEGA SAC"


def _text(report: ProbeReport, name: str | None = _NAME) -> tuple[str, str]:
    return _answer(20000000019, 121, report, filed=False, posted=False, razon_social=name)


def test_no_https_is_told_as_the_person_only_verdict_without_a_warning() -> None:
    report = ProbeReport(outcome=ProbeOutcome.GUARD_BLOCKED, guard_reason=GuardReason.HTTP_NOT_ALLOWED)
    rule, text = _text(report)
    assert rule == RULE_PROBE_PERSON_ONLY
    assert "solo lo puede usar una persona" in text
    assert _NAME in text
    assert text.endswith(
        "Con [Aprobar], al próximo comprobante de este comercio le pediré el PDF directamente."
    )
    assert "⚠️" not in text
    assert "No pude" not in text


def test_a_recaptcha_is_told_as_the_person_only_verdict() -> None:
    report = ProbeReport(outcome=ProbeOutcome.CAPTCHA, captcha="recaptcha")
    rule, text = _text(report)
    assert rule == RULE_PROBE_PERSON_ONLY
    assert "👤" in text


def test_the_ruc_names_the_store_when_the_name_is_unknown() -> None:
    report = ProbeReport(outcome=ProbeOutcome.GUARD_BLOCKED, guard_reason=GuardReason.HTTP_NOT_ALLOWED)
    assert "RUC 20000000019" in _text(report, None)[1]


@pytest.mark.parametrize(
    "report",
    [
        ProbeReport(outcome=ProbeOutcome.GUARD_BLOCKED, guard_reason=GuardReason.PRIVATE_ADDRESS),
        ProbeReport(outcome=ProbeOutcome.NOT_FOUND),
    ],
)
def test_a_real_failure_keeps_the_warning(report: ProbeReport) -> None:
    rule, text = _text(report)
    assert rule == RULE_PROBE_FAILED
    assert text.startswith("⚠️ No pude revisar el portal")


def test_an_approved_link_drops_the_wait_for_the_tap() -> None:
    report = ProbeReport(outcome=ProbeOutcome.GUARD_BLOCKED, guard_reason=GuardReason.HTTP_NOT_ALLOWED)
    _, text = _answer(20000000019, 121, report, filed=False, posted=False, razon_social=_NAME, approved=True)
    assert "Aprobar" not in text
    assert text.endswith("le pediré el PDF directamente.")
