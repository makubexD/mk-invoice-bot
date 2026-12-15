"""R-W1 to R-W18: the owner's walk through results and its wrong turns, on the fakes (E9)."""

from datetime import date
from decimal import Decimal
from pathlib import Path

import pytest

from integration import results_db
from integration.catalog_chat import (  # noqa: F401  clean_catalog_chat is autouse once imported
    CHANNELS,
    OWNER,
    SENDER,
    Channel,
    Replies,
    clean_catalog_chat,
)
from integration.results_chat import Pool, _no_results, chat_for, rs001  # noqa: F401  autouse
from invoicebot.kernel import store

pytestmark = pytest.mark.asyncio(loop_scope="session")

_RF = "RK-2026-013"


def _button(replies: Replies, title: str) -> str:
    return next(b.id for reply in replies for b in reply.buttons if b.title == title)


def _text(replies: Replies, rule_id: str) -> str:
    [text] = replies.texts_with(rule_id)
    return text


async def _links(pool: Pool) -> list[tuple[str, str]]:
    """Each linked gasto number with the container it is linked to."""
    async with pool.connection() as conn:
        cur = await conn.execute(
            "SELECT e.number, b.container_number FROM expenses_containers b "
            "JOIN expenses_expenses e ON e.id = b.expense_id ORDER BY e.number"
        )
        return [(row[0], row[1]) for row in await cur.fetchall()]


async def _quote_id(pool: Pool, number: str = _RF) -> int:
    async with pool.connection() as conn:
        cur = await conn.execute("SELECT id FROM sales_quotes WHERE number = %s", (number,))
        [(quote_id,)] = await cur.fetchall()
        return int(quote_id)


async def test_a_container_with_every_kind_of_figure_adds_up(db_pool: Pool, tmp_path: Path) -> None:
    """R-W9 to R-W15: export credit note, closed balance, supplier credit note, refund and dollar gasto."""
    async with db_pool.connection() as conn:
        quote = await results_db.sale(
            conn, _RF, "15400", results_db.Terms(received="14000", pay_state="closed")
        )
        request = await results_db.purchase(conn, _RF, "40000", "47200", results_db.Order(invoiced="46000"))
        await conn.execute(
            "INSERT INTO purchases_credit_notes (request_id, doc, amount, created_by) "
            "VALUES (%s, 'NC01-1', 1180, 'yo')",
            (request,),
        )
        operation = await results_db.embarque(conn, quote, _RF, date(2026, 12, 5))
        await results_db.export_file(conn, operation, "invoice", "15000", "E001-1")
        await results_db.export_file(conn, operation, "credit_note", "400", "E001-2")
        box = (quote, _RF)
        await results_db.gasto(conn, 1, "1000", box)
        dollars = await results_db.gasto(conn, 2, "100", box, results_db.Paid(currency="USD"))
        await conn.execute(
            "INSERT INTO expenses_payments (expense_id, account_code, paid_on, amount, currency, direction, "
            "created_by, created_at) VALUES (%s, 'x', %s, 20, 'USD', 'in', 'yo', now())",
            (dollars, date(2026, 12, 4)),
        )

    card = _text(await chat_for(db_pool, tmp_path, CHANNELS[0]).send("/resultados"), "RS-001")

    # sale 14,600 USD (15,000 less 400) at 3.40, of which 600 will not be collected
    assert "Venta USD 14,600.00 (T.C. 3.40): S/ 49,640.00" in card
    assert "− No se cobrará (USD 600.00): S/ 2,040.00" in card
    # invoice 46,000 less the note 1,180, in the order's 40,000 to 47,200 proportion
    assert "− Mercadería sin IGV: S/ 37,983.05" in card
    # 1,000 + (100 - 20) dollars at 3.40
    assert "− Gastos del embarque (2): S/ 1,272.00" in card
    assert "= Resultado: S/ 8,344.95 · 16.8 %" in card
    assert "IGV de la mercadería por recuperar: S/ 6,836.95" in card
    assert "Falta" not in card
    assert "Cobrado" not in card


@pytest.mark.parametrize("channel", CHANNELS)
async def test_the_whole_walk_with_its_wrong_turns(db_pool: Pool, tmp_path: Path, channel: Channel) -> None:
    """R-W7, R-W16, R-W17: costs, add and drop with paging, a repeated button, back and the month.

    One walk on purpose: each step starts where the last one stopped.
    """
    await rs001(db_pool)
    async with db_pool.connection() as conn:
        for nn in range(20, 28):
            await results_db.gasto(conn, nn, f"{nn}0")
    quote = await _quote_id(db_pool)
    chat = chat_for(db_pool, tmp_path, channel)

    card = await chat.send("/resultados")
    costs = await chat.press(_button(card, "Ver costos"))
    assert "G-2026-12-04" in _text(costs, "RS-004")

    first = await chat.press(_button(costs, "Añadir gasto"))
    assert "G-2026-12-27" in _text(first, "RS-005")
    second = await chat.press(_button(first, "Más"))
    assert "G-2026-12-21" in _text(second, "RS-005")
    assert "Más" not in [b.title for reply in second for b in reply.buttons]
    pressed = _button(second, "1")
    assert "G-2026-12-21" in _text(await chat.press(pressed), "RS-004")
    assert (await chat.press(pressed)).texts_with("RS-018")
    assert await _links(db_pool) == [
        (n, _RF) for n in ("G-2026-12-04", "G-2026-12-05", "G-2026-12-09", "G-2026-12-21")
    ]

    back = await chat.press(_button(second, "Volver"))
    assert "G-2026-12-21" in _text(back, "RS-004")
    to_drop = _button(await chat.press(_button(back, "Quitar gasto")), "1")
    dropped = await chat.press(to_drop)
    assert "G-2026-12-04" not in _text(dropped, "RS-004")
    assert (await chat.press(to_drop)).texts_with("RS-018")
    assert await _links(db_pool) == [(n, _RF) for n in ("G-2026-12-05", "G-2026-12-09", "G-2026-12-21")]

    after = await chat.press(f"res_card_{quote}")
    assert "Gastos del embarque (3)" in _text(after, "RS-001")
    chat.at(results_db.NOW)
    month = await chat.press(_button(after, "Mes"))
    before = await chat.press(_button(month, "Mes anterior"))
    assert "noviembre 2026" in _text(before, "RS-020")
    again = await chat.press(_button(before, "Mes anterior"))
    assert "octubre 2026" in _text(again, "RS-020")
    assert "RK-2026-013" in _text(await chat.press(_button(again, "Embarques")), "RS-010")


async def test_a_press_after_the_data_changed_does_nothing_and_says_so(db_pool: Pool, tmp_path: Path) -> None:
    """R-W7, RS-018: a gasto cancelled or taken by another container between list and press stays as it is."""
    await rs001(db_pool)
    async with db_pool.connection() as conn:
        await results_db.gasto(conn, 20, "200")
        await results_db.gasto(conn, 21, "210")
        other = await results_db.sale(conn, "RK-2026-014", "1000")
    chat = chat_for(db_pool, tmp_path, CHANNELS[0])
    offered = await chat.press(f"res_add_{await _quote_id(db_pool)}")
    cancelled, taken = _button(offered, "1"), _button(offered, "2")
    async with db_pool.connection() as conn:
        await conn.execute(
            "UPDATE expenses_expenses SET state = 'cancelled', cancelled_at = now() "
            "WHERE number = 'G-2026-12-21'"
        )
        await conn.execute(
            "INSERT INTO expenses_containers (expense_id, container_id, container_number, linked_by) "
            "SELECT id, %s, 'RK-2026-014', 'yo' FROM expenses_expenses WHERE number = 'G-2026-12-20'",
            (other,),
        )

    for press in (cancelled, taken):
        replies = await chat.press(press)
        assert replies.texts_with("RS-018")
        assert replies.texts_with("RS-004")

    assert await _links(db_pool) == [
        *[(n, _RF) for n in ("G-2026-12-04", "G-2026-12-05", "G-2026-12-09")],
        ("G-2026-12-20", "RK-2026-014"),
    ]


@pytest.mark.parametrize("button", ["res_link_{q}_{e}", "res_unlink_{q}_{e}", "res_add_{q}", "res_costs_{q}"])
async def test_another_admin_pressing_a_container_button_changes_nothing(
    db_pool: Pool, tmp_path: Path, button: str
) -> None:
    """R-W2: a button of an old owner message, pressed by another admin, is refused and writes nothing."""
    await rs001(db_pool)
    async with db_pool.connection() as conn:
        loose = await results_db.gasto(conn, 20, "200")
    chat = chat_for(db_pool, tmp_path, CHANNELS[0], sender=SENDER)
    await chat.ready()
    async with db_pool.connection() as conn:
        await store.grant(conn, SENDER, "admin", OWNER, await store.db_now(conn))
    before = await _links(db_pool)

    replies = await chat.press(button.format(q=await _quote_id(db_pool), e=loose))

    assert replies.texts_with("RS-009")
    assert not [sent for sent in replies if (sent.rule_id or "") in ("RS-004", "RS-005", "RS-018")]
    assert await _links(db_pool) == before


async def test_a_rate_typed_by_another_admin_is_never_kept(db_pool: Pool, tmp_path: Path) -> None:
    """R-W2, R-W13: a number sent by someone who cannot see results is not the owner's answer."""
    async with db_pool.connection() as conn:
        await results_db.sale(conn, _RF, "15400", results_db.Terms(rate=None))
    owner = chat_for(db_pool, tmp_path, CHANNELS[0])
    assert (await owner.send("/resultados")).texts_with("RS-003")
    admin = chat_for(db_pool, tmp_path, CHANNELS[0], sender=SENDER)
    await admin.ready()
    async with db_pool.connection() as conn:
        await store.grant(conn, SENDER, "admin", OWNER, await store.db_now(conn))

    replies = await admin.send("3.5")

    assert not replies.texts_with("RS-001")
    async with db_pool.connection() as conn:
        cur = await conn.execute("SELECT rate FROM results_rates")
        assert await cur.fetchall() == []
    assert (await owner.send("3.5")).texts_with("RS-001")
    async with db_pool.connection() as conn:
        cur = await conn.execute("SELECT rate FROM results_rates")
        assert [row[0] for row in await cur.fetchall()] == [Decimal("3.5")]


@pytest.mark.parametrize(
    "button",
    [
        "res_link_{q}_{e}",
        "res_unlink_{q}_{e}",
        "res_add_{q}",
        "res_drop_{q}",
        "res_costs_{q}",
        "res_card_{q}",
    ],
)
async def test_a_press_on_a_container_cancelled_since_opens_the_home_and_changes_nothing(
    db_pool: Pool, tmp_path: Path, button: str
) -> None:
    """R-W7, RS-011: the quotation was cancelled after the list was shown; no gasto goes in or out of it."""
    await rs001(db_pool)
    async with db_pool.connection() as conn:
        loose = await results_db.gasto(conn, 20, "200")
    chat = chat_for(db_pool, tmp_path, CHANNELS[0])
    quote_id = await _quote_id(db_pool)
    async with db_pool.connection() as conn:
        await conn.execute("UPDATE sales_quotes SET state = 'cancelled', cancelled_at = now()")
    before = await _links(db_pool)

    replies = await chat.press(button.format(q=quote_id, e=loose))

    assert replies.texts_with("RS-011")
    assert not [sent for sent in replies if (sent.rule_id or "") in ("RS-004", "RS-005", "RS-018")]
    assert await _links(db_pool) == before


async def test_an_unlink_press_names_the_container_so_another_one_keeps_its_gasto(
    db_pool: Pool, tmp_path: Path
) -> None:
    """R-W8, RS-018: a stale "Quitar" of one container cannot take a gasto out of another."""
    await rs001(db_pool)
    async with db_pool.connection() as conn:
        other = await results_db.sale(conn, "RK-2026-014", "1000")
        await results_db.gasto(conn, 20, "200")
        await conn.execute(
            "INSERT INTO expenses_containers (expense_id, container_id, container_number, linked_by) "
            "SELECT id, %s, 'RK-2026-014', 'yo' FROM expenses_expenses WHERE number = 'G-2026-12-20'",
            (other,),
        )
        [(gasto_id,)] = await (
            await conn.execute("SELECT id FROM expenses_expenses WHERE number = 'G-2026-12-20'")
        ).fetchall()
    chat = chat_for(db_pool, tmp_path, CHANNELS[0])

    replies = await chat.press(f"res_unlink_{await _quote_id(db_pool)}_{gasto_id}")

    assert replies.texts_with("RS-018")
    assert ("G-2026-12-20", "RK-2026-014") in await _links(db_pool)


@pytest.mark.parametrize(
    "button",
    [
        "res_month_000000",
        "res_month_199912",
        "res_month_200001",
        "res_month_202613",
        "res_month_202600",
        "res_month_999812",
        "res_month_999901",
        "res_month_٢٠٢٦١٢",
        "res_month_20261",
        "res_month_2026120",
        "res_month_" + "9" * 40,
        "res_month_x",
        "res_loose_999812",
        "res_loose_999901",
        "res_loose_202613",
        "res_loose_x",
    ],
)
async def test_a_month_button_with_an_odd_month_answers_a_month_not_a_failure(
    db_pool: Pool, tmp_path: Path, button: str
) -> None:
    """R-W17, R-W16: a month outside the system's years or of the wrong shape is this month or empty."""
    await rs001(db_pool)
    chat = chat_for(db_pool, tmp_path, CHANNELS[0])

    replies = await chat.press(button)

    assert replies.texts_with("RS-020") or replies.texts_with("RS-021")
    assert not replies.texts_with("K-001")


async def test_a_list_page_pressed_after_the_containers_went_opens_the_home(
    db_pool: Pool, tmp_path: Path
) -> None:
    """R-W16, RS-011: a "Más" of a list that has since shrunk shows the home, not an empty list."""
    await rs001(db_pool)
    chat = chat_for(db_pool, tmp_path, CHANNELS[0])

    replies = await chat.press("res_list_6")

    assert replies.texts_with("RS-001")
    assert not replies.texts_with("RS-010")
