"""A pasted WhatsApp number with a no-break space or dots is read like a typed one."""

import pytest

from invoicebot.kernel.people import assumed_peru_number, normalize_whatsapp


@pytest.mark.parametrize(
    "text",
    ["+51 987 654 321", "51.987.654.321", "+51 987.654.321", " +51 987 654 321\n"],
)
def test_a_pasted_number_is_accepted(text: str) -> None:
    assert normalize_whatsapp(text) == "51987654321"


def test_a_pasted_peruvian_mobile_without_the_code_is_assumed() -> None:
    assert assumed_peru_number("987.654.321") == "51987654321"
    assert assumed_peru_number("987 654 321") == "51987654321"
