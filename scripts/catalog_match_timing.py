#!/usr/bin/env python3
"""Time a typed ``create`` against a large synthetic catalog (E3b Step 19).

Usage: ``TEST_DATABASE_URL=... catalog_match_timing.py [products] [runs]``. Builds ``products`` generated
products (default 5000) inside a transaction that is rolled back, times ``runs`` typed ``create`` calls
without a candidate pool (default 20) and prints the median and the 95th percentile in milliseconds.
"""

from __future__ import annotations

import asyncio
import os
import statistics
import sys
import time
from datetime import UTC, datetime
from typing import Any

from psycopg import AsyncConnection

from invoicebot.modules.catalog import adding, parties, products
from invoicebot.modules.catalog.normalize import load_dictionary, normalize
from invoicebot.modules.catalog.products import NewProduct
from invoicebot.modules.catalog.settings import CatalogSettings

DEFAULT_PRODUCTS = 5000
DEFAULT_RUNS = 20
FIRST_GROUP_QUERY = "SELECT id FROM catalog_groups ORDER BY id LIMIT 1"
PERCENTILE_95 = 0.95
SYNTHETIC_WORDS = (
    "aji",
    "panca",
    "palta",
    "hass",
    "mango",
    "kent",
    "uva",
    "red",
    "globe",
    "caja",
    "bolsa",
    "kg",
)
NOW = datetime(2026, 12, 1, 13, 10, tzinfo=UTC)


def synthetic_name(index: int) -> str:
    """Return a generated product name that is distinct for each index."""
    first = SYNTHETIC_WORDS[index % len(SYNTHETIC_WORDS)]
    second = SYNTHETIC_WORDS[(index // len(SYNTHETIC_WORDS)) % len(SYNTHETIC_WORDS)]
    return f"{first} {second} lote {index}"


async def measure(conn: AsyncConnection[Any], product_count: int, runs: int) -> list[float]:
    """Add ``product_count`` products, then return the seconds each of ``runs`` typed ``create`` calls took.

    Writes go to the caller's transaction; the caller rolls it back.
    """
    settings = CatalogSettings()
    dictionary = load_dictionary(settings.dictionary)
    matching = adding.Matching(settings, dictionary)
    cur = await conn.execute(FIRST_GROUP_QUERY)
    row = await cur.fetchone()
    if row is None:
        raise RuntimeError("the database has no catalog group; run the migrations first")
    category = await parties.add_category(conn, row[0], "Tiempos", actor="timing", now=NOW)
    for index in range(product_count):
        name = synthetic_name(index)
        new_product = NewProduct(
            name=name,
            category_id=category.id,
            purchase_unit="caja",
            export_unit="caja",
            factor=1,
            merge_key=normalize(name, dictionary).key,
            source="typed",
            party_id=None,
        )
        await products.add_product(conn, new_product, actor="timing", now=NOW)
    durations: list[float] = []
    for run in range(runs):
        request = adding.ProductRequest(
            name=f"producto nuevo medido {run}",
            category_id=category.id,
            purchase_unit="caja",
            export_unit="caja",
            factor=1,
            source="typed",
            party_id=None,
        )
        started = time.perf_counter()
        await adding.create(conn, request, matching, actor="timing", now=NOW)
        durations.append(time.perf_counter() - started)
    return durations


def summarize(durations: list[float]) -> tuple[float, float]:
    """Return the median and the 95th percentile of ``durations``, in milliseconds."""
    ordered = sorted(durations)
    p95_index = min(len(ordered) - 1, int(len(ordered) * PERCENTILE_95))
    return statistics.median(ordered) * 1000, ordered[p95_index] * 1000


async def _run(url: str, product_count: int, runs: int) -> None:
    async with await AsyncConnection.connect(url) as conn, conn.transaction(force_rollback=True):
        durations = await measure(conn, product_count, runs)
    median_ms, p95_ms = summarize(durations)
    print(f"products={product_count} runs={runs} median={median_ms:.1f} ms p95={p95_ms:.1f} ms")


def main(argv: list[str]) -> int:
    """Run the timing against ``TEST_DATABASE_URL``."""
    url = os.environ.get("TEST_DATABASE_URL")
    if not url:
        print("TEST_DATABASE_URL must name a test database", file=sys.stderr)
        return 1
    product_count = int(argv[1]) if len(argv) > 1 else DEFAULT_PRODUCTS
    runs = int(argv[2]) if len(argv) > 2 else DEFAULT_RUNS
    asyncio.run(_run(url, product_count, runs))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
