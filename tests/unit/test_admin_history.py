"""R-A40: the history masks secrets and keeps its lines short."""

from datetime import UTC, datetime
from types import SimpleNamespace
from typing import cast

import pytest

from invoicebot.kernel import invites
from invoicebot.kernel.registry import ModuleContext
from invoicebot.modules.admin import history
from invoicebot.modules.admin.texts_es import ADMIN_CATALOG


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
        ("Keyla", {"areas": ["expenses"]}, {"areas": ["expenses"]}),
        ("setup/modules.bank.api_key", {"after": "k"}, {"after": history.MASK}),
        ("switch/bank", {"before": None, "after": True}, {"before": None, "after": True}),
    ],
    ids=[
        "subject",
        "empty-stays-empty",
        "nested-key",
        "top-key",
        "list-spanish",
        "a-name",
        "api-key",
        "plain",
    ],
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
        ({"added": [3, 7]}, "— → 3, 7"),
        ({"removed": [3, 7]}, "3, 7 → —"),
        ({"channel": "telegram"}, ""),
    ],
    ids=["bool", "long", "area", "added", "removed", "none"],
)
def test_a_change_shows_its_old_and_new_value(detail: dict[str, object], expected: str) -> None:
    """R-A40: old and new value on one line, cut to fit; a row with neither shows nothing."""
    assert history._change(detail) == expected


@pytest.mark.parametrize(("button", "page"), [("ad_s_hist_3", 3), ("ad_s_hist_x", 0), ("ad_s_hist_", 0)])
def test_the_page_of_a_button(button: str, page: int) -> None:
    """R-A40: a stale or odd button shows the first page."""
    assert history.page_of(button) == page


def test_pages_hold_whole_lines_within_the_budget() -> None:
    """R-A40: a message with buttons is cut at 1024 characters, so a page never passes its budget."""
    lines = ["a" * 300] * 7
    pages = history._pages(lines)
    assert [len(page) for page in pages] == [2, 2, 2, 1]
    assert all(sum(len(x) + 1 for x in page) <= history.PAGE_CHARS for page in pages)
    assert history._pages([]) == [[]]


@pytest.mark.parametrize(
    ("action", "label"),
    [(invites.INVITE_USED, "usó una invitación"), (invites.WHATSAPP_LINKED, "vinculó su WhatsApp")],
)
def test_the_kernel_changes_show_a_text_not_their_action(action: str, label: str) -> None:
    """R-A40: the rows the kernel writes for the admin module read as a text, never as the action's id."""
    ctx = cast(ModuleContext, SimpleNamespace(texts=ADMIN_CATALOG.entries, timezone="America/Lima"))
    row = (datetime(2026, 12, 9, 15, 0, tzinfo=UTC), "p-1", action, "p-1", {"areas": ["ventas"]})

    shown = history.line(ctx, row, {"p-1": "Ana Pérez"})

    assert shown.startswith(f"09/12 10:00 · Ana Pérez · {label}\n")
    assert action not in shown
