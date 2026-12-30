#!/usr/bin/env python3
"""Export the kept receipt cases as a private golden set with their telemetry (R-2.16, D127).

Usage: ``export_learning_set.py --out DIR``. ``DIR`` holds real photos and values, so it must be
outside every git checkout and out of any synced folder (Drive, OneDrive, Dropbox), which would
upload them. Every case gets ``telemetry/<id>.json``; a case whose six required fields are proven
also gets the golden pair ``<id>.jpg|png`` and ``<id>.json``, which is never rewritten. Questions
already in ``DIR``'s telemetry are kept, because the outbox drops old rows.
A purge does not reach ``DIR``. Prints one line of counts, never a value.
"""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import os
import sys
from collections import Counter
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any

from psycopg import AsyncConnection
from psycopg.rows import dict_row

from invoicebot.extract.accuracy import EXPECTED_FIELDS
from invoicebot.extract.fields import REQUIRED, Reading
from invoicebot.extract.merge import same_value
from invoicebot.pipeline.learning import LEARNING_DIRECTORY
from invoicebot.pipeline.questions import PRINTED_SOURCES
from invoicebot.rules.catalog import RULES
from invoicebot.settings import Settings
from invoicebot.store.db import create_pool
from invoicebot.store.invoices import load_reading

REPO = Path(__file__).resolve().parents[1]
_QUESTION_STATES = frozenset({"CONFIRMING", "CONFIRM_INVALID", "EXTRACT_FAILED"})
_QUESTION_RULES = [rule.id for rule in RULES.values() if rule.state in _QUESTION_STATES] + ["BR-E09"]
#: The sources that say a person or SUNAT stood behind a value, so it may have been typed.
_CONFIRMED_SOURCES = frozenset({"user", "sunat"})
_DIRECTORY_MODE = 0o700
_FILE_MODE = 0o600


def main(argv: list[str] | None = None) -> int:
    """Export every kept case under the data folder into ``--out`` (R-2.16)."""
    parser = argparse.ArgumentParser(description="Export the kept receipt cases.")
    parser.add_argument(
        "--out",
        type=Path,
        required=True,
        help="a private folder outside the repo and out of any synced folder (Drive, OneDrive, Dropbox)",
    )
    out = parser.parse_args(argv).out.resolve()
    if out.is_relative_to(REPO) or any((path / ".git").exists() for path in (out, *out.parents)):
        print("error: --out must be outside every git checkout", file=sys.stderr)
        return 1
    settings = Settings()
    if settings.database_url is None:
        print("error: DATABASE_URL must be set", file=sys.stderr)
        return 1
    _make_private(out)
    _make_private(out / "telemetry")
    # Should ``out`` ever end up inside a checkout, git still ignores all of it.
    if not (out / ".gitignore").exists():
        _write(out / ".gitignore", b"*\n")
    counts = asyncio.run(_export(settings.database_url, settings.data_dir, out))
    print(
        f"exported: {counts['exported']} already there: {counts['there']} "
        f"unproven: {counts['unproven']} mismatch: {counts['mismatch']} "
        f"check has_qr: {counts['check']}"
    )
    return 0


def _make_private(directory: Path) -> None:
    """Create ``directory`` owner-only; an existing one keeps its mode."""
    if not directory.is_dir():
        directory.mkdir(mode=_DIRECTORY_MODE, parents=True)
        directory.chmod(_DIRECTORY_MODE)  # mkdir's mode is cut by the umask


async def _export(database_url: str, data_dir: Path, out: Path) -> Counter[str]:
    """Export each case over a short-lived pool and count the outcomes."""
    counts: Counter[str] = Counter()
    pool = create_pool(database_url)
    await pool.open(wait=True)
    try:
        for folder in _case_folders(data_dir / LEARNING_DIRECTORY):
            async with pool.connection() as conn:
                counts.update(await _export_case(conn, folder, out))
    finally:
        await pool.close()
    return counts


def _case_folders(root: Path) -> list[Path]:
    """Return the folders of ``root`` named by an invoice id, without symlinks, in id order."""
    if not root.is_dir():
        return []
    folders = [
        path
        for path in root.iterdir()
        if path.name.isascii() and path.name.isdigit() and path.is_dir() and not path.is_symlink()
    ]
    return sorted(folders, key=lambda path: int(path.name))


async def _export_case(conn: AsyncConnection[Any], folder: Path, out: Path) -> list[str]:
    """Write one case's telemetry and golden pair; return the counters it adds to."""
    invoice_id = int(folder.name)
    photos = [p for p in (folder / "photo.jpg", folder / "photo.png") if p.is_file() and not p.is_symlink()]
    row = await _invoice(conn, invoice_id)
    if not photos or row is None:
        return []
    photo = await _matching_photo(conn, invoice_id, photos)
    if photo is None:
        return ["mismatch"]
    reading = await load_reading(conn, invoice_id) or Reading(fields={}, document_url=None)
    record = _record(folder / "record.json")
    proven = [
        name
        for name, field in reading.fields.items()
        if field.source not in PRINTED_SOURCES and field.flag is None and reading.value(name) is not None
    ]
    target = out / "telemetry" / f"{invoice_id}.json"
    telemetry = {
        "record": record,
        "fields": {
            name: {"value": f.value, "source": f.source, "confidence": f.confidence, "flag": f.flag}
            for name, f in reading.fields.items()
        },
        "typed": _typed(reading, record),
        "proven": proven,
        **row,
        "fetch": await _fetch_attempts(conn, invoice_id),
        "questions": _with_earlier(target, row["created_at"], await _questions(conn, invoice_id)),
    }
    _write(target, _json(telemetry))
    return _write_golden(out / str(invoice_id), photo, reading, proven, record)


def _write_golden(
    stem: Path, photo: Path, reading: Reading, proven: list[str], record: dict[str, Any] | None
) -> list[str]:
    """Write the golden pair when the required fields are proven; an existing one is kept (D127)."""
    expected = stem.with_suffix(".json")
    if expected.exists():
        return ["there"]
    if not set(REQUIRED) <= set(proven) or reading.fecha() is None:
        return ["unproven"]
    decoded = record is not None and (
        record.get("decoder") is not None or record.get("qr") in {"decoded", "checksum_failed"}
    )
    has_qr = decoded or any(field.source == "qr" for field in reading.fields.values())
    fields = {name: reading.fields[name].value for name in proven if name in EXPECTED_FIELDS}
    # The photo first: the JSON's presence then means the pair is complete.
    _write(stem.with_suffix(photo.suffix), photo.read_bytes())
    _write(expected, _json({"has_qr": has_qr, "fields": fields}))
    return ["exported"] if has_qr else ["exported", "check"]


def _typed(reading: Reading, record: dict[str, Any] | None) -> list[str] | None:
    """Return the required fields someone typed, or ``None`` with no record to compare with.

    SUNAT's confirmation overwrites the ``user`` source, so a ``sunat`` value the first read did
    not hold was typed.
    """
    if record is None:
        return None
    read = None if record.get("reading") is None else record["reading"]["fields"]
    typed = []
    for name in REQUIRED:
        field = reading.fields.get(name)
        if field is None or field.source not in _CONFIRMED_SOURCES:
            continue
        unchanged = (
            field.source == "sunat"
            and read is not None
            and name in read
            and same_value(name, read[name]["value"], field.value)
        )
        if not unchanged:
            typed.append(name)
    return typed


def _record(path: Path) -> dict[str, Any] | None:
    """Return the JSON object in ``path``, or ``None`` when it is missing or cut short."""
    if not path.is_file() or path.is_symlink():
        return None
    try:
        return dict(json.loads(path.read_text(encoding="utf-8")))
    except ValueError:
        return None


async def _invoice(conn: AsyncConnection[Any], invoice_id: int) -> dict[str, Any] | None:
    """Return the invoice columns the telemetry holds, or ``None`` when there is no such invoice."""
    async with conn.cursor(row_factory=dict_row) as cur:
        await cur.execute(
            """
            SELECT state, flow_id, rule_id, COALESCE(flow_data_json->'answers', '{}') AS answers,
                   created_at, updated_at
            FROM invoices WHERE id = %s
            """,
            (invoice_id,),
        )
        return await cur.fetchone()


async def _matching_photo(conn: AsyncConnection[Any], invoice_id: int, photos: list[Path]) -> Path | None:
    """Return the photo the invoice's files hold; ids repeat after a restore."""
    for photo in photos:
        digest = hashlib.sha256(photo.read_bytes()).hexdigest()
        cur = await conn.execute(
            "SELECT 1 FROM files WHERE invoice_id = %s AND sha256 = %s", (invoice_id, digest)
        )
        if await cur.fetchone() is not None:
            return photo
    return None


async def _fetch_attempts(conn: AsyncConnection[Any], invoice_id: int) -> list[tuple[Any, ...]]:
    """Return ``(fetcher, ok, reason)`` of the invoice's fetch attempts, oldest first."""
    cur = await conn.execute(
        "SELECT fetcher, ok, reason FROM fetch_attempts WHERE invoice_id = %s ORDER BY id", (invoice_id,)
    )
    return await cur.fetchall()


def _with_earlier(
    path: Path, created_at: datetime, rows: list[tuple[str, datetime]]
) -> list[tuple[str, str]]:
    """Return ``rows`` with the questions an earlier export wrote to ``path``, oldest first.

    Only an export of the same invoice counts: ids repeat after a restore or a reset.
    """
    earlier = _record(path) or {}
    if earlier.get("created_at") != created_at.isoformat():
        earlier = {}
    questions = {(rule, at) for rule, at in earlier.get("questions", [])}
    questions.update((rule, at.astimezone(UTC).isoformat()) for rule, at in rows)
    return sorted(questions, key=lambda question: question[1])


async def _questions(conn: AsyncConnection[Any], invoice_id: int) -> list[tuple[str, datetime]]:
    """Return ``(rule_id, created_at)`` of the questions asked about the invoice, oldest first."""
    cur = await conn.execute(
        """
        SELECT payload_json->>'rule_id', created_at FROM outbox
        WHERE invoice_id = %s AND payload_json->>'rule_id' = ANY(%s)
        ORDER BY id
        """,
        (invoice_id, _QUESTION_RULES),
    )
    return await cur.fetchall()


def _json(value: object) -> bytes:
    """Return ``value`` as JSON bytes, with timestamps in ISO form."""
    return json.dumps(value, default=_isoformat, ensure_ascii=False, indent=2).encode()


def _isoformat(value: date) -> str:
    """Return a date or timestamp in ISO form."""
    return value.isoformat()


def _write(path: Path, content: bytes) -> None:
    """Write ``content`` to ``path`` whole, readable by the owner only, replacing any link."""
    part = path.with_name(f"{path.name}.part")
    fd = os.open(part, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW, _FILE_MODE)
    with os.fdopen(fd, "wb") as out:
        os.fchmod(out.fileno(), _FILE_MODE)
        out.write(content)
    part.replace(path)


if __name__ == "__main__":
    sys.exit(main())
