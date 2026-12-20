"""A module's screen table: what each of its buttons and typed focus steps opens."""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Collection, Mapping
from datetime import date
from types import MappingProxyType
from typing import Any, Final
from zoneinfo import ZoneInfo

from invoicebot.channels.base import BUTTON_DESCRIPTION_MAX, Button, InboundMessage
from invoicebot.kernel.registry import K_FILE, ModuleContext

#: The screen every table opens when a message names no other.
HOME: Final = "home"

type Screen[S] = Callable[[ModuleContext, S, InboundMessage, str], Awaitable[None]]


def today(ctx: ModuleContext) -> date:
    """The message's date in the owner's time zone."""
    return ctx.now.astimezone(ZoneInfo(ctx.timezone)).date()


def page_turns(start: int, has_more: bool, more: Button, back: Button) -> tuple[Button, ...]:
    """The rows that turn a list's pages: ``more`` while rows are left, ``back`` after the first (R-K45).

    ``start`` is the page's offset or its number, 0 for the first one.
    """
    return ((more,) if has_more else ()) + ((back,) if start else ())


def with_trail(
    current: tuple[str, Mapping[str, Any]] | None,
    step: str,
    state: Mapping[str, Any],
) -> dict[str, Any]:
    """``state`` with ``trail`` holding the earlier questions of the same flow (R-K46)."""
    if current is None or current[1].get("ask") is None or current[1].get("ask") != state.get("ask"):
        return {**state, "trail": []}
    current_step, current_state = current
    trail = list(current_state.get("trail", []))
    question = (step, state.get("field"))
    if question == (current_step, current_state.get("field")):
        return {**state, "trail": trail}
    for index, entry in enumerate(trail):
        if (entry[0], entry[1].get("field")) == question:
            return {**state, "trail": trail[:index]}
    kept = {key: value for key, value in current_state.items() if key not in ("trail", K_FILE)}
    return {**state, "trail": [*trail, [current_step, kept]]}


def step_back(state: Mapping[str, Any]) -> tuple[str, dict[str, Any]] | None:
    """The last earlier question of ``state``'s trail, with the trail shortened by one (R-K46)."""
    trail = state.get("trail") or []
    if not trail:
        return None
    entry_step, entry_state = trail[-1]
    return entry_step, {**entry_state, "trail": trail[:-1]}


def rewind(
    current: tuple[str, Mapping[str, Any]],
    steps: Collection[str],
) -> tuple[str, dict[str, Any]] | None:
    """The question just before the first of ``steps`` in the trail and ``current`` (R-K46).

    ``None`` when the first question is already one of ``steps``; ``current`` when none is.
    """
    current_step, current_state = current
    entries: list[tuple[str, Mapping[str, Any]]] = [
        (entry[0], entry[1]) for entry in current_state.get("trail") or []
    ]
    entries.append((current_step, current_state))
    for index, (entry_step, _) in enumerate(entries):
        if entry_step in steps:
            if index == 0:
                return None
            before_step, before_state = entries[index - 1]
            return before_step, {**before_state, "trail": entries[: index - 1]}
    return current_step, dict(current_state)


class ScreenTable[S]:
    """The screens of the module whose button ids start with ``prefix``; ``S`` is what they need."""

    def __init__(self, prefix: str) -> None:
        self._prefix = prefix
        self._screens: dict[str, Screen[S]] = {}
        self._steps: dict[str, Screen[S]] = {}
        # Read-only views: a direct write would skip the duplicate check.
        #: Button screens by the word after the prefix.
        self.screens: Mapping[str, Screen[S]] = MappingProxyType(self._screens)
        #: Typed-answer screens by focus step.
        self.steps: Mapping[str, Screen[S]] = MappingProxyType(self._steps)

    def screen(self, name: str) -> Callable[[Screen[S]], Screen[S]]:
        """Register the screen the button ``<prefix><name>[_<arg>]`` opens."""
        return _registering(self._screens, name)

    def step(self, name: str) -> Callable[[Screen[S]], Screen[S]]:
        """Register the screen that takes what a person sends at the focus step ``name``."""
        return _registering(self._steps, name)

    def button(self, name: str, title: str, arg: object = "", description: str | None = None) -> Button:
        """A button of this module; ``arg`` reaches the screen as text, a long description is cut."""
        suffix = f"_{arg}" if arg != "" else ""
        return Button(
            id=f"{self._prefix}{name}{suffix}",
            title=title,
            description=description and description[:BUTTON_DESCRIPTION_MAX],
        )

    async def dispatch(
        self,
        ctx: ModuleContext,
        seams: S,
        msg: InboundMessage,
        command: str,
        *,
        files_are_answers: bool = False,
    ) -> None:
        """Open the pressed screen, or give what was sent to the focus step; else open the home.

        ``command`` is the module's Menú command. With ``files_are_answers``, a message that
        brings a file goes to the focus step even when its text looks like a command.
        """
        if msg.button_id is not None:
            name, _, arg = msg.button_id.removeprefix(self._prefix).partition("_")
            function = self.screens.get(name)
        else:
            arg = (msg.text or "").strip()
            # The Menú command, with or without its slash, opens the home whatever is being asked.
            asked = arg.startswith("/") or arg.lower() == command
            if files_are_answers and msg.attachments:
                asked = False
            function = None if asked or ctx.focus is None else self.steps.get(ctx.focus.step)
        if function is None:
            function, arg = self.screens[HOME], ""
        await function(ctx, seams, msg, arg)


def _registering[S](table: dict[str, Screen[S]], name: str) -> Callable[[Screen[S]], Screen[S]]:
    def register(function: Screen[S]) -> Screen[S]:
        if name in table:
            raise ValueError(f"two screens named {name!r}")  # the second would silently take the buttons
        table[name] = function
        return function

    return register
