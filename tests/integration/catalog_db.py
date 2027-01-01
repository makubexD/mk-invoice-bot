"""Helpers for the catalog integration tests: a clean catalog, a fake SUNAT and padron rows."""

from datetime import UTC, datetime
from typing import Any

from psycopg import AsyncConnection

from invoicebot.sunat.fake import FakeSunat
from invoicebot.sunat.port import Establishment, SunatUnavailable, Taxpayer

# Children first. The groups table keeps the two seeded names of migration 0025.
_CATALOG_TABLES = (
    "catalog_vendor_mail_listed",
    "catalog_versions",
    "catalog_doubts",
    "catalog_prices",
    "catalog_aliases",
    "catalog_products",
    "catalog_customer_reps",
    "catalog_branches",
    "catalog_contacts",
    "catalog_party_categories",
    "catalog_parties",
)
SEEDED_GROUPS = ("Alimentos y bebidas", "Embalaje y logística")
# Migrations 0028 and 0044 seed this group and its categories, and 0077 splits "Impuestos y bancos"
# into "Impuestos" and "Bancos"; expense tests need them all to survive.
EXPENSES_GROUP = "Gastos operativos"
SEEDED_EXPENSE_CATEGORIES = (
    "Combustible",
    "Peajes y estacionamiento",
    "Alimentación",
    "Salud",
    "Impuestos y bancos",
    "Impuestos",
    "Bancos",
    "Otros",
    "Transporte",
    "Pallets",
    "Fumigación",
    "Agencia de carga",
)

COMPANY_RUC = "20999999990"
#: The company's own anexos in the catalog's settings, as (code, address): the picker's list (R-C9).
COMPANY_ANEXOS = (("0001", "AV. EJEMPLO 100, LIMA"), ("0002", "JR. EJEMPLO 200, CALLAO"))


async def clear_catalog(conn: AsyncConnection[Any]) -> None:
    """Empty every catalog table but the seeded groups and expense categories, in one transaction.

    Run ``clear_expenses`` first: expenses point at catalog parties and categories.

    ``session_replication_role = replica`` keeps the append-only triggers on
    ``catalog_prices`` from firing; the test user is a superuser.
    """
    async with conn.transaction():
        await conn.execute("SET LOCAL session_replication_role = replica")
        for table in _CATALOG_TABLES:
            await conn.execute(f"DELETE FROM {table}")  # noqa: S608  fixed table names above
        await conn.execute(
            "DELETE FROM catalog_categories WHERE NOT (name = ANY(%s) AND group_id IN "
            "(SELECT id FROM catalog_groups WHERE name = %s))",
            (list(SEEDED_EXPENSE_CATEGORIES), EXPENSES_GROUP),
        )
        await conn.execute(
            "DELETE FROM catalog_groups WHERE name <> ALL(%s)", ([*SEEDED_GROUPS, EXPENSES_GROUP],)
        )


def _taxpayer(
    ruc: str,
    razon_social: str,
    estado: str,
    condicion: str,
    direccion: str,
    establishments: tuple[Establishment, ...] = (),
) -> Taxpayer:
    """Build one synthetic taxpayer."""
    return Taxpayer(
        ruc=ruc,
        razon_social=razon_social,
        estado=estado,
        condicion=condicion,
        direccion_fiscal=direccion,
        establishments=establishments,
        source="fake",
        fetched_at=datetime(2026, 12, 1, tzinfo=UTC),
    )


def catalog_fake_sunat() -> FakeSunat:
    """Return a FakeSunat with the synthetic taxpayers of the catalog tests."""
    taxpayers = [
        _taxpayer("20000000001", "CAJAS EJEMPLO S.A.C.", "ACTIVO", "HABIDO", "AV. EJEMPLO 120, LIMA"),
        # Seen only once a test clears this RUC's failure below.
        _taxpayer("20000000028", "PALLETS EJEMPLO E.I.R.L.", "ACTIVO", "HABIDO", "AV. PALLETS 28, LIMA"),
        _taxpayer(
            "20000000044", "DISTRIBUIDORA EJEMPLO ESTE S.R.L.", "ACTIVO", "NO HABIDO", "JR. ESTE 45, LIMA"
        ),
        _taxpayer(
            COMPANY_RUC,
            "EXPORTADORA EJEMPLO S.A.C.",
            "ACTIVO",
            "HABIDO",
            "AV. EMPRESA 1, LIMA",
            (
                Establishment("0001", "DOMICILIO FISCAL", "AV. EMPRESA 1, LIMA", None),
                Establishment("0003", "SUCURSAL", "AV. NORTE 300, LIMA", None),
            ),
        ),
    ]
    sunat = FakeSunat({t.ruc: t for t in taxpayers}, {})
    sunat.fail("20000000028", SunatUnavailable(None))
    sunat.fail("20000000036", SunatUnavailable(None))
    return sunat


async def add_padron(
    conn: AsyncConnection[Any], ruc: str, razon_social: str, estado: str, condicion: str
) -> None:
    """Write one padron row; a second call for the same RUC replaces the other columns."""
    await conn.execute(
        "INSERT INTO padron (ruc, razon_social, estado, condicion) VALUES (%s, %s, %s, %s) "
        "ON CONFLICT (ruc) DO UPDATE SET razon_social = EXCLUDED.razon_social, "
        "estado = EXCLUDED.estado, condicion = EXCLUDED.condicion",
        (int(ruc), razon_social, estado, condicion),
    )
