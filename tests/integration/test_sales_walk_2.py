"""A second walk through Ventas with wrong turns at each stage (R-Q21 to R-Q41).

The first message to the cancel and the new version, as a person types and taps: a repeated
message, a stale button, text where a button is expected, a double tap. What the walk proves is
what the DB holds and which rule text answers after each step.
"""

from __future__ import annotations

from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest
import pytest_asyncio

from integration import test_sales_send
from integration.catalog_chat import clean_catalog_chat  # noqa: F401  autouse once imported
from integration.sales_chat import add_category, add_product, sales_chat, sales_deps
from integration.sales_pay_chat import ask_payment, pay_chat
from integration.test_sales_replies import Sent, _button, _replied, _sent
from integration.test_sales_send import Desk, clean  # noqa: F401  clean is autouse once imported
from invoicebot.store.db import Pool

pytestmark = pytest.mark.asyncio(loop_scope="session")


@pytest_asyncio.fixture(loop_scope="session")
async def walked(db_pool: Pool, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Sent:
    """A sent quotation with expenses on, and the mail watch past its first look."""
    monkeypatch.setattr(test_sales_send, "sales_chat", pay_chat)
    return await _sent(db_pool, tmp_path, monkeypatch)


def _ids(replies: Any) -> list[str]:
    return [reply.rule_id for reply in replies]


async def test_draft_walk_with_wrong_turns(db_pool: Pool, tmp_path: Path) -> None:
    """R-Q23, R-Q25, R-Q28, R-Q33: from /ventas to "Enviada" through every wrong turn."""
    desk = Desk(db_pool)
    category = await add_category(db_pool)
    await add_product(db_pool, "Agua Ejemplo 1 L", category)
    for name, mail in (("Uno", "compras@example.com"), ("Dos", "dos@example.com")):
        await desk.sql(
            "INSERT INTO catalog_parties (kind, short_name, currency, country, emails)"
            " VALUES ('customer', %s, 'PEN', 'España', %s)",
            f"Cliente {name} SL",
            [mail],
        )
    chat = sales_chat(db_pool, tmp_path, "telegram", deps=sales_deps(desk.folders, desk.sheet, desk.mail))
    desk.chat = chat

    assert _ids(await chat.send("/ventas")) == ["VE-001"]
    assert _ids(await chat.press("ven_new")) == ["VE-002"]
    assert _ids(await chat.press("ven_new")) == ["VE-002"]
    assert _ids(await chat.send("cliente")) == ["VE-004"]
    assert _ids(await chat.send("1")) == ["VE-005"]
    found = await chat.send("uno")
    assert _ids(found) == ["VE-003"]
    pick = _button(found[-1], "Es este")
    assert _ids(await chat.press(pick)) == ["VE-006"]
    assert await chat.press(pick) == []  # a second tap after the draft exists changes nothing
    assert await desk.sql("SELECT count(*) FROM sales_quotes") == [(1,)]
    assert _ids(await chat.send("zzzz")) == ["VE-008"]
    lines = await chat.send("10 agua ejemplo 1 l")
    assert _ids(lines) == ["VE-007"]
    assert await desk.sql("SELECT count(*) FROM sales_lines") == [(1,)]

    [(quote_id,)] = await desk.sql("SELECT id FROM sales_quotes")
    asked = await chat.press(f"ven_price_{quote_id}")
    assert _ids(asked) == ["VE-028"]
    for wrong in ("abc", "-3", "0"):
        assert _ids(await chat.send(wrong)) == ["VE-028"]  # asked again, nothing priced
        assert await desk.sql("SELECT price FROM sales_lines") == [(None,)]
    priced = await chat.send("2")
    assert _ids(priced) == ["VE-026", "VE-029"]
    assert await chat.send("2") == []  # a typed number on the terms card
    assert await desk.sql("SELECT total FROM sales_versions") == [(Decimal("20.00"),)]

    assert _ids(await chat.press(f"ven_terms_{quote_id}")) == ["VE-030"]
    assert _ids(await chat.send("30 días")) == ["VE-031", "VE-032"]
    assert _ids(await chat.press(f"ven_keep_{quote_id}")) == ["VE-031", "VE-032"]
    assert _ids(await chat.press(f"ven_send_{quote_id}")) == ["VE-038"]
    assert _ids(await chat.press(f"ven_send_{quote_id}")) == [
        "VE-051"
    ]  # R-Q38: a second press shows the card
    assert len(desk.mail.sent) == 1
    assert await desk.sql("SELECT state, current_version FROM sales_quotes") == [("sent", 1)]


async def test_reply_pay_cancel_and_new_version_walk(walked: Sent) -> None:
    """R-Q38, R-Q39, R-Q41, R-Q47: the reply, a payment and Anular with wrong turns."""
    desk, watch = walked
    chat, quote = desk.chat, desk.quote_id
    notice = await _replied(desk, watch)

    assert await chat.send("acepto") == []  # typed where the notice's buttons are
    assert _ids(await chat.press(_button(notice, "Aceptó, sin pago"))) == ["VE-047"]
    assert _ids(await chat.press(_button(notice, "Aceptó, sin pago"))) == ["VE-048"]
    assert await desk.sql("SELECT state, pay_state FROM sales_quotes") == [("accepted", "pending")]

    assert _ids(await chat.press(f"ven_pay_{quote}")) == ["VE-054"]
    assert _ids(await chat.send("mucho")) == ["VE-539"]
    card = await ask_payment(chat, quote, "5", "pen")
    assert _ids(card) == ["VE-059"]
    assert _ids(await chat.press(_button(card[-1], "Cambiar fecha"))) == ["VE-060"]
    assert _ids(await chat.send("ayer-ish")) == ["VE-060"]

    # Anular opens while the date is asked, and Volver leaves the payment card dead.
    assert _ids(await chat.press(f"ven_cancel_{quote}")) == ["VE-081"]
    assert _ids(await chat.press(f"ven_open_{quote}")) == ["VE-051"]
    assert _ids(await chat.press(_button(card[-1], "Confirmar"))) == ["VE-001"]
    assert await desk.sql("SELECT pay_state FROM sales_quotes") == [("pending",)]

    done = await chat.press(_button((await ask_payment(chat, quote, "5", "pen"))[-1], "Confirmar"))
    assert _ids(done)[-1] == "VE-061"
    asked = await chat.press(f"ven_cancel_{quote}")
    assert _ids(asked) == ["VE-082"]
    assert _ids(await chat.press(f"ven_cdo_{quote}")) == ["VE-082"]  # "Solo anular" is stale here
    assert _ids(await chat.press(_button(asked[-1], "Otro"))) == ["VE-069"]
    assert _ids(await chat.send("devuelto por banco")) == ["VE-083"]
    assert await chat.send("otra nota") == []
    assert _ids(await chat.press(_button(asked[-1], "Queda a favor"))) == ["VE-051"]
    assert await desk.sql("SELECT state, pay_state FROM sales_quotes") == [("cancelled", "partial")]
    assert await chat.press(f"ven_newver_{quote}") == []  # a cancelled quotation takes no new version
    assert _ids(await chat.press(f"ven_pay_{quote}")) == ["VE-051"]
    assert _ids(await chat.press(f"ven_cdo_{quote}")) == ["VE-051"]
    assert await desk.sql("SELECT count(*) FROM sales_versions") == [(1,)]


async def test_volver_on_the_customer_list_while_copying_keeps_the_copy(walked: Sent) -> None:
    """R-K46: "Volver" on VE-004 while copying, then picking a customer, still copies the quotation."""
    desk, _ = walked
    await desk.sql(
        "INSERT INTO catalog_parties (kind, short_name, currency, country)"
        " VALUES ('customer', 'Cliente Dos SL', 'PEN', 'España')"
    )
    source = desk.quote_id

    assert _ids(await desk.chat.press(f"ven_copy_{source}")) == ["VE-002"]
    listed = await desk.chat.send("cliente")
    assert _ids(listed) == ["VE-004"]
    assert _button(listed[-1], "Volver").endswith(f"_{source}")
    assert _ids(await desk.chat.press(_button(listed[-1], "Volver"))) == ["VE-002"]
    found = await desk.chat.send("dos")
    assert _ids(found) == ["VE-003"]

    made = await desk.chat.press(_button(found[-1], "Es este"))

    assert _ids(made) == ["VE-094", "VE-029"]
    assert await desk.sql("SELECT count(*) FROM sales_quotes") == [(2,)]
    assert await desk.sql(
        "SELECT p.short_name FROM sales_quotes q JOIN catalog_parties p ON p.id = q.customer_id ORDER BY q.id"
    ) == [("Cliente Uno SL",), ("Cliente Dos SL",)]
    assert await desk.sql("SELECT count(*) FROM sales_lines") == [(2,)]


async def test_new_version_double_tap_after_acceptance(walked: Sent) -> None:
    """R-Q36, R-Q38: "Nueva versión" of an accepted quotation makes one draft; the second tap makes none."""
    desk, watch = walked
    chat, quote = desk.chat, desk.quote_id
    notice = await _replied(desk, watch)
    await chat.press(_button(notice, "Aceptó, sin pago"))

    assert _ids(await chat.press(f"ven_newver_{quote}")) == ["VE-049"]
    assert await chat.press(f"ven_newver_{quote}") == []
    assert await desk.sql("SELECT state, current_version FROM sales_quotes") == [("draft", 2)]
    assert await desk.sql("SELECT count(*) FROM sales_versions") == [(2,)]
    assert _ids(await chat.press(f"ven_card_{quote}")) == ["VE-032"]  # "Volver" shows the new draft's card
    assert _ids(await chat.press(f"ven_send_{quote}")) == ["VE-042"]
    assert await desk.sql("SELECT state FROM sales_quotes") == [("sent",)]
    assert len(desk.mail.sent) == 2
