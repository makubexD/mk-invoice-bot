"""Integration tests for ``invoicebot catalog-load`` (R-C23, R-C24, E-D069)."""

import asyncio
import base64
import json
import shutil
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import httpx
import pyrage
import pytest
import yaml
from psycopg import AsyncConnection
from psycopg_pool import AsyncConnectionPool

from integration.catalog_db import clear_catalog
from invoicebot.auth.google_oauth import TOKEN_URL, save_refresh_token
from invoicebot.auth.providers import google_token_path
from invoicebot.catalog_load import command
from invoicebot.catalog_load.command import DRY_RUN_LINE, REPORT_RULE_ID
from invoicebot.cli import main
from invoicebot.kernel.module_setup import SUNAT_LOOKUPS
from invoicebot.kernel.setting_store import StoredSetting, save_setting
from invoicebot.settings import Settings

pytestmark = pytest.mark.asyncio(loop_scope="session")

REPO_ROOT = Path(__file__).resolve().parents[2]
ACCOUNT = "owner"
ROOT_ID = "root-folder-id"
FOLDER_ID = "folder-facturas"
FILE_ID = "file-id-0001"
CLOSED_ID = "folder-cerrada"
PRICES_ID = "folder-precios"
GOOGLE_SHEET = "application/vnd.google-apps.spreadsheet"
NAMESPACES = (
    'xmlns="urn:oasis:names:specification:ubl:schema:xsd:Invoice-2" '
    'xmlns:cac="urn:oasis:names:specification:ubl:schema:xsd:CommonAggregateComponents-2" '
    'xmlns:cbc="urn:oasis:names:specification:ubl:schema:xsd:CommonBasicComponents-2"'
)
INVOICE = (
    f'<?xml version="1.0" encoding="UTF-8"?>\n<Invoice {NAMESPACES}>'
    "<cbc:IssueDate>2026-01-05</cbc:IssueDate><cbc:DocumentCurrencyCode>PEN</cbc:DocumentCurrencyCode>"
    "<cac:AccountingSupplierParty><cac:Party>"
    '<cac:PartyIdentification><cbc:ID schemeID="6">20000000001</cbc:ID></cac:PartyIdentification>'
    "<cac:PartyLegalEntity><cbc:RegistrationName>Proveedor Demo SAC</cbc:RegistrationName>"
    "</cac:PartyLegalEntity></cac:Party></cac:AccountingSupplierParty>"
    '<cac:InvoiceLine><cbc:InvoicedQuantity unitCode="NIU">3</cbc:InvoicedQuantity>'
    "<cac:Item><cbc:Description>Aceite Demo 1 L</cbc:Description></cac:Item>"
    '<cac:Price><cbc:PriceAmount currencyID="PEN">10.50</cbc:PriceAmount></cac:Price></cac:InvoiceLine>'
    "</Invoice>"
).encode()
SOURCE = {"name": "facturas", "path": "Facturas", "kind": "invoice_xml"}
SHEET_SOURCE = {
    "name": "precios",
    "path": "Precios",
    "kind": "sheet",
    "columns": {"description": "Producto", "amount": "Precio"},
}
PASSING_HEADERS = [
    {"name": "Authentication-Results", "value": "mx.google.com; dmarc=pass header.from=proveedor.example"},
    {"name": "From", "value": "ventas@proveedor.example"},
]
CLIENT_SECRET_KEY = "google_client_secret"  # noqa: S105  # the store key's name, not a value


def _drive(
    *,
    token_status: int = httpx.codes.OK,
    listing_status: int = httpx.codes.OK,
    second_download: int | None = None,
) -> httpx.MockTransport:
    """A scripted Google: a folder holding one invoice XML, and ``Cerrada``, which it refuses to list."""
    tree = {
        ROOT_ID: [
            {"id": folder_id, "name": name, "mimeType": "application/vnd.google-apps.folder"}
            for folder_id, name in ((FOLDER_ID, "Facturas"), (CLOSED_ID, "Cerrada"))
        ],
        FOLDER_ID: [{"id": FILE_ID, "name": "a.xml", "mimeType": "application/xml", "size": "900"}],
    }
    if second_download is not None:
        tree[FOLDER_ID].append({**tree[FOLDER_ID][0], "id": "file-id-0002", "name": "b.xml"})

    def handler(request: httpx.Request) -> httpx.Response:
        if str(request.url) == TOKEN_URL:
            return httpx.Response(token_status, json={"access_token": "a", "expires_in": 3600})
        if "q" in request.url.params:
            if listing_status != httpx.codes.OK:
                return httpx.Response(listing_status)
            parent = request.url.params["q"].split("'")[1]
            if parent not in tree:
                return httpx.Response(403)
            return httpx.Response(200, json={"files": tree[parent]})
        if second_download is not None and request.url.path.endswith("file-id-0002"):
            return httpx.Response(second_download)
        return httpx.Response(200, content=INVOICE)

    return httpx.MockTransport(handler)


def _cut_mail(path: str, step: str) -> httpx.Response:
    """A mailbox with one message holding one invoice XML; ``step`` answers 401."""
    if path.endswith("/messages"):
        asked, body = "mail list", {"messages": [{"id": "m1"}]}
    elif path.endswith("/messages/m1"):
        part = {"filename": "c.xml", "body": {"attachmentId": "att1", "size": len(INVOICE)}}
        asked, body = "mail message", {"payload": {"headers": PASSING_HEADERS, "parts": [part]}}
    else:
        asked, body = "mail attachment", {"data": base64.urlsafe_b64encode(INVOICE).decode()}
    return httpx.Response(401) if step == asked else httpx.Response(200, json=body)


def _cut_google(step: str) -> httpx.MockTransport:
    """The Drive of ``_drive`` with a mailbox, or with a Google Sheet whose export answers 401."""
    drive = _drive()
    folder = "application/vnd.google-apps.folder"
    listings = {
        ROOT_ID: [
            {"id": i, "name": n, "mimeType": folder}
            for i, n in ((FOLDER_ID, "Facturas"), (PRICES_ID, "Precios"))
        ],
        PRICES_ID: [{"id": "sheet-id-0001", "name": "precios", "mimeType": GOOGLE_SHEET}],
    }

    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if "/gmail/" in path:
            return _cut_mail(path, step)
        if path.endswith("/export"):
            return httpx.Response(401)
        parent = request.url.params.get("q", "").partition("'")[2].partition("'")[0]
        if step == "sheet export" and parent in listings:
            return httpx.Response(200, json={"files": listings[parent]})
        return drive.handle_request(request)

    return httpx.MockTransport(handler)


def _settings(
    pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Path, load: dict[str, Any] | None
) -> Settings:
    """Settings with a config dir holding the example config, an erp.yaml, the age store and a token."""
    config_dir = tmp_path / "config"
    config_dir.mkdir()
    shutil.copy(REPO_ROOT / "config" / "example.yaml", config_dir / "config.yaml")
    catalog: dict[str, Any] = {} if load is None else {"load": load}
    erp = {"enabled": ["admin"], "modules": {"catalog": catalog}}
    (config_dir / "erp.yaml").write_text(yaml.safe_dump(erp), encoding="utf-8")
    identity = pyrage.x25519.Identity.generate()
    identity_path = tmp_path / "identity.txt"
    identity_path.write_text(str(identity), encoding="utf-8")
    secrets_path = tmp_path / "secrets.age"
    plaintext = yaml.safe_dump({CLIENT_SECRET_KEY: "synthetic-client-secret"}).encode("utf-8")
    secrets_path.write_bytes(pyrage.encrypt(plaintext, [identity.to_public()]))
    data_dir = tmp_path / "data"
    save_refresh_token(google_token_path(data_dir, ACCOUNT), identity, "synthetic-refresh")
    return Settings(
        config_path=config_dir / "config.yaml",
        database_url=pool.conninfo,
        data_dir=data_dir,
        secrets_path=secrets_path,
        age_identity_path=identity_path,
    )


@pytest.fixture
async def clean(db_pool: AsyncConnectionPool[AsyncConnection[Any]]) -> None:
    """Start each test with an empty catalog and no load report in the outbox."""
    async with db_pool.connection() as conn:
        await clear_catalog(conn)
        await conn.execute(
            "DELETE FROM outbox WHERE payload_json->>'rule_id' IN (%s, 'CA-578')", (REPORT_RULE_ID,)
        )


async def _run(settings: Settings, transport: httpx.MockTransport, *flags: str) -> tuple[int, list[str]]:
    """Run the command off the event loop and return its exit code and the lines it showed."""
    shown: list[str] = []
    code = await asyncio.to_thread(
        main,
        ["catalog-load", "--drive", ROOT_ID, *flags],
        settings=settings,
        show=shown.append,
        http_transport=transport,
    )
    return code, shown


async def _count(pool: AsyncConnectionPool[AsyncConnection[Any]], sql: str, *params: str) -> int:
    async with pool.connection() as conn:
        cur = await conn.execute(sql, params)  # type: ignore[call-overload]  # a fixed test query
        row = await cur.fetchone()
    assert row is not None
    return int(row[0])


LOAD = {"account": ACCOUNT, "sources": [SOURCE]}


@pytest.mark.usefixtures("clean")
async def test_dry_run_prints_the_counts_and_writes_nothing(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Path
) -> None:
    """E-D069: a dry run shows the counts and the simulation line, and saves and queues nothing."""
    code, shown = await _run(_settings(db_pool, tmp_path, LOAD), _drive(), "--dry-run")

    assert code == 0
    assert "archivos leídos: 1" in shown
    assert "productos nuevos: 1" in shown
    assert shown[-1] == DRY_RUN_LINE
    assert await _count(db_pool, "SELECT count(*) FROM catalog_products") == 0
    assert (
        await _count(
            db_pool, "SELECT count(*) FROM outbox WHERE payload_json->>'rule_id' = %s", REPORT_RULE_ID
        )
        == 0
    )


@pytest.mark.usefixtures("clean")
async def test_real_run_saves_and_queues_one_report_with_three_buttons(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Path
) -> None:
    """R-C24: a real run saves the catalog and queues one CA-030 message with three buttons."""
    code, shown = await _run(_settings(db_pool, tmp_path, LOAD), _drive())

    assert code == 0
    assert "productos nuevos: 1" in shown
    assert DRY_RUN_LINE not in shown
    assert await _count(db_pool, "SELECT count(*) FROM catalog_products") == 1
    async with db_pool.connection() as conn:
        cur = await conn.execute(
            "SELECT payload_json FROM outbox WHERE payload_json->>'rule_id' = %s", (REPORT_RULE_ID,)
        )
        rows = await cur.fetchall()
    assert len(rows) == 1
    assert len(rows[0][0]["buttons"]) == 3


@pytest.mark.usefixtures("clean")
async def test_a_401_after_the_first_file_reports_what_was_saved(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Path
) -> None:
    """R-C23: a sign-in lost in the middle keeps what was read and tells the owner it stopped (CA-578)."""
    settings = _settings(db_pool, tmp_path, LOAD)

    code, shown = await _run(settings, _drive(second_download=401))

    assert code == 1
    assert "archivos leídos: 1" in shown
    assert shown[-1] == "catalog-load: the load stopped early (AuthRequired); only what was read is counted"
    assert await _count(db_pool, "SELECT count(*) FROM catalog_products") == 1
    async with db_pool.connection() as conn:
        cur = await conn.execute(
            "SELECT payload_json FROM outbox WHERE payload_json->>'rule_id' IN ('CA-030', 'CA-578')"
        )
        rows = await cur.fetchall()
    assert [row[0]["rule_id"] for row in rows] == ["CA-578"]
    assert "se cortó antes de terminar" in rows[0][0]["text"]


@pytest.mark.parametrize("step", ["sheet export", "mail list", "mail message", "mail attachment"])
@pytest.mark.usefixtures("clean")
async def test_a_401_in_a_later_step_reports_what_was_saved(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Path, step: str
) -> None:
    """R-C23: a sign-in lost at a Sheets export or in Gmail keeps the Drive invoice and sends CA-578."""
    load: dict[str, Any] = (
        {**LOAD, "sources": [SOURCE, SHEET_SOURCE]}
        if step == "sheet export"
        else {**LOAD, "mail_query": "filename:xml"}
    )
    settings = _settings(db_pool, tmp_path, load)

    code, shown = await _run(settings, _cut_google(step))

    assert code == 1
    assert "archivos leídos: 1" in shown
    assert shown[-1] == "catalog-load: the load stopped early (AuthRequired); only what was read is counted"
    assert await _count(db_pool, "SELECT count(*) FROM catalog_products") == 1
    assert await _count(db_pool, "SELECT count(*) FROM outbox WHERE payload_json->>'rule_id' = 'CA-578'") == 1
    assert await _count(db_pool, "SELECT count(*) FROM outbox WHERE payload_json->>'rule_id' = 'CA-030'") == 0


@pytest.mark.usefixtures("clean")
async def test_a_dry_run_cut_short_says_so_and_queues_nothing(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Path
) -> None:
    """R-C23, E-D069: a dry run that loses the sign-in shows its counts and saves and queues nothing."""
    settings = _settings(db_pool, tmp_path, LOAD)

    code, shown = await _run(settings, _drive(second_download=401), "--dry-run")

    assert code == 1
    assert shown[-2:] == [
        DRY_RUN_LINE,
        "catalog-load: the load stopped early (AuthRequired); only what was read is counted",
    ]
    assert await _count(db_pool, "SELECT count(*) FROM catalog_products") == 0
    assert await _count(db_pool, "SELECT count(*) FROM outbox WHERE payload_json->>'rule_id' = 'CA-578'") == 0


@pytest.mark.usefixtures("clean")
async def test_second_real_run_adds_nothing(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Path
) -> None:
    """E-D065: running the load twice creates no new product or price."""
    settings = _settings(db_pool, tmp_path, LOAD)
    await _run(settings, _drive())

    code, shown = await _run(settings, _drive())

    assert code == 0
    assert "productos nuevos: 0" in shown
    assert "precios nuevos: 0" in shown


@pytest.mark.usefixtures("clean")
async def test_no_load_account_exits_two_with_its_message(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """R-C23: without load.account the command refuses before reading anything."""
    settings = _settings(db_pool, tmp_path, {"sources": [SOURCE]})

    with pytest.raises(SystemExit) as stop:
        await _run(settings, _drive())

    assert stop.value.code == 2
    assert "modules.catalog.load.account" in capsys.readouterr().err


@pytest.mark.usefixtures("clean")
async def test_a_source_that_cannot_be_listed_still_queues_the_report(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Path
) -> None:
    """R-C23: a refused listing is named and counted; the other source is saved and reported."""
    refused = {"name": "cerrada", "path": "Cerrada", "kind": "invoice_xml"}
    load = {"account": ACCOUNT, "sources": [SOURCE, refused]}

    code, shown = await _run(_settings(db_pool, tmp_path, load), _drive())

    assert code == 0
    assert "Cerrada: GoogleError" in shown
    assert await _count(db_pool, "SELECT count(*) FROM catalog_products") == 1
    async with db_pool.connection() as conn:
        cur = await conn.execute(
            "SELECT payload_json FROM outbox WHERE payload_json->>'rule_id' = %s", (REPORT_RULE_ID,)
        )
        rows = await cur.fetchall()
    assert len(rows) == 1
    assert "Archivos que no pude leer: 1" in json.dumps(rows[0][0], ensure_ascii=False)


@pytest.mark.usefixtures("clean")
@pytest.mark.parametrize(
    ("failure", "kind"),
    [({"token_status": 503}, "GoogleTransient"), ({"listing_status": 401}, "AuthRequired")],
)
async def test_no_access_to_the_account_exits_one_and_queues_nothing(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
    tmp_path: Path,
    failure: dict[str, int],
    kind: str,
) -> None:
    """R-9.16: no token, or a refused sign-in, is not a source's listing error."""
    code, shown = await _run(_settings(db_pool, tmp_path, LOAD), _drive(**failure))

    assert code == 1
    assert shown == [f"catalog-load: the sources could not be read ({kind})"]
    assert (
        await _count(
            db_pool, "SELECT count(*) FROM outbox WHERE payload_json->>'rule_id' = %s", REPORT_RULE_ID
        )
        == 0
    )


@pytest.mark.usefixtures("clean", "empty_settings")
async def test_the_load_follows_the_owner_s_sunat_switch(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """R-A37, E-D528: a stored "off" reaches the first load's port too."""
    async with db_pool.connection() as conn:
        await save_setting(conn, StoredSetting(SUNAT_LOOKUPS, False, "owner", datetime.now(UTC)))
    asked: list[object] = []
    real = command.build_port

    def keep(*args: Any, **kwargs: Any) -> Any:
        asked.append(kwargs["lookups"])
        return real(*args, **kwargs)

    monkeypatch.setattr(command, "build_port", keep)

    code, _ = await _run(_settings(db_pool, tmp_path, LOAD), _drive(), "--dry-run")

    assert code == 0
    assert asked == [False]


@pytest.mark.usefixtures("clean")
async def test_import_sends_every_doubt_and_names_a_hidden_category_by_place(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Path
) -> None:
    """R-C28: all the doubts reach the owner, and the terminal never prints a hidden category's name."""
    settings = _settings(db_pool, tmp_path, LOAD)
    path = tmp_path / "seed.json"
    supplier = {"key": "s1", "name": "Proveedor Demo", "kind": "goods", "category": "Categoria Demo"}
    doubts = [{"text": f"Duda {number} " + "x" * 400} for number in range(1, 26)]
    other = {**supplier, "key": "s2", "name": "Proveedor Dos", "category": "categoría demo"}
    seed = {"version": 1, "suppliers": [supplier, other], "doubts": doubts}
    path.write_text(json.dumps(seed), encoding="utf-8")
    shown: list[str] = []
    args = ["catalog-import", "--file", str(path)]

    assert await asyncio.to_thread(main, args, settings=settings, show=shown.append) == 0
    async with db_pool.connection() as conn:
        cur = await conn.execute(
            "SELECT payload_json->>'text' FROM outbox WHERE payload_json->>'rule_id' = %s ORDER BY id",
            (REPORT_RULE_ID,),
        )
        sent = "\n".join(row[0] for row in await cur.fetchall())
        hid = await conn.execute(
            "UPDATE catalog_categories SET hidden_at = now() WHERE name = 'Categoria Demo'"
        )
    assert hid.rowcount == 1  # of the two spellings, the first in sorted order is stored
    assert all(f"Duda {number} " in sent for number in range(1, 26))

    shown.clear()
    assert await asyncio.to_thread(main, args, settings=settings, show=shown.append) == 1
    assert {"suppliers.0.category: hidden", "suppliers.1.category: hidden"} <= set(shown)
    assert not any(
        "categoria demo" in line.casefold() or "categoría demo" in line.casefold() for line in shown
    )


async def _import(settings: Settings, path: Path, *flags: str) -> tuple[int, list[str]]:
    """Run ``catalog-import`` off the event loop and return its exit code and the lines it showed."""
    shown: list[str] = []
    args = ["catalog-import", "--file", str(path), *flags]
    code = await asyncio.to_thread(main, args, settings=settings, show=shown.append)
    return code, shown


@pytest.mark.parametrize(
    ("content", "problems"),
    [
        (None, ["catalog-import: the file could not be read (FileNotFoundError)"]),
        ("esto no es json", ["file: not JSON (JSONDecodeError)"]),
        ('{"version": 1, "extra": 1, "otro": 2}', ["extra: extra_forbidden", "otro: extra_forbidden"]),
    ],
)
async def test_import_refuses_a_file_it_cannot_use_and_lists_why(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
    tmp_path: Path,
    content: str | None,
    problems: list[str],
) -> None:
    """R-C28: a missing or invalid seed file exits 1, lists every problem and shows no path."""
    path = tmp_path / "seed.json"
    if content is not None:
        path.write_text(content, encoding="utf-8")

    code, shown = await _import(_settings(db_pool, tmp_path, LOAD), path)

    assert (code, shown) == (1, problems)


@pytest.mark.parametrize("missing", ["database_url", "secrets_path", "age_identity_path"])
async def test_import_without_its_settings_exits_two(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    missing: str,
) -> None:
    """R-C28: the import needs the database and the secret store, and says so before reading the file."""
    settings = _settings(db_pool, tmp_path, LOAD).model_copy(update={missing: None})

    with pytest.raises(SystemExit) as raised:
        await _import(settings, tmp_path / "seed.json")

    assert raised.value.code == 2
    assert "DATABASE_URL, SECRETS_PATH and AGE_IDENTITY_PATH must be set" in capsys.readouterr().err


async def test_import_with_a_broken_erp_file_exits_two(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """R-C28: an erp.yaml that cannot be read stops the import before it reads the file."""
    settings = _settings(db_pool, tmp_path, LOAD)
    (settings.config_path.parent / "erp.yaml").write_text("modules: [\n", encoding="utf-8")

    with pytest.raises(SystemExit) as raised:
        await _import(settings, tmp_path / "seed.json")

    assert raised.value.code == 2
    assert "erp.yaml cannot be read for the import" in capsys.readouterr().err


@pytest.mark.usefixtures("clean")
async def test_import_dry_run_counts_the_seed_and_writes_nothing(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Path
) -> None:
    """R-C28: ``--dry-run`` shows the counts and the simulation line, saves nothing and sends no doubt."""
    path = tmp_path / "seed.json"
    seed = {
        "version": 1,
        "suppliers": [{"key": "s1", "name": "Proveedor Demo", "kind": "goods"}],
        "doubts": [{"text": "Duda 1"}],
    }
    path.write_text(json.dumps(seed), encoding="utf-8")

    code, shown = await _import(_settings(db_pool, tmp_path, LOAD), path, "--dry-run")

    assert code == 0
    assert "dudas del archivo: 1" in shown
    assert "proveedores nuevos: 1 (verificados: 0)" in shown
    assert shown[-1] == DRY_RUN_LINE
    assert await _count(db_pool, "SELECT count(*) FROM catalog_parties") == 0
    assert (
        await _count(
            db_pool,
            "SELECT count(*) FROM outbox WHERE payload_json->>'rule_id' IN (%s, 'CA-578')",
            REPORT_RULE_ID,
        )
        == 0
    )
