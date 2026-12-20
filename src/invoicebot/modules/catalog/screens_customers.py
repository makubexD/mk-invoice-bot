"""The customer screens: adding one, its card, emails and representatives (R-C10).

The five facts are asked one at a time. While the focus has no ``record`` they build a new
customer in the draft; with one, the answer is saved on that customer straight away.
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any, Final

from invoicebot.channels.base import BUTTON_DESCRIPTION_MAX, Button, InboundMessage
from invoicebot.kernel.screens import page_turns
from invoicebot.kernel.store import list_people
from invoicebot.modules.catalog import ids, parties, texts_es
from invoicebot.modules.catalog.choices import choice_id, choice_of, stamped
from invoicebot.modules.catalog.handler import CatalogContext, focus_state, screen, step
from invoicebot.modules.catalog.screens_history import history_row
from invoicebot.modules.catalog.screens_suppliers import email_of
from invoicebot.modules.catalog.view import back, button, card_rows, clip, hide_row, show

# shortcut: only the first addresses are listed, so the message stays under 1024 characters.
_LISTED: Final = 8
#: With "Listo", "Más" and "Volver" a page of people fills the list's 10 rows (R-K45).
_PEOPLE_ROWS: Final = 7
_OTHER_COUNTRY: Final = "other"
_COUNTRY_ARGS: Final = dict(zip(("es", "us"), texts_es.COUNTRIES, strict=True))
_TOGGLE: Final = re.compile(r"toggle(\d+)x(\d+)")
_PAGE: Final = re.compile(r"page(\d+)")


@dataclass(frozen=True)
class _Field:
    """One of a customer's facts: its focus step, its question and the column it is saved in."""

    step: str
    question: str
    column: str
    max_chars: int


# In the order a new customer is asked.
_FIELDS: Final = {
    "name": _Field("cus_name", "CA-150", "short_name", 80),
    "country": _Field("cus_country", "CA-151", "country", 40),
    "tax": _Field("cus_tax", "CA-153", "tax_id", 20),
    "address": _Field("cus_address", "CA-154", "address", 200),
    "currency": _Field("cus_currency", "CA-155", "currency", 3),
}


def _field_rows(ctx: CatalogContext, name: str, draft: dict[str, Any]) -> list[Button]:
    """Return the choices under a question, tied to its draft; a typed field has none."""
    if name == "country":
        rows = [button(choice_id("cuscountry", arg, draft), title) for arg, title in _COUNTRY_ARGS.items()]
        return [*rows, button(choice_id("cuscountry", _OTHER_COUNTRY, draft), ctx.texts[texts_es.OTHER])]
    if name == "currency":
        return [
            button(choice_id("cuscur", code.lower(), draft), code) for code in texts_es.CUSTOMER_CURRENCIES
        ]
    return []


async def _ask(
    ctx: CatalogContext,
    focus_step: str,
    text_id: str,
    party_id: int | None,
    draft: dict[str, Any],
    rows: Sequence[Button] = (),
) -> None:
    """Ask one answer, under the customer's name once there is one."""
    party = None if party_id is None else await _customer(ctx, party_id)
    await ctx.set_focus(focus_step, focus_state("customer", record=party_id, draft=draft))
    record = None if party is None else party.short_name
    await show(ctx, text_id, rows, record=record)


async def _ask_field(ctx: CatalogContext, name: str, party_id: int | None, draft: dict[str, Any]) -> None:
    field = _FIELDS[name]
    draft = stamped(draft)
    if name == "tax" and party_id is not None:
        # An edit shows the stored number, so "no" is seen to clear it.
        customer = await _customer(ctx, party_id)
        if customer is not None and customer.tax_id:
            await show(ctx, "CA-242", record=customer.short_name, value=clip(customer.tax_id))
    await _ask(ctx, field.step, field.question, party_id, draft, _field_rows(ctx, name, draft))


async def _question_at(
    ctx: CatalogContext, msg: InboundMessage, focus_step: str
) -> tuple[int | None, dict[str, Any]] | None:
    """Return the record and draft of ``focus_step``; else open the list and return None."""
    focus = ctx.focus
    if focus is None or focus.step != focus_step:
        await ctx.open("customers", msg)
        return None
    return focus.state.get("record"), focus.state["draft"]


async def _answer(
    ctx: CatalogContext, name: str, value: str | None, party_id: int | None, draft: dict[str, Any]
) -> None:
    """Save one fact of a stored customer, or keep it and ask the next of a new one."""
    if party_id is not None:
        fields = {_FIELDS[name].column: value}
        await parties.update_party(ctx.conn, party_id, fields, actor=ctx.person, now=ctx.now)
        await _saved(ctx, party_id)
        return
    draft = {**draft, name: value}
    order = list(_FIELDS)
    if name == order[-1]:
        await _add(ctx, draft)
        return
    await _ask_field(ctx, order[order.index(name) + 1], None, draft)


async def _typed(ctx: CatalogContext, msg: InboundMessage, name: str, text: str) -> None:
    """Take a typed fact; an empty or too long one is asked again."""
    asked = await _question_at(ctx, msg, _FIELDS[name].step)
    if asked is None:
        return
    if not 1 <= len(text) <= _FIELDS[name].max_chars:
        await _ask_field(ctx, name, *asked)
        return
    # Only the tax number may be left out.
    value = None if name == "tax" and text.lower() == texts_es.NO_ANSWER else text
    await _answer(ctx, name, value, *asked)


@screen("newcustomer", "add_customer")
async def _new_customer(ctx: CatalogContext, _msg: InboundMessage, _arg: str) -> None:
    await _ask_field(ctx, "name", None, {})


@step("cus_name", "add_customer")
async def _typed_name(ctx: CatalogContext, msg: InboundMessage, text: str) -> None:
    await _typed(ctx, msg, "name", text)


@step("cus_tax", "add_customer")
async def _typed_tax(ctx: CatalogContext, msg: InboundMessage, text: str) -> None:
    await _typed(ctx, msg, "tax", text)


@step("cus_address", "add_customer")
async def _typed_address(ctx: CatalogContext, msg: InboundMessage, text: str) -> None:
    await _typed(ctx, msg, "address", text)


@screen("cuscountry", "add_customer")
async def _picked_country(ctx: CatalogContext, msg: InboundMessage, arg: str) -> None:
    asked = await _question_at(ctx, msg, "cus_country")
    if asked is None:
        return
    choice = choice_of(arg, asked[1])
    if choice in _COUNTRY_ARGS:
        await _answer(ctx, "country", _COUNTRY_ARGS[choice], *asked)
    elif choice == _OTHER_COUNTRY:
        await _ask(ctx, "cus_country_typed", "CA-152", *asked)
    else:
        await _ask_field(ctx, "country", *asked)


@step("cus_country", "add_customer")
async def _typed_on_countries(ctx: CatalogContext, msg: InboundMessage, _text: str) -> None:
    await _picked_country(ctx, msg, "")


@step("cus_country_typed", "add_customer")
async def _typed_country(ctx: CatalogContext, msg: InboundMessage, text: str) -> None:
    asked = await _question_at(ctx, msg, "cus_country_typed")
    if asked is None:
        return
    if not 1 <= len(text) <= _FIELDS["country"].max_chars:
        await _ask(ctx, "cus_country_typed", "CA-152", *asked)
        return
    await _answer(ctx, "country", text, *asked)


@screen("cuscur", "add_customer")
async def _picked_currency(ctx: CatalogContext, msg: InboundMessage, arg: str) -> None:
    asked = await _question_at(ctx, msg, "cus_currency")
    if asked is None:
        return
    code = (choice_of(arg, asked[1]) or "").upper()
    if code in texts_es.CUSTOMER_CURRENCIES:
        await _answer(ctx, "currency", code, *asked)
    else:
        await _ask_field(ctx, "currency", *asked)


@step("cus_currency", "add_customer")
async def _typed_on_currencies(ctx: CatalogContext, msg: InboundMessage, _text: str) -> None:
    await _picked_currency(ctx, msg, "")


async def _add(ctx: CatalogContext, draft: dict[str, Any]) -> None:
    """Store the new customer and say what it still lacks (R-C10)."""
    new = parties.NewCustomer(
        short_name=draft["name"],
        country=draft["country"],
        tax_id=draft["tax"],
        address=draft["address"],
        currency=draft["currency"],
    )
    party = await parties.add_customer(ctx.conn, new, actor=ctx.person, now=ctx.now)
    await ctx.set_focus("customers", focus_state("customers"))
    rows = [
        button(ids.button_id("cusaddemail", record=party.id), ctx.texts[texts_es.ADD_EMAIL]),
        button(ids.button_id("cusreps", record=party.id), ctx.texts[texts_es.REPRESENTATIVE]),
        button(ids.button_id("customers"), ctx.texts[texts_es.DONE]),
    ]
    missing = ctx.texts[texts_es.PIECES["new_customer_missing"]]
    await show(ctx, "CA-156", rows, record=party.short_name, missing=missing)


# --- The card ----------------------------------------------------------------------------


async def _customer(ctx: CatalogContext, party_id: int | None) -> parties.Party | None:
    """Return the customer ``party_id``, or None when it is not one."""
    party = None if party_id is None else await parties.get_party(ctx.conn, party_id)
    return party if party is not None and party.kind == "customer" else None


async def _pressed_customer(ctx: CatalogContext, msg: InboundMessage, arg: str) -> parties.Party | None:
    """Return the customer a row names; else open the list and return None."""
    party = await _customer(ctx, int(arg) if arg.isdecimal() else None)
    if party is None:
        await ctx.open("customers", msg)
    return party


@screen("customer", "view_customers")
async def _customer_card(ctx: CatalogContext, msg: InboundMessage, arg: str) -> None:
    party = await _pressed_customer(ctx, msg, arg)
    if party is not None:
        await _show_card(ctx, party)


@step("cus_card", "view_customers")
async def _typed_on_card(ctx: CatalogContext, msg: InboundMessage, _text: str) -> None:
    record = None if ctx.focus is None else ctx.focus.state.get("record")
    await _customer_card(ctx, msg, str(record))


async def _show_card(ctx: CatalogContext, party: parties.Party) -> None:
    await ctx.set_focus("cus_card", focus_state("customer", record=party.id))
    rows = card_rows(
        ctx,
        party.id,
        (
            ("cusedit", texts_es.CARD_EDIT),
            ("cusemails", texts_es.EMAILS),
            ("cusreps", texts_es.REPRESENTATIVE),
        ),
    )
    hide = hide_row(ctx, "cushide", party.id, ctx.texts[texts_es.HIDE_CUSTOMER], party.hidden_at)
    if hide is not None:
        rows.append(hide)
    history = history_row(ctx, party.kind, party.id)
    if history is not None:
        rows.append(history)
    rows.append(back(ctx, ids.button_id("customers")))
    await show(
        ctx,
        "CA-157",
        rows,
        record=party.short_name,
        name=clip(party.short_name.upper()),
        country=party.country or texts_es.FORMATS["empty"],
        tax=_tax_clause(party),
        address=clip(party.address or texts_es.FORMATS["empty"]),
        currency=party.currency,
        emails=clip(", ".join(party.emails)) or texts_es.FORMATS["empty"],
        reps=await _reps_line(ctx, party.id),
    )


def _tax_clause(party: parties.Party) -> str:
    if party.tax_id is None:
        return ""
    label = texts_es.TAX_LABELS["nif" if party.country == texts_es.NIF_COUNTRY else "vat"]
    return texts_es.FORMATS["tax_clause"].format(label=label, tax_id=party.tax_id)


async def _reps_line(ctx: CatalogContext, party_id: int) -> str:
    linked = set(await parties.reps(ctx.conn, party_id))
    names = [p.display_name for p in await list_people(ctx.conn) if p.profile_id in linked]
    return clip(", ".join(names)) or texts_es.FORMATS["empty"]


async def _saved(ctx: CatalogContext, party_id: int) -> None:
    party = await _customer(ctx, party_id)
    if party is None:
        raise LookupError(f"no customer {party_id} after saving it")
    await show(ctx, "CA-121", record=party.short_name)
    await _show_card(ctx, party)


# --- Editing, emails and representatives -------------------------------------------------


@screen("cusedit", "edit_customer")
async def _edit_menu(ctx: CatalogContext, msg: InboundMessage, arg: str) -> None:
    party = await _pressed_customer(ctx, msg, arg)
    if party is None:
        return
    rows = [
        button(ids.button_id("cusfield", name, party.id), ctx.texts[title])
        for name, title in texts_es.CUSTOMER_FIELDS.items()
    ]
    rows.append(back(ctx, ids.button_id("customer", record=party.id)))
    await _ask(ctx, "cus_edit", "CA-149", party.id, {}, rows)


@step("cus_edit", "edit_customer")
async def _typed_on_edit_menu(ctx: CatalogContext, msg: InboundMessage, _text: str) -> None:
    record = None if ctx.focus is None else ctx.focus.state.get("record")
    await _edit_menu(ctx, msg, str(record))


@screen("cusfield", "edit_customer")
async def _edit_field(ctx: CatalogContext, msg: InboundMessage, arg: str) -> None:
    name, _, number = arg.partition("_")
    party = await _pressed_customer(ctx, msg, number)
    if party is None:
        return
    if name not in _FIELDS:
        await _show_card(ctx, party)
        return
    await _ask_field(ctx, name, party.id, {})


@screen("cusemails", "edit_customer")
async def _emails(ctx: CatalogContext, msg: InboundMessage, arg: str) -> None:
    party = await _pressed_customer(ctx, msg, arg)
    if party is None:
        return
    # Typing on the list goes back to the card.
    await ctx.set_focus("cus_card", focus_state("customer", record=party.id))
    rows = [
        button(ids.button_id("cusaddemail", record=party.id), ctx.texts[texts_es.ADD_EMAIL]),
    ]
    if party.emails:
        remove = ids.button_id("cusdelpick", record=party.id)
        rows.append(button(remove, ctx.texts[texts_es.REMOVE]))
    rows.append(back(ctx, ids.button_id("customer", record=party.id)))
    lines = [clip(email) for email in party.emails[:_LISTED]] or [ctx.texts[texts_es.PIECES["no_emails"]]]
    await show(ctx, "CA-158", rows, record=party.short_name, lines="\n".join(lines))


@screen("cusaddemail", "edit_customer")
async def _add_email(ctx: CatalogContext, msg: InboundMessage, arg: str) -> None:
    party = await _pressed_customer(ctx, msg, arg)
    if party is not None:
        await _ask(ctx, "cus_email", "CA-159", party.id, {})


@step("cus_email", "add_customer")
async def _typed_email(ctx: CatalogContext, msg: InboundMessage, text: str) -> None:
    asked = await _question_at(ctx, msg, "cus_email")
    if asked is None:
        return
    party = await _customer(ctx, asked[0])
    if party is None:
        await ctx.open("customers", msg)
        return
    email = email_of(text)
    if email is None:
        await _ask(ctx, "cus_email", "CA-123", party.id, {})
        return
    await parties.add_email(ctx.conn, party.id, email, actor=ctx.person, now=ctx.now)
    await _saved(ctx, party.id)


async def _ask_which_email(ctx: CatalogContext, party: parties.Party) -> None:
    # A press names a row by its place, so the draft keeps what was on it.
    draft = stamped({"shown": list(party.emails[:_LISTED])})
    # The description keeps the address in sight when the title cuts it.
    rows = [
        button(choice_id("cusdel", str(place), draft), email).model_copy(
            update={"description": email[:BUTTON_DESCRIPTION_MAX]}
        )
        for place, email in enumerate(draft["shown"])
    ]
    rows.append(back(ctx, ids.button_id("cusemails", record=party.id)))
    await _ask(ctx, "cus_delete", "CA-576", party.id, draft, rows)


@screen("cusdelpick", "edit_customer")
async def _pick_email(ctx: CatalogContext, msg: InboundMessage, arg: str) -> None:
    party = await _pressed_customer(ctx, msg, arg)
    if party is not None:
        await _ask_which_email(ctx, party)


@screen("cusdel", "edit_customer")
async def _remove_email(ctx: CatalogContext, msg: InboundMessage, arg: str) -> None:
    asked = await _question_at(ctx, msg, "cus_delete")
    if asked is None:
        return
    party = await _customer(ctx, asked[0])
    if party is None:
        await ctx.open("customers", msg)
        return
    choice = choice_of(arg, asked[1])
    shown = asked[1]["shown"]
    if choice is None or not choice.isdecimal() or int(choice) >= len(shown):
        await _ask_which_email(ctx, party)
        return
    email = shown[int(choice)]
    if await parties.remove_email(ctx.conn, party.id, email, actor=ctx.person, now=ctx.now):
        await show(ctx, "CA-577", email=clip(email))
    party = await _customer(ctx, party.id)
    if party is not None:
        await _show_card(ctx, party)


@step("cus_delete", "edit_customer")
async def _typed_on_email_pick(ctx: CatalogContext, msg: InboundMessage, _text: str) -> None:
    asked = await _question_at(ctx, msg, "cus_delete")
    if asked is not None:
        party = await _customer(ctx, asked[0])
        if party is not None:
            await _ask_which_email(ctx, party)


@screen("cusreps", "edit_customer")
async def _representatives(ctx: CatalogContext, msg: InboundMessage, arg: str) -> None:
    party = await _pressed_customer(ctx, msg, arg)
    if party is None:
        return
    draft = {"marked": await parties.reps(ctx.conn, party.id)}
    await _show_people(ctx, party.id, draft, page=0)


async def _show_people(ctx: CatalogContext, party_id: int, draft: dict[str, Any], *, page: int) -> None:
    """Show a page of toggles over the active people (A4)."""
    people = await list_people(ctx.conn)
    if page * _PEOPLE_ROWS >= len(people):
        page = 0
    shown = people[page * _PEOPLE_ROWS : (page + 1) * _PEOPLE_ROWS]
    # A press names a row by its place, so the draft keeps who was on it.
    draft = stamped({**draft, "shown": [person.profile_id for person in shown], "page": page})
    rows = []
    for place, person in enumerate(shown):
        marked = person.profile_id in draft["marked"]
        title = texts_es.MARKED.format(name=person.display_name) if marked else person.display_name
        rows.append(button(choice_id("cusrep", f"toggle{page}x{place}", draft), title))
    turns = page_turns(
        page,
        len(people) > (page + 1) * _PEOPLE_ROWS,
        button(choice_id("cusrep", f"page{page + 1}", draft), ctx.texts[texts_es.MORE]),
        button(choice_id("cusrep", "page0", draft), ctx.texts[texts_es.BACK]),
    )
    rows.extend(turns)
    rows.append(button(choice_id("cusrep", "done", draft), ctx.texts[texts_es.DONE]))
    await _ask(ctx, "cus_reps", "CA-160", party_id, draft, rows)


@screen("cusrep", "edit_customer")
async def _person_press(ctx: CatalogContext, msg: InboundMessage, arg: str) -> None:
    asked = await _question_at(ctx, msg, "cus_reps")
    if asked is None:
        return
    party_id, draft = asked
    if party_id is None:
        await ctx.open("customers", msg)
        return
    choice = choice_of(arg, draft)
    if choice == "done":
        await parties.set_reps(ctx.conn, party_id, draft["marked"], actor=ctx.person, now=ctx.now)
        await _saved(ctx, party_id)
        return
    page = draft["page"]
    paged = _PAGE.fullmatch(choice or "")
    toggled = _TOGGLE.fullmatch(choice or "")
    if paged:
        page = int(paged[1])
    elif toggled and int(toggled[1]) == page and int(toggled[2]) < len(draft["shown"]):
        draft = {**draft, "marked": sorted(set(draft["marked"]) ^ {draft["shown"][int(toggled[2])]})}
    await _show_people(ctx, party_id, draft, page=page)


@step("cus_reps", "edit_customer")
async def _typed_on_people(ctx: CatalogContext, msg: InboundMessage, _text: str) -> None:
    await _person_press(ctx, msg, "")
