"""R-E44, R-E47: an accepted document is filed in Drive and its step finishes; a rejected one is not."""

from __future__ import annotations

from pathlib import Path

import pytest

from integration.catalog_chat import (
    CatalogChat,
    clean_catalog_chat,  # noqa: F401  autouse once imported
)
from integration.expenses_fakes import FakeFolders
from integration.exports_chat import (
    clean_exports,  # noqa: F401  autouse once imported
    run_gate,
    sent,
)
from integration.purchases_chat import clean_purchases  # noqa: F401  autouse once imported
from integration.sales_chat import OPERATIONS
from integration.test_exports_guide import _one
from integration.test_exports_issue_chat import (
    _attempts,
    _confirmation,
    _ready,
    _section,
    clean_series,  # noqa: F401  autouse once imported
)
from invoicebot.kernel.registry import TaskDegraded
from invoicebot.kernel.storage import StorageUnavailable
from invoicebot.modules.exports import records
from invoicebot.store.db import Pool
from invoicebot.sunat.fake_issuer import FakeIssuer, Scripted
from invoicebot.sunat.issue_port import Answer

pytestmark = pytest.mark.asyncio(loop_scope="session")

_PDF = b"%PDF-1.4 fake"
_ACCEPTED = Answer(state="accepted", code="0", message="aceptado", notes=("obs 1",), cdr=b"cdr", pdf=_PDF)


def _names(folders: FakeFolders) -> list[str]:
    return sorted(item.name for items in folders._items.values() for item in items if "." in item.name)


async def _taken(
    pool: Pool, tmp_path: Path, answer: Answer, environment: str = "production"
) -> tuple[CatalogChat, int, FakeIssuer, FakeFolders]:
    """An invoice attempt stored and ready for the task, SUNAT scripted to ``answer``."""
    folders = FakeFolders(OPERATIONS)
    issuer = FakeIssuer(environment, send_script=[Scripted(answer)])
    chat, operation_id, _ = await _ready(
        pool, tmp_path, _section(("invoice",), environment), issuer=issuer, folders=folders
    )
    shown = await _confirmation(chat, operation_id)
    await chat.press(shown.buttons[0].id)
    return chat, operation_id, issuer, folders


async def _files(pool: Pool, operation_id: int) -> list[records.File]:
    async with pool.connection() as conn:
        return await records.files_of(conn, operation_id)


async def test_em092_shows_a_bounded_copy_of_sunats_observations(db_pool: Pool, tmp_path: Path) -> None:
    """R-E44: the chat shows ten observations of at most 200 characters, on one line each; Drive keeps all."""
    notes = ("x" * 300, *(f"obs {number}" for number in range(2, 13)))
    answer = Answer(state="accepted", code="0", message="aceptado", notes=notes, cdr=b"cdr", pdf=_PDF)
    chat, _, _, _ = await _taken(db_pool, tmp_path, answer)
    await run_gate(chat, db_pool, "issue")

    [message] = await sent(db_pool, "EM-092")
    assert "x" * 200 in message.text
    assert "x" * 201 not in message.text
    assert "obs 10" in message.text
    assert "obs 11" not in message.text


async def test_an_accepted_invoice_is_filed_and_its_step_done(db_pool: Pool, tmp_path: Path) -> None:
    """R-E44: XML, receipt and PDF in Drive, number and total recorded, step done, EM-092 with notes."""
    chat, operation_id, _, folders = await _taken(db_pool, tmp_path, _ACCEPTED)
    await run_gate(chat, db_pool, "issue")

    [file] = [each for each in await _files(db_pool, operation_id) if each.kind == "invoice"]
    [message] = await sent(db_pool, "EM-092")
    async with db_pool.connection() as conn:
        done = await (await conn.execute("SELECT invoice_ok_at FROM exports_documents")).fetchone()
    assert (file.doc, file.total is not None) == ("F001-1", True)
    assert all(name.rsplit(".", 1)[0].endswith("_Factura_F001-1") for name in _names(folders))
    assert len(_names(folders)) == 3
    assert {name.rsplit(".", 1)[1] for name in _names(folders)} == {"xml", "zip", "pdf"}
    assert done is not None
    assert done[0] is not None
    assert "F001-1" in message.text
    assert "obs 1" in message.text
    [attempt] = await _attempts(db_pool, operation_id)
    assert attempt.filed_at is not None


async def test_a_rejection_shows_one_line_of_200_characters_and_files_nothing(
    db_pool: Pool, tmp_path: Path
) -> None:
    """R-E44: code and text cut to one line; the step stays open."""
    rejected = Answer(state="rejected", code="2324", message="línea 1\n" + "x" * 400)
    chat, operation_id, _, folders = await _taken(db_pool, tmp_path, rejected)
    await run_gate(chat, db_pool, "issue")

    [message] = await sent(db_pool, "EM-093")
    [attempt] = await _attempts(db_pool, operation_id)
    assert attempt.state == "rejected"
    assert "\n" not in message.text.split("SUNAT rechazó F001-1: ")[1].split("\nEmítela")[0]
    assert len(message.text.split("SUNAT rechazó F001-1: ")[1].split("\nEmítela")[0]) <= 200
    assert [each for each in await _files(db_pool, operation_id) if each.kind == "invoice"] == []
    assert _names(folders) == []


async def test_a_drive_failure_is_filed_on_the_next_run_with_one_send(db_pool: Pool, tmp_path: Path) -> None:
    """R-E44: the answer is kept, so a Drive outage retries the filing and never the sending."""
    chat, operation_id, issuer, folders = await _taken(db_pool, tmp_path, _ACCEPTED)
    folders.fail("put_file")
    with pytest.raises(TaskDegraded):
        await run_gate(chat, db_pool, "issue")
    [first] = await _attempts(db_pool, operation_id)
    await run_gate(chat, db_pool, "issue")
    [second] = await _attempts(db_pool, operation_id)

    assert (first.state, first.filed_at) == ("accepted", None)
    assert second.filed_at is not None
    assert len(issuer.sent) == 1
    assert len(await sent(db_pool, "EM-092")) == 1


async def test_a_drive_failure_between_the_files_leaves_no_orphan_or_second_set(
    db_pool: Pool, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """R-E44: Drive fails after the XML is saved; the retry reuses it and files no ``_2`` set."""
    chat, _operation_id, _issuer, folders = await _taken(db_pool, tmp_path, _ACCEPTED)
    real_put = folders.put_file
    puts: list[str] = []

    async def flaky(folder_id: str, name: str, data: bytes, mime: str) -> str:
        if len(puts) == 1:  # the XML is saved; the receipt fails once
            puts.append("failed")
            raise StorageUnavailable("put_file")
        puts.append(name)
        return await real_put(folder_id, name, data, mime)

    monkeypatch.setattr(folders, "put_file", flaky)
    with pytest.raises(TaskDegraded):
        await run_gate(chat, db_pool, "issue")
    assert len(_names(folders)) == 1  # the XML alone, saved before the failure
    await run_gate(chat, db_pool, "issue")

    assert len(_names(folders)) == 3
    assert not any("_2." in name for name in _names(folders))
    assert {name.rsplit(".", 1)[1] for name in _names(folders)} == {"xml", "zip", "pdf"}
    [file] = [each for each in await _files(db_pool, _operation_id) if each.kind == "invoice"]
    assert file.name.endswith(".pdf")
    assert len(await sent(db_pool, "EM-092")) == 1


async def test_a_drive_failure_while_filing_is_logged_by_class(
    db_pool: Pool, tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    """R-E44, BR-O08: an unfiled invoice fails the run, logged by class."""
    chat, _operation_id, _issuer, folders = await _taken(db_pool, tmp_path, _ACCEPTED)
    folders.fail("put_file")
    with caplog.at_level("WARNING"), pytest.raises(TaskDegraded):
        await run_gate(chat, db_pool, "issue")

    assert "accepted but not filed" in caplog.text


async def test_an_accepted_test_document_is_saved_as_prueba_and_counts_for_nothing(
    db_pool: Pool, tmp_path: Path
) -> None:
    """R-E47: ``_PRUEBA`` in the name, no file row, the step open, EM-092 ends with EM-547."""
    chat, operation_id, _, folders = await _taken(db_pool, tmp_path, _ACCEPTED, "test")
    await run_gate(chat, db_pool, "issue")

    [message] = await sent(db_pool, "EM-092")
    async with db_pool.connection() as conn:
        done = await (await conn.execute("SELECT invoice_ok_at FROM exports_documents")).fetchone()
    assert _names(folders)
    assert all(name.rsplit(".", 1)[0].endswith("_PRUEBA") for name in _names(folders))
    assert [each for each in await _files(db_pool, operation_id) if each.kind == "invoice"] == []
    assert done is None or done[0] is None
    assert message.text.endswith("PRUEBA: no es un documento real.")


async def test_an_accepted_guide_finishes_its_step(db_pool: Pool, tmp_path: Path) -> None:
    """R-E44: the guide step is done and its number kept, so its reminders stop."""
    issuer = FakeIssuer("production", send_script=[Scripted(_ACCEPTED)])
    chat, operation_id, _ = await _ready(
        db_pool, tmp_path, _section(("guide",), "production"), issuer=issuer, folders=FakeFolders(OPERATIONS)
    )
    shown = await _confirmation(chat, operation_id, "guide")
    await chat.press(shown.buttons[0].id)
    await run_gate(chat, db_pool, "issue")

    async with db_pool.connection() as conn:
        unit = await records.get_unit(conn, operation_id)
    assert unit is not None
    assert unit.guide_done_at is not None
    assert unit.guide_doc == "T001-1"


async def test_an_accepted_credit_note_is_filed_with_the_total_it_reverses(
    db_pool: Pool, tmp_path: Path
) -> None:
    """R-E44: the note enters the sum of EM-052 with the invoice's total."""
    issuer = FakeIssuer("production", send_script=[Scripted(_ACCEPTED), Scripted(_ACCEPTED)])
    chat, operation_id, _ = await _ready(
        db_pool,
        tmp_path,
        _section(("invoice", "credit_note"), "production"),
        issuer=issuer,
        folders=FakeFolders(OPERATIONS),
    )
    shown = await _confirmation(chat, operation_id)
    await chat.press(shown.buttons[0].id)
    await run_gate(chat, db_pool, "issue")
    correct = _one(await chat.press(f"emb_correct_{operation_id}"), "EM-050")
    note = _one(await chat.press(correct.buttons[0].id), "EM-090")
    await chat.press(note.buttons[0].id)
    await run_gate(chat, db_pool, "issue")

    files = {each.kind: each for each in await _files(db_pool, operation_id)}
    assert files["credit_note"].doc == "F002-1"
    assert files["credit_note"].total == files["invoice"].total
    async with db_pool.connection() as conn:
        done = await (await conn.execute("SELECT invoice_ok_at FROM exports_documents")).fetchone()
    assert done is not None
    assert done[0] is None  # the reversed invoice no longer stands (R-E44)
