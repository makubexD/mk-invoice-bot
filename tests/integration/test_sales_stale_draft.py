"""A draft's button or typed text on a quotation that is no longer a draft is answered (R-Q38, R-Q40)."""

from __future__ import annotations

from pathlib import Path

import pytest

from integration.catalog_chat import (  # noqa: F401  clean_catalog_chat is autouse once imported
    CHANNELS,
    clean_catalog_chat,
)
from integration.sales_pay_chat import (  # noqa: F401  clean_payments is autouse once imported
    add_quote,
    clean_payments,
    pay_chat,
    rows,
)
from invoicebot.store.db import Pool

pytestmark = pytest.mark.asyncio(loop_scope="session")


@pytest.mark.parametrize(
    "button",
    ["terms", "validity", "qty", "edit", "send", "readdr", "pdf", "keep", "card", "resume", "lang", "buy"],
)
async def test_a_draft_button_on_a_sent_quotation_shows_its_card(
    db_pool: Pool, tmp_path: Path, button: str
) -> None:
    """R-Q38: the press is answered with VE-051 and changes nothing."""
    quote = await add_quote(db_pool, "COT-2027-021")
    chat = pay_chat(db_pool, tmp_path, CHANNELS[0])
    await chat.send("/ventas")

    replies = await chat.press(f"ven_{button}_{quote}")

    assert [r.rule_id for r in replies] == ["VE-051"]
    assert await rows(db_pool, "SELECT state FROM sales_quotes WHERE id = %s", (quote,)) == [("sent",)]


@pytest.mark.parametrize("button", ["terms", "validity", "qty"])
async def test_typed_text_after_the_quotation_left_draft_shows_its_card(
    db_pool: Pool, tmp_path: Path, button: str
) -> None:
    """R-Q38: the open question is dropped and the card shown, not silence."""
    quote = await add_quote(db_pool, "COT-2027-022", state="draft")
    chat = pay_chat(db_pool, tmp_path, CHANNELS[0])
    await chat.send("/ventas")
    await chat.press(f"ven_{button}_{quote}")
    await rows(db_pool, "UPDATE sales_quotes SET state = 'sent' WHERE id = %s RETURNING id", (quote,))

    replies = await chat.send("30")

    assert [r.rule_id for r in replies] == ["VE-051"]
    assert await rows(db_pool, "SELECT count(*) FROM k_focus") == [(0,)]


async def test_a_payment_button_does_not_take_another_flows_focus(db_pool: Pool, tmp_path: Path) -> None:
    """R-Q40: the terms question of a draft is not asked again by an old payment button: home shows."""
    sent = await add_quote(db_pool, "COT-2027-023")
    draft = await add_quote(db_pool, "COT-2027-024", state="draft")
    chat = pay_chat(db_pool, tmp_path, CHANNELS[0])
    await chat.send("/ventas")
    await chat.press(f"ven_terms_{draft}")

    replies = await chat.press(f"ven_pdate_{sent}")
    assert "VE-030" not in [r.rule_id for r in replies]

    assert await rows(db_pool, "SELECT step FROM k_focus") == [("home",)]


async def test_a_draft_button_with_mail_on_its_way_answers_once(db_pool: Pool, tmp_path: Path) -> None:
    """R-Q33: while the mail is on its way only VE-015 answers, not the card as well."""
    quote = await add_quote(db_pool, "COT-2027-025", state="draft")
    await rows(
        db_pool,
        "UPDATE sales_versions SET send_started_at = now() WHERE quote_id = %s RETURNING id",
        (quote,),
    )
    chat = pay_chat(db_pool, tmp_path, CHANNELS[0])
    await chat.send("/ventas")

    replies = await chat.press(f"ven_terms_{quote}")

    assert [r.rule_id for r in replies] == ["VE-015"]
