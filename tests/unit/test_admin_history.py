"""R-A40: the history masks secrets and keeps its lines short."""

import pytest

from invoicebot.modules.admin import history


@pytest.mark.parametrize(
    ("subject", "detail", "expected"),
    [
        (
            "setup/modules.bank.password",
            {"before": "abc", "after": "xyz"},
            {"before": history.MASK, "after": history.MASK},
        ),
        ("setup/modules.bank.password", {"before": None, "after": ""}, {"before": None, "after": ""}),
        (
            "setup/mail",
            {"after": {"api_key": "k1", "host": "mail.example.com"}},
            {"after": {"api_key": history.MASK, "host": "mail.example.com"}},
        ),
        (
            "setting/x",
            {"token": "t", "before": 1, "after": 2},
            {"token": history.MASK, "before": 1, "after": 2},
        ),
        ("setting/x", {"after": [{"Contraseña": "a"}]}, {"after": [{"Contraseña": history.MASK}]}),
        ("switch/bank", {"before": None, "after": True}, {"before": None, "after": True}),
    ],
    ids=["subject", "empty-stays-empty", "nested-key", "top-key", "list-spanish", "plain"],
)
def test_secrets_are_masked(subject: str, detail: dict[str, object], expected: dict[str, object]) -> None:
    """R-A40: a value whose key or setting names a secret is never kept."""
    assert history.masked(subject, detail) == expected


@pytest.mark.parametrize(
    ("detail", "expected"),
    [
        ({"before": None, "after": True}, "— → sí"),
        ({"before": "a" * 100, "after": ["x", "y"]}, "a" * 39 + "… → x, y"),
        ({"area": "expenses"}, "— → expenses"),
        ({"channel": "telegram"}, ""),
    ],
    ids=["bool", "long", "area", "none"],
)
def test_a_change_shows_its_old_and_new_value(detail: dict[str, object], expected: str) -> None:
    """R-A40: old and new value on one line, cut to fit; a row with neither shows nothing."""
    assert history._change(detail) == expected


@pytest.mark.parametrize(("button", "page"), [("ad_s_hist_3", 3), ("ad_s_hist_x", 0), ("ad_s_hist_", 0)])
def test_the_page_of_a_button(button: str, page: int) -> None:
    """R-A40: a stale or odd button shows the first page."""
    assert history.page_of(button) == page
