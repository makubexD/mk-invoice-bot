"""Renumber one month's expense folders from 01 with no gaps (R-G8).

The owner's rule: each month's folders count from 01, as every other month does. A cancelled expense, or an
open trial one the person names, must not hold a number of the real month: it takes one from ``RETIRED_FROM``
up
(still unique, still its own row, audit trail and links). Folders made by hand keep their number and count as
taken. The act commits the database part once, then fixes Drive; each step reads where things are, so a run
that stopped midway is finished by running again. A preview writes nothing.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, replace
from datetime import datetime

from invoicebot.kernel.storage import FileGone
from invoicebot.modules.expenses import changes, drive, expenses, names
from invoicebot.modules.expenses.audit import audit_change
from invoicebot.modules.expenses.records import Document, Expense, ExpensesEnv, Tx

#: The audit action of a renumber.
ACTION = "expense_month_renumbered"
#: The month-level audit row: the numbers of the hand-made folders found (the month check reads it).
HAND_ACTION = "expense_month_hand_numbers"
#: Who the audit line names.
ACTOR = "month-renumber"
_PROOF_KIND = "payment_proof"
_PREFIX = re.compile(r"^\d{1,3}")


class RenumberRefused(Exception):
    """The month cannot be renumbered, with the reason for the person (nothing was written)."""


def month_subject(year: int, month: int) -> str:
    """Return the audit ``number`` that stands for a whole month."""
    return f"month-{year}-{month:02d}"


@dataclass(frozen=True)
class Step:
    """One expense's place in the renumbered month."""

    expense_id: int
    old_number: str
    number: str
    old_nn: int
    nn: int
    folder_name: str
    folder_id: str | None
    #: The name the Drive folder has now, None when the expense has no folder or it is gone.
    drive_name: str | None
    #: The name the Drive folder must have after the act.
    wanted_name: str
    retired: bool
    #: A cancelled expense whose Drive folder holds no file at all: it goes to the trash.
    empty_cancelled: bool
    #: The expense's state when the plan was read (``_renumber_db`` compares it under the month lock).
    state: str = ""
    #: The person named this expense in ``--retire`` (a cancelled one leaves on its own).
    named: bool = False

    @property
    def renames_drive(self) -> bool:
        """Say whether the Drive folder has another name than it must have."""
        return (
            self.folder_id is not None and self.drive_name is not None and self.drive_name != self.wanted_name
        )


@dataclass(frozen=True)
class RenumberPlan:
    """What a renumber does, or did: each new number, the hand-made numbers kept, the last number."""

    year: int
    month: int
    steps: tuple[Step, ...]
    #: Numbers of folders made by hand: they keep their number and count as taken.
    hand_nns: tuple[int, ...]
    #: The month's last live number after the act: the next expense takes the one above it.
    last_nn: int
    #: The month's counter is not at the last live number yet.
    last_nn_changed: bool
    #: Every expense of the month as read: id, number, state, adopted (compared again under the month lock).
    snapshot: tuple[tuple[int, int, str, bool], ...] = ()

    @property
    def changed(self) -> bool:
        """Say whether anything is left to do."""
        return self.last_nn_changed or any(
            s.old_nn != s.nn or s.renames_drive or s.empty_cancelled for s in self.steps
        )

    def lines(self) -> list[str]:
        """Return what the terminal shows for this plan, one line each."""
        out = [f"mes {self.year}-{self.month:02d}: siguiente numero {names.nn_text(self.last_nn + 1)}"]
        for step in self.steps:
            tag = " (retirado del conteo)" if step.retired else ""
            if step.old_nn != step.nn:
                out.append(f"{step.old_number} -> {step.number}{tag}")
            else:
                out.append(f"{step.number} sin cambio{tag}")
            if step.empty_cancelled:
                out.append(f"  carpeta vacia: {step.drive_name} va a la papelera")
            elif step.renames_drive:
                out.append(f"  carpeta: {step.drive_name} -> {step.wanted_name}")
        out.extend(f"carpeta hecha a mano {names.nn_text(n)}: conserva su numero" for n in self.hand_nns)
        return out


def _papers_complete(expense: Expense, documents: list[Document]) -> bool:
    """Say whether the invoice is in (or not needed) and a proof is filed: no pending mark can be true."""
    has_proof = any(d.kind == _PROOF_KIND and d.file_id for d in documents)
    return expense.invoice_state != "missing" and has_proof


def _wanted_name(expense: Expense, nn: int, drive_name: str | None, documents: list[Document]) -> str:
    """Return the Drive folder name the expense must have at number ``nn``.

    Only what is wrong changes: the number in front, and a pending mark once the papers are complete. A really
    pending folder keeps its name, and a name a person gave keeps its words.
    """
    base = f"{names.nn_text(nn)}_{names.short_name_of(expense.folder_name)}"
    complete = _papers_complete(expense, documents)
    if drive_name is None:
        return names.pending_folder_name(base) if expense.folder_suffixed and not complete else base
    prefixed = _PREFIX.match(drive_name)
    renumbered = names.nn_text(nn) + drive_name[prefixed.end() :] if prefixed else drive_name
    if complete and names.HAND_PENDING_MARK.search(drive_name):
        return base
    return renumbered


async def _month_expenses(tx: Tx, year: int, month: int) -> list[Expense]:
    async with tx() as conn:
        cur = await conn.execute(
            "SELECT id FROM expenses_expenses WHERE year = %s AND month = %s ORDER BY nn", (year, month)
        )
        ids = [int(row[0]) for row in await cur.fetchall()]
        found = [await expenses.get(conn, i) for i in ids]
    return [e for e in found if e is not None]


async def _documents(tx: Tx, expense_id: int) -> list[Document]:
    async with tx() as conn:
        return await expenses.documents(conn, expense_id)


async def _retired_earlier(tx: Tx, number: str, holder_id: int | None) -> bool | None:
    """Tell a re-run of the same command from a new request, for a number an earlier run retired.

    Only a number a person named in ``--retire`` counts; a cancelled expense leaving it does not.
    Return None when no run retired ``number``. Return True when the run did and nobody holds it now, or
    the one who holds it took it in that same run (the audit rows of one run share their time). Return False
    when another expense holds it: the request is about a different expense than the one the run retired.
    """
    async with tx() as conn:
        cur = await conn.execute(
            "SELECT "
            "EXISTS (SELECT 1 FROM k_audit r WHERE r.module = 'expenses' AND r.action = %(a)s "
            "AND r.detail->>'from' = %(n)s AND r.detail->>'named' = 'true'), "
            "EXISTS (SELECT 1 FROM k_audit r JOIN k_audit t ON t.at = r.at AND t.module = r.module "
            "AND t.action = r.action WHERE r.module = 'expenses' AND r.action = %(a)s "
            "AND r.detail->>'from' = %(n)s AND r.detail->>'named' = 'true' "
            "AND t.detail->>'to' = %(n)s AND t.detail->>'expense_id' = %(h)s)",
            {"a": ACTION, "n": number, "h": str(holder_id)},
        )
        row = await cur.fetchone()
    if row is None or not row[0]:
        return None
    return holder_id is None or bool(row[1])


async def _foreign_folders(tx: Tx, ids: list[str]) -> set[str]:
    """Return which of these Drive folders belong to an expense of any month."""
    if not ids:
        return set()
    async with tx() as conn:
        cur = await conn.execute("SELECT folder_id FROM expenses_expenses WHERE folder_id = ANY(%s)", (ids,))
        return {str(row[0]) for row in await cur.fetchall()}


async def _retiring(tx: Tx, everyone: list[Expense], retire: tuple[str, ...], label: str) -> set[int]:
    """Return the ids of the open trial expenses named in ``retire``.

    A number an earlier run retired is skipped when nobody holds it now or the one that holds it took it in
    that run (the same command run again), and refused when another expense holds it (a new request).
    """
    by_number = {e.number: e for e in everyone}
    retiring: set[int] = set()
    for number in retire:
        found = by_number.get(number)
        earlier = await _retired_earlier(tx, number, None if found is None else found.id)
        if earlier:
            continue
        if earlier is False:
            raise RenumberRefused(
                f"{number} was retired by an earlier run and another expense holds it now: "
                "it is a new request for another expense: nothing was written"
            )
        if found is None or found.state == "cancelled" or found.adopted or found.nn >= names.RETIRED_FROM:
            raise RenumberRefused(f"{number} is not an open expense of {label} that can be retired")
        retiring.add(found.id)
    return retiring


async def plan(tx: Tx, env: ExpensesEnv, year: int, month: int, retire: tuple[str, ...] = ()) -> RenumberPlan:
    """Say what renumbering the month does; write nothing (R-G8).

    ``retire`` names open trial expenses that must not hold a number of the real month; cancelled ones always
    leave it. A number a finished run already retired is skipped, so the same command can be run again.

    Raises:
        RenumberRefused: a number in ``retire`` is not an open, not adopted expense of the month; or a
            folder made by hand shares its number with an expense.
    """
    everyone = await _month_expenses(tx, year, month)
    leaving = {e.id for e in everyone if e.state == "cancelled"}
    named = await _retiring(tx, everyone, retire, f"{year}-{month:02d}")
    leaving |= named
    listing = await _drive_listing(env, year, month)
    known = {e.folder_id for e in everyone if e.folder_id} | await _foreign_folders(tx, list(listing))
    hand = {nn for fid, (nn, _) in listing.items() if fid not in known and nn < names.RETIRED_FROM}
    hand |= {e.nn for e in everyone if e.adopted and e.nn < names.RETIRED_FROM}
    held = {e.nn: e for e in everyone if e.nn < names.RETIRED_FROM and e.id not in leaving and not e.adopted}
    clash = sorted(set(held) & hand)
    if clash:
        raise RenumberRefused(
            f"a folder made by hand has the number {names.nn_text(clash[0])} of {held[clash[0]].number}: "
            "rename one of them first"
        )
    taken_high = {e.nn for e in everyone if e.nn >= names.RETIRED_FROM}
    next_high = names.RETIRED_FROM
    target = 1
    steps: list[Step] = []
    final_live = list(hand)
    for expense in everyone:
        retired = expense.id in leaving or expense.nn >= names.RETIRED_FROM
        if expense.adopted and not retired:
            continue
        if retired:
            if expense.nn >= names.RETIRED_FROM:
                nn = expense.nn
            else:
                while next_high in taken_high:
                    next_high += 1
                nn = next_high
                taken_high.add(nn)
        else:
            while target in hand:
                target += 1
            nn = target
            target += 1
            final_live.append(nn)
        docs = await _documents(tx, expense.id)
        steps.append(replace(_step(expense, nn, retired, docs, listing), named=expense.id in named))
    last = max(final_live, default=0)
    counter = await _last_nn(tx, year, month)
    empty = await _empty_folders(env, tuple(steps))
    checked = tuple(replace(s, empty_cancelled=s.folder_id in empty) for s in steps)
    snapshot = tuple((e.id, e.nn, e.state, e.adopted) for e in everyone)
    return RenumberPlan(year, month, checked, tuple(sorted(hand)), last, counter != last, snapshot)


def _step(
    expense: Expense,
    nn: int,
    retired: bool,
    documents: list[Document],
    listing: dict[str, tuple[int, str]],
) -> Step:
    found = listing.get(expense.folder_id or "")
    drive_name = None if found is None else found[1]
    wanted = _wanted_name(expense, nn, drive_name, documents)
    empty = expense.state == "cancelled" and expense.folder_id is not None and drive_name is not None
    return Step(
        expense.id,
        expense.number,
        names.number_text(expense.year, expense.month, nn),
        expense.nn,
        nn,
        f"{names.nn_text(nn)}_{names.short_name_of(expense.folder_name)}",
        expense.folder_id,
        drive_name,
        wanted,
        retired,
        empty,
        expense.state,
    )


async def _drive_listing(env: ExpensesEnv, year: int, month: int) -> dict[str, tuple[int, str]]:
    """Return the month's Drive folders by id: their number and their name; nothing is created."""
    parent_id = env.settings.facturas_folder_id
    for name in drive.month_path(year, month):
        found = await env.folders.child(parent_id, name)
        if found is None:
            return {}
        parent_id = found.id
    listing: dict[str, tuple[int, str]] = {}
    for item in await env.folders.children(parent_id):
        nn = names.nn_prefix(item.name)
        if item.is_folder and nn is not None:
            listing[item.id] = (nn, item.name)
    return listing


async def _last_nn(tx: Tx, year: int, month: int) -> int:
    async with tx() as conn:
        cur = await conn.execute(
            "SELECT last_nn FROM expenses_months WHERE year = %s AND month = %s", (year, month)
        )
        row = await cur.fetchone()
    return 0 if row is None else int(row[0])


async def _holds_no_file(env: ExpensesEnv, folder_id: str) -> bool:
    """Say whether a folder and the folders inside it hold no file at all."""
    for item in await env.folders.children(folder_id):
        if not item.is_folder or not await _holds_no_file(env, item.id):
            return False
    return True


async def _empty_folders(env: ExpensesEnv, steps: tuple[Step, ...]) -> set[str]:
    """Return the ids of the cancelled expenses' folders that hold no file at all."""
    return {
        step.folder_id
        for step in steps
        if step.empty_cancelled and step.folder_id and await _holds_no_file(env, step.folder_id)
    }


async def _renumber_db(tx: Tx, done: RenumberPlan, actor: str, now: datetime) -> None:
    """Give every expense its number: one transaction, retired first, then the live ones upward.

    The month is locked and its expenses are read again under the lock: a plan made before an expense was
    opened, cancelled or moved is refused, not applied.
    """
    ordered = sorted(done.steps, key=lambda s: (not s.retired, s.nn))
    async with tx() as conn:
        await conn.execute(
            "INSERT INTO expenses_months (year, month) VALUES (%s, %s) ON CONFLICT DO NOTHING",
            (done.year, done.month),
        )
        await conn.execute(
            "SELECT 1 FROM expenses_months WHERE year = %s AND month = %s FOR UPDATE", (done.year, done.month)
        )
        cur = await conn.execute(
            "SELECT id, nn, state, adopted FROM expenses_expenses WHERE year = %s AND month = %s",
            (done.year, done.month),
        )
        read = tuple((int(r[0]), int(r[1]), str(r[2]), bool(r[3])) for r in await cur.fetchall())
        if done.snapshot and sorted(read) != sorted(done.snapshot):
            raise RenumberRefused("the month changed while it was read: run the command again")
        for step in ordered:
            await expenses.lock_for_naming(conn, step.expense_id)
        for step in ordered:
            expense = await expenses.get(conn, step.expense_id)
            if expense is None or expense.nn == step.nn:
                continue
            moved = await changes.renumber(conn, expense, done.year, done.month, step.nn, step.folder_name)
            await audit_change(
                conn,
                now,
                actor,
                ACTION,
                moved.number,
                {
                    "from": expense.number,
                    "to": moved.number,
                    "retired": step.retired,
                    "named": step.named,
                    "expense_id": expense.id,
                },
            )
        await conn.execute(
            "UPDATE expenses_months SET last_nn = %s WHERE year = %s AND month = %s",
            (done.last_nn, done.year, done.month),
        )
        await audit_change(
            conn,
            now,
            actor,
            HAND_ACTION,
            month_subject(done.year, done.month),
            {"hand": list(done.hand_nns)},
        )


async def _fix_drive(env: ExpensesEnv, done: RenumberPlan) -> None:
    """Rename the folders whose name is wrong and trash the cancelled ones that hold nothing; repeatable."""
    for step in done.steps:
        if step.folder_id is None or step.drive_name is None:
            continue
        try:
            if step.empty_cancelled:
                await env.folders.trash_file(step.folder_id)
            elif step.renames_drive:
                await env.folders.rename_folder(step.folder_id, step.wanted_name)
        except FileGone:
            continue


async def apply(
    tx: Tx,
    env: ExpensesEnv,
    month_of: tuple[int, int],
    retire: tuple[str, ...] = (),
    *,
    actor: str = ACTOR,
    now: datetime,
) -> RenumberPlan:
    """Renumber the month and fix Drive; return what was done (R-G8).

    Raises:
        RenumberRefused: see :func:`plan`; or the month changed while it was read.
        StorageUnavailable: Drive failed; run again, it does what is left.
    """
    year, month = month_of
    before = await plan(tx, env, year, month, retire)
    await _renumber_db(tx, before, actor, now)
    await _fix_drive(env, before)
    return before
