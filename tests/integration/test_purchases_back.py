""" "Volver" in Purchases: the trail helpers and the back screen (R-K46)."""

from __future__ import annotations

from datetime import UTC, date, datetime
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
    mail_tick,
    purchases_chat,
)
from integration.test_catalog_api import NOW
from integration.test_purchases_credit_notes import _NOTES, _overpaid
from integration.test_purchases_credit_notes import _world as _credit_world
from integration.test_purchases_invoice import _PDF, _invoiced_short, _mailed, _world
from integration.test_purchases_new import _more_categories, _past
from integration.test_purchases_order import _priced
from integration.test_purchases_pay_ask import _accounts
from integration.test_purchases_payments import ordered, pay
from integration.test_purchases_place import _branch, _one_supplier, _to_place
from integration.test_purchases_prices import _answer, _draft, _rows
from integration.test_purchases_send import asking
from integration.test_purchases_supplier import _ask, _press, _price, _seed, _titles
from integration.test_purchases_thread_mail import asked_and_priced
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


async def test_volver_on_the_igv_question_opens_the_card_and_closes_the_flow(
    db_pool: Pool, tmp_path: Path
) -> None:
    """R-K46: "Volver" on CP-015 opens the request card and drops the flow."""
    (alfa,), goods = await _seed(db_pool, ["Bebidas Alfa"], ["Gaseosa A"])
    chat = purchases_chat(db_pool, tmp_path, "telegram")
    request = await _draft(db_pool, await chat.ready(), alfa, goods)
    asked = await chat.press(f"com_price_{request}")

    card = await chat.press(_press(asked, "Volver"))
    typed = await chat.send("10")

    assert [r.rule_id for r in asked] == ["CP-015"]
    assert [r.rule_id for r in card] == ["CP-168"]
    assert await _focus(db_pool) is None
    assert not any(r.rule_id and r.rule_id.startswith("CP-") for r in typed)
    assert await _focus(db_pool) is None


async def test_volver_on_the_first_line_asks_igv(db_pool: Pool, tmp_path: Path) -> None:
    """R-K46: "Volver" on CP-016 for line 1 asks CP-015 again."""
    (alfa,), goods = await _seed(db_pool, ["Bebidas Alfa"], ["Gaseosa A"])
    chat = purchases_chat(db_pool, tmp_path, "telegram")
    request = await _draft(db_pool, await chat.ready(), alfa, goods)
    asked = await chat.press(f"com_price_{request}")
    first = await chat.press(_press(asked, "Sin IGV"))

    back = await chat.press(_press(first, "Volver"))

    assert [r.rule_id for r in first] == ["CP-016"]
    assert [r.rule_id for r in back] == ["CP-015"]


async def test_volver_on_the_second_line_asks_the_first_and_drops_its_price(
    db_pool: Pool, tmp_path: Path
) -> None:
    """R-K46: "Volver" on CP-016 line 2 asks line 1, dropping line 1's typed price."""
    (alfa,), goods = await _seed(db_pool, ["Bebidas Alfa"], ["Gaseosa A", "Gaseosa B"])
    chat = purchases_chat(db_pool, tmp_path, "telegram")
    request = await _draft(db_pool, await chat.ready(), alfa, goods)
    asked = await chat.press(f"com_price_{request}")
    first = await chat.press(_press(asked, "Sin IGV"))
    second = await chat.send("2")
    saved = await _focus(db_pool)

    back = await chat.press(_press(second, "Volver"))

    assert [r.rule_id for r in first] == ["CP-016"]
    assert "Gaseosa A" in first[-1].text
    assert [r.rule_id for r in second] == ["CP-016"]
    assert "Gaseosa B" in second[-1].text
    assert saved is not None
    assert saved[2]["prices"] == ["2"]
    assert [r.rule_id for r in back] == ["CP-016"]
    assert "Gaseosa A" in back[-1].text
    focus = await _focus(db_pool)
    assert focus is not None
    assert focus[1] == "price_line"
    assert focus[2]["field"] == 0
    assert focus[2]["prices"] == []


async def test_volver_on_validity_asks_the_last_line_keeping_the_earlier_price(
    db_pool: Pool, tmp_path: Path
) -> None:
    """R-K46: "Volver" on CP-024 asks line 2, dropping its price and keeping line 1's."""
    (alfa,), goods = await _seed(db_pool, ["Bebidas Alfa"], ["Gaseosa A", "Gaseosa B"])
    chat = purchases_chat(db_pool, tmp_path, "telegram")
    request = await _draft(db_pool, await chat.ready(), alfa, goods)
    validity = await _answer(chat, request, "Sin IGV", "2", "1.50")

    back = await chat.press(_press(validity, "Volver"))

    assert [r.rule_id for r in validity] == ["CP-024"]
    assert [r.rule_id for r in back] == ["CP-016"]
    assert "Gaseosa B" in back[-1].text
    focus = await _focus(db_pool)
    assert focus is not None
    assert focus[1] == "price_line"
    assert focus[2]["field"] == 1
    assert focus[2]["prices"] == ["2"]


async def test_volver_on_the_other_product_question_asks_the_line(db_pool: Pool, tmp_path: Path) -> None:
    """R-K46: "Volver" on CP-022 asks CP-016 for the same line, keeping the earlier price."""
    (alfa,), goods = await _seed(db_pool, ["Bebidas Alfa"], ["Gaseosa A", "Gaseosa B"])
    chat = purchases_chat(db_pool, tmp_path, "telegram")
    request = await _draft(db_pool, await chat.ready(), alfa, goods)
    asked = await chat.press(f"com_price_{request}")
    await chat.press(_press(asked, "Sin IGV"))
    await chat.send("2")
    other = await chat.send("otro")

    back = await chat.press(_press(other, "Volver"))

    assert [r.rule_id for r in other] == ["CP-022"]
    assert [r.rule_id for r in back] == ["CP-016"]
    assert "Gaseosa B" in back[-1].text
    focus = await _focus(db_pool)
    assert focus is not None
    assert focus[1] == "price_line"
    assert focus[2]["field"] == 1
    assert focus[2]["prices"] == ["2"]


async def test_volver_on_the_date_asks_validity(db_pool: Pool, tmp_path: Path) -> None:
    """R-K46: "Volver" on CP-025 asks CP-024 again."""
    (alfa,), goods = await _seed(db_pool, ["Bebidas Alfa"], ["Gaseosa A"])
    chat = purchases_chat(db_pool, tmp_path, "telegram")
    request = await _draft(db_pool, await chat.ready(), alfa, goods)
    validity = await _answer(chat, request, "Sin IGV", "2")
    date_question = await chat.press(_press(validity, "Escribir fecha"))

    back = await chat.press(_press(date_question, "Volver"))

    assert [r.rule_id for r in date_question] == ["CP-025"]
    assert [r.rule_id for r in back] == ["CP-024"]
    focus = await _focus(db_pool)
    assert focus is not None
    assert focus[1] == "price_valid"


async def test_a_full_candidate_page_fits_the_ten_row_limit(db_pool: Pool, tmp_path: Path) -> None:
    """R-K46: CP-022's full candidate list keeps the new "Volver" row within ROWS."""
    names = [f"Nectar {n:02d}" for n in range(1, 13)]
    (alfa,), goods = await _seed(db_pool, ["Bebidas Alfa"], ["Gaseosa A", *names])
    chat = purchases_chat(db_pool, tmp_path, "telegram")
    request = await _draft(db_pool, await chat.ready(), alfa, [goods[0]])
    asked = await chat.press(f"com_price_{request}")
    await chat.press(_press(asked, "Sin IGV"))
    await chat.send("otro")

    near = await chat.send("Nectar")

    assert near[-1].rule_id == "CP-022"
    assert len(near[-1].buttons) == 9
    assert near[-1].buttons[-1].title == "Volver"


async def test_a_stale_volver_press_asks_the_open_price_question(db_pool: Pool, tmp_path: Path) -> None:
    """R-K46, R-C22: "Volver" with another token asks the open CP-016 again."""
    (alfa,), goods = await _seed(db_pool, ["Bebidas Alfa"], ["Gaseosa A"])
    chat = purchases_chat(db_pool, tmp_path, "telegram")
    request = await _draft(db_pool, await chat.ready(), alfa, goods)
    asked = await chat.press(f"com_price_{request}")
    first = await chat.press(_press(asked, "Sin IGV"))
    back = _press(first, "Volver")
    prefix, _, _token = back.rpartition("_")
    focus = await _focus(db_pool)
    assert focus is not None
    wrong = 1 if focus[2]["ask"] == 999_999_999 else 999_999_999

    replies = await chat.press(f"{prefix}_{wrong}")

    assert [r.rule_id for r in replies] == ["CP-016"]
    assert "Gaseosa A" in replies[-1].text


@pytest.mark.parametrize("channel", CHANNELS)
async def test_volver_on_the_product_list_opens_the_menu(
    db_pool: Pool, tmp_path: Path, channel: Channel
) -> None:
    """R-K46: the CP-094 product candidates carry "Volver" that opens CP-001."""
    await _seed(db_pool, [], ["Gaseosa Cola", "Gaseosa Lima"])
    chat = purchases_chat(db_pool, tmp_path, channel)
    await chat.send("/compras")
    await chat.press("com_byproduct")

    found = await chat.send("Gaseosa")
    home = await chat.press(_press(found, "Volver"))

    assert found[-1].rule_id == "CP-094"
    assert "Volver" in _titles(found)
    assert [r.rule_id for r in home] == ["CP-001"]


@pytest.mark.parametrize("channel", CHANNELS)
async def test_volver_on_the_supplier_list_asks_the_categories(
    db_pool: Pool, tmp_path: Path, channel: Channel
) -> None:
    """R-K46: "Volver" on CP-097 shows CP-096 again."""
    (alfa,), (soda,) = await _seed(db_pool, ["Bebidas Alfa"], ["Gaseosa A"])
    await _price(db_pool, soda, alfa, date(2027, 1, 14))
    chat = purchases_chat(db_pool, tmp_path, channel)
    await chat.send("/compras")
    categories = await chat.press("com_bycategory")

    suppliers = await chat.press(_press(categories, "Bebidas"))
    back = await chat.press(_press(suppliers, "Volver"))

    assert suppliers[-1].rule_id == "CP-097"
    assert [r.rule_id for r in back] == ["CP-096"]
    focus = await _focus(db_pool)
    assert focus is not None
    assert focus[2]["field"] == "category"


@pytest.mark.parametrize("channel", CHANNELS)
async def test_volver_on_the_lines_asks_the_product_again(
    db_pool: Pool, tmp_path: Path, channel: Channel
) -> None:
    """R-K46: "Volver" on CP-095 asks CP-094 again."""
    await _seed(db_pool, [], ["Gaseosa A"])
    chat = purchases_chat(db_pool, tmp_path, channel)
    await chat.send("/compras")
    await chat.press("com_byproduct")

    lines = await chat.send("Gaseosa A")
    back = await chat.press(_press(lines, "Volver"))

    assert lines[-1].rule_id == "CP-095"
    assert [r.rule_id for r in back] == ["CP-094"]
    focus = await _focus(db_pool)
    assert focus is not None
    assert focus[1] == "newproduct"


async def test_volver_on_the_second_unclear_line_asks_the_first(db_pool: Pool, tmp_path: Path) -> None:
    """R-K46: each unclear line is its own WHICH question; "Volver" re-asks the one before."""
    await _seed(db_pool, [], ["Gaseosa Cola", "Gaseosa Lima", "Soda A", "Soda B"])
    chat = purchases_chat(db_pool, tmp_path, "telegram")
    await chat.send("/compras")
    await chat.press("com_byproduct")
    found = await chat.send("Gaseosa")
    lines = await chat.press(_press(found, "Gaseosa Cola"))
    assert lines[-1].rule_id == "CP-095"

    first_which = await chat.send("4 Soda\n5 Gaseosa")
    assert first_which[-1].rule_id == "CP-100"
    assert "Soda" in first_which[-1].text
    second_which = await chat.press(_press(first_which, "Soda A"))
    assert second_which[-1].rule_id == "CP-100"
    assert "Gaseosa" in second_which[-1].text

    back = await chat.press(_press(second_which, "Volver"))

    assert [r.rule_id for r in back] == ["CP-100"]
    assert "Soda" in back[-1].text
    focus = await _focus(db_pool)
    assert focus is not None
    assert focus[1] == "newwhich"
    assert focus[2]["field"] == 0


async def test_a_full_first_page_of_categories_sends_ten_rows_and_page_two_keeps_its_volver(
    db_pool: Pool, tmp_path: Path
) -> None:
    """R-K46, R-K45: CP-096 page 1 sends ten rows with "Volver"; page 2 goes back to page 1."""
    await _seed(db_pool, ["Bebidas Alfa"], ["Gaseosa A"])
    await _more_categories(db_pool, [f"Categoria {n:02d}" for n in range(1, 12)])
    chat = purchases_chat(db_pool, tmp_path, "telegram")
    await chat.send("/compras")

    first = await chat.press("com_bycategory")
    later = await chat.press(_press(first, "Más"))

    assert first[-1].rule_id == "CP-096"
    assert len(first[-1].buttons) == 10
    assert _titles(first)[-1] == "Volver"
    assert first[-1].buttons[-1].id.startswith("com_back_")
    assert later[-1].rule_id == "CP-096"
    assert _titles(later)[-1] == "Volver"
    assert later[-1].buttons[-1].id == "com_bycategory_0"


async def test_a_full_first_page_of_suppliers_sends_ten_rows_and_page_two_keeps_its_volver(
    db_pool: Pool, tmp_path: Path
) -> None:
    """R-K46, R-K45: CP-097 page 1 sends ten rows with "Volver"; page 2 goes back to page 1."""
    names = [f"Proveedor {letter}" for letter in "ABCDEFGHIJKL"]
    suppliers, (soda,) = await _seed(db_pool, names, ["Gaseosa A"])
    for day, supplier in enumerate(suppliers, 1):
        await _price(db_pool, soda, supplier, date(2027, 1, day))
    chat = purchases_chat(db_pool, tmp_path, "telegram")
    await chat.send("/compras")
    categories = await chat.press("com_bycategory")

    first = await chat.press(_press(categories, "Bebidas"))
    later = await chat.press(_press(first, "Más"))

    assert first[-1].rule_id == "CP-097"
    assert len(first[-1].buttons) == 10
    assert _titles(first)[-1] == "Volver"
    assert first[-1].buttons[-1].id.startswith("com_back_")
    assert later[-1].rule_id == "CP-097"
    assert _titles(later)[-1] == "Volver"
    assert later[-1].buttons[-1].id.startswith("com_newcat_")


async def test_a_full_first_page_of_past_requests_sends_ten_rows_and_page_two_keeps_its_volver(
    db_pool: Pool, tmp_path: Path
) -> None:
    """R-K46, R-K45: CP-098 page 1 sends ten rows with "Volver"; page 2 goes back to page 1."""
    (alfa,), (soda,) = await _seed(db_pool, ["Bebidas Alfa"], ["Gaseosa A"])
    chat = purchases_chat(db_pool, tmp_path, "telegram")
    person = await chat.ready()
    for n in range(1, 13):
        await _past(db_pool, person, alfa, soda, f"COT-2027-{n:03d}")
    await chat.send("/compras")

    first = await chat.press("com_previous")
    later = await chat.press(_press(first, "Más"))

    assert first[-1].rule_id == "CP-098"
    assert len(first[-1].buttons) == 10
    assert _titles(first)[-1] == "Volver"
    assert first[-1].buttons[-1].id.startswith("com_back_")
    assert later[-1].rule_id == "CP-098"
    assert _titles(later)[-1] == "Volver"
    assert later[-1].buttons[-1].id == "com_previous_0"


async def test_a_stale_volver_on_the_lines_asks_them_again(db_pool: Pool, tmp_path: Path) -> None:
    """R-K46, R-C22: "Volver" with another token asks the open CP-095 again."""
    await _seed(db_pool, [], ["Gaseosa A"])
    chat = purchases_chat(db_pool, tmp_path, "telegram")
    await chat.send("/compras")
    await chat.press("com_byproduct")
    lines = await chat.send("Gaseosa A")
    prefix, _, _token = _press(lines, "Volver").rpartition("_")
    focus = await _focus(db_pool)
    assert focus is not None
    wrong = 1 if focus[2]["ask"] == 999_999_999 else 999_999_999

    replies = await chat.press(f"{prefix}_{wrong}")

    assert [r.rule_id for r in replies] == ["CP-095"]
    assert "Gaseosa A" in replies[-1].text


async def test_a_stale_volver_on_the_suppliers_asks_them_again(db_pool: Pool, tmp_path: Path) -> None:
    """R-K46, R-C22: "Volver" with another token asks the open CP-097 again."""
    (alfa,), (soda,) = await _seed(db_pool, ["Bebidas Alfa"], ["Gaseosa A"])
    await _price(db_pool, soda, alfa, date(2027, 1, 14))
    chat = purchases_chat(db_pool, tmp_path, "telegram")
    await chat.send("/compras")
    categories = await chat.press("com_bycategory")
    suppliers = await chat.press(_press(categories, "Bebidas"))
    prefix, _, _token = _press(suppliers, "Volver").rpartition("_")
    focus = await _focus(db_pool)
    assert focus is not None
    wrong = 1 if focus[2]["ask"] == 999_999_999 else 999_999_999

    replies = await chat.press(f"{prefix}_{wrong}")

    assert [r.rule_id for r in replies] == ["CP-097"]
    assert _titles(replies) == ["Bebidas Alfa", "Volver"]


@pytest.mark.parametrize("channel", CHANNELS)
async def test_volver_on_cp_002_asks_the_lines(db_pool: Pool, tmp_path: Path, channel: Channel) -> None:
    """R-K46: "Volver" on CP-002 returns to the CP-095 lines question it came from."""
    (alfa,), (soda,) = await _seed(db_pool, ["Bebidas Alfa"], ["Gaseosa A"])
    await _price(db_pool, soda, alfa, date(2027, 1, 14))
    chat = purchases_chat(db_pool, tmp_path, channel)
    await chat.send("/compras")
    await chat.press("com_byproduct")
    await chat.send("Gaseosa A")
    asked = await chat.send("10")

    back = await chat.press(_press(asked, "Volver"))

    assert asked[-1].rule_id == "CP-002"
    assert [r.rule_id for r in back] == ["CP-095"]
    assert "Gaseosa A" in back[-1].text
    focus = await _focus(db_pool)
    assert focus is not None
    assert focus[1] == "newlines"


@pytest.mark.parametrize("channel", CHANNELS)
async def test_volver_on_cp_005_asks_cp_002(db_pool: Pool, tmp_path: Path, channel: Channel) -> None:
    """R-K46: "Volver" on CP-005 asks the CP-002 supplier question again."""
    (alfa,), (soda,) = await _seed(db_pool, ["Bebidas Alfa"], ["Gaseosa A"])
    await _price(db_pool, soda, alfa, date(2027, 1, 14))
    chat = purchases_chat(db_pool, tmp_path, channel)
    _, replies = await _ask(db_pool, chat, [(soda, Decimal(5))])
    await chat.press(_press(replies, "Otro proveedor"))
    found = await chat.send("alfa")

    back = await chat.press(_press(found, "Volver"))

    assert found[-1].rule_id == "CP-005"
    assert [r.rule_id for r in back] == ["CP-002"]
    assert _titles(back) == ["Bebidas Alfa", "Añadir otro", "Otro proveedor", "Volver"]


@pytest.mark.parametrize("channel", CHANNELS)
async def test_volver_on_cp_005_with_no_hits_asks_cp_002(
    db_pool: Pool, tmp_path: Path, channel: Channel
) -> None:
    """R-K46: CP-005 with no matching suppliers still carries "Volver" back to CP-002."""
    (alfa,), (soda,) = await _seed(db_pool, ["Bebidas Alfa"], ["Gaseosa A"])
    await _price(db_pool, soda, alfa, date(2027, 1, 14))
    chat = purchases_chat(db_pool, tmp_path, channel)
    _, replies = await _ask(db_pool, chat, [(soda, Decimal(5))])
    await chat.press(_press(replies, "Otro proveedor"))
    found = await chat.send("zzzz")

    back = await chat.press(_press(found, "Volver"))

    assert found[-1].rule_id == "CP-005"
    assert _titles(found) == ["Volver"]
    assert [r.rule_id for r in back] == ["CP-002"]


@pytest.mark.parametrize("channel", CHANNELS)
async def test_stale_volver_on_paymail_keeps_the_focus(
    db_pool: Pool, tmp_path: Path, channel: Channel
) -> None:
    """R-K46: a stale "Volver" on a focus step with no REASK leaves the focus and shows its card."""
    chat = purchases_chat(db_pool, tmp_path, channel)
    await chat.ready()
    request = await _request(db_pool)
    state = {"ask": 5, "request": request}
    await _set_focus(db_pool, "paymail", state)

    replies = await chat.press("com_back_0.paymail_999")

    assert [r.rule_id for r in replies] == ["CP-168"]
    assert await _focus(db_pool) == ("purchases", "paymail", state)


@pytest.mark.usefixtures("clean_paying")
async def test_copying_a_past_request_while_paying_does_not_reopen_the_proof(
    db_pool: Pool, tmp_path: Path
) -> None:
    """R-K46: copying a past request during a payment starts its own trail, not the proof's."""
    chat = Paying(db_pool, tmp_path).chat()
    request = await ordered(chat, db_pool)
    await chat.press(f"com_pay_{request}")
    accounts = await chat.send("10")
    proof = await chat.press(_press(accounts, "Banco A"))
    assert proof[-1].rule_id == "CP-051"
    async with db_pool.connection() as conn:
        supplier = (
            await (
                await conn.execute("SELECT id FROM catalog_parties WHERE short_name = %s", ("Bebidas Alfa",))
            ).fetchone()
        )[0]
        product = (
            await (
                await conn.execute("SELECT id FROM catalog_products WHERE name = %s", ("Gaseosa A 500 ml",))
            ).fetchone()
        )[0]
    await _past(db_pool, OWNER, supplier, product, "COT-2027-001")
    async with db_pool.connection() as conn:
        past_id = (
            await (
                await conn.execute("SELECT id FROM purchases_requests WHERE number = 'COT-2027-001'")
            ).fetchone()
        )[0]

    place = await chat.press(f"com_newcopy_{past_id}")
    home = await chat.press(_press(place, "Volver"))

    assert [r.rule_id for r in place] == ["CP-006"]
    assert [r.rule_id for r in home] == ["CP-001"]


@pytest.mark.parametrize("channel", CHANNELS)
async def test_volver_on_a_sale_started_question_opens_the_purchases_menu(
    db_pool: Pool, tmp_path: Path, channel: Channel
) -> None:
    """R-K46: from a sale the first supplier question's "Volver" opens CP-001, not Sales."""
    (alfa,), (soda,) = await _seed(db_pool, ["Bebidas Alfa"], ["Gaseosa A"])
    await _price(db_pool, soda, alfa, date(2027, 1, 14))
    chat = purchases_chat(db_pool, tmp_path, channel)
    started, replies = await _ask(db_pool, chat, [(soda, Decimal(5))])

    home = await chat.press(_press(replies, "Volver"))

    assert started
    assert replies[-1].rule_id == "CP-002"
    assert [r.rule_id for r in home] == ["CP-001"]


async def test_a_full_first_page_of_sellers_sends_ten_rows_and_page_two_keeps_its_volver(
    db_pool: Pool, tmp_path: Path
) -> None:
    """R-K46, R-K45: CP-003 page 1 sends ten rows with "Volver"; page 2 keeps its own to page 1."""
    names = [f"Proveedor {letter}" for letter in "ABCDEFGHIJKL"]
    suppliers, (soda, box) = await _seed(db_pool, names, ["Gaseosa A", "Caja B"])
    for day, supplier in enumerate(suppliers, 1):
        await _price(db_pool, box, supplier, date(2027, 1, day))
    chat = purchases_chat(db_pool, tmp_path, "telegram")
    _, first = await _ask(db_pool, chat, [(soda, Decimal(5)), (box, Decimal(2))])

    second = await chat.press(_press(first, "Más"))

    assert first[-1].rule_id == "CP-003"
    assert len(first[-1].buttons) == 10
    assert _titles(first)[-1] == "Volver"
    assert first[-1].buttons[-1].id.startswith("com_back_")
    assert _titles(second)[-2:] == ["Volver", "Otro proveedor"]
    assert second[-1].buttons[-2].id == "com_supmore_0"


async def test_a_full_first_page_of_supplier_search_sends_ten_rows_and_page_two_keeps_its_volver(
    db_pool: Pool, tmp_path: Path
) -> None:
    """R-K46, R-K45: CP-005 page 1 sends ten rows with "Volver"; page 2 keeps its own to page 1."""
    names = [f"Proveedor {n:02d}" for n in range(1, 21)]
    _, (soda,) = await _seed(db_pool, names, ["Gaseosa A"])
    chat = purchases_chat(db_pool, tmp_path, "telegram")
    _, replies = await _ask(db_pool, chat, [(soda, Decimal(5))])
    await chat.press(_press(replies, "Otro proveedor"))
    first = await chat.send("proveedor")

    second = await chat.press(_press(first, "Más"))

    assert first[-1].rule_id == "CP-005"
    assert len(first[-1].buttons) == 10
    assert _titles(first) == [f"Proveedor {n:02d}" for n in range(1, 9)] + ["Más", "Volver"]
    assert first[-1].buttons[-1].id.startswith("com_back_")
    assert len(second[-1].buttons) <= 10
    assert _titles(second)[-1] == "Volver"
    assert second[-1].buttons[-1].id == "com_supmore_0"


async def _supplier_with_place(pool: Pool) -> None:
    """A supplier with its usual "Sede" branch and a price for Gaseosa A."""
    (alfa,), (soda,) = await _seed(pool, ["Bebidas Alfa"], ["Gaseosa A"])
    await _price(pool, soda, alfa, date(2027, 1, 14))


@pytest.mark.parametrize("channel", CHANNELS)
async def test_volver_on_the_place_question_asks_the_question_before(
    db_pool: Pool, tmp_path: Path, channel: Channel
) -> None:
    """R-K46: "Volver" on CP-006 asks the CP-002 supplier question again."""
    await _supplier_with_place(db_pool)
    chat = purchases_chat(db_pool, tmp_path, channel)

    places = await _to_place(chat, "Gaseosa A")
    back = await chat.press(_press(places, "Volver"))

    assert places[-1].rule_id == "CP-006"
    assert [r.rule_id for r in back] == ["CP-002"]
    focus = await _focus(db_pool)
    assert focus is not None
    assert focus[1] == "supplier"


async def test_volver_on_the_no_place_date_asks_the_question_before(db_pool: Pool, tmp_path: Path) -> None:
    """R-K46: "Volver" on CP-166 asks the question before, the supplier."""
    (alfa,), (soda,) = await _seed(db_pool, ["Bebidas Alfa"], ["Gaseosa A"], sites=False)
    await _price(db_pool, soda, alfa, date(2027, 1, 14))
    chat = purchases_chat(db_pool, tmp_path, "telegram")

    asked = await _to_place(chat, "Gaseosa A")
    back = await chat.press(_press(asked, "Volver"))

    assert [r.rule_id for r in asked] == ["CP-166"]
    assert [r.rule_id for r in back] == ["CP-002"]


@pytest.mark.parametrize("channel", CHANNELS)
async def test_volver_on_the_date_question_asks_the_place(
    db_pool: Pool, tmp_path: Path, channel: Channel
) -> None:
    """R-K46: "Volver" on CP-007 asks the CP-006 place question again."""
    await _supplier_with_place(db_pool)
    chat = purchases_chat(db_pool, tmp_path, channel)
    places = await _to_place(chat, "Gaseosa A")

    asked = await chat.press(_press(places, "Sede"))
    back = await chat.press(_press(asked, "Volver"))

    assert [r.rule_id for r in asked] == ["CP-007"]
    assert [r.rule_id for r in back] == ["CP-006"]
    focus = await _focus(db_pool)
    assert focus is not None
    assert focus[1] == "place"


async def test_a_stale_volver_on_the_date_question_asks_it_again(db_pool: Pool, tmp_path: Path) -> None:
    """R-K46, R-C22: "Volver" with another token asks the open CP-007 again."""
    await _supplier_with_place(db_pool)
    chat = purchases_chat(db_pool, tmp_path, "telegram")
    places = await _to_place(chat, "Gaseosa A")
    asked = await chat.press(_press(places, "Sede"))
    prefix, _, _token = _press(asked, "Volver").rpartition("_")
    focus = await _focus(db_pool)
    assert focus is not None
    wrong = 1 if focus[2]["ask"] == 999_999_999 else 999_999_999

    replies = await chat.press(f"{prefix}_{wrong}")

    assert [r.rule_id for r in replies] == ["CP-007"]
    assert "Sede" in replies[-1].text


async def test_a_full_first_page_of_places_sends_ten_rows_and_page_two_keeps_its_volver(
    db_pool: Pool, tmp_path: Path
) -> None:
    """R-K46, R-K45: CP-006 "Otra sede" page 1 sends ten rows with "Volver"; page 2 keeps its own."""
    alfa, _ = await _one_supplier(db_pool)
    for n in range(1, 13):
        await _branch(db_pool, alfa, f"Sede {n:02d}")
    chat = purchases_chat(db_pool, tmp_path, "telegram")
    offered = await _to_place(chat, "Gaseosa A")

    first = await chat.press(_press(offered, "Otra sede"))
    later = await chat.press(_press(first, "Más"))

    assert first[-1].rule_id == "CP-006"
    assert len(first[-1].buttons) == 10
    assert _titles(first) == [f"Sede {n:02d}" for n in range(1, 9)] + ["Más", "Volver"]
    assert first[-1].buttons[-1].id.startswith("com_back_")
    assert later[-1].rule_id == "CP-006"
    assert _titles(later)[-1] == "Volver"
    assert later[-1].buttons[-1].id == "com_plcall_0"


async def test_the_compras_list_page_one_has_volver_to_the_home_and_page_two_keeps_its_own(
    db_pool: Pool, tmp_path: Path
) -> None:
    """R-K46, R-K45: CP-090 page 1's "Volver" opens CP-001; page 2's goes back to page 1."""
    (alfa,), (soda,) = await _seed(db_pool, ["Bebidas Alfa"], ["Gaseosa A"])
    line = records.Line(soda, soda, Decimal(10), "caja")
    async with db_pool.connection() as conn:
        for n in range(1, 12):
            await records.create_request(
                conn, By(OWNER, NOW), records.NewRequest(alfa, "PEN", (line,)), f"COT-2027-{n:03d}"
            )
    chat = purchases_chat(db_pool, tmp_path, "telegram")
    await chat.ready()

    first = await chat.press("com_list")
    later = await chat.press(_press(first, "Más"))
    home = await chat.press(_press(first, "Volver"))
    back = await chat.press(_press(later, "Volver"))

    assert first[-1].rule_id == "CP-090"
    assert len(first[-1].buttons) == 10
    assert _titles(first)[-1] == "Volver"
    assert first[-1].buttons[-1].id == "com_home"
    assert later[-1].rule_id == "CP-090"
    assert _titles(later)[-1] == "Volver"
    assert later[-1].buttons[-1].id == "com_list_0"
    assert [r.rule_id for r in home] == ["CP-001"]
    assert [b.id for b in back[-1].buttons] == [b.id for b in first[-1].buttons]


async def test_a_stale_volver_after_the_request_was_saved_opens_the_home(
    db_pool: Pool, tmp_path: Path
) -> None:
    """R-K46: "Volver" on the old date question after saving opens CP-001 and saves nothing."""
    await _supplier_with_place(db_pool)
    chat = purchases_chat(db_pool, tmp_path, "telegram")
    places = await _to_place(chat, "Gaseosa A")
    asked = await chat.press(_press(places, "Sede"))
    back = _press(asked, "Volver")
    await chat.send("14/01")
    before = await _rows(db_pool, "SELECT count(*) FROM purchases_requests")

    home = await chat.press(back)
    after = await _rows(db_pool, "SELECT count(*) FROM purchases_requests")

    assert [r.rule_id for r in home] == ["CP-001"]
    assert before == after == [(1,)]


@pytest.mark.usefixtures("clean_paying")
async def test_going_back_to_the_file_asks_it_again_and_saves_the_second_file(
    db_pool: Pool, tmp_path: Path
) -> None:
    """R-K46: "Volver" to the doc and to the file drops the first file; the invoice uses the second."""
    world = _world(db_pool, tmp_path)
    chat = world.chat()
    request = await ordered(chat, db_pool)
    await chat.press(f"com_invhave_{request}")
    first_file, second_file = b"%PDF-1.4 first", b"%PDF-1.4 second"

    doc = await chat.send_file("primera.pdf", "application/pdf", first_file)
    total = await chat.send("F001-123")
    doc_again = await chat.press(_press(total, "Volver"))
    file_again = await chat.press(_press(doc_again, "Volver"))
    second_doc = await chat.send_file("segunda.pdf", "application/pdf", second_file)
    second_total = await chat.send("F001-123")
    filed = await chat.send("23.60")

    assert doc[-1].rule_id == "CP-076"
    assert total[-1].rule_id == "CP-175"
    assert doc_again[-1].rule_id == "CP-076"
    assert file_again[-1].rule_id == "CP-075"
    assert second_doc[-1].rule_id == "CP-076"
    assert second_total[-1].rule_id == "CP-175"
    assert filed[-1].rule_id == "CP-060"
    assert await _rows(db_pool, "SELECT invoice_doc, invoice_total FROM purchases_requests") == [
        ("F001-123", Decimal("23.60"))
    ]
    ((folder_id,),) = await _rows(db_pool, "SELECT folder_id FROM expenses_expenses")
    assert world.folders.files_in(str(folder_id)) == {"Factura_F001-123.pdf": second_file}


@pytest.mark.usefixtures("clean_paying")
@pytest.mark.parametrize("channel", CHANNELS)
async def test_volver_on_the_first_file_question_opens_the_card_and_closes_the_flow(
    db_pool: Pool, tmp_path: Path, channel: Channel
) -> None:
    """R-K46: "Volver" on CP-075 opens the card and a typed number no longer continues the flow."""
    world = _world(db_pool, tmp_path)
    chat = world.chat(channel)
    request = await ordered(chat, db_pool)
    asked = await chat.press(f"com_invhave_{request}")

    card = await chat.press(_press(asked, "Volver"))
    typed = await chat.send("F001-123")

    assert asked[-1].rule_id == "CP-075"
    assert card[-1].rule_id == "CP-093"
    assert await _focus(db_pool) is None
    assert not any(r.rule_id and r.rule_id.startswith("CP-") for r in typed)
    assert await _focus(db_pool) is None


@pytest.mark.usefixtures("clean_paying")
async def test_volver_on_the_first_doc_question_from_a_mail_opens_the_card_and_closes_the_flow(
    db_pool: Pool, tmp_path: Path
) -> None:
    """R-K46: "Volver" on CP-076 started from the mail's PDF opens the card and closes the flow."""
    world = _world(db_pool, tmp_path)
    chat = world.chat()
    button = await _mailed(world, chat, "factura.pdf", _PDF)

    asked = await chat.press(button)
    card = await chat.press(_press(asked, "Volver"))
    typed = await chat.send("F001-123")

    assert asked[-1].rule_id == "CP-076"
    assert card[-1].rule_id == "CP-093"
    assert await _focus(db_pool) is None
    assert not any(r.rule_id and r.rule_id.startswith("CP-") for r in typed)
    assert await _focus(db_pool) is None


@pytest.mark.usefixtures("clean_paying")
@pytest.mark.parametrize(("press", "question"), [("com_merma", "CP-065"), ("com_invsunat", "CP-076")])
async def test_volver_on_merma_and_invsunat_opens_the_card(
    db_pool: Pool, tmp_path: Path, press: str, question: str
) -> None:
    """R-K46: "Volver" on CP-065 and on the SUNAT search question opens the card and closes the flow."""
    world = _world(db_pool, tmp_path)
    chat = world.chat()
    request = await ordered(chat, db_pool)
    asked = await chat.press(f"{press}_{request}")

    card = await chat.press(_press(asked, "Volver"))

    assert asked[-1].rule_id == question
    assert card[-1].rule_id == "CP-093"
    assert await _focus(db_pool) is None


@pytest.mark.usefixtures("clean_paying")
async def test_a_stale_volver_press_on_the_total_asks_it_again(db_pool: Pool, tmp_path: Path) -> None:
    """R-K46, R-C22: "Volver" with another token asks the open CP-175 again."""
    world = _world(db_pool, tmp_path)
    chat = world.chat()
    request = await ordered(chat, db_pool)
    await chat.press(f"com_invhave_{request}")
    await chat.send_file("factura.pdf", "application/pdf", b"%PDF-1.4")
    asked = await chat.send("F001-123")
    prefix, _, _token = _press(asked, "Volver").rpartition("_")
    focus = await _focus(db_pool)
    assert focus is not None
    wrong = 1 if focus[2]["ask"] == 999_999_999 else 999_999_999

    replies = await chat.press(f"{prefix}_{wrong}")

    assert asked[-1].rule_id == "CP-175"
    assert [r.rule_id for r in replies] == ["CP-175"]


@pytest.mark.usefixtures("clean_paying")
@pytest.mark.parametrize(("press", "question"), [("com_merma", "CP-065"), ("com_invsunat", "CP-076")])
async def test_a_stale_volver_press_on_a_one_question_flow_asks_it_again(
    db_pool: Pool, tmp_path: Path, press: str, question: str
) -> None:
    """R-K46, R-C22: "Volver" with another token asks the open merma or SUNAT question again."""
    world = _world(db_pool, tmp_path)
    chat = world.chat()
    request = await ordered(chat, db_pool)
    asked = await chat.press(f"{press}_{request}")
    prefix, _, _token = _press(asked, "Volver").rpartition("_")
    focus = await _focus(db_pool)
    assert focus is not None
    wrong = 1 if focus[2]["ask"] == 999_999_999 else 999_999_999

    replies = await chat.press(f"{prefix}_{wrong}")

    assert asked[-1].rule_id == question
    assert [r.rule_id for r in replies] == [question]


@pytest.mark.usefixtures("clean_paying")
async def test_going_back_to_the_file_asks_it_again_and_files_the_second_credit_note_file(
    db_pool: Pool, tmp_path: Path
) -> None:
    """R-K46: "Volver" to the doc and to the file drops the first file; the credit note uses the second."""
    world = _credit_world(db_pool, tmp_path)
    chat = world.chat()
    request = await _overpaid(chat, db_pool)
    await chat.press(f"com_creditnote_{request}")
    first_file, second_file = b"%PDF-1.4 first", b"%PDF-1.4 second"

    doc = await chat.send_file("primera.pdf", "application/pdf", first_file)
    amount = await chat.send("FC01-8")
    doc_again = await chat.press(_press(amount, "Volver"))
    file_again = await chat.press(_press(doc_again, "Volver"))
    second_doc = await chat.send_file("segunda.pdf", "application/pdf", second_file)
    second_amount = await chat.send("FC01-8")
    saved = await chat.send("5")

    assert doc[-1].rule_id == "CP-076"
    assert amount[-1].rule_id == "CP-072"
    assert doc_again[-1].rule_id == "CP-076"
    assert file_again[-1].rule_id == "CP-071"
    assert second_doc[-1].rule_id == "CP-076"
    assert second_amount[-1].rule_id == "CP-072"
    assert saved[-1].rule_id == "CP-073"
    assert await _rows(db_pool, _NOTES) == [("FC01-8", Decimal("5.00"), True)]
    ((folder_id,),) = await _rows(db_pool, "SELECT folder_id FROM expenses_expenses")
    assert world.folders.files_in(str(folder_id)) == {"Nota de crédito FC01-8.pdf": second_file}


@pytest.mark.usefixtures("clean_paying")
@pytest.mark.parametrize("channel", CHANNELS)
async def test_volver_on_the_credit_note_file_question_opens_the_card_and_closes_the_flow(
    db_pool: Pool, tmp_path: Path, channel: Channel
) -> None:
    """R-K46: "Volver" on CP-071 opens the card and a typed number no longer continues the flow."""
    world = _credit_world(db_pool, tmp_path)
    chat = world.chat(channel)
    request = await _overpaid(chat, db_pool)
    asked = await chat.press(f"com_creditnote_{request}")

    card = await chat.press(_press(asked, "Volver"))
    typed = await chat.send("FC01-8")

    assert asked[-1].rule_id == "CP-071"
    assert card[-1].rule_id == "CP-093"
    assert await _focus(db_pool) is None
    assert not any(r.rule_id and r.rule_id.startswith("CP-") for r in typed)
    assert await _focus(db_pool) is None


@pytest.mark.usefixtures("clean_paying")
async def test_a_stale_volver_press_on_the_credit_note_amount_asks_it_again(
    db_pool: Pool, tmp_path: Path
) -> None:
    """R-K46, R-C22: "Volver" with another token asks the open credit note amount question again."""
    world = _credit_world(db_pool, tmp_path)
    chat = world.chat()
    request = await _overpaid(chat, db_pool)
    await chat.press(f"com_creditnote_{request}")
    await chat.send_file("nota.pdf", "application/pdf", b"%PDF-1.4")
    asked = await chat.send("FC01-8")
    prefix, _, _token = _press(asked, "Volver").rpartition("_")
    focus = await _focus(db_pool)
    assert focus is not None
    wrong = 1 if focus[2]["ask"] == 999_999_999 else 999_999_999

    replies = await chat.press(f"{prefix}_{wrong}")

    assert asked[-1].rule_id == "CP-072"
    assert [r.rule_id for r in replies] == ["CP-072"]


@pytest.mark.parametrize("channel", CHANNELS)
async def test_volver_on_the_change_question_opens_the_card_and_closes_the_flow(
    db_pool: Pool, tmp_path: Path, channel: Channel
) -> None:
    """R-K46: "Volver" on CP-039 opens the card and a typed line no longer continues the flow."""
    chat, _mail, request, _ = await asked_and_priced(db_pool, tmp_path, channel)
    asked = await chat.press(f"com_change_{request}")

    card = await chat.press(_press(asked, "Volver"))
    typed = await chat.send("entrega el viernes")

    assert asked[-1].rule_id == "CP-039"
    assert card[-1].rule_id == "CP-169"
    assert await _focus(db_pool) is None
    assert not any(r.rule_id and r.rule_id.startswith("CP-") for r in typed)
    assert await _focus(db_pool) is None


async def test_a_stale_volver_press_on_the_change_question_asks_it_again(
    db_pool: Pool, tmp_path: Path
) -> None:
    """R-K46, R-C22: "Volver" with another token asks the open CP-039 again."""
    chat, _mail, request, _ = await asked_and_priced(db_pool, tmp_path)
    asked = await chat.press(f"com_change_{request}")
    prefix, _, _token = _press(asked, "Volver").rpartition("_")
    focus = await _focus(db_pool)
    assert focus is not None
    wrong = 1 if focus[2]["ask"] == 999_999_999 else 999_999_999

    replies = await chat.press(f"{prefix}_{wrong}")

    assert [r.rule_id for r in replies] == ["CP-039"]


@pytest.mark.usefixtures("clean_paying")
async def test_cp_082_has_volver_to_the_card(db_pool: Pool, tmp_path: Path) -> None:
    """R-K46: CP-082 carries "Volver" to the request card."""
    chat = Paying(db_pool, tmp_path).chat()
    request = await ordered(chat, db_pool)
    await pay(chat, request, "10")
    card = await chat.press(f"com_card_{request}")

    asked = await chat.press(_press(card, "Anular"))
    back = await chat.press(_press(asked, "Volver"))

    assert asked[-1].rule_id == "CP-082"
    assert back[-1].rule_id == "CP-093"
    assert await _focus(db_pool) is None


@pytest.mark.usefixtures("clean_paying")
@pytest.mark.parametrize("channel", CHANNELS)
async def test_volver_on_the_cancel_note_opens_the_card_and_closes_the_flow(
    db_pool: Pool, tmp_path: Path, channel: Channel
) -> None:
    """R-K46: "Volver" on CP-186 opens the card and a typed note no longer continues the flow."""
    chat = Paying(db_pool, tmp_path).chat(channel)
    request = await ordered(chat, db_pool)
    await pay(chat, request, "10")
    card = await chat.press(f"com_card_{request}")
    money = await chat.press(_press(card, "Anular"))
    asked = await chat.press(_press(money, "Otro"))

    back = await chat.press(_press(asked, "Volver"))
    typed = await chat.send("lo cambia por otra mercadería")

    assert asked[-1].rule_id == "CP-186"
    assert back[-1].rule_id == "CP-093"
    assert await _focus(db_pool) is None
    assert not any(r.rule_id and r.rule_id.startswith("CP-") for r in typed)
    assert await _focus(db_pool) is None


@pytest.mark.usefixtures("clean_paying")
async def test_a_stale_volver_press_on_the_cancel_note_asks_it_again(db_pool: Pool, tmp_path: Path) -> None:
    """R-K46, R-C22: "Volver" with another token asks the open CP-186 again."""
    chat = Paying(db_pool, tmp_path).chat()
    request = await ordered(chat, db_pool)
    await pay(chat, request, "10")
    card = await chat.press(f"com_card_{request}")
    money = await chat.press(_press(card, "Anular"))
    asked = await chat.press(_press(money, "Otro"))
    prefix, _, _token = _press(asked, "Volver").rpartition("_")
    focus = await _focus(db_pool)
    assert focus is not None
    wrong = 1 if focus[2]["ask"] == 999_999_999 else 999_999_999

    replies = await chat.press(f"{prefix}_{wrong}")

    assert [r.rule_id for r in replies] == ["CP-186"]


@pytest.mark.parametrize("channel", CHANNELS)
async def test_volver_on_the_address_question_opens_the_card_and_closes_the_flow(
    db_pool: Pool, tmp_path: Path, channel: Channel
) -> None:
    """R-K46: "Volver" on CP-013 opens the card and a typed address no longer continues the flow."""
    chat, _mail, request, _ = await asking(db_pool, tmp_path, channel, address=None)
    ready = await chat.press(f"com_send_{request}")
    asked = await chat.press(_press(ready, "Escribir correo"))

    back = await chat.press(_press(asked, "Volver"))
    typed = await chat.send("no es")

    assert asked[-1].rule_id == "CP-013"
    assert back[-1].rule_id == "CP-168"
    assert await _focus(db_pool) is None
    assert not any(r.rule_id and r.rule_id.startswith("CP-") for r in typed)
    assert await _focus(db_pool) is None


async def test_a_stale_volver_press_on_the_address_question_asks_it_again(
    db_pool: Pool, tmp_path: Path
) -> None:
    """R-K46, R-C22: "Volver" with another token asks the open CP-013 again."""
    chat, _mail, request, _ = await asking(db_pool, tmp_path, address=None)
    ready = await chat.press(f"com_send_{request}")
    asked = await chat.press(_press(ready, "Escribir correo"))
    prefix, _, _token = _press(asked, "Volver").rpartition("_")
    focus = await _focus(db_pool)
    assert focus is not None
    wrong = 1 if focus[2]["ask"] == 999_999_999 else 999_999_999

    replies = await chat.press(f"{prefix}_{wrong}")

    assert [r.rule_id for r in replies] == ["CP-013"]


@pytest.mark.parametrize("channel", CHANNELS)
async def test_cp_012_carries_volver_to_the_card(db_pool: Pool, tmp_path: Path, channel: Channel) -> None:
    """R-K46: CP-012 carries "Volver" to the request card."""
    chat, _mail, request, _ = await asking(db_pool, tmp_path, channel, address=None)
    asked = await chat.press(f"com_send_{request}")

    back = await chat.press(_press(asked, "Volver"))

    assert asked[-1].rule_id == "CP-012"
    assert "Volver" in _titles(asked)
    assert back[-1].rule_id == "CP-168"
    assert await _focus(db_pool) is None


@pytest.mark.parametrize("channel", CHANNELS)
async def test_cp_009_carries_volver_to_the_card(db_pool: Pool, tmp_path: Path, channel: Channel) -> None:
    """R-K46: CP-009 carries "Volver" to the request card."""
    chat, _mail, request, _ = await asking(db_pool, tmp_path, channel, address=None)
    no_address = await chat.press(f"com_send_{request}")
    await chat.press(_press(no_address, "Escribir correo"))
    ready = await chat.send("ventas@example.com")

    back = await chat.press(_press(ready, "Volver"))

    assert ready[-1].rule_id == "CP-009"
    assert "Volver" in _titles(ready)
    assert back[-1].rule_id == "CP-168"
    assert await _focus(db_pool) is None


@pytest.mark.parametrize("channel", CHANNELS)
async def test_cp_013_and_cp_014_carry_volver_to_the_card(
    db_pool: Pool, tmp_path: Path, channel: Channel
) -> None:
    """R-K46: CP-013 and CP-014 carry "Volver" to the request card."""
    chat, _mail, request, _ = await asking(db_pool, tmp_path, channel, address=None)
    no_address = await chat.press(f"com_send_{request}")
    asked = await chat.press(_press(no_address, "Escribir correo"))
    refused = await chat.send("no es")

    assert asked[-1].rule_id == "CP-013"
    assert "Volver" in _titles(asked)
    assert refused[-1].rule_id == "CP-014"
    assert "Volver" in _titles(refused)
    back = await chat.press(_press(refused, "Volver"))

    assert back[-1].rule_id == "CP-168"
    assert await _focus(db_pool) is None


@pytest.mark.parametrize("channel", CHANNELS)
async def test_cp_040_carries_volver_to_the_card(db_pool: Pool, tmp_path: Path, channel: Channel) -> None:
    """R-K46: CP-040 carries "Volver" to the request card."""
    chat, _mail, _request, _ = await asked_and_priced(db_pool, tmp_path, channel)
    await chat.press(f"com_change_{_request}")
    asked = await chat.send("entrega el viernes")

    back = await chat.press(_press(asked, "Volver"))

    assert asked[-1].rule_id == "CP-040"
    assert back[-1].rule_id == "CP-169"


async def test_cp_041_carries_volver_to_the_card(db_pool: Pool, tmp_path: Path) -> None:
    """R-K46: CP-041 carries "Volver" to the request card."""
    chat, _, _request, _ = await asked_and_priced(db_pool, tmp_path)
    async with db_pool.connection() as conn:
        query = "SELECT r.supplier_id, l.product_id FROM purchases_requests r, purchases_lines l LIMIT 1"
        supplier, soda = await (await conn.execute(query)).fetchone()
    other = await _draft(db_pool, await chat.ready(), supplier, [soda])
    compared = await _priced(chat, other, "5")
    whom = await chat.press(_press(compared, "Pedir cambios"))

    back = await chat.press(_press(whom, "Volver"))

    assert whom[-1].rule_id == "CP-041"
    assert back[-1].rule_id == "CP-169"


async def test_cp_048_carries_volver_to_the_card(db_pool: Pool, tmp_path: Path) -> None:
    """R-K46: CP-048 carries "Volver" to the request card."""
    chat, _mail, request, _ = await asked_and_priced(db_pool, tmp_path)
    async with db_pool.connection() as conn:
        await conn.execute("UPDATE purchases_requests SET state = 'accepted', final_version = 1")
        await conn.execute(
            "UPDATE purchases_requests SET sale_wanted = (SELECT jsonb_object_agg(l.asked_product_id, '99')"
            " FROM purchases_lines l JOIN purchases_versions v ON v.id = l.version_id AND v.version = 1)"
        )
    asked = await chat.press(f"com_salechange_{request}")

    back = await chat.press(_press(asked, "Volver"))

    assert asked[-1].rule_id == "CP-048"
    assert back[-1].rule_id == "CP-093"


@pytest.mark.usefixtures("clean_paying")
async def test_cp_063_carries_volver_to_the_card(db_pool: Pool, tmp_path: Path) -> None:
    """R-K46: CP-063 carries "Volver" to the request card."""
    world = _world(db_pool, tmp_path)
    chat = world.chat()
    buttons = await _invoiced_short(world, chat)
    asked = await chat.press(buttons["Avisar en su hilo"])

    back = await chat.press(_press(asked, "Volver"))

    assert asked[-1].rule_id == "CP-063"
    assert back[-1].rule_id == "CP-093"


@pytest.mark.parametrize("channel", CHANNELS)
async def test_cp_010_from_mail_carries_volver_to_the_card(
    db_pool: Pool, tmp_path: Path, channel: Channel
) -> None:
    """R-K46: CP-010 from the request mail's "Ver correo" carries "Volver" to the card."""
    chat, _mail, request, _ = await asking(db_pool, tmp_path, channel)
    shown = await chat.press(f"com_mail_{request}")

    back = await chat.press(_press(shown, "Volver"))

    assert shown[-1].rule_id == "CP-010"
    assert back[-1].rule_id == "CP-168"


@pytest.mark.parametrize("channel", CHANNELS)
async def test_cp_010_from_seemail_carries_volver_to_the_card(
    db_pool: Pool, tmp_path: Path, channel: Channel
) -> None:
    """R-K46: CP-010 from "Ver correo" on CP-040 carries "Volver" to the card."""
    chat, _mail, request, _ = await asked_and_priced(db_pool, tmp_path, channel)
    await chat.press(f"com_change_{request}")
    asked = await chat.send("entrega el viernes")
    shown = await chat.press(_press(asked, "Ver correo"))

    back = await chat.press(_press(shown, "Volver"))

    assert shown[-1].rule_id == "CP-010"
    assert back[-1].rule_id == "CP-169"


@pytest.mark.parametrize("channel", CHANNELS)
async def test_cp_010_from_thread_view_carries_volver_to_the_card(
    db_pool: Pool, tmp_path: Path, channel: Channel
) -> None:
    """R-K46: CP-010 from "Ver hilo" carries "Volver" to the request card."""
    chat, mail, request, _ = await asking(db_pool, tmp_path, channel)
    await chat.press(f"com_send_{request}")
    await mail_tick(chat)
    thread = next(m.thread_id for m in mail.messages.values() if m.sent)
    mail.add(thread, sender="ventas@example.com", body="Le envío mañana")
    await chat.press(f"com_thread_{request}")
    rows = await _rows(
        db_pool,
        "SELECT b->>'title', b->>'id' FROM outbox, jsonb_array_elements(payload_json->'buttons') b"
        " WHERE payload_json->>'rule_id' = 'CP-010'",
    )
    buttons = {str(title): str(button) for title, button in rows}

    back = await chat.press(buttons["Volver"])

    assert "Volver" in buttons
    assert back[-1].rule_id == "CP-168"
