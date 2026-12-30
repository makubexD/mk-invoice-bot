"""The export of the kept receipt cases into a private golden set (R-2.16, D127, D245)."""

from __future__ import annotations

import asyncio
import hashlib
import importlib.util
import json
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest
from psycopg.types.json import Jsonb

from invoicebot.extract.accuracy import load_expected
from invoicebot.extract.fields import Field, Reading, Source, reading_to_json
from invoicebot.store.db import Pool
from invoicebot.store.invoices import FileRecord, add_file, create_invoice, save_reading

pytestmark = pytest.mark.asyncio(loop_scope="session")

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / "scripts" / "export_learning_set.py"
RUC = "20000000001"
PHOTO = b"\xff\xd8\xff synthetic photo bytes"
VALUES = {
    "ruc_emisor": RUC,
    "tipo": "01",
    "serie": "F014",
    "numero": "15828",
    "fecha_emision": "2026-11-20",
    "total": "118.00",
}
UNKNOWN_ID = 1_999_999_997


def _fields(source: Source = "qr", **overrides: Field) -> dict[str, Field]:
    """Return the six required fields read by ``source``, with ``overrides``."""
    return {**{name: Field(value, source, 1.0) for name, value in VALUES.items()}, **overrides}


@dataclass(frozen=True)
class Case:
    """One seeded invoice with its kept photo."""

    invoice_id: int
    data_dir: Path
    out: Path

    @property
    def folder(self) -> Path:
        return self.data_dir / "learning" / str(self.invoice_id)

    def golden(self) -> Path:
        return self.out / f"{self.invoice_id}.json"

    def telemetry(self) -> dict[str, Any]:
        path = self.out / "telemetry" / f"{self.invoice_id}.json"
        return dict(json.loads(path.read_text()))


def _keep(folder: Path, record: Mapping[str, Any] | None, photo: bytes = PHOTO) -> None:
    """Write a case folder as the bot keeps it."""
    folder.mkdir(parents=True)
    (folder / "photo.jpg").write_bytes(photo)
    if record is not None:
        (folder / "record.json").write_text(json.dumps(record))


def _record(fields: Mapping[str, Field], decoder: str | None = None) -> dict[str, Any]:
    """Return a ``record.json`` whose reading holds ``fields``."""
    reading = Reading(fields=fields, document_url=None)
    return {"passes": [], "decoder": decoder, "reading": reading_to_json(reading)}


Seed = Callable[..., Awaitable[Case]]


@pytest.fixture
def seed(db_pool: Pool, tmp_path: Path) -> Seed:
    """Seed an invoice with ``fields`` and its kept case."""

    async def run(fields: Mapping[str, Field], record: Mapping[str, Any] | None = None) -> Case:
        sha = hashlib.sha256(PHOTO).hexdigest()
        async with db_pool.connection() as conn, conn.transaction():
            invoice_id = await create_invoice(conn, "profile-export", "whatsapp")
            await add_file(conn, invoice_id, FileRecord("photo", "tmp/x.jpg", None, sha, len(PHOTO)))
            await save_reading(conn, invoice_id, Reading(fields=fields, document_url=None))
        case = Case(invoice_id, tmp_path / "data", tmp_path / "out")
        _keep(case.folder, record)
        return case

    return run


Export = Callable[[Path], Awaitable[int]]


@pytest.fixture
def export(db_pool: Pool, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Export:
    """Run the script's ``main`` on the test database and data folder."""
    monkeypatch.setenv("DATABASE_URL", db_pool.conninfo)
    monkeypatch.setenv("DATA_DIR", str(tmp_path / "data"))
    spec = importlib.util.spec_from_file_location("export_learning_set", SCRIPT)
    assert spec is not None
    assert spec.loader is not None
    script = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(script)

    async def run(out: Path) -> int:
        return int(await asyncio.to_thread(script.main, ["--out", str(out)]))

    return run


async def test_proven_case_is_exported_as_a_golden_pair(seed: Seed, export: Export) -> None:
    """D127: six SUNAT fields make a golden case with the proven expected fields only."""
    case = await seed(
        _fields(
            "sunat",
            igv=Field("18.00", "qr", 1.0),
            tipo_doc_adq=Field("6", "qr", 1.0),
            base=Field("100.00", "ocr", 0.9),
        )
    )

    assert await export(case.out) == 0

    expected = load_expected(case.golden())
    assert expected.has_qr
    assert expected.fields == {**VALUES, "igv": "18.00"}
    assert (case.out / f"{case.invoice_id}.jpg").read_bytes() == PHOTO
    assert case.golden().stat().st_mode & 0o777 == 0o600
    assert case.out.stat().st_mode & 0o777 == 0o700


async def test_typed_value_is_exported(seed: Seed, export: Export) -> None:
    """R-2.16: a value the user typed is proven and exported."""
    case = await seed(_fields(serie=Field("F099", "user", 1.0)))

    await export(case.out)

    assert load_expected(case.golden()).fields["serie"] == "F099"


@pytest.mark.parametrize(
    "serie",
    [Field("F014", "ocr", 1.0), Field("F014", "qr", 1.0, "inferred")],
    ids=["ocr", "flagged"],
)
async def test_unproven_case_has_telemetry_only(
    seed: Seed, export: Export, capsys: pytest.CaptureFixture[str], serie: Field
) -> None:
    """D127: an OCR or flagged required field makes no golden case."""
    case = await seed(_fields(serie=serie))
    capsys.readouterr()

    await export(case.out)

    assert case.telemetry()["fields"]["serie"]["source"] == serie.source
    assert not case.golden().exists()
    assert not (case.out / f"{case.invoice_id}.jpg").exists()
    assert "unproven: 1" in capsys.readouterr().out


async def test_case_without_a_qr_is_counted_to_check(
    seed: Seed, export: Export, capsys: pytest.CaptureFixture[str]
) -> None:
    """D127: with every required field typed, has_qr is false and counted to check by eye."""
    case = await seed(_fields("user"))
    capsys.readouterr()

    await export(case.out)

    assert not load_expected(case.golden()).has_qr
    assert "check has_qr: 1" in capsys.readouterr().out


async def test_folder_without_an_invoice_or_a_number_writes_nothing(export: Export, tmp_path: Path) -> None:
    """R-2.16: only an invoice's folder is a case."""
    for name in (str(UNKNOWN_ID), "abc"):
        _keep(tmp_path / "data" / "learning" / name, None)

    assert await export(tmp_path / "out") == 0

    assert list((tmp_path / "out").rglob("*.json")) == []


async def test_photo_of_another_invoice_is_a_mismatch(
    seed: Seed, export: Export, capsys: pytest.CaptureFixture[str]
) -> None:
    """R-2.16: a photo whose hash the invoice does not have is skipped."""
    case = await seed(_fields())
    (case.folder / "photo.jpg").write_bytes(b"another photo")
    capsys.readouterr()

    await export(case.out)

    assert [p.name for p in case.out.rglob("*") if p.is_file()] == [".gitignore"]
    assert "mismatch: 1" in capsys.readouterr().out


async def test_existing_golden_file_is_not_rewritten(seed: Seed, export: Export) -> None:
    """R-2.16: a hand-set expected file survives, and no new photo is paired with it."""
    case = await seed(_fields())
    case.out.mkdir()
    case.golden().write_bytes(b"hand set")

    await export(case.out)

    assert case.golden().read_bytes() == b"hand set"
    assert not (case.out / f"{case.invoice_id}.jpg").exists()


async def test_telemetry_holds_the_read_and_the_questions(seed: Seed, export: Export, db_pool: Pool) -> None:
    """R-2.16: telemetry holds the record, the flow, the answers, sources and question rows."""
    record = _record(_fields())
    case = await seed(_fields(), record)
    async with db_pool.connection() as conn, conn.transaction():
        await conn.execute(
            "UPDATE invoices SET flow_id = 'work_microsoft', flow_data_json = %s WHERE id = %s",
            (Jsonb({"answers": {"concept": "taxi"}}), case.invoice_id),
        )
        for rule_id in ("BR-R03", "BR-V01"):
            await conn.execute(
                'INSERT INTO outbox (channel, "to", payload_json, state, invoice_id) '
                "VALUES ('whatsapp', 'profile-export', %s, 'sent', %s)",
                (Jsonb({"rule_id": rule_id}), case.invoice_id),
            )
        await conn.execute(
            "INSERT INTO fetch_attempts (invoice_id, fetcher, ok, reason, ms) "
            "VALUES (%s, 'portal', false, 'timeout', 1)",
            (case.invoice_id,),
        )

    await export(case.out)

    telemetry = case.telemetry()
    assert telemetry["record"] == record
    assert telemetry["flow_id"] == "work_microsoft"
    assert telemetry["answers"] == {"concept": "taxi"}
    assert telemetry["fields"]["serie"] == {"value": "F014", "source": "qr", "confidence": 1.0, "flag": None}
    assert telemetry["typed"] == []
    assert sorted(telemetry["proven"]) == sorted(VALUES)
    assert telemetry["fetch"] == [["portal", False, "timeout"]]
    assert [rule for rule, _ in telemetry["questions"]] == ["BR-R03"]


async def test_sunat_value_the_read_lacked_is_typed(seed: Seed, export: Export) -> None:
    """R-2.16: a SUNAT-confirmed value absent from the first read was typed."""
    read = _fields()
    del read["serie"]
    case = await seed(_fields("sunat"), _record(read))

    await export(case.out)

    assert case.telemetry()["typed"] == ["serie"]


async def test_typed_is_every_confirmed_field_when_nothing_was_read(seed: Seed, export: Export) -> None:
    """R-2.16: with an unreadable photo every user or SUNAT field was typed."""
    case = await seed(_fields("user"), {"passes": [], "decoder": None, "reading": None})

    await export(case.out)

    assert sorted(case.telemetry()["typed"]) == sorted(VALUES)


async def test_decoder_in_the_record_sets_has_qr(seed: Seed, export: Export) -> None:
    """D127: a decoded QR counts even when the XML then supplied every field."""
    case = await seed(_fields("xml"), _record(_fields("qr"), "zxing"))

    await export(case.out)

    assert load_expected(case.golden()).has_qr


async def test_out_inside_another_checkout_is_refused(export: Export, tmp_path: Path) -> None:
    """D127: a sibling checkout or worktree is refused too."""
    (tmp_path / "other").mkdir()
    (tmp_path / "other" / ".git").write_text("gitdir: elsewhere")

    assert await export(tmp_path / "other" / "set") == 1

    assert not (tmp_path / "other" / "set").exists()


async def test_existing_out_folder_keeps_its_mode_and_is_ignored_by_git(
    export: Export, tmp_path: Path
) -> None:
    """R-2.16: the export does not change a folder it did not create."""
    out = tmp_path / "out"
    out.mkdir()
    out.chmod(0o750)

    await export(out)

    assert out.stat().st_mode & 0o777 == 0o750
    assert (out / ".gitignore").read_text() == "*\n"


async def test_questions_of_an_earlier_export_survive_their_outbox_rows(
    seed: Seed, export: Export, db_pool: Pool
) -> None:
    """R-2.16: a pruned question stays in the telemetry, with its full time."""
    case = await seed(_fields())
    async with db_pool.connection() as conn, conn.transaction():
        await conn.execute(
            'INSERT INTO outbox (channel, "to", payload_json, state, invoice_id, created_at) '
            "VALUES ('whatsapp', 'profile-export', %s, 'sent', %s, '2026-11-20T10:05:00+00:00')",
            (Jsonb({"rule_id": "BR-R03"}), case.invoice_id),
        )
    await export(case.out)
    async with db_pool.connection() as conn, conn.transaction():
        await conn.execute("DELETE FROM outbox WHERE invoice_id = %s", (case.invoice_id,))

    await export(case.out)

    assert case.telemetry()["questions"] == [["BR-R03", "2026-11-20T10:05:00+00:00"]]
    assert "T" in case.telemetry()["created_at"]


async def test_questions_of_another_invoice_with_the_same_id_are_dropped(seed: Seed, export: Export) -> None:
    """R-2.16: ids repeat after a restore, so an older invoice's questions are not merged."""
    case = await seed(_fields())
    telemetry = case.out / "telemetry"
    telemetry.mkdir(parents=True)
    old = {"created_at": "2026-01-01T00:00:00+00:00", "questions": [["BR-R03", "2026-01-01T00:00:00+00:00"]]}
    (telemetry / f"{case.invoice_id}.json").write_text(json.dumps(old))

    await export(case.out)

    assert case.telemetry()["questions"] == []


async def test_sunat_value_that_differs_from_the_read_is_typed(seed: Seed, export: Export) -> None:
    """R-2.16: a SUNAT-confirmed value the first read had differently was typed."""
    case = await seed(_fields("sunat"), _record(_fields(total=Field("113.00", "ocr", 0.9))))

    await export(case.out)

    assert case.telemetry()["typed"] == ["total"]


async def test_out_inside_the_repo_is_refused(export: Export, capsys: pytest.CaptureFixture[str]) -> None:
    """D127: a real photo is never written inside the repo."""
    out = ROOT / "learning-export-refused"

    assert await export(out) == 1

    assert not out.exists()
    assert capsys.readouterr().err.startswith("error:")


async def test_printed_line_holds_no_stored_value(
    seed: Seed, export: Export, capsys: pytest.CaptureFixture[str]
) -> None:
    """R-2.16: the summary is counts only."""
    case = await seed(_fields())
    capsys.readouterr()

    await export(case.out)

    printed = capsys.readouterr().out
    assert len(printed.splitlines()) == 1
    assert not any(value in printed for value in (RUC, "F014", "15828", "118.00"))


@pytest.mark.parametrize("status", ["checksum_failed", "decoded"])
async def test_qr_status_in_the_record_sets_has_qr(
    seed: Seed, export: Export, capsys: pytest.CaptureFixture[str], status: str
) -> None:
    """D127, D247: a located code is not left to check by eye, decoder or not."""
    case = await seed(_fields("user"), {**_record(_fields("qr")), "qr": status})
    capsys.readouterr()

    await export(case.out)

    assert load_expected(case.golden()).has_qr
    assert "check has_qr: 0" in capsys.readouterr().out


async def test_usage_text_names_the_synced_folders(capsys: pytest.CaptureFixture[str]) -> None:
    """R-2.16: the usage text warns that a synced folder would upload the real photos."""
    spec = importlib.util.spec_from_file_location("export_learning_set_usage", SCRIPT)
    assert spec is not None
    assert spec.loader is not None
    script = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(script)

    with pytest.raises(SystemExit):
        script.main(["--help"])

    usage = " ".join(capsys.readouterr().out.split())
    assert "synced folder (Drive, OneDrive, Dropbox)" in usage
