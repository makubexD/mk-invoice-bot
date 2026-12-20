"""Routes a claimed message to a catalog screen: a press by its id, typed text by the focus step.

The ``screens_<area>`` modules register their functions here with ``@screen`` and ``@step``;
``api.py`` imports each of them, so the tables are full before the first message.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import datetime
from functools import wraps
from typing import Any, Final

from psycopg import AsyncConnection

from invoicebot.channels.base import Button, InboundMessage
from invoicebot.kernel.access import Roles
from invoicebot.kernel.live_settings import LiveSection
from invoicebot.kernel.registry import Focus, ModuleContext
from invoicebot.kernel.texts import LiveTexts
from invoicebot.kernel.wiring import ModuleDeps
from invoicebot.modules.catalog import ids
from invoicebot.modules.catalog.normalize import Dictionary
from invoicebot.modules.catalog.rights import Action, CatalogDenied, require
from invoicebot.modules.catalog.settings import CatalogSettings

#: A screen gets the pressed id's rest as ``arg``; a focus step gets the typed text.
type ScreenFn = Callable[[CatalogContext, InboundMessage, str], Awaitable[None]]

SCREENS: dict[str, ScreenFn] = {}
STEPS: dict[str, ScreenFn] = {}
#: The right each registration asks for, by ``("screen" | "step", name)`` (R-C18).
NEEDS: dict[tuple[str, str], Action] = {}
#: For a registration with no right of its own: the home and the similar list.
# shortcut: they show every section, which is right only while every area that enters the module
# (``admin``, ``catalogo``) holds every view right; filter them before a narrower area gets in.
INSIDE: Final = None


def _checked(function: ScreenFn, needs: Action) -> ScreenFn:
    @wraps(function)
    async def checked(ctx: CatalogContext, msg: InboundMessage, arg: str) -> None:
        require(ctx.areas, needs)
        await function(ctx, msg, arg)

    return checked


def _register(
    table: dict[str, ScreenFn], kind: str, name: str, needs: Action | None
) -> Callable[[ScreenFn], ScreenFn]:
    def add(function: ScreenFn) -> ScreenFn:
        if name in table:
            raise ValueError(f"catalog {kind} {name!r} is registered twice")
        if needs is not None:
            function = _checked(function, needs)
            NEEDS[(kind, name)] = needs
        table[name] = function
        return function

    return add


def screen(name: str, needs: Action | None) -> Callable[[ScreenFn], ScreenFn]:
    """Register the function that answers a press of ``cat_<name>``.

    With ``needs``, the registered and the returned function check that right before anything else;
    ``INSIDE`` is for a screen with none.
    """
    return _register(SCREENS, "screen", name, needs)


def step(name: str, needs: Action | None) -> Callable[[ScreenFn], ScreenFn]:
    """Register the function that takes text typed while the focus is at step ``name``.

    With ``needs``, the registered and the returned function check that right before anything else;
    ``INSIDE`` is for a screen with none.
    """
    return _register(STEPS, "step", name, needs)


def focus_state(
    screen: str,
    *,
    page: int = 0,
    record: int | None = None,
    draft: dict[str, Any] | None = None,
    trail: list[Any] | None = None,
) -> dict[str, Any]:
    """Return the state the catalog keeps in a person's focus: where they are and what they typed."""
    state: dict[str, Any] = {"screen": screen, "page": page, "record": record, "draft": draft or {}}
    if trail is not None:
        state["trail"] = trail
    return state


@dataclass(frozen=True)
class CatalogHandler:
    """The catalog's entry point (R-C22), holding what its screens need beyond the kernel."""

    deps: ModuleDeps
    live: LiveSection[CatalogSettings]
    dictionary: Dictionary
    roles: Roles

    @property
    def settings(self) -> CatalogSettings:
        """The settings as /admin has them now (R-A26)."""
        return self.live.current

    async def __call__(self, ctx: ModuleContext, msg: InboundMessage) -> None:
        """Open the pressed screen, or give the typed text to the focus step; else open the home."""
        if msg.button_id is not None:
            name, arg = ids.parse(msg.button_id)
            function = SCREENS.get(name)
        else:
            arg = (msg.text or "").strip()
            # The Menú command, with or without its slash, opens the home whatever is being asked.
            asked = arg.startswith("/") or arg.lower() == ids.COMMAND
            function = None if asked or ctx.focus is None else STEPS.get(ctx.focus.step)
        if function is None:
            function, arg = SCREENS[ids.HOME], ""
        context = CatalogContext(ctx, self)
        try:
            # A refused screen leaves nothing it wrote.
            async with ctx.conn.transaction():
                await function(context, msg, arg)
        except CatalogDenied:
            # The right was taken away while its button or question was still around.
            await context.close_focus()
            await context.reply("CA-219")
            await context.open(ids.HOME, msg)


@dataclass(frozen=True)
class CatalogContext:
    """What a screen works with: the kernel's context for one message, and the catalog's own parts."""

    kernel: ModuleContext
    catalog: CatalogHandler

    @property
    def conn(self) -> AsyncConnection[Any]:
        """The message's transaction; a screen never commits it."""
        return self.kernel.conn

    @property
    def texts(self) -> LiveTexts:
        """The effective texts, the stored ones included (R-A3)."""
        return self.kernel.texts

    @property
    def person(self) -> str:
        """The profile id of who wrote."""
        return self.kernel.person

    @property
    def areas(self) -> frozenset[str]:
        """The areas the catalog's rights are checked against (R-C18)."""
        return self.kernel.areas

    @property
    def now(self) -> datetime:
        """The message's ``received_at``."""
        return self.kernel.now

    @property
    def timezone(self) -> str:
        """The owner's time zone."""
        return self.kernel.timezone

    @property
    def focus(self) -> Focus | None:
        """The person's focus, as the screen has left it so far."""
        return self.kernel.focus

    async def open(self, screen: str, msg: InboundMessage, arg: str = "") -> None:
        """Show another screen, whichever module holds it; the home if none is registered."""
        function = SCREENS.get(screen)
        if function is None:
            function, arg = SCREENS[ids.HOME], ""
        await function(self, msg, arg)

    async def take(self, step: str, msg: InboundMessage, text: str) -> None:
        """Give ``text`` to a focus step as if it had been typed there."""
        await STEPS[step](self, msg, text)

    async def reply(
        self, text_id: str, *, buttons: tuple[Button, ...] = (), record: str | None = None, **values: object
    ) -> None:
        """Queue a catalog text under its heading."""
        await self.kernel.reply(text_id, buttons=buttons, record=record, **values)

    async def set_focus(self, step: str, state: dict[str, Any]) -> None:
        """Open or move the person's focus."""
        await self.kernel.set_focus(step, state)

    async def close_focus(self) -> None:
        """End the person's focus."""
        await self.kernel.close_focus()

    async def audit(self, action: str, subject: str, detail: dict[str, Any]) -> None:
        """Write one audit row in the message's transaction."""
        await self.kernel.audit(action, subject, detail)


from invoicebot.modules.catalog import back as _back  # noqa: E402, F401  registers its screens
