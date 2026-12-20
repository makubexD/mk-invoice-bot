"""What the purchases screens share: their table, their buttons and the seams they are handed."""

from __future__ import annotations

import asyncio
import re
import secrets
from collections.abc import Awaitable, Callable, Mapping, Sequence
from collections.abc import Set as AbstractSet
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal
from typing import Any

from psycopg import AsyncConnection

from invoicebot.channels.base import Attachment, Button, InboundMessage
from invoicebot.kernel import screens as kernel_screens
from invoicebot.kernel.access import Roles
from invoicebot.kernel.amounts import plain
from invoicebot.kernel.files import (
    FileReader,
    Media,
    MediaFile,
    MediaRefused,
    SlowSlots,
    agrees,
)
from invoicebot.kernel.live_settings import LiveSection
from invoicebot.kernel.mail import CompanyMail
from invoicebot.kernel.registry import ModuleContext
from invoicebot.kernel.screens import page_turns
from invoicebot.kernel.screens import today as today
from invoicebot.kernel.storage import Folders
from invoicebot.kernel.wiring import MailSenderSlot, SeamSlot
from invoicebot.modules.catalog import api as catalog_api
from invoicebot.modules.expenses import api as expenses_api
from invoicebot.modules.purchases import ids, records, rights
from invoicebot.modules.purchases.settings import PurchasesSettings
from invoicebot.sunat.port import SunatPort

#: No list is longer, its fixed rows included (R-Q19).
ROWS = 10
#: A button's number is never longer; a forged one would overflow the database.
_ARG_DIGITS = 9
#: A text lists this many lines, then CP-540, with names cut (§5).
_LINES_SHOWN = 9
_NAME_CHARS = 20
_DAY = re.compile(r"([0-9]{1,2})/([0-9]{1,2})")
#: 29/02 comes back within this many years.
_YEARS_AHEAD = 8
#: The states that take prices.
OPEN_STATES = ("draft", "sent")
#: An ordered request also takes prices: the supplier's later quotation (R-Q63).
PRICEABLE_STATES = (*OPEN_STATES, "accepted")
#: A request in one of these has nothing left to cancel.
CLOSED_STATES = ("cancelled", "rejected")
#: A question's token is below this, so a forged button number fits the database.
_TOKEN_MAX = 10**9

#: Asks sales, in the caller's transaction, whether the sale of this number is cancelled (E-D354).
type SaleCancelled = Callable[[AsyncConnection[Any], str], Awaitable[bool]]


@dataclass(frozen=True)
class Seams:
    """What the screens need beyond the kernel's context."""

    settings: LiveSection[PurchasesSettings]
    folders: Folders
    operations_folder_id: str
    matching: catalog_api.Matching
    roles: Roles
    media: Media
    slots: SlowSlots
    expenses: SeamSlot
    sunat: SunatPort
    reader: FileReader | None
    sale_cancelled: SaleCancelled
    mail: MailSenderSlot
    #: The company mailbox, for reading a thread.
    mailbox: CompanyMail
    #: Fetched invoices are filed one at a time. They wait here holding no connection, and take
    #: none of ``slots``, so a queue of them never makes another person's file wait.
    filing: asyncio.Lock = field(default_factory=asyncio.Lock)

    def expenses_env(self, ctx: ModuleContext) -> expenses_api.ExpensesEnv:
        """What ``expenses`` writes with; ask :func:`may_pay` first."""
        return expenses_api.env_from(self.expenses, ctx.timezone)


def may_pay(ctx: ModuleContext) -> bool:
    """Whether this person may write the expense a payment or an invoice goes into (R-Q64, R-Q77)."""
    # Which requests the person sees is checked where one is read; here only the areas count.
    return ctx.module_on("expenses") and rights.may_pay(None, ctx.areas, ctx.person)


async def expense_closed(ctx: ModuleContext, request: records.Request) -> bool:
    """Whether the request already has an expense this person may not add to; says so with CP-173."""
    if request.expense_id is None or await expenses_api.may_change(
        ctx.conn, ctx.areas, ctx.person, request.expense_id
    ):
        return False
    await ctx.close_focus()
    record = f"{request.number} · {await supplier_name(ctx, request.supplier_id)}"
    await ctx.reply("CP-173", record=record)
    return True


def keep_file(msg: InboundMessage) -> dict[str, Any]:
    """What a draft keeps of the message's file, to read it again with :func:`kept_message`."""
    return {"channel": msg.channel, "attachment": msg.attachments[0].model_dump(mode="json")}


def kept_message(msg: InboundMessage, state: dict[str, Any]) -> InboundMessage:
    """``msg`` carrying the file the draft kept."""
    attachment = Attachment.model_validate(state["attachment"])
    return msg.model_copy(update={"channel": state["channel"], "attachments": [attachment]})


async def sent_file(seams: Seams, msg: InboundMessage) -> MediaFile | None:
    """The file of the message, or None when none can be read or its bytes are not its announced type.

    Raises:
        MediaUnavailable: it cannot be read now, so the same file may work in a moment.
    """
    if not msg.attachments:
        return None
    try:
        async with seams.slots.hold():
            file = await seams.media.read(msg.channel, msg.attachments[0])
    except MediaRefused:
        return None
    ext = expenses_api.file_extension(file.mime)
    return file if ext is None or agrees(file.data, ext) else None


type Screen = kernel_screens.Screen[Seams]

TABLE: kernel_screens.ScreenTable[Seams] = kernel_screens.ScreenTable(ids.PREFIX)
#: Button screens by the word after the prefix, and typed-answer screens by focus step.
SCREENS, STEPS = TABLE.screens, TABLE.steps
screen, step, button = TABLE.screen, TABLE.step, TABLE.button

type Reask = Callable[[ModuleContext, Seams, InboundMessage, dict[str, Any]], Awaitable[None]]
#: What asks again the question open at a focus step, for a button of an older one (R-C22, R-K46).
REASK: dict[str, Reask] = {}


def new_token() -> int:
    """Return the token that ties a question's buttons to it."""
    return secrets.randbelow(_TOKEN_MAX) + 1


def choice(name: str, value: object, token: int, title: str) -> Button:
    """Return a choice button of ``name`` tied to the question whose ``token`` it carries (R-C22)."""
    return Button(id=f"{ids.PREFIX}{name}_{value}_{token}", title=title)


def chosen(arg: str, token: object) -> str | None:
    """Return the value of a pressed choice, or None when it belongs to another question."""
    value, _, pressed = arg.rpartition("_")
    return value if value and pressed == str(token) else None


async def ask_at(ctx: ModuleContext, step_name: str, state: Mapping[str, Any]) -> None:
    """Open ``step_name`` with ``state``, keeping the flow's trail (R-K46)."""
    current = None
    if ctx.focus is not None and ctx.focus.module == ids.NAME:
        current = (ctx.focus.step, ctx.focus.state)
    asked = {**state, "ask": state.get("ask") or new_token()}
    await ctx.set_focus(step_name, kernel_screens.with_trail(current, step_name, asked))


def back_row(ctx: ModuleContext) -> Button:
    """The "Volver" row of the question just opened at ``ctx.focus`` (R-K46)."""
    focus = ctx.focus
    if focus is None:
        raise RuntimeError("back_row needs the focus ask_at just opened")
    trail = focus.state.get("trail", [])
    return choice("back", f"{len(trail)}.{focus.step}", focus.state["ask"], ctx.texts["CP-112"])


def kept(ctx: ModuleContext, *questions: str) -> dict[str, Any]:
    """The open question's ``ask`` and ``trail`` when its step is one of ``questions`` (R-K46)."""
    focus = ctx.focus
    if focus is None or focus.module != ids.NAME or focus.step not in questions:
        return {}
    return {key: focus.state[key] for key in ("ask", "trail") if key in focus.state}


def stored(lines: Sequence[records.Line]) -> list[dict[str, Any]]:
    """Lines as the focus state keeps them."""
    return [
        {"product_id": line.product_id, "quantity": str(line.quantity), "unit": line.unit} for line in lines
    ]


def read_lines(rows: Sequence[dict[str, Any]]) -> list[records.Line]:
    """The lines :func:`stored` kept."""
    return [
        records.Line(row["product_id"], row["product_id"], Decimal(row["quantity"]), row["unit"])
        for row in rows
    ]


def paged(
    ctx: ModuleContext, rows: list[Button], offset: int, fixed: list[Button], more: str = "supmore"
) -> tuple[Button, ...]:
    """A page of ``rows`` under the fixed ones, counted first (R-Q19); ``more`` opens the next.

    A later page carries "Volver" to the first unless ``fixed`` already sends one (R-K45).
    """
    own_back = any(row.title == ctx.texts["CP-112"] for row in fixed)
    room = ROWS - len(fixed) - (1 if offset and not own_back else 0)
    shown = rows[offset:]
    has_more = len(shown) > room
    if has_more:
        shown = shown[: room - 1]
    more_row = button(more, ctx.texts["CP-163"], offset + len(shown))
    turns: tuple[Button, ...]
    if own_back:
        turns = (more_row,) if has_more else ()
    else:
        turns = page_turns(offset, has_more, more_row, button(more, ctx.texts["CP-112"], 0))
    return (*shown, *turns, *fixed)


async def listing(ctx: ModuleContext, lines: Sequence[records.Line]) -> str:
    """The ``{lines}`` of §5: a quantity and a product name each."""
    return await listing_of(ctx.conn, ctx.areas, lines, ctx.texts)


async def listing_of(
    conn: AsyncConnection[Any],
    areas: AbstractSet[str],
    lines: Sequence[records.Line],
    texts: Mapping[str, str],
) -> str:
    """:func:`listing` where there is no message to answer."""
    shown = []
    for line in lines[:_LINES_SHOWN]:
        product = await catalog_api.get_product(conn, areas, line.product_id)
        name = "" if product is None else product.name[:_NAME_CHARS]
        shown.append(f"{plain(line.quantity)} × {name}")
    text = "\n".join(shown)
    rest = len(lines) - len(shown)
    return f"{text} {texts['CP-540'].format(n=rest)}" if rest else text


def state_at(ctx: ModuleContext, name: str) -> dict[str, Any] | None:
    """The focus state at the step ``name``; None for a press on an old message."""
    if ctx.focus is None or ctx.focus.module != ids.NAME or ctx.focus.step != name:
        return None
    return ctx.focus.state


def next_day(text: str, start: date) -> date | None:
    """The next ``dd/mm`` from ``start``, that day included; None when it is no date."""
    if (found := _DAY.fullmatch(text)) is None:
        return None
    day, month = int(found[1]), int(found[2])
    for year in range(start.year, start.year + _YEARS_AHEAD + 1):
        try:
            candidate = date(year, month, day)
        except ValueError:
            continue
        if candidate >= start:
            return candidate
    return None


async def product_name(ctx: ModuleContext, product_id: int) -> str:
    """The product's name, empty when it is not shown any more."""
    product = await catalog_api.get_product(ctx.conn, ctx.areas, product_id)
    return "" if product is None else product.name


async def supplier_name(ctx: ModuleContext, party_id: int) -> str:
    """The supplier's short name, empty when it is not shown any more."""
    party = await catalog_api.get_supplier(ctx.conn, ctx.areas, party_id)
    return "" if party is None else party.short_name


def number_in(arg: str) -> int:
    """The whole number a button carries, or 0 (no row's id, the first page) when it is none."""
    return int(arg) if arg.isdecimal() and len(arg) <= _ARG_DIGITS else 0


async def visible_request(ctx: ModuleContext, arg: str, *, lock: bool = False) -> records.Request | None:
    """The request ``arg`` names, if this person may see it (R-Q77)."""
    request = await records.get_request(ctx.conn, number_in(arg), lock=lock)
    visible = await rights.creators(ctx.conn, ctx.person, ctx.areas, ctx.now)
    return request if request is not None and rights.allowed(visible, request.created_by) else None
