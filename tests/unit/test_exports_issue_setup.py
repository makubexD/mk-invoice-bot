"""R-E40, E-D610: the series settings and the "falta" rows."""

import pytest

from invoicebot.modules.exports.issue_setup import ISSUER, SECRET_NAMES, missing, rows
from invoicebot.modules.exports.settings import ExportsSettings

_ALL = frozenset(SECRET_NAMES)


def _series(**fields: str) -> ExportsSettings:
    return ExportsSettings.model_validate({f"issuing_series_{kind}": value for kind, value in fields.items()})


def test_no_series_is_falta() -> None:
    """E-D610: every series is empty until the owner types it."""
    settings = ExportsSettings()

    assert missing(settings, _ALL, True) == {
        "guide": ("issuing_series_guide",),
        "invoice": ("issuing_series_invoice",),
        "credit_note": ("issuing_series_credit_note",),
    }


def test_valid_series_are_accepted_and_nothing_is_falta() -> None:
    """R-E40: F and 3 characters, T and 3 digits; typed lower case is kept upper case."""
    settings = _series(guide="T001", invoice="f0a1", credit_note="FC01")

    assert settings.issuing_series_invoice == "F0A1"
    assert missing(settings, _ALL, True) == {"guide": (), "invoice": (), "credit_note": ()}


@pytest.mark.parametrize(
    ("kind", "value"),
    [
        ("invoice", "E001"),
        ("guide", "EG07"),
        ("guide", "T00A"),
        ("guide", "F001"),
        ("invoice", "T001"),
        ("credit_note", "F01"),
        ("invoice", "F0001"),
    ],
)
def test_a_malformed_series_is_refused(kind: str, value: str) -> None:
    """R-E40: E001 and EG07 and other malformed series are refused."""
    with pytest.raises(ValueError, match="series"):
        _series(**{kind: value})


def test_a_series_shared_by_two_kinds_is_refused() -> None:
    """E-D610: one series is not shared by two kinds."""
    with pytest.raises(ValueError, match="already the series"):
        _series(invoice="F001", credit_note="F001")


def test_a_secret_absent_from_the_store_is_falta_without_a_value() -> None:
    """E-D610: a missing secret name is listed for every kind; nothing but names appears."""
    settings = _series(guide="T001", invoice="F001", credit_note="FC01")

    found = missing(settings, _ALL - {"sunat_sol_password"}, True)

    assert all(names == ("sunat_sol_password",) for names in found.values())


def test_no_real_issuer_is_falta_and_rows_say_puesto_or_falta() -> None:
    """E-D610: the real issuer is an item; each row is a name and whether it is put."""
    settings = _series(invoice="F001")

    items = {item.name: item.put for item in rows(settings, {"sunat_certificate"}, False)}

    assert items[ISSUER] is False
    assert items["issuing_series_invoice"] is True
    assert items["issuing_series_guide"] is False
    assert items["sunat_certificate"] is True
    assert items["sunat_sol_user"] is False
