"""E-D610: every kind of setting the admin lists has a way to show its value, the read-only one included."""

from typing import get_args

from invoicebot.kernel.live_settings import ImageKind, SettingKind, StatusKind
from invoicebot.modules.admin.settings_screens import _SHOWN  # the one table of how a kind is shown
from invoicebot.modules.exports.issue_setup import ISSUER, SECRET_NAMES, put_names


def test_every_kind_is_shown_by_the_table_or_has_a_card_of_its_own() -> None:
    """E-D610: a new kind with no entry in the table fails here, not on an admin's screen."""
    kinds = set(get_args(SettingKind.__value__))

    assert kinds - {ImageKind} == set(_SHOWN)
    assert StatusKind in _SHOWN


def test_only_the_names_in_the_store_are_put() -> None:
    """E-D610: a secret is "puesto" when the store holds its name; the issuer only with a real one."""
    assert put_names(["sunat_sol_user", "other"], real_issuer=False) == {"sunat_sol_user"}
    assert put_names(SECRET_NAMES, real_issuer=True) == {*SECRET_NAMES, ISSUER}
    assert put_names([], real_issuer=False) == frozenset()
