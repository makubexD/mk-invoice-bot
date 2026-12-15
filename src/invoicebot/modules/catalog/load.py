"""The catalog's first load, on rows the caller read from the Drive and the mailbox (R-C23).

The readers live outside the module (``invoicebot.catalog_load``); this module turns their rows into
suppliers, products, aliases and prices through the catalog's own functions. It never reads a source.
"""

from __future__ import annotations

import contextlib
import copy
import logging
from collections.abc import AsyncIterable, Callable
from dataclasses import dataclass, field
from datetime import date, datetime
from decimal import Decimal
from typing import Any, Final

import psycopg
from psycopg import AsyncConnection
from psycopg.pq import TransactionStatus

from invoicebot.kernel.untrusted import replace_unsafe_chars
from invoicebot.modules.catalog import adding, doubts, parties, prices, suppliers
from invoicebot.modules.catalog.adding import CandidatePool, Matching, ProductRequest
from invoicebot.modules.catalog.normalize import Dictionary
from invoicebot.modules.catalog.parties import NewSupplier, NewVendor
from invoicebot.modules.catalog.prices import NewPrice
from invoicebot.modules.catalog.settings import CatalogSettings
from invoicebot.sunat.port import SunatPort

logger = logging.getLogger(__name__)

SHORT_NAME_MAX: Final = 40
#: The advisory lock one load run holds, so two runs never interleave (E-D069).
_RUN_LOCK_KEY: Final = 0x636174_6C6F6164
#: What a file's rows can raise that costs only that file (E-D069).
_FILE_ERRORS: Final = (ValueError, LookupError, psycopg.DataError, psycopg.IntegrityError)
PRODUCT_NAME_MAX: Final = 80
#: The kinds of party a seed's RUC may already be: a vendor is one a person added for an expense.
_SEED_PARTY_KINDS: Final = frozenset({"supplier", "vendor"})
SOURCE: Final = "first_load"
#: Who the load records as the author of what it creates; ``summary`` finds its records by it.
LOAD_ACTOR: Final = "catalog-load"
SERVICE_UNIT: Final = "ZZ"
PRICE_CURRENCIES: Final = frozenset({"PEN", "USD", "EUR"})
_PRICE_PLACES: Final = Decimal("0.0001")
#: The first amount ``catalog_prices.amount``, a ``numeric(12,4)``, cannot hold.
_AMOUNT_LIMIT: Final = Decimal("1e8")
#: How much of a line's description is matched and kept.
DESCRIPTION_MAX: Final = 500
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
    """The load cannot go on; its text names what to fix and holds no source data.

    ``category`` is the name asked for when a hidden category is the reason, for a caller that must not
    print it.
    """

    def __init__(self, text: str, *, category: str | None = None) -> None:
        super().__init__(text)
        self.category = category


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
    #: A seed row names its supplier by the seed's key and may name its category; a source row does neither.
    supplier_key: str | None = None
    category: str | None = None
    #: True when the name is only the sender's claim (a mailed XML): SUNAT's wins for a known RUC.
    name_is_claimed: bool = False


@dataclass(frozen=True)
class LoadSupplier:
    """A supplier a seed names whether or not a product of it follows (R-C23)."""

    key: str
    name: str
    ruc: str | None
    kind: str
    emails: tuple[str, ...] = ()
    category: str | None = None


@dataclass(frozen=True)
class LoadFile:
    """The rows of one source file; ``problem`` says why it could not be read, ``ignored`` why it is not an
    invoice at all (E-D073). ``is_scan`` marks a PDF or an image, which the load does not read (E-D077)."""

    source: str
    file_ref: str
    file_name: str
    rows: tuple[LoadRow, ...]
    problem: str | None = None
    ignored: str | None = None
    is_scan: bool = False
    suppliers: tuple[LoadSupplier, ...] = ()


@dataclass
class LoadReport:
    """What a load did; every counter is a number or a file name with a reason, never source data."""

    files_read: int = 0
    files_skipped: list[tuple[str, str]] = field(default_factory=list)
    files_ignored: int = 0
    files_scans: int = 0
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


def clean_text(text: str) -> str:
    """Return ``text`` with unsafe characters replaced (R-12.8) and its whitespace collapsed."""
    return " ".join(replace_unsafe_chars(text).split())


def cut_at_word(text: str, limit: int) -> str:
    """Return ``text`` cut at the last space at or before ``limit``, or hard at ``limit`` with none."""
    if len(text) <= limit:
        return text
    head = text[: limit + 1]
    space = head.rfind(" ")
    return head[:space].rstrip() if space > 0 else text[:limit]


def _digits(text: str) -> str:
    return "".join(char for char in text if char.isdigit())


def _price_amount(value: Decimal | None) -> Decimal | None:
    """Return ``value`` as the price column stores it, or None when it is no price."""
    if value is None or not value.is_finite() or not 0 < value < _AMOUNT_LIMIT:
        return None
    rounded = value.quantize(_PRICE_PLACES)
    return rounded if 0 < rounded < _AMOUNT_LIMIT else None


def _same_name(group_name: str, name: str) -> Callable[[parties.Category], bool]:
    """Return a test for the category with this name in this group, whatever the case (R-C11)."""
    wanted = (group_name.casefold(), name.casefold())
    return lambda category: (category.group_name.casefold(), category.name.casefold()) == wanted


def _same_key(group_name: str, name: str) -> Callable[[parties.Category], bool]:
    """Return a test for the category whose name differs only by case or accents (R-C11)."""
    wanted = (group_name.casefold(), parties.category_key(name))
    return lambda category: (category.group_name.casefold(), parties.category_key(category.name)) == wanted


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
    suppliers_by_key: dict[str, int | None] = field(default_factory=dict)
    #: Keys of the seed's suppliers whose products are not loaded (service and expense).
    no_product_keys: set[str] = field(default_factory=set)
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
        visible = await parties.categories(self.conn)
        hidden = await parties.hidden_categories(self.conn)
        # Names saved before accents were ignored can come in pairs: the exact name wins, then the same key.
        for same in (_same_name(group_name, name), _same_key(group_name, name)):
            for category in visible:
                if same(category):
                    self._categories[name] = category.id
                    return category.id
            for category in hidden:
                if same(category):
                    text = f"la categoría «{name}» está oculta: muéstrala otra vez antes de cargar"
                    raise LoadError(text, category=name)
        wanted = group_name.casefold()
        group = next(
            (g for g in await parties.groups(self.conn, "catalog") if g.name.casefold() == wanted), None
        )
        if group is None:
            raise LoadError(f"el grupo «{group_name}» no existe o está oculto")
        added = await parties.add_category(self.conn, group.id, name, actor=self.actor, now=self.now)
        self._categories[name] = added.id
        return added.id

    def category_name_for(self, row: LoadRow) -> str:
        """Return the category the row names, the one of its source, or the load's own (E-D062)."""
        if row.category:
            return row.category
        for source in self.settings.load.sources:
            if source.name == row.source and source.category:
                return source.category
        return self.settings.load.category

    async def supplier_for(self, row: LoadRow) -> int | None:
        """Return the id of the row's supplier, adding it when new; None when the row gives none.

        A row without a RUC, with the company's own RUC (E-D071), with a bad RUC or one the port refuses
        has no supplier. SUNAT is asked once per RUC, on its own connection (E-D069, E-D066).
        """
        if row.supplier_key is not None and row.supplier_key in self.suppliers_by_key:
            return self.suppliers_by_key[row.supplier_key]
        if not row.supplier_ruc:
            return None
        ruc = _digits(row.supplier_ruc)
        if ruc == self.own_ruc:
            self.report.own_skipped += 1
            return None
        if ruc in self.suppliers_by_ruc:
            return self.suppliers_by_ruc[ruc]
        party_id = await self._resolve(
            ruc, row.supplier_name, self.category_name_for(row), claimed=row.name_is_claimed
        )
        self.suppliers_by_ruc[ruc] = party_id
        return party_id

    async def load_supplier(self, supplier: LoadSupplier) -> int | None:
        """Add a seed's supplier, or find it, and add its addresses; return its id, None when refused.

        One with a RUC goes through the same SUNAT check as a source's supplier. One without is a vendor
        "sin verificar" (R-C21), found again by its name. A service or expense supplier gets no products.
        """
        category = supplier.category or self.settings.load.category
        if supplier.kind != "goods":
            self.no_product_keys.add(supplier.key)
        if supplier.ruc is None:
            party_id: int | None = await self._vendor(supplier.name)
        else:
            ruc = _digits(supplier.ruc)
            if ruc == self.own_ruc:
                party_id = None
            elif ruc in self.suppliers_by_ruc:
                party_id = self.suppliers_by_ruc[ruc]
            else:
                party_id = await self._resolve(ruc, supplier.name, category, _SEED_PARTY_KINDS)
                self.suppliers_by_ruc[ruc] = party_id
        self.suppliers_by_key[supplier.key] = party_id
        if party_id is not None:
            for address in supplier.emails:
                await parties.add_email(self.conn, party_id, address, actor=self.actor, now=self.now)
        return party_id

    async def _vendor(self, name: str) -> int:
        name = clean_text(name)
        cur = await self.conn.execute(
            "SELECT id FROM catalog_parties "
            "WHERE kind = 'vendor' AND ruc IS NULL AND catalog_fold(short_name) = catalog_fold(%s)",
            (cut_at_word(name, SHORT_NAME_MAX),),
        )
        row = await cur.fetchone()
        if row is not None:
            return int(row[0])
        vendor = NewVendor(short_name=cut_at_word(name, SHORT_NAME_MAX), verification="unverified")
        party = await parties.add_vendor(self.conn, vendor, actor=self.actor, now=self.now)
        self.report.suppliers_new += 1
        self.report.suppliers_unverified += 1
        return party.id

    async def _resolve(
        self,
        ruc: str,
        name: str | None,
        category_name: str,
        reusable: frozenset[str] = frozenset({"supplier"}),
        *,
        claimed: bool = False,
    ) -> int | None:
        name = clean_text(name or "") or None
        outcome = await suppliers.lookup_supplier(self.conn, self.port, ruc, port_on_conn=False)
        match outcome:
            case suppliers.Invalid():
                self.report.rucs_invalid += 1
                return None
            case suppliers.Existing(party=party) if party.kind in reusable:
                return party.id
            case suppliers.Existing() | suppliers.Unknown():
                self.report.suppliers_refused += 1
                return None
            case suppliers.Found(facts=facts):
                short = cut_at_word(facts.legal_name if claimed else name or facts.legal_name, SHORT_NAME_MAX)
                new = NewSupplier(
                    ruc=ruc,
                    short_name=short,
                    legal_name=facts.legal_name,
                    estado=facts.estado,
                    condicion=facts.condicion,
                    address=facts.address,
                    verification="verified",
                    checked_at=self.now,
                    category_ids=[await self.load_category(category_name)],
                )
                self.report.suppliers_verified += 1
            case _:
                new = NewSupplier(
                    ruc=ruc,
                    short_name=cut_at_word(name or ruc, SHORT_NAME_MAX),
                    legal_name=None,
                    estado=None,
                    condicion=None,
                    address=None,
                    verification="unverified",
                    checked_at=None,
                    category_ids=[await self.load_category(category_name)],
                )
                self.report.suppliers_unverified += 1
        party = await parties.add_supplier(self.conn, new, actor=self.actor, now=self.now)
        self.report.suppliers_new += 1
        return party.id

    async def load_row(self, row: LoadRow, pool: CandidatePool) -> None:
        """Add the row's supplier, product and price; a row adds nothing a second time (E-D065).

        A blank description is dropped, and so is a line of the company's own RUC (E-D071). A line of an
        ignored RUC, of a service provider (which is still saved, E-D076), with the service unit ``ZZ``
        (E-D063) or naming a hidden product only is counted as ignored.
        """
        description = clean_text(row.description)[:DESCRIPTION_MAX].rstrip()
        if not description:
            return
        ruc = _digits(row.supplier_ruc or "")
        if ruc == self.own_ruc:
            self.report.own_skipped += 1
            return
        if row.supplier_key in self.no_product_keys:
            self.report.lines_ignored += 1
            return
        if ruc in self.settings.load.service_rucs:
            await self.supplier_for(row)
        if ruc in self.settings.load.ignored_rucs | self.settings.load.service_rucs or (
            row.unit_code == SERVICE_UNIT or pool.names_only_hidden(description, self.matching)
        ):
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
        self.report.doubts_new += len(found.doubts)
        await self._add_price(row, product.id, supplier_id)

    async def _add_price(self, row: LoadRow, product_id: int, supplier_id: int | None) -> None:
        amount = _price_amount(row.amount)
        if (
            supplier_id is None
            or amount is None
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


@dataclass(frozen=True)
class LoadSummary:
    """What the load has created so far, counted live (CA-031)."""

    suppliers: int
    unverified: int
    products: int
    names: int
    prices: int
    doubts: int


async def summary(conn: AsyncConnection[Any]) -> LoadSummary:
    """Return what the load's records stand at now, and the doubts still open (R-C24)."""
    cur = await conn.execute(
        """
        SELECT
          (SELECT count(*) FROM catalog_parties WHERE kind = 'supplier' AND created_by = %(actor)s),
          (SELECT count(*) FROM catalog_parties
            WHERE kind = 'supplier' AND created_by = %(actor)s AND verification = 'unverified'),
          (SELECT count(*) FROM catalog_products WHERE created_by = %(actor)s),
          (SELECT count(*) FROM catalog_aliases WHERE source = %(source)s),
          (SELECT count(*) FROM catalog_prices WHERE source = %(source)s)
        """,
        {"actor": LOAD_ACTOR, "source": SOURCE},
    )
    row = await cur.fetchone()
    if row is None:
        raise RuntimeError("SELECT of the load summary returned no row")
    suppliers, unverified, products_made, names, prices_made = row
    return LoadSummary(
        suppliers, unverified, products_made, names, prices_made, await doubts.count_open(conn)
    )


@dataclass(frozen=True)
class LoadContext:
    """What a load run is given besides its connection, port and files."""

    settings: CatalogSettings
    dictionary: Dictionary
    actor: str
    now: datetime
    own_ruc: str
    #: Categories a seed names; they are added before any supplier, so a hidden one stops the run unwritten.
    extra_categories: frozenset[str] = frozenset()


async def first_load(
    conn: AsyncConnection[Any],
    port: SunatPort,
    files: AsyncIterable[LoadFile],
    context: LoadContext,
    *,
    dry_run: bool,
) -> LoadReport:
    """Load the files into the catalog and return what was done (R-C23, E-D069).

    ``conn`` has no open transaction. A real run commits the categories, then one transaction per file;
    a dry run does the same inside one transaction that is rolled back, so its counts are the real
    run's. The whole run holds an advisory lock: a second run waits for it. A file that raises a data
    error is rolled back, counted and named; the next file goes on.

    Raises:
        LoadError: a transaction is already open, or a category cannot be used.
    """
    if conn.info.transaction_status != TransactionStatus.IDLE:
        raise LoadError("la carga necesita una conexión sin transacción abierta")
    async with conn.transaction():
        await conn.execute("SELECT pg_advisory_lock(%s)", (_RUN_LOCK_KEY,))
    try:
        # A real run has no outer transaction, so each file's own one commits (E-D069).
        scope = conn.transaction(force_rollback=True) if dry_run else contextlib.nullcontext()
        async with scope:
            return await _run(conn, port, files, context)
    finally:
        async with conn.transaction():
            await conn.execute("SELECT pg_advisory_unlock(%s)", (_RUN_LOCK_KEY,))


async def _run(
    conn: AsyncConnection[Any], port: SunatPort, files: AsyncIterable[LoadFile], context: LoadContext
) -> LoadReport:
    settings, dictionary = context.settings, context.dictionary
    matching = Matching(settings, dictionary, first_load=True)
    loader = Loader(conn, port, settings, matching, context.actor, context.now, context.own_ruc)
    async with conn.transaction():
        wanted = {settings.load.category, *(s.category for s in settings.load.sources if s.category)}
        # Sorted: of two spellings that differ only in case, the same one is stored on every run.
        for name in sorted(wanted | context.extra_categories):
            await loader.load_category(name)
        pool = await CandidatePool.load(conn, dictionary)
    async for file in files:
        pool = await _load_file(loader, file, pool)
    report = loader.report
    logger.info(
        "catalog load finished",
        extra={
            "files_read": report.files_read,
            "files_skipped": len(report.files_skipped),
            "files_ignored": report.files_ignored,
            "files_scans": report.files_scans,
            "rows": report.rows,
            "suppliers_new": report.suppliers_new,
            "products_new": report.products_new,
            "prices_new": report.prices_new,
            "doubts_new": report.doubts_new,
        },
    )
    return report


async def _load_file(loader: Loader, file: LoadFile, pool: CandidatePool) -> CandidatePool:
    """Load one file in its own transaction; return the pool to use next (reloaded after a failure)."""
    report = loader.report
    if file.problem is not None:
        report.files_skipped.append((file.file_name, file.problem))
        return pool
    if file.ignored is not None:
        report.files_ignored += 1
        return pool
    if file.is_scan:
        report.files_scans += 1
        return pool
    saved_report = copy.deepcopy(report)
    saved_suppliers = dict(loader.suppliers_by_ruc)
    saved_keys = dict(loader.suppliers_by_key)
    saved_no_products = set(loader.no_product_keys)
    try:
        async with loader.conn.transaction():
            for supplier in file.suppliers:
                await loader.load_supplier(supplier)
            for row in file.rows:
                await loader.load_row(row, pool)
    except _FILE_ERRORS as err:
        loader.report = saved_report
        loader.report.files_skipped.append((file.file_name, type(err).__name__))
        loader.suppliers_by_ruc = saved_suppliers
        loader.suppliers_by_key = saved_keys
        loader.no_product_keys = saved_no_products
        async with loader.conn.transaction():
            return await CandidatePool.load(loader.conn, loader.matching.dictionary)
    report.files_read += 1
    return pool
