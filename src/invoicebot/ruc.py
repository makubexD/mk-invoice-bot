"""The SUNAT check digit of a RUC (R-2.4); it imports nothing from the app."""

_WEIGHTS = (5, 4, 3, 2, 7, 6, 5, 4, 3, 2)
_LENGTH = 11


def is_valid_ruc(text: str) -> bool:
    """Return whether ``text`` is an 11-digit number with a valid SUNAT check digit (R-2.4)."""
    if len(text) != _LENGTH or not text.isascii() or not text.isdigit():
        return False
    total = sum(int(digit) * weight for digit, weight in zip(text[:10], _WEIGHTS, strict=True))
    check = 11 - (total % 11)
    if check == 10:
        check = 0
    elif check == 11:
        check = 1
    return check == int(text[10])
