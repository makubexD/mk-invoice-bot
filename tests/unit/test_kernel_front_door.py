"""Tests for the claim decision of the ERP front door."""

from datetime import UTC, datetime, timedelta

import pytest

from invoicebot.channels.base import Attachment, InboundMessage
from invoicebot.kernel.front_door import Claim, Decision, Pass, PassAndCloseFocus, decide
from invoicebot.kernel.registry import Focus, MenuEntry, Module, ModuleContext, Registry
from invoicebot.kernel.texts import Catalog

NOW = datetime(2026, 1, 1, 12, 0, tzinfo=UTC)
TIMEOUT = timedelta(minutes=120)
BOT_COMMANDS = frozenset({"pendientes", "ayuda"})


async def _handle(ctx: ModuleContext, msg: InboundMessage) -> None:
    return None


ADMIN = Module(
    name="admin",
    area="admin",
    title="Admin",
    commands=(MenuEntry("admin", "Admin"),),
    button_prefix="ad_",
    handle=_handle,
    catalog=Catalog(prefix="AD-", entries={}),
)
REGISTRY = Registry.build([ADMIN], BOT_COMMANDS)


def _msg(text: str = "", *, button: str | None = None, photo: bool = False) -> InboundMessage:
    attachments = [Attachment(kind="photo", media_ref="m1", mime="image/jpeg", size=10)] if photo else []
    return InboundMessage(
        channel="telegram",
        external_id="1",
        profile_id="p1",
        sender_role="owner",
        text=text,
        attachments=attachments,
        button_id=button,
        received_at=NOW,
    )


def _focus(age_minutes: int) -> Focus:
    return Focus(module="admin", step="s", state={}, last_activity_at=NOW - timedelta(minutes=age_minutes))


def _decide(msg: InboundMessage, focus: Focus | None = None) -> Decision:
    return decide(msg, REGISTRY, focus, TIMEOUT, BOT_COMMANDS)


@pytest.mark.parametrize("text", ["/admin", "/Admin@MyBot", "admin ahora"])
def test_module_command_is_claimed(text: str) -> None:
    """R-K6: the first word naming a module command claims the message."""
    assert _decide(_msg(text)) == Claim(ADMIN, "command")


def test_module_button_is_claimed() -> None:
    """R-K6: a button whose id starts with a module prefix is claimed."""
    assert _decide(_msg(button="ad_people")) == Claim(ADMIN, "button")


def test_other_button_passes_even_with_focus() -> None:
    """R-K6: a focus never claims a button press; a foreign button passes."""
    assert _decide(_msg(button="12:confirm"), _focus(1)) == Pass()


def test_photo_without_focus_passes() -> None:
    """R-K8: with no focus a photo goes to capture."""
    assert _decide(_msg(photo=True)) == Pass()


def test_text_with_fresh_focus_is_claimed() -> None:
    """R-K8: free text within the timeout continues the focus."""
    assert _decide(_msg("hola"), _focus(10)) == Claim(ADMIN, "focus")


def test_text_with_stale_focus_passes() -> None:
    """R-K8: a focus idle past the timeout no longer claims."""
    assert _decide(_msg("hola"), _focus(121)) == Pass()


def test_focus_at_exact_timeout_still_claims() -> None:
    """R-K8: the timeout is inclusive."""
    assert _decide(_msg("hola"), _focus(120)) == Claim(ADMIN, "focus")


def test_photo_with_focus_closes_it() -> None:
    """R-K8: an attachment while a focus is open passes and closes the focus."""
    assert _decide(_msg(photo=True), _focus(10)) == PassAndCloseFocus()


@pytest.mark.parametrize(
    ("focus", "expected"),
    [(_focus(5), PassAndCloseFocus()), (None, Pass())],
)
def test_photo_captioned_with_a_command_goes_to_capture(focus: Focus | None, expected: Decision) -> None:
    """R-K6, R-K8: a file is capture's even when its caption starts with a module command."""
    assert _decide(_msg("/admin", photo=True), focus) == expected


@pytest.mark.parametrize(
    ("focus", "expected"),
    [(_focus(5), PassAndCloseFocus()), (None, Pass())],
)
def test_bot_command(focus: Focus | None, expected: Decision) -> None:
    """R-K8: a bot command passes, closing the focus only when one is open."""
    assert _decide(_msg("/Pendientes@MyBot"), focus) == expected


def test_unknown_command_passes() -> None:
    """R-K6: a slash word no module registers and no bot knows passes."""
    assert _decide(_msg("/ventas")) == Pass()


def test_focus_on_unregistered_module_closes_it() -> None:
    """R-K8 a focus left on a module that is no longer enabled is closed, not claimed."""
    focus = Focus(module="ventas", step="s", state={}, last_activity_at=NOW - timedelta(minutes=10))

    assert _decide(_msg("hola"), focus) == PassAndCloseFocus()
