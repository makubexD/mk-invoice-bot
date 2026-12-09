"""docs/manual/turn-on.md step 2 and the manual's "Before real data" gate, rehearsed on invented data (R-C23).

Not here: a real phone, real Google, mail as a load source and the reload's own check of the files.
Only ``admin`` is on in ``erp.yaml``; ``catalog`` is switched on from Admin → Módulos, on the ERP wiring
the app itself builds. The SUNAT port is the real one, reading a local padrón; Google is a fake Drive.
"""

import asyncio
import zipfile
from collections.abc import AsyncIterator
from pathlib import Path

import httpx
import pyrage
import pytest
import pytest_asyncio
import yaml
from fastapi import FastAPI

from integration.admin_chat import OWNER, Chat, Pool, titles
from integration.catalog_db import COMPANY_RUC, clear_catalog
from invoicebot import app as bot
from invoicebot.auth.google_oauth import TOKEN_URL, save_refresh_token
from invoicebot.auth.providers import google_token_path
from invoicebot.catalog_load.command import DRY_RUN_LINE
from invoicebot.channels.base import OutboundMessage
from invoicebot.cli import main
from invoicebot.config.loader import load_config
from invoicebot.erp_seams import LateSeams, SeamInputs
from invoicebot.kernel.front_door import FrontDoor
from invoicebot.kernel.module_control import SunatFacts
from invoicebot.kernel.wiring import ModuleDeps
from invoicebot.padron import import_padron
from invoicebot.settings import Settings
from invoicebot.store.padron import RUC_LOADED_KEY
from invoicebot.sunat.factory import build_port

pytestmark = pytest.mark.asyncio(loop_scope="session")

REPO_ROOT = Path(__file__).resolve().parents[2]
CLERK = "asistente"
LISTED, LOADED, UNLISTED = "20000000010", "20000000001", "20000000028"
FOLDER = "application/vnd.google-apps.folder"
DRIVE = {
    "root-folder-id": [{"id": "folder-listas", "name": "Listas", "mimeType": FOLDER}],
    "folder-listas": [{"id": "file-precios", "name": "precios.csv", "mimeType": "text/csv", "size": "500"}],
}
PRICE_LIST = (
    "RUC,Proveedor,Producto,Unidad,Precio,Fecha\n"
    f"{LOADED},Aceites Demo SAC,Aceite de oliva 1 L,botella,30.00,05/01/2026\n"
    f"{LOADED},Aceites Demo SAC,Aceite de olivo extra 1 L,botella,35.00,06/01/2026\n"
    f"{LOADED},Aceites Demo SAC,Aceite de oliva 1L,botella,31.00,07/02/2026\n"
    f"{UNLISTED},Quinuas Demo SAC,Quinua blanca 500 g,bolsa,8.50,07/02/2026\n"
).encode()
SOURCE = {
    "name": "lista",
    "path": "Listas",
    "kind": "sheet",
    "currency": "PEN",
    "columns": {
        "ruc": "RUC",
        "supplier": "Proveedor",
        "description": "Producto",
        "unit": "Unidad",
        "amount": "Precio",
        "date": "Fecha",
    },
}


def _google(request: httpx.Request) -> httpx.Response:
    """A fake Google: the token endpoint and a Drive with one price list."""
    if str(request.url) == TOKEN_URL:
        return httpx.Response(200, json={"access_token": "a", "expires_in": 3600})
    assert request.url.host == "www.googleapis.com"
    if "q" in request.url.params:
        return httpx.Response(200, json={"files": DRIVE[request.url.params["q"].split("'")[1]]})
    return httpx.Response(200, content=PRICE_LIST)


def _settings(pool: Pool, tmp_path: Path) -> Settings:
    """The server as turn-on step 1 leaves it, with only ``admin`` on."""
    config = yaml.safe_load((REPO_ROOT / "config" / "example.yaml").read_text(encoding="utf-8"))
    config["owner"]["ruc"] = COMPANY_RUC
    config["sunat"]["port"] = "mk_sunat"
    config_dir = tmp_path / "config"
    config_dir.mkdir()
    (config_dir / "config.yaml").write_text(yaml.safe_dump(config), encoding="utf-8")
    erp = {"enabled": ["admin"], "modules": {"catalog": {"load": {"account": "owner", "sources": [SOURCE]}}}}
    (config_dir / "erp.yaml").write_text(yaml.safe_dump(erp), encoding="utf-8")
    identity = pyrage.x25519.Identity.generate()
    (tmp_path / "identity.txt").write_text(str(identity), encoding="utf-8")
    secrets = dict.fromkeys(("google_client_secret", "perunio_api_key"), "synthetic")
    secrets["sender_hash_key"] = "synthetic" * 5
    sealed = pyrage.encrypt(yaml.safe_dump(secrets).encode(), [identity.to_public()])
    (tmp_path / "secrets.age").write_bytes(sealed)
    save_refresh_token(google_token_path(tmp_path / "data", "owner"), identity, "synthetic-refresh")
    return Settings(
        config_path=config_dir / "config.yaml",
        database_url=pool.conninfo,
        data_dir=tmp_path / "data",
        secrets_path=tmp_path / "secrets.age",
        age_identity_path=tmp_path / "identity.txt",
    )


async def _start(pool: Pool, settings: Settings, http: httpx.AsyncClient, app: FastAPI) -> FrontDoor:
    """Build the ERP as the app's lifespan does, from the files and what was chosen in the chat.

    Keep in step with the ERP block of ``app._runtime``. Left out, as no module here reads them: the data
    folder, the receipt and invoice seams, the Perunio notices, bank passwords and the filled media slot.
    """
    cfg = load_config(settings.config_path)
    store = bot._load_secrets(settings)
    port = build_port(cfg, store, pool)
    late = LateSeams()
    config_dir = settings.config_path.parent
    choices = await bot._module_choices(pool, config_dir)
    facts = SunatFacts(real=False, paid=False, starts=True, low_credits=20)
    control = bot._AppModuleControl(app, cfg, settings, port, http, late.tokens, (), facts)
    bare = ModuleDeps(port, cfg.owner.ruc, media=late.media, choices=choices, control=control)
    seams = SeamInputs(cfg, config_dir, http, late.tokens, (), bot._erp_in_use(config_dir, choices))
    erp = await bot._erp_for(pool, config_dir, cfg, store, bot._module_deps(bare, seams, store))
    assert erp is not None
    return erp.front_door


async def _walk(chat: Chat, *steps: str) -> OutboundMessage:
    """Type each step, or press the button titled after ``>``; return the last answer."""
    replies: list[OutboundMessage] = []
    for step in steps:
        if step.startswith(">"):
            replies = await chat.press(chat.fake.sent[-1], step[1:])
        else:
            replies = await chat.send(step)
    return replies[-1]


async def _load(settings: Settings, *flags: str) -> list[str]:
    """Run ``catalog-load`` off the event loop and return the lines it showed."""
    shown: list[str] = []
    code = await asyncio.to_thread(
        main,
        ["catalog-load", "--drive", "root-folder-id", *flags],
        settings=settings,
        show=shown.append,
        http_transport=httpx.MockTransport(_google),
    )
    assert code == 0, shown
    return shown


async def _counts(clerk: Chat) -> str:
    return (await _walk(clerk, "/catalogo")).text


async def _turn_on(pool: Pool, settings: Settings, http: httpx.AsyncClient) -> tuple[Chat, Chat]:
    """Switch ``catalog`` on from Módulos, restart, and give the clerk "Catálogo"."""
    restarts: list[None] = []
    app = FastAPI()
    app.state.reload = lambda: restarts.append(None)
    owner = Chat(pool, await _start(pool, settings, http, app), "telegram")
    card = await _walk(owner, "/admin", ">Módulos", ">Catálogo")
    assert card.text.endswith("Catálogo: apagado.")
    await _walk(owner, ">Encender", ">Confirmar")
    await owner.settle()
    assert len(restarts) == 1

    owner.front_door = await _start(pool, settings, http, app)
    card = await _walk(owner, "/admin", ">Módulos", ">Catálogo")
    assert card.text.endswith("Catálogo: encendido.")
    await _walk(owner, "/admin", ">Permisos", ">Ver permisos", ">Asistente", ">Dar Catálogo")
    return owner, Chat(pool, owner.front_door, "whatsapp", person=CLERK, fake=owner.fake)


async def _add_first_supplier(clerk: Chat) -> None:
    """Add one supplier by RUC; a new catalog has no supplier category, so one is made first."""
    refused = await _walk(clerk, "/catalogo", ">Proveedores", ">Nuevo proveedor", LISTED, ">Papeles Demo")
    assert refused.rule_id == "CA-115"
    await _walk(clerk, "/catalogo", ">Categorías", ">Nueva categoría", ">Alimentos y bebidas", "Insumos")
    found = await _walk(clerk, "/catalogo", ">Proveedores", ">Nuevo proveedor", LISTED)
    assert "PAPELES DEMO SAC" in found.text
    saved = await _walk(clerk, ">Papeles Demo", ">Insumos", ">Listo")
    assert saved.rule_id == "CA-011"


async def _load_and_undo_a_merge(clerk: Chat, settings: Settings) -> None:
    """A dry run, the load, then a doubt answered with a merge that is undone."""
    dry = await _load(settings, "--dry-run")
    assert dry[-1] == DRY_RUN_LINE
    assert "Proveedores: 1 · Clientes: 0 · Productos: 0" in await _counts(clerk)
    assert "proveedores sin verificar: 1" in dry
    assert await _load(settings) == dry[:-1]
    assert "Proveedores: 3 · Clientes: 0 · Productos: 3 · Dudas por revisar: 1" in await _counts(clerk)

    await _walk(clerk, "/catalogo", ">Revisar dudas (1)", ">Sí, unir")
    assert "Productos: 2 · Dudas por revisar: 0" in await _counts(clerk)
    product = (">Productos", ">Aceite de oliva 1 L")
    await _walk(clerk, *product, ">Otros nombres", ">Aceite de olivo ext…", ">Separar")
    assert "Productos: 3 · Dudas por revisar: 0" in await _counts(clerk)
    prices = (await _walk(clerk, *product, ">Precios")).text
    assert "31.00" in prices
    assert "35.00" not in prices


async def _use_cleanup_tools(clerk: Chat) -> None:
    """Hide and show a product and a category, make a name a product, edit and remove a contact."""
    quinoa = ("/catalogo", ">Productos", ">Quinua blanca 500 g")
    await _walk(clerk, *quinoa, ">Ocultar", ">Ocultar")
    assert "Productos: 2 ·" in await _counts(clerk)
    shown = await _walk(clerk, ">Productos", ">Ocultos", ">Quinua blanca 500 g", ">Mostrar")
    assert "Productos: 3." in shown.text

    categories = ("/catalogo", ">Categorías")
    hidden = await _walk(clerk, *categories, ">Ocultar", ">Insumos", ">Ocultar")
    assert "Insumos (" not in hidden.text
    back = await _walk(clerk, *categories, ">Ocultas", ">Insumos (Alimentos…")
    assert "Insumos (" in back.text

    await _walk(clerk, *quinoa, ">Cambiar nombre", "Quinua perlada 500 g")
    renamed = ("/catalogo", ">Productos", ">Quinua perlada 500 g")
    made = await _walk(clerk, *renamed, ">Otros nombres", ">Quinua blanca 500 g", ">Hacer producto")
    assert made.rule_id == "CA-170"
    assert "Productos: 4 ·" in await _counts(clerk)

    contacts = ("/catalogo", ">Proveedores", ">Papeles Demo", ">Contactos")
    await _walk(clerk, *contacts, ">Agregar contacto", "Ana Demo", ">Ventas", "999000111")
    one = (">Editar o quitar", ">Ana Demo (ventas)")
    edited = await _walk(clerk, *contacts, *one, ">Editar", "Ana Prueba", ">Ventas", "999000111")
    assert "Ana Prueba" in edited.text
    removed = await _walk(clerk, *contacts, ">Editar o quitar", ">Ana Prueba (ventas)", ">Quitar", ">Quitar")
    assert "Aún no hay contactos" in removed.text


async def _clear(pool: Pool) -> None:
    async with pool.connection() as conn:
        await clear_catalog(conn)
        for table in ("outbox", "k_grants", "k_audit", "k_focus", "k_people", "k_settings", "padron"):
            await conn.execute(f"DELETE FROM {table}")  # noqa: S608  fixed table names
        await conn.execute("DELETE FROM channel_windows WHERE recipient = ANY(%s)", ([OWNER, CLERK],))
        await conn.execute("DELETE FROM kv WHERE key = %s", (RUC_LOADED_KEY,))


@pytest_asyncio.fixture(loop_scope="session")
async def local_padron(db_pool: Pool, tmp_path: Path) -> AsyncIterator[None]:
    """A clean database holding a local padrón with two taxpayers."""
    await _clear(db_pool)
    rows = [f"{LISTED}|PAPELES DEMO SAC|ACTIVO|HABIDO", f"{LOADED}|ACEITES DEMO SAC|ACTIVO|HABIDO"]
    with zipfile.ZipFile(tmp_path / "padron.zip", "w") as archive:
        archive.writestr("padron_reducido_ruc.txt", "\n".join(["RUC|NOMBRE|ESTADO|CONDICION", *rows]))
    async with db_pool.connection() as conn:
        await conn.set_autocommit(True)  # as import_padron asks
        try:
            await import_padron(conn, tmp_path / "padron.zip")
        finally:
            await conn.set_autocommit(False)
    yield
    await _clear(db_pool)


@pytest.mark.usefixtures("local_padron")
async def test_catalog_is_turned_on_used_loaded_and_a_merge_undone(db_pool: Pool, tmp_path: Path) -> None:
    """R-C23: the step's chat and load checks, without a phone or a real account."""
    settings = _settings(db_pool, tmp_path)
    async with httpx.AsyncClient(transport=httpx.MockTransport(_google)) as http:
        owner, clerk = await _turn_on(db_pool, settings, http)
        assert (await _walk(clerk, "/admin")).rule_id == "K-002"
        assert titles(await _walk(clerk, "/catalogo"))[-1] == "Salir"

        await _add_first_supplier(clerk)
        await _load_and_undo_a_merge(clerk, settings)
        await _use_cleanup_tools(clerk)

        card = await _walk(clerk, "/catalogo", ">Proveedores", ">Papeles Demo")
        assert not any("banc" in title.lower() for title in titles(card))
        anexo = ("/admin", ">Ajustes", ">Empresa", ">Anexos", ">Agregar", "0001", "Av. Ficticia 100")
        assert (await _walk(owner, *anexo, ">Guardar")).rule_id == "AD-077"
        hour = ("/admin", ">Ajustes", ">Horarios", ">Hora revisión SUNAT", ">Cambiar", "08:00")
        assert (await _walk(owner, *hour, ">Guardar")).rule_id == "AD-084"

    async with db_pool.connection() as conn:
        cursor = await conn.execute(
            "SELECT action, detail::text FROM k_audit WHERE actor_profile_id = %s ORDER BY at, id", (CLERK,)
        )
        rows = await cursor.fetchall()
    assert [row[0] for row in rows] == [
        "category_added",
        "supplier_added",
        "doubt_answered",
        "product_merged",
        "product_unmerged",
        "hidden",
        "shown",
        "hidden",
        "shown",
        "product_renamed",
        "alias_removed",
        "product_added",
        "contact_added",
        "contact_edited",
        "contact_removed",
    ]
    assert not any("999000111" in str(row[1]) for row in rows)  # a contact's phone is never audited
