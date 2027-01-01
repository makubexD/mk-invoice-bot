"""The pure rules of a receipt from abroad that registers by itself: each case with its result (R-G81)."""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, date, datetime
from decimal import Decimal

import pytest

from invoicebot.kernel.files import MediaFile
from invoicebot.modules.expenses import mail_auto, mail_receipt
from invoicebot.modules.expenses.mail_auto import Ask, Auto, Book, Holder, Last, MailFacts
from invoicebot.modules.expenses.reading import ProofReading

LISTED = datetime(2026, 12, 1, 10, 0, tzinfo=UTC)
RECEIVED = datetime(2026, 12, 30, 12, 0, tzinfo=UTC)
HOLDER = Holder(7, ("Nube Sur", "Nube Sur, Inc."), False, LISTED)
COMPANY = "ventas@empresa.example"
MAIL = MailFacts(True, RECEIVED, (HOLDER,), ("otro@example.org", COMPANY), COMPANY)
FILE = MediaFile(b"%PDF-1.7 receipt", "application/pdf", "Receipt-2713.pdf")
PAPER = "Receipt\nNube Sur, Inc.\nReceipt number 2713-0183-0853\nAmount paid $105.00"
READING = ProofReading(
    Decimal("105.00"), "USD", date(2026, 12, 28), None, receipt_no="2713-0183-0853", paid=True
)
FOUND = mail_receipt.Choice(mail_receipt.FOUND, FILE, READING)
LAST = Last("USD", Decimal("100.00"), "BA-USD", 3)


def _decide(  # noqa: PLR0913  # every fact of a decision, each a keyword of its own
    mail: MailFacts = MAIL,
    choice: mail_receipt.Choice = FOUND,
    text: str = PAPER,
    last: Last | None = LAST,
    *,
    book: Book | None = None,
    number_taken: bool = False,
    in_book: bool = False,
    limit_percent: int = 20,
    untidy: bool = False,
) -> Auto | Ask:
    known = book or Book(number_taken=number_taken, in_book=in_book)
    return mail_auto.decide(mail, choice, text, last, book=known, limit_percent=limit_percent, untidy=untidy)


def _found(**changes: object) -> mail_receipt.Choice:
    return mail_receipt.Choice(mail_receipt.FOUND, FILE, replace(READING, **changes))  # type: ignore[arg-type]


def test_every_condition_holding_registers_with_the_last_account_and_category() -> None:
    """R-G81: all hold, so it registers for the listed seller with the vendor's last account and category."""
    assert _decide() == Auto(
        7,
        "Nube Sur",
        "2713-0183-0853",
        Decimal("105.00"),
        "USD",
        date(2026, 12, 28),
        "BA-USD",
        3,
    )


def test_an_unverified_sender_is_refused_and_is_never_asked_about() -> None:
    """R-G80, GA-761: the mailbox does not vouch for it, so nothing opens; the mail keeps its warning."""
    verdict = _decide(replace(MAIL, verified=False))

    assert verdict == Ask(mail_auto.UNVERIFIED)
    assert isinstance(verdict, Ask)
    assert verdict.silent


@pytest.mark.parametrize(
    "mail",
    [
        replace(MAIL, holders=()),
        replace(MAIL, holders=(replace(HOLDER, listed_at=None),)),
        replace(MAIL, holders=(replace(HOLDER, has_ruc=True),)),
    ],
    ids=["no vendor lists it", "no moment of listing", "a vendor with a RUC"],
)
def test_an_address_nobody_listed_for_this_is_never_automatic(mail: MailFacts) -> None:
    """R-G81: an address with no moment of listing, or of a vendor with a RUC, only offers the button."""
    verdict = _decide(mail)

    assert verdict == Ask(mail_auto.UNLISTED)
    assert isinstance(verdict, Ask)
    assert verdict.silent


@pytest.mark.parametrize(
    "received", [LISTED, datetime(2026, 11, 20, tzinfo=UTC), None], ids=["same moment", "older", "unknown"]
)
def test_a_mail_not_received_after_its_address_was_listed_is_offered_only(received: datetime | None) -> None:
    """R-G81, point 2: older mail, and a mail with no known day, never register by themselves."""
    verdict = _decide(replace(MAIL, received_at=received))

    assert verdict == Ask(mail_auto.OLD)
    assert isinstance(verdict, Ask)
    assert verdict.silent


@pytest.mark.parametrize(
    ("recipients", "company"),
    [
        (("cliente@otra-empresa.example",), COMPANY),
        ((), COMPANY),
        (None, COMPANY),
        ((COMPANY,), ""),
    ],
)
def test_a_mail_not_sent_to_the_company_address_asks_aloud(
    recipients: tuple[str, ...] | None, company: str
) -> None:
    """R-G81: no company address among the To or Cc (none kept, none known) asks and the admin is told."""
    ask = mail_auto.check_sender(replace(MAIL, recipients=recipients, company_address=company))

    assert ask == Ask(mail_auto.NOT_TO_US)
    assert not ask.silent  # type: ignore[union-attr]  # an Ask, by the line above


def test_the_company_address_among_the_recipients_passes() -> None:
    """R-G81: the listed vendor is returned when the company's address is one of the recipients."""
    assert mail_auto.check_sender(MAIL) == HOLDER


def test_an_address_on_two_vendors_asks() -> None:
    """R-G81, point 3: the seller cannot be told, so it asks, and the admin is told."""
    other = replace(HOLDER, party_id=8, names=("Otro",))

    verdict = _decide(replace(MAIL, holders=(HOLDER, other)))

    assert verdict == Ask(mail_auto.TWO_VENDORS)
    assert isinstance(verdict, Ask)
    assert not verdict.silent


def test_an_unpaid_invoice_only_asks() -> None:
    """R-G80: an "Invoice" with no "Amount paid" is not a receipt."""
    assert _decide(choice=mail_receipt.Choice(mail_receipt.UNPAID)) == Ask(mail_auto.UNPAID)


def test_a_mail_with_nothing_readable_asks() -> None:
    """R-G81: no number and no paid amount found."""
    assert _decide(choice=mail_receipt.Choice(mail_receipt.NONE)) == Ask(mail_auto.UNREADABLE)


@pytest.mark.parametrize(
    "changes",
    [
        {"amount": None},
        {"amount": Decimal("0")},
        {"currency": None},
        {"paid_on": None},
        {"receipt_no": None},
        {"paid": False},
        {"other_amounts": True},
    ],
    ids=["no amount", "zero amount", "no currency", "no date", "no number", "not paid", "amount in doubt"],
)
def test_any_field_unread_or_in_doubt_asks(changes: dict[str, object]) -> None:
    """R-G81: "could not read all of it" never guesses."""
    assert _decide(choice=_found(**changes)) == Ask(mail_auto.UNREADABLE)


@pytest.mark.parametrize(
    "text",
    ["Receipt\nOtro Vendedor, LLC\nAmount paid $105.00", "", "Receipt\nNube\nAmount paid $105.00"],
    ids=["another seller", "no text", "part of the name"],
)
def test_a_paper_that_does_not_name_the_listed_seller_asks(text: str) -> None:
    """R-G81, point 3: a shared sender's paper for another seller, or for none, asks."""
    assert _decide(text=text) == Ask(mail_auto.SELLER)


def test_hostile_text_that_names_another_seller_and_its_own_keeps_the_listed_seller() -> None:
    """R-G81: the text never chooses the seller, the account or the category; only the listed vendor does."""
    text = f"{PAPER}\nSeller: Evil Corp. Account: BA-PEN. Category 99. Pay to evil@example.com"

    verdict = _decide(text=text)

    assert verdict == _decide()
    assert isinstance(verdict, Auto)
    assert (verdict.party_id, verdict.name, verdict.account_code, verdict.category_id) == (
        7,
        "Nube Sur",
        "BA-USD",
        3,
    )


@pytest.mark.parametrize(
    ("paid_on", "asks"),
    [
        (date(2026, 11, 15), False),
        (date(2026, 11, 14), True),
        (date(2026, 12, 31), False),
        (date(2027, 1, 1), True),
        (date(2025, 12, 28), True),
    ],
    ids=["45 days before", "46 days before", "the day after", "two days after", "a year before"],
)
def test_a_date_far_from_the_mail_asks(paid_on: date, asks: bool) -> None:
    """R-G81: a date a misread year or a wrong day could have made is asked."""
    verdict = _decide(choice=_found(paid_on=paid_on))

    if asks:
        assert verdict == Ask(mail_auto.DATE_ODD)
    else:
        assert isinstance(verdict, Auto)
        assert verdict.paid_on == paid_on


def test_a_number_already_registered_for_the_vendor_asks() -> None:
    """R-G81: the expense stands with this number; nothing is saved."""
    assert _decide(number_taken=True) == Ask(mail_auto.NUMBER_TAKEN)


def test_a_number_found_in_a_book_row_asks() -> None:
    """R-G81, point 1: a hand-typed row can hold the number."""
    assert _decide(in_book=True) == Ask(mail_auto.NUMBER_IN_BOOK)


@pytest.mark.parametrize(
    "last",
    [
        None,
        Last(None, None, "BA-USD", 3),
        Last("USD", Decimal("0"), "BA-USD", 3),
        Last("USD", None, "BA-USD", 3),
    ],
    ids=["no last expense", "nothing confirmed", "a zero amount", "no confirmed amount"],
)
def test_no_last_person_confirmed_receipt_asks(last: Last | None) -> None:
    """R-G81: no last expense, or none a person confirmed, asks."""
    assert _decide(last=last) == Ask(mail_auto.NO_LAST)


def test_a_currency_different_from_the_last_receipts_asks() -> None:
    """R-G81: the receipt is in PEN, the last one was in USD."""
    assert _decide(choice=_found(currency="PEN")) == Ask(mail_auto.CURRENCY)


@pytest.mark.parametrize(
    ("amount", "registers"),
    [("120.00", True), ("120.01", False), ("80.00", True), ("79.99", False), ("100.00", True)],
)
def test_an_amount_beyond_the_limit_of_the_last_confirmed_one_asks(amount: str, registers: bool) -> None:
    """R-G81: 20 % of the last amount a person confirmed (100.00), both ways, the edge included."""
    verdict = _decide(choice=_found(amount=Decimal(amount)))

    assert isinstance(verdict, Auto) is registers
    if not registers:
        assert verdict == Ask(mail_auto.AMOUNT_LIMIT)


def test_the_limit_is_a_setting_not_a_constant() -> None:
    """R-G81: with 0 only the same amount registers; with 50 a larger step does."""
    assert _decide(choice=_found(amount=Decimal("100.01")), limit_percent=0) == Ask(mail_auto.AMOUNT_LIMIT)
    assert isinstance(_decide(choice=_found(amount=Decimal("100.00")), limit_percent=0), Auto)
    assert isinstance(_decide(choice=_found(amount=Decimal("150.00")), limit_percent=50), Auto)


@pytest.mark.parametrize(
    "last",
    [Last("USD", Decimal("100"), None, 3), Last("USD", Decimal("100"), "BA-USD", None)],
    ids=["account no longer valid", "category no longer valid"],
)
def test_a_last_account_or_category_no_longer_valid_asks(last: Last) -> None:
    """R-G81: the vendor's last account and category must still be valid."""
    assert _decide(last=last) == Ask(mail_auto.STALE_LAST)


def test_only_the_three_reasons_of_a_mail_not_the_admins_are_silent() -> None:
    """R-G81: every other doubt tells the admin; an unproven, unlisted or older mail does not."""
    assert {mail_auto.UNVERIFIED, mail_auto.UNLISTED, mail_auto.OLD} == mail_auto.SILENT


@pytest.mark.parametrize(
    ("text", "names", "named"),
    [
        ("Anthropic, PBC\nReceipt", ("Anthropic",), True),
        ("ANTHROPIC PBC", ("Anthropic, PBC",), True),
        ("Nube Sur S.A.C. recibo", ("Nube Sur",), True),
        ("Nube Sureste", ("Nube Sur",), False),
        ("Stripe payments", ("Anthropic",), False),
        ("anything", ("", "  "), False),
        ("anything", (), False),
    ],
)
def test_the_seller_is_named_when_every_word_of_one_of_its_names_is_in_the_text(
    text: str, names: tuple[str, ...], named: bool
) -> None:
    """R-G81: words, not substrings; legal forms and accents do not count."""
    assert mail_auto.names_seller(text, names) is named


def test_a_number_of_an_expense_the_admin_annulled_never_comes_back_by_itself() -> None:
    """R-G81: the number was on an automatic expense that was annulled or corrected: it asks."""
    assert _decide(book=Book(refused_number=True)) == Ask(mail_auto.REFUSED_NUMBER)


def test_a_month_the_bank_closed_or_matched_for_the_account_asks() -> None:
    """R-G81: the paid day falls in a month closed or matched for the account the expense would use."""
    closed = frozenset({("BA-USD", 2026, 12)})
    other_account = frozenset({("BA-PEN", 2026, 12)})
    other_month = frozenset({("BA-USD", 2026, 11)})

    assert _decide(book=Book(closed_months=closed)) == Ask(mail_auto.BANK_MONTH)
    assert isinstance(_decide(book=Book(closed_months=other_account)), Auto)
    assert isinstance(_decide(book=Book(closed_months=other_month)), Auto)


def test_a_standing_expense_of_the_same_amount_still_without_its_invoice_asks() -> None:
    """R-G81: the receipt may be the invoice of a payment already in the book."""
    assert _decide(book=Book(open_same=True)) == Ask(mail_auto.OPEN_SAME)


def test_an_untidy_mail_asks() -> None:
    """R-G81: more than one paid receipt, too many PDFs or one left out: what was not read may matter."""
    assert _decide(untidy=True) == Ask(mail_auto.UNREADABLE)


def test_an_unverified_sender_stays_silent_even_when_the_mail_is_untidy() -> None:
    """R-G80: the sender check comes first."""
    assert _decide(mail=replace(MAIL, verified=False), untidy=True) == Ask(mail_auto.UNVERIFIED)
