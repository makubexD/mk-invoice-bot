"""R-K5, spec §4: the GA texts, the titles and the pieces the expense screens are filled with."""

from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path
from string import Formatter

import pytest

from invoicebot.kernel.texts import merge, spec_rows
from invoicebot.kernel.texts_es import KERNEL
from invoicebot.modules.admin.texts_es import ADMIN_CATALOG
from invoicebot.modules.bank.texts_es import BANK
from invoicebot.modules.catalog.texts_es import CATALOG
from invoicebot.modules.expenses import format as fmt
from invoicebot.modules.expenses.names import InvoiceState
from invoicebot.modules.expenses.records import Expense, Payment
from invoicebot.modules.expenses.settings import Account
from invoicebot.modules.expenses.texts_es import EXPENSES, PIECES, TITLES

SPEC = Path(__file__).parents[2] / "specs" / "erp" / "mvp4a" / "spec.md"
PART_IDS = [f"GA-{n:03d}" for n in (*range(1, 25), 25, 28, 29, 30, *range(33, 39))]
#: E8's container question (R-W6).
CONTAINER_IDS = ["GA-041", "GA-042", "GA-043"]
#: E8's offer to register a mailed invoice (R-W19).
REGISTER_IDS = ["GA-044", "GA-045", "GA-046", "GA-047"]
RUC_IDS = ["GA-048", "GA-049"]
#: Saying a document is missing, or no longer is (E-D699).
EXPECTED_IDS = [f"GA-{n:03d}" for n in range(50, 55)]
#: A vendor's invoice number already on another expense (R-G40), a held book row (R-G15), and where a
#: document that is not the invoice was saved (R-G13, E-D864).
NOTICE_IDS = ["GA-055", "GA-056", "GA-057"]
#: E5a's summary lines, written in the quotations spec.
SUMMARY_SPEC = SPEC.parents[1] / "mvp2b" / "spec.md"
SUMMARY_IDS = ["GA-039", "GA-040"]
#: A captured company receipt's questions and notices (R-G57 to R-G69).
CAPTURE_IDS = [f"GA-{n}" for n in range(612, 667)]
#: The texts and titles of the hand-typed row's screen (R-G70 to R-G73).
PENDING_ROW_IDS = [f"GA-{n}" for n in range(667, 685)]
PENDING_ROW_PLACEHOLDERS = {
    "GA-667": {"n"},
    "GA-669": {"folder_note"},
    "GA-057": {"path", "complete"},
    "GA-670": {"folder"},
    "GA-671": {"doc", "total", "amount"},
    "GA-672": {"doc", "concept"},
    "GA-675": {"folder"},
    "GA-676": {"folder"},
    "GA-679": {"amount"},
}
PENDING_ROW_TITLES = ["pending_row", "two_rows", "folder_invoices", "other_row", "cancel_adoption"]
CAPTURE_TITLES = [
    "capture_tip",
    "capture_name",
    "capture_not",
    "capture_cash",
    "capture_cash_pen",
    "capture_cash_usd",
    "capture_attach",
    "capture_other",
    "capture_none",
    "capture_pick",
    "capture_is_tip",
    "capture_currency",
    "capture_drop",
    "capture_drop_vendor",
    "capture_save",
    "open_folder",
    "open_book",
    "capture_send_proof",
]
NOW = datetime(2026, 11, 14, 15, 0, tzinfo=UTC)


def test_the_catalog_holds_this_parts_texts() -> None:
    """R-K5: GA-001 to GA-025, GA-028 to GA-030, GA-033 to GA-038 and the later parts."""
    assert (
        sorted(text_id for text_id in EXPENSES.entries if text_id < "GA-100")
        == PART_IDS + SUMMARY_IDS + CONTAINER_IDS + REGISTER_IDS + RUC_IDS + EXPECTED_IDS + NOTICE_IDS
    )


@pytest.mark.parametrize("text_id", SUMMARY_IDS)
def test_each_summary_text_equals_its_spec_row(text_id: str) -> None:
    """R-Q5: the spec is the source of the text."""
    assert EXPENSES.entries[text_id] == spec_rows(SUMMARY_SPEC, "GA-")[text_id]


@pytest.mark.parametrize(
    "text_id", PART_IDS + CONTAINER_IDS + REGISTER_IDS + RUC_IDS + EXPECTED_IDS + NOTICE_IDS
)
def test_each_text_equals_its_spec_row(text_id: str) -> None:
    """R-K5: the spec is the source of the text."""
    assert EXPENSES.entries[text_id] == spec_rows(SPEC, "GA-")[text_id].replace("\\n", "\n")


@pytest.mark.parametrize("key", sorted(TITLES))
def test_each_title_fits_a_button(key: str) -> None:
    """R-K16: a title is at most 20 characters, with its number filled in."""
    assert len(EXPENSES.entries[TITLES[key]].format(n=999)) <= 20


def test_the_catalogs_merge() -> None:
    """R-K5: no id is used twice across the modules."""
    assert "GA-001" in merge([KERNEL, ADMIN_CATALOG, CATALOG, BANK, EXPENSES])


def _payment(amount: str, day: int) -> Payment:
    return Payment(1, 1, "BA-PEN", date(2026, 11, day), Decimal(amount), "PEN", None, "ana", NOW)


def test_payments_text_without_payments_is_ninguno() -> None:
    """R-G14, D9: no payment, no state."""
    assert fmt.payments_text([], "pagado", EXPENSES.entries, "%d/%m/%Y") == "ninguno"


def test_payments_text_joins_the_payments_and_adds_the_state() -> None:
    """R-G14, D9: amounts and days joined, then the state in parentheses."""
    text = fmt.payments_text(
        [_payment("1200.00", 14), _payment("5.50", 15)], "pago parcial", EXPENSES.entries, "%d/%m/%Y"
    )
    assert text == "S/ 1,200.00 · 14/11/2026, S/ 5.50 · 15/11/2026 (pago parcial)"


@pytest.mark.parametrize(
    ("total", "expected"),
    [
        (None, "pagado S/ 1,200.00"),
        (Decimal(1500), "pago parcial"),
        (Decimal(1200), "pagado"),
        (Decimal(1000), "pagado de más"),
    ],
)
def test_payment_state_compares_the_payments_with_the_invoice(total: Decimal | None, expected: str) -> None:
    """R-G14, R-K5: no total names the amount; else below, equal or above it, in the catalog."""
    assert fmt.payment_state(Decimal(1200), "PEN", total, EXPENSES.entries) == expected


def _expense(state: InvoiceState) -> Expense:
    filed = state == "filed"
    return Expense(
        id=1,
        number="G-2026-11-14",
        year=2026,
        month=11,
        nn=14,
        party_id=1,
        category_id=1,
        folder_name="14_Grifo Sur",
        folder_id=None,
        invoice_state=state,
        invoice_kind="factura" if filed else None,
        invoice_doc="F001-123" if filed else None,
        invoice_total=Decimal("1200.00") if filed else None,
        invoice_currency="PEN" if filed else None,
        invoice_file_id=None,
        state="open",
        cancelled_at=None,
        created_by="ana",
        created_at=NOW,
    )


@pytest.mark.parametrize(
    ("state", "expected"),
    [("filed", "F001-123 · S/ 1,200.00"), ("missing", "falta"), ("not_applicable", "sin factura")],
)
def test_invoice_text(state: InvoiceState, expected: str) -> None:
    """R-G14: the card's invoice line in its three states."""
    assert fmt.invoice_text(_expense(state), EXPENSES.entries) == expected


@pytest.mark.parametrize(
    ("missing", "expected"), [(("factura", "guía"), "\nFalta: guía"), (("factura",), ""), ((), "")]
)
def test_missing_text_leaves_the_invoice_out(missing: tuple[str, ...], expected: str) -> None:
    """R-G14: a missing invoice shows once, on its own line."""
    assert fmt.missing_text(missing, EXPENSES.entries) == expected


def test_account_title_cuts_the_name_to_fit_a_row() -> None:
    """R-K16: the name cut to 14, then the currency: 20 characters in all."""
    account = Account(code="X", name="Banco de Ejemplo Largo", currency="USD", sheet_code="X")
    assert fmt.account_title(account) == "Banco de Ejemp · USD"


def test_cut_and_record_name() -> None:
    """R-K16, R-G26: titles are cut to 20; the file question names the expense."""
    assert fmt.cut("a" * 30) == "a" * 20
    assert fmt.record_name("G-2026-11-14", EXPENSES.entries) == "el gasto G-2026-11-14"
    assert EXPENSES.entries[PIECES["menu_title"]] == "Gastos y libro de bancos"


@pytest.mark.parametrize("text_id", sorted(text_id for text_id in EXPENSES.entries if text_id > "GA-100"))
def test_each_label_and_fragment_equals_its_spec_row(text_id: str) -> None:
    """R-K5: the words the admin may change are in the spec too."""
    assert EXPENSES.entries[text_id] == spec_rows(SPEC, "GA-")[text_id]


@pytest.mark.parametrize("text_id", CAPTURE_IDS)
def test_each_capture_text_is_in_the_catalog_as_the_spec_writes_it(text_id: str) -> None:
    """R-G60, R-G62 to R-G69: a captured receipt's texts are in the catalog and equal their spec rows."""
    assert EXPENSES.entries[text_id] == spec_rows(SPEC, "GA-")[text_id]


@pytest.mark.parametrize("key", CAPTURE_TITLES)
def test_each_capture_title_fits_a_button(key: str) -> None:
    """R-G60, R-G62 to R-G69, R-K16: a captured receipt's button titles are at most 20 characters."""
    assert len(EXPENSES.entries[PIECES[key]]) <= 20


@pytest.mark.parametrize("text_id", PENDING_ROW_IDS)
def test_each_pending_row_text_is_in_the_catalog_as_the_spec_writes_it(text_id: str) -> None:
    """R-G70 to R-G73: the hand-typed row's texts are in the catalog and equal their spec rows."""
    assert EXPENSES.entries[text_id] == spec_rows(SPEC, "GA-")[text_id]


@pytest.mark.parametrize("text_id", sorted(PENDING_ROW_PLACEHOLDERS))
def test_each_pending_row_text_has_its_placeholders(text_id: str) -> None:
    """R-G70 to R-G73: a text names exactly the parts the screens fill in."""
    fields = {name for _, name, _, _ in Formatter().parse(EXPENSES.entries[text_id]) if name}
    assert fields == PENDING_ROW_PLACEHOLDERS[text_id]


@pytest.mark.parametrize("key", PENDING_ROW_TITLES)
def test_each_pending_row_title_fits_a_button(key: str) -> None:
    """R-G70, R-K16: the hand-typed row's button titles are at most 20 characters."""
    assert len(EXPENSES.entries[PIECES[key]]) <= 20


@pytest.mark.parametrize(
    ("name", "said"),
    [("guía", "remisión"), ("constancia de pago", "voucher"), ("Foto del camión", "Foto del camión")],
)
def test_a_missing_document_is_called_as_the_admin_says(name: str, said: str) -> None:
    """R-A3, R-G69: our own document words follow the admin; a label a person typed stays."""
    texts = {**EXPENSES.entries, "GA-530": "remisión", "GA-666": "voucher"}
    assert fmt.document_word(name, texts) == said


def test_payments_text_follows_the_date_format() -> None:
    text = fmt.payments_text([_payment("5.50", 15)], "pagado", EXPENSES.entries, "%Y-%m-%d")
    assert text == "S/ 5.50 · 2026-11-15 (pagado)"
