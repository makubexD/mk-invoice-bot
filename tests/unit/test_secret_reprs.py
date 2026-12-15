"""The webhook secrets and the sender-hash keys never show in a repr (input audit 7)."""

import dataclasses

import pytest

from invoicebot.api.telegram_webhook import TelegramWebhookDeps
from invoicebot.api.webhook import WebhookDeps
from invoicebot.channels.whatsapp.parse import _Senders


@pytest.mark.parametrize(
    ("cls", "names"),
    [
        (WebhookDeps, {"app_secret", "verify_token", "sender_hash_key"}),
        (TelegramWebhookDeps, {"webhook_secret", "sender_hash_key"}),
        (_Senders, {"sender_hash_key"}),
    ],
)
def test_secret_fields_are_left_out_of_repr(cls: type, names: set[str]) -> None:
    hidden = {f.name for f in dataclasses.fields(cls) if not f.repr}
    assert names <= hidden
