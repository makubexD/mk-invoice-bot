"""R-E11, R-E13, R-E20, R-E29: what a person types into the exports steps, odd or out of order.

Empty, oversized, wrong-language, repeated and stale input must be refused or ignored in place: the step
stays open, nothing is saved, nothing crashes, nothing is sent twice. Against real Postgres.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from dataclasses import dataclass, replace
from datetime import UTC, datetime, time
from pathlib import Path
from typing import Any

import pytest
import pytest_asyncio

from integration.catalog_chat import (
    OWNER,
    CatalogChat,
    Replies,
    Sent,
    clean_catalog_chat,  # noqa: F401  autouse once imported
)
from integration.expenses_fakes import FakeFolders
from integration.exports_chat import (
    accepted_quote,
    add_branch,
    add_supplier,
    clean_exports,  # noqa: F401  autouse once imported
    exports_chat,
    sent,
)
from integration.mail_rig import FakeMail, clear_mail_tables
from integration.purchases_chat import clean_purchases  # noqa: F401  autouse once imported
from integration.sales_chat import OPERATIONS, sales_deps, with_data_dir
from integration.task_context import task_context
from invoicebot.kernel.mail_send import MailSender, SendPolicy
from invoicebot.kernel.mail_watch import MailWatch
from invoicebot.modules.exports import gate, module, records  # noqa: F401  module registers the screens
from invoicebot.modules.exports.audit import By
from invoicebot.modules.exports.screens import TABLE
from invoicebot.store.db import Pool

pytestmark = pytest.mark.asyncio(loop_scope="session")


def _one(replies: Replies, text_id: str) -> Sent:
    [message] = [reply for reply in replies if reply.rule_id == text_id]
    return message


def _ids(replies: Replies) -> list[str | None]:
    return [reply.rule_id for reply in replies]


async def _operation(pool: Pool) -> records.Operation:
    async with pool.connection() as conn:
        [operation] = await records.open_operations(conn)
    return operation


async def _at_patio(chat: CatalogChat, op: int) -> None:
    places = _one(await chat.press(f"emb_load_{op}"), "EM-008")
    contacts = _one(await chat.press(places.buttons[0].id), "EM-010")
    await chat.press(contacts.buttons[0].id)


async def _confirmed(pool: Pool, tmp_path: Path) -> tuple[CatalogChat, int]:
    """An operation loading at a branch; the chat is at the loading questions."""
    supplier = await add_supplier(pool, "Rosa", "Luis")
    await add_branch(pool, supplier, "Patio")
    chat = exports_chat(pool, tmp_path, "telegram")
    chat.company_anexos = [("0002", "Av. Ejemplo 1")]
    await chat.press(f"emb_ok_{await accepted_quote(pool, 'COT-2027-001')}")
    op = (await _operation(pool)).id
    await _at_patio(chat, op)
    return chat, op


async def _plain_operation(pool: Pool, tmp_path: Path) -> tuple[CatalogChat, int]:
    chat = exports_chat(pool, tmp_path, "telegram")
    await chat.press(f"emb_ok_{await accepted_quote(pool, 'COT-2027-001')}")
    return chat, (await _operation(pool)).id


# --- the loading questions -------------------------------------------------------------------------------

_BAD = {
    "booking": ["", "   ", "ab", "x" * 31, "ñandú-1", "BK#1234"],
    "type": ["", "x" * 31],
    "date": ["", "mañana", "32/01", "1/13", "0/5", "5/0", "12-01", "14/01/2027 10", "1" * 400],
    "hour": ["", "las siete", "24:00", "7:60", "7 pm", "999", "1:2:3"],
    "port": ["", "p" * 61],
}
_COLUMN = {
    "booking": "booking",
    "type": "container_type",
    "date": "load_date",
    "hour": "load_time",
    "port": "destination_port",
}


@pytest.mark.parametrize(
    ("fact", "answer"), [(fact, answer) for fact, answers in _BAD.items() for answer in answers]
)
async def test_a_bad_answer_is_refused_in_place(
    db_pool: Pool, tmp_path: Path, fact: str, answer: str
) -> None:
    """R-E11: empty, blank, oversized, multi-line or foreign text gets EM-066; nothing is saved."""
    chat, op = await _confirmed(db_pool, tmp_path)
    await chat.press(f"emb_edit_{op}_{fact}")

    refused = await chat.send(answer)

    assert _ids(refused) == ["EM-066"]
    assert getattr(await _operation(db_pool), _COLUMN[fact]) is None
    good = {"booking": "abc90000002", "type": "40' HC", "date": "14/01", "hour": "7:30", "port": "Valencia"}
    await chat.send(good[fact])  # the same step is still waiting
    assert getattr(await _operation(db_pool), _COLUMN[fact]) is not None


async def test_the_longest_accepted_answers_are_saved(db_pool: Pool, tmp_path: Path) -> None:
    """R-E11: the limits themselves are inside: a 30-letter booking, a 30-letter type, a 60-letter port."""
    chat, op = await _confirmed(db_pool, tmp_path)
    for fact, answer in (("booking", "a" * 30), ("type", "t" * 30), ("port", "p" * 60), ("hour", "0:00")):
        await chat.press(f"emb_edit_{op}_{fact}")
        await chat.send(answer)

    operation = await _operation(db_pool)
    assert operation.booking == "A" * 30
    assert operation.container_type == "t" * 30
    assert operation.destination_port == "p" * 60
    assert operation.load_time == time(0, 0)


async def test_a_redelivered_answer_changes_nothing_more(db_pool: Pool, tmp_path: Path) -> None:
    """R-E11: a channel retry of the same message is not another answer."""
    chat, op = await _confirmed(db_pool, tmp_path)
    await chat.press(f"emb_edit_{op}_booking")
    await chat.send("abc90000002")
    asked = await chat.redeliver()

    assert asked == []
    assert (await _operation(db_pool)).booking == "ABC90000002"


async def test_a_typed_answer_with_no_step_open_opens_the_home(db_pool: Pool, tmp_path: Path) -> None:
    """R-E7: with nothing asked, a typed text is not an answer to anything."""
    chat, _op = await _plain_operation(db_pool, tmp_path)

    replies = await chat.send("abc90000002")

    assert "EM-066" not in _ids(replies)
    assert "K-001" not in _ids(replies)
    assert (await _operation(db_pool)).booking is None


async def test_stale_buttons_of_a_cancelled_operation_do_nothing(db_pool: Pool, tmp_path: Path) -> None:
    """R-E11: a button or an answer for an operation that is gone changes nothing and ends the step."""
    chat, op = await _confirmed(db_pool, tmp_path)
    await chat.press(f"emb_edit_{op}_booking")
    async with db_pool.connection() as conn:
        await conn.execute("UPDATE exports_operations SET state = 'cancelled'")

    replies = [
        *await chat.send("abc90000002"),
        *await chat.press(f"emb_hc_{op}"),
        *await chat.press(f"emb_usual_{op}"),
        *await chat.press(f"emb_mdate_{op}_20270114_1930"),
        *await chat.press(f"emb_sail_{op}"),
        *await chat.press(f"emb_unit_{op}"),
    ]
    assert "K-001" not in _ids(replies)

    async with db_pool.connection() as conn:
        found = await records.get_operation(conn, op)
    assert found is not None
    assert (found.booking, found.container_type, found.load_time, found.load_date) == (None,) * 4


async def test_a_stale_usual_answer_does_not_overwrite_a_settled_fact(db_pool: Pool, tmp_path: Path) -> None:
    """R-E11: "Contenedor HC" or the usual hour pressed after the question moved on changes nothing."""
    chat, op = await _confirmed(db_pool, tmp_path)
    await chat.send("abc90000002")
    await chat.press(f"emb_typed_{op}_type")
    await chat.send("20' ST")
    async with db_pool.connection() as conn:
        await conn.execute("UPDATE exports_operations SET load_time = '07:30'")

    await chat.press(f"emb_hc_{op}")
    await chat.press(f"emb_usual_{op}")

    found = await _operation(db_pool)
    assert found.container_type == "20' ST"
    assert found.load_time == time(7, 30)


async def test_a_usual_answer_for_a_fact_still_missing_is_saved_without_the_focus(
    db_pool: Pool, tmp_path: Path
) -> None:
    """R-E11: a card answered after the focus timed out still sets the fact nobody has given."""
    chat, op = await _confirmed(db_pool, tmp_path)
    await chat.send("abc90000002")

    await chat.press(f"emb_hc_{op}")

    assert (await _operation(db_pool)).container_type == "40' HC"


@pytest.mark.parametrize(
    "button",
    [
        "emb_nothing_1",
        "emb_hc_abc",
        "emb_hc_",
        "emb_hc_0",
        "emb_mdate_1_notadate",
        "emb_mdate_1_20270114_99",
        "emb_",
        "emb_edit_1_nope",
        "emb_typed_1_nope",
        "emb_mlink_",
        "emb_mlink_x_y",
        "emb_mnew__1",
        "emb_muse_1_2_nope",
    ],
)
async def test_a_malformed_button_opens_the_home_or_nothing(
    db_pool: Pool, tmp_path: Path, button: str
) -> None:
    """R-E7: an unknown screen, an id that is not a number or a bad date is not an error."""
    chat, _op = await _confirmed(db_pool, tmp_path)

    replies = await chat.press(button)

    assert "K-001" not in _ids(replies)
    assert (await _operation(db_pool)).booking is None


async def test_mdate_pressed_twice_sets_the_day_once(db_pool: Pool, tmp_path: Path) -> None:
    """R-E34: "Confirmar" pressed twice sets the day once; the second leaves it as it is."""
    chat, op = await _confirmed(db_pool, tmp_path)

    await chat.press(f"emb_mdate_{op}_20270114_1930")
    await chat.press(f"emb_mdate_{op}_20270114_1930")

    operation = await _operation(db_pool)
    assert operation.load_date is not None
    assert (operation.load_date.isoformat(), operation.load_time) == ("2027-01-14", time(19, 30))


# --- the unit block --------------------------------------------------------------------------------------


async def test_an_oversized_unit_block_reads_only_its_first_lines(db_pool: Pool, tmp_path: Path) -> None:
    """R-E13: a huge paste is read up to a cap; a late line is ignored, no crash."""
    chat, op = await _plain_operation(db_pool, tmp_path)
    await chat.press(f"emb_unit_{op}")
    block = "\n".join(["Contenedor: ABCU1234567"] + ["Nota: x"] * 70 + ["Tara: 3800"])

    await chat.send(block)

    async with db_pool.connection() as conn:
        noted = await records.get_unit(conn, op)
    assert noted is not None
    assert (noted.container, noted.tare_kg) == ("ABCU1234567", None)


async def test_a_unit_block_of_wrong_language_labels_is_asked_again(db_pool: Pool, tmp_path: Path) -> None:
    """R-E13: English labels the parser does not know are no facts; the step stays."""
    chat, op = await _plain_operation(db_pool, tmp_path)
    await chat.press(f"emb_unit_{op}")

    assert _ids(await chat.send("Driver: John\nWeight: 3900")) == ["EM-066"]
    assert _ids(await chat.send("   ")) == ["EM-066"]
    assert "EM-019" in _ids(await chat.send("Tara: 3900"))


async def test_unit_values_past_their_limits_are_dropped_not_saved(db_pool: Pool, tmp_path: Path) -> None:
    """R-E13: a tare of 100 tonnes, a 61-letter driver and a lowercase 2-letter plate are not kept."""
    chat, op = await _plain_operation(db_pool, tmp_path)
    await chat.press(f"emb_unit_{op}")

    await chat.send(f"Tara: 100000\nConductor: {'x' * 61}\nPlaca: AB\nContenedor: ABCU1234567")

    async with db_pool.connection() as conn:
        noted = await records.get_unit(conn, op)
    assert noted is not None
    assert (noted.tare_kg, noted.driver_name, noted.plate_tractor) == (None, None, None)
    assert noted.container == "ABCU1234567"


# --- the guide, the ticket and the sailing ---------------------------------------------------------------


async def test_bad_gross_weights_are_refused(db_pool: Pool, tmp_path: Path) -> None:
    """R-E20: 0, an oversized number, a foreign digit and a decimal are refused; the step stays open."""
    chat, op = await _confirmed(db_pool, tmp_path)
    await chat.press(f"emb_gross_{op}")

    for answer in ("", "0", "99999999999", "٣٠٠٠", "3000.5", "3 000", "mucho"):
        assert _ids(await chat.send(answer)) == ["EM-066"], answer


@pytest.mark.parametrize(
    "answer", ["", "0", "-5", "40001", "99999999999999", "٣٠٠٠", "1,00", "veinte mil", "10 toneladas"]
)
async def test_a_bad_ticket_weight_is_asked_again(db_pool: Pool, tmp_path: Path, answer: str) -> None:
    """R-E21: a weight of nothing, past 40 t or in words gets EM-040 again."""
    chat, op = await _plain_operation(db_pool, tmp_path)
    await chat.press(f"emb_reticket_{op}")

    assert _ids(await chat.send(answer)) == ["EM-040"]


@pytest.mark.parametrize(
    "answer",
    ["", "uno", "A1", "A1 B2 C3 D4", "x" * 61 + " y", "A1\n\n", "ONE; ", "y y"],
)
async def test_bad_typed_seals_are_asked_again(db_pool: Pool, tmp_path: Path, answer: str) -> None:
    """R-E21: fewer than two or more than three seals, or one too long, is not taken."""
    chat, op = await _plain_operation(db_pool, tmp_path)
    await chat.press(f"emb_reticket_{op}")
    await chat.send("25000")

    replies = await chat.send(answer)

    assert _ids(replies) == ["EM-066"]


@pytest.mark.parametrize(
    "answer",
    [
        "",
        "14/01",
        "14/01\nBuque",
        "14/01\nBuque\n10/01",
        "14/01\n" + "b" * 61 + "\n20/01",
        "ayer\nBuque\nhoy",
        "14/01\nBuque\n20/01\nextra",
    ],
)
async def test_a_bad_sailing_is_asked_again(db_pool: Pool, tmp_path: Path, answer: str) -> None:
    """R-E29: not three lines, a vessel over 60, an arrival before the sailing or no dates: EM-060 again."""
    chat, op = await _plain_operation(db_pool, tmp_path)
    sailing_day = datetime(2027, 1, 20, 17, 0, tzinfo=UTC)  # pinned: "10/01" moves a year in July
    chat.at(sailing_day)
    await chat.press(f"emb_sail_{op}")
    chat.at(sailing_day)

    assert _ids(await chat.send(answer)) == ["EM-060"]


async def test_the_sailing_is_saved_once_when_pressed_twice(db_pool: Pool, tmp_path: Path) -> None:
    """R-E29: a second "Zarpó" after the sailing is noted only shows the card."""
    chat, op = await _plain_operation(db_pool, tmp_path)
    sailing_day = datetime(2027, 1, 20, 17, 0, tzinfo=UTC)  # pinned so "14/01" reads as past
    chat.at(sailing_day)
    await chat.press(f"emb_sail_{op}")
    chat.at(sailing_day)
    await chat.send("14/01\nBuque Uno\n20/01")

    again = await chat.press(f"emb_sail_{op}")

    assert "EM-060" not in _ids(again)


# --- the forwarder's mail --------------------------------------------------------------------------------

FORWARDER = "booking@agencia.example"


@dataclass
class _Rig:
    pool: Pool
    chat: CatalogChat
    mail: FakeMail
    watch: MailWatch

    async def operation(self, number: str, booking: str | None = None) -> records.Operation:
        quote_id = await accepted_quote(self.pool, number)
        by = By(OWNER, datetime.now(UTC))
        async with self.pool.connection() as conn:
            operation = await gate.confirm(conn, by, quote_id)
            assert operation is not None
            if booking is not None:
                await records.update_operation(conn, by, operation, {"booking": booking})
        return operation

    async def arrives(self, thread_id: str, subject: str, **fields: Any) -> None:
        self.mail.add(thread_id, subject=subject, **{"sender": FORWARDER, "verified": True, **fields})
        await self.watch.tick()

    async def rows(self, sql: str) -> list[tuple[Any, ...]]:
        async with self.pool.connection() as conn:
            return await (await conn.execute(sql)).fetchall()


@pytest_asyncio.fixture(loop_scope="session")
async def rig(db_pool: Pool, tmp_path: Path) -> AsyncIterator[_Rig]:
    await clear_mail_tables(db_pool)
    chat = exports_chat(db_pool, tmp_path, "telegram")
    chat.erp_modules = {**chat.erp_modules, "exports": {"forwarder_emails": [FORWARDER]}}
    await chat.send("/embarques")
    assert chat._intake is not None  # a message was delivered
    door = chat._intake.front_door
    assert door is not None
    exports = door.registry.by_name("exports")
    assert exports is not None
    assert exports.mail is not None
    task = replace(task_context(db_pool, exports, datetime.now(UTC)), owner=OWNER)
    mail = FakeMail()
    handlers = {"exports": exports.mail}
    watch = MailWatch(
        mail, MailSender(mail, handlers, SendPolicy.everyone()), "company", {"exports": task}, handlers
    )
    await watch.tick()
    yield _Rig(db_pool, chat, mail, watch)
    await clear_mail_tables(db_pool)


async def test_a_mail_with_nothing_in_it_is_asked_about_once(rig: _Rig) -> None:
    """R-E31: no subject and no text still gets one question, and the thread is not asked twice."""
    await rig.operation("COT-2027-001")
    await rig.operation("COT-2027-002")

    await rig.arrives("t1", "")
    await rig.arrives("t1", "", body="   \n\n")

    [question] = await sent(rig.pool, "EM-070")
    assert [b.title for b in question.buttons] == ["COT-2027-001", "COT-2027-002", "Ninguna"]


async def test_more_waiting_operations_than_a_list_holds_are_cut(rig: _Rig) -> None:
    """R-E31: a WhatsApp list has ten rows: nine operations and "Ninguna"."""
    for number in range(1, 13):
        await rig.operation(f"COT-2027-{number:03d}")

    await rig.arrives("t1", "Booking 99887766")

    [question] = await sent(rig.pool, "EM-070")
    assert len(question.buttons) == 10
    assert question.buttons[-1].title == "Ninguna"


async def test_an_oversized_subject_and_body_are_cut_not_fatal(rig: _Rig) -> None:
    """R-E31, R-E34: a megabyte of text is read up to a cap; the subject shows cut to 60.."""
    await rig.operation("COT-2027-001")
    await rig.operation("COT-2027-002")
    body = "linea sin sentido\n" * 50_000

    await rig.arrives("t1", "S" * 5_000, body=body)

    [question] = await sent(rig.pool, "EM-070")
    assert "S" * 60 not in question.text
    assert "S" * 59 + "…" in question.text


async def test_a_mail_in_english_offers_nothing(rig: _Rig) -> None:
    """R-E34: only Spanish loading words are read; an English mail changes nothing and is not an error."""
    operation = await rig.operation("COT-2027-001", "ABC123456")

    await rig.arrives("t1", "Booking ABC123456", body="The cargo will be loaded on 14/01 at 7 pm.")

    assert await sent(rig.pool, "EM-072") == []
    assert await sent(rig.pool, "EM-073") == []
    assert await rig.rows("SELECT operation_id FROM exports_mail") == [(operation.id,)]


async def test_two_operations_named_by_one_mail_are_asked_not_guessed(rig: _Rig) -> None:
    """R-E31: a mail that names two bookings, or one booking two operations share, links nothing."""
    await rig.operation("COT-2027-001", "ABC123456")
    await rig.operation("COT-2027-002", "ABC123456")
    await rig.operation("COT-2027-003", "XYZ987654")

    await rig.arrives("t1", "Booking ABC123456 y XYZ987654")

    assert await rig.rows("SELECT thread_id FROM k_mail_threads") == []
    [question] = await sent(rig.pool, "EM-070")
    assert {b.title for b in question.buttons} == {"COT-2027-001", "COT-2027-002", "COT-2027-003", "Ninguna"}


@pytest.mark.parametrize("state", ["cancelled", "closed"])
async def test_a_later_message_of_a_finished_operation_is_left(rig: _Rig, state: str) -> None:
    """R-E34: once the operation is not open, the thread's messages offer and keep nothing."""
    operation = await rig.operation("COT-2027-001", "ABC123456")
    await rig.arrives("t1", "Booking ABC123456")
    async with rig.pool.connection() as conn:
        await conn.execute("UPDATE exports_operations SET state = %s", (state,))

    await rig.arrives("t1", "Re: Booking ABC123456", body="Cargamos el 14/01 a las 7 pm")

    assert await sent(rig.pool, "EM-072") == []
    assert await rig.rows("SELECT operation_id FROM exports_mail") == [(operation.id,)]


async def test_a_customers_empty_reply_in_the_thread_is_not_a_receipt(rig: _Rig) -> None:
    """R-E35: someone else's mail without files in the operation's thread is ignored."""
    await rig.operation("COT-2027-001", "ABC123456")
    await rig.arrives("t1", "Booking ABC123456")

    await rig.arrives("t1", "Re: Booking ABC123456", sender="otro@cliente.example", body="gracias")

    assert await rig.rows("SELECT kind FROM exports_mail") == [("linked",)]


async def test_a_loading_day_written_twice_in_one_mail_is_offered_once(rig: _Rig) -> None:
    """R-E34: the same day on two lines, and an impossible one, make one offer."""
    await rig.operation("COT-2027-001", "ABC123456")

    await rig.arrives(
        "t1", "Booking ABC123456", body="Carga el 14/01 a las 7 pm\nSe carga el 14/01\nCarga el 31/02"
    )

    assert len(await sent(rig.pool, "EM-072")) == 1


async def test_the_container_confirmed_twice_makes_one_operation(db_pool: Pool, tmp_path: Path) -> None:
    """R-E3: a double tap, or a channel retry, says it is already confirmed and makes nothing more."""
    chat = exports_chat(db_pool, tmp_path, "telegram")
    quote_id = await accepted_quote(db_pool, "COT-2027-001")
    await chat.press(f"emb_ok_{quote_id}")

    second = await chat.press(f"emb_ok_{quote_id}")
    retried = await chat.redeliver()

    assert _ids(second) == ["EM-004"]
    assert _ids(retried) == []
    async with db_pool.connection() as conn:
        assert len(await records.open_operations(conn)) == 1


@pytest.mark.parametrize(
    "button",
    [
        "emb_ok_999999",
        "emb_ok_abc",
        "emb_ok_",
        "emb_later_999999",
        "emb_who_abc",
        "emb_who_999999",
        "emb_pick_x_y",
        "emb_pick_999999_nobody",
    ],
)
async def test_a_confirmation_button_of_nothing_opens_the_home(
    db_pool: Pool, tmp_path: Path, button: str
) -> None:
    """R-E7: a quotation that does not exist, or an id that is not one, is not an error."""
    chat = exports_chat(db_pool, tmp_path, "telegram")

    replies = await chat.press(button)

    assert "EM-004" not in _ids(replies)
    async with db_pool.connection() as conn:
        assert await records.open_operations(conn) == []


# --- files sent in the chat ------------------------------------------------------------------------------

_PDF = b"%PDF-1.4 booking"
_TEN_MB = 10 * 1024 * 1024


async def _file_step(db_pool: Pool, tmp_path: Path) -> tuple[CatalogChat, int]:
    deps = with_data_dir(sales_deps(FakeFolders(OPERATIONS)), tmp_path)
    chat = exports_chat(db_pool, tmp_path, "telegram", deps=deps)
    await chat.press(f"emb_ok_{await accepted_quote(db_pool, 'COT-2027-001')}")
    op = (await _operation(db_pool)).id
    await chat.press(f"emb_kind_{op}_booking")
    return chat, op


async def _filed(pool: Pool, op: int) -> list[str]:
    async with pool.connection() as conn:
        return [file.name for file in await records.files_of(conn, op)]


async def test_text_where_a_file_is_asked_asks_again_and_loses_nothing(db_pool: Pool, tmp_path: Path) -> None:
    """R-E10: a typed text, empty or long, is not a file; the step still takes the file after it."""
    chat, op = await _file_step(db_pool, tmp_path)

    assert _ids(await chat.send("aquí va")) == ["EM-017"]
    assert _ids(await chat.send("x" * 3_000)) == ["EM-017"]
    await chat.send_file("a.pdf", "application/pdf", _PDF)

    assert await _filed(db_pool, op) == ["COT-2027-001_Booking.pdf"]


async def test_an_oversized_file_is_refused_and_the_step_stays(db_pool: Pool, tmp_path: Path) -> None:
    """R-E10: past 10 MB nothing is read or kept; the next file is taken."""
    chat, op = await _file_step(db_pool, tmp_path)

    refused = await chat.send_file("grande.pdf", "application/pdf", _PDF + b"0" * _TEN_MB)

    assert _ids(refused) == ["EM-064"]
    assert await _filed(db_pool, op) == []
    await chat.send_file("a.pdf", "application/pdf", _PDF)
    assert await _filed(db_pool, op) == ["COT-2027-001_Booking.pdf"]


_MADE_UP = ["", "x", "0", "-1", "٣", "9" * 40, "x_y", "1_x", "_", "1_2_3_4_5"]
_AFTER_ID = ["x", "", "-1", "٣", "9" * 40, "1_1_1", "_x"]


def _screen_names() -> list[str]:
    """Every button screen of the module, read from its table."""
    names = sorted(TABLE.screens)
    assert len(names) > 80  # the module's import registered them all
    return names


async def test_every_screen_answers_ids_that_name_nothing_without_failing(
    db_pool: Pool, tmp_path: Path
) -> None:
    """R-E7: no button of any screen, pressed with an id that is nothing, ends in K-001 or changes the day."""
    chat, _op = await _confirmed(db_pool, tmp_path)
    failed = []

    for name in _screen_names():
        for arg in _MADE_UP:
            button = f"emb_{name}_{arg}" if arg else f"emb_{name}"
            if "K-001" in _ids(await chat.press(button)):
                failed.append(button)

    assert failed == []
    assert (await _operation(db_pool)).booking is None


async def test_every_screen_answers_a_real_operation_with_a_bad_second_part_without_failing(
    db_pool: Pool, tmp_path: Path
) -> None:
    """R-E7: the operation is real but what follows its id is not; the answer is words, never K-001."""
    chat, op = await _confirmed(db_pool, tmp_path)
    failed = []

    for name in _screen_names():
        for arg in _AFTER_ID:
            button = f"emb_{name}_{op}_{arg}"
            if "K-001" in _ids(await chat.press(button)):
                failed.append(button)

    assert failed == []


@pytest.mark.parametrize(
    "when",
    [
        "99991231",
        "00010101",
        "20000101",
        "20270114_19:30+05:00",
        "20270114_1930_m",
        "2027-W02-3_0000",
        "20270114_T1930",
        "20270114_193015",
    ],
)
async def test_a_made_up_load_day_or_hour_is_kept_or_refused_and_the_screens_still_open(
    db_pool: Pool, tmp_path: Path, when: str
) -> None:
    """R-E34: an extreme or oddly written day in a button never breaks the card, the list or the reminders."""
    chat, op = await _confirmed(db_pool, tmp_path)

    pressed = await chat.press(f"emb_mdate_{op}_{when}")
    opened = await chat.press(f"emb_open_{op}")
    listed = await chat.send("/embarques")

    for replies in (pressed, opened, listed):
        assert "K-001" not in _ids(replies)
        assert replies
