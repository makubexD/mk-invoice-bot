"""R-I23, E-D889: a listed sender's mail the mailbox could not verify is asked about once, yes or no."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from integration.inbox_chat import (
    Pool,
    _empty_inbox,  # noqa: F401  autouse
    arrive,
    said,
)
from integration.test_inbox_scan import (
    _clean_capture,  # noqa: F401  autouse
    _press_look_back,
    _Rig,
    _rig,
    _seller,
)
from invoicebot.kernel.files import MediaFile

pytestmark = pytest.mark.asyncio(loop_scope="session")

_QUESTION = "No pude verificar de quién es un correo"


def _unproven(rig: _Rig, thread: str, doc: str = "F001-7", **fields: object) -> str:
    """A PDF mail of the listed sender whose verdict is only ``no_dmarc``."""
    mail = rig.mail.add(
        thread,
        sender=fields.pop("sender", "ventas@proveedor.example"),
        subject=f"Factura {thread}",
        verified=False,
        unproven=fields.pop("unproven", "no_dmarc"),
        attachment_names=(f"{doc}.pdf",),
        **fields,
    )
    rig.mail.files[mail.id] = (MediaFile(f"%PDF-{doc}".encode(), "application/pdf", f"{doc}.pdf"),)
    return mail.id


async def _questions(rig: _Rig) -> list[str]:
    return [n for n in await rig.notices() if _QUESTION in n]


async def _answer(rig: _Rig, yes: bool) -> str:
    row = (await rig.rows("SELECT id FROM inbox_mail WHERE vouch IS NOT NULL ORDER BY id LIMIT 1"))[0][0]
    return str(said(await rig.chat.press(f"bz_vouch_{row}_{'y' if yes else 'n'}")))


async def test_a_listed_senders_unproven_mail_is_asked_once_and_read_only_after_a_yes(
    db_pool: Pool, tmp_path: Path
) -> None:
    """R-I23: nothing is read before the yes; the yes registers that mail; a second tap is stale."""
    rig = await _rig(db_pool, tmp_path)
    _unproven(rig, "t1")

    await rig.scan()
    await rig.scan()

    assert (len(await _questions(rig)), await rig.invoices(), rig.checker.reads) == (1, 0, 0)
    assert "ventas@proveedor․example" in (await _questions(rig))[0]

    assert "voy a leer" in await _answer(rig, True)
    await rig.scan()
    assert (await rig.invoices(), await rig.listed()) == (1, 0)  # a registered mail leaves the list (R-I19)
    assert "ya no está abierta" in await _answer(rig, True)
    assert "ya no está abierta" in await _answer(rig, False)
    assert await rig.invoices() == 1


async def test_a_no_reads_nothing_and_keeps_the_mail_listed(db_pool: Pool, tmp_path: Path) -> None:
    """R-I23: the mail is never read, never asked about again, and stays on the list."""
    rig = await _rig(db_pool, tmp_path)
    _unproven(rig, "t1")
    await rig.scan()

    assert "no lo leo" in await _answer(rig, False)
    await rig.scan()

    assert (rig.checker.reads, await rig.invoices(), await rig.listed(), len(await _questions(rig))) == (
        0,
        0,
        1,
        1,
    )
    assert "ya no está abierta" in await _answer(rig, True)


async def test_unlisted_senders_and_mail_with_evidence_against_it_are_never_asked(
    db_pool: Pool, tmp_path: Path
) -> None:
    """R-I23: an unlisted sender, a failed verdict (no reason code) and a mail with no PDF ask nothing."""
    rig = await _rig(db_pool, tmp_path)
    _unproven(rig, "t1", sender="alguien@desconocido.example")
    _unproven(rig, "t2", unproven="")
    plain = rig.mail.add("t3", sender="ventas@proveedor.example", verified=False, unproven="no_dmarc")
    assert plain.id

    await rig.scan()

    assert (await _questions(rig), await rig.invoices(), rig.checker.reads) == ([], 0, 0)


async def test_at_most_three_questions_wait_at_once(db_pool: Pool, tmp_path: Path) -> None:
    """R-I23: more mails than the cap are kept and listed, unasked."""
    rig = await _rig(db_pool, tmp_path)
    for n in range(5):
        _unproven(rig, f"t{n}", doc=f"F001-{n}")

    await rig.scan()

    assert len(await _questions(rig)) == 3
    assert await rig.listed() == 5


async def test_an_expired_question_is_stale_and_no_longer_counts_toward_the_cap(
    db_pool: Pool, tmp_path: Path
) -> None:
    """R-I23: after 7 days the buttons answer as stale and a new mail can be asked."""
    rig = await _rig(db_pool, tmp_path)
    for n in range(3):
        _unproven(rig, f"t{n}", doc=f"F001-{n}")
    await rig.scan()
    async with db_pool.connection() as conn:
        await conn.execute("UPDATE inbox_mail SET vouch_at = now() - interval '8 days'")

    assert "ya no está abierta" in await _answer(rig, True)
    _unproven(rig, "late", doc="F001-9")
    await rig.scan()

    assert len(await _questions(rig)) == 4


async def test_a_yes_does_not_register_an_invoice_the_sender_did_not_issue(
    db_pool: Pool, tmp_path: Path
) -> None:
    """R-I22 stands: the party that lists the address must be the invoice's issuer."""
    other = "20000000002"
    async with db_pool.connection() as conn:
        await conn.execute("DELETE FROM catalog_parties WHERE ruc = %s", (other,))
    await _seller(db_pool, ruc=other)
    try:
        rig = await _rig(db_pool, tmp_path, seller=False)
        _unproven(rig, "t1")
        await rig.scan()

        await _answer(rig, True)
        await rig.scan()

        assert (await rig.invoices(), await rig.listed()) == (0, 1)
    finally:
        async with db_pool.connection() as conn:
            await conn.execute("DELETE FROM catalog_parties WHERE ruc = %s", (other,))


async def test_a_yes_for_a_sender_no_longer_listed_changes_nothing(db_pool: Pool, tmp_path: Path) -> None:
    """R-I23: the yes is checked again against the catalog when it is pressed."""
    rig = await _rig(db_pool, tmp_path)
    _unproven(rig, "t1")
    await rig.scan()
    async with db_pool.connection() as conn:
        await conn.execute("UPDATE catalog_parties SET hidden_at = now() WHERE ruc = '20000000001'")

    assert "ya no está abierta" in await _answer(rig, True)
    await rig.scan()

    assert (await rig.invoices(), rig.checker.reads) == (0, 0)


async def test_look_back_asks_about_an_unproven_mail_the_watcher_never_saw_and_never_lists_it(
    db_pool: Pool, tmp_path: Path
) -> None:
    """R-I23: the look-back asks too; the yes registers it with the look-back's mail never on the list."""
    await _seller(db_pool)
    rig = _Rig(db_pool, tmp_path)
    old = datetime.now(UTC) - timedelta(days=12)
    _unproven(rig, "old", received=old)
    await rig.start()

    await _press_look_back(rig)

    assert (len(await _questions(rig)), await rig.listed(), await rig.invoices()) == (1, 0, 0)
    await _answer(rig, True)
    await rig.scan()
    assert (await rig.invoices(), await rig.listed()) == (1, 0)


async def test_look_back_judges_kept_mail_from_before_the_verdict_was_stored(
    db_pool: Pool, tmp_path: Path
) -> None:
    """R-I23: a kept mail with no stored verdict has its headers read again by the look-back."""
    rig = await _rig(db_pool, tmp_path)
    _unproven(rig, "t1")
    await arrive(rig.chat)
    async with db_pool.connection() as conn:
        await conn.execute("UPDATE inbox_mail SET unproven = NULL, vouch = NULL, vouch_at = NULL")
        await conn.execute("DELETE FROM outbox")
    assert await _questions(rig) == []

    await _press_look_back(rig)
    await _press_look_back(rig)

    assert len(await _questions(rig)) == 1
    assert (await rig.rows("SELECT unproven FROM inbox_mail"))[0][0] is True


async def test_buttons_of_a_bad_shape_answer_as_stale(db_pool: Pool, tmp_path: Path) -> None:
    """R-I23: a button naming no row, or a choice that is no answer, changes nothing."""
    rig = await _rig(db_pool, tmp_path)
    _unproven(rig, "t1")
    await rig.scan()

    for button_id in ("bz_vouch_9999_y", "bz_vouch_x_y", "bz_vouch_1_z", "bz_vouch_"):
        assert "ya no está abierta" in said(await rig.chat.press(button_id))
    assert (await rig.rows("SELECT count(*) FROM inbox_mail WHERE vouch = 'asked'"))[0][0] == 1


async def test_a_mail_left_unasked_by_the_cap_is_asked_when_room_frees_up(
    db_pool: Pool, tmp_path: Path
) -> None:
    """R-I23: the scan task asks again about unproven mail the cap had left out."""
    rig = await _rig(db_pool, tmp_path)
    for n in range(5):
        _unproven(rig, f"t{n}", doc=f"F001-{n}")
    await rig.scan()
    assert len(await _questions(rig)) == 3

    await _answer(rig, False)
    await rig.scan()
    await rig.scan()

    assert len(await _questions(rig)) == 4


async def test_a_question_whose_mail_was_ignored_no_longer_counts_toward_the_cap(
    db_pool: Pool, tmp_path: Path
) -> None:
    """R-I23: a dead question gives its room back."""
    rig = await _rig(db_pool, tmp_path)
    for n in range(4):
        _unproven(rig, f"t{n}", doc=f"F001-{n}")
    await rig.scan()
    async with db_pool.connection() as conn:
        await conn.execute("UPDATE inbox_mail SET state = 'ignored' WHERE vouch = 'asked'")
    await rig.scan()

    assert len(await _questions(rig)) == 4


async def test_a_yes_after_the_sender_was_ignored_or_the_mail_closed_changes_nothing(
    db_pool: Pool, tmp_path: Path
) -> None:
    """R-I23: the yes is checked again for an ignored sender and a mail the admin already closed."""
    rig = await _rig(db_pool, tmp_path)
    _unproven(rig, "t1")
    await rig.scan()
    async with db_pool.connection() as conn:
        await conn.execute(
            "INSERT INTO inbox_ignored (address, added_by, hides_verified)"
            " VALUES ('ventas@proveedor.example', 'x', false)"
        )
    first = await _answer(rig, True)
    async with db_pool.connection() as conn:
        await conn.execute("DELETE FROM inbox_ignored")
        await conn.execute("UPDATE inbox_mail SET state = 'linked'")
    second = await _answer(rig, True)
    await rig.scan()

    assert ("ya no está abierta" in first, "ya no está abierta" in second) == (True, True)
    assert (await rig.invoices(), rig.checker.reads) == (0, 0)


async def test_an_oversized_mail_is_never_asked_about(db_pool: Pool, tmp_path: Path) -> None:
    """R-I23: a mail too big to read is not offered to the admin."""
    rig = await _rig(db_pool, tmp_path)
    _unproven(rig, "t1", oversized=True)

    await rig.scan()

    assert await _questions(rig) == []


async def test_with_the_switch_off_nothing_is_asked(db_pool: Pool, tmp_path: Path) -> None:
    """R-I23: the question needs ``mail_invoices`` on."""
    rig = await _rig(db_pool, tmp_path, {"mail_invoices": False})
    _unproven(rig, "t1")

    await arrive(rig.chat)

    assert await _questions(rig) == []


async def test_an_unproven_mail_from_a_supplier_kind_address_is_never_asked(
    db_pool: Pool, tmp_path: Path
) -> None:
    """R-I22, E-D891: only a Gastos vendor's address makes the admin be asked about a mail."""
    await _seller(db_pool, kind="supplier")
    rig = await _rig(db_pool, tmp_path, seller=False)
    _unproven(rig, "t1")

    await rig.scan()

    assert (len(await _questions(rig)), await rig.invoices(), rig.checker.reads) == (0, 0, 0)


async def test_a_yes_for_a_sender_whose_party_stopped_being_a_vendor_changes_nothing(
    db_pool: Pool, tmp_path: Path
) -> None:
    """R-I22, E-D891: a vendor turned into a supplier after the question no longer vouches."""
    rig = await _rig(db_pool, tmp_path)
    _unproven(rig, "t1")
    await rig.scan()
    async with db_pool.connection() as conn:
        await conn.execute("UPDATE catalog_parties SET kind = 'supplier' WHERE ruc = '20000000001'")

    assert "ya no está abierta" in await _answer(rig, True)
    await rig.scan()

    assert (await rig.invoices(), rig.checker.reads) == (0, 0)
