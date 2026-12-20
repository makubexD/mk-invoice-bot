""" "Volver" in Purchases: the trail helpers and the back screen (R-K46)."""

from __future__ import annotations

from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from integration.catalog_chat import (  # noqa: F401  clean_catalog_chat is autouse once imported
    CHANNELS,
    OWNER,
    CatalogChat,
    Channel,
    clean_catalog_chat,
)
from integration.purchases_chat import (  # noqa: F401  clean_purchases is autouse once imported
    Paying,
    clean_paying,
    clean_purchases,
    purchases_chat,
)
from integration.test_catalog_api import NOW
from integration.test_purchases_pay_ask import _accounts
from integration.test_purchases_payments import ordered, pay
from integration.test_purchases_prices import _rows
from integration.test_purchases_supplier import _press, _seed, _titles
from invoicebot.kernel import store as kernel_store
from invoicebot.modules.purchases import records
from invoicebot.modules.purchases.audit import By
from invoicebot.modules.purchases.screens import REASK, back_row, choice, chosen
from invoicebot.store.db import Pool

pytestmark = pytest.mark.asyncio(loop_scope="session")

_AMOUNT_TEXT = {"pay": "CP-049", "refund": "CP-068"}
_ACCOUNT_TEXT = {"pay": "CP-050", "refund": "CP-069"}
_PROOF = ("constancia.jpg", "image/jpeg", b"proof")
_COUNTS = "SELECT (SELECT count(*) FROM purchases_payments), (SELECT count(*) FROM expenses_expenses)"


async def _set_focus(pool: Pool, step: str, state: dict[str, Any], *, module: str = "purchases") -> None:
    """Open the person's focus directly, with no flow before it."""
    async with pool.connection() as conn:
        await kernel_store.set_focus(conn, OWNER, module, step, state, datetime.now(UTC))


async def _focus(pool: Pool) -> tuple[str, str, dict[str, Any]] | None:
    async with pool.connection() as conn:
        focus = await kernel_store.get_focus(conn, OWNER)
    return None if focus is None else (focus.module, focus.step, focus.state)


async def _request(pool: Pool) -> int:
    """A draft request the owner may see; no flow before it."""
    (supplier,), (product,) = await _seed(pool, ["Bebidas Alfa"], ["Gaseosa A"])
    line = records.Line(product, product, Decimal(10), "caja")
    async with pool.connection() as conn:
        request = await records.create_request(
            conn, By(OWNER, NOW), records.NewRequest(supplier, "PEN", (line,)), "COT-2027-001"
        )
    return request.id


async def test_a_choice_round_trips_its_value_and_refuses_a_foreign_token() -> None:
    """R-K46: a choice button carries its value and token; another question's token picks nothing."""
    row = choice("acct", "B01", 777, "Banco")

    assert row.id == "com_acct_B01_777"
    assert chosen("B01_777", 777) == "B01"
    assert chosen("B01_777", 778) is None


async def test_back_row_is_cp_112_and_ends_in_the_focus_ask() -> None:
    """R-K46: "Volver" is the CP-112 row tied to the focus's trail length and ask."""
    focus = SimpleNamespace(step="payamount", state={"ask": 4242, "trail": [["otro", {"ask": 1}]]})
    ctx: Any = SimpleNamespace(focus=focus, texts={"CP-112": "Volver"})

    row = back_row(ctx)

    assert row.title == "Volver"
    assert row.id == "com_back_1.payamount_4242"


@pytest.mark.parametrize("channel", CHANNELS)
async def test_back_with_no_focus_opens_the_home(db_pool: Pool, tmp_path: Path, channel: Channel) -> None:
    """R-K46: "Volver" with no focus opens CP-001."""
    chat = purchases_chat(db_pool, tmp_path, channel)
    await chat.ready()

    replies = await chat.press("com_back_0.payamount_1")

    assert [r.rule_id for r in replies] == ["CP-001"]


@pytest.mark.parametrize("channel", CHANNELS)
async def test_back_with_another_modules_focus_opens_the_home(
    db_pool: Pool, tmp_path: Path, channel: Channel
) -> None:
    """R-K46: "Volver" ignores another module's focus and opens CP-001."""
    chat = purchases_chat(db_pool, tmp_path, channel)
    await chat.ready()
    await _set_focus(db_pool, "buscar", {"ask": 1}, module="catalog")

    replies = await chat.press("com_back_0.buscar_1")

    assert [r.rule_id for r in replies] == ["CP-001"]


@pytest.mark.parametrize("channel", CHANNELS)
async def test_back_with_the_same_modules_focus_and_another_token_asks_it_again(
    db_pool: Pool, tmp_path: Path, channel: Channel
) -> None:
    """R-K46, R-C22: a stale "Volver" on this module's open question re-asks it."""
    seen: list[tuple[str, dict[str, Any]]] = []

    async def reask(ctx: Any, _seams: Any, _msg: Any, state: dict[str, Any]) -> None:
        seen.append((ctx.focus.step, state))
        await ctx.reply("CP-112")

    chat = purchases_chat(db_pool, tmp_path, channel)
    await chat.ready()
    await _set_focus(db_pool, "reasktest", {"ask": 123})
    REASK["reasktest"] = reask
    try:
        replies = await chat.press("com_back_0.reasktest_999")
    finally:
        REASK.pop("reasktest", None)

    assert [r.rule_id for r in replies] == ["CP-112"]
    assert seen == [("reasktest", {"ask": 123})]


@pytest.mark.parametrize("channel", CHANNELS)
async def test_back_with_an_empty_trail_and_a_request_closes_the_focus_and_opens_the_card(
    db_pool: Pool, tmp_path: Path, channel: Channel
) -> None:
    """R-K46: "Volver" on the first question closes the flow, shows the card and takes no typed number."""
    chat = purchases_chat(db_pool, tmp_path, channel)
    await chat.ready()
    request = await _request(db_pool)
    await _set_focus(db_pool, "payamount", {"request": request, "kind": "pay", "ask": 5})

    replies = await chat.press("com_back_0.payamount_5")
    typed = await chat.send("10")

    assert [r.rule_id for r in replies] == ["CP-168"]
    assert await _focus(db_pool) is None
    assert not any(r.rule_id and r.rule_id.startswith("CP-") for r in typed)
    assert await _focus(db_pool) is None


async def _with_money(chat: CatalogChat, pool: Pool, kind: str) -> int:
    """An ordered request ready for "Pagar" or for a refund, which needs something paid first."""
    request = await ordered(chat, pool)
    if kind == "refund":
        await pay(chat, request, "10")
    return request


@pytest.mark.usefixtures("clean_paying")
@pytest.mark.parametrize("kind", ["pay", "refund"])
async def test_volver_on_the_amount_opens_the_card_and_closes_the_flow(
    db_pool: Pool, tmp_path: Path, kind: str
) -> None:
    """R-K46: "Volver" on the first amount question opens the card and closes the flow."""
    chat = Paying(db_pool, tmp_path).chat()
    request = await _with_money(chat, db_pool, kind)
    asked = await chat.press(f"com_{kind}_{request}")

    card = await chat.press(_press(asked, "Volver"))
    typed = await chat.send("10")

    assert [r.rule_id for r in asked] == [_AMOUNT_TEXT[kind]]
    assert [r.rule_id for r in card] == ["CP-093"]
    assert await _focus(db_pool) is None
    assert not any(r.rule_id and r.rule_id.startswith("CP-") for r in typed)
    assert await _focus(db_pool) is None


@pytest.mark.usefixtures("clean_paying")
@pytest.mark.parametrize("kind", ["pay", "refund"])
async def test_volver_on_the_account_asks_the_amount_and_a_typed_amount_asks_the_account(
    db_pool: Pool, tmp_path: Path, kind: str
) -> None:
    """R-K46: "Volver" on the account asks the amount again; the next amount asks the account again."""
    chat = Paying(db_pool, tmp_path).chat()
    request = await _with_money(chat, db_pool, kind)
    await chat.press(f"com_{kind}_{request}")
    accounts = await chat.send("4" if kind == "refund" else "10")

    again = await chat.press(_press(accounts, "Volver"))
    next_accounts = await chat.send("3" if kind == "refund" else "5")

    assert [r.rule_id for r in accounts] == [_ACCOUNT_TEXT[kind]]
    assert [r.rule_id for r in again] == [_AMOUNT_TEXT[kind]]
    assert [r.rule_id for r in next_accounts] == [_ACCOUNT_TEXT[kind]]


@pytest.mark.usefixtures("clean_paying")
@pytest.mark.parametrize("kind", ["pay", "refund"])
async def test_volver_on_the_converted_amount_asks_the_account_and_then_the_amount(
    db_pool: Pool, tmp_path: Path, kind: str
) -> None:
    """R-K46: "Volver" on CP-081 asks the account; "Volver" there asks the amount."""
    chat = Paying(db_pool, tmp_path).chat()
    request = await _with_money(chat, db_pool, kind)
    await chat.press(f"com_{kind}_{request}")
    accounts = await chat.send("4" if kind == "refund" else "10")
    others = await chat.press(_press(accounts, "Otra cuenta"))

    converted = await chat.press(_press(others, "Banco B"))
    account_again = await chat.press(_press(converted, "Volver"))
    amount_again = await chat.press(_press(account_again, "Volver"))

    assert [r.rule_id for r in converted] == ["CP-081"]
    assert [r.rule_id for r in account_again] == [_ACCOUNT_TEXT[kind]]
    assert [r.rule_id for r in amount_again] == [_AMOUNT_TEXT[kind]]


@pytest.mark.usefixtures("clean_paying")
@pytest.mark.parametrize("kind", ["pay", "refund"])
@pytest.mark.parametrize("converted", [False, True], ids=["same_currency", "converted"])
async def test_volver_on_the_proof_asks_the_question_before(
    db_pool: Pool, tmp_path: Path, kind: str, *, converted: bool
) -> None:
    """R-K46: "Volver" on the proof asks CP-081 if it was asked, else the account."""
    chat = Paying(db_pool, tmp_path).chat()
    request = await _with_money(chat, db_pool, kind)
    await chat.press(f"com_{kind}_{request}")
    accounts = await chat.send("4" if kind == "refund" else "10")
    if converted:
        others = await chat.press(_press(accounts, "Otra cuenta"))
        await chat.press(_press(others, "Banco B"))
        proof = await chat.send("2.70")
    else:
        proof = await chat.press(_press(accounts, "Banco A"))

    back = await chat.press(_press(proof, "Volver"))

    assert [r.rule_id for r in proof] == ["CP-051"]
    assert [r.rule_id for r in back] == ["CP-081" if converted else _ACCOUNT_TEXT[kind]]


@pytest.mark.usefixtures("clean_paying")
@pytest.mark.parametrize("kind", ["pay", "refund"])
async def test_pressing_the_same_volver_twice_goes_back_once(
    db_pool: Pool, tmp_path: Path, kind: str
) -> None:
    """R-K46, R-C22: a second press of the same "Volver" keeps the reopened amount question."""
    chat = Paying(db_pool, tmp_path).chat()
    request = await _with_money(chat, db_pool, kind)
    await chat.press(f"com_{kind}_{request}")
    accounts = await chat.send("4" if kind == "refund" else "10")
    back = _press(accounts, "Volver")

    once = await chat.press(back)
    twice = await chat.press(back)

    assert [r.rule_id for r in once] == [_AMOUNT_TEXT[kind]]
    assert [r.rule_id for r in twice] == [_AMOUNT_TEXT[kind]]
    focus = await _focus(db_pool)
    assert focus is not None
    assert focus[1] == "payamount"


@pytest.mark.usefixtures("clean_paying")
@pytest.mark.parametrize("kind", ["pay", "refund"])
async def test_volver_on_an_old_message_after_the_money_was_saved_opens_the_home(
    db_pool: Pool, tmp_path: Path, kind: str
) -> None:
    """R-K46: "Volver" on an old question after saving opens CP-001 and writes nothing."""
    chat = Paying(db_pool, tmp_path).chat()
    request = await _with_money(chat, db_pool, kind)
    await chat.press(f"com_{kind}_{request}")
    accounts = await chat.send("4" if kind == "refund" else "10")
    proof = await chat.press(_press(accounts, "Banco A"))
    back = _press(proof, "Volver")
    before = await _rows(db_pool, _COUNTS)

    await chat.send_file(_PROOF[0], _PROOF[1], _PROOF[2])
    saved = await _rows(db_pool, _COUNTS)
    home = await chat.press(back)
    after = await _rows(db_pool, _COUNTS)

    assert saved != before
    assert [r.rule_id for r in home] == ["CP-001"]
    assert after == saved


@pytest.mark.usefixtures("clean_paying")
@pytest.mark.parametrize("kind", ["pay", "refund"])
async def test_a_full_first_page_of_accounts_sends_ten_rows_and_page_two_keeps_its_own_volver(
    db_pool: Pool, tmp_path: Path, kind: str
) -> None:
    """R-K46, R-K45: CP-050 page 1 sends ten rows including "Volver"; page 2 goes back to page 1."""
    chat = Paying(db_pool, tmp_path).chat()
    chat.erp_modules = {**chat.erp_modules, "bank": _accounts(14)}
    request = await ordered(chat, db_pool)
    if kind == "refund":
        await pay(chat, request, "10", account="Banco 01")
    await chat.press(f"com_{kind}_{request}")
    accounts = await chat.send("4" if kind == "refund" else "10")

    first = await chat.press(_press(accounts, "Otra cuenta"))
    second = await chat.press(_press(first, "Más"))
    again = await chat.press(second[-1].buttons[-1].id)

    assert first[-1].rule_id == _ACCOUNT_TEXT[kind]
    assert len(first[-1].buttons) == 10
    assert _titles(first) == [f"Banco {n:02d}" for n in range(1, 9)] + ["Más", "Volver"]
    assert first[-1].buttons[-1].id.startswith("com_back_1.payaccount_")
    assert second[-1].rule_id == _ACCOUNT_TEXT[kind]
    assert len(second[-1].buttons) <= 10
    assert (second[-1].buttons[-1].title, second[-1].buttons[-1].id) == (
        "Volver",
        f"com_payother_{request}_0",
    )
    assert [b.id for b in again[-1].buttons] == [b.id for b in first[-1].buttons]


async def test_another_refund_saved_meanwhile_starts_a_fresh_flow_at_the_amount(
    db_pool: Pool, tmp_path: Path
) -> None:
    """R-K46, R-Q70: a refund that no longer fits restarts at the amount with no trail."""
    chat = Paying(db_pool, tmp_path).chat()
    request = await _with_money(chat, db_pool, "refund")
    await chat.press(f"com_refund_{request}")
    accounts = await chat.send("8")
    await chat.press(_press(accounts, "Banco A"))
    async with db_pool.connection() as conn:
        await conn.execute(
            "INSERT INTO purchases_payments (request_id, direction, amount, currency, paid_on,"
            " account_code, account_amount, created_by)"
            " SELECT request_id, 'in', 5, currency, paid_on, account_code, 5, created_by"
            " FROM purchases_payments"
        )

    again = await chat.send_file(_PROOF[0], _PROOF[1], _PROOF[2])
    focus = await _focus(db_pool)
    card = await chat.press(_press(again, "Volver"))

    assert [r.rule_id for r in again] == ["CP-068"]
    assert focus is not None
    assert focus[1] == "payamount"
    assert focus[2].get("trail") == []
    assert [r.rule_id for r in card] == ["CP-093"]
