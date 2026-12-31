"""R-G4: a refund-proposal button id carries a bigint-sized expense id, never an unbounded one."""

from invoicebot.modules.expenses import refunds


def test_parse_answer_rejects_an_oversized_expense_id() -> None:
    """R-G4: a forged 30-digit expense id is not a refund answer, so it never reaches the database."""
    key = ("BCP", 2026, 12, 1)
    good = refunds.answer_id(True, key, 42)[len("gas_lin_") :]
    assert refunds.parse_answer(good) is not None
    assert refunds.parse_answer(good.rsplit(":", 1)[0] + ":" + "9" * 30) is None
