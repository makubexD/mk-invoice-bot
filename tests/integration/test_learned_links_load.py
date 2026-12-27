"""Integration tests for the load of learned links from the ops repo's files (D255, R-5.11)."""

from __future__ import annotations

import json
import shutil
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import pytest
import pytest_asyncio
from psycopg import AsyncConnection
from psycopg_pool import AsyncConnectionPool

from invoicebot import cli
from invoicebot.fetchers.link_template import LinkFormat, LinkParam, LinkTemplate
from invoicebot.github.learned_link_file import (
    FORMAT_VERSION,
    MAX_FILE_CHARS,
    LinkFile,
    changed_at_moment,
    file_text,
)
from invoicebot.learned_links_load import NO_FILES, run_load
from invoicebot.settings import Settings
from invoicebot.store import learned_links
from invoicebot.store.learned_links import APPROVED, REJECTED, WORKED, LearnedLinkRow

#: The async tests share the session's loop, as the pool does; the command's tests run its own loop.
session_loop = pytest.mark.asyncio(loop_scope="session")

Pool = AsyncConnectionPool[AsyncConnection[Any]]

EXAMPLE = Path(__file__).resolve().parents[2] / "config" / "example.yaml"

#: From tests/synthetic_rucs.txt; no real RUC may appear here.
ISSUER = "20000000001"
OTHER_ISSUER = "20000000010"
#: A natural person's RUC, which no file may hold.
PERSON = "10000000006"
BASE = "https://portal.example.pe/consulta"
OTHER_BASE = "https://portal.example.pe/otra"
FIRST = "01-F001-123"
SECOND = "01-F001-124"
CHANGED_AT = "2026-12-20T15:04:05.123456Z"


@pytest_asyncio.fixture(autouse=True, loop_scope="session")
async def clean_table(db_pool: Pool) -> AsyncIterator[None]:
    """Start each test from no learned link."""
    async with db_pool.connection() as conn:
        await conn.execute("DELETE FROM learned_links")
    yield


def _template(base: str = BASE) -> LinkTemplate:
    """Return a learnable template on ``base`` with one value kept as read: a second receipt approves it."""
    params = (
        LinkParam(name="doc_serie", fmt=LinkFormat.SERIE),
        LinkParam(name="doc_number", fmt=LinkFormat.NUMERO_8),
        LinkParam(name="empresa", literal="7"),
    )
    return LinkTemplate(base=base, params=params)


def _approved(ruc: str) -> LinkFile:
    """Return the file of ``ruc``'s approved link."""
    return LinkFile(
        format=FORMAT_VERSION,
        ruc=ruc,
        state=APPROVED,
        proofs=2,
        last_receipt=SECOND,
        changed_at=CHANGED_AT,
        template=_template(),
    )


def _veto(ruc: str) -> LinkFile:
    """Return the file of the owner's veto of ``ruc``."""
    return LinkFile(
        format=FORMAT_VERSION,
        ruc=ruc,
        state=REJECTED,
        proofs=0,
        last_receipt=None,
        changed_at=CHANGED_AT,
        template=None,
    )


def _write(folder: Path, link: LinkFile, name: str | None = None) -> None:
    """Write ``link``'s file into ``folder``, under its own RUC unless ``name`` is given."""
    (folder / (name or f"{link.ruc}.json")).write_text(file_text(link), encoding="utf-8")


async def _seed(
    pool: Pool, ruc: str, *, proofs: int, base: str = BASE, vetoed: bool = False
) -> LearnedLinkRow:
    """Save ``ruc``'s row as the bot would for a link with a value kept as read (D256): one proof is
    ``worked``, two ``approved``, then the veto."""
    template = _template(base).model_dump_json()
    async with pool.connection() as conn, conn.transaction():
        for receipt in (FIRST, SECOND)[:proofs]:
            await learned_links.record_proof(conn, int(ruc), template, receipt, written=True)
        if vetoed:
            await learned_links.reject(conn, int(ruc))
    return await _kept(pool, ruc)


async def _kept(pool: Pool, ruc: str) -> LearnedLinkRow:
    """Return the row of ``ruc``."""
    async with pool.connection() as conn:
        row = await learned_links.get(conn, int(ruc))
    assert row is not None
    return row


async def _run(database_url: str, folder: Path) -> tuple[int, list[str]]:
    """Run the load on ``folder`` and return its exit code and the lines it showed."""
    lines: list[str] = []
    code = await run_load(database_url, folder, lines.append)
    return code, lines


def _counts(loaded: int = 0, already: int = 0, vetoed: int = 0, invalid: int = 0) -> list[str]:
    """Return the report's four count lines."""
    return [
        f"loaded: {loaded}",
        f"already there: {already}",
        f"vetoed from its file: {vetoed}",
        f"invalid: {invalid}",
    ]


@session_loop
async def test_files_are_loaded_into_an_empty_table(
    db_pool: Pool, test_database_url: str, tmp_path: Path
) -> None:
    """R-5.11, D255: each file's row is inserted as the file says, its time included."""
    approved, veto = _approved(ISSUER), _veto(OTHER_ISSUER)
    _write(tmp_path, approved)
    _write(tmp_path, veto)

    code, lines = await _run(test_database_url, tmp_path)

    link, vetoed = await _kept(db_pool, ISSUER), await _kept(db_pool, OTHER_ISSUER)
    when = changed_at_moment(CHANGED_AT)
    assert (code, lines) == (0, _counts(loaded=2))
    assert link.template is not None
    assert LinkTemplate.model_validate_json(link.template) == approved.template
    assert (link.state, link.proofs, link.last_receipt, link.updated_at) == (APPROVED, 2, SECOND, when)
    assert vetoed == LearnedLinkRow(int(OTHER_ISSUER), None, REJECTED, 0, None, when)


@session_loop
async def test_second_run_of_a_folder_finds_every_row_there(
    db_pool: Pool, test_database_url: str, tmp_path: Path
) -> None:
    """R-5.11, D255: a row that says what its file says is already there, its template compared as parsed."""
    _write(tmp_path, _approved(ISSUER))
    _write(tmp_path, _approved(OTHER_ISSUER))
    await _run(test_database_url, tmp_path)
    before = await _kept(db_pool, ISSUER)

    code, lines = await _run(test_database_url, tmp_path)

    assert (code, lines) == (0, _counts(already=2))
    assert await _kept(db_pool, ISSUER) == before


@session_loop
async def test_vetoed_row_with_a_leftover_template_is_as_its_veto_file(
    db_pool: Pool, test_database_url: str, tmp_path: Path
) -> None:
    """R-5.11, D255: a veto's file has no template, so a vetoed row's leftover one is not compared."""
    before = await _seed(db_pool, ISSUER, proofs=1, vetoed=True)
    _write(tmp_path, _veto(ISSUER))

    code, lines = await _run(test_database_url, tmp_path)

    assert before.template is not None
    assert (code, lines) == (0, _counts(already=1))
    assert await _kept(db_pool, ISSUER) == before


@session_loop
async def test_row_with_another_template_is_kept_and_named(
    db_pool: Pool, test_database_url: str, tmp_path: Path
) -> None:
    """R-5.11, D255: the database is the home: an approved row with another link stays, and is named."""
    before = await _seed(db_pool, ISSUER, proofs=2, base=OTHER_BASE)
    _write(tmp_path, _approved(ISSUER))
    _write(tmp_path, _approved(OTHER_ISSUER))

    code, lines = await _run(test_database_url, tmp_path)

    assert code == 0
    assert lines == [*_counts(loaded=1), "kept, not as in its file:", f"  {ISSUER}"]
    assert await _kept(db_pool, ISSUER) == before
    assert (await _kept(db_pool, OTHER_ISSUER)).state == APPROVED


@session_loop
async def test_veto_file_is_applied_over_an_approved_row(
    db_pool: Pool, test_database_url: str, tmp_path: Path
) -> None:
    """R-5.11, D255: a file's veto is applied over an approved row, once."""
    await _seed(db_pool, ISSUER, proofs=2)
    _write(tmp_path, _veto(ISSUER))

    first = await _run(test_database_url, tmp_path)
    state = (await _kept(db_pool, ISSUER)).state
    second = await _run(test_database_url, tmp_path)

    assert first == (0, _counts(vetoed=1))
    assert state == REJECTED
    assert second == (0, _counts(already=1))


@session_loop
@pytest.mark.parametrize(("vetoed", "state"), [(True, REJECTED), (False, WORKED)])
async def test_approved_file_changes_no_row_in_another_state(
    db_pool: Pool, test_database_url: str, tmp_path: Path, vetoed: bool, state: str
) -> None:
    """R-5.11, D255: an approved file lifts no veto and approves no link with one proof: the row is named."""
    before = await _seed(db_pool, ISSUER, proofs=1, vetoed=vetoed)
    _write(tmp_path, _approved(ISSUER))

    code, lines = await _run(test_database_url, tmp_path)

    assert code == 0
    assert lines == [*_counts(), "kept, not as in its file:", f"  {ISSUER}"]
    assert before.state == state
    assert await _kept(db_pool, ISSUER) == before


def _write_invalid_files(folder: Path, outside: Path) -> list[str]:
    """Write one file per rule a file can break into ``folder`` and return their names, in name order."""
    person = {**_veto(ISSUER).model_dump(mode="json"), "ruc": PERSON}
    (folder / f"{PERSON}.json").write_text(json.dumps(person), encoding="utf-8")
    (folder / "20000000010.json").write_text("{not json", encoding="utf-8")
    (folder / "20000000028.json").write_bytes(b"\xff\xfe")
    _write(folder, _approved("20000000044"), "20000000036.json")
    padding = " " * MAX_FILE_CHARS
    (folder / "20000000052.json").write_text(file_text(_approved("20000000052")) + padding, encoding="utf-8")
    _write(outside, _approved("20000000079"))
    (folder / "20000000079.json").symlink_to(outside / "20000000079.json")
    (folder / "carpeta.json").mkdir()
    return [
        f"{PERSON}.json",
        "20000000010.json",
        "20000000028.json",
        "20000000036.json",
        "20000000052.json",
        "20000000079.json",
        "carpeta.json",
    ]


@session_loop
async def test_invalid_files_are_listed_and_the_good_one_is_loaded(
    db_pool: Pool, test_database_url: str, tmp_path: Path
) -> None:
    """R-5.11, D255: a file that breaks a rule is named and restores nothing; the run then ends in 1."""
    folder, outside = tmp_path / "learned_links", tmp_path / "outside"
    folder.mkdir()
    outside.mkdir()
    _write(folder, _approved(ISSUER))
    invalid = _write_invalid_files(folder, outside)

    code, lines = await _run(test_database_url, folder)

    async with db_pool.connection() as conn:
        cur = await conn.execute("SELECT ruc_emisor FROM learned_links")
        loaded = [row[0] for row in await cur.fetchall()]
    assert code == 1
    assert lines == [*_counts(loaded=1, invalid=len(invalid)), *(f"  '{name}'" for name in invalid)]
    assert loaded == [int(ISSUER)]


@session_loop
@pytest.mark.parametrize("names", [(), ("notes.txt",)])
async def test_folder_with_no_link_file_is_refused(
    test_database_url: str, tmp_path: Path, names: tuple[str, ...]
) -> None:
    """R-5.11, D255: a folder with no ``*.json`` loads nothing and ends in 1."""
    for name in names:
        (tmp_path / name).write_text("not a learned link", encoding="utf-8")

    assert await _run(test_database_url, tmp_path) == (1, [NO_FILES])


def _main(tmp_path: Path, folder: Path, database_url: str | None) -> tuple[int, list[str]]:
    """Run ``learned-links-load`` on ``folder`` through the command line, with a copy of the config."""
    config = tmp_path / "config.yaml"
    shutil.copy(EXAMPLE, config)
    shown: list[str] = []
    settings = Settings(config_path=config, database_url=database_url)
    code = cli.main(["learned-links-load", str(folder)], settings=settings, show=shown.append)
    return code, shown


@pytest.mark.usefixtures("db_pool")
def test_command_loads_a_folder(test_database_url: str, tmp_path: Path) -> None:
    """R-5.11, D255: ``learned-links-load <dir>`` loads the folder's file and ends in 0."""
    folder = tmp_path / "learned_links"
    folder.mkdir()
    _write(folder, _approved(ISSUER))

    code, shown = _main(tmp_path, folder, test_database_url)

    assert (code, shown) == (0, _counts(loaded=1))


@pytest.mark.usefixtures("db_pool")
def test_command_ends_in_1_for_an_invalid_file(test_database_url: str, tmp_path: Path) -> None:
    """R-5.11, D255: the command's exit code is 1 when a file breaks a rule."""
    folder = tmp_path / "learned_links"
    folder.mkdir()
    (folder / f"{ISSUER}.json").write_text("{not json", encoding="utf-8")

    code, shown = _main(tmp_path, folder, test_database_url)

    assert (code, shown) == (1, [*_counts(invalid=1), f"  '{ISSUER}.json'"])


@pytest.mark.parametrize("has_database", [True, False])
def test_command_refuses_a_missing_folder_or_database(
    test_database_url: str, tmp_path: Path, has_database: bool
) -> None:
    """R-5.11, D255: without a folder, or without ``DATABASE_URL``, the command exits 2 and loads nothing."""
    folder = tmp_path / "learned_links"
    if not has_database:
        folder.mkdir()

    with pytest.raises(SystemExit) as exited:
        _main(tmp_path, folder, test_database_url if has_database else None)

    assert exited.value.code == 2


@session_loop
async def test_load_logs_its_counts_and_no_issuer(
    test_database_url: str, tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    """R-5.11, D255: a load leaves one journal line with counts only, a warning when a file is invalid."""
    folder = tmp_path / "learned_links"
    folder.mkdir()
    _write(folder, _approved(ISSUER))

    with caplog.at_level("INFO", logger="invoicebot.learned_links_load"):
        await _run(test_database_url, folder)
        (folder / "bad.json").write_text("not json", encoding="utf-8")
        await _run(test_database_url, folder)

    first, second = [r for r in caplog.records if r.name == "invoicebot.learned_links_load"]
    assert first.levelname == "INFO"
    assert first.getMessage() == "learned links load: loaded=1 already=0 vetoed=0 differs=0 invalid=0"
    assert second.levelname == "WARNING"
    assert second.getMessage() == "learned links load: loaded=0 already=1 vetoed=0 differs=0 invalid=1"
    assert ISSUER not in caplog.text
    assert "bad.json" not in caplog.text


@session_loop
async def test_folder_with_no_link_file_logs_a_warning(
    test_database_url: str, tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    """R-5.11, D255: an empty folder is a warning in the journal, as well as the terminal line."""
    with caplog.at_level("WARNING", logger="invoicebot.learned_links_load"):
        await _run(test_database_url, tmp_path)

    assert [(record.levelname, record.getMessage()) for record in caplog.records] == [
        ("WARNING", "learned links load: no files in the folder")
    ]


@session_loop
async def test_load_logs_a_warning_for_a_kept_row_and_counts_a_veto(
    db_pool: Pool, test_database_url: str, tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    """R-5.11, D255: a row kept as it was and a veto applied are in the journal line's counts."""
    await _seed(db_pool, ISSUER, proofs=2, base=OTHER_BASE)
    await _seed(db_pool, OTHER_ISSUER, proofs=2)
    _write(tmp_path, _approved(ISSUER))
    _write(tmp_path, _veto(OTHER_ISSUER))

    with caplog.at_level("INFO", logger="invoicebot.learned_links_load"):
        await _run(test_database_url, tmp_path)

    (record,) = [r for r in caplog.records if r.name == "invoicebot.learned_links_load"]
    assert record.levelname == "WARNING"
    assert record.getMessage() == "learned links load: loaded=0 already=0 vetoed=1 differs=1 invalid=0"
