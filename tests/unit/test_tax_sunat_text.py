"""R-TX16: a SUNAT payment is recognised by the texts a real statement holds (BCP: "SUNA" and 12 digits)."""

import pytest

from invoicebot.modules.tax.proposal import SUNAT_TEXT


@pytest.mark.parametrize(
    "text",
    [
        "SUNA004979690911 BPI 111-023 400334 21:0",
        "SUNA005031495107 BPI 111-023 425299 17:0",
        "SUNA005082261348 BPI 111-023 815327 13:05 BMO748 4701",
        "SUNAT",
        "SUNAT005082261348",
        "SUNAT-123",
        "SUNAT_PAGO",
        "PAGO SUNAT 1234",
    ],
)
def test_real_sunat_descriptions_are_recognised(text: str) -> None:
    """R-TX16: each statement text of a SUNAT payment matches."""
    assert SUNAT_TEXT.search(text) is not None


@pytest.mark.parametrize(
    "text",
    ["PAGO TIENDA", "SUNATOURS SAC", "ASUNA123456789012", "SUNA 12", "SUNA12345", "COMPRA SUNA005082261348"],
)
def test_other_descriptions_are_not(text: str) -> None:
    """R-TX16: letters inside another word, or SUNA away from the start, are not a SUNAT payment."""
    assert SUNAT_TEXT.search(text) is None
