"""The screens of "Fila pendiente": pick the hand-typed row, or two, that documents go to (R-G70, R-G71)."""

from __future__ import annotations

import hashlib
import re
from collections.abc import Sequence
from typing import Final

from invoicebot.channels.base import BUTTONS_LABEL_MAX_CHARS, Button, InboundMessage
from invoicebot.kernel.registry import AREA_TITLES, ModuleContext
from invoicebot.kernel.screens import page_turns
from invoicebot.kernel.storage import DriveItem, StorageUnavailable
from invoicebot.modules.expenses import api, drive, expenses, hand_rows, names, rights, screens_attach
from invoicebot.modules.expenses.format import cut
from invoicebot.modules.expenses.records import BookRow, Expense
from invoicebot.modules.expenses.screens import PREFIX, Seams, ask_at, button, screen, step
from invoicebot.modules.expenses.screens_actions import allowed_expense
from invoicebot.modules.expenses.screens_card import show_card
from invoicebot.modules.expenses.screens_new import PARTY_TAKEN, categories, find_payee
from invoicebot.modules.expenses.screens_proof import PAYEE_MAX, REASK, Draft, draft_of, new_draft
from invoicebot.modules.expenses.texts_es import PIECES

_PAGE: Final = 6
_QUERY_MAX: Final = 60
_OTHER_STEP: Final = "fila_otra"
_DESCRIPTION_MAX: Final = 72
#: ``<offset>`` of the list, ``<first row>_<offset>`` of the second pick; ids come from the channel.
_OFFSET_ARG = re.compile(r"([0-9]{1,6})")
_SECOND_ARG = re.compile(r"([0-9]{1,18})_([0-9]{1,6})")


def _title(row: BookRow) -> str:
    amount = row.out_pen if row.out_pen is not None else row.out_usd
    code = "PEN" if row.out_pen is not None else "USD"
    day = "" if row.row_date is None else row.row_date.strftime("%d/%m")
    return cut(f"{day} {names.money(amount, code)}" if amount is not None else day)


def _row_button(name: str, row: BookRow, value: str) -> Button:
    return Button(id=f"{PREFIX}{name}_{value}", title=_title(row), description=row.concept[:_DESCRIPTION_MAX])


async def _adoptable(ctx: ModuleContext) -> list[BookRow]:
    return [row for row in await expenses.hand_candidates(ctx.conn) if hand_rows.adoptable(row)]


async def _allowed(ctx: ModuleContext) -> bool:
    if rights.allowed(ctx.areas, "create", person=ctx.person):
        return True
    await ctx.reply("K-002", area=AREA_TITLES[rights.AREA])
    return False


async def _show(
    ctx: ModuleContext,
    rows: Sequence[BookRow],
    offset: int,
    *,
    screen_name: str,
    pick: str,
    two: bool = False,
) -> None:
    """GA-667 with a button per row; ``pick`` is the screen a row opens, ``screen_name`` the list's own."""
    other = button("handother", ctx.texts[PIECES["other_row"]])
    if not rows:
        await ctx.reply("GA-673", buttons=(other, button("home", ctx.texts[PIECES["back"]])))
        return
    page = rows[offset : offset + _PAGE]
    buttons = [_row_button(pick, row, str(row.id)) for row in page]
    turns = page_turns(
        offset,
        len(rows) > offset + _PAGE,
        button(f"{screen_name}_{offset + _PAGE}", ctx.texts[PIECES["more"]]),
        button(f"{screen_name}_0", ctx.texts[PIECES["back"]]),
    )
    menu = (button("home", ctx.texts[PIECES["back"]]),) if offset == 0 else ()
    pair = (button("handtwo_0", ctx.texts[PIECES["two_rows"]]),) if two and offset == 0 else ()
    more = (other,) if two and offset == 0 else ()
    await ctx.set_focus("home", {})
    await ctx.reply("GA-667", buttons=(*buttons, *turns, *menu, *pair, *more), n=len(rows))


@screen("hand")
async def _list(ctx: ModuleContext, _seams: Seams, _msg: InboundMessage, arg: str) -> None:
    """The rows waiting for their invoice, newest first, six to a page (R-G70)."""
    found = _OFFSET_ARG.fullmatch(arg or "0")
    if found is None or not await _allowed(ctx):
        return
    rows = await _adoptable(ctx)
    await _show(ctx, rows, int(found[1]), screen_name="hand", pick="handpick", two=True)


@screen("handtwo")
async def _first_of_two(ctx: ModuleContext, _seams: Seams, _msg: InboundMessage, arg: str) -> None:
    """ "Dos filas": the first row of the pair; the second is offered next (R-G73)."""
    found = _OFFSET_ARG.fullmatch(arg)
    if found is None or not await _allowed(ctx):
        return
    rows = await _adoptable(ctx)
    await _show(ctx, rows, int(found[1]), screen_name="handtwo", pick="handsec")


@screen("handsec")
async def _second_of_two(ctx: ModuleContext, seams: Seams, _msg: InboundMessage, arg: str) -> None:
    """GA-678: the rows of the same vendor and currency as the first (R-G73).

    ``arg`` is ``<first id>`` for the first page and ``<first id>_<offset>`` after it.
    """
    found = _SECOND_ARG.fullmatch(arg if "_" in arg else f"{arg}_0")
    if found is None or not await _allowed(ctx):
        return
    first, offset = int(found[1]), int(found[2])
    rows = await _adoptable(ctx)
    labels = list(seams.settings.folder_labels.values())
    chosen = next((row for row in rows if row.id == first), None)
    if chosen is None:
        await ctx.reply("GA-674", buttons=(button("hand_0", ctx.texts[PIECES["back"]]),))
        return
    same = [
        row
        for row in rows
        if row.id != first
        and hand_rows.payee_of(row, labels) == hand_rows.payee_of(chosen, labels)
        and (row.out_pen is None) == (chosen.out_pen is None)
        and row.sheet_code.casefold() == chosen.sheet_code.casefold()
    ]
    if not same:
        await ctx.reply("GA-688", buttons=(button("hand_0", ctx.texts[PIECES["back"]]),))
        return
    page = same[offset : offset + _PAGE]
    buttons = [_row_button("handpick", row, f"{first}-{row.id}") for row in page]
    turns = page_turns(
        offset,
        len(same) > offset + _PAGE,
        button(f"handsec_{first}_{offset + _PAGE}", ctx.texts[PIECES["more"]]),
        button(f"handsec_{first}_0", ctx.texts[PIECES["back"]]),
    )
    await ctx.reply("GA-678", buttons=(*buttons, *turns, button("hand_0", ctx.texts[PIECES["back"]])))


#: ``<id>[-<id>][p<vendor id>][_<category id>]``: the rows, the vendor the person named, the category asked.
_IDS_ARG = re.compile(r"([0-9]{1,18})(?:-([0-9]{1,18}))?(?:p([0-9]{1,18}))?(?:_([0-9]{1,18}))?")
_CATEGORY_PAGE_ARG = re.compile(r"([0-9]{1,18})(?:-([0-9]{1,18}))?(?:p([0-9]{1,18}))?_([0-9]{1,6})")
_VENDOR_STEP: Final = "fila_proveedor"
_FLOW: Final = "hand"
_EXPENSE_ARG = re.compile(r"([0-9]{1,18})")
_CATEGORY_PAGE: Final = 8
_DIGEST: Final = 6
_FILE_ARG = re.compile(r"([0-9]{1,18})_([0-9]{1,2})_([0-9a-f]{6})")


def _row_ids(found: re.Match[str]) -> list[int]:
    return [int(part) for part in found.group(1, 2) if part is not None]


def _ids_text(row_ids: Sequence[int], party_id: int | None = None) -> str:
    text = "-".join(str(row_id) for row_id in row_ids)
    return text if party_id is None else f"{text}p{party_id}"


async def _offered_category(ctx: ModuleContext, raw: str | None) -> int | None:
    """Return the category id a button carried when the picker offers it; else None, so it is asked again."""
    if raw is None:
        return None
    offered = {category_id for category_id, _name, _group in await categories(ctx)}
    return int(raw) if int(raw) in offered else None


@screen("handpick")
async def _picked(ctx: ModuleContext, seams: Seams, _msg: InboundMessage, arg: str) -> None:
    """Adopt the picked row or pair, then ask for the invoice (R-G71, GA-669).

    ``arg`` is ``<id>`` or ``<id>-<id>``, then ``p<vendor id>`` once the person named the vendor, then
    ``_<category id>`` once the category was asked.
    """
    found = _IDS_ARG.fullmatch(arg)
    if found is None or not await _allowed(ctx):
        return
    row_ids = _row_ids(found)
    party_id = None if found[3] is None else int(found[3])
    category = await _offered_category(ctx, found[4])
    rows = await expenses.rows_by_id(ctx.conn, row_ids)
    taken = {row.expense_id for row in rows if row.expense_id is not None}
    if len(taken) == 1 and len(rows) == len(row_ids) and all(row.expense_id in taken for row in rows):
        await show_card(ctx, taken.pop(), arg)  # a second tap changes nothing
        return
    await _adopt(ctx, seams, row_ids, party_id, category)


async def _adopt(
    ctx: ModuleContext, seams: Seams, row_ids: Sequence[int], party_id: int | None, category: int | None
) -> None:
    env = seams.env(ctx.timezone)
    try:
        adopted = await api.adopt_rows(
            ctx.conn,
            ctx.areas,
            env,
            person=ctx.person,
            row_ids=row_ids,
            category_id=category,
            party_id=party_id,
            now=ctx.now,
        )
    except api.NeedsCategory:
        await _ask_category(ctx, row_ids, party_id, 0)
        return
    except api.PayeeUnknown:
        await _ask_vendor(ctx, row_ids)
        return
    except expenses.NumberTaken:
        await ctx.reply("GA-677", buttons=(button("hand_0", ctx.texts[PIECES["back"]]),))
        return
    except api.NoAccount as refused:
        currency = ctx.texts[PIECES["soles" if refused.currency == "PEN" else "dollars"]]
        await ctx.reply(
            "GA-707",
            buttons=(button("hand_0", ctx.texts[PIECES["back"]]),),
            code=refused.sheet_code,
            currency=currency,
        )
        return
    except api.MixedAccounts:
        await ctx.reply("GA-708", buttons=(button("hand_0", ctx.texts[PIECES["back"]]),))
        return
    except (api.NotAdoptable, expenses.RowChanged):
        await ctx.reply("GA-674", buttons=(button("hand_0", ctx.texts[PIECES["back"]]),))
        return
    await _ask_invoice(ctx, seams, adopted)


async def _ask_vendor(ctx: ModuleContext, row_ids: Sequence[int]) -> None:
    """GA-668: no catalog vendor is the row's; the person names it, as "Nuevo gasto" asks (R-G71, E-D869)."""
    draft = {**new_draft(_FLOW), "rows": list(row_ids)}
    await ask_at(ctx, _VENDOR_STEP, draft)
    await ctx.reply("GA-668", buttons=(button("hand_0", ctx.texts[PIECES["back"]]),))


async def _reask_vendor(ctx: ModuleContext, _seams: Seams, draft: Draft) -> None:
    await _ask_vendor(ctx, draft["rows"])


REASK[_VENDOR_STEP] = _reask_vendor


@step(_VENDOR_STEP)
async def _vendor_typed(ctx: ModuleContext, seams: Seams, _msg: InboundMessage, text: str) -> None:
    """Search the catalog for the typed vendor, or add it, with the steps of "Nuevo gasto" (R-G5, E-D869)."""
    draft = draft_of(ctx)
    name = text[:PAYEE_MAX].strip()
    if not await _allowed(ctx):
        return
    if not name:
        await _ask_vendor(ctx, draft["rows"])
        return
    await find_payee(ctx, seams, {**draft, "payee": name})


async def _vendor_taken(ctx: ModuleContext, seams: Seams, draft: Draft) -> None:
    """The vendor is chosen or added: adopt the rows with it; its first category is asked next (E-D869)."""
    await ctx.close_focus()
    await _adopt(ctx, seams, draft["rows"], draft["party_id"], None)


PARTY_TAKEN[_FLOW] = _vendor_taken


async def _ask_invoice(ctx: ModuleContext, seams: Seams, adopted: api.Adopted) -> None:
    """GA-669 with the folder note and its buttons; a PDF sent now is the invoice."""
    expense = adopted.expense
    note_id = "GA-675" if adopted.folder_found else "GA-676"
    note = ctx.texts[note_id].format(folder=adopted.drive_name or expense.folder_name)
    await ctx.set_focus(screens_attach.ATTACH_STEP, screens_attach.invoice_state(expense))
    in_folder = adopted.folder_found and bool(await _folder_pdfs(seams, expense))
    folder = (button(f"handfolder_{expense.id}", ctx.texts[PIECES["folder_invoices"]]),) if in_folder else ()
    buttons = (
        *folder,
        button(f"noinv_{expense.id}", ctx.texts[PIECES["no_invoice"]]),
        button(f"attach_{expense.id}", ctx.texts[PIECES["attach"]]),
        button(f"handcancel_{expense.id}", ctx.texts[PIECES["cancel_adoption"]]),
        button("hand_0", ctx.texts[PIECES["back"]]),
    )
    await ctx.reply("GA-669", buttons=buttons, folder_note=note, record=expense.number)


async def _ask_category(ctx: ModuleContext, row_ids: Sequence[int], party_id: int | None, start: int) -> None:
    """GA-007: the vendor has no earlier expense, so the person picks the category (R-G71)."""
    found = await categories(ctx)
    ids = _ids_text(row_ids, party_id)
    rows = [
        Button(id=f"{PREFIX}handpick_{ids}_{category_id}", title=cut(name), description=group)
        for category_id, name, group in found[start : start + _CATEGORY_PAGE]
    ]
    turns = page_turns(
        start,
        len(found) > start + _CATEGORY_PAGE,
        button(f"handcat_{ids}_{start + _CATEGORY_PAGE}", ctx.texts[PIECES["more"]]),
        button(f"handcat_{ids}_0", ctx.texts[PIECES["back"]]),
    )
    root = (
        (button("hand_0", ctx.texts[PIECES["back"]]),) if start == 0 else ()
    )  # a page holds ten rows at most
    await ctx.reply("GA-007", buttons=(*rows, *turns, *root))


@screen("handcat")
async def _more_categories(ctx: ModuleContext, _seams: Seams, _msg: InboundMessage, arg: str) -> None:
    found = _CATEGORY_PAGE_ARG.fullmatch(arg)
    if found is None or not await _allowed(ctx):
        return
    party_id = None if found[3] is None else int(found[3])
    await _ask_category(ctx, _row_ids(found), party_id, int(found[4]))


@screen("handcancel")
async def _cancelled(ctx: ModuleContext, _seams: Seams, _msg: InboundMessage, arg: str) -> None:
    """Free the rows again while nothing is filed; after a filed document open the card (R-G71)."""
    found = _EXPENSE_ARG.fullmatch(arg)
    if found is None:
        return
    expense_id = int(found[1])
    try:
        await api.unadopt(ctx.conn, ctx.areas, person=ctx.person, expense_id=expense_id, now=ctx.now)
    except expenses.AlreadyFiled:
        await show_card(ctx, expense_id, arg)
        return
    except expenses.RowChanged:
        await ctx.reply("GA-674", buttons=(button("hand_0", ctx.texts[PIECES["back"]]),))
        return
    except rights.ExpensesDenied:
        await ctx.reply("K-002", area=AREA_TITLES[rights.AREA])
        return
    await _list(ctx, _seams, _msg, "0")


_KIND_PREFIX = re.compile(r"[A-Za-z]+_(?=[A-Z0-9]+-[0-9])")
_TITLE_ENDS: Final = 9


def file_title(name: str) -> str:
    """Return a listed file's button title: no extension, no bot kind prefix, the end kept when it is long."""
    stem = name.rsplit(".", 1)[0] if "." in name.strip(".") else name
    stem = _KIND_PREFIX.sub("", stem, count=1).strip() or name
    if len(stem) <= BUTTONS_LABEL_MAX_CHARS:
        return stem
    return f"{stem[:_TITLE_ENDS]}…{stem[-(BUTTONS_LABEL_MAX_CHARS - _TITLE_ENDS - 1) :]}"


async def _folder_pdfs(seams: Seams, expense: Expense) -> list[DriveItem]:
    """Return the PDFs in the expense's hand-made folder; none when Drive cannot be read now."""
    if expense.folder_id is None:
        return []
    try:
        return await drive.folder_invoices(seams.folders, expense.folder_id)
    except StorageUnavailable:
        return []


def _file_key(index: int, item: DriveItem) -> str:
    """Name a listed file by its place and a short digest of its Drive id, so a changed folder is noticed."""
    return f"{index}_{hashlib.sha1(item.id.encode(), usedforsecurity=False).hexdigest()[:_DIGEST]}"


@screen("handfolder")
async def _folder(ctx: ModuleContext, seams: Seams, _msg: InboundMessage, arg: str) -> None:
    """GA-670: the PDFs in the folder; the folder is read again each time (R-G71)."""
    found = _EXPENSE_ARG.fullmatch(arg)
    expense = None if found is None else await allowed_expense(ctx, int(found[1]), "change")
    if expense is None or not await _adopted_waiting(ctx, expense):
        return
    pdfs = await _folder_pdfs(seams, expense)
    if not pdfs:
        await ctx.reply("GA-011", buttons=(button(f"attach_{expense.id}", ctx.texts[PIECES["attach"]]),))
        return
    rows = [
        Button(id=f"{PREFIX}handfile_{expense.id}_{_file_key(i, item)}", title=file_title(item.name))
        for i, item in enumerate(pdfs)
    ]
    back = button("hand_0", ctx.texts[PIECES["back"]])
    await ctx.reply("GA-670", buttons=(*rows, back), folder=expense.folder_name)


async def _adopted_waiting(ctx: ModuleContext, expense: Expense) -> bool:
    """Say whether the expense is an adopted one still waiting for its invoice; else show its card."""
    if await expenses.is_adopted(ctx.conn, expense.id) and expense.invoice_state == "missing":
        return True
    await show_card(ctx, expense.id, expense.number)
    return False


@screen("handfile")
async def _file(ctx: ModuleContext, seams: Seams, msg: InboundMessage, arg: str) -> None:
    """Read the tapped PDF of the folder as the invoice; a file no longer there lists the folder again."""
    found = _FILE_ARG.fullmatch(arg)
    expense = None if found is None else await allowed_expense(ctx, int(found[1]), "change")
    if found is None or expense is None or not await _adopted_waiting(ctx, expense):
        return
    pdfs = await _folder_pdfs(seams, expense)
    index = int(found[2])
    if index >= len(pdfs) or _file_key(index, pdfs[index]) != f"{found[2]}_{found[3]}":
        await _folder(ctx, seams, msg, str(expense.id))
        return
    state = {**screens_attach.invoice_state(expense), "file": {screens_attach.DRIVE_FILE: pdfs[index].id}}
    await screens_attach.take(ctx, seams, state)


@screen("handother")
async def _ask_other(ctx: ModuleContext, _seams: Seams, _msg: InboundMessage, _arg: str) -> None:
    """GA-685: ask for a word of the row to find, also a row whose label already cites a document (R-G70)."""
    if not await _allowed(ctx):
        return
    await ctx.set_focus(_OTHER_STEP, {})
    await ctx.reply("GA-685", buttons=(button("hand_0", ctx.texts[PIECES["back"]]),))


@step(_OTHER_STEP)
async def _other_found(ctx: ModuleContext, _seams: Seams, _msg: InboundMessage, text: str) -> None:
    """List the rows holding the typed word, up to one page; the pick adopts one as any other (R-G70)."""
    query = text[:_QUERY_MAX].strip()
    if not query or not await _allowed(ctx):
        await ctx.reply("GA-685", buttons=(button("hand_0", ctx.texts[PIECES["back"]]),))
        return
    found = [
        row
        for row in await expenses.hand_search(ctx.conn, query)
        if hand_rows.adoptable(row, with_document=True)
    ][:_PAGE]
    back = button("hand_0", ctx.texts[PIECES["back"]])
    if not found:
        await ctx.reply("GA-686", buttons=(back,), text=query)
        return
    buttons = [_row_button("handpick", row, str(row.id)) for row in found]
    await ctx.reply("GA-687", buttons=(*buttons, back), text=query, n=len(found))
