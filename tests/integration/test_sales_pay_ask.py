"""Asking for a customer's payment: nothing is saved before "Confirmar" (R-Q40)."""

from __future__ import annotations

from decimal import Decimal
from pathlib import Path

import pytest
from psycopg.types.json import Jsonb

from integration.catalog_chat import (  # noqa: F401  clean_catalog_chat is autouse once imported
    CHANNELS,
    Channel,
    Replies,
    clean_catalog_chat,
)
from integration.expenses_fakes import FakeFolders, FakeSheet
from integration.sales_chat import sales_deps
from integration.sales_pay_chat import (  # noqa: F401  clean_payments is autouse once imported
    PHOTO,
    add_quote,
    ask_payment,
    clean_payments,
    pay_chat,
    rows,
)
from invoicebot.store.db import Pool

pytestmark = pytest.mark.asyncio(loop_scope="session")


async def _stored(pool: Pool) -> int:
    return int((await rows(pool, "SELECT count(*) FROM sales_receipts"))[0][0])


def _button(replies: Replies, title: str) -> str:
    return next(b.id for reply in replies for b in reply.buttons if b.title == title)


def _back(replies: Replies) -> str:
    return _button(replies, "Volver")


async def _reply(pool: Pool, quote: int, *names: str) -> int:
    """A verified customer reply to ``quote`` with one attachment per name."""
    attachments = [{"part": part, "name": name, "file_id": None} for part, name in enumerate(names)]
    async with pool.connection() as conn:
        row = await (
            await conn.execute(
                "INSERT INTO sales_events (quote_id, kind, message_id, attachments, verified) "
                "VALUES (%s, 'reply', %s, %s, true) RETURNING id",
                (quote, f"reply-{quote}", Jsonb(attachments)),
            )
        ).fetchone()
    assert row is not None
    return int(row[0])


@pytest.mark.parametrize("channel", CHANNELS)
async def test_the_steps_end_on_the_card_with_nothing_stored(
    db_pool: Pool, tmp_path: Path, channel: Channel
) -> None:
    """R-Q40: amount, account (the usual one first), a photo, then VE-059; nothing is saved."""
    quote = await add_quote(db_pool, "COT-2027-007")
    chat = pay_chat(db_pool, tmp_path, channel)
    await chat.send("/ventas")
    card = await chat.press(f"ven_open_{quote}")
    assert f"ven_pay_{quote}" in [b.id for b in card[-1].buttons]

    asked = await chat.press(f"ven_pay_{quote}")
    assert asked[-1].rule_id == "VE-054"
    accounts = await chat.send("600")
    assert accounts[-1].rule_id == "VE-055"
    assert [b.title for b in accounts[-1].buttons] == [
        "Banco A Dólares",
        "Banco A Soles",
        "Efectivo",
        "Volver",
    ]
    assert accounts[-1].buttons[0].description == "la habitual"
    evidence = await chat.press(accounts[-1].buttons[0].id)
    assert evidence[-1].rule_id == "VE-057"
    shown = await chat.send_file("voucher.jpg", "image/jpeg", PHOTO)

    assert shown[-1].rule_id == "VE-059"
    assert "USD 600.00" in shown[-1].text
    assert "voucher.jpg" in shown[-1].text
    assert [b.title for b in shown[-1].buttons] == ["Confirmar", "Cambiar fecha", "Cambiar", "Volver"]
    assert await _stored(db_pool) == 0


async def test_cash_asks_for_the_signed_receipt(db_pool: Pool, tmp_path: Path) -> None:
    """R-Q17: cash's evidence is the signed receipt."""
    quote = await add_quote(db_pool, "COT-2027-007")
    chat = pay_chat(db_pool, tmp_path, "telegram")
    await chat.press(f"ven_pay_{quote}")
    accounts = await chat.send("600")

    evidence = await chat.press(next(b.id for b in accounts[-1].buttons if b.title == "Efectivo"))

    assert evidence[-1].rule_id == "VE-058"


async def test_another_currency_asks_what_arrived_in_the_account(db_pool: Pool, tmp_path: Path) -> None:
    """R-Q40: VE-056, and both amounts on the card."""
    quote = await add_quote(db_pool, "COT-2027-007")
    chat = pay_chat(db_pool, tmp_path, "telegram")
    await chat.press(f"ven_pay_{quote}")
    accounts = await chat.send("100")
    asked = await chat.press(next(b.id for b in accounts[-1].buttons if b.id.endswith("_pen")))
    assert asked[-1].rule_id == "VE-056"

    await chat.send("375.50")
    shown = await chat.send_file("voucher.pdf", "application/pdf", PHOTO)

    assert "USD 100.00 (S/ 375.50)" in shown[-1].text


async def test_a_bad_account_amount_says_what_to_type(db_pool: Pool, tmp_path: Path) -> None:
    """R-Q40: VE-539 in the account's currency with Volver; the question stays open."""
    quote = await add_quote(db_pool, "COT-2027-007")
    chat = pay_chat(db_pool, tmp_path, "telegram")
    await chat.press(f"ven_pay_{quote}")
    accounts = await chat.send("100")
    await chat.press(next(b.id for b in accounts[-1].buttons if b.id.endswith("_pen")))

    refused = await chat.send("abc")

    assert refused[-1].rule_id == "VE-539"
    assert "PEN" in refused[-1].text
    assert refused[-1].buttons
    assert (await chat.send("375.50"))[-1].rule_id == "VE-057"


async def test_a_euro_quotation_offers_no_cash(db_pool: Pool, tmp_path: Path) -> None:
    """E-D310: the book has soles and dollars only."""
    quote = await add_quote(db_pool, "COT-2027-007", currency="EUR")
    chat = pay_chat(db_pool, tmp_path, "telegram")
    await chat.press(f"ven_pay_{quote}")

    accounts = await chat.send("100")

    assert "Efectivo" not in [b.title for b in accounts[-1].buttons]


@pytest.mark.parametrize("amount", ["", "abc", "-5", "0", "S/ 100", "99999999999"])
async def test_a_bad_amount_is_asked_again(db_pool: Pool, tmp_path: Path, amount: str) -> None:
    """R-Q40: only an amount in the quotation's currency; the reply says what to type and keeps Volver."""
    quote = await add_quote(db_pool, "COT-2027-007")
    chat = pay_chat(db_pool, tmp_path, "telegram")
    await chat.press(f"ven_pay_{quote}")

    replies = await chat.send(amount or " .")

    assert replies[-1].rule_id == "VE-539"
    assert replies[-1].buttons


@pytest.mark.parametrize("channel", CHANNELS)
@pytest.mark.parametrize(("name", "mime"), [("pago.zip", "application/zip"), ("pago.xml", "text/xml")])
async def test_a_file_that_is_no_evidence_is_asked_again(
    db_pool: Pool, tmp_path: Path, channel: Channel, name: str, mime: str
) -> None:
    """R-Q40: VE-078, then a photo is taken."""
    quote = await add_quote(db_pool, "COT-2027-007")
    chat = pay_chat(db_pool, tmp_path, channel)
    await chat.press(f"ven_pay_{quote}")
    accounts = await chat.send("600")
    await chat.press(accounts[-1].buttons[0].id)

    refused = await chat.send_file(name, mime, PHOTO)
    assert refused[-1].rule_id == "VE-078"

    assert (await chat.send_file("voucher.jpg", "image/jpeg", PHOTO))[-1].rule_id == "VE-059"


async def test_the_date_is_changed_and_a_future_one_refused(db_pool: Pool, tmp_path: Path) -> None:
    """R-Q40: "Cambiar fecha" takes a past day; "Cambiar" asks again from the amount."""
    quote = await add_quote(db_pool, "COT-2027-007")
    chat = pay_chat(db_pool, tmp_path, "telegram")
    shown = await ask_payment(chat, quote, "600")

    assert (await chat.press(shown[-1].buttons[1].id))[-1].rule_id == "VE-060"
    assert (await chat.send("01/01/2099"))[-1].rule_id == "VE-060"
    changed = await chat.send("05/01/2026")
    assert "05/01/2026" in changed[-1].text
    assert (await chat.press(changed[-1].buttons[2].id))[-1].rule_id == "VE-054"
    assert await _stored(db_pool) == 0


async def test_leaving_stores_nothing(db_pool: Pool, tmp_path: Path) -> None:
    """R-Q40: nothing is saved before "Confirmar"; the old card's button no longer writes."""
    quote = await add_quote(db_pool, "COT-2027-007")
    chat = pay_chat(db_pool, tmp_path, "telegram")
    shown = await ask_payment(chat, quote, "600")

    await chat.send("/ventas")
    await chat.press(shown[-1].buttons[0].id)

    assert await _stored(db_pool) == 0


async def test_a_cancelled_quotation_takes_no_payment(db_pool: Pool, tmp_path: Path) -> None:
    """R-Q35: every state but "Anulada" offers "Registrar pago"."""
    quote = await add_quote(db_pool, "COT-2027-007", state="cancelled")
    chat = pay_chat(db_pool, tmp_path, "telegram")

    card = await chat.press(f"ven_open_{quote}")

    assert f"ven_pay_{quote}" not in [b.id for b in card[-1].buttons]
    assert (await chat.press(f"ven_pay_{quote}"))[-1].rule_id == "VE-051"


async def test_volver_on_the_amount_shows_the_card(db_pool: Pool, tmp_path: Path) -> None:
    """R-K46: "Volver" on VE-054 shows the card and saves nothing."""
    quote = await add_quote(db_pool, "COT-2027-007")
    chat = pay_chat(db_pool, tmp_path, "telegram")

    asked = await chat.press(f"ven_pay_{quote}")

    assert asked[-1].rule_id == "VE-054"
    assert [b.title for b in asked[-1].buttons] == ["Volver"]
    assert (await chat.press(_back(asked)))[-1].rule_id == "VE-051"
    assert await _stored(db_pool) == 0
    assert await rows(db_pool, "SELECT count(*) FROM k_focus") == [(0,)]


async def test_volver_on_the_correction_amount_shows_the_card(db_pool: Pool, tmp_path: Path) -> None:
    """R-K46: "Volver" on VE-075 shows the card; the receipt keeps its amount."""
    quote = await add_quote(db_pool, "COT-2027-007")
    folders = FakeFolders("root")
    folders.add_top_folder("example-operations-folder-id")
    chat = pay_chat(db_pool, tmp_path, "telegram", deps=sales_deps(folders, FakeSheet()))
    shown = await ask_payment(chat, quote, "600")
    answered = await chat.press(_button(shown, "Confirmar"))

    asked = await chat.press(_button(answered, "Corregir monto"))

    assert asked[-1].rule_id == "VE-075"
    assert [b.title for b in asked[-1].buttons] == ["Volver"]
    assert (await chat.press(_back(asked)))[-1].rule_id == "VE-051"
    assert await rows(db_pool, "SELECT amount FROM sales_receipts") == [(Decimal("600"),)]


async def test_volver_on_the_account_asks_the_amount_again(db_pool: Pool, tmp_path: Path) -> None:
    """R-K46: "Volver" on VE-055 asks VE-054 again, with nothing saved."""
    quote = await add_quote(db_pool, "COT-2027-007")
    chat = pay_chat(db_pool, tmp_path, "telegram")
    await chat.press(f"ven_pay_{quote}")

    accounts = await chat.send("600")

    assert accounts[-1].rule_id == "VE-055"
    assert [b.title for b in accounts[-1].buttons].count("Volver") == 1
    assert (await chat.press(_back(accounts)))[-1].rule_id == "VE-054"
    assert await _stored(db_pool) == 0


async def test_volver_on_the_other_currency_amount_asks_the_account(db_pool: Pool, tmp_path: Path) -> None:
    """R-K46: an account of another currency's "Volver" on VE-056 asks VE-055 again."""
    quote = await add_quote(db_pool, "COT-2027-007")
    chat = pay_chat(db_pool, tmp_path, "telegram")
    await chat.press(f"ven_pay_{quote}")
    accounts = await chat.send("100")

    asked = await chat.press(next(b.id for b in accounts[-1].buttons if b.id.endswith("_pen")))

    assert asked[-1].rule_id == "VE-056"
    assert [b.title for b in asked[-1].buttons] == ["Volver"]
    again = await chat.press(_back(asked))
    assert again[-1].rule_id == "VE-055"
    assert [b.title for b in again[-1].buttons][-1] == "Volver"


async def test_pressing_volver_twice_goes_back_once(db_pool: Pool, tmp_path: Path) -> None:
    """R-K46: a "Volver" pressed twice shows the open question again, going back only once."""
    quote = await add_quote(db_pool, "COT-2027-007")
    chat = pay_chat(db_pool, tmp_path, "telegram")
    await chat.press(f"ven_pay_{quote}")
    accounts = await chat.send("600")
    back = _back(accounts)

    assert (await chat.press(back))[-1].rule_id == "VE-054"
    assert (await chat.press(back))[-1].rule_id == "VE-054"
    assert await _stored(db_pool) == 0


async def test_volver_with_another_modules_focus_shows_the_card(db_pool: Pool, tmp_path: Path) -> None:
    """R-K46: "Volver" while another module holds the focus shows the card and leaves that focus."""
    quote = await add_quote(db_pool, "COT-2027-007")
    chat = pay_chat(db_pool, tmp_path, "telegram")
    await chat.press(f"ven_pay_{quote}")
    accounts = await chat.send("600")
    back = _back(accounts)
    await chat.send("/gastos")
    assert await rows(db_pool, "SELECT module, step FROM k_focus") == [("expenses", "home")]

    card = await chat.press(back)

    assert [r.rule_id for r in card] == ["VE-051"]
    assert await rows(db_pool, "SELECT module, step FROM k_focus") == [("expenses", "home")]
    assert await _stored(db_pool) == 0


async def test_ten_accounts_give_at_most_ten_rows(db_pool: Pool, tmp_path: Path) -> None:
    """R-K46: ten configured accounts still fit in one list with "Volver"."""
    quote = await add_quote(db_pool, "COT-2027-007")
    chat = pay_chat(db_pool, tmp_path, "telegram")
    chat.erp_modules["bank"]["accounts"] = [
        {"code": f"A{n}", "name": f"Banco {n:02d}", "currency": "USD", "sheet_code": f"S{n:02d}"}
        for n in range(1, 11)
    ]
    await chat.press(f"ven_pay_{quote}")

    accounts = await chat.send("600")

    assert accounts[-1].rule_id == "VE-055"
    assert len(accounts[-1].buttons) == 10
    assert accounts[-1].buttons[-1].title == "Volver"
    assert "Efectivo" in [b.title for b in accounts[-1].buttons]


async def test_cambiar_on_the_card_leads_to_an_amount_that_goes_back_to_the_card(
    db_pool: Pool, tmp_path: Path
) -> None:
    """R-K46: "Cambiar" on VE-059 asks VE-054 again; its "Volver" goes to the card."""
    quote = await add_quote(db_pool, "COT-2027-007")
    chat = pay_chat(db_pool, tmp_path, "telegram")
    shown = await ask_payment(chat, quote, "600")

    asked = await chat.press(_button(shown, "Cambiar"))

    assert asked[-1].rule_id == "VE-054"
    assert [b.title for b in asked[-1].buttons] == ["Volver"]
    assert (await chat.press(_back(asked)))[-1].rule_id == "VE-051"
    assert await _stored(db_pool) == 0


async def test_volver_on_the_evidence_asks_the_account(db_pool: Pool, tmp_path: Path) -> None:
    """R-K46: "Volver" on VE-057 asks VE-055 again, with nothing saved."""
    quote = await add_quote(db_pool, "COT-2027-007")
    chat = pay_chat(db_pool, tmp_path, "telegram")
    await chat.press(f"ven_pay_{quote}")
    accounts = await chat.send("600")

    evidence = await chat.press(next(b.id for b in accounts[-1].buttons if b.id.endswith("_usd")))

    assert evidence[-1].rule_id == "VE-057"
    assert [b.title for b in evidence[-1].buttons] == ["Volver"]
    assert (await chat.press(_back(evidence)))[-1].rule_id == "VE-055"
    assert await _stored(db_pool) == 0


async def test_volver_on_the_evidence_after_another_currency_asks_that_amount(
    db_pool: Pool, tmp_path: Path
) -> None:
    """R-K46: "Volver" on VE-057 after VE-056 asks VE-056 again."""
    quote = await add_quote(db_pool, "COT-2027-007")
    chat = pay_chat(db_pool, tmp_path, "telegram")
    await chat.press(f"ven_pay_{quote}")
    accounts = await chat.send("100")
    await chat.press(next(b.id for b in accounts[-1].buttons if b.id.endswith("_pen")))

    evidence = await chat.send("375.50")

    assert evidence[-1].rule_id == "VE-057"
    assert [b.title for b in evidence[-1].buttons] == ["Volver"]
    assert (await chat.press(_back(evidence)))[-1].rule_id == "VE-056"
    assert await _stored(db_pool) == 0


async def test_volver_on_the_refused_file_asks_the_account(db_pool: Pool, tmp_path: Path) -> None:
    """R-K46: "Volver" on VE-078 asks VE-055 again, with nothing saved."""
    quote = await add_quote(db_pool, "COT-2027-007")
    chat = pay_chat(db_pool, tmp_path, "telegram")
    await chat.press(f"ven_pay_{quote}")
    accounts = await chat.send("600")
    await chat.press(next(b.id for b in accounts[-1].buttons if b.id.endswith("_usd")))

    refused = await chat.send_file("pago.zip", "application/zip", PHOTO)

    assert refused[-1].rule_id == "VE-078"
    assert [b.title for b in refused[-1].buttons] == ["Volver"]
    assert (await chat.press(_back(refused)))[-1].rule_id == "VE-055"
    assert await _stored(db_pool) == 0


async def test_volver_on_the_card_asks_the_evidence_again(db_pool: Pool, tmp_path: Path) -> None:
    """R-K46: "Volver" on VE-059 asks the evidence again; sending it returns to the card."""
    quote = await add_quote(db_pool, "COT-2027-007")
    chat = pay_chat(db_pool, tmp_path, "telegram")
    shown = await ask_payment(chat, quote, "600")

    assert shown[-1].rule_id == "VE-059"
    assert [b.title for b in shown[-1].buttons] == ["Confirmar", "Cambiar fecha", "Cambiar", "Volver"]
    back = await chat.press(_back(shown))
    assert back[-1].rule_id == "VE-057"
    assert [b.title for b in back[-1].buttons] == ["Volver"]
    assert (await chat.send_file("voucher.jpg", "image/jpeg", PHOTO))[-1].rule_id == "VE-059"
    assert await _stored(db_pool) == 0


async def test_volver_on_the_card_after_a_reply_file_asks_the_account(db_pool: Pool, tmp_path: Path) -> None:
    """R-K46: with one reply file, "Volver" on VE-059 asks VE-055 without asking for a file."""
    quote = await add_quote(db_pool, "COT-2027-007")
    event = await _reply(db_pool, quote, "voucher.pdf")
    chat = pay_chat(db_pool, tmp_path, "telegram")
    await chat.press(f"ven_rpay_{event}")
    accounts = await chat.send("600")

    shown = await chat.press(next(b.id for b in accounts[-1].buttons if b.id.endswith("_usd")))

    assert shown[-1].rule_id == "VE-059"
    assert "voucher.pdf" in shown[-1].text
    assert (await chat.press(_back(shown)))[-1].rule_id == "VE-055"
    assert await _stored(db_pool) == 0


async def test_volver_on_the_date_shows_the_card(db_pool: Pool, tmp_path: Path) -> None:
    """R-K46: "Volver" on VE-060 shows VE-059 again, with nothing saved."""
    quote = await add_quote(db_pool, "COT-2027-007")
    chat = pay_chat(db_pool, tmp_path, "telegram")
    shown = await ask_payment(chat, quote, "600")

    asked = await chat.press(_button(shown, "Cambiar fecha"))

    assert asked[-1].rule_id == "VE-060"
    assert [b.title for b in asked[-1].buttons] == ["Volver"]
    again = await chat.press(_back(asked))
    assert again[-1].rule_id == "VE-059"
    assert [b.title for b in again[-1].buttons] == ["Confirmar", "Cambiar fecha", "Cambiar", "Volver"]
    assert await _stored(db_pool) == 0


async def test_volver_on_the_card_with_several_reply_files_shows_the_file_list(
    db_pool: Pool, tmp_path: Path
) -> None:
    """R-K46: with several reply files, "Volver" on VE-059 shows VE-068 again."""
    quote = await add_quote(db_pool, "COT-2027-007")
    event = await _reply(db_pool, quote, "voucher.pdf", "recibo.jpg")
    chat = pay_chat(db_pool, tmp_path, "telegram")
    await chat.press(f"ven_rpay_{event}")
    accounts = await chat.send("600")

    listed = await chat.press(next(b.id for b in accounts[-1].buttons if b.id.endswith("_usd")))

    assert listed[-1].rule_id == "VE-068"
    assert [b.title for b in listed[-1].buttons] == ["voucher.pdf", "recibo.jpg", "Volver"]
    shown = await chat.press(next(b.id for b in listed[-1].buttons if b.title == "recibo.jpg"))
    assert shown[-1].rule_id == "VE-059"
    assert "recibo.jpg" in shown[-1].text
    again = await chat.press(_back(shown))
    assert again[-1].rule_id == "VE-068"
    assert [b.title for b in again[-1].buttons] == ["voucher.pdf", "recibo.jpg", "Volver"]
    assert await _stored(db_pool) == 0


async def test_twelve_reply_files_give_ten_rows(db_pool: Pool, tmp_path: Path) -> None:
    """R-K46: twelve reply files fit in one list with "Volver" as its last row."""
    quote = await add_quote(db_pool, "COT-2027-007")
    names = [f"recibo-{n:02d}.jpg" for n in range(12)]
    event = await _reply(db_pool, quote, *names)
    chat = pay_chat(db_pool, tmp_path, "telegram")
    await chat.press(f"ven_rpay_{event}")
    accounts = await chat.send("600")

    listed = await chat.press(next(b.id for b in accounts[-1].buttons if b.id.endswith("_usd")))

    assert listed[-1].rule_id == "VE-068"
    assert len(listed[-1].buttons) == 10
    assert [b.title for b in listed[-1].buttons] == [*names[:9], "Volver"]
    assert await _stored(db_pool) == 0


async def test_nothing_is_written_before_confirmar(db_pool: Pool, tmp_path: Path) -> None:
    """R-K46, R-Q40: going back and forth before "Confirmar" still saves nothing."""
    quote = await add_quote(db_pool, "COT-2027-007")
    folders = FakeFolders("root")
    folders.add_top_folder("example-operations-folder-id")
    chat = pay_chat(db_pool, tmp_path, "telegram", deps=sales_deps(folders, FakeSheet()))
    shown = await ask_payment(chat, quote, "600")

    assert await _stored(db_pool) == 0
    await chat.press(_back(shown))
    again = await chat.send_file("voucher.jpg", "image/jpeg", PHOTO)
    assert await _stored(db_pool) == 0

    done = await chat.press(_button(again, "Confirmar"))

    assert "VE-061" in [r.rule_id for r in done]
    assert await _stored(db_pool) == 1


async def test_an_old_confirmar_shows_the_current_summary(db_pool: Pool, tmp_path: Path) -> None:
    """R-K46: "Confirmar" from before going back and changing the amount saves nothing."""
    quote = await add_quote(db_pool, "COT-2027-007")
    chat = pay_chat(db_pool, tmp_path, "telegram")
    first = await ask_payment(chat, quote, "600")
    evidence = await chat.press(_back(first))
    accounts = await chat.press(_back(evidence))
    assert (await chat.press(_back(accounts)))[-1].rule_id == "VE-054"
    accounts = await chat.send("700")
    evidence = await chat.press(next(b.id for b in accounts[-1].buttons if b.id.endswith("_usd")))
    assert evidence[-1].rule_id == "VE-057"
    shown = await chat.send_file("voucher.jpg", "image/jpeg", PHOTO)
    assert shown[-1].rule_id == "VE-059"
    assert "USD 700.00" in shown[-1].text

    again = await chat.press(_button(first, "Confirmar"))

    assert again[-1].rule_id == "VE-059"
    assert "USD 700.00" in again[-1].text
    assert "USD 600.00" not in again[-1].text
    assert await _stored(db_pool) == 0
