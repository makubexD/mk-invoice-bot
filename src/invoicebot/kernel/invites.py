"""Invite redemption: turn a Telegram ``/start inv-<code>`` into a database person, once (R-K19, E-D011).

Everything runs in the caller's transaction. The invite row's lock (``take_invite``) is what
serializes two taps of one code; a loser re-reads the committed row. Codes are secrets: nothing
here logs or stores one; the webhook logs the outcome.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from psycopg import AsyncConnection

from invoicebot.channels.base import ChannelName, InboundMessage
from invoicebot.channels.telegram.parse import InviteStart
from invoicebot.kernel import store
from invoicebot.kernel.access import areas_for
from invoicebot.kernel.context import KernelServices, fit
from invoicebot.kernel.menu import module_entries
from invoicebot.kernel.people import hash_code
from invoicebot.kernel.registry import AREA_TITLES, Registry, area_list
from invoicebot.pipeline.outgoing import Addressee, queue_message
from invoicebot.store.invoices import touch_window
from invoicebot.store.messages import store_inbound

_TELEGRAM: ChannelName = "telegram"
_ADMIN_MODULE = "admin"
_INVITE_USED = "invite_used"
_WELCOME = "K-007"
_WELCOME_NO_COMMANDS = "K-008"
_CREATOR_NOTICE = "AD-017"
_REFUSAL = "K-003"
#: The only text the stored inbound row keeps of the ``/start``: never the code.
_STORED_START_TEXT = "/start"


@dataclass(frozen=True)
class Redeemed:
    """The invite was taken and ``person`` now exists; the caller commits and keeps them in the senders."""

    person: store.DbPerson


@dataclass(frozen=True)
class Refused:
    """The code is used or expired and this is the first time it was refused: the caller sends ``text``."""

    text: str


async def redeem(
    conn: AsyncConnection[Any], start: InviteStart, *, services: KernelServices, registry: Registry
) -> Redeemed | Refused | None:
    """Redeem the invite ``start`` names for its Telegram sender (R-K19).

    Return ``Redeemed`` for a fresh invite, ``Refused`` the first time a used or expired code is
    presented, and None when the start must be ignored: an address already known, an unknown code, a
    double tap or a redelivery. Does not commit. The new person joins ``services.db_senders`` as
    the last step, so when the commit fails the caller removes ``Redeemed.person`` again.
    """
    sender_id = start.telegram_user_id
    known = await store.person_by_telegram(conn, sender_id)
    if known is not None or services.address_taken(_TELEGRAM, str(sender_id)):
        return None
    code_hash = hash_code(start.code)
    invite = await store.take_invite(conn, code_hash, start.received_at)
    if invite is not None:
        return await _admit(conn, start, invite, code_hash, services, registry)
    return await _refuse_or_ignore(conn, start, code_hash, registry.texts[_REFUSAL])


async def _refuse_or_ignore(
    conn: AsyncConnection[Any], start: InviteStart, code_hash: str, refusal: str
) -> Refused | None:
    """Ignore a double tap of a code this sender just used; else refuse a used or expired code once."""
    used_by = await store.invite_used_by(conn, code_hash)
    if used_by is not None and used_by == await store.person_by_telegram(conn, start.telegram_user_id):
        return None
    refused = await store.refuse_invite_once(conn, code_hash, start.received_at)
    return Refused(refusal) if refused else None


async def _admit(
    conn: AsyncConnection[Any],
    start: InviteStart,
    invite: store.Invite,
    code_hash: str,
    services: KernelServices,
    registry: Registry,
) -> Redeemed:
    """Create the person the taken invite describes, with their areas, audit row and both messages."""
    now = await store.db_now(conn)
    person = await store.add_db_person(
        conn, invite.display_name, telegram_user_id=start.telegram_user_id, now=now
    )
    for area in sorted(invite.areas):
        await store.grant(conn, person.profile_id, area, invite.created_by, now)
    await store.set_invite_user(conn, code_hash, person.profile_id)
    await _store_start(conn, start, person)
    detail = {"areas": sorted(invite.areas)}
    entry = store.AuditEntry(person.profile_id, _ADMIN_MODULE, _INVITE_USED, person.profile_id, detail)
    await store.audit(conn, now, entry)
    await _queue_notices(conn, person, invite, services, registry)
    # Last, so a failure before it leaves the senders untouched and only the commit can follow.
    services.db_senders.add(person)
    return Redeemed(person)


async def _store_start(conn: AsyncConnection[Any], start: InviteStart, person: store.DbPerson) -> None:
    """Keep the ``/start`` as the new person's inbound row, so a redelivery is deduplicated (R-K7)."""
    message = InboundMessage(
        channel=_TELEGRAM,
        external_id=start.external_id,
        profile_id=person.profile_id,
        sender_role="sender",
        text=_STORED_START_TEXT,
        received_at=start.received_at,
    )
    await store_inbound(conn, message)
    await touch_window(conn, message.channel, message.profile_id, message.received_at)


async def _queue_notices(
    conn: AsyncConnection[Any],
    person: store.DbPerson,
    invite: store.Invite,
    services: KernelServices,
    registry: Registry,
) -> None:
    """Queue the welcome (``K-007`` or ``K-008``) to the person and ``AD-017`` to the invite's creator."""
    texts = registry.texts
    welcome_id, welcome = _welcome(texts, person.display_name, invite.areas, registry)
    await queue_message(conn, Addressee(_TELEGRAM, person.profile_id), fit(welcome), rule_id=welcome_id)
    creator = invite.created_by
    heading = AREA_TITLES[_ADMIN_MODULE]
    news = f"{heading}\n{texts[_CREATOR_NOTICE].format(name=person.display_name)}"
    to = Addressee(services.recipient_channel(creator), creator)
    await queue_message(conn, to, fit(news), rule_id=_CREATOR_NOTICE)


def _welcome(
    texts: Mapping[str, str], name: str, areas: frozenset[str], registry: Registry
) -> tuple[str, str]:
    """The welcome's id and text: ``K-007`` with the commands, or ``K-008`` when the areas have none."""
    entries = module_entries(registry, areas_for("sender", areas))
    if not entries:
        return _WELCOME_NO_COMMANDS, texts[_WELCOME_NO_COMMANDS].format(
            name=name, areas=area_list(areas, texts)
        )
    commands = ", ".join("/" + command for command, _ in entries)
    return _WELCOME, texts[_WELCOME].format(name=name, commands=commands)
