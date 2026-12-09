"""WhatsApp transport template slots (R-1.10)."""

import pytest

from invoicebot.channels.base import OutboundMessage
from invoicebot.channels.whatsapp.transport import template_slot

NEW_ADMIN_ALERT_RULES = (
    "GAP_admin",
    "GAP_DIGEST_admin",
    "BR-O02",
    "BR-O03",
    "BR-O04",
    "BR-O06",
    "BR-O07",
    "BR-O08",
    "BR-O09",
    "BR-O10",
    "BR-D05",
)


def _message(rule_id: str) -> OutboundMessage:
    return OutboundMessage(
        channel="whatsapp",
        recipient="sender",
        profile_id="profile",
        rule_id=rule_id,
        text="texto",
    )


@pytest.mark.parametrize("rule_id", NEW_ADMIN_ALERT_RULES)
def test_new_admin_alert_rule_resolves_to_admin_alert(rule_id: str) -> None:
    """R-1.10: the gap and operations alerts use the approved admin_alert template."""
    assert template_slot(_message(rule_id)) == "admin_alert"


@pytest.mark.parametrize("rule_id", ["BR-D16", "BR-D17", "BR-D18"])
def test_flow_a_completion_resolves_to_completion(rule_id: str) -> None:
    """R-1.10: the Google completions (BR-D16, BR-D17, BR-D18) use the approved completion template."""
    assert template_slot(_message(rule_id)) == "completion"
