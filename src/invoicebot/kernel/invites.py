"""Code redemption: turn a channel's invite code into a database person or a link, once (R-K19, R-K26).

Telegram sends ``/start inv-<code>`` (E-D011); WhatsApp sends ``inv-<code>`` (E-D215).

Everything runs in the caller's transaction. The invite row's lock (``take_invite``) is what
serializes two taps of one code; a loser re-reads the committed row. Codes are secrets: nothing
here logs or stores one; the webhook logs the outcome.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from psycopg import AsyncConnection

from invoicebot.channels.base import ChannelName, InboundMessage
from invoicebot.channels.sender_hash import sender_hash
from invoicebot.channels.telegram.parse import InviteStart
from invoicebot.channels.whatsapp.parse import CodeStart
from invoicebot.kernel import store
from invoicebot.kernel.access import Roles, areas_for
from invoicebot.kernel.context import KernelServices, fit
from invoicebot.kernel.menu import module_entries
from invoicebot.kernel.people import hash_code
from invoicebot.kernel.registry import AREA_TITLES, Registry, area_list
from invoicebot.pipeline.outgoing import Addressee, queue_message
from invoicebot.store.invoices import touch_window
from invoicebot.store.messages import store_inbound
from invoicebot.store.whatsapp_ids import Binding, bind

_TELEGRAM: ChannelName = "telegram"
_WHATSAPP: ChannelName = "whatsapp"
_ADMIN_MODULE = "admin"
_INVITE_USED = "invite_used"
_WHATSAPP_LINKED = "whatsapp_linked"
_WELCOME = "K-007"
_WELCOME_NO_COMMANDS = "K-008"
_CREATOR_NOTICE = "AD-017"
_LINKED_NOTICE = "AD-096"
_REFUSAL = "K-003"
#: Wrong codes a sender may send in 24 hours before the rest are ignored (R-K28).
_MAX_CODE_FAILURES = 5
#: The only text the stored inbound row keeps of the ``/start``: never the code.
_STORED_START_TEXT = "/start"


@dataclass(frozen=True)
class Redeemed:
    """The invite was taken and ``person`` now exists; the caller commits and keeps them in the senders."""

    person: store.DbPerson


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
    sender_key = sender_hash(services.code_key, str(sender_id))
    if await store.code_failures(conn, sender_key) >= _MAX_CODE_FAILURES:
        return None
    code_hash = hash_code(services.code_key, start.code)
    invite = await store.take_invite(conn, code_hash, start.received_at)
    if invite is not None:
        arrival = _Arrival(_TELEGRAM, start.external_id, start.received_at, telegram_user_id=sender_id)
        return await _admit(conn, arrival, invite, code_hash, services, registry)
    await store.add_code_failure(conn, sender_key)
    return await _refuse_or_ignore(conn, start, code_hash, registry.texts[_REFUSAL])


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
    None when the code is unknown, used or expired, or its person left. Does not commit; as
    in ``redeem``, a new person joins ``services.db_senders`` as the last step.
    """
    if await store.code_failures(conn, start.digest) >= _MAX_CODE_FAILURES:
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
    if person is None:
        return None
    now = await store.db_now(conn)
    await bind(conn, binding)
    arrival = _Arrival(_WHATSAPP, start.external_id, start.received_at)
    await _store_start(conn, arrival, person.profile_id)
    detail = {"created_by": link.created_by}
    entry = store.AuditEntry(person.profile_id, _ADMIN_MODULE, _WHATSAPP_LINKED, person.profile_id, detail)
    await store.audit(conn, now, entry)
    granted = await store.granted_areas(conn, person.profile_id, now)
    areas = areas_for(roles.of(person.profile_id), granted)
    await _welcome_person(conn, arrival.channel, person.profile_id, (person.display_name, areas), registry)
    await _tell_creator(conn, link.created_by, (_LINKED_NOTICE, person.display_name), services, registry)
    return Linked(person.profile_id)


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
    entry = store.AuditEntry(person.profile_id, _ADMIN_MODULE, _INVITE_USED, person.profile_id, detail)
    await store.audit(conn, now, entry)
    welcome = (person.display_name, invite.areas)
    await _welcome_person(conn, arrival.channel, person.profile_id, welcome, registry)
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


async def _welcome_person(
    conn: AsyncConnection[Any],
    channel: ChannelName,
    profile_id: str,
    named: tuple[str, frozenset[str]],
    registry: Registry,
) -> None:
    """Queue ``K-007`` or ``K-008`` to the person, on the channel their code came from."""
    name, areas = named
    welcome_id, welcome = _welcome(registry.texts, name, areas, registry)
    await queue_message(conn, Addressee(channel, profile_id), fit(welcome), rule_id=welcome_id)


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
