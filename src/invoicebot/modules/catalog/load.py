"""The catalog's first load, on rows the caller read from the Drive and the mailbox (R-C23).

The readers live outside the module (``invoicebot.catalog_load``); this module turns their rows into
suppliers, products, aliases and prices through the catalog's own functions. It never reads a source.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, datetime
from decimal import Decimal
from typing import Any, Final

from psycopg import AsyncConnection

from invoicebot.modules.catalog import adding, parties, prices, suppliers
from invoicebot.modules.catalog.adding import CandidatePool, Matching, ProductRequest
from invoicebot.modules.catalog.parties import NewSupplier
from invoicebot.modules.catalog.prices import NewPrice
from invoicebot.modules.catalog.settings import CatalogSettings
from invoicebot.sunat.port import SunatPort

SHORT_NAME_MAX: Final = 40
PRODUCT_NAME_MAX: Final = 80
SOURCE: Final = "first_load"
SERVICE_UNIT: Final = "ZZ"
PRICE_CURRENCIES: Final = frozenset({"PEN", "USD", "EUR"})
_PRICE_PLACES: Final = Decimal("0.0001")
#: UBL unit codes as purchase units (E-D063); ``KGM`` and ``LTR`` are price units only.
PURCHASE_UNIT_BY_CODE: Final = {
    "NIU": "unidad",
    "C62": "unidad",
    "UND": "unidad",
    "BX": "caja",
    "CJ": "caja",
    "PK": "paquete",
    "PQ": "paquete",
}
PRICE_UNIT_BY_CODE: Final = PURCHASE_UNIT_BY_CODE | {"KGM": "kg", "LTR": "l"}


class LoadError(RuntimeError):
    """The load cannot go on; its text names what to fix and holds no source data."""


@dataclass(frozen=True)
class LoadRow:
    """One described line of a source: what a supplier sold, and perhaps for how much."""

    source: str
    file_ref: str
    file_name: str
    line: int
    supplier_ruc: str | None
    supplier_name: str | None
    description: str
    unit_code: str | None
    amount: Decimal | None
    currency: str | None
    priced_on: date | None
    includes_igv: bool


@dataclass(frozen=True)
class LoadFile:
    """The rows of one source file; ``problem`` says why it could not be read, ``ignored`` why it is not an
    invoice at all (E-D073)."""

    source: str
    file_ref: str
    file_name: str
    rows: tuple[LoadRow, ...]
    problem: str | None = None
    ignored: str | None = None


@dataclass
class LoadReport:
    """What a load did; every counter is a number or a file name with a reason, never source data."""

    files_read: int = 0
    files_skipped: list[tuple[str, str]] = field(default_factory=list)
    files_ignored: int = 0
    rows: int = 0
    suppliers_new: int = 0
    suppliers_verified: int = 0
    suppliers_unverified: int = 0
    suppliers_refused: int = 0
    rucs_invalid: int = 0
    own_skipped: int = 0
    lines_ignored: int = 0
    products_new: int = 0
    prices_new: int = 0
    prices_skipped: int = 0
    doubts_new: int = 0
    names_cut: int = 0
    first_date: date | None = None
    last_date: date | None = None


def cut_at_word(text: str, limit: int) -> str:
    """Return ``text`` cut at the last space at or before ``limit``, or hard at ``limit`` with none."""
    if len(text) <= limit:
        return text
    head = text[: limit + 1]
    space = head.rfind(" ")
    return head[:space].rstrip() if space > 0 else text[:limit]


def _digits(text: str) -> str:
    return "".join(char for char in text if char.isdigit())


@dataclass
class Loader:
    """The state of one load run: its connection, port and caches (E-D062, E-D066)."""

    conn: AsyncConnection[Any]
    port: SunatPort
    settings: CatalogSettings
    matching: Matching
    actor: str
    now: datetime
    own_ruc: str
    report: LoadReport = field(default_factory=LoadReport)
    suppliers_by_ruc: dict[str, int | None] = field(default_factory=dict)
    _categories: dict[str, int] = field(default_factory=dict, init=False)

    async def load_category(self, name: str) -> int:
        """Return the id of the visible catalog category ``name`` in the load's group, adding it once.

        Raises:
            LoadError: the category is hidden, or the group is missing or hidden.
        """
        cached = self._categories.get(name)
        if cached is not None:
            return cached
        group_name = self.settings.load.category_group
        wanted = (group_name.casefold(), name.casefold())
        for category in await parties.categories(self.conn):
            if (category.group_name.casefold(), category.name.casefold()) == wanted:
                self._categories[name] = category.id
                return category.id
        for category in await parties.hidden_categories(self.conn):
            if (category.group_name.casefold(), category.name.casefold()) == wanted:
                raise LoadError(f"la categoría «{name}» está oculta: muéstrala otra vez antes de cargar")
        group = next(
            (g for g in await parties.groups(self.conn, "catalog") if g.name.casefold() == wanted[0]), None
        )
        if group is None:
            raise LoadError(f"el grupo «{group_name}» no existe o está oculto")
        added = await parties.add_category(self.conn, group.id, name, actor=self.actor, now=self.now)
        self._categories[name] = added.id
        return added.id

    def category_name_for(self, row: LoadRow) -> str:
        """Return the category of the row's source, or the load's own (E-D062)."""
        for source in self.settings.load.sources:
            if source.name == row.source and source.category:
                return source.category
        return self.settings.load.category

    async def supplier_for(self, row: LoadRow) -> int | None:
        """Return the id of the row's supplier, adding it when new; None when the row gives none.

        A row without a RUC, with the company's own RUC (E-D071), with a bad RUC or one the port refuses
        has no supplier. SUNAT is asked once per RUC, on its own connection (E-D069, E-D066).
        """
        if not row.supplier_ruc:
            return None
        ruc = _digits(row.supplier_ruc)
        if ruc == self.own_ruc:
            self.report.own_skipped += 1
            return None
        if ruc in self.suppliers_by_ruc:
            return self.suppliers_by_ruc[ruc]
        party_id = await self._resolve(ruc, row)
        self.suppliers_by_ruc[ruc] = party_id
        return party_id

    async def _resolve(self, ruc: str, row: LoadRow) -> int | None:
        outcome = await suppliers.lookup_supplier(self.conn, self.port, ruc, port_on_conn=False)
        match outcome:
            case suppliers.Invalid():
                self.report.rucs_invalid += 1
                return None
            case suppliers.Existing(party=party):
                return party.id
            case suppliers.Unknown():
                self.report.suppliers_refused += 1
                return None
            case suppliers.Found(facts=facts):
                short = cut_at_word(row.supplier_name or facts.legal_name, SHORT_NAME_MAX)
                new = NewSupplier(
                    ruc=ruc,
                    short_name=short,
                    legal_name=facts.legal_name,
                    estado=facts.estado,
                    condicion=facts.condicion,
                    address=facts.address,
                    verification="verified",
                    checked_at=self.now,
                    category_ids=[await self.load_category(self.category_name_for(row))],
                )
                self.report.suppliers_verified += 1
            case _:
                new = NewSupplier(
                    ruc=ruc,
                    short_name=cut_at_word(row.supplier_name or ruc, SHORT_NAME_MAX),
                    legal_name=None,
                    estado=None,
                    condicion=None,
                    address=None,
                    verification="unverified",
                    checked_at=None,
                    category_ids=[await self.load_category(self.category_name_for(row))],
                )
                self.report.suppliers_unverified += 1
        party = await parties.add_supplier(self.conn, new, actor=self.actor, now=self.now)
        self.report.suppliers_new += 1
        return party.id

    async def load_row(self, row: LoadRow, pool: CandidatePool) -> None:
        """Add the row's supplier, product and price; a row adds nothing a second time (E-D065).

        A blank description is dropped; a service line (``ZZ``) is counted as ignored (E-D063).
        """
        description = row.description.strip()
        if not description:
            return
        if row.unit_code == SERVICE_UNIT:
            self.report.lines_ignored += 1
            return
        self.report.rows += 1
        supplier_id = await self.supplier_for(row)
        name = cut_at_word(description, PRODUCT_NAME_MAX)
        self.report.names_cut += name != description
        category_id = await self.load_category(self.category_name_for(row))
        request = ProductRequest(
            name=name,
            category_id=category_id,
            purchase_unit=PURCHASE_UNIT_BY_CODE.get(row.unit_code or ""),
            export_unit=None,
            factor=1,
            source=SOURCE,
            party_id=supplier_id,
            full_text=description,
        )
        product, found = await adding.create(
            self.conn, request, self.matching, actor=self.actor, now=self.now, pool=pool
        )
        self.report.products_new += found.kind == "new"
        await self._add_price(row, product.id, supplier_id)

    async def _add_price(self, row: LoadRow, product_id: int, supplier_id: int | None) -> None:
        amount = row.amount.quantize(_PRICE_PLACES) if row.amount is not None else None
        if (
            supplier_id is None
            or amount is None
            or amount <= 0
            or row.currency not in PRICE_CURRENCIES
            or row.priced_on is None
        ):
            self.report.prices_skipped += 1
            return
        price = NewPrice(
            product_id=product_id,
            party_id=supplier_id,
            amount=amount,
            currency=row.currency,
            unit=PRICE_UNIT_BY_CODE.get(row.unit_code or ""),
            priced_on=row.priced_on,
            source=SOURCE,
            source_ref=f"{row.file_ref}#{row.line}",
            includes_igv=row.includes_igv,
        )
        if await prices.has_price(self.conn, price):
            return
        await prices.add_price(self.conn, price, actor=self.actor, now=self.now)
        self.report.prices_new += 1
        self.report.first_date = min(filter(None, (self.report.first_date, row.priced_on)))
        self.report.last_date = max(filter(None, (self.report.last_date, row.priced_on)))
