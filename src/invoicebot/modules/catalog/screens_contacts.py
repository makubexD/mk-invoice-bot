"""A supplier's contacts and branches (R-C9).

A new one lives in the focus draft until its last answer, which saves it with its audit row.
"""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from typing import Any, Final

from invoicebot.channels.base import Button, InboundMessage
from invoicebot.modules.catalog import ids, parties, texts_es
from invoicebot.modules.catalog.back import REASK, ask_at, back_row
from invoicebot.modules.catalog.choices import choice_id, choice_of, stamped
from invoicebot.modules.catalog.handler import CatalogContext, focus_state, screen, step
from invoicebot.modules.catalog.rights import allowed, require
from invoicebot.modules.catalog.screens_suppliers import (
    branch_title,
    contact_title,
    email_of,
    question_at,
    supplier_of,
    tell_current,
)
from invoicebot.modules.catalog.view import back, button, clip, show

_NAME_MAX: Final = 40
_ADDRESS_MAX: Final = 200
_PHONE_SEPARATORS: Final = re.compile(r"[ -]")
_PHONE: Final = re.compile(r"[0-9]{6,15}")
# shortcut: only the oldest lines are listed, so the message stays under 1024 characters;
# page the list if a supplier ever has more.
_LISTED: Final = 8
#: The last row of the role buttons; the others are ``texts_es.CONTACT_ROLES``.
_OTHER_ROLE: Final = "otro"
_NO_ROLE: Final = "sincargo"
#: What a role button's id carries instead of its shown title, in the order of ``texts_es.CONTACT_ROLES``.
_ROLE_KEYS: Final = ("sales", "dispatch")
_ROLES: Final = dict(zip(_ROLE_KEYS, texts_es.CONTACT_ROLES, strict=True))
#: The text id of the open question, for "Volver" to ask it again (R-K46).
_PROMPT: Final = "prompt"


def _list_of(focus_step: str) -> str:
    """Return the list screen a contact's or branch's first "Volver" opens (R-K46)."""
    return "contacts" if focus_step.startswith("con_") else "branches"


def _question_state(
    party: parties.Party, draft: dict[str, Any] | None, focus_step: str, prompt: str
) -> dict[str, Any]:
    """Return the state of one contact or branch question, with its target (R-K46)."""
    return {
        **focus_state("supplier", record=party.id, draft=draft),
        "field": focus_step,
        _PROMPT: prompt,
        "target": [_list_of(focus_step), party.id],
    }


async def ask(
    ctx: CatalogContext,
    focus_step: str,
    text_id: str,
    party: parties.Party,
    draft: dict[str, Any] | None = None,
    rows: Sequence[Button] = (),
) -> None:
    """Ask one contact or branch question, with "Volver" last and the flow kept (R-C9, R-K46)."""
    await ask_at(ctx, focus_step, _question_state(party, draft, focus_step, text_id))
    await show(ctx, text_id, [*rows, back_row(ctx)], record=party.short_name)


def parse_reach(text: str) -> tuple[str | None, str | None] | None:
    """Return the email and phone of a reply that has either or both, or None when it has more.

    A channel turns line breaks into spaces (R-12.8), so the email is the word with "@" and
    all the other words together are the phone. "no" stands for neither.
    """
    words = [word for word in text.split() if word.lower() != texts_es.NO_ANSWER]
    emails = [word for word in words if "@" in word]
    rest = "".join(word for word in words if "@" not in word)
    phone = _PHONE_SEPARATORS.sub("", rest).removeprefix("+")
    if not text.strip() or len(emails) > 1:
        return None
    if emails and email_of(emails[0]) is None:
        return None
    if rest and _PHONE.fullmatch(phone) is None:
        return None
    return (emails[0] if emails else None, phone if rest else None)


async def pressed_supplier(ctx: CatalogContext, msg: InboundMessage, arg: str) -> parties.Party | None:
    """Return the supplier a row names; else open the list and return None."""
    party = await supplier_of(ctx, int(arg) if arg.isdecimal() else None)
    if party is None:
        await ctx.open("suppliers", msg)
    return party


async def _show_sublist(
    ctx: CatalogContext, party: parties.Party, text_id: str, lines: Sequence[str], actions: Sequence[Button]
) -> None:
    # Typing on a sub-list goes back to the card.
    await ctx.set_focus("sup_card", focus_state("supplier", record=party.id))
    await show(
        ctx,
        text_id,
        [*actions, back(ctx, ids.button_id("supplier", record=party.id))],
        record=party.short_name,
        lines="\n".join(clip(line) for line in lines[:_LISTED]),
    )


def _sublist_actions(
    ctx: CatalogContext, party: parties.Party, new: str, new_title: str, picker: str | None
) -> list[Button]:
    """Return "add", and "Editar o quitar" for who may do either when there is a row to pick."""
    actions = [button(ids.button_id(new, record=party.id), new_title)]
    if picker and (allowed(ctx.areas, "edit_supplier") or allowed(ctx.areas, "hide")):
        actions.append(button(ids.button_id(picker, record=party.id), ctx.texts[texts_es.EDIT_OR_REMOVE]))
    return actions


# --- Contacts ----------------------------------------------------------------------------


@screen("contacts", "view_suppliers")
async def _contacts(ctx: CatalogContext, msg: InboundMessage, arg: str) -> None:
    party = await pressed_supplier(ctx, msg, arg)
    if party is not None:
        await show_contacts(ctx, party)


async def show_contacts(ctx: CatalogContext, party: parties.Party) -> None:
    """Show a supplier's contacts and what can be done with them."""
    lines = [contact_line(contact) for contact in await parties.contacts(ctx.conn, party.id)]
    picker = "conlist" if lines else None
    actions = _sublist_actions(ctx, party, "newcontact", ctx.texts[texts_es.ADD_CONTACT], picker)
    await _show_sublist(ctx, party, "CA-130", lines or [ctx.texts[texts_es.PIECES["no_contacts"]]], actions)


def contact_line(contact: parties.Contact) -> str:
    """Return a contact's title with whatever reaches them."""
    parts = (contact_title(contact), contact.email, contact.phone)
    return texts_es.FORMATS["detail_separator"].join(part for part in parts if part)


@screen("newcontact", "add_contact")
async def _new_contact(ctx: CatalogContext, msg: InboundMessage, arg: str) -> None:
    party = await pressed_supplier(ctx, msg, arg)
    if party is not None:
        await ask(ctx, "con_name", "CA-131", party, stamped({}))


@step("con_name", "add_contact")
async def _contact_name(ctx: CatalogContext, msg: InboundMessage, text: str) -> None:
    asked = await question_at(ctx, msg, "con_name")
    if asked is None:
        return
    party, draft = asked
    if not 1 <= len(text) <= _NAME_MAX:
        await ask(ctx, "con_name", "CA-131", party, draft)
        return
    await _ask_role(ctx, party, {**draft, "name": text})


async def _ask_role(ctx: CatalogContext, party: parties.Party, draft: dict[str, Any]) -> None:
    draft = stamped(draft)
    rows = [button(choice_id("conrole", key, draft), role) for key, role in _ROLES.items()]
    rows.append(button(choice_id("conrole", _OTHER_ROLE, draft), ctx.texts[texts_es.OTHER]))
    rows.append(button(choice_id("conrole", _NO_ROLE, draft), ctx.texts[texts_es.NO_ROLE]))
    await ask(ctx, "con_role", "CA-132", party, draft, rows)


@screen("conrole", "add_contact")
async def _picked_role(ctx: CatalogContext, msg: InboundMessage, arg: str) -> None:
    asked = await question_at(ctx, msg, "con_role")
    if asked is None:
        return
    party, draft = asked
    choice = choice_of(arg, draft)
    role = _ROLES.get(choice) if choice is not None else None
    if role is not None:
        await _ask_reach(ctx, party, {**draft, "role": role}, "CA-134")
    elif choice == _NO_ROLE:
        await _ask_reach(ctx, party, {**draft, "role": None}, "CA-134")
    elif choice == _OTHER_ROLE:
        await ask(ctx, "con_role_typed", "CA-133", party, draft)
    else:
        await _ask_role(ctx, party, draft)


@step("con_role", "add_contact")
async def _typed_on_roles(ctx: CatalogContext, msg: InboundMessage, _text: str) -> None:
    await _picked_role(ctx, msg, "")


@step("con_role_typed", "add_contact")
async def _typed_role(ctx: CatalogContext, msg: InboundMessage, text: str) -> None:
    asked = await question_at(ctx, msg, "con_role_typed")
    if asked is None:
        return
    party, draft = asked
    if not 1 <= len(text) <= _NAME_MAX:
        await ask(ctx, "con_role_typed", "CA-133", party, draft)
        return
    role = None if text.lower() == texts_es.NO_ANSWER else text
    await _ask_reach(ctx, party, {**draft, "role": role}, "CA-134")


async def _ask_reach(ctx: CatalogContext, party: parties.Party, draft: dict[str, Any], text_id: str) -> None:
    """Ask for the email and phone, after what an edited contact has now."""
    await tell_current(ctx, party, draft.get("current"))
    await ask(ctx, "con_reach", text_id, party, draft)


@step("con_reach", "add_contact")
async def _reach(ctx: CatalogContext, msg: InboundMessage, text: str) -> None:
    asked = await question_at(ctx, msg, "con_reach")
    if asked is None:
        return
    party, draft = asked
    reach = parse_reach(text)
    if reach is None:
        await _ask_reach(ctx, party, draft, "CA-135")
        return
    contact = parties.NewContact(draft["name"], draft["role"], *reach)
    if "contact_id" in draft:
        await _save_edit(ctx, party, draft["contact_id"], contact)
    else:
        await parties.add_contact(ctx.conn, party.id, contact, actor=ctx.person, now=ctx.now)
        if contact.role is None:
            await show(ctx, "CA-575", record=party.short_name, name=draft["name"])
        else:
            role = contact.role.lower()
            await show(ctx, "CA-136", record=party.short_name, name=draft["name"], role=role)
    await show_contacts(ctx, party)


async def _save_edit(
    ctx: CatalogContext, party: parties.Party, contact_id: int, contact: parties.NewContact
) -> None:
    """Store an edited contact, unless it was removed while its questions were asked."""
    require(ctx.areas, "edit_supplier")
    try:
        await parties.update_contact(ctx.conn, party.id, contact_id, contact, actor=ctx.person, now=ctx.now)
    except LookupError:
        await show(ctx, "CA-225", record=party.short_name)
        return
    await show(ctx, "CA-121", record=party.short_name)


# --- Branches ----------------------------------------------------------------------------


@screen("branches", "view_suppliers")
async def _branches(ctx: CatalogContext, msg: InboundMessage, arg: str) -> None:
    party = await pressed_supplier(ctx, msg, arg)
    if party is not None:
        await show_branches(ctx, party)


async def show_branches(ctx: CatalogContext, party: parties.Party) -> None:
    """Show a supplier's branches and what can be done with them."""
    lines = [branch_line(ctx.texts, branch) for branch in await parties.branches(ctx.conn, party.id)]
    actions = _sublist_actions(
        ctx, party, "newbranch", ctx.texts[texts_es.ADD_BRANCH], "brlist" if lines else None
    )
    await _show_sublist(ctx, party, "CA-137", lines or [ctx.texts[texts_es.PIECES["no_branches"]]], actions)


def branch_line(texts: Mapping[str, str], branch: parties.Branch) -> str:
    """Return a branch's title with its services."""
    parts = (branch_title(texts, branch), ", ".join(branch.services))
    return texts_es.FORMATS["detail_separator"].join(part for part in parts if part)


@screen("newbranch", "add_branch")
async def _new_branch(ctx: CatalogContext, msg: InboundMessage, arg: str) -> None:
    party = await pressed_supplier(ctx, msg, arg)
    if party is not None:
        await ask(ctx, "br_name", "CA-138", party, stamped({}))


@step("br_name", "add_branch")
async def _branch_name(ctx: CatalogContext, msg: InboundMessage, text: str) -> None:
    asked = await question_at(ctx, msg, "br_name")
    if asked is None:
        return
    party, draft = asked
    if not 1 <= len(text) <= _NAME_MAX:
        await ask(ctx, "br_name", "CA-138", party, draft)
        return
    await _ask_address(ctx, party, {**draft, "name": text})


async def _ask_address(ctx: CatalogContext, party: parties.Party, draft: dict[str, Any]) -> None:
    """Ask for the address, after what an edited branch has now."""
    await tell_current(ctx, party, draft.get("current"))
    await ask(ctx, "br_address", "CA-139", party, draft)


@step("br_address", "add_branch")
async def _branch_address(ctx: CatalogContext, msg: InboundMessage, text: str) -> None:
    asked = await question_at(ctx, msg, "br_address")
    if asked is None:
        return
    party, draft = asked
    if not 1 <= len(text) <= _ADDRESS_MAX:
        await _ask_address(ctx, party, draft)
        return
    address = None if text.lower() == texts_es.NO_ANSWER else text
    # An edit starts with the branch's services marked; a new one with none.
    await _ask_services(ctx, party, {"services": [], **draft, "address": address})


async def _ask_services(ctx: CatalogContext, party: parties.Party, draft: dict[str, Any]) -> None:
    draft = stamped(draft)
    rows = []
    for number, service in enumerate(texts_es.BRANCH_SERVICES):
        marked = service in draft["services"]
        title = texts_es.MARKED.format(name=service) if marked else service
        rows.append(button(choice_id("brsvc", f"toggle{number}", draft), title))
    rows.append(button(choice_id("brsvc", "done", draft), ctx.texts[texts_es.DONE]))
    await ask(ctx, "br_services", "CA-140", party, draft, rows)


@screen("brsvc", "add_branch")
async def _service_press(ctx: CatalogContext, msg: InboundMessage, arg: str) -> None:
    asked = await question_at(ctx, msg, "br_services")
    if asked is None:
        return
    party, draft = asked
    choice = choice_of(arg, draft)
    if choice == "done":
        await _ask_anexo(ctx, party, draft)
        return
    number = (choice or "").removeprefix("toggle")
    if number.isdecimal() and int(number) < len(texts_es.BRANCH_SERVICES):
        marked = set(draft["services"]) ^ {texts_es.BRANCH_SERVICES[int(number)]}
        draft = {**draft, "services": [s for s in texts_es.BRANCH_SERVICES if s in marked]}
    await _ask_services(ctx, party, draft)


@step("br_services", "add_branch")
async def _typed_on_services(ctx: CatalogContext, msg: InboundMessage, _text: str) -> None:
    await _service_press(ctx, msg, "")


async def _ask_anexo(ctx: CatalogContext, party: parties.Party, draft: dict[str, Any]) -> None:
    """Ask which of the company's own establishments the branch is (R-C9)."""
    offered = ctx.catalog.settings.company_anexos
    if not offered:
        await _save_branch(ctx, party, draft, anexo=draft.get("anexo"))
        return
    await _show_anexos(ctx, party, {**draft, "anexos": [[anexo.code, anexo.address] for anexo in offered]})


async def _show_anexos(ctx: CatalogContext, party: parties.Party, draft: dict[str, Any]) -> None:
    # The draft keeps the setting's list the buttons were built from.
    lines = [
        texts_es.FORMATS["anexo_line"].format(code=code, address=address) for code, address in draft["anexos"]
    ]
    # An edit marks the branch's anexo, or offers to keep it when the list does not hold it.
    kept = draft.get("anexo")
    rows = [
        button(choice_id("branexo", code, draft), texts_es.MARKED.format(name=line) if code == kept else line)
        for (code, _), line in zip(draft["anexos"], lines, strict=True)
    ]
    if kept is not None and all(code != kept for code, _ in draft["anexos"]):
        rows.append(
            button(choice_id("branexo", "keep", draft), ctx.texts[texts_es.KEEP_ANEXO].format(code=kept))
        )
    rows.append(button(choice_id("branexo", "none", draft), ctx.texts[texts_es.NO_BRANCH_ANEXO]))
    await ask_at(ctx, "br_anexo", _question_state(party, draft, "br_anexo", "CA-141"))
    rows.append(back_row(ctx))
    await show(ctx, "CA-141", rows, record=party.short_name, lines="\n".join(clip(line) for line in lines))


@screen("branexo", "add_branch")
async def _picked_anexo(ctx: CatalogContext, msg: InboundMessage, arg: str) -> None:
    asked = await question_at(ctx, msg, "br_anexo")
    if asked is None:
        return
    party, draft = asked
    choice = choice_of(arg, draft)
    if choice == "none":
        await _save_branch(ctx, party, draft, anexo=None)
    elif choice == "keep" and draft.get("anexo") is not None:
        await _save_branch(ctx, party, draft, anexo=draft["anexo"])
    elif choice in {code for code, _ in draft["anexos"]}:
        await _save_branch(ctx, party, draft, anexo=choice)
    else:
        await _show_anexos(ctx, party, draft)


@step("br_anexo", "add_branch")
async def _typed_on_anexos(ctx: CatalogContext, msg: InboundMessage, _text: str) -> None:
    await _picked_anexo(ctx, msg, "")


async def _save_branch(
    ctx: CatalogContext, party: parties.Party, draft: dict[str, Any], *, anexo: str | None
) -> None:
    branch = parties.NewBranch(draft["name"], draft["address"], draft["services"], anexo)
    if "branch_id" in draft:
        await _save_branch_edit(ctx, party, draft["branch_id"], branch)
    else:
        await parties.add_branch(ctx.conn, party.id, branch, actor=ctx.person, now=ctx.now)
        await show(ctx, "CA-143", record=party.short_name, name=branch.name)
    await show_branches(ctx, party)


async def _save_branch_edit(
    ctx: CatalogContext, party: parties.Party, branch_id: int, branch: parties.NewBranch
) -> None:
    """Store an edited branch, unless it was removed while its questions were asked."""
    require(ctx.areas, "edit_supplier")
    try:
        await parties.update_branch(ctx.conn, party.id, branch_id, branch, actor=ctx.person, now=ctx.now)
    except LookupError:
        await show(ctx, "CA-225", record=party.short_name)
        return
    await show(ctx, "CA-121", record=party.short_name)


def _reask_draft(state: Mapping[str, Any]) -> dict[str, Any]:
    """Return the draft of a re-asked contact or branch question."""
    draft = state.get("draft")
    return dict(draft) if isinstance(draft, Mapping) else {}


async def _reask_party(
    ctx: CatalogContext, msg: InboundMessage, state: Mapping[str, Any]
) -> tuple[parties.Party, dict[str, Any]] | None:
    """Re-read the question's supplier; show the suppliers list when it is hidden or gone (R-K46)."""
    record = state.get("record")
    party = await supplier_of(ctx, record if isinstance(record, int) else None)
    if party is None or party.hidden_at is not None:
        await ctx.open("suppliers", msg)
        return None
    return party, _reask_draft(state)


async def _reask_contact(
    ctx: CatalogContext, msg: InboundMessage, state: Mapping[str, Any]
) -> tuple[parties.Party, dict[str, Any]] | None:
    """Re-check the right and re-read the supplier and contact for "Volver" (R-K46)."""
    draft = state.get("draft")
    require(ctx.areas, "add_contact")
    if isinstance(draft, Mapping) and "contact_id" in draft:
        require(ctx.areas, "edit_supplier")
    found = await _reask_party(ctx, msg, state)
    if found is None:
        return None
    party, asked = found
    contact_id = asked.get("contact_id")
    if contact_id is not None:
        listed = await parties.contacts(ctx.conn, party.id)
        if all(contact.id != contact_id for contact in listed):
            await ctx.open("contacts", msg, str(party.id))
            return None
    return party, asked


async def _reask_contact_name(ctx: CatalogContext, msg: InboundMessage, state: dict[str, Any]) -> None:
    """Ask the contact's name again for "Volver" (R-K46)."""
    found = await _reask_contact(ctx, msg, state)
    if found is not None:
        party, draft = found
        await ask(ctx, "con_name", "CA-131", party, draft)


async def _reask_contact_role(ctx: CatalogContext, msg: InboundMessage, state: dict[str, Any]) -> None:
    """Ask the contact's role again for "Volver" (R-K46)."""
    found = await _reask_contact(ctx, msg, state)
    if found is not None:
        party, draft = found
        await _ask_role(ctx, party, draft)


async def _reask_contact_role_typed(ctx: CatalogContext, msg: InboundMessage, state: dict[str, Any]) -> None:
    """Ask for the contact's typed role again for "Volver" (R-K46)."""
    found = await _reask_contact(ctx, msg, state)
    if found is not None:
        party, draft = found
        await ask(ctx, "con_role_typed", "CA-133", party, draft)


async def _reask_contact_reach(ctx: CatalogContext, msg: InboundMessage, state: dict[str, Any]) -> None:
    """Ask for the contact's email and phone again for "Volver" (R-K46)."""
    found = await _reask_contact(ctx, msg, state)
    if found is not None:
        party, draft = found
        text_id = "CA-135" if state.get(_PROMPT) == "CA-135" else "CA-134"
        await _ask_reach(ctx, party, draft, text_id)


async def _reask_branch(
    ctx: CatalogContext, msg: InboundMessage, state: Mapping[str, Any]
) -> tuple[parties.Party, dict[str, Any]] | None:
    """Re-check the right and re-read the supplier and branch for "Volver" (R-K46)."""
    draft = state.get("draft")
    require(ctx.areas, "add_branch")
    if isinstance(draft, Mapping) and "branch_id" in draft:
        require(ctx.areas, "edit_supplier")
    found = await _reask_party(ctx, msg, state)
    if found is None:
        return None
    party, asked = found
    branch_id = asked.get("branch_id")
    if branch_id is not None:
        listed = await parties.branches(ctx.conn, party.id)
        if all(branch.id != branch_id for branch in listed):
            await ctx.open("branches", msg, str(party.id))
            return None
    return party, asked


async def _reask_branch_name(ctx: CatalogContext, msg: InboundMessage, state: dict[str, Any]) -> None:
    """Ask the branch's name again for "Volver" (R-K46)."""
    found = await _reask_branch(ctx, msg, state)
    if found is not None:
        party, draft = found
        await ask(ctx, "br_name", "CA-138", party, draft)


async def _reask_branch_address(ctx: CatalogContext, msg: InboundMessage, state: dict[str, Any]) -> None:
    """Ask the branch's address again for "Volver" (R-K46)."""
    found = await _reask_branch(ctx, msg, state)
    if found is not None:
        party, draft = found
        await _ask_address(ctx, party, draft)


async def _reask_branch_services(ctx: CatalogContext, msg: InboundMessage, state: dict[str, Any]) -> None:
    """Ask the branch's services again for "Volver" (R-K46)."""
    found = await _reask_branch(ctx, msg, state)
    if found is not None:
        party, draft = found
        await _ask_services(ctx, party, draft)


async def _reask_branch_anexo(ctx: CatalogContext, msg: InboundMessage, state: dict[str, Any]) -> None:
    """Ask the branch's anexo again for "Volver" (R-K46)."""
    found = await _reask_branch(ctx, msg, state)
    if found is None:
        return
    party, draft = found
    if "anexos" not in draft:
        await ctx.open("branches", msg, str(party.id))
        return
    await _show_anexos(ctx, party, draft)


REASK["con_name"] = _reask_contact_name
REASK["con_role"] = _reask_contact_role
REASK["con_role_typed"] = _reask_contact_role_typed
REASK["con_reach"] = _reask_contact_reach
REASK["br_name"] = _reask_branch_name
REASK["br_address"] = _reask_branch_address
REASK["br_services"] = _reask_branch_services
REASK["br_anexo"] = _reask_branch_anexo
