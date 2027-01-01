"""The catalog as other modules see it (R-C20); they import nothing else of the catalog.

Every function takes the caller's areas and checks their rights before it reads or writes
(R-C18). None commits: the caller owns the transaction.
"""

import asyncio
from collections.abc import Collection, Iterable, Sequence
from collections.abc import Set as AbstractSet
from dataclasses import dataclass, fields, replace
from datetime import UTC, date, datetime
from decimal import Decimal
from typing import Any, Final, Literal, assert_never

import yaml
from psycopg import AsyncConnection

from invoicebot.channels.base import Button
from invoicebot.kernel.access import Roles
from invoicebot.kernel.config import ErpConfig
from invoicebot.kernel.context import heading
from invoicebot.kernel.live_settings import COMPANY, SCHEDULES, AnexoKind, LiveSection, Setting, TimeKind
from invoicebot.kernel.mail_address import is_mail_address
from invoicebot.kernel.registry import AREA_TITLES, MenuEntry, Module, ModuleOff
from invoicebot.kernel.text_store import StoredText
from invoicebot.kernel.texts import LiveTexts
from invoicebot.kernel.wiring import ModuleDeps
from invoicebot.modules.catalog import adding, ids, parties, prices, products, vendor_mail
from invoicebot.modules.catalog import (
    screens_branch_edit as _screens_branch_edit,  # noqa: F401  registers its screens
)
from invoicebot.modules.catalog import (
    screens_categories as _screens_categories,  # noqa: F401  registers its screens
)
from invoicebot.modules.catalog import (
    screens_contact_edit as _screens_contact_edit,  # noqa: F401  registers its screens
)
from invoicebot.modules.catalog import (
    screens_contacts as _screens_contacts,  # noqa: F401  registers its screens
)
from invoicebot.modules.catalog import (
    screens_customers as _screens_customers,  # noqa: F401  registers its screens
)
from invoicebot.modules.catalog import (
    screens_doubts as _screens_doubts,  # noqa: F401  registers its screens
)
from invoicebot.modules.catalog import (
    screens_hidden as _screens_hidden,  # noqa: F401  registers its screens
)
from invoicebot.modules.catalog import screens_home as _screens_home  # noqa: F401  registers its screens
from invoicebot.modules.catalog import screens_names as _screens_names  # noqa: F401  registers its screens
from invoicebot.modules.catalog import (
    screens_prices as _screens_prices,  # noqa: F401  registers its screens
)
from invoicebot.modules.catalog import (
    screens_products as _screens_products,  # noqa: F401  registers its screens
)
from invoicebot.modules.catalog import (
    screens_suppliers as _screens_suppliers,  # noqa: F401  registers its screens
)
from invoicebot.modules.catalog import (
    screens_vendor_mail as _screens_vendor_mail,  # noqa: F401  registers its screens
)
from invoicebot.modules.catalog import search as catalog_search
from invoicebot.modules.catalog.adding import NAME_MAX, NAME_MIN, Matching, ProductRequest
from invoicebot.modules.catalog.format import month
from invoicebot.modules.catalog.handler import CatalogHandler
from invoicebot.modules.catalog.load import (
    LOAD_ACTOR,
    LoadContext,
    LoadError,
    LoadFile,
    LoadReport,
    LoadRow,
    LoadSupplier,
    first_load,
)
from invoicebot.modules.catalog.match import Match, match
from invoicebot.modules.catalog.normalize import Dictionary, load_dictionary, normalize
from invoicebot.modules.catalog.parties import Branch, NewVendor, Party, category_key
from invoicebot.modules.catalog.prices import NewPrice, Price
from invoicebot.modules.catalog.products import Product
from invoicebot.modules.catalog.rights import Action, CatalogDenied, allowed, require
from invoicebot.modules.catalog.ruc import RUC_LENGTH, RucProblem
from invoicebot.modules.catalog.search import Hit, HitKind
from invoicebot.modules.catalog.settings import ANEXO_ADDRESS_MAX, CatalogSettings, CompanyAnexo, LoadSource
from invoicebot.modules.catalog.suppliers import (
    Existing,
    Found,
    Invalid,
    NoAnswer,
    NotInPadron,
    Unknown,
    lookup_supplier,
    marked_name,
    recheck_task,
    verification_for,
)
from invoicebot.modules.catalog.texts_es import (
    ANEXOS_LABEL,
    ANEXOS_REFUSAL,
    CATALOG,
    DELIVERY_SERVICES,
    LATER,
    LOAD_REVIEW,
    LOAD_SUMMARY,
    PIECES,
    RECHECK_AT_LABEL,
)
from invoicebot.modules.catalog.way import WAY_BACK
from invoicebot.sunat.port import SunatPort

#: A heavier export unit is a typing mistake (R-E22).
NET_WEIGHT_LIMIT_KG = 1000

__all__ = [
    "ANEXOS_KEY",
    "CANDIDATES_MAX",
    "LOAD_ACTOR",
    "NAME_MAX",
    "NAME_MIN",
    "NET_WEIGHT_LIMIT_KG",
    "OPEN_BUTTON_ID",
    "RUC_LENGTH",
    "Branch",
    "CatalogDenied",
    "CatalogSettings",
    "CompanyAnexo",
    "CostPrice",
    "CostPrices",
    "Hit",
    "LoadContext",
    "LoadError",
    "LoadFile",
    "LoadReport",
    "LoadRow",
    "LoadSource",
    "LoadSupplier",
    "Matching",
    "NameMatch",
    "Party",
    "PriceLine",
    "PriceRequest",
    "Product",
    "ProductRequest",
    "VendorCreated",
    "VendorExisting",
    "VendorInvalid",
    "VendorNotFound",
    "VendorRequest",
    "add_price",
    "build",
    "categories",
    "category_key",
    "cost_prices",
    "cost_supplier",
    "create_product",
    "create_vendor",
    "first_load",
    "get_customer",
    "get_product",
    "get_supplier",
    "host_anexos",
    "latest_prices",
    "load_dictionary",
    "load_matching",
    "loading_branches",
    "marked_name",
    "match_names",
    "open_catalog",
    "product_categories",
    "report_message",
    "search",
    "set_net_weight",
    "similar_products",
    "suppliers_for_product",
    "vendor_by_ruc",
]

NAME: Final = "catalog"
OPEN_BUTTON_ID: Final = ids.OPEN
#: The setting that holds the company's own anexos (R-C9).
ANEXOS_KEY: Final = "catalog.company_anexos"

#: The period of a load that read no dated row.
_NO_PERIOD: Final = "\u2014"

# The right it takes to find each kind of record.
_SEARCH_RIGHTS: Final[tuple[tuple[HitKind, Action], ...]] = (
    ("supplier", "view_suppliers"),
    ("supplier", "view_payees"),
    ("vendor", "view_payees"),
    ("customer", "view_customers"),
    ("product", "view_products"),
    ("category", "view_products"),
)


def build(erp: ErpConfig, roles: Roles, deps: ModuleDeps | None) -> Module:
    """Return the catalog module (R-C1).

    Raises:
        ValueError: no deps, a bad ``modules.catalog`` section, or a dictionary that cannot be read.
    """
    if deps is None:
        raise ModuleOff("catalog needs the SUNAT port")
    recheck = Setting("catalog.recheck_at", SCHEDULES, RECHECK_AT_LABEL, TimeKind())
    anexos = Setting(ANEXOS_KEY, COMPANY, ANEXOS_LABEL, AnexoKind(ANEXO_ADDRESS_MAX), ANEXOS_REFUSAL)
    live = LiveSection(erp.modules.get("catalog", {}), CatalogSettings.model_validate, (recheck, anexos))
    dictionary = _host_dictionary(live.current)  # the dictionary is the host's
    return Module(
        name=NAME,
        area=ids.AREA,
        title=AREA_TITLES[ids.AREA],
        commands=(MenuEntry(ids.COMMAND, PIECES["menu_title"]),),
        button_prefix=ids.PREFIX,
        handle=CatalogHandler(deps, live, dictionary, roles),
        catalog=CATALOG,
        way_back=WAY_BACK,
        daily=(recheck_task(deps.sunat, lambda: live.current.recheck_at),),
        settings=live,
    )


def _host_dictionary(settings: CatalogSettings) -> Dictionary:
    try:
        return load_dictionary(settings.dictionary)
    except OSError as err:
        # The ERP wiring turns the modules off on a ValueError; anything else would stop the app.
        raise ValueError(f"catalog dictionary: {err}") from err
    except yaml.YAMLError as err:
        # Without the parser's message, which quotes the file.
        raise ValueError("catalog dictionary: not valid YAML") from err


def load_matching(erp: ErpConfig) -> Matching:
    """Return what the matcher needs, from the host's catalog settings (R-Q18).

    Raises:
        ValueError: a bad ``modules.catalog`` section, or a dictionary that cannot be read.
    """
    settings = CatalogSettings.model_validate(erp.modules.get("catalog", {}))
    return Matching(settings, _host_dictionary(settings))


@dataclass(frozen=True)
class NameMatch:
    """``product`` is what a typed name stands for; without one, ``candidates`` it may be."""

    product: Product | None
    candidates: tuple[Product, ...] = ()


#: With "Crear producto" and "Quitar línea" these fill a list's 10 rows.
CANDIDATES_MAX: Final = 8
#: A shorter word is no clue to a similar product.
_WORD_MIN: Final = 3


async def match_names(
    conn: AsyncConnection[Any], areas: AbstractSet[str], names: Sequence[str], matching: Matching
) -> list[NameMatch]:
    """Run the matcher on each typed name, writing nothing (R-Q25, R-C13, R-C14).

    An exact or alias hit is the product. Otherwise the candidates are the matcher's doubts and
    then the products the search finds.

    Raises:
        CatalogDenied: the areas may not view products.
    """
    require(areas, "view_products")
    known = await products.candidates(conn, matching.dictionary)
    answers = []
    for name in names:
        found = match(normalize(name, matching.dictionary), known, matching.settings)
        if found.product_id is not None:
            answers.append(NameMatch(await products.live_product(conn, found.product_id)))
            continue
        doubted = [doubt.product_id for doubt in found.doubts]
        answers.append(NameMatch(None, await _products_of(conn, doubted, [name])))
    return answers


async def exact_products(
    conn: AsyncConnection[Any], areas: AbstractSet[str], names: Sequence[str], matching: Matching
) -> list[int | None]:
    """Return the product each name is by exact name or alias, in a thread: a document has hundreds.

    Raises:
        CatalogDenied: the areas may not view products.
    """
    require(areas, "view_products")
    known = await products.candidates(conn, matching.dictionary)

    def run() -> list[int | None]:
        return [
            match(normalize(name, matching.dictionary), known, matching.settings).product_id for name in names
        ]

    return await asyncio.to_thread(run)


async def similar_products(
    conn: AsyncConnection[Any], areas: AbstractSet[str], text: str
) -> tuple[Product, ...]:
    """Return the products that share a word with ``text`` (R-Q25).

    Raises:
        CatalogDenied: the areas may not view products.
    """
    require(areas, "view_products")
    return await _products_of(conn, [], [word for word in text.split() if len(word) >= _WORD_MIN])


async def _products_of(
    conn: AsyncConnection[Any], first: Sequence[int], texts: Sequence[str]
) -> tuple[Product, ...]:
    """The products of the ids ``first``, then those each text finds, once each."""
    found = list(first)
    for text in texts:
        hits = await catalog_search.search(conn, text, kinds={"product"}, limit=CANDIDATES_MAX)
        found += [hit.id for hit in hits]
    live = [await products.live_product(conn, product_id) for product_id in dict.fromkeys(found)]
    return tuple(product for product in live if product is not None)[:CANDIDATES_MAX]


async def product_categories(conn: AsyncConnection[Any], areas: AbstractSet[str]) -> list[parties.Category]:
    """Return the categories a new product may take (R-Q25).

    Raises:
        CatalogDenied: the areas may not add products.
    """
    require(areas, "add_product")
    return await parties.categories(conn)


@dataclass(frozen=True)
class PriceLine:
    """A supplier's latest price of a product; ``supplier`` is its short name."""

    party_id: int
    supplier: str
    amount: Decimal
    currency: str
    unit: str | None
    priced_on: date
    source: str
    source_ref: str | None
    includes_igv: bool


@dataclass(frozen=True)
class CostPrice:
    """A supplier's price as a quotation's cost needs it."""

    supplier: str
    amount: Decimal
    currency: str
    priced_on: date
    includes_igv: bool


@dataclass(frozen=True)
class CostPrices:
    """A product's newest prices, all of one date, and its factor."""

    factor: int
    prices: tuple[CostPrice, ...]


@dataclass(frozen=True)
class PriceRequest:
    """A price to add; its unit is the product's purchase unit (R-C17)."""

    product_id: int
    party_id: int
    amount: Decimal
    currency: str
    priced_on: date
    source: str
    source_ref: str | None
    includes_igv: bool = False
    corrects_id: int | None = None


async def search(
    conn: AsyncConnection[Any],
    areas: AbstractSet[str],
    text: str,
    *,
    offset: int = 0,
    limit: int = catalog_search.PAGE_SIZE,
) -> list[Hit]:
    """Return one page of the records the areas may view that match ``text`` (R-C4).

    Raises:
        CatalogDenied: the areas may view no kind of record.
    """
    kinds = {kind for kind, action in _SEARCH_RIGHTS if allowed(areas, action)}
    if not kinds:
        raise CatalogDenied("view_products")
    return await catalog_search.search(conn, text, kinds=kinds, offset=offset, limit=limit)


async def search_customers(
    conn: AsyncConnection[Any],
    areas: AbstractSet[str],
    text: str,
    *,
    offset: int = 0,
    limit: int = catalog_search.PAGE_SIZE,
) -> list[Hit]:
    """Return one page of the customers that match ``text`` (R-C4, R-Q18).

    :func:`search` lists suppliers first, so its first page can hold no customer.

    Raises:
        CatalogDenied: the areas may not view customers.
    """
    require(areas, "view_customers")
    return await catalog_search.search(conn, text, kinds={"customer"}, offset=offset, limit=limit)


#: What a payee viewer sees of a party; a field added to ``Party`` later is hidden until listed here.
_REDUCED_FIELDS = frozenset(
    {"id", "kind", "short_name", "legal_name", "ruc"}
    | {"sunat_estado", "sunat_condicion", "sunat_checked_at", "verification", "hidden_at"}
)
#: The empty value of a hidden field that is not optional; every other hidden field is None.
_BLANKS: dict[str, Any] = {"currency": "", "emails": (), "created_at": datetime.min.replace(tzinfo=UTC)}


async def search_suppliers(
    conn: AsyncConnection[Any],
    areas: AbstractSet[str],
    text: str,
    *,
    offset: int = 0,
    limit: int = catalog_search.PAGE_SIZE,
) -> list[Hit]:
    """Return one page of the suppliers that match ``text`` (R-C4, R-Q18).

    Raises:
        CatalogDenied: the areas may not view suppliers.
    """
    require(areas, "view_suppliers")
    return await catalog_search.search(conn, text, kinds={"supplier"}, offset=offset, limit=limit)


async def supplier_contacts(
    conn: AsyncConnection[Any], areas: AbstractSet[str], party_id: int
) -> list[parties.Contact]:
    """Return a supplier's visible contacts, oldest first; none for any other party (R-Q18, R-Q56).

    Raises:
        CatalogDenied: the areas may not view suppliers.
    """
    require(areas, "view_suppliers")
    if await _party_of_kind(conn, party_id, "supplier") is None:
        return []
    return await parties.contacts(conn, party_id)


async def party_branches(
    conn: AsyncConnection[Any], areas: AbstractSet[str], party_id: int
) -> list[parties.Branch]:
    """Return a supplier's visible branches, oldest first; none for any other party (R-Q18, R-Q55).

    Raises:
        CatalogDenied: the areas may not view suppliers.
    """
    require(areas, "view_suppliers")
    if await _party_of_kind(conn, party_id, "supplier") is None:
        return []
    return await parties.branches(conn, party_id)


async def delivery_branches(conn: AsyncConnection[Any], areas: AbstractSet[str]) -> list[parties.Branch]:
    """Return the branches of any party that stores goods or loads containers (R-Q18, R-Q55).

    Raises:
        CatalogDenied: the areas may not view suppliers.
    """
    require(areas, "view_suppliers")
    return await parties.branches_with_service(conn, DELIVERY_SERVICES)


async def loading_branches(conn: AsyncConnection[Any], areas: AbstractSet[str]) -> list[parties.Branch]:
    """Return the branches of any party that load containers (R-E6).

    Raises:
        CatalogDenied: the areas may not view suppliers.
    """
    require(areas, "view_suppliers")
    return await parties.branches_with_service(conn, DELIVERY_SERVICES[:1])


def host_anexos(erp: ErpConfig) -> Sequence[Any]:  # the host file's YAML
    """The company's anexos as ``erp.yaml`` gives them; a reader follows :data:`ANEXOS_KEY` (R-E6)."""
    anexos: Sequence[Any] = erp.modules.get("catalog", {}).get("company_anexos", [])
    return anexos


async def get_branch(
    conn: AsyncConnection[Any], areas: AbstractSet[str], branch_id: int
) -> parties.Branch | None:
    """Return one branch, hidden or not, so a stored delivery place still has its name (R-Q18, R-Q55).

    Raises:
        CatalogDenied: the areas may not view suppliers.
    """
    require(areas, "view_suppliers")
    return await parties.get_branch(conn, branch_id)


async def suppliers_in_category(
    conn: AsyncConnection[Any], areas: AbstractSet[str], category_id: int
) -> list[Party]:
    """Return the visible suppliers with a live price in the category, by name (R-Q18, R-Q51).

    Raises:
        CatalogDenied: the areas may not view prices.
    """
    require(areas, "view_prices")
    party_ids = await prices.suppliers_in_category(conn, category_id)
    return [await _priced_supplier(conn, party_id) for party_id in party_ids]


def _reduced(party: Party) -> Party:
    hidden = (f.name for f in fields(party) if f.name not in _REDUCED_FIELDS)
    blanks: dict[str, Any] = {name: _BLANKS.get(name) for name in hidden}
    return replace(party, **blanks)


async def get_supplier(conn: AsyncConnection[Any], areas: AbstractSet[str], party_id: int) -> Party | None:
    """Return the supplier, or a vendor for a payee viewer, hidden or not; None for any other party.

    Someone who may view only payees gets the reduced view (least privilege, E-D048, coordinator decision
    2026-12-01): names, RUC and status fields. Everything else is empty.

    A supplier viewer without ``view_bank`` gets no bank account (R-E6).

    Raises:
        CatalogDenied: the areas may view neither suppliers nor payees, or ask for a vendor
            without ``view_payees``.
    """
    if not (allowed(areas, "view_suppliers") or allowed(areas, "view_payees")):
        raise CatalogDenied("view_suppliers")
    party = await parties.get_party(conn, party_id)
    if party is None or party.kind not in {"supplier", "vendor"}:
        return None
    if party.kind == "vendor":
        require(areas, "view_payees")
    if not allowed(areas, "view_suppliers"):
        return _reduced(party)
    return party if allowed(areas, "view_bank") else replace(party, bank=None)


async def get_customer(conn: AsyncConnection[Any], areas: AbstractSet[str], party_id: int) -> Party | None:
    """Return the customer, hidden or not, or None when ``party_id`` is not one.

    Raises:
        CatalogDenied: the areas may not view customers.
    """
    require(areas, "view_customers")
    return await _party_of_kind(conn, party_id, "customer")


@dataclass(frozen=True)
class CustomerAddress:
    """A customer that lists an address; ``contact_name`` is its contact with that address, if any."""

    customer: Party
    contact_name: str | None


async def customers_by_email(
    conn: AsyncConnection[Any], areas: AbstractSet[str], email: str
) -> list[CustomerAddress]:
    """Return the visible customers whose card lists ``email``, compared without case (E-D361).

    Raises:
        CatalogDenied: the areas may not view customers.
    """
    require(areas, "view_customers")
    found = []
    for customer in await parties.customers_with_email(conn, email):
        names = (
            contact.name
            for contact in await parties.contacts(conn, customer.id)
            if (contact.email or "").lower() == email.lower()
        )
        found.append(CustomerAddress(customer, next(names, None)))
    return found


async def get_product(conn: AsyncConnection[Any], areas: AbstractSet[str], product_id: int) -> Product | None:
    """Return the product ``product_id`` stands for after its merges; it may be hidden (R-C16).

    Raises:
        CatalogDenied: the areas may not view products.
    """
    require(areas, "view_products")
    return await products.live_product(conn, product_id)


async def visible_product_ids(
    conn: AsyncConnection[Any], areas: AbstractSet[str], *, offset: int, limit: int
) -> list[int]:
    """Return one page of the visible product ids, ordered by name without accents or case (R-PD3).

    Raises:
        CatalogDenied: the areas may not view products.
    """
    require(areas, "view_products")
    return [product.id for product in await products.list_products(conn, offset=offset, limit=limit)]


async def set_net_weight(
    conn: AsyncConnection[Any],
    areas: AbstractSet[str],
    product_id: int,
    net_weight_kg: Decimal,
    *,
    actor: str,
    now: datetime,
) -> None:
    """Set the net weight of one export unit of the product ``product_id`` stands for (R-E22).

    Raises:
        CatalogDenied: the areas may not set it.
        LookupError: there is no such product.
        ValueError: the weight is not above 0 and under 1,000 kg.
    """
    require(areas, "set_net_weight")
    if not 0 < net_weight_kg < NET_WEIGHT_LIMIT_KG:
        raise ValueError("a net weight is above 0 and under 1,000 kg")
    product = await products.live_product(conn, product_id)
    if product is None:
        raise LookupError(f"no product {product_id}")
    await products.set_net_weight(conn, product.id, net_weight_kg, actor=actor, now=now)


async def suppliers_for_product(
    conn: AsyncConnection[Any], areas: AbstractSet[str], product_id: int
) -> list[Party]:
    """Return the visible suppliers with a live price for the product, newest price first (R-C17).

    Hidden suppliers are left out, as a quote is not asked of them; ``latest_prices`` keeps them.
    A merged product stands for the one it was merged into (R-C16).

    Raises:
        CatalogDenied: the areas may not view prices.
        LookupError: there is no such product.
    """
    require(areas, "view_prices")
    product = await _live_product(conn, product_id)
    party_ids = await prices.suppliers_for(conn, product.id)
    priced = [await _priced_supplier(conn, party_id) for party_id in party_ids]
    return [party for party in priced if party.hidden_at is None]


async def latest_prices(
    conn: AsyncConnection[Any], areas: AbstractSet[str], product_id: int
) -> list[PriceLine]:
    """Return each supplier's latest price of the product, by supplier name (R-C17).

    A merged product stands for the one it was merged into (R-C16).

    Raises:
        CatalogDenied: the areas may not view prices.
        LookupError: there is no such product.
    """
    require(areas, "view_prices")
    product = await _live_product(conn, product_id)
    lines = []
    for price in await prices.latest_prices(conn, product.id):
        supplier = await _priced_supplier(conn, price.party_id)
        lines.append(
            PriceLine(
                party_id=price.party_id,
                supplier=supplier.short_name,
                amount=price.amount,
                currency=price.currency,
                unit=price.unit,
                priced_on=price.priced_on,
                source=price.source,
                source_ref=price.source_ref,
                includes_igv=price.includes_igv,
            )
        )
    return lines


async def cost_supplier(conn: AsyncConnection[Any], areas: AbstractSet[str], party_id: int) -> str:
    """The supplier's short name beside a cost, for who may read :func:`cost_prices` (R-Q26).

    Raises:
        CatalogDenied: the areas are neither Ventas nor may view prices.
    """
    if "ventas" not in areas:
        require(areas, "view_prices")
    return (await _priced_supplier(conn, party_id)).short_name


async def cost_prices(conn: AsyncConnection[Any], areas: AbstractSet[str], product_id: int) -> CostPrices:
    """Return the newest prices of the product, for the cost of a quotation (R-Q26, R-Q18).

    Ventas may, without ``view_prices``, which would open the price history in Catálogo.

    Raises:
        CatalogDenied: the areas are neither Ventas nor may view prices.
        LookupError: there is no such product.
    """
    if "ventas" not in areas:
        require(areas, "view_prices")
    product = await _live_product(conn, product_id)
    latest = await prices.latest_prices(conn, product.id)
    newest = max((price.priced_on for price in latest), default=None)
    found = []
    for price in latest:
        if price.priced_on != newest:
            continue
        supplier = await _priced_supplier(conn, price.party_id)
        found.append(
            CostPrice(supplier.short_name, price.amount, price.currency, price.priced_on, price.includes_igv)
        )
    return CostPrices(product.factor, tuple(found))


async def create_product(
    conn: AsyncConnection[Any],
    areas: AbstractSet[str],
    request: ProductRequest,
    *,
    matching: Matching,
    actor: str,
    now: datetime,
) -> tuple[Product, Match]:
    """Return the product the request's name stands for, adding what is new (R-C14).

    An ``exact`` match writes nothing; an ``alias`` match adds the name to the matched
    product; otherwise a product is added with the matcher's doubts about it. In the first
    two cases the request's category, units and factor are not used.

    Raises:
        CatalogDenied: the areas may not add products.
        ValueError: ``request.party_id`` is not a supplier, or the name is new and
            ``request.category_id`` is not a visible catalog category.
    """
    require(areas, "add_product")
    if request.party_id is not None:
        await _require_supplier(conn, request.party_id)
    return await adding.create(conn, request, matching, actor=actor, now=now)


async def add_price(
    conn: AsyncConnection[Any],
    areas: AbstractSet[str],
    request: PriceRequest,
    *,
    actor: str,
    now: datetime,
) -> Price:
    """Add a price, or a correction of one, in the product's purchase unit (R-C17).

    A price of a merged product goes to the one it was merged into (R-C16).

    Raises:
        CatalogDenied: the areas may not add prices.
        LookupError: there is no such product.
        ValueError: ``party_id`` is not a supplier, or ``corrects_id`` is not a price that this
            one can correct.
    """
    require(areas, "add_price")
    product = await _live_product(conn, request.product_id)
    await _require_supplier(conn, request.party_id)
    price = NewPrice(
        product_id=product.id,
        party_id=request.party_id,
        amount=request.amount,
        currency=request.currency,
        unit=product.purchase_unit,
        priced_on=request.priced_on,
        source=request.source,
        source_ref=request.source_ref,
        includes_igv=request.includes_igv,
        corrects_id=request.corrects_id,
    )
    return await prices.add_price(conn, price, actor=actor, now=now)


async def set_quote_email(
    conn: AsyncConnection[Any],
    areas: AbstractSet[str],
    party_id: int,
    email: str,
    *,
    actor: str,
    now: datetime,
) -> None:
    """Set or replace the address a supplier is asked for quotes at (R-Q18).

    Raises:
        CatalogDenied: the areas may not edit suppliers.
        ValueError: ``email`` is not one address, or ``party_id`` is not a supplier.
    """
    require(areas, "edit_supplier")
    _require_address(email)
    await _require_supplier(conn, party_id)
    await parties.update_party(conn, party_id, {"quote_email": email.lower()}, actor=actor, now=now)


async def add_vendor_email(
    conn: AsyncConnection[Any],
    areas: AbstractSet[str],
    party_id: int,
    email: str,
    *,
    actor: str,
    now: datetime,
) -> bool:
    """Add one address to a vendor's list and say whether it was new (E-D890); at most nine.

    Raises:
        CatalogDenied: the areas are not the admin's.
        vendor_mail.TooManyAddresses: the vendor already lists the most.
        ValueError: ``email`` is not one address, ``party_id`` is not a vendor, or it has no RUC.
    """
    return await vendor_mail.add_email(conn, areas, party_id, email, actor=actor, now=now)


#: What :func:`list_receipt_address` says: listed, listed already, or refused (E-D894).
ADDRESS_LISTED: Final = vendor_mail.LISTED
ADDRESS_ALREADY: Final = vendor_mail.ALREADY
ADDRESS_FULL: Final = vendor_mail.FULL
ADDRESS_ON_ANOTHER: Final = vendor_mail.ON_ANOTHER
ADDRESS_HAS_RUC: Final = vendor_mail.HAS_RUC


async def list_receipt_address(  # noqa: PLR0913  # one act, each value is needed by its audit line
    conn: AsyncConnection[Any],
    areas: AbstractSet[str],
    party_id: int,
    email: str,
    *,
    actor: str,
    now: datetime,
    via: str,
    detail: dict[str, Any],
) -> str:
    """List the address a receipt from abroad came from on its seller when the seller has no RUC (E-D894).

    ``via`` is ``"abroad_mail"`` (the first "Sí" of R-G80) or ``"pickup"`` (an earlier link); ``detail`` is
    what the audit line says about the mail and the expense, never the address. A refusal (the cap of nine, an
    address on another vendor, a seller with a RUC) is returned, not raised, so the expense that came with it
    still saves.

    Raises:
        CatalogDenied: the areas are not the admin's.
        ValueError: ``email`` is not one address, or ``party_id`` is not a vendor.
    """
    return await vendor_mail.list_for_receipt(
        conn, areas, party_id, email, actor=actor, now=now, via=via, detail=detail
    )


#: A visible vendor that lists an address, with when it was listed (E-D894).
VendorHolder = vendor_mail.Holder


async def address_listing_fits(conn: AsyncConnection[Any], party_id: int | None, email: str) -> bool:
    """Whether listing ``email`` for a receipt would work for this vendor (E-D894); nothing is written."""
    return await vendor_mail.listing_fits(conn, party_id, email)


async def vendors_holding_address(
    conn: AsyncConnection[Any], areas: AbstractSet[str], address: str
) -> list[VendorHolder]:
    """Return the visible vendors that list ``address`` and when each listed it (E-D894, R-G81).

    Raises:
        CatalogDenied: the areas are not the admin's.
    """
    return await vendor_mail.holders_of(conn, areas, address)


async def remove_vendor_email(
    conn: AsyncConnection[Any],
    areas: AbstractSet[str],
    party_id: int,
    email: str,
    *,
    actor: str,
    now: datetime,
) -> bool:
    """Take one address off a vendor's list and say whether it was there (E-D890).

    Raises:
        CatalogDenied: the areas are not the admin's.
        ValueError: ``party_id`` is not a vendor.
    """
    return await vendor_mail.remove_email(conn, areas, party_id, email, actor=actor, now=now)


async def add_customer_email(
    conn: AsyncConnection[Any],
    areas: AbstractSet[str],
    party_id: int,
    email: str,
    *,
    actor: str,
    now: datetime,
) -> None:
    """Add an address to a customer's, keeping the others (R-Q18).

    Raises:
        CatalogDenied: the areas may not edit customers.
        ValueError: ``email`` is not one address, or ``party_id`` is not a customer.
    """
    require(areas, "edit_customer")
    _require_address(email)
    if await _party_of_kind(conn, party_id, "customer") is None:
        raise ValueError(f"party {party_id} is not a customer")
    await parties.add_email(conn, party_id, email, actor=actor, now=now)


@dataclass(frozen=True)
class AddressFix:
    """A corrected address, and the addresses that bounced: only one of those is replaced."""

    email: str
    bounced: Collection[str]


async def correct_customer_email(
    conn: AsyncConnection[Any],
    areas: AbstractSet[str],
    party_id: int,
    fix: AddressFix,
    *,
    actor: str,
    now: datetime,
) -> None:
    """Give a customer a corrected address: it replaces its only address if that bounced, else it is added.

    Raises:
        CatalogDenied: the areas may not edit customers.
        ValueError: ``fix.email`` is not one address, or ``party_id`` is not a customer.
    """
    require(areas, "edit_customer")
    _require_address(fix.email)
    if await _party_of_kind(conn, party_id, "customer") is None:
        raise ValueError(f"party {party_id} is not a customer")
    await parties.correct_email(conn, party_id, fix.email, bounced=fix.bounced, actor=actor, now=now)


def _require_address(email: str) -> None:
    if not is_mail_address(email):
        raise ValueError("not an email address")


@dataclass(frozen=True)
class VendorInvalid:
    """The text is not a RUC; ``reason`` says why."""

    reason: RucProblem


@dataclass(frozen=True)
class VendorExisting:
    """A supplier or vendor already has the RUC; nothing was written."""

    party: Party


@dataclass(frozen=True)
class VendorNotFound:
    """The port refused the RUC as invalid; nothing was written."""


@dataclass(frozen=True)
class VendorCreated:
    """The vendor that was added."""

    party: Party


@dataclass(frozen=True)
class VendorRequest:
    """A vendor to add: its short name and, when it has one, the RUC the person typed."""

    short_name: str
    ruc: str | None


VendorResult = VendorInvalid | VendorExisting | VendorNotFound | VendorCreated


async def create_vendor(
    conn: AsyncConnection[Any],
    areas: AbstractSet[str],
    port: SunatPort,
    request: VendorRequest,
    *,
    actor: str,
    now: datetime,
) -> VendorResult:
    """Add a vendor, checking its RUC with SUNAT when it has one (E-D046, R-C5, R-C6).

    Without a RUC only the short name is saved. When SUNAT cannot answer the vendor is saved
    ``unverified`` and the daily recheck completes it (R-C21).

    Raises:
        CatalogDenied: the areas may not add vendors.
    """
    require(areas, "add_vendor")
    name = request.short_name
    if request.ruc is None:
        return VendorCreated(await parties.add_vendor(conn, NewVendor(name), actor=actor, now=now))
    outcome = await lookup_supplier(conn, port, request.ruc)
    match outcome:
        case Invalid(reason=reason):
            return VendorInvalid(reason)
        case Existing(party=party):
            return VendorExisting(party)
        case Unknown():
            return VendorNotFound()
        case Found(facts=facts):
            new = NewVendor(
                name,
                ruc=facts.ruc,
                legal_name=facts.legal_name,
                estado=facts.estado,
                condicion=facts.condicion,
                address=facts.address,
                verification=verification_for(facts),
                checked_at=now,
            )
        case NotInPadron() | NoAnswer():
            digits = "".join(char for char in request.ruc if char.isdigit())
            new = NewVendor(name, ruc=digits, verification=verification_for(None))
        case _:
            assert_never(outcome)
    return VendorCreated(await parties.add_vendor(conn, new, actor=actor, now=now))


async def vendor_by_ruc(conn: AsyncConnection[Any], areas: AbstractSet[str], ruc: str) -> Party | None:
    """Return the party that holds ``ruc``, or None; nothing is written and SUNAT is not asked (R-G60).

    It is the party ``create_vendor`` would answer as ``VendorExisting``: of any kind, a customer
    too, hidden or not. The caller decides what a kind other than ``supplier`` or ``vendor``, or a
    hidden party, means.

    Raises:
        CatalogDenied: the areas may not add vendors.
    """
    require(areas, "add_vendor")
    return await parties.party_by_ruc(conn, ruc)


async def categories(
    conn: AsyncConnection[Any], areas: AbstractSet[str], purpose: Literal["catalog", "expenses"]
) -> list[parties.Category]:
    """Return the visible categories of the visible groups of ``purpose``, by group then name (E-D046).

    Raises:
        CatalogDenied: the areas may not pick categories.
    """
    require(areas, "pick_categories")
    return await parties.categories(conn, purpose=purpose)


def open_catalog(areas: AbstractSet[str]) -> Button | None:
    """Return the button that opens the catalog screens, for a holder of ``catalogo`` (R-C3)."""
    if ids.AREA not in areas:
        return None
    return Button(id=OPEN_BUTTON_ID, title=AREA_TITLES[ids.AREA])


def report_message(
    report: LoadReport, stored: Iterable[StoredText], *, text_id: str = "CA-030"
) -> tuple[str, tuple[Button, ...]]:
    """Return the admin's message about a load and its buttons (R-C24).

    ``text_id`` is CA-030 for a finished load, CA-578 for one that stopped early.

    ``stored`` are the changed texts: this runs outside the bot's process, so it has no live mapping.
    """
    texts = LiveTexts([CATALOG])
    texts.load(row for row in stored if row.text_id in CATALOG.entries)
    if report.first_date is None or report.last_date is None:
        period = _NO_PERIOD
    else:
        period = f"{month(report.first_date)} \u2013 {month(report.last_date)}"
    text = texts[text_id].format(
        period=period,
        suppliers=report.suppliers_new,
        verified=report.suppliers_verified,
        descriptions=report.rows,
        products=report.products_new,
        prices=report.prices_new,
        doubts=report.doubts_new,
        skipped=len(report.files_skipped),
        scans=report.files_scans,
    )
    buttons = (
        Button(id=ids.button_id("doubts"), title=texts[LOAD_REVIEW]),
        Button(id=ids.button_id("loadsum"), title=texts[LOAD_SUMMARY]),
        Button(id=ids.button_id("doubts", "later"), title=texts[LATER]),
    )
    return f"{heading(ids.AREA)}\n{text}", buttons


async def _party_of_kind(conn: AsyncConnection[Any], party_id: int, kind: str) -> Party | None:
    party = await parties.get_party(conn, party_id)
    return party if party is not None and party.kind == kind else None


async def _require_supplier(conn: AsyncConnection[Any], party_id: int) -> None:
    if await _party_of_kind(conn, party_id, "supplier") is None:
        raise ValueError(f"party {party_id} is not a supplier")


async def _live_product(conn: AsyncConnection[Any], product_id: int) -> Product:
    product = await products.live_product(conn, product_id)
    if product is None:
        raise LookupError(f"no product {product_id}")
    return product


async def _priced_supplier(conn: AsyncConnection[Any], party_id: int) -> Party:
    party = await parties.get_party(conn, party_id)
    if party is None:
        raise LookupError(f"no party {party_id}")
    return party


async def _stored_product(conn: AsyncConnection[Any], product_id: int) -> Product:
    product = await products.get_product(conn, product_id)
    if product is None:
        raise LookupError(f"no product {product_id}")
    return product
