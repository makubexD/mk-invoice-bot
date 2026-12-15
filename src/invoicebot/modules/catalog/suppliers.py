"""Find a new supplier by RUC, and recheck the unverified ones each day (R-C5 to R-C7, R-C21).

The SUNAT port is the only source; it reads the padrón itself, so there is no local fallback (E-D022).
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from functools import partial
from typing import Any, Final, Literal

from psycopg import AsyncConnection

from invoicebot.kernel.registry import DailyTime, ModuleTask, TaskContext, TaskDegraded
from invoicebot.kernel.store import db_now
from invoicebot.modules.catalog import parties
from invoicebot.modules.catalog.parties import Party
from invoicebot.modules.catalog.ruc import RucProblem, ruc_problem
from invoicebot.sunat.port import (
    SunatBlocked,
    SunatInvalid,
    SunatNotFound,
    SunatPort,
    SunatUnavailable,
    Taxpayer,
)

logger = logging.getLogger(__name__)

FLAG: Final = "⚠ "
_ACTIVE: Final = "ACTIVO"
_FOUND_DOMICILE: Final = "HABIDO"
#: The audit actor of a change no person asked for (R-C19).
_BOT_ACTOR: Final = "bot"

Verification = Literal["verified", "unverified"]


@dataclass(frozen=True)
class SupplierFacts:
    """What the port knows of a supplier's RUC; ``address`` is None when SUNAT gives none."""

    ruc: str
    legal_name: str
    estado: str
    condicion: str
    address: str | None
    source: Literal["port"]


@dataclass(frozen=True)
class Invalid:
    """The text is not a RUC; ``reason`` says why."""

    reason: RucProblem


@dataclass(frozen=True)
class Existing:
    """The RUC is already in the catalog (R-C6)."""

    party: Party


@dataclass(frozen=True)
class Unknown:
    """The port refused the RUC as invalid (CA-005)."""


@dataclass(frozen=True)
class Found:
    """The port knows the RUC."""

    facts: SupplierFacts


@dataclass(frozen=True)
class NotInPadron:
    """The padrón copy has no such RUC yet; it may be new (E-D060)."""


@dataclass(frozen=True)
class NoAnswer:
    """The port cannot answer."""


LookupOutcome = Invalid | Existing | Unknown | Found | NotInPadron | NoAnswer


async def lookup_supplier(
    conn: AsyncConnection[Any], port: SunatPort, text: str, *, port_on_conn: bool = True
) -> LookupOutcome:
    """Look up the RUC a person sent for a new supplier (R-C5, R-C6, E-D022).

    The RUC is checked, then searched in the catalog, before SUNAT is asked. The port
    call runs inside the caller's transaction, unless ``port_on_conn`` is False: then the port
    uses its own pooled connection, so a long transaction never holds the padrón tables (E-D069).
    Writes nothing.
    """
    problem = ruc_problem(text)
    if problem is not None:
        return Invalid(problem)
    # shortcut: ruc.py returns no cleaned RUC. A text without a problem is the RUC's digits plus
    # separators only, so keeping the digits yields it without repeating the separator list.
    ruc = "".join(char for char in text if char.isdigit())
    party = await parties.party_by_ruc(conn, ruc)
    if party is not None:
        return Existing(party)
    try:
        taxpayer = await port.lookup_ruc(ruc, conn if port_on_conn else None)
    except SunatNotFound:
        return NotInPadron()
    except SunatInvalid:
        return Unknown()
    except (SunatUnavailable, SunatBlocked):
        return NoAnswer()
    return Found(
        SupplierFacts(
            ruc=ruc,
            legal_name=taxpayer.razon_social,
            estado=taxpayer.estado,
            condicion=taxpayer.condicion,
            address=taxpayer.direccion_fiscal or None,
            source="port",
        )
    )


def party_mark(estado: str | None, condicion: str | None) -> str | None:
    """Return the mark of a saved party, or None when it has none or SUNAT was never asked (R-C7)."""
    if estado is None or condicion is None:
        return None
    return flagged(estado, condicion)


def marked_name(name: str, estado: str | None, condicion: str | None) -> str:
    """Return ``name`` as a row shows it, led by the warning sign when the party is marked (R-C7)."""
    return name if party_mark(estado, condicion) is None else FLAG + name


def flagged(estado: str, condicion: str) -> str | None:
    """Return the lower-cased value to mark a supplier with, or None for an active, found one (R-C7)."""
    if estado.upper() != _ACTIVE:
        return estado.lower()
    if condicion.upper() != _FOUND_DOMICILE:
        return condicion.lower()
    return None


def verification_for(facts: SupplierFacts | None) -> Verification:
    """Return the state to save a supplier with; ``facts`` is None after ``NoAnswer`` (E-D022)."""
    return "verified" if facts is not None and facts.source == "port" else "unverified"


def recheck_task(port: SunatPort, at: DailyTime) -> ModuleTask:
    """Return the daily task that verifies the unverified suppliers through ``port`` (R-C21)."""
    return ModuleTask("recheck", at, partial(_recheck, port))


async def _recheck(port: SunatPort, ctx: TaskContext) -> None:
    """Ask SUNAT about each unverified supplier, until it stops answering.

    No transaction is open during a port call; each verified supplier commits on its own.

    Raises:
        TaskDegraded: SUNAT stopped answering, so the third such run in a row alerts the admins (BR-O08).
    """
    async with ctx.transaction() as conn:
        suppliers = await parties.unverified_suppliers(conn)
    not_in_padron = 0
    stopped = False
    for supplier in suppliers:
        if supplier.ruc is None:
            continue
        try:
            taxpayer = await port.lookup_ruc(supplier.ruc)
        except SunatNotFound:
            not_in_padron += 1  # left as it is until a padrón refresh holds it (E-D060)
        except SunatInvalid:
            logger.warning("supplier recheck: the port refused a stored RUC as invalid")
        except (SunatUnavailable, SunatBlocked) as err:
            # The class and its typed detail only: never the error text (R-9.12).
            detail = err.kind if isinstance(err, SunatBlocked) else err.retry_after
            logger.warning("supplier recheck stopped, retrying tomorrow: %s %s", type(err).__name__, detail)
            stopped = True
            break
        else:
            await _verify(ctx, supplier, taxpayer)
    if not_in_padron:
        logger.info("supplier recheck: not in the padrón yet", extra={"count": not_in_padron})
    if stopped:
        raise TaskDegraded("SUNAT stopped answering; the unverified suppliers wait")


async def _verify(ctx: TaskContext, supplier: Party, taxpayer: Taxpayer) -> None:
    """Save SUNAT's facts on the supplier and tell the owner, in one transaction (CA-009)."""
    async with ctx.transaction() as conn:
        now = await db_now(conn)
        changes: dict[str, Any] = {
            "legal_name": taxpayer.razon_social,
            "sunat_estado": taxpayer.estado,
            "sunat_condicion": taxpayer.condicion,
            "sunat_checked_at": now,
            "verification": "verified",
        }
        if taxpayer.direccion_fiscal:  # an empty address never replaces a stored one (R-C21)
            changes["address"] = taxpayer.direccion_fiscal
        await parties.update_party(conn, supplier.id, changes, actor=_BOT_ACTOR, now=now)
        await ctx.notify(
            conn,
            ctx.owner,
            "CA-009",
            record=supplier.short_name,
            legal_name=taxpayer.razon_social,
            estado=taxpayer.estado.lower(),
            condicion=taxpayer.condicion.lower(),
        )
