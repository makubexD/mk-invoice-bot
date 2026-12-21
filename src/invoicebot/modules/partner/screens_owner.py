"""The owner-only partner company screens the admin module hosts (R-PD14, R-PD2).

The host supplies the "Volver" button, the address-taken check and the customer search, so this
module never reads the catalog or exports internals. The host also guarantees only the owner or a
config admin reaches these screens.
"""

from __future__ import annotations

import hashlib
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass
from functools import partial
from typing import Any, Final

from psycopg import AsyncConnection

from invoicebot.channels.base import Button, InboundMessage
from invoicebot.kernel import screens as kernel_screens
from invoicebot.kernel.amounts import money, plain
from invoicebot.kernel.mail_address import is_mail_address
from invoicebot.kernel.registry import ModuleContext
from invoicebot.kernel.screens import ScreenTable
from invoicebot.kernel.wiring import CallableSlot
from invoicebot.modules.partner import approve as approve_mod
from invoicebot.modules.partner import ids, mail_pick, store, texts_es, thread_pick
from invoicebot.modules.partner.store import EmailChecker
from invoicebot.modules.sales import api as sales_api
from invoicebot.sunat.port import SunatPort

Conn = AsyncConnection[Any]

#: What a company without addresses shows (R-PD14).
_NONE_LISTED: Final = "—"
#: Partner companies at a time; "Más" takes the next page (R-K45).
_PAGE = 5
#: Limits of the typed answers (R-PD14, R-PD2).
_NAME_MAX = 80
_SEARCH_MAX = 60
#: The returned note's length, 1 to 300 characters (R-PD8).
_NOTE_MAX = 300
#: A number in a button is an id or an offset; more digits than this overflows the database's bigint.
_DIGITS_MAX = 18
#: What the owner screens refuse as the owner's work (PD-070).
_VIEW_ACTION: Final = "ver eso"
#: What a line without a cost or markup shows.
_NO_VALUE: Final = "—"
#: The words for each approval state.
_STATE_TEXTS: Final[Mapping[str, str]] = {
    "draft": texts_es.STATE_DRAFT,
    "pending_approval": texts_es.STATE_PENDING,
    "approved": texts_es.STATE_APPROVED,
    "rejected": texts_es.STATE_REJECTED,
}

STEP_NEW_NAME = "partner_owner_new_name"
STEP_ADD_EMAIL = "partner_owner_add_email"
STEP_RENAME = "partner_owner_rename"
STEP_SEARCH = "partner_owner_search"
NOTE_STEP = "partner_owner_note"
RATE_STEP = "partner_owner_rate"


@dataclass(frozen=True)
class OwnerSeams:
    """What the owner company screens need from the host module (R-PD14, R-PD2, R-PD8)."""

    back: Button
    taken_elsewhere: EmailChecker
    find_customers: Callable[[Conn, str], Awaitable[list[tuple[int, str]]]]
    #: Reads the SUNAT selling rate the owner's approval freezes (R-PD8).
    sunat: SunatPort
    #: Whose slot sales fills with the approved-draft writer after the host is built (R-PD10).
    draft_writer: CallableSlot[Callable[..., Awaitable[Any]]] | None = None


def _number(arg: str) -> int | None:
    """The id in a button; None when it is not one."""
    if not (arg.isascii() and arg.isdecimal() and len(arg) <= _DIGITS_MAX):
        return None
    return int(arg)


def _offset(arg: str) -> int:
    """The page offset in a button; anything else is the first page."""
    value = _number(arg)
    return value if value is not None else 0


def _state_company(state: Mapping[str, Any] | None) -> int | None:
    """The company id kept by a step state, or None when it lost it."""
    if state is None:
        return None
    value = state.get("company_id")
    return value if isinstance(value, int) and not isinstance(value, bool) else None


def _state_int(state: Mapping[str, Any] | None, key: str) -> int | None:
    """The integer ``key`` of a step state, or None when it is absent or not one (R-PD8)."""
    if state is None:
        return None
    value = state.get(key)
    return value if isinstance(value, int) and not isinstance(value, bool) else None


async def _person_name(conn: Conn, profile_id: str) -> str:
    """The person's display name, or the plain word ``colaborador`` when the row has none."""
    cur = await conn.execute("SELECT display_name FROM k_people WHERE profile_id = %s", (profile_id,))
    row = await cur.fetchone()
    if row is None or not str(row[0]).strip():
        return "colaborador"
    return str(row[0])


def _open_button(ctx: ModuleContext, quote_id: int, number: str) -> Button:
    """The collaborator's ``Abrir {number}`` button of a returned notice (R-PD8)."""
    return Button(
        id=f"{ids.PREFIX}open_{quote_id}", title=ctx.texts[texts_es.OPEN_BUTTON].format(number=number)
    )


def _focus_company(ctx: ModuleContext) -> int | None:
    """The company id kept by the open typed step, or None when the state lost it."""
    return _state_company(None if ctx.focus is None else ctx.focus.state)


def _has_customer(state: Mapping[str, Any] | None, customer_id: int) -> bool:
    """Whether the customer id is one of the search results the step state holds."""
    customers = None if state is None else state.get("customers")
    return isinstance(customers, Mapping) and str(customer_id) in customers


def _address_hash(address: str) -> str:
    """Short stable id of an address for its remove button (R-PD14)."""
    return hashlib.sha1(address.encode("utf-8"), usedforsecurity=False).hexdigest()[:10]


def _customer_name(state: Mapping[str, Any] | None, customer_id: int) -> str:
    """The customer's name from the shown search results, else a plain label with its id."""
    customers = None if state is None else state.get("customers")
    if isinstance(customers, Mapping):
        name = customers.get(str(customer_id))
        if isinstance(name, str) and name:
            return name
    return f"Cliente {customer_id}"


def _line_markup(line: sales_api.QuoteLine, version: sales_api.CurrentVersion) -> str:
    """The markup percent of one line: the version's on_total percent or the line's own (R-PD6)."""
    pct = version.markup_pct if version.markup_method == "on_total" else line.markup_pct
    return _NO_VALUE if pct is None else f"{plain(pct)} %"


def _detail_line(line: sales_api.QuoteLine, version: sales_api.CurrentVersion) -> str:
    """One line of the owner's detail: text, quantity, PEN cost and markup %."""
    cost = _NO_VALUE if line.cost_pen is None else money(line.cost_pen, "PEN")
    return f"{line.text} · {plain(line.quantity)} · {cost} · {_line_markup(line, version)}"


class _OwnerScreens:
    """The company screens of one host table, with its prefix and shared helpers."""

    def __init__(self, prefix: str) -> None:
        self.table: ScreenTable[OwnerSeams] = ScreenTable(prefix)
        table = self.table
        table.screen(kernel_screens.HOME)(self.companies)
        table.screen("companies")(self.companies)
        table.screen("new")(self.new_company)
        table.screen("company")(self.company)
        table.screen("addemail")(self.add_email)
        table.screen("rmemail")(self.remove_email_picker)
        table.screen("rm")(self.remove_email)
        table.screen("rename")(self.rename)
        table.screen("deactivate")(self.deactivate)
        table.screen("assign")(self.assign)
        table.screen("customer")(self.customer)
        table.screen("detail")(self.detail)
        table.screen("approve")(self.approve)
        table.screen("typerate")(self.typerate)
        table.screen("return")(self.return_note)
        table.screen("reject")(self.reject)
        table.screen("nothread")(self.nothread)
        table.screen("pickthread")(self.pickthread)
        table.screen("setthread")(self.setthread)
        table.screen("newmail")(self.newmail)
        table.screen("pickop")(self.pickop)
        table.screen("setop")(self.setop)
        table.screen("ignore")(self.ignore)
        table.screen("notop")(self.notop)
        table.step(STEP_NEW_NAME)(self.typed_new_name)
        table.step(STEP_ADD_EMAIL)(self.typed_email)
        table.step(STEP_RENAME)(self.typed_rename)
        table.step(STEP_SEARCH)(self.typed_search)
        table.step(NOTE_STEP)(self.typed_note)
        table.step(RATE_STEP)(self.typed_rate)

    def _button(self, name: str, title: str, arg: object = "", description: str | None = None) -> Button:
        return self.table.button(name, title, arg, description)

    def _back_to_card(self, ctx: ModuleContext, company_id: int) -> Button:
        return self._button("company", ctx.texts[texts_es.BACK], company_id)

    async def _refuse(self, ctx: ModuleContext, action: str = _VIEW_ACTION) -> None:
        await ctx.reply(texts_es.OWNER_ONLY, action=action)

    async def _company_or_refuse(
        self, ctx: ModuleContext, company_id: int | None, *, active_only: bool = True
    ) -> store.Company | None:
        company = None if company_id is None else await store.get_company(ctx.conn, company_id)
        if company is None or (active_only and not company.active):
            await ctx.close_focus()
            await self._refuse(ctx)
            return None
        return company

    async def _show_companies(self, ctx: ModuleContext, seams: OwnerSeams, offset: int) -> None:
        companies = await store.list_companies(ctx.conn)
        if offset and offset >= len(companies):
            offset = 0
        page = companies[offset : offset + _PAGE]
        if not page:
            buttons = (
                self._button("new", ctx.texts[texts_es.NEW_COMPANY_BUTTON]),
                seams.back,
            )
            await ctx.reply(texts_es.NO_COMPANIES, buttons=buttons)
            return
        lines = "\n".join(f"{one.name} · {one.people} personas · {one.emails} correos" for one in page)
        rows = [self._button("new", ctx.texts[texts_es.NEW_COMPANY_BUTTON])]
        rows.extend(self._button("company", one.name, one.id) for one in page)
        if offset + _PAGE < len(companies):
            rows.append(self._button("companies", ctx.texts[texts_es.MORE], offset + _PAGE))
        rows.append(seams.back)
        await ctx.reply(texts_es.COMPANIES, buttons=tuple(rows), lines=lines)

    async def _show_card(self, ctx: ModuleContext, company: store.Company) -> None:
        emails = await store.company_emails(ctx.conn, company.id)
        back = self._button("companies", ctx.texts[texts_es.BACK], 0)
        rows: tuple[Button, ...]
        if company.active:
            rows = (
                self._button("addemail", ctx.texts[texts_es.ADD_EMAIL_BUTTON], company.id),
                self._button("rmemail", ctx.texts[texts_es.REMOVE_EMAIL_BUTTON], company.id),
                self._button("rename", ctx.texts[texts_es.RENAME_BUTTON], company.id),
                self._button("deactivate", ctx.texts[texts_es.DEACTIVATE_BUTTON], company.id),
                self._button("assign", ctx.texts[texts_es.ASSIGN_BUTTON], company.id),
                back,
            )
        else:
            rows = (back,)
        listed = ", ".join(emails) if emails else _NONE_LISTED
        await ctx.reply(texts_es.COMPANY_CARD, buttons=rows, name=company.name, list=listed)

    async def _show_remove_picker(self, ctx: ModuleContext, company: store.Company) -> None:
        emails = await store.company_emails(ctx.conn, company.id)
        if not emails:
            await self._show_card(ctx, company)
            return
        rows = [
            self._button("rm", address, f"{company.id}_{_address_hash(address)}", description=address)
            for address in emails
        ]
        rows.append(self._back_to_card(ctx, company.id))
        await ctx.reply(texts_es.CHOOSE_EMAIL, buttons=tuple(rows))

    async def companies(self, ctx: ModuleContext, seams: OwnerSeams, _msg: InboundMessage, arg: str) -> None:
        """The partner companies, five to a page (PD-090, R-PD14)."""
        await ctx.close_focus()
        await self._show_companies(ctx, seams, _offset(arg))

    async def new_company(
        self, ctx: ModuleContext, _seams: OwnerSeams, _msg: InboundMessage, _arg: str
    ) -> None:
        """Ask a new company's name (R-PD14)."""
        await ctx.set_focus(STEP_NEW_NAME, {})
        await ctx.reply(
            texts_es.ASK_NAME,
            buttons=(self._button("companies", ctx.texts[texts_es.BACK], 0),),
        )

    async def company(self, ctx: ModuleContext, _seams: OwnerSeams, _msg: InboundMessage, arg: str) -> None:
        """One company's card with its addresses (PD-091, R-PD14)."""
        await ctx.close_focus()
        found = await self._company_or_refuse(ctx, _number(arg), active_only=False)
        if found is not None:
            await self._show_card(ctx, found)

    async def add_email(self, ctx: ModuleContext, _seams: OwnerSeams, _msg: InboundMessage, arg: str) -> None:
        """Ask an address to add to the company (R-PD14)."""
        await ctx.close_focus()
        found = await self._company_or_refuse(ctx, _number(arg))
        if found is None:
            return
        await ctx.set_focus(STEP_ADD_EMAIL, {"company_id": found.id})
        await ctx.reply(texts_es.ASK_EMAIL, buttons=(self._back_to_card(ctx, found.id),))

    async def remove_email_picker(
        self, ctx: ModuleContext, _seams: OwnerSeams, _msg: InboundMessage, arg: str
    ) -> None:
        """Pick one of the company's addresses to remove (R-PD14)."""
        await ctx.close_focus()
        found = await self._company_or_refuse(ctx, _number(arg))
        if found is not None:
            await self._show_remove_picker(ctx, found)

    async def remove_email(
        self, ctx: ModuleContext, _seams: OwnerSeams, _msg: InboundMessage, arg: str
    ) -> None:
        """Remove the picked address and show the card (R-PD14)."""
        await ctx.close_focus()
        company_part, _, digest = arg.partition("_")
        found = await self._company_or_refuse(ctx, _number(company_part))
        if found is None:
            return
        emails = await store.company_emails(ctx.conn, found.id)
        address = next((one for one in emails if _address_hash(one) == digest), None)
        if address is None:
            await self._show_remove_picker(ctx, found)
            return
        await store.remove_email(ctx.conn, found.id, address)
        updated = await store.get_company(ctx.conn, found.id)
        if updated is not None:
            await self._show_card(ctx, updated)

    async def rename(self, ctx: ModuleContext, _seams: OwnerSeams, _msg: InboundMessage, arg: str) -> None:
        """Ask the company's new name (R-PD14)."""
        await ctx.close_focus()
        found = await self._company_or_refuse(ctx, _number(arg))
        if found is None:
            return
        await ctx.set_focus(STEP_RENAME, {"company_id": found.id})
        await ctx.reply(texts_es.ASK_NAME, buttons=(self._back_to_card(ctx, found.id),))

    async def deactivate(self, ctx: ModuleContext, seams: OwnerSeams, _msg: InboundMessage, arg: str) -> None:
        """Deactivate the company and show the list; access ends at once (R-PD14)."""
        await ctx.close_focus()
        found = await self._company_or_refuse(ctx, _number(arg))
        if found is None:
            return
        await store.deactivate_company(ctx.conn, found.id)
        await self._show_companies(ctx, seams, 0)

    async def assign(self, ctx: ModuleContext, _seams: OwnerSeams, _msg: InboundMessage, arg: str) -> None:
        """Ask for the customer's name to create an operation (R-PD2)."""
        await ctx.close_focus()
        found = await self._company_or_refuse(ctx, _number(arg))
        if found is None:
            return
        await ctx.set_focus(STEP_SEARCH, {"company_id": found.id})
        await ctx.reply(texts_es.ASK_CUSTOMER, buttons=(self._back_to_card(ctx, found.id),))

    async def typed_new_name(
        self, ctx: ModuleContext, _seams: OwnerSeams, _msg: InboundMessage, text: str
    ) -> None:
        """Create the company from the typed name and show its card (R-PD14)."""
        name = text.strip()
        if not 1 <= len(name) <= _NAME_MAX:
            await ctx.reply(texts_es.BAD_NAME)
            return
        company_id = await store.create_company(ctx.conn, name)
        await ctx.close_focus()
        found = await store.get_company(ctx.conn, company_id)
        if found is not None:
            await self._show_card(ctx, found)

    async def typed_email(
        self, ctx: ModuleContext, seams: OwnerSeams, _msg: InboundMessage, text: str
    ) -> None:
        """Add a validated address, refusing one already in use (PD-092, R-PD14)."""
        found = await self._company_or_refuse(ctx, _focus_company(ctx))
        if found is None:
            return
        address = text.strip()
        if not is_mail_address(address):
            await ctx.reply(texts_es.BAD_EMAIL, buttons=(self._back_to_card(ctx, found.id),))
            return
        reason = await store.add_email(ctx.conn, found.id, address, seams.taken_elsewhere)
        if reason is not None:
            await ctx.reply(texts_es.EMAIL_TAKEN, buttons=(self._back_to_card(ctx, found.id),))
            return
        await ctx.close_focus()
        updated = await store.get_company(ctx.conn, found.id)
        if updated is not None:
            await self._show_card(ctx, updated)

    async def typed_rename(
        self, ctx: ModuleContext, _seams: OwnerSeams, _msg: InboundMessage, text: str
    ) -> None:
        """Rename the company from the typed name and show its card (R-PD14)."""
        found = await self._company_or_refuse(ctx, _focus_company(ctx))
        if found is None:
            return
        name = text.strip()
        if not 1 <= len(name) <= _NAME_MAX:
            await ctx.reply(texts_es.BAD_NAME, buttons=(self._back_to_card(ctx, found.id),))
            return
        await store.rename_company(ctx.conn, found.id, name)
        await ctx.close_focus()
        updated = await store.get_company(ctx.conn, found.id)
        if updated is not None:
            await self._show_card(ctx, updated)

    async def typed_search(
        self, ctx: ModuleContext, seams: OwnerSeams, _msg: InboundMessage, text: str
    ) -> None:
        """Find customers by the typed text and offer them as buttons (PD-096, R-PD2)."""
        found_company = await self._company_or_refuse(ctx, _focus_company(ctx))
        if found_company is None:
            return
        query = text.strip()
        if not 1 <= len(query) <= _SEARCH_MAX:
            await ctx.reply(texts_es.BAD_SEARCH, buttons=(self._back_to_card(ctx, found_company.id),))
            return
        found = await seams.find_customers(ctx.conn, query)
        if not found:
            await ctx.set_focus(STEP_SEARCH, {"company_id": found_company.id})
            await ctx.reply(texts_es.NO_CUSTOMERS, buttons=(self._back_to_card(ctx, found_company.id),))
            return
        names = {str(customer_id): name for customer_id, name in found}
        await ctx.set_focus(STEP_SEARCH, {"company_id": found_company.id, "customers": names})
        rows = tuple(
            self._button("customer", name, f"{found_company.id}_{customer_id}") for customer_id, name in found
        )
        await ctx.reply(texts_es.CHOOSE_CUSTOMER, buttons=rows)

    async def customer(self, ctx: ModuleContext, _seams: OwnerSeams, _msg: InboundMessage, arg: str) -> None:
        """Create the operation for the company and chosen customer (PD-093, R-PD2)."""
        focus = ctx.focus
        state = None if focus is None else focus.state
        await ctx.close_focus()
        company_part, _, customer_part = arg.partition("_")
        company_id = _number(company_part)
        customer_id = _number(customer_part)
        if (
            focus is None
            or focus.step != STEP_SEARCH
            or company_id is None
            or _state_company(state) != company_id
            or customer_id is None
            or not _has_customer(state, customer_id)
        ):
            await self._refuse(ctx)
            return
        found = await self._company_or_refuse(ctx, company_id)
        if found is None:
            return
        customer = _customer_name(state, customer_id)
        _, number = await store.create_operation(ctx.conn, found.id, customer_id)
        await ctx.reply(texts_es.OPERATION_CREATED, number=number, customer=customer)

    async def detail(self, ctx: ModuleContext, _seams: OwnerSeams, _msg: InboundMessage, arg: str) -> None:
        """Ver detalle: the owner sees the quotation's lines (R-PD8)."""
        version_id = _number(arg)
        if ctx.role not in {"owner", "admin"} or version_id is None:
            await self._refuse(ctx)
            return
        quote_id = await store.quote_of_version(ctx.conn, version_id)
        quote = None if quote_id is None else await sales_api.get_quote(ctx.conn, quote_id)
        version = None if quote is None else await sales_api.current_version(ctx.conn, quote.id)
        if quote is None or version is None:
            await self._refuse(ctx)
            return
        if not await sales_api.guarded(ctx.conn, quote.id):
            await self._refuse(ctx)
            return
        lines = await sales_api.quote_lines(ctx.conn, quote.id)
        listed = "\n".join(_detail_line(line, version) for line in lines)
        await ctx.reply(
            texts_es.QUOTE_CARD,
            number=quote.number,
            customer=f"Cliente {quote.customer_id}",
            state=ctx.texts.get(_STATE_TEXTS.get(version.state, ""), version.state),
            note=f"\n{listed}" if listed else "",
        )

    async def approve(self, ctx: ModuleContext, seams: OwnerSeams, msg: InboundMessage, arg: str) -> None:
        """Aprobar: read the SUNAT rate after the commit and approve the pending version (R-PD8)."""
        version_id = _number(arg)
        if ctx.role != "owner" or version_id is None:
            await self._refuse(ctx, ctx.texts[texts_es.APPROVE_BUTTON])
            return
        ctx.after_commit(
            partial(
                approve_mod.approve_version,
                sunat=seams.sunat,
                msg=msg,
                version_id=version_id,
                today=kernel_screens.today(ctx),
                draft_writer=seams.draft_writer,
            )
        )

    async def typerate(self, ctx: ModuleContext, _seams: OwnerSeams, _msg: InboundMessage, arg: str) -> None:
        """Escribir T.C.: ask the owner to type the rate (PD-035, R-PD8)."""
        version_id = _number(arg)
        if ctx.role != "owner" or version_id is None:
            await self._refuse(ctx)
            return
        await ctx.set_focus(RATE_STEP, {"version_id": version_id})
        await ctx.reply(texts_es.ASK_TYPED_RATE)

    async def return_note(
        self, ctx: ModuleContext, _seams: OwnerSeams, _msg: InboundMessage, arg: str
    ) -> None:
        """Devolver con nota: ask the note for the collaborator who made the quotation (R-PD8)."""
        version_id = _number(arg)
        if ctx.role != "owner" or version_id is None:
            await self._refuse(ctx, ctx.texts[texts_es.RETURN_BUTTON])
            return
        quote_id = await store.quote_of_version(ctx.conn, version_id)
        quote = None if quote_id is None else await sales_api.get_quote(ctx.conn, quote_id)
        if quote is None:
            await ctx.reply(texts_es.ALREADY_DECIDED)
            return
        person = await _person_name(ctx.conn, quote.created_by)
        await ctx.set_focus(NOTE_STEP, {"version_id": version_id, "person": person})
        await ctx.reply(texts_es.ASK_NOTE, person=person)

    async def reject(self, ctx: ModuleContext, _seams: OwnerSeams, _msg: InboundMessage, arg: str) -> None:
        """Rechazar: reject the pending version and tell the collaborator (R-PD8)."""
        version_id = _number(arg)
        if ctx.role != "owner" or version_id is None:
            await self._refuse(ctx, ctx.texts[texts_es.REJECT_BUTTON])
            return
        quote_id = await store.quote_of_version(ctx.conn, version_id)
        quote = None if quote_id is None else await sales_api.get_quote(ctx.conn, quote_id)
        if quote is None or quote_id is None:
            await ctx.reply(texts_es.ALREADY_DECIDED)
            return
        if not await sales_api.reject(ctx.conn, version_id, quote_id):
            await ctx.reply(texts_es.ALREADY_DECIDED)
            return
        await ctx.notify(quote.created_by, texts_es.REJECTED, number=quote.number)

    async def nothread(self, ctx: ModuleContext, seams: OwnerSeams, _msg: InboundMessage, arg: str) -> None:
        """No es este hilo: offer another thread or a new mail (R-PD10)."""
        quote_id = _number(arg)
        if ctx.role != "owner" or quote_id is None:
            await self._refuse(ctx, ctx.texts[texts_es.NOT_THIS_THREAD])
            return
        await thread_pick.nothread(ctx, seams.draft_writer, quote_id)

    async def pickthread(self, ctx: ModuleContext, seams: OwnerSeams, _msg: InboundMessage, arg: str) -> None:
        """Elegir hilo: list the customer's registered threads (R-PD10)."""
        quote_id = _number(arg)
        if ctx.role != "owner" or quote_id is None:
            await self._refuse(ctx, ctx.texts[texts_es.PICK_THREAD])
            return
        await thread_pick.pickthread(ctx, seams.draft_writer, quote_id)

    async def setthread(self, ctx: ModuleContext, seams: OwnerSeams, _msg: InboundMessage, arg: str) -> None:
        """Elegir hilo: store the picked thread and rewrite the draft in it (R-PD10)."""
        if ctx.role != "owner":
            await self._refuse(ctx, ctx.texts[texts_es.PICK_THREAD])
            return
        quote_part, _, thread_part = arg.partition("-")
        quote_id = _number(quote_part)
        if quote_id is None:
            await ctx.reply(texts_es.THREAD_REFUSED)
            return
        await thread_pick.setthread(ctx, seams.draft_writer, quote_id, thread_part or None)

    async def newmail(self, ctx: ModuleContext, seams: OwnerSeams, _msg: InboundMessage, arg: str) -> None:
        """Correo nuevo: rewrite the draft with no thread (R-PD10)."""
        quote_id = _number(arg)
        if ctx.role != "owner" or quote_id is None:
            await self._refuse(ctx, ctx.texts[texts_es.NEW_MAIL])
            return
        await thread_pick.newmail(ctx, seams.draft_writer, quote_id)

    async def pickop(self, ctx: ModuleContext, _seams: OwnerSeams, _msg: InboundMessage, arg: str) -> None:
        """Elegir operación: list the mail company's open operations (R-PD11)."""
        if ctx.role != "owner":
            await self._refuse(ctx, ctx.texts[texts_es.PICK_OPERATION_MAIL])
            return
        await mail_pick.pickop(ctx, arg)

    async def setop(self, ctx: ModuleContext, _seams: OwnerSeams, _msg: InboundMessage, arg: str) -> None:
        """Elegir operación: file the held mail onto the picked operation (R-PD11)."""
        if ctx.role != "owner":
            await self._refuse(ctx, ctx.texts[texts_es.PICK_OPERATION_MAIL])
            return
        await mail_pick.setop(ctx, arg)

    async def ignore(self, ctx: ModuleContext, _seams: OwnerSeams, _msg: InboundMessage, arg: str) -> None:
        """Ignorar: mark a held mail ignored (R-PD11)."""
        if ctx.role != "owner":
            await self._refuse(ctx, ctx.texts[texts_es.IGNORE])
            return
        await mail_pick.ignore(ctx, arg)

    async def notop(self, ctx: ModuleContext, _seams: OwnerSeams, _msg: InboundMessage, arg: str) -> None:
        """No es de esta operación: ignore a filed mail (R-PD11)."""
        if ctx.role != "owner":
            await self._refuse(ctx, ctx.texts[texts_es.NOT_THIS_OPERATION])
            return
        await mail_pick.notop(ctx, arg)

    async def typed_note(
        self, ctx: ModuleContext, _seams: OwnerSeams, _msg: InboundMessage, text: str
    ) -> None:
        """Read the note, return the version to draft and tell the collaborator once (R-PD8)."""
        state: Mapping[str, Any] = {} if ctx.focus is None else ctx.focus.state
        version_id = _state_int(state, "version_id")
        person = state.get("person") if isinstance(state.get("person"), str) else "colaborador"
        if ctx.role != "owner" or version_id is None:
            await ctx.close_focus()
            await self._refuse(ctx)
            return
        note = text.strip()
        if not 1 <= len(note) <= _NOTE_MAX:
            await ctx.reply(texts_es.ASK_NOTE, person=person)
            return
        quote_id = await store.quote_of_version(ctx.conn, version_id)
        quote = None if quote_id is None else await sales_api.get_quote(ctx.conn, quote_id)
        if quote is None or not await sales_api.return_to_draft(ctx.conn, version_id, note):
            await ctx.close_focus()
            await ctx.reply(texts_es.ALREADY_DECIDED)
            return
        await ctx.close_focus()
        await ctx.notify(
            quote.created_by,
            texts_es.RETURNED,
            buttons=(_open_button(ctx, quote.id, quote.number),),
            number=quote.number,
            note=note,
        )

    async def typed_rate(
        self, ctx: ModuleContext, seams: OwnerSeams, _msg: InboundMessage, text: str
    ) -> None:
        """Read the typed rate and approve with it; a bad rate keeps the step (R-PD8)."""
        version_id = _state_int(None if ctx.focus is None else ctx.focus.state, "version_id")
        if ctx.role != "owner" or version_id is None:
            await ctx.close_focus()
            await self._refuse(ctx)
            return
        value = approve_mod.parse_rate(text)
        if value is None:
            await ctx.reply(texts_es.BAD_RATE)
            return
        await ctx.close_focus()
        await approve_mod.approve_with_rate(
            ctx,
            version_id,
            sales_api.Rate(value, kernel_screens.today(ctx), "typed"),
            seams.draft_writer,
        )


def owner_table(prefix: str) -> ScreenTable[OwnerSeams]:
    """Build the owner-only partner company screens whose buttons start with ``prefix`` (R-PD14)."""
    return _OwnerScreens(prefix).table
