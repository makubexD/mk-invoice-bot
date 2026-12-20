"""REEMPLAZO: a line priced for a different product, on both channels (R-Q59, E-D289)."""

from __future__ import annotations

from decimal import Decimal
from pathlib import Path

import pytest

from integration.catalog_chat import (  # noqa: F401  clean_catalog_chat is autouse once imported
    CHANNELS,
    CatalogChat,
    Channel,
    Replies,
    clean_catalog_chat,
)
from integration.purchases_chat import (  # noqa: F401  clean_purchases is autouse once imported
    clean_purchases,
    purchases_chat,
)
from integration.test_purchases_prices import _draft, _history, _rows, _versions
from integration.test_purchases_supplier import _press, _seed, _titles
from invoicebot.store.db import Pool

pytestmark = pytest.mark.asyncio(loop_scope="session")

_PRODUCTS = ["Gaseosa A", "Gaseosa B", "Nectar C", "Nectar D"]


async def _offered(chat: CatalogChat, request: int, *answers: str) -> Replies:
    """Type the answers without IGV, then "No dice"; return what saving said."""
    asked = await chat.press(f"com_price_{request}")
    replies = await chat.press(_press(asked, "Sin IGV"))
    for answer in answers:
        replies = await chat.send(answer)
    return await chat.press(_press(replies, "No dice"))


async def _lines(pool: Pool) -> list[tuple[int, int, str]]:
    return await _rows(
        pool,
        "SELECT l.asked_product_id, l.product_id, l.replacement FROM purchases_lines l"
        " JOIN purchases_versions v ON v.id = l.version_id WHERE v.version = 1 ORDER BY l.id",
    )


@pytest.mark.parametrize("channel", CHANNELS)
async def test_a_replacement_is_out_of_the_total_until_accepted(
    db_pool: Pool, tmp_path: Path, channel: Channel
) -> None:
    """R-Q59: CP-022 asks which product, CP-027 shows it, accepting adds it to the total."""
    (alfa,), (soda, _, nectar, _) = await _seed(db_pool, ["Bebidas Alfa"], _PRODUCTS)
    chat = purchases_chat(db_pool, tmp_path, channel)
    request = await _draft(db_pool, await chat.ready(), alfa, [soda])

    asked = await chat.press(f"com_price_{request}")
    await chat.press(_press(asked, "Sin IGV"))
    which = await chat.send("otro")
    assert which[-1].rule_id == "CP-022"
    price = await chat.send("Nectar C")
    assert price[-1].rule_id == "CP-016"
    assert "Nectar C" in price[-1].text
    validity = await chat.send("3")
    saved = await chat.press(_press(validity, "No dice"))

    assert [reply.rule_id for reply in saved[-2:]] == ["CP-017", "CP-027"]
    assert "pediste Gaseosa A" in saved[-1].text
    assert "ofrece Nectar C · S/ 3.00" in saved[-1].text
    assert _titles(saved) == ["Aceptar reemplazo", "Rechazar", "Volver"]
    assert await _versions(db_pool) == [(1, False, Decimal("0.00"), Decimal("0.00"), None, None)]
    assert await _lines(db_pool) == [(soda, nectar, "pending")]
    assert await _history(db_pool) == [(Decimal("3.0000"), False, "typed", None)]
    early = await chat.press(f"com_toorder_{request}")
    assert early[-1].rule_id == "CP-169"  # a total of zero cannot be ordered: the card again

    done = await chat.press(_press(saved, "Aceptar reemplazo"))

    assert [reply.rule_id for reply in done[-2:]] == ["CP-029", "CP-033"]
    assert await _versions(db_pool) == [(1, False, Decimal("30.00"), Decimal("35.40"), None, None)]
    assert await _lines(db_pool) == [(soda, nectar, "accepted")]


async def test_two_replacements_are_asked_one_after_the_other(db_pool: Pool, tmp_path: Path) -> None:
    """R-Q59: a refused line stays out of the total; a second press changes nothing."""
    (alfa,), (soda, cola, nectar, juice) = await _seed(db_pool, ["Bebidas Alfa"], _PRODUCTS)
    chat = purchases_chat(db_pool, tmp_path, "telegram")
    request = await _draft(db_pool, await chat.ready(), alfa, [soda, cola])

    first = await _offered(chat, request, "otro", "Nectar C", "3", "otro", "Nectar D", "4")
    second = await chat.press(_press(first, "Rechazar"))
    assert [reply.rule_id for reply in second[-2:]] == ["CP-030", "CP-027"]
    assert "ofrece Nectar D" in second[-1].text
    done = await chat.press(_press(second, "Aceptar reemplazo"))
    assert [reply.rule_id for reply in done[-2:]] == ["CP-029", "CP-033"]

    again = await chat.press(_press(first, "Aceptar reemplazo"))

    assert again[-1].rule_id == "CP-169"
    assert await _lines(db_pool) == [(soda, nectar, "rejected"), (cola, juice, "accepted")]
    assert await _versions(db_pool) == [(1, False, Decimal("40.00"), Decimal("47.20"), None, None)]


async def test_an_unknown_or_the_same_product(db_pool: Pool, tmp_path: Path) -> None:
    """R-Q59: an unknown name is asked again; naming the asked product is no REEMPLAZO."""
    (alfa,), (soda, *_) = await _seed(db_pool, ["Bebidas Alfa"], _PRODUCTS)
    chat = purchases_chat(db_pool, tmp_path, "telegram")
    request = await _draft(db_pool, await chat.ready(), alfa, [soda])
    asked = await chat.press(f"com_price_{request}")
    await chat.press(_press(asked, "Sin IGV"))
    await chat.send("otro")

    unknown = await chat.send("ladrillo")
    assert unknown[-1].rule_id == "CP-022"
    same = await chat.send("Gaseosa A")
    assert same[-1].rule_id == "CP-016"
    validity = await chat.send("2")
    saved = await chat.press(_press(validity, "No dice"))

    assert [reply.rule_id for reply in saved[-2:]] == ["CP-017", "CP-033"]
    assert await _lines(db_pool) == [(soda, soda, "none")]


async def test_a_near_name_is_picked_from_buttons(db_pool: Pool, tmp_path: Path) -> None:
    """R-Q59: a name that may be several products offers them (R-Q25's search)."""
    (alfa,), (soda, _, nectar, _) = await _seed(db_pool, ["Bebidas Alfa"], _PRODUCTS)
    chat = purchases_chat(db_pool, tmp_path, "telegram")
    request = await _draft(db_pool, await chat.ready(), alfa, [soda])
    asked = await chat.press(f"com_price_{request}")
    await chat.press(_press(asked, "Sin IGV"))
    await chat.send("otro")

    near = await chat.send("Nectar")
    assert near[-1].rule_id == "CP-022"
    price = await chat.press(_press(near, "Nectar C"))
    assert price[-1].rule_id == "CP-016"
    validity = await chat.send("3")
    await chat.press(_press(validity, "No dice"))

    assert await _lines(db_pool) == [(soda, nectar, "pending")]
