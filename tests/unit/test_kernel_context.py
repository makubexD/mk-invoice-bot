"""KernelContext services: notify, recipient channel, address checks, person_added (R-K10, R-K15, R-K19)."""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest

from invoicebot.channels.base import Button
from invoicebot.config.loader import load_config
from invoicebot.config.models import Config, Profile
from invoicebot.kernel import context as context_module
from invoicebot.kernel.context import (
    KernelContext,
    KernelServices,
    address_taken_for,
    fit,
    fit_buttons,
    heading,
    recipient_channel_for,
)
from invoicebot.kernel.menu import MenuSlot
from invoicebot.kernel.people import DbSenders
from invoicebot.kernel.registry import Focus, MenuEntry, Module
from invoicebot.kernel.store import DbPerson
from invoicebot.kernel.texts import Catalog

_EXAMPLE = Path(__file__).resolve().parents[2] / "config" / "example.yaml"
_HEADING = "Admin"
_TEXTS = {"AD-001": "Hola {name}"}
# Local stand-ins for the admin texts; the real AD-004 also takes {covers}.
_RECORD_TEXTS = {"AD-001": "¿Qué quieres ver?", "AD-004": "{name} tiene: {areas}."}


def _profile(**kwargs: Any) -> Profile:
    return Profile(name="x", legal_name="X SAC", flows=[], **kwargs)


def _config() -> Config:
    profiles = {
        "ana": _profile(whatsapp="+51900000001", telegram_user_id=111, preferred_channel="whatsapp"),
        "beto": _profile(telegram_user_id=222),
        "carla": _profile(whatsapp="+51900000003"),
    }
    return load_config(_EXAMPLE).model_copy(update={"profiles": profiles})


async def _handle(ctx: Any, msg: Any) -> None:
    return None


def _module() -> Module:
    return Module(
        name="admin",
        area="admin",
        title="Admin",
        commands=(MenuEntry("admin", "d"),),
        button_prefix="ad_",
        handle=_handle,
        catalog=Catalog(prefix="AD-", entries={}),
    )


class _Recorder:
    def __init__(self) -> None:
        self.calls: list[tuple[str, str, str, str]] = []

    async def __call__(self, conn: object, to: Any, text: str, *, rule_id: str, **_: object) -> None:
        self.calls.append((to.channel, to.profile_id, text, rule_id))


@pytest.fixture
def recorder(monkeypatch: pytest.MonkeyPatch) -> _Recorder:
    rec = _Recorder()
    monkeypatch.setattr(context_module, "queue_message", rec)
    return rec


def _ctx(cfg: Config, senders: DbSenders | None = None, texts: dict[str, str] = _TEXTS) -> KernelContext:
    senders = senders or DbSenders()
    services = KernelServices(
        db_senders=senders,
        recipient_channel=recipient_channel_for(cfg, senders),
        address_taken=address_taken_for(cfg, senders),
        timezone=cfg.owner.timezone,
        menu_slot=MenuSlot(),
        code_key="test-sender-hash-key",
    )
    return KernelContext(
        conn=None,  # type: ignore[arg-type]  # queue_message is faked; no database in unit tests
        person="beto",
        role="owner",
        areas=frozenset({"admin"}),
        now=datetime(2026, 1, 1, tzinfo=UTC),
        focus=None,
        module=_module(),
        channel="telegram",
        texts=texts,
        services=services,
    )


async def test_notify_uses_preferred_channel_and_heading(recorder: _Recorder) -> None:
    """R-K10: a notify to a profile that prefers WhatsApp goes out there, under the area heading."""
    await _ctx(_config()).notify("ana", "AD-001", name="Ana")
    assert recorder.calls == [("whatsapp", "ana", f"{_HEADING}\nHola Ana", "AD-001")]


async def test_notify_profile_with_only_telegram_goes_to_telegram(recorder: _Recorder) -> None:
    """R-K10: with no preferred channel, the profile's only address decides."""
    await _ctx(_config()).notify("beto", "AD-001", name="B")
    assert recorder.calls[0][0] == "telegram"


async def test_notify_database_person_with_only_whatsapp(recorder: _Recorder) -> None:
    """R-K19: a database person's only channel is the one they have."""
    senders = DbSenders()
    senders.add(DbPerson("p-1", "Pia", None, "+51911111111"))
    await _ctx(_config(), senders).notify("p-1", "AD-001", name="Pia")
    assert recorder.calls[0][:2] == ("whatsapp", "p-1")


@pytest.mark.parametrize(
    ("text_id", "record", "values", "expected"),
    [
        ("AD-001", None, {}, "Admin\n¿Qué quieres ver?"),
        ("AD-001", "Catálogo", {}, "Admin · Catálogo\n¿Qué quieres ver?"),
        ("AD-004", "X", {"name": "Ana", "areas": "Ventas"}, "Admin · X\nAna tiene: Ventas."),
    ],
)
async def test_reply_heading_names_the_record_when_given(
    recorder: _Recorder, text_id: str, record: str | None, values: dict[str, str], expected: str
) -> None:
    """R-K10: reply writes the area, adds a shown record to it, and keeps ``record`` out of the text."""
    await _ctx(_config(), texts=_RECORD_TEXTS).reply(text_id, record=record, **values)
    assert recorder.calls == [("telegram", "beto", expected, text_id)]


async def test_notify_with_record_names_it_in_the_heading(recorder: _Recorder) -> None:
    """R-K10: notify takes the same record keyword as reply."""
    ctx = _ctx(_config(), texts=_RECORD_TEXTS)
    await ctx.notify("ana", "AD-001", record="Bebidas Ejemplo")
    assert recorder.calls[0][2].startswith("Admin · Bebidas Ejemplo\n")


@pytest.mark.parametrize(
    ("area", "record", "expected"),
    [("ventas", None, "Ventas"), ("ventas", "", "Ventas"), ("admin", "Catálogo", "Admin · Catálogo")],
)
def test_heading_joins_area_title_and_record(area: str, record: str | None, expected: str) -> None:
    """R-K10: the heading is the area title, followed by the record when there is one."""
    assert heading(area, record) == expected


def test_person_added_is_resolvable_at_once() -> None:
    """R-K19: a person added during the message is known to the sender check immediately."""
    senders = DbSenders()
    person = DbPerson("p-2", "Quique", 333, None)
    ctx = _ctx(_config(), senders)
    ctx.person_added(person)
    assert senders.resolve("telegram", "333") == "p-2"
    assert ctx.added_people == [person]


def test_address_taken_true_for_a_config_number_false_for_a_free_one() -> None:
    """R-K19: an address already in config is taken; an unused one is free."""
    ctx = _ctx(_config())
    assert ctx.address_taken("whatsapp", "+51900000001")
    assert not ctx.address_taken("whatsapp", "+51999999999")


def test_address_taken_sees_database_people_and_telegram_ids() -> None:
    """R-K19: Telegram ids compare as text, and database people count."""
    senders = DbSenders()
    senders.add(DbPerson("p-3", "Rosa", 444, None))
    ctx = _ctx(_config(), senders)
    assert ctx.address_taken("telegram", "222")
    assert ctx.address_taken("telegram", "444")
    assert not ctx.address_taken("telegram", "555")


def test_refresh_menu_collects_ids_and_timezone_delegates() -> None:
    """R-K15: ids to refresh are remembered for after the commit; timezone comes from the services."""
    ctx = _ctx(_config())
    ctx.refresh_menu("ana")
    ctx.refresh_menu("beto")
    assert ctx.refresh_ids == ["ana", "beto"]
    assert ctx.timezone == _config().owner.timezone


def test_recipient_channel_falls_back_to_telegram() -> None:
    """R-K19: a profile with two addresses and no preference, or an unknown id, gets Telegram."""
    cfg = _config()
    both = _profile(whatsapp="+51900000009", telegram_user_id=9)
    cfg = cfg.model_copy(update={"profiles": {**cfg.profiles, "dora": both}})
    channel = recipient_channel_for(cfg, DbSenders())
    assert channel("dora") == "telegram"
    assert channel("nadie") == "telegram"
    assert channel("carla") == "whatsapp"


_BUTTONS = (Button(id="x_1", title="Ver"),)


@pytest.mark.parametrize(
    ("length", "buttons", "sent"),
    [(1024, _BUTTONS, 1024), (1025, _BUTTONS, 1024), (4096, (), 4096), (4097, (), 4096)],
)
def test_fit_cuts_only_what_cannot_be_sent(length: int, buttons: tuple[Button, ...], sent: int) -> None:
    """R-A8: a body over what the channels carry is cut and ends in "…"."""
    body = "a" * length

    fitted = fit(body, buttons)

    assert len(fitted) == sent
    assert fitted == body if length == sent else fitted.endswith("…")


def test_fit_counts_an_emoji_as_two_and_never_halves_it() -> None:
    """R-A8: Telegram counts UTF-16 units, so 600 emoji are over what a message with buttons carries."""
    fitted = fit("📄" * 600, _BUTTONS)

    assert fitted == "📄" * 511 + "…"


@pytest.mark.parametrize(
    ("titles", "sent"),
    [
        (("Volver", "Salir"), ("Volver", "Salir")),
        (("Volver", "Volver", "volver"), ("Volver", "Volver 2", "volver 3")),
        (("a" * 20, "a" * 20), ("a" * 20, "a" * 17 + "… 2")),
        (("b" * 25,), ("b" * 19 + "…",)),
    ],
)
def test_fit_buttons_never_leaves_two_equal_or_long_titles(
    titles: tuple[str, ...], sent: tuple[str, ...]
) -> None:
    """R-A24: WhatsApp refuses two equal buttons and a title over 20."""
    buttons = tuple(Button(id=str(n), title=title, description="d") for n, title in enumerate(titles))

    fitted = fit_buttons(buttons)

    assert tuple(button.title for button in fitted) == sent
    assert [(b.id, b.description) for b in fitted] == [(b.id, b.description) for b in buttons]


async def test_a_module_cannot_close_another_modules_focus(monkeypatch: pytest.MonkeyPatch) -> None:
    """R-K8: a button of one module never ends the conversation another module has open."""
    closed: list[str] = []

    async def fake_close(conn: object, person: str) -> None:
        closed.append(person)

    monkeypatch.setattr(context_module.store, "close_focus", fake_close)
    ctx = _ctx(_config())
    ctx.focus = Focus(module="expenses", step="amount", state={}, last_activity_at=ctx.now)

    await ctx.close_focus()

    assert closed == []
    assert ctx.focus is not None
    ctx.focus = Focus(module="admin", step="x", state={}, last_activity_at=ctx.now)
    await ctx.close_focus()
    assert closed == ["beto"]
    assert ctx.focus is None
