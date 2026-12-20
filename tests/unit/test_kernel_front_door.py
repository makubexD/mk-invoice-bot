"""Tests for the claim decision of the ERP front door."""

from dataclasses import replace
from datetime import UTC, datetime, timedelta

import pytest

from invoicebot.channels.base import Attachment, InboundMessage
from invoicebot.kernel.front_door import (
    Claim,
    Decision,
    Pass,
    PassAndCloseFocus,
    ShowSummary,
    _open_archive,
    decide,
)
from invoicebot.kernel.registry import FileSteps, Focus, MenuEntry, Module, ModuleContext, Registry
from invoicebot.kernel.summary import BACK_PRESS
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


def test_back_press_asks_for_the_summary() -> None:
    """R-K46: the pending list's "Volver" press asks the kernel to send the summary again."""
    assert _decide(_msg(button=BACK_PRESS)) == ShowSummary()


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


GASTOS = Module(
    name="gastos",
    area="admin",
    title="Gastos",
    commands=(MenuEntry("gastos", "Gastos"),),
    button_prefix="ga_",
    handle=_handle,
    catalog=Catalog(prefix="GA-", entries={}),
    files=FileSteps(frozenset({"foto"}), lambda _focus: None, "foto"),
)
FILES_REGISTRY = Registry.build([GASTOS], BOT_COMMANDS)


def _file_focus(step: str, age_minutes: int = 5) -> Focus:
    return Focus("gastos", step, {}, NOW - timedelta(minutes=age_minutes))


def _decide_files(msg: InboundMessage, focus: Focus | None = None) -> Decision:
    return decide(msg, FILES_REGISTRY, focus, TIMEOUT, BOT_COMMANDS)


def test_a_file_at_a_file_step_is_claimed_as_focus() -> None:
    """R-G26: a file at one of the module's file steps goes to the module."""
    assert _decide_files(_msg(photo=True), _file_focus("foto")) == Claim(GASTOS, "focus")


def test_a_file_at_another_step_is_a_file_question() -> None:
    """R-G26: a file at any other step is claimed so the module can ask what to do with it."""
    assert _decide_files(_msg(photo=True), _file_focus("monto")) == Claim(GASTOS, "file_question")


def test_a_file_with_an_expired_focus_passes() -> None:
    """R-G26: an expired focus does not claim a file."""
    assert _decide_files(_msg(photo=True), _file_focus("foto", age_minutes=121)) == Pass()


def test_a_file_captioned_with_a_module_command_and_no_focus_passes() -> None:
    """R-G26: with no focus a caption command is still capture's."""
    assert _decide_files(_msg("/gastos", photo=True)) == Pass()


def _decide_typed(text: str, step: str, age_minutes: int = 5) -> Decision:
    """Decide ``text`` with admin at ``step``, where only ``typing`` takes free text."""
    admin = replace(ADMIN, text_steps=frozenset({"typing"}))
    ventas = replace(
        ADMIN,
        name="ventas",
        area="ventas",
        commands=(MenuEntry("ventas", "Ventas"),),
        button_prefix="ve_",
        catalog=Catalog("VE-", {}),
    )
    registry = Registry.build([admin, ventas], BOT_COMMANDS)
    focus = Focus("admin", step, {}, NOW - timedelta(minutes=age_minutes))
    return decide(_msg(text), registry, focus, TIMEOUT, BOT_COMMANDS)


def _claimed(decision: Decision) -> tuple[str, str]:
    assert isinstance(decision, Claim)
    return decision.module.name, decision.reason


@pytest.mark.parametrize("text", ["ventas", "pendientes de pago", "ayuda"])
def test_decide_free_text_step_keeps_a_word_that_is_a_command(text: str) -> None:
    """R-A23: without a leading ``/`` the text is the answer."""
    assert _claimed(_decide_typed(text, "typing")) == ("admin", "focus")


def test_decide_free_text_step_still_obeys_a_slash_command() -> None:
    """R-A23: with ``/`` it is the command as today."""
    assert _claimed(_decide_typed("/ventas", "typing")) == ("ventas", "command")
    assert _decide_typed("/ayuda", "typing") == PassAndCloseFocus()


def test_decide_other_step_or_old_focus_reads_the_word_as_a_command() -> None:
    """R-A23: only a live free-text step keeps the word."""
    assert _claimed(_decide_typed("ventas", "menu")) == ("ventas", "command")
    assert _claimed(_decide_typed("ventas", "typing", age_minutes=600)) == ("ventas", "command")


ARCHIVE = Attachment(kind="zip", media_ref="mz", mime="application/zip", size=10, name="estados.zip")
BANK = replace(
    GASTOS,
    name="bank",
    commands=(MenuEntry("bank", "Banco"),),
    button_prefix="ba_",
    catalog=Catalog(prefix="BA-", entries={}),
    files=FileSteps(frozenset({"foto"}), lambda _focus: None, "foto", zips=True),
)
ZIP_REGISTRY = Registry.build([BANK, replace(GASTOS, name="gastos")], BOT_COMMANDS)


def _zip_msg() -> InboundMessage:
    return InboundMessage(
        channel="telegram",
        external_id="2",
        profile_id="p1",
        sender_role="owner",
        refused_file=True,
        archive=ARCHIVE,
        received_at=NOW,
    )


def test_zip_at_a_zips_file_step_becomes_the_attachment() -> None:
    """R-G55: a kept zip at a file step of a module that takes zips is claimed with the zip attachment."""
    msg = _zip_msg()
    focus = Focus("bank", "foto", {}, NOW - timedelta(minutes=5))

    opened = _open_archive(msg, ZIP_REGISTRY, focus, TIMEOUT)

    assert opened.attachments == [ARCHIVE]
    assert opened.refused_file is False
    assert decide(opened, ZIP_REGISTRY, focus, TIMEOUT, BOT_COMMANDS) == Claim(BANK, "focus")


def test_zip_at_a_module_without_zips_stays_refused() -> None:
    """R-G55: a module that does not take zips leaves the message unchanged."""
    msg = _zip_msg()
    focus = Focus("gastos", "foto", {}, NOW - timedelta(minutes=5))

    assert _open_archive(msg, ZIP_REGISTRY, focus, TIMEOUT) is msg


@pytest.mark.parametrize("focus", [None, Focus("bank", "foto", {}, NOW - timedelta(minutes=121))])
def test_zip_without_a_live_focus_stays_refused(focus: Focus | None) -> None:
    """R-G55: with no live focus the zip is not opened for a module."""
    msg = _zip_msg()

    assert _open_archive(msg, ZIP_REGISTRY, focus, TIMEOUT) is msg


def test_zip_at_another_step_stays_refused() -> None:
    """R-G55: a zip at a step that is not a file step of the module stays refused."""
    msg = _zip_msg()
    focus = Focus("bank", "monto", {}, NOW - timedelta(minutes=5))

    assert _open_archive(msg, ZIP_REGISTRY, focus, TIMEOUT) is msg
