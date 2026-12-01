"""Find a new supplier by RUC, and recheck the unverified ones each day (R-C5 to R-C7, R-C21).

The SUNAT port is authoritative; the bot's padrón answers only while the port cannot (E-D022).
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from functools import partial
from typing import Any, Final, Literal

from psycopg import AsyncConnection

from invoicebot.kernel.registry import ModuleTask, TaskContext
from invoicebot.kernel.store import db_now
from invoicebot.modules.catalog import parties
from invoicebot.modules.catalog.parties import Party
from invoicebot.modules.catalog.ruc import ruc_problem
from invoicebot.modules.catalog.settings import CatalogSettings
from invoicebot.store import padron
from invoicebot.sunat.port import (
    SunatBlocked,
    SunatInvalid,
    SunatNotFound,
    SunatPort,
    SunatUnavailable,
    Taxpayer,
)

logger = logging.getLogger(__name__)

_ACTIVE: Final = "ACTIVO"
_FOUND_DOMICILE: Final = "HABIDO"
#: The audit actor of a change no person asked for (R-C19).
_BOT_ACTOR: Final = "bot"

Verification = Literal["verified", "unverified"]


@dataclass(frozen=True)
class SupplierFacts:
    """What is known of a supplier's RUC; ``address`` is None when only the padrón answered."""

    ruc: str
    legal_name: str
    estado: str
    condicion: str
    address: str | None
    source: Literal["port", "padron"]


@dataclass(frozen=True)
class Invalid:
    """The text is not a RUC; ``reason`` says why."""

    reason: str


@dataclass(frozen=True)
class Existing:
    """The RUC is already in the catalog (R-C6)."""

    party: Party


@dataclass(frozen=True)
class Unknown:
    """SUNAT has no such RUC."""


@dataclass(frozen=True)
class Found:
    """The port or the padrón knows the RUC."""

    facts: SupplierFacts


@dataclass(frozen=True)
class NoAnswer:
    """The port cannot answer and the padrón has no such RUC."""


LookupOutcome = Invalid | Existing | Unknown | Found | NoAnswer


async def lookup_supplier(conn: AsyncConnection[Any], port: SunatPort, text: str) -> LookupOutcome:
    """Look up the RUC a person sent for a new supplier (R-C5, R-C6, E-D022).

    The RUC is checked, then searched in the catalog, before SUNAT is asked. The port
    call runs inside the caller's transaction. Writes nothing.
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
        taxpayer = await port.lookup_ruc(ruc)
    except (SunatNotFound, SunatInvalid):
        return Unknown()
    except (SunatUnavailable, SunatBlocked):
        return await _from_padron(conn, ruc)
    return Found(
        SupplierFacts(
            ruc=ruc,
            legal_name=taxpayer.razon_social,
            estado=taxpayer.estado,
            condicion=taxpayer.condicion,
            address=taxpayer.direccion_fiscal,
            source="port",
        )
    )


async def _from_padron(conn: AsyncConnection[Any], ruc: str) -> Found | NoAnswer:
    row = await padron.lookup(conn, ruc)
    if row is None:
        return NoAnswer()
    return Found(
        SupplierFacts(
            ruc=ruc,
            legal_name=row.razon_social,
            estado=row.estado,
            condicion=row.condicion,
            address=None,
            source="padron",
        )
    )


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


def recheck_task(port: SunatPort, settings: CatalogSettings) -> ModuleTask:
    """Return the daily task that verifies the unverified suppliers through ``port`` (R-C21)."""
    return ModuleTask("recheck", settings.recheck_at, partial(_recheck, port))


async def _recheck(port: SunatPort, ctx: TaskContext) -> None:
    """Ask SUNAT about each unverified supplier, until it stops answering.

    No transaction is open during a port call; each verified supplier commits on its own.
    """
    async with ctx.transaction() as conn:
        suppliers = await parties.unverified_suppliers(conn)
    unknown_ids: list[int] = []
    for supplier in suppliers:
        if supplier.ruc is None:
            continue
        try:
            taxpayer = await port.lookup_ruc(supplier.ruc)
        except (SunatNotFound, SunatInvalid):
            unknown_ids.append(supplier.id)
        except (SunatUnavailable, SunatBlocked) as err:
            logger.warning("supplier recheck stopped, retrying tomorrow: %s", err)
            break
        else:
            await _verify(ctx, supplier, taxpayer)
    if unknown_ids:
        logger.warning("supplier recheck: SUNAT does not know party ids %s", unknown_ids)


async def _verify(ctx: TaskContext, supplier: Party, taxpayer: Taxpayer) -> None:
    """Save SUNAT's facts on the supplier and tell the owner, in one transaction (CA-009)."""
    async with ctx.transaction() as conn:
        now = await db_now(conn)
        await parties.update_party(
            conn,
            supplier.id,
            {
                "legal_name": taxpayer.razon_social,
                "sunat_estado": taxpayer.estado,
                "sunat_condicion": taxpayer.condicion,
                "address": taxpayer.direccion_fiscal,
                "sunat_checked_at": now,
                "verification": "verified",
            },
            actor=_BOT_ACTOR,
            now=now,
        )
        await ctx.notify(
            conn,
            ctx.owner,
            "CA-009",
            record=supplier.short_name,
            legal_name=taxpayer.razon_social,
            estado=taxpayer.estado.lower(),
            condicion=taxpayer.condicion.lower(),
        )
