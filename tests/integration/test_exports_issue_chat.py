""" "Emitir" and its confirmation in the chat (R-E36, R-E42, R-E43), against Postgres and the fake issuer."""

from __future__ import annotations

from collections.abc import AsyncIterator
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest
import pytest_asyncio

from integration.catalog_chat import (
    CatalogChat,
    Sent,
    clean_catalog_chat,  # noqa: F401  autouse once imported
)
from integration.expenses_fakes import FakeFolders, FakeReader, NewFileSheets
from integration.exports_chat import (
    Issuing,
    clean_exports,  # noqa: F401  autouse once imported
    exports_chat,
)
from integration.purchases_chat import clean_purchases  # noqa: F401  autouse once imported
from integration.sales_chat import sales_deps, with_data_dir
from integration.test_exports_guide import _SEALS, _UNIT, _one, _operation
from invoicebot.channels.base import Button
from invoicebot.kernel import store
from invoicebot.modules.exports import ids, issue_codec, issues, records
from invoicebot.modules.exports.audit import By
from invoicebot.store.db import Pool
from invoicebot.sunat.fake_issuer import FakeIssuer
from invoicebot.sunat.issue_port import CreditNote, Invoice

pytestmark = pytest.mark.asyncio(loop_scope="session")

_SERIES = {
    "issuing_series_guide": "T001",
    "issuing_series_invoice": "F001",
    "issuing_series_credit_note": "F002",
}
_TEST_LINE = "PRUEBA: no es un documento real."
#: EM-090's own last words, after the data.
_DEADLINE = "No se puede deshacer."


def _section(
    kinds: tuple[str, ...] = ("guide", "invoice", "credit_note"), environment: str = "test"
) -> dict[str, Any]:
    return {"issuing": {"kinds": list(kinds), "environment": environment}, **_SERIES}


@pytest_asyncio.fixture(loop_scope="session", autouse=True)
async def clean_series(db_pool: Pool) -> AsyncIterator[None]:
    """No number spent before or after a test; ``clean_exports`` leaves the series alone."""
    await _spend_no_numbers(db_pool)
    yield
    await _spend_no_numbers(db_pool)


async def _spend_no_numbers(pool: Pool) -> None:
    async with pool.connection() as conn:
        await conn.execute("TRUNCATE exports_series")


async def _ready(
    pool: Pool,
    tmp_path: Path,
    section: dict[str, Any] | None = None,
    *,
    with_issuer: bool = True,
    issuer: FakeIssuer | None = None,
    folders: FakeFolders | None = None,
) -> tuple[CatalogChat, int, FakeIssuer]:
    """The admin's chat, an operation with all the guide's and the invoice's facts, and the issuer."""
    issuer = issuer or FakeIssuer()
    deps = replace(
        with_data_dir(sales_deps(folders=folders, sheet=NewFileSheets()), tmp_path), reader=FakeReader({})
    )
    chat = exports_chat(
        pool,
        tmp_path,
        "telegram",
        deps=deps,
        issuing=Issuing(issuer if with_issuer else None, section or _section()),
    )
    operation_id = await _operation(pool, chat, _UNIT | _SEALS)
    async with pool.connection() as conn:
        operation = await records.get_operation(conn, operation_id)
        assert operation is not None
        by = By("ana", await store.db_now(conn))
        await records.remember(conn, by, operation, "carrier", _UNIT["carrier_ruc"], "MTC-1")
        await records.remember(conn, by, operation, "vehicle", _UNIT["plate_tractor"], "TUC-1")
        await records.remember(conn, by, operation, "vehicle", _UNIT["plate_trailer"], "TUC-2")
        await records.save_unit(conn, by, operation, {"pallets": 20})
        await conn.execute(
            "UPDATE catalog_parties SET tax_id = '12-3456789', address = '1 Main St', country = 'US' "
            "WHERE id = %s",
            (operation.customer_id,),
        )
        await conn.execute("UPDATE sales_lines SET unit = 'CAJA'")
    return chat, operation_id, issuer


async def _attempts(pool: Pool, operation_id: int) -> list[issues.Issue]:
    async with pool.connection() as conn:
        return await issues.of_operation(conn, operation_id)


async def _last_number(pool: Pool, series: str) -> int | None:
    async with pool.connection() as conn:
        row = await (
            await conn.execute("SELECT last_number FROM exports_series WHERE series = %s", (series,))
        ).fetchone()
    return None if row is None else int(row[0])


def _titles(sent: Sent) -> list[str]:
    return [button.title for button in sent.buttons]


def _emit(sent: Sent) -> Button:
    """The "Emitir" button: "Volver" now ends the list (R-K46)."""
    [emit] = [button for button in sent.buttons if button.title == "Emitir"]
    return emit


async def _confirmation(chat: CatalogChat, operation_id: int, screen: str = "invoice") -> Sent:
    """Press "Emitir" on EM-047 (or EM-024) and return EM-090."""
    text_id = "EM-047" if screen == "invoice" else "EM-024"
    shown = _one(await chat.press(f"emb_{screen}_{operation_id}"), text_id)
    return _one(await chat.press(_emit(shown).id), "EM-090")


@pytest.mark.parametrize(
    ("section", "with_issuer"), [(_section(()), True), (_section(), False)], ids=["no kinds", "no issuer"]
)
async def test_switch_off_the_screens_read_as_today(
    db_pool: Pool, tmp_path: Path, section: dict[str, Any], with_issuer: bool
) -> None:
    """R-E40: no kind listed, or no issuer built, offers no "Emitir" anywhere."""
    chat, operation_id, _ = await _ready(db_pool, tmp_path, section, with_issuer=with_issuer)

    guide = _one(await chat.press(f"emb_guide_{operation_id}"), "EM-024")
    invoice = _one(await chat.press(f"emb_invoice_{operation_id}"), "EM-047")
    correct = _one(await chat.press(f"emb_correct_{operation_id}"), "EM-050")

    assert _titles(guide) == ["Subir guía", "Cambiar peso", "Ya la hice en SOL"]
    assert _titles(invoice) == ["Subir factura", "Volver"]
    assert _titles(correct) == ["Volver"]
    assert await _attempts(db_pool, operation_id) == []


async def test_the_tap_stores_one_waiting_attempt_and_sends_nothing(db_pool: Pool, tmp_path: Path) -> None:
    """R-E42, R-E43: EM-090 shows the data and ends with EM-547; the tap stores one attempt, EM-091."""
    chat, operation_id, issuer = await _ready(db_pool, tmp_path)

    shown = await chat.press(f"emb_invoice_{operation_id}")
    invoice = _one(shown, "EM-047")
    assert _titles(invoice) == ["Subir factura", "Emitir", "Volver"]
    confirmation = _one(await chat.press(_emit(invoice).id), "EM-090")

    assert _titles(confirmation) == ["Emitir ahora", "Cancelar", "Volver"]
    for part in (
        "Factura · serie F001",
        "Cliente:",
        "12-3456789",
        "1 Main St (US)",
        "IGV 0.00",
        "CAJAS -- FOB",
    ):
        assert part in confirmation.text
    assert confirmation.text.endswith(f"{_TEST_LINE}\n{_DEADLINE}")
    assert await _attempts(db_pool, operation_id) == []  # showing spends nothing

    done = _one(await chat.press(confirmation.buttons[0].id), "EM-091")

    [attempt] = await _attempts(db_pool, operation_id)
    assert "F001-1" in done.text
    assert (attempt.kind, attempt.state, attempt.series, attempt.number) == ("invoice", "waiting", "F001", 1)
    assert attempt.environment == "test"
    assert attempt.approved_by == "o"
    assert "number" not in attempt.data
    assert "series" not in attempt.data
    assert issuer.sent == []
    assert issuer.asked == []


async def test_production_screen_has_no_test_line(db_pool: Pool, tmp_path: Path) -> None:
    """R-E42: only ``test`` ends with EM-547."""
    chat, operation_id, _ = await _ready(db_pool, tmp_path, _section(environment="production"))

    confirmation = await _confirmation(chat, operation_id)

    assert _TEST_LINE not in confirmation.text


async def test_a_second_tap_answers_em098_and_stores_nothing(db_pool: Pool, tmp_path: Path) -> None:
    """R-E42: the button confirms once."""
    chat, operation_id, _ = await _ready(db_pool, tmp_path)
    confirmation = await _confirmation(chat, operation_id)
    await chat.press(confirmation.buttons[0].id)

    again = _one(await chat.press(confirmation.buttons[0].id), "EM-098")

    assert "F001-1" in again.text
    assert len(await _attempts(db_pool, operation_id)) == 1
    assert await _last_number(db_pool, "F001") == 1


async def test_changed_data_answers_em097_and_shows_it_again(db_pool: Pool, tmp_path: Path) -> None:
    """R-E42: a seal changed between the screen and the tap sends nothing; the new data is shown."""
    chat, operation_id, _ = await _ready(db_pool, tmp_path)
    confirmation = await _confirmation(chat, operation_id, "guide")
    async with db_pool.connection() as conn:
        await conn.execute("UPDATE exports_units SET seal_line = 'HL99999'")

    replies = await chat.press(confirmation.buttons[0].id)

    _one(replies, "EM-097")
    again = _one(replies, "EM-090")
    assert "HL99999" in again.text
    assert again.buttons[0].id != confirmation.buttons[0].id
    assert await _attempts(db_pool, operation_id) == []
    assert await _last_number(db_pool, "T001") is None
    assert [m.rule_id for m in replies] == ["EM-097", "EM-090"]
    _one(await chat.press(again.buttons[0].id), "EM-091")


@pytest.mark.parametrize("ending", ["rejected", "abandoned"])
async def test_the_old_button_after_a_finished_attempt_spends_no_number(
    db_pool: Pool, tmp_path: Path, ending: str
) -> None:
    """R-E42: an attempt made since changes which attempt was last, so the old button confirms nothing."""
    chat, operation_id, _ = await _ready(db_pool, tmp_path)
    old = await _confirmation(chat, operation_id)
    other = await _confirmation(chat, operation_id)
    await chat.press(other.buttons[0].id)
    async with db_pool.connection() as conn:
        await conn.execute(
            "UPDATE exports_issues SET state = %s, given_up_at = now() - interval '25 hours'", (ending,)
        )

    replies = await chat.press(old.buttons[0].id)

    _one(replies, "EM-097")
    assert _one(replies, "EM-090").buttons[0].id != old.buttons[0].id
    assert len(await _attempts(db_pool, operation_id)) == 1
    assert await _last_number(db_pool, "F001") == 1


async def test_the_tap_writes_an_audit_row_without_the_xml(db_pool: Pool, tmp_path: Path) -> None:
    """R-E43: the row names the series and number; it holds no data or XML."""
    chat, operation_id, _ = await _ready(db_pool, tmp_path)
    confirmation = await _confirmation(chat, operation_id)
    await chat.press(confirmation.buttons[0].id)

    async with db_pool.connection() as conn:
        async with conn.cursor() as cur:
            await cur.execute("SELECT number FROM exports_operations WHERE id = %s", (operation_id,))
            [(number,)] = await cur.fetchall()
        details = await store.audit_details(conn, ids.NAME, "issue", f"export:{number}")

    assert details == [{"kind": "invoice", "environment": "test", "series": "F001", "number": 1}]


async def test_a_non_admin_neither_sees_nor_taps_emitir(db_pool: Pool, tmp_path: Path) -> None:
    """R-E36, R-E42: only an admin's tap counts."""
    admin, operation_id, issuer = await _ready(db_pool, tmp_path)
    confirmation = await _confirmation(admin, operation_id)
    deps = replace(with_data_dir(sales_deps(sheet=NewFileSheets()), tmp_path), reader=FakeReader({}))
    chat = exports_chat(
        db_pool, tmp_path, "telegram", sender="daniel", deps=deps, issuing=Issuing(issuer, _section())
    )
    await chat.ready()
    async with db_pool.connection() as conn:
        await conn.execute(
            "INSERT INTO k_grants (profile_id, area, granted_by, granted_at) "
            "VALUES ('daniel', 'embarques', 'o', now())"
        )

    shown = _one(await chat.press(f"emb_invoice_{operation_id}"), "EM-047")
    replies = await chat.press(confirmation.buttons[0].id)
    await chat.press(f"emb_issue_{operation_id}_i")

    assert _titles(shown) == ["Subir factura", "Volver"]
    assert "EM-091" not in [m.rule_id for m in replies]
    assert await _attempts(db_pool, operation_id) == []
    assert await _last_number(db_pool, "F001") is None


async def test_missing_values_answer_em099(db_pool: Pool, tmp_path: Path) -> None:
    """R-E41: EM-099 names each value SUNAT needs that the bot does not hold; nothing is stored."""
    chat, operation_id, _ = await _ready(db_pool, tmp_path)
    shown = _one(await chat.press(f"emb_invoice_{operation_id}"), "EM-047")
    async with db_pool.connection() as conn:
        await conn.execute(
            "UPDATE catalog_parties SET tax_id = NULL, ruc = NULL, address = NULL WHERE kind = 'customer'"
        )

    replies = await chat.press(_emit(shown).id)

    missing = _one(replies, "EM-099")
    assert "Identificación" in missing.text
    assert "Dirección" in missing.text
    assert "EM-090" not in [m.rule_id for m in replies]
    assert await _attempts(db_pool, operation_id) == []


async def test_data_over_the_limit_is_sent_first_without_buttons(db_pool: Pool, tmp_path: Path) -> None:
    """R-E42: a long invoice's lines go in their own messages; EM-090 keeps the buttons."""
    chat, operation_id, _ = await _ready(db_pool, tmp_path)
    async with db_pool.connection() as conn:
        await conn.execute(
            "INSERT INTO sales_lines (version_id, position, text, quantity, unit, price) "
            "SELECT version_id, n + 1, 'Producto de prueba número ' || n, 1, 'CAJA', 1 "
            "FROM sales_lines, generate_series(1, 60) AS n LIMIT 60"
        )
    shown = _one(await chat.press(f"emb_invoice_{operation_id}"), "EM-047")

    replies = await chat.press(_emit(shown).id)

    data = [m for m in replies if m.rule_id == "EM-534"]
    confirmation = _one(replies, "EM-090")
    assert data
    assert all(m.buttons == () for m in data)
    assert [m.rule_id for m in replies][-1] == "EM-090"
    assert "Producto de prueba número 60" in "\n".join(m.text for m in data)
    assert _titles(confirmation) == ["Emitir ahora", "Cancelar", "Volver"]
    assert confirmation.text.endswith(f"{_TEST_LINE}\n{_DEADLINE}")
    assert "Producto de prueba" not in confirmation.text
    _one(await chat.press(confirmation.buttons[0].id), "EM-091")


async def test_a_credit_note_is_offered_for_the_invoice_the_bot_issued(db_pool: Pool, tmp_path: Path) -> None:
    """R-E41, R-E43: EM-050 offers "Emitir" for an accepted invoice of the bot; the note carries its lines."""
    chat, operation_id, _ = await _ready(db_pool, tmp_path)
    confirmation = await _confirmation(chat, operation_id)
    await chat.press(confirmation.buttons[0].id)
    async with db_pool.connection() as conn:
        operation = await records.get_operation(conn, operation_id)
        assert operation is not None
        await conn.execute("UPDATE exports_issues SET state = 'accepted'")
        new = records.NewFile("invoice", "drive-1", "F001-1.pdf", doc="F001-1")
        await records.add_file(conn, By("ana", await store.db_now(conn)), operation, new)

    correct = _one(await chat.press(f"emb_correct_{operation_id}"), "EM-050")
    assert _titles(correct) == ["Emitir", "Volver"]
    note = _one(await chat.press(correct.buttons[0].id), "EM-090")
    done = _one(await chat.press(note.buttons[0].id), "EM-091")

    assert "Nota de crédito · serie F002" in note.text
    assert "Anula: F001-1" in note.text
    assert "F002-1" in done.text
    [invoice, credit] = await _attempts(db_pool, operation_id)
    stored = issue_codec.decode("credit_note", credit.series, credit.number, credit.data)
    assert isinstance(stored, CreditNote)
    original = issue_codec.decode("invoice", invoice.series, invoice.number, invoice.data)
    assert isinstance(original, Invoice)
    assert stored.invoice == original
    assert stored.invoice_doc == "F001-1"


async def test_the_issue_confirmation_ends_in_volver_to_the_card(db_pool: Pool, tmp_path: Path) -> None:
    """R-K46: EM-090 ends in "Volver", which opens the card with the focus closed."""
    chat, operation_id, _ = await _ready(db_pool, tmp_path)

    confirmation = await _confirmation(chat, operation_id)

    assert confirmation.buttons[-1].id == f"emb_back_{operation_id}"
    assert confirmation.buttons[-1].title == "Volver"
    card = _one(await chat.press(confirmation.buttons[-1].id), "EM-011")
    assert "COT-2027-001" in card.text
    async with db_pool.connection() as conn:
        cur = await conn.execute("SELECT count(*) FROM k_focus")
        assert await cur.fetchone() == (0,)


@pytest.mark.parametrize(
    "change",
    [
        "UPDATE exports_operations SET state = 'cancelled'",
        "UPDATE exports_operations SET state = 'closed'",
        "UPDATE sales_quotes SET state = 'cancelled'",
    ],
    ids=["operation-cancelled", "operation-closed", "sale-cancelled"],
)
async def test_a_tap_after_the_operation_or_sale_ended_spends_no_number(
    db_pool: Pool, tmp_path: Path, change: str
) -> None:
    """R-E41, R-E42: an ended operation or sale is refused at the tap and nothing is stored."""
    chat, operation_id, issuer = await _ready(db_pool, tmp_path)
    confirmation = await _confirmation(chat, operation_id)
    async with db_pool.connection() as conn:
        await conn.execute(change)

    replies = await chat.press(confirmation.buttons[0].id)

    assert replies
    assert "EM-091" not in [m.rule_id for m in replies]
    assert await _attempts(db_pool, operation_id) == []
    assert await _last_number(db_pool, "F001") is None
    assert issuer.sent == []


@pytest.mark.parametrize(
    "tail",
    [
        "i_deadbeef_0",
        "i_deadbeef_",
        "i_deadbeef_x",
        "i_deadbeef_٣",
        "i_deadbeef_" + "9" * 40,
        "i__0",
        "z_deadbeef_0",
        "i_deadbeef_0_extra",
        "i",
        "",
    ],
)
async def test_a_tap_with_a_made_up_digest_or_attempt_spends_no_number(
    db_pool: Pool, tmp_path: Path, tail: str
) -> None:
    """R-E42: only the digest and last attempt the screen carried confirm; any other tap spends nothing."""
    chat, operation_id, _ = await _ready(db_pool, tmp_path)

    replies = await chat.press(
        f"emb_issuego_{operation_id}_{tail}" if tail else f"emb_issuego_{operation_id}"
    )

    assert "K-001" not in [m.rule_id for m in replies]
    assert "EM-091" not in [m.rule_id for m in replies]
    assert await _attempts(db_pool, operation_id) == []
    assert await _last_number(db_pool, "F001") is None


async def test_the_credit_note_tapped_twice_or_after_it_was_accepted_spends_one_number(
    db_pool: Pool, tmp_path: Path
) -> None:
    """R-E41, R-E42, R-E46: a second tap waits on the first; once accepted the invoice is reversed."""
    chat, operation_id, _ = await _ready(db_pool, tmp_path)
    confirmation = await _confirmation(chat, operation_id)
    await chat.press(confirmation.buttons[0].id)
    async with db_pool.connection() as conn:
        operation = await records.get_operation(conn, operation_id)
        assert operation is not None
        await conn.execute("UPDATE exports_issues SET state = 'accepted'")
        new = records.NewFile("invoice", "drive-1", "F001-1.pdf", doc="F001-1")
        await records.add_file(conn, By("ana", await store.db_now(conn)), operation, new)
    correct = _one(await chat.press(f"emb_correct_{operation_id}"), "EM-050")
    note = _one(await chat.press(correct.buttons[0].id), "EM-090")
    await chat.press(note.buttons[0].id)

    twice = await chat.press(note.buttons[0].id)
    _one(twice, "EM-098")
    async with db_pool.connection() as conn:
        await conn.execute("UPDATE exports_issues SET state = 'accepted' WHERE kind = 'credit_note'")
    after = await chat.press(note.buttons[0].id)

    _one(after, "EM-097")
    assert len(await _attempts(db_pool, operation_id)) == 2
    assert await _last_number(db_pool, "F002") == 1
