"""Code redemption: turn a channel's invite code into a database person or a link, once (R-K19, R-K26).

Telegram sends ``/start inv-<code>`` (E-D011); WhatsApp sends ``inv-<code>`` (E-D215).

Everything runs in the caller's transaction. A sender's lock serializes their codes, and the invite
row's lock (``take_invite``) two senders of one code; a loser re-reads the committed row. A code works
only while its maker is active and holds ``admin``. Codes are secrets: nothing here
logs or stores one; the webhook logs the outcome.
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from datetime import datetime
from typing import Any

from psycopg import AsyncConnection

from invoicebot.channels.base import ChannelName, InboundMessage
from invoicebot.channels.sender_hash import sender_hash
from invoicebot.channels.telegram.parse import InviteStart
from invoicebot.channels.whatsapp.parse import CodeStart
from invoicebot.kernel import store
from invoicebot.kernel.access import Roles, areas_for
from invoicebot.kernel.context import KernelServices, fit, queue_welcome
from invoicebot.kernel.people import hash_code, telegram_link_text
from invoicebot.kernel.registry import AREA_TITLES, Registry
from invoicebot.pipeline.outgoing import Addressee, queue_message
from invoicebot.store.invoices import touch_window
from invoicebot.store.messages import store_inbound
from invoicebot.store.whatsapp_ids import Binding, bind

_TELEGRAM: ChannelName = "telegram"
_WHATSAPP: ChannelName = "whatsapp"
_ADMIN_MODULE = "admin"
#: The audit actions of the ``admin`` module written here; Ajustes → Historial names them (R-A40).
INVITE_USED = "invite_used"
WHATSAPP_LINKED = "whatsapp_linked"
TELEGRAM_LINKED = "telegram_linked"
_TELEGRAM_LINKED_NOTICE = "AD-753"
_TELEGRAM_ADDED_NOTICE = "AD-756"
_TAKEN_REFUSAL = "AD-755"
_CREATOR_NOTICE = "AD-017"
_LINKED_NOTICE = "AD-096"
_REFUSAL = "K-003"
#: Wrong codes a sender may send in 24 hours before the rest are ignored (R-K28).
_MAX_CODE_FAILURES = 5
_FAILURES_LOCK = "k_code_failures:"
#: The only text the stored inbound row keeps of the ``/start``: never the code.
_STORED_START_TEXT = "/start"


@dataclass(frozen=True)
class Redeemed:
    """A code was taken and ``person`` has its address; the caller commits and keeps them in the senders.

    ``before`` is who the senders held, when the code added an address to them: put back on a failed commit.
    """

    person: store.DbPerson
    before: store.DbPerson | None = None


@dataclass(frozen=True)
class Linked:
    """A WhatsApp user id was linked to ``profile_id``; the caller commits."""

    profile_id: str


@dataclass(frozen=True)
class Refused:
    """The code is used or expired and this is the first time it was refused: the caller sends ``text``."""

    text: str


@dataclass(frozen=True)
class _Arrival:
    """The message that presented a code, and the address it gives the new person."""

    channel: ChannelName
    external_id: str
    received_at: datetime
    telegram_user_id: int | None = None
    whatsapp: str | None = None
    user_id: str | None = None


async def redeem(
    conn: AsyncConnection[Any],
    start: InviteStart,
    *,
    services: KernelServices,
    registry: Registry,
    roles: Roles,
) -> Redeemed | Refused | None:
    """Redeem the invite ``start`` names for its Telegram sender (R-K19).

    Return ``Redeemed`` for a fresh invite, ``Refused`` the first time a used or expired code is
    presented or its maker lost ``admin``, and None when the start must be ignored: an address already
    known, an unknown code, a double tap or a redelivery. Does not commit. The new person joins
    ``services.db_senders`` as the last step, so when the commit fails the caller puts back
    ``Redeemed.before``, or removes ``Redeemed.person`` when there was none. A Telegram link to a
    person added by number returns ``Redeemed`` too.
    """
    sender_id = start.telegram_user_id
    code_hash = hash_code(services.code_key, start.code)
    link_hash = hash_code(services.code_key, telegram_link_text(start.code))
    known = await store.person_by_telegram(conn, sender_id)
    if known is not None or services.address_taken(_TELEGRAM, str(sender_id)):
        return await _known_sender(conn, start, link_hash, services, registry)
    sender_key = sender_hash(services.code_key, str(sender_id))
    if not await _may_try(conn, sender_key):
        return None
    invite = await store.take_invite(conn, code_hash, start.received_at)
    if invite is None:
        link = await store.take_link_code(conn, link_hash, start.received_at, _TELEGRAM)
        if link is not None:
            return await _link_telegram(conn, start, link, services=services, registry=registry, roles=roles)
        await store.add_code_failure(conn, sender_key)
    elif await _maker_may(conn, roles, invite.created_by):
        arrival = _Arrival(_TELEGRAM, start.external_id, start.received_at, telegram_user_id=sender_id)
        return await _admit(conn, arrival, invite, code_hash, services, registry)
    return await _refuse_or_ignore(conn, start, code_hash, registry.texts[_REFUSAL])


async def _known_sender(
    conn: AsyncConnection[Any],
    start: InviteStart,
    link_hash: str,
    services: KernelServices,
    registry: Registry,
) -> Refused | None:
    """Answer a start from an address that is already known, under the same tries limit (R-K28).

    A live link code is left unused and not counted: they may open it from the right Telegram. A code
    that is not live counts as a failure, so a known sender cannot test codes through the AD-755 answer.
    """
    sender_key = sender_hash(services.code_key, str(start.telegram_user_id))
    if not await _may_try(conn, sender_key):
        return None
    if await store.live_link_code(conn, link_hash, start.received_at, _TELEGRAM):
        return Refused(registry.texts[_TAKEN_REFUSAL])
    await store.add_code_failure(conn, sender_key)
    return None


async def redeem_whatsapp(
    conn: AsyncConnection[Any],
    start: CodeStart,
    *,
    services: KernelServices,
    registry: Registry,
    roles: Roles,
) -> Redeemed | Linked | None:
    """Redeem an invite or a link code an unknown WhatsApp sender sent (R-K26, E-D215).

    A sender without a user id can take an invite with a free number, never a link code (E-D221).
    None when the code is unknown, used or expired, its person left or its maker may no longer
    give it. Does not commit; as
    in ``redeem``, a new person joins ``services.db_senders`` as the last step.
    """
    if not await _may_try(conn, start.digest):
        return None
    number = start.number
    # Held by someone who left: the new person is known by the user id alone, when there is one.
    if number is not None and await store.whatsapp_taken(conn, number):
        number = None
    if number is None and start.user_id is None:
        return None
    code_hash = hash_code(services.code_key, start.code)
    invite = await store.take_invite(conn, code_hash, start.received_at)
    if invite is not None:
        if not await _maker_may(conn, roles, invite.created_by):
            return None
        arrival = _Arrival(
            _WHATSAPP, start.external_id, start.received_at, whatsapp=number, user_id=start.user_id
        )
        return await _admit(conn, arrival, invite, code_hash, services, registry)
    link = None
    if start.user_id is not None:
        link = await store.take_link_code(conn, code_hash, start.received_at)
    if link is None or start.user_id is None:
        await store.add_code_failure(conn, start.digest)
        return None
    binding = Binding(start.user_id, link.profile_id)
    return await _link(conn, start, (binding, link), services=services, registry=registry, roles=roles)


async def may_link_telegram(conn: AsyncConnection[Any], roles: Roles, actor: str, target: str) -> bool:
    """Whether ``actor`` may link a Telegram to ``target`` (E-D747).

    A cover counts for the target and not for the actor. Does not commit.
    """
    if not roles.may_link(actor, target):
        return False
    if actor in (roles.owner_profile, target):
        return True
    now = await store.db_now(conn)
    target_areas = areas_for(roles.of(target), await store.granted_areas(conn, target, now))
    actor_areas = areas_for(roles.of(actor), await store.own_areas(conn, actor))
    return target_areas <= actor_areas


async def _may_try(conn: AsyncConnection[Any], sender_key: str) -> bool:
    """Whether this sender has wrong codes left; locks them, so their codes count one by one (R-K28)."""
    await conn.execute(store.LOCK_SQL, (_FAILURES_LOCK + sender_key,))
    return await store.code_failures(conn, sender_key) < _MAX_CODE_FAILURES


async def _maker_may(conn: AsyncConnection[Any], roles: Roles, maker: str) -> bool:
    """Whether whoever made the code is still here and holds ``admin`` now (R-K19, R-K26)."""
    # Locks the grant first, so a revoke running now is either waited for or waits for this code.
    await conn.execute(store.LOCK_GRANT_SQL, (maker, _ADMIN_MODULE))
    if await store.person_left(conn, maker):
        return False
    granted = await store.granted_areas(conn, maker, await store.db_now(conn))
    return _ADMIN_MODULE in areas_for(roles.of(maker), granted)


async def _link(
    conn: AsyncConnection[Any],
    start: CodeStart,
    taken: tuple[Binding, store.LinkCode],
    *,
    services: KernelServices,
    registry: Registry,
    roles: Roles,
) -> Linked | None:
    """Bind the sender's user id to the code's person, audit it and tell both."""
    binding, link = taken
    people = await store.list_people(conn)
    person = next((p for p in people if p.profile_id == link.profile_id), None)
    if person is None or not (
        roles.may_link(link.created_by, person.profile_id) and await _maker_may(conn, roles, link.created_by)
    ):
        return None
    now = await store.db_now(conn)
    await bind(conn, binding)
    arrival = _Arrival(_WHATSAPP, start.external_id, start.received_at)
    await _store_start(conn, arrival, person.profile_id)
    detail = {"created_by": link.created_by}
    entry = store.AuditEntry(person.profile_id, _ADMIN_MODULE, WHATSAPP_LINKED, person.profile_id, detail)
    await store.audit(conn, now, entry)
    granted = await store.granted_areas(conn, person.profile_id, now)
    areas = areas_for(roles.of(person.profile_id), granted)
    await queue_welcome(
        conn, Addressee(arrival.channel, person.profile_id), person.display_name, areas, registry
    )
    await _tell_creator(conn, link.created_by, (_LINKED_NOTICE, person.display_name), services, registry)
    return Linked(person.profile_id)


async def _link_telegram(
    conn: AsyncConnection[Any],
    start: InviteStart,
    link: store.LinkCode,
    *,
    services: KernelServices,
    registry: Registry,
    roles: Roles,
) -> Redeemed | None:
    """Give the code's person the sender's Telegram, audit it and tell both (R-K36)."""
    if not (
        await _maker_may(conn, roles, link.created_by)
        and await may_link_telegram(conn, roles, link.created_by, link.profile_id)
    ):
        return None
    person = await store.bind_telegram(conn, link.profile_id, start.telegram_user_id)
    if person is None:
        return None
    now = await store.db_now(conn)
    arrival = _Arrival(_TELEGRAM, start.external_id, start.received_at)
    await _store_start(conn, arrival, person.profile_id)
    detail = {"created_by": link.created_by}
    entry = store.AuditEntry(person.profile_id, _ADMIN_MODULE, TELEGRAM_LINKED, person.profile_id, detail)
    await store.audit(conn, now, entry)
    granted = await store.granted_areas(conn, person.profile_id, now)
    areas = areas_for(roles.of(person.profile_id), granted)
    to = Addressee(_TELEGRAM, person.profile_id)
    await queue_welcome(conn, to, person.display_name, areas, registry)
    if person.whatsapp is not None or await store.whatsapp_linked(conn, person.profile_id):
        await queue_message(
            conn,
            Addressee(_WHATSAPP, person.profile_id),
            registry.texts[_TELEGRAM_ADDED_NOTICE],
            rule_id=_TELEGRAM_ADDED_NOTICE,
        )
    notice = (_TELEGRAM_LINKED_NOTICE, person.display_name)
    await _tell_creator(conn, link.created_by, notice, services, registry)
    # Last, as in ``_admit``: only the commit can follow.
    services.db_senders.add(person)
    return Redeemed(person, before=replace(person, telegram_user_id=None))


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
    arrival: _Arrival,
    invite: store.Invite,
    code_hash: str,
    services: KernelServices,
    registry: Registry,
) -> Redeemed:
    """Create the person the taken invite describes, with their areas, audit row and both messages."""
    now = await store.db_now(conn)
    person = await store.add_db_person(
        conn,
        invite.display_name,
        telegram_user_id=arrival.telegram_user_id,
        whatsapp=arrival.whatsapp,
        now=now,
    )
    for area in sorted(invite.areas):
        await store.grant(conn, person.profile_id, area, invite.created_by, now)
    await store.set_invite_user(conn, code_hash, person.profile_id)
    if arrival.user_id is not None:
        await bind(conn, Binding(arrival.user_id, person.profile_id))
    await _store_start(conn, arrival, person.profile_id)
    detail = {"areas": sorted(invite.areas)}
    entry = store.AuditEntry(person.profile_id, _ADMIN_MODULE, INVITE_USED, person.profile_id, detail)
    await store.audit(conn, now, entry)
    welcome = (person.display_name, invite.areas)
    await queue_welcome(conn, Addressee(arrival.channel, person.profile_id), *welcome, registry)
    notice = (_CREATOR_NOTICE, person.display_name)
    await _tell_creator(conn, invite.created_by, notice, services, registry)
    # Last, so a failure before it leaves the senders untouched and only the commit can follow.
    services.db_senders.add(person)
    return Redeemed(person)


async def _store_start(conn: AsyncConnection[Any], arrival: _Arrival, profile_id: str) -> None:
    """Keep the code's message as the person's inbound row, so a redelivery is deduplicated (R-K7)."""
    message = InboundMessage(
        channel=arrival.channel,
        external_id=arrival.external_id,
        profile_id=profile_id,
        sender_role="sender",
        text=_STORED_START_TEXT,
        received_at=arrival.received_at,
    )
    await store_inbound(conn, message)
    await touch_window(conn, message.channel, message.profile_id, message.received_at)


async def _tell_creator(
    conn: AsyncConnection[Any],
    creator: str,
    notice: tuple[str, str],
    services: KernelServices,
    registry: Registry,
) -> None:
    """Queue ``notice`` (its text id and the person's name) to whoever made the code."""
    text_id, name = notice
    heading = AREA_TITLES[_ADMIN_MODULE]
    news = f"{heading}\n{registry.texts[text_id].format(name=name)}"
    to = Addressee(services.recipient_channel(creator), creator)
    await queue_message(conn, to, fit(news), rule_id=text_id)
