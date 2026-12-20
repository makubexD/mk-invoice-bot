"""R-Q14, R-E32, R-E33: the sender's own copy of exports mail, and what it must not disturb."""

from __future__ import annotations

import pytest

from integration import test_exports_mail_screens as screens
from integration import test_exports_mail_send as sending
from integration.catalog_chat import (
    clean_catalog_chat,  # noqa: F401  autouse once imported
)
from integration.exports_chat import (
    clean_exports,  # noqa: F401  autouse once imported
    sent,
)
from integration.purchases_chat import clean_purchases  # noqa: F401  autouse once imported
from integration.test_exports_mail_link import FORWARDER
from integration.test_exports_mail_send import BOSS, COMPANY, Reply
from invoicebot.kernel.shown import address
from invoicebot.modules.exports import letters, mail_out

pytestmark = pytest.mark.asyncio(loop_scope="session")

reply = sending.reply  # its fixture: an operation with its booking thread and its list done
PERSONAL = "owner.personal@example.com"


async def _give_owner_an_email(reply: Reply) -> None:
    async with reply.rig.pool.connection() as conn:
        await conn.execute("UPDATE k_people SET email = %s WHERE profile_id = 'o'", (PERSONAL,))


async def test_a_reply_from_the_senders_copy_is_not_from_outside(reply: Reply) -> None:
    """R-E32, R-Q14: a reply to the company from the sender's personal mailbox is skipped."""
    await _give_owner_an_email(reply)
    await reply.rig.arrives("t1", "Re", sender=PERSONAL, recipients=(COMPANY,))

    await reply.rig.chat.press(reply.open_button)

    text, _ = await reply.screen()
    assert address(FORWARDER) in text
    assert address(PERSONAL) not in text


async def test_the_senders_own_address_is_not_in_a_reply_all(reply: Reply) -> None:
    """R-E32, R-Q14: an address of Personas among the recipients is dropped."""
    await _give_owner_an_email(reply)
    await reply.says(COMPANY, BOSS, PERSONAL.upper())

    await reply.rig.chat.press(reply.open_button)

    text, _ = await reply.screen()
    assert address(BOSS) in text
    assert address(PERSONAL) not in text.lower()


async def test_a_reply_all_carries_the_copy_of_who_pressed(reply: Reply) -> None:
    """R-Q14: the presser's Personas e-mail is in cc of the documents mail."""
    await _give_owner_an_email(reply)
    await reply.says(COMPANY)
    await reply.rig.chat.press(reply.open_button)
    _, buttons = await reply.screen()

    await reply.rig.chat.press(buttons[0])

    [draft] = reply.rig.mail.sent
    assert draft.cc == (PERSONAL,)


async def test_a_load_notice_carries_the_copy_of_who_pressed(reply: Reply) -> None:
    """R-Q14, R-E33: the notice to the contact copies the sender too."""
    await _give_owner_an_email(reply)
    await screens._loading_at(reply, screens.CONTACT)
    await reply.rig.chat.press(f"emb_load_{reply.operation.id}")
    notice = await screens._last(reply, "EM-018")

    await reply.rig.chat.press(screens._ids(notice)[0])

    [draft] = reply.rig.mail.sent
    assert draft.cc == (PERSONAL,)


async def test_a_notice_bounce_naming_only_the_copy_changes_nothing(reply: Reply) -> None:
    """R-E33, R-Q14: only the sender's copy came back, so the contact was told."""
    await _give_owner_an_email(reply)
    record = mail_out.record_of(reply.operation.id, mail_out.NOTICE, 0)
    await screens._hook(reply, mail_out.sent, record)
    assert (await screens._operation(reply)).noticed_at is not None

    await screens._hook(reply, screens._bounced, record, failed_to=(PERSONAL,))

    assert (await screens._operation(reply)).noticed_at is not None
    assert await sent(reply.rig.pool, "EM-079") == []


async def test_a_documents_bounce_naming_only_the_copy_stays_silent(reply: Reply) -> None:
    """R-E32, R-Q14: only the sender's copy came back, so the documents stay sent and no EM-079."""
    await _give_owner_an_email(reply)
    record = mail_out.record_of(reply.operation.id, "documents", letters.stamp(await screens._noted(reply)))
    await screens._hook(reply, mail_out.sent, record)

    await screens._hook(reply, screens._bounced, record, failed_to=(PERSONAL,))

    assert (await screens._noted(reply)).sent_at is not None
    assert await sent(reply.rig.pool, "EM-079") == []


async def test_a_notice_bounce_naming_the_contact_is_offered_again(reply: Reply) -> None:
    """R-E33: a bounce that names someone else than the copy still reopens the notice."""
    await _give_owner_an_email(reply)
    record = mail_out.record_of(reply.operation.id, mail_out.NOTICE, 0)
    await screens._hook(reply, mail_out.sent, record)

    await screens._hook(reply, screens._bounced, record, failed_to=(PERSONAL, screens.CONTACT))

    assert (await screens._operation(reply)).noticed_at is None
