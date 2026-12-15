"""The catalog's seed file: a reviewed, local way into the catalog next to the Drive and mail load (R-C28).

``read_seed`` validates the file strictly and reports every problem at once; ``seed_files`` turns it into
the load files ``first_load`` already knows, one per supplier, so a seed gets the same RUC checks, matcher,
history and audit as a source load. The file's content is never logged: errors name a place, not a value.
"""

from __future__ import annotations

import asyncio
import json
import textwrap
from collections import Counter
from collections.abc import AsyncGenerator, Callable
from datetime import date
from decimal import Decimal
from pathlib import Path
from typing import Annotated, Final, Literal

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, ValidationError, model_validator

from invoicebot.catalog_load.command import LoadRun, run_load
from invoicebot.channels.base import TEXT_MAX_CHARS
from invoicebot.config.models import Config
from invoicebot.kernel.mail_address import is_mail_address
from invoicebot.kernel.untrusted import replace_unsafe_chars
from invoicebot.modules.catalog.api import CatalogSettings, LoadFile, LoadRow, LoadSupplier
from invoicebot.settings import Settings

#: A seed file bigger than this is refused before it is read (R-9.x: cap untrusted input).
SEED_MAX_BYTES: Final = 5 * 1024 * 1024
SEED_SOURCE: Final = "seed"
#: The seed's unit words and the UBL code the load already maps each to.
UNIT_CODES: Final = {"unidad": "NIU", "caja": "BX", "paquete": "PK", "kg": "KGM", "l": "LTR"}
#: The most messages the doubts take: the channel holds only so many for a closed window.
DOUBT_MESSAGES_MAX: Final = 5
#: Room a doubts message keeps for the line that says how many were left.
_DOUBT_MESSAGE_CHARS: Final = TEXT_MAX_CHARS - 100
#: A longer doubt is split; each of these characters is at most two of the channel's units.
_DOUBT_PIECE_CHARS: Final = _DOUBT_MESSAGE_CHARS // 2

type Text = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=500)]


class SeedError(ValueError):
    """The seed cannot be used; ``errors`` name every place that is wrong, never a value."""

    def __init__(self, errors: list[str]) -> None:
        super().__init__(f"seed file refused: {len(errors)} problem(s)")
        self.errors = errors


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class SeedSupplier(_Strict):
    """A supplier of the seed; ``key`` ties its products to it.

    The catalog has no place for a supplier's trade names or notes, nor a product's pack, so the seed
    refuses them (an unknown key, named by place) and nobody believes they were kept (E-D691).
    """

    key: Text
    name: Text
    ruc: Annotated[str, StringConstraints(pattern=r"^\d{11}$")] | None = None
    kind: Literal["goods", "service", "expense"]
    emails: tuple[Text, ...] = ()
    category: Text | None = None

    @model_validator(mode="after")
    def _emails_are_addresses(self) -> SeedSupplier:
        if not all(is_mail_address(address) for address in self.emails):
            raise ValueError("emails must be addresses")
        return self


class SeedProduct(_Strict):
    """A line a supplier sold, as the seed saw it."""

    supplier_key: Text
    description: Text
    canonical: Text | None = None
    unit: Literal["unidad", "caja", "paquete", "kg", "l"]
    cost: Decimal | None = Field(default=None, gt=0)
    currency: Literal["PEN", "USD"]
    includes_igv: bool = False
    seen_on: date | None = None
    source_ref: Text


class SeedDoubt(_Strict):
    """A borderline merge the owner decides in the chat."""

    text: Text
    options: tuple[Text, ...] = ()


class Seed(_Strict):
    """Seed schema v1."""

    version: Literal[1]
    suppliers: tuple[SeedSupplier, ...] = ()
    products: tuple[SeedProduct, ...] = ()
    doubts: tuple[SeedDoubt, ...] = ()


def _problem_places(error: ValidationError) -> list[str]:
    return [
        f"{'.'.join(replace_unsafe_chars(str(part)) for part in item['loc'])}: {item['type']}"
        for item in error.errors()
    ]


def _records(raw: object, name: str) -> list[tuple[int, dict[str, object]]]:
    """Return the objects listed under ``name``, with their place, from a file that may break the schema."""
    listed = raw.get(name) if isinstance(raw, dict) else None
    if not isinstance(listed, list):
        return []
    return [(index, item) for index, item in enumerate(listed) if isinstance(item, dict)]


def _word(record: dict[str, object], name: str) -> str | None:
    """Return the text of ``name`` as the schema would read it, or None when it is not a usable text."""
    value = record.get(name)
    return (value.strip() or None) if isinstance(value, str) else None


def _cross_problems(raw: object) -> list[str]:
    """List the duplicates and unknown references, reading the raw file so schema errors do not hide them."""
    problems: list[str] = []
    suppliers = _records(raw, "suppliers")
    key_count = Counter(_word(supplier, "key") for _, supplier in suppliers)
    ruc_count = Counter(_word(supplier, "ruc") for _, supplier in suppliers)
    for index, supplier in suppliers:
        key, ruc = _word(supplier, "key"), _word(supplier, "ruc")
        if key is not None and key_count[key] > 1:
            problems.append(f"suppliers.{index}.key: duplicate")
        if ruc is not None and ruc_count[ruc] > 1:
            problems.append(f"suppliers.{index}.ruc: duplicate")
    # Without a list of suppliers every reference would look unknown.
    if isinstance(raw, dict) and isinstance(raw.get("suppliers", []), list):
        problems.extend(
            f"products.{index}.supplier_key: unknown"
            for index, product in _records(raw, "products")
            if (key := _word(product, "supplier_key")) is not None and key not in key_count
        )
    return problems


def read_seed(path: Path) -> Seed:
    """Read and validate the seed file at ``path``.

    Raises:
        SeedError: the file is too big, is not a JSON object or breaks the schema; every problem is listed.
        OSError: the file cannot be read.
    """
    with path.open("rb") as handle:
        content = handle.read(SEED_MAX_BYTES + 1)
    if len(content) > SEED_MAX_BYTES:
        raise SeedError(["file: too big"])
    try:
        raw = json.loads(content.decode("utf-8"))
    except (ValueError, RecursionError) as err:  # bad JSON, bad UTF-8, or an integer over the digit limit
        raise SeedError([f"file: not JSON ({type(err).__name__})"]) from err
    try:
        seed = Seed.model_validate(raw)
    except ValidationError as err:
        raise SeedError(_problem_places(err) + _cross_problems(raw)) from err
    problems = _cross_problems(raw)
    if problems:
        raise SeedError(problems)
    return seed


def _supplier_of(supplier: SeedSupplier) -> LoadSupplier:
    return LoadSupplier(
        key=supplier.key,
        name=supplier.name,
        ruc=supplier.ruc,
        kind=supplier.kind,
        emails=tuple(address.lower() for address in supplier.emails),
        category=supplier.category,
    )


def _row_of(product: SeedProduct, supplier: SeedSupplier, number: int, line: int) -> LoadRow:
    return LoadRow(
        source=SEED_SOURCE,
        file_ref=product.source_ref,
        file_name=f"proveedor {number}",
        line=line,
        supplier_ruc=supplier.ruc,
        supplier_name=supplier.name,
        description=product.canonical or product.description,
        unit_code=UNIT_CODES[product.unit],
        amount=product.cost,
        currency=product.currency,
        priced_on=product.seen_on,
        includes_igv=product.includes_igv,
        supplier_key=supplier.key,
        category=supplier.category,
    )


async def seed_files(seed: Seed) -> AsyncGenerator[LoadFile, None]:
    """Yield one load file per supplier: the supplier first, then its products in the file's order."""
    for number, supplier in enumerate(seed.suppliers, start=1):
        rows = tuple(
            _row_of(product, supplier, number, line)
            for line, product in enumerate(seed.products, start=1)
            if product.supplier_key == supplier.key
        )
        yield LoadFile(
            source=SEED_SOURCE,
            file_ref=supplier.key,
            file_name=f"proveedor {number}",
            rows=rows,
            suppliers=(_supplier_of(supplier),),
        )


def _units(text: str) -> int:
    """Return the length the channel counts: UTF-16 units."""
    return len(text.encode("utf-16-le")) // 2


def _appended(messages: list[str], pieces: list[str]) -> list[str]:
    """Return ``messages`` with ``pieces`` added as lines, opening a new message when one is full."""
    result = list(messages)
    for piece in pieces:
        joined = f"{result[-1]}\n{piece}"
        if _units(joined) <= _DOUBT_MESSAGE_CHARS:
            result[-1] = joined
        else:
            result.append(piece)
    return result


def doubts_messages(seed: Seed) -> tuple[str, ...]:
    """Return the messages that give the owner the seed's doubts; the last says how many did not fit."""
    if not seed.doubts:
        return ()
    messages = ["Dudas de la carga:"]
    for number, doubt in enumerate(seed.doubts, start=1):
        options = "; ".join(doubt.options)
        line = f"{number}. {doubt.text}" + (f" ({options})" if options else "")
        added = _appended(
            messages, textwrap.wrap(line, _DOUBT_PIECE_CHARS, expand_tabs=False, replace_whitespace=False)
        )
        if len(added) > DOUBT_MESSAGES_MAX:
            messages[-1] += f"\ny {len(seed.doubts) - number + 1} más en el archivo"
            break
        messages = added
    return tuple(messages)


def _category_places(seed: Seed) -> dict[str, tuple[str, ...]]:
    """Return each category the seed names with the places that name it, to report one without its name."""
    places: dict[str, tuple[str, ...]] = {}
    for index, supplier in enumerate(seed.suppliers):
        if supplier.category:
            place = f"suppliers.{index}.category"
            places[supplier.category] = (*places.get(supplier.category, ()), place)
    return places


async def run_import(
    settings: Settings,
    cfg: Config,
    catalog: CatalogSettings,
    path: Path,
    *,
    dry_run: bool,
    show: Callable[[str], None],
) -> int:
    """Import the seed file at ``path``; return 0 when done, 1 when the file or catalog cannot be used.

    Reads only the file. Every row is recorded under the owner (R-C28); a dry run writes nothing.
    """
    try:
        seed = await asyncio.to_thread(read_seed, path)
    except SeedError as err:
        for problem in err.errors:
            show(problem)
        return 1
    except OSError as err:
        show(f"catalog-import: the file could not be read ({type(err).__name__})")
        return 1
    run = LoadRun(
        "",
        dry_run,
        actor=cfg.owner.profile,
        notes=doubts_messages(seed),
        category_places=_category_places(seed),
    )
    show(f"dudas del archivo: {len(seed.doubts)}")
    return await run_load(
        settings, cfg, catalog, run, files=lambda _s, _c, _k, _r: seed_files(seed), show=show
    )


__all__ = ["Seed", "SeedError", "doubts_messages", "read_seed", "run_import", "seed_files"]
