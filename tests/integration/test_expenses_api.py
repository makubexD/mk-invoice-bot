"""R-G24: the expenses api other modules call, with the rights of R-G23 and Drive failures (R-G8, R-G11)."""

import asyncio
from collections.abc import AsyncIterator
from dataclasses import replace
from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

import pytest
import pytest_asyncio
from psycopg import AsyncConnection
from psycopg_pool import AsyncConnectionPool

from integration.catalog_db import clear_catalog
from integration.expenses_db import add_party, category_id, clear_expenses
from integration.expenses_fakes import SETTINGS as SECTION
from integration.expenses_fakes import FakeFolders, FakeSheet
from invoicebot.modules.expenses import api, changes, drive, expenses
from invoicebot.modules.expenses.records import ExpensesEnv, NewPayment
from invoicebot.modules.expenses.settings import Account, ExpenseSettings

pytestmark = pytest.mark.asyncio(loop_scope="session")

Pool = AsyncConnectionPool[AsyncConnection[Any]]
Conn = AsyncConnection[Any]

NOW = datetime(2026, 11, 14, 15, 0, tzinfo=UTC)
ACCOUNT = Account(code="BA-PEN", name="Banco A soles", currency="PEN", sheet_code="BCP S/")
SETTINGS = ExpenseSettings.model_validate(SECTION)
GASTOS = {"gastos"}
INVOICE = ("factura", "F001-123", Decimal("1200.00"), "PEN")


@pytest_asyncio.fixture(autouse=True, loop_scope="session")
async def _clean(db_pool: Pool) -> None:
    async with db_pool.connection() as conn:
        await clear_expenses(conn)
        await clear_catalog(conn)
        await conn.execute("DELETE FROM k_grants")


@pytest_asyncio.fixture(loop_scope="session")
async def conn(db_pool: Pool) -> AsyncIterator[Conn]:
    """Yield a connection whose writes are all rolled back."""
    async with db_pool.connection() as connection, connection.transaction(force_rollback=True):
        yield connection


@pytest.fixture
def folders() -> FakeFolders:
    fake = FakeFolders()
    fake.mkdir("root/2026/11/Compras - Pagos/01_Otro")
    fake.mkdir("root/2026/11/Compras - Pagos/02_X")
    return fake


@pytest.fixture
def env(folders: FakeFolders, tmp_path: Path) -> ExpensesEnv:
    return ExpensesEnv(
        folders, FakeSheet(), SETTINGS, tmp_path, ZoneInfo("America/Lima"), asyncio.Lock(), asyncio.Lock()
    )


def _payment(proof_ext: str | None = "jpg") -> NewPayment:
    return NewPayment(Decimal("1200.00"), "PEN", date(2026, 11, 14), ACCOUNT, proof_ext)


async def _create(
    conn: Conn, env: ExpensesEnv, areas: set[str] = GASTOS, *, person: str = "ana", with_payment: bool = False
) -> Any:
    expense, staged = await api.create_expense(
        conn,
        areas,
        env,
        person=person,
        opened_at=NOW,
        party_id=await add_party(conn, "Grifo Sur"),
        short_name="Grifo Sur",
        category_id=await category_id(conn, "Combustible"),
        payment=_payment() if with_payment else None,
        proof=b"proof" if with_payment else None,
        now=NOW,
    )
    if staged is not None:
        await drive.stage(env.data_dir, staged)
    return expense


async def test_create_expense_numbers_after_the_folders_and_stages_the_proof(
    conn: Conn, env: ExpensesEnv, folders: FakeFolders
) -> None:
    """R-G8: the number follows the Drive folders; the proof waits on disk and Drive is untouched."""
    writes = len(folders.calls)
    expense = await _create(conn, env, with_payment=True)
    proof = next(d for d in await expenses.documents(conn, expense.id) if d.kind == "payment_proof")
    assert expense.number == "G-2026-11-03"
    assert drive.stage_path(env.data_dir, proof.id, "jpg").read_bytes() == b"proof"
    assert [c for c in folders.calls[writes:] if c[0] in ("ensure_folder", "put_file")] == []


def _labelled(env: ExpensesEnv, labels: dict[int, str]) -> ExpensesEnv:
    return replace(env, settings=SETTINGS.model_copy(update={"folder_labels": labels}))


async def test_create_expense_names_the_folder_with_its_categorys_label(conn: Conn, env: ExpensesEnv) -> None:
    """R-G9: a category with a folder label puts it before the short name, in the folder and the concept."""
    fuel = await category_id(conn, "Combustible")

    expense = await _create(conn, _labelled(env, {fuel: "Grifos"}), with_payment=True)

    assert expense.folder_name == "03_Grifos_Grifo Sur"
    assert expense.number == "G-2026-11-03"
    (row,) = await expenses.book_rows(conn, expense.id)
    assert row.concept == "(03_Grifos_Grifo Sur) -- FACTURA PENDIENTE"


async def test_create_expense_ignores_another_categorys_label(conn: Conn, env: ExpensesEnv) -> None:
    """R-G9: a label belongs to its category; an expense of another one gets number and short name."""
    fuel = await category_id(conn, "Combustible")

    expense = await _create(conn, _labelled(env, {fuel + 1: "Comida"}))

    assert expense.folder_name == "03_Grifo Sur"


async def test_create_expense_without_the_area_is_denied(conn: Conn, env: ExpensesEnv) -> None:
    """R-G23: a person without gastos or admin cannot create."""
    with pytest.raises(api.ExpensesDenied, match="create"):
        await _create(conn, env, {"ventas"})


async def test_create_expense_when_drive_is_down_writes_nothing(
    conn: Conn, env: ExpensesEnv, folders: FakeFolders
) -> None:
    """R-G8: StorageUnavailable on the folder read leaves no expense and no used number."""
    folders.fail("child")
    with pytest.raises(api.StorageUnavailable):
        await _create(conn, env)
    cur = await conn.execute("SELECT COUNT(*) FROM expenses_expenses")
    assert (await cur.fetchone()) == (0,)
    cur = await conn.execute("SELECT COUNT(*) FROM expenses_months")
    assert (await cur.fetchone()) == (0,)


@pytest.mark.parametrize(
    ("areas", "person", "allowed"),
    [(GASTOS, "ana", True), (GASTOS, "luis", False), ({"admin"}, "yo", True)],
)
async def test_add_payment_follows_the_rights(
    conn: Conn, env: ExpensesEnv, areas: set[str], person: str, allowed: bool
) -> None:
    """R-G23: the creator and the owner may add a payment; another gastos person may not."""
    expense = await _create(conn, env)
    call = api.add_payment(
        conn, areas, env, person=person, expense_id=expense.id, payment=_payment(None), proof=None, now=NOW
    )
    if allowed:
        assert (await call)[0].expense_id == expense.id
    else:
        with pytest.raises(api.ExpensesDenied, match="change"):
            await call


async def test_file_document_invoice_goes_in_the_expense_folder(
    conn: Conn, env: ExpensesEnv, folders: FakeFolders
) -> None:
    """R-G10, R-G11: the invoice is saved as Factura_<doc>.pdf, then recorded as filed."""
    expense = await _create(conn, env)
    document = await api.file_document(
        conn, GASTOS, env, person="ana", expense_id=expense.id, kind="invoice", label=None,
        data=b"%PDF", ext="pdf", mime="application/pdf", invoice=INVOICE, now=NOW,
    )  # fmt: skip
    folder_id = (await expenses.get(conn, expense.id)).folder_id  # type: ignore[union-attr]
    assert document.file_name == "Factura_F001-123.pdf"
    assert folders.files_in(str(folder_id)) == {"Factura_F001-123.pdf": b"%PDF"}
    assert (await expenses.get(conn, expense.id)).invoice_state == "filed"  # type: ignore[union-attr]


async def test_file_document_invoice_when_drive_fails_stays_missing(
    conn: Conn, env: ExpensesEnv, folders: FakeFolders
) -> None:
    """R-G11: no invoice is filed unless its PDF is in the folder."""
    expense = await _create(conn, env)
    folders.fail("put_file")
    with pytest.raises(api.StorageUnavailable):
        await api.file_document(
            conn, GASTOS, env, person="ana", expense_id=expense.id, kind="invoice", label=None,
            data=b"%PDF", ext="pdf", mime="application/pdf", invoice=INVOICE, now=NOW,
        )  # fmt: skip
    assert (await expenses.get(conn, expense.id)).invoice_state == "missing"  # type: ignore[union-attr]


async def test_file_document_guia_goes_under_guias(
    conn: Conn, env: ExpensesEnv, folders: FakeFolders
) -> None:
    """R-G10: a guía is saved under Guias/ as Guia_01.pdf."""
    expense = await _create(conn, env)
    document = await api.file_document(
        conn, GASTOS, env, person="ana", expense_id=expense.id, kind="guia", label=None,
        data=b"g", ext="pdf", mime="application/pdf", invoice=None, now=NOW,
    )  # fmt: skip
    folder_id = (await expenses.get(conn, expense.id)).folder_id  # type: ignore[union-attr]
    guias = await folders.child(str(folder_id), "Guias")
    assert guias is not None
    assert document.file_name == "Guia_01.pdf"
    assert folders.files_in(guias.id) == {"Guia_01.pdf": b"g"}


async def test_add_payment_on_a_missing_expense_is_denied(conn: Conn, env: ExpensesEnv) -> None:
    """R-G23: a missing id answers like one the person may not see."""
    with pytest.raises(api.ExpensesDenied, match="change"):
        await api.add_payment(
            conn, GASTOS, env, person="ana", expense_id=999999, payment=_payment(None), proof=None, now=NOW
        )


async def test_get_expense_hides_other_creators(conn: Conn, env: ExpensesEnv) -> None:
    """R-G23: another gastos person sees none; the owner sees it."""
    expense = await _create(conn, env)
    assert await api.get_expense(conn, GASTOS, person="luis", expense_id=expense.id) is None
    seen = await api.get_expense(conn, {"admin"}, person="yo", expense_id=expense.id)
    assert seen is not None
    assert seen.id == expense.id


async def test_open_expenses_lists_only_the_persons_own(conn: Conn, env: ExpensesEnv) -> None:
    """R-G3, R-G23: ana's list holds her pending expenses, not luis's."""
    mine = await _create(conn, env)
    await _create(conn, env, person="luis")
    rows = await api.open_expenses(conn, GASTOS, person="ana")
    assert [row.expense_id for row in rows] == [mine.id]


async def test_get_expense_and_lists_need_the_gastos_area(conn: Conn, env: ExpensesEnv) -> None:
    """R-G23: a person who holds neither gastos nor admin sees nothing, even their own old expenses."""
    expense = await _create(conn, env)
    assert await api.get_expense(conn, {"ventas"}, person="ana", expense_id=expense.id) is None
    assert await api.open_expenses(conn, {"ventas"}, person="ana") == []


@pytest.mark.parametrize("ext", ["jpg/../../x", "JPG", "", "toolongext"])
async def test_a_bad_proof_extension_is_refused_before_any_write(
    conn: Conn, env: ExpensesEnv, ext: str
) -> None:
    """R-G10: an extension that could change a file's path or name is refused."""
    with pytest.raises(ValueError, match="extension"):
        await api.create_expense(
            conn, GASTOS, env, person="ana", opened_at=NOW, party_id=1, short_name="X", category_id=1,
            payment=NewPayment(Decimal("1.00"), "PEN", date(2026, 11, 14), ACCOUNT, ext), proof=b"p", now=NOW,
        )  # fmt: skip
    cur = await conn.execute("SELECT COUNT(*) FROM expenses_expenses")
    assert (await cur.fetchone()) == (0,)


async def test_a_proof_without_a_payment_extension_is_refused(conn: Conn, env: ExpensesEnv) -> None:
    """R-G11: bytes with nothing to name them by are refused."""
    with pytest.raises(ValueError, match="proof_ext"):
        await api.create_expense(
            conn, GASTOS, env, person="ana", opened_at=NOW, party_id=1, short_name="X", category_id=1,
            payment=_payment(None), proof=b"p", now=NOW,
        )  # fmt: skip


async def test_file_document_with_an_unknown_kind_touches_nothing(
    conn: Conn, env: ExpensesEnv, folders: FakeFolders
) -> None:
    """R-G10: an unknown kind is refused before Drive."""
    expense = await _create(conn, env)
    with pytest.raises(ValueError, match="kind"):
        await api.file_document(
            conn, GASTOS, env, person="ana", expense_id=expense.id, kind="foo", label=None,
            data=b"x", ext="pdf", mime="application/pdf", invoice=None, now=NOW,
        )  # fmt: skip
    assert [c for c in folders.calls if c[0] == "put_file"] == []


async def test_file_document_on_a_cancelled_expense_touches_nothing(
    conn: Conn, env: ExpensesEnv, folders: FakeFolders
) -> None:
    """R-G11: nothing goes to Drive for a cancelled expense."""
    expense = await _create(conn, env)
    await changes.cancel(conn, expense.id, actor="ana", now=NOW)
    with pytest.raises(ValueError, match="cancelled"):
        await api.file_document(
            conn, GASTOS, env, person="ana", expense_id=expense.id, kind="guia", label=None,
            data=b"x", ext="pdf", mime="application/pdf", invoice=None, now=NOW,
        )  # fmt: skip
    assert [c for c in folders.calls if c[0] == "put_file"] == []


@pytest.mark.parametrize(
    ("invoice", "message", "name"),
    [
        (("boleta", "B001-9", Decimal("5.00"), "PEN"), None, "Boleta_B001-9.pdf"),
        (("ticket", "R-1", Decimal("5.00"), "PEN"), "invoice kind", None),
        (("factura", "F001-1", None, "PEN"), "invoice needs", None),
        (None, "invoice needs", None),
    ],
)
async def test_file_document_invoice_kinds_and_missing_fields(
    conn: Conn, env: ExpensesEnv, invoice: Any, message: str | None, name: str | None
) -> None:
    """R-G14: a boleta is named Boleta_<doc>; an unknown kind or a missing field is refused."""
    expense = await _create(conn, env)
    call = api.file_document(
        conn, GASTOS, env, person="ana", expense_id=expense.id, kind="invoice", label=None,
        data=b"%PDF", ext="pdf", mime="application/pdf", invoice=invoice, now=NOW,
    )  # fmt: skip
    if message is None:
        assert (await call).file_name == name
    else:
        with pytest.raises(ValueError, match=message):
            await call


async def test_file_document_reuses_the_folder_already_made(conn: Conn, env: ExpensesEnv) -> None:
    """R-G9: a second file goes into the same expense folder."""
    expense = await _create(conn, env)
    for kind in ("guia", "guia"):
        await api.file_document(
            conn, GASTOS, env, person="ana", expense_id=expense.id, kind=kind, label=None,
            data=b"x", ext="pdf", mime="application/pdf", invoice=None, now=NOW,
        )  # fmt: skip
    names = [d.file_name for d in await expenses.documents(conn, expense.id) if d.kind == "guia"]
    assert names == ["Guia_01.pdf", "Guia_02.pdf"]


async def test_a_payment_in_another_currency_than_its_account_is_refused(
    conn: Conn, env: ExpensesEnv
) -> None:
    """R-G4: a USD payment cannot be booked on a PEN account."""
    expense = await _create(conn, env)
    usd = NewPayment(Decimal("5.00"), "USD", date(2026, 11, 14), ACCOUNT, None)
    with pytest.raises(ValueError, match="USD"):
        await api.add_payment(
            conn, GASTOS, env, person="ana", expense_id=expense.id, payment=usd, proof=None, now=NOW
        )


async def test_proofs_are_numbered_from_one_count(conn: Conn, env: ExpensesEnv) -> None:
    """R-G10: a proof filed alone and a payment's proof never get the same Pago_NN."""
    expense = await _create(conn, env, with_payment=True)
    await api.file_document(
        conn, GASTOS, env, person="ana", expense_id=expense.id, kind="payment_proof", label=None,
        data=b"x", ext="jpg", mime="image/jpeg", invoice=None, now=NOW,
    )  # fmt: skip
    await api.add_payment(
        conn, GASTOS, env, person="ana", expense_id=expense.id, payment=_payment(), proof=b"p", now=NOW
    )
    docs = await expenses.documents(conn, expense.id)
    assert [d.file_name for d in docs if d.kind == "payment_proof"] == [
        "Pago_01.jpg",
        "Pago_02.jpg",
        "Pago_03.jpg",
    ]


async def _file(conn: Conn, env: ExpensesEnv, expense_id: int, kind: str, ext: str) -> str | None:
    """File one document of ``kind`` and return the name it got."""
    mime = "application/pdf" if ext == "pdf" else "image/jpeg"
    document = await api.file_document(
        conn, GASTOS, env, person="ana", expense_id=expense_id, kind=kind, label=None,
        data=ext.encode(), ext=ext, mime=mime, invoice=None, now=NOW,
    )  # fmt: skip
    return document.file_name


@pytest.mark.parametrize(
    ("kind", "names"),
    [("payment_proof", ["Pago_01.jpg", "Pago_02.pdf"]), ("guia", ["Guia_01.jpg", "Guia_02.pdf"])],
)
async def test_a_file_after_a_filled_expected_one_takes_the_next_place(
    conn: Conn, env: ExpensesEnv, kind: str, names: list[str]
) -> None:
    """R-G10, R-G69: an expected document that was filled counts, whatever the next file's extension."""
    expense = await _create(conn, env)
    await changes.expect_document(conn, expense.id, kind, None, actor="ana", now=NOW)

    first = await _file(conn, env, expense.id, kind, "jpg")
    second = await _file(conn, env, expense.id, kind, "pdf")

    assert [first, second] == names
    assert await changes.missing(conn, expense.id) == ("factura",)


async def test_two_proofs_with_none_expected_take_places_one_and_two(conn: Conn, env: ExpensesEnv) -> None:
    """R-G10: with no expected document the places run as before."""
    expense = await _create(conn, env)

    filed = [await _file(conn, env, expense.id, "payment_proof", ext) for ext in ("jpg", "pdf")]

    assert filed == ["Pago_01.jpg", "Pago_02.pdf"]


async def test_a_refunds_proof_is_numbered_apart_from_a_filed_proof(conn: Conn, env: ExpensesEnv) -> None:
    """R-G10, R-Q16: money back has its own ``Devolucion_`` count and does not move the proofs' places."""
    expense = await _create(conn, env, with_payment=True)
    back = NewPayment(Decimal("100.00"), "PEN", date(2026, 11, 15), ACCOUNT, "jpg", direction="in")
    await api.add_payment(
        conn, GASTOS, env, person="ana", expense_id=expense.id, payment=back, proof=b"back", now=NOW
    )

    filed = await _file(conn, env, expense.id, "payment_proof", "pdf")

    docs = await expenses.documents(conn, expense.id)
    assert sorted(d.file_name or "" for d in docs if d.kind == "payment_proof") == [
        "Devolucion_01.jpg",
        "Pago_01.jpg",
        "Pago_02.pdf",
    ]
    assert filed == "Pago_02.pdf"


async def _until_blocked(watch: Conn, other: Conn, task: asyncio.Task[None]) -> None:
    async with asyncio.timeout(10):
        while not task.done():
            cur = await watch.execute("SELECT cardinality(pg_blocking_pids(%s))", (other.info.backend_pid,))
            row = await cur.fetchone()
            if row is not None and row[0]:
                return
            await asyncio.sleep(0.02)


async def test_two_files_racing_keep_the_pending_folder_suffixed(db_pool: Pool, env: ExpensesEnv) -> None:
    """R-G9, E-D144: the second file reads the folder the first recorded, so the flag stays True."""
    async with db_pool.connection() as setup:
        expense, _ = await api.create_expense(
            setup,
            GASTOS,
            env,
            person="ana",
            opened_at=NOW,
            party_id=await add_party(setup, "Grifo Sur"),
            short_name="Grifo Sur",
            category_id=await category_id(setup, "Combustible"),
            now=NOW,
        )

    async def file_in(conn: Conn, data: bytes) -> None:
        async with conn.transaction():
            await api.file_document(
                conn, GASTOS, env, person="ana", expense_id=expense.id, kind="quote", label=None,
                data=data, ext="pdf", mime="application/pdf", invoice=None, now=NOW,
            )  # fmt: skip

    async with db_pool.connection() as one, db_pool.connection() as two:
        task: asyncio.Task[None] | None = None
        try:
            async with one.transaction():
                await expenses.lock_for_naming(one, expense.id)
                task = asyncio.create_task(file_in(two, b"second"))
                await _until_blocked(one, two, task)
                await api.file_document(
                    one, GASTOS, env, person="ana", expense_id=expense.id, kind="quote",
                    label=None, data=b"first", ext="pdf", mime="application/pdf",
                    invoice=None, now=NOW,
                )  # fmt: skip
            await task
        finally:
            if task is not None:
                if not task.done():
                    task.cancel()
                await asyncio.gather(task, return_exceptions=True)

    async with db_pool.connection() as check:
        stored = await expenses.get(check, expense.id)
    assert stored is not None
    assert stored.folder_suffixed
    assert stored.folder_id is not None


async def test_file_document_twice_under_one_label_keeps_both_files(
    conn: Conn, env: ExpensesEnv, folders: FakeFolders
) -> None:
    """R-G10: every channel photo is "foto", so a second one gets its own name."""
    expense = await _create(conn, env)
    saved = []
    for data in (b"first", b"second"):
        document = await api.file_document(
            conn, GASTOS, env, person="ana", expense_id=expense.id, kind="other", label="foto",
            data=data, ext="jpg", mime="image/jpeg", invoice=None, now=NOW,
        )  # fmt: skip
        saved.append(document.file_name)
    assert len(set(saved)) == 2


_INVOICE = ("factura", "F001-9", Decimal("100.00"), "PEN")


async def _with_invoice(conn: Conn, env: ExpensesEnv) -> api.Expense:
    expense = await _create(conn, env)
    await api.file_document(
        conn, GASTOS, env, person="ana", expense_id=expense.id, kind="invoice", label=None,
        data=b"%PDF", ext="pdf", mime="application/pdf", invoice=_INVOICE, now=NOW,
    )  # fmt: skip
    return expense


async def _pay(conn: Conn, env: ExpensesEnv, expense_id: int, amount: str) -> None:
    payment = NewPayment(Decimal(amount), "PEN", date(2026, 11, 14), ACCOUNT, "jpg")
    await api.add_payment(
        conn, GASTOS, env, person="ana", expense_id=expense_id, payment=payment, proof=b"p", now=NOW
    )


async def test_an_invoice_number_is_filed_only_while_its_expense_lives(conn: Conn, env: ExpensesEnv) -> None:
    """R-G40: the vendor's number counts until its expense is annulled."""
    expense = await _with_invoice(conn, env)
    assert await api.invoice_filed(conn, expense.party_id, "F001-9")
    assert not await api.invoice_filed(conn, expense.party_id, "F001-8")

    await changes.cancel(conn, expense.id, actor="ana", now=NOW)
    assert not await api.invoice_filed(conn, expense.party_id, "F001-9")
    assert await api.repayment(conn, expense.id) == "cancelled"


async def test_repayment_is_done_when_the_payments_reach_the_total(conn: Conn, env: ExpensesEnv) -> None:
    """R-G40: none and part are open; the whole total is paid."""
    expense = await _with_invoice(conn, env)
    assert await api.repayment(conn, expense.id) == "open"
    await _pay(conn, env, expense.id, "60.00")
    assert await api.repayment(conn, expense.id) == "open"
    await _pay(conn, env, expense.id, "40.00")
    assert await api.repayment(conn, expense.id) == "paid"


async def test_file_document_with_an_existing_file_records_it_and_uploads_nothing(
    conn: Conn, env: ExpensesEnv, folders: FakeFolders
) -> None:
    """R-G71: an invoice already in Drive is recorded under its own id and name; no second copy is made."""
    expense = await _create(conn, env)
    folder_id = folders.mkdir("root/hand/01_Grifo Sur")
    await changes.set_folder(conn, expense.id, folder_id, suffixed=False)
    file_id = await folders.put_file(folder_id, "mine.pdf", b"%PDF", "application/pdf")

    document = await api.file_document(
        conn, GASTOS, env, person="ana", expense_id=expense.id, kind="invoice", label=None,
        data=b"", ext="pdf", mime="application/pdf", invoice=INVOICE, now=NOW,
        existing_file_id=file_id,
    )  # fmt: skip

    assert (document.file_id, document.file_name) == (file_id, "mine.pdf")
    assert folders.files_in(folder_id) == {"mine.pdf": b"%PDF"}
    assert (await expenses.get(conn, expense.id)).invoice_state == "filed"  # type: ignore[union-attr]


async def test_file_document_with_a_missing_existing_file_files_nothing(
    conn: Conn, env: ExpensesEnv, folders: FakeFolders, monkeypatch: pytest.MonkeyPatch
) -> None:
    """R-G71: a file removed from Drive meanwhile is refused and the invoice stays missing."""
    expense = await _create(conn, env)

    monkeypatch.setattr(folders, "look", _gone)

    with pytest.raises(api.ExistingFileGone):
        await api.file_document(
            conn, GASTOS, env, person="ana", expense_id=expense.id, kind="invoice", label=None,
            data=b"", ext="pdf", mime="application/pdf", invoice=INVOICE, now=NOW,
            existing_file_id="nope",
        )  # fmt: skip

    assert (await expenses.get(conn, expense.id)).invoice_state == "missing"  # type: ignore[union-attr]


async def _gone(_file_id: str) -> None:
    return None


async def test_read_folder_file_refuses_what_is_not_a_pdf_or_is_over_the_cap(
    folders: FakeFolders, monkeypatch: pytest.MonkeyPatch
) -> None:
    """R-G71, R-9: a file that does not start as a PDF, or is over the mail cap, is never read in."""
    ok = await folders.put_file("root", "a.pdf", b"%PDF-1.4 x", "application/pdf")
    bad = await folders.put_file("root", "b.pdf", b"<html>", "application/pdf")
    big = await folders.put_file(
        "root", "c.pdf", b"%PDF-" + b"0" * api.mail_filing.MAX_BYTES, "application/pdf"
    )

    assert (await api.read_folder_file(folders, ok)).data == b"%PDF-1.4 x"
    with pytest.raises(api.MediaRefused):
        await api.read_folder_file(folders, bad)
    with pytest.raises(api.MediaRefused):
        await api.read_folder_file(folders, big)
    monkeypatch.setattr(folders, "look", _gone)
    with pytest.raises(api.ExistingFileGone):
        await api.read_folder_file(folders, ok)
