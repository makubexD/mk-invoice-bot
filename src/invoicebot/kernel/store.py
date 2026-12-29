"""The kernel stores: people, area grants, the audit trail and chat focus (R-K8, R-K11, R-K13).

Every function takes the caller's connection and never commits: the caller owns the
transaction. Time is passed in as ``now`` (E-D007); ``db_now`` is only for work with no message.
"""

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from psycopg import AsyncConnection
from psycopg.types.json import Jsonb

from invoicebot.channels.base import ChannelName
from invoicebot.kernel.registry import SCREEN_STEP, Focus
from invoicebot.store import whatsapp_ids

#: The ``covers_profile_id`` of a person's own grant (not one held on behalf of another).
OWN_GRANT = ""

UPSERT_CONFIG_PERSON_SQL = """
    INSERT INTO k_people (profile_id, display_name, source, active, created_at)
    VALUES (%s, %s, 'config', true, %s)
    ON CONFLICT (profile_id) DO UPDATE
    SET display_name = EXCLUDED.display_name, active = true
    WHERE k_people.source = 'config'
"""

DEACTIVATE_CONFIG_PEOPLE_SQL = """
    UPDATE k_people
    SET active = false
    WHERE source = 'config' AND NOT (profile_id = ANY(%s))
"""

LIST_PEOPLE_SQL = """
    SELECT profile_id, display_name
    FROM k_people
    WHERE active
    ORDER BY display_name, profile_id
"""

GRANT_SQL = """
    INSERT INTO k_grants (profile_id, area, granted_by, granted_at, ends_at, covers_profile_id)
    VALUES (%s, %s, %s, %s, NULL, %s)
    ON CONFLICT (profile_id, area, covers_profile_id) DO UPDATE
    SET granted_by = EXCLUDED.granted_by, granted_at = EXCLUDED.granted_at, ends_at = NULL
"""

GRANT_NEW_SQL = """
    INSERT INTO k_grants (profile_id, area, granted_by, granted_at, ends_at, covers_profile_id)
    VALUES (%s, %s, %s, %s, NULL, %s)
    ON CONFLICT (profile_id, area, covers_profile_id) DO NOTHING
"""

REVOKE_SQL = """
    DELETE FROM k_grants
    WHERE profile_id = %s AND area = %s AND covers_profile_id = %s
"""

LOCK_GRANT_SQL = "SELECT 1 FROM k_grants WHERE profile_id = %s AND area = %s FOR SHARE"

GRANTED_AREAS_SQL = """
    SELECT DISTINCT area
    FROM k_grants
    WHERE profile_id = %s AND (ends_at IS NULL OR ends_at > %s)
"""

#: Every active person, with whether a grant or a cover still gives them the area.
PEOPLE_WITH_GRANT_SQL = """
    SELECT p.profile_id, EXISTS (
        SELECT 1 FROM k_grants g
        WHERE g.profile_id = p.profile_id AND g.area = %s AND (g.ends_at IS NULL OR g.ends_at > %s)
    )
    FROM k_people p
    WHERE p.active
    ORDER BY p.profile_id
"""

AUDIT_SQL = """
    INSERT INTO k_audit (at, actor_profile_id, module, action, subject, detail)
    VALUES (%s, %s, %s, %s, %s, %s)
"""

AUDIT_DETAILS_SQL = """
    SELECT detail FROM k_audit WHERE module = %s AND action = %s AND subject = %s ORDER BY id
"""

#: The per-sender lock capture takes too, so a module and capture never interleave (R-K7).
#: It must stay the same statement and key as ``pipeline.intake``'s lock.
LOCK_SQL = "SELECT pg_advisory_xact_lock(hashtext(%s))"

GET_FOCUS_SQL = """
    SELECT module, step, state, last_activity_at
    FROM k_focus
    WHERE profile_id = %s
"""

SET_FOCUS_SQL = """
    INSERT INTO k_focus (profile_id, module, step, state, last_activity_at)
    VALUES (%s, %s, %s, %s, %s)
    ON CONFLICT (profile_id) DO UPDATE
    SET module = EXCLUDED.module, step = EXCLUDED.step, state = EXCLUDED.state,
        last_activity_at = EXCLUDED.last_activity_at
"""

CLOSE_FOCUS_SQL = """
    DELETE FROM k_focus
    WHERE profile_id = %s
"""

#: Who has a file question open (one `ask` wrote: it names a `record`, even none) that is due its next
#: warning or the close and is not past the focus timeout (R-K47). Warning n is due n idle gaps after the
#: last activity, the close three; `warned` counts the warnings sent.
QUESTIONS_DUE_SQL = """
    SELECT profile_id
    FROM k_focus
    WHERE (state -> 'k_file') ? 'record'
      AND last_activity_at > now() - make_interval(mins => %(focus)s)
      AND last_activity_at + make_interval(mins => coalesce((state ->> 'k_hold')::int, 0))
          <= now() - make_interval(mins => %(idle)s * (coalesce((state ->> 'k_warned')::int, 0) + 1))
    ORDER BY last_activity_at
"""

#: Who has a module step open (no pending file) that is due its next warning or the close, not past the focus
#: timeout (R-K47). Every module is covered: no step is left out.
IDLE_DUE_SQL = """
    SELECT profile_id, module, step
    FROM k_focus
    WHERE NOT coalesce((state -> 'k_file') ? 'record', false)
      AND step <> 'k_parked' AND NOT state ? 'k_bot'
      AND last_activity_at > now() - make_interval(mins => %(focus)s)
      AND last_activity_at + make_interval(mins => coalesce((state ->> 'k_hold')::int, 0))
          <= now() - make_interval(mins => %(idle)s * (coalesce((state ->> 'k_warned')::int, 0) + 1))
    ORDER BY last_activity_at
"""

#: The screen a person opened and left (R-K47): one row, written by the front door when a module answered
#: with buttons and kept no focus. Only the idle sweep and the two idle buttons read it, never a claim rule.
SET_SCREEN_SQL = """
    INSERT INTO k_screen (profile_id, module, state, last_activity_at)
    VALUES (%s, %s, '{}'::jsonb, %s)
    ON CONFLICT (profile_id) DO UPDATE
    SET module = EXCLUDED.module, state = '{}'::jsonb, last_activity_at = EXCLUDED.last_activity_at
"""

CLEAR_SCREEN_SQL = "DELETE FROM k_screen WHERE profile_id = %s"

GET_SCREEN_SQL = "SELECT module, state, last_activity_at FROM k_screen WHERE profile_id = %s"

#: Who left a screen open that is due its next warning or the close, by the same test as ``IDLE_DUE_SQL``
#: (R-K47). A person with a focus is the focus's: the screen is not counted twice.
SCREEN_DUE_SQL = """
    SELECT profile_id, module
    FROM k_screen
    WHERE NOT EXISTS (SELECT 1 FROM k_focus WHERE k_focus.profile_id = k_screen.profile_id)
      AND last_activity_at > now() - make_interval(mins => %(focus)s)
      AND last_activity_at + make_interval(mins => coalesce((state ->> 'k_hold')::int, 0))
          <= now() - make_interval(mins => %(idle)s * (coalesce((state ->> 'k_warned')::int, 0) + 1))
    ORDER BY last_activity_at
"""

RESTART_SCREEN_CLOCK_SQL = """
    UPDATE k_screen
    SET state = (state - 'k_warned' - 'k_hold') || CASE
            WHEN %(hold)s::int > 0 THEN jsonb_build_object('k_hold', %(hold)s::int) ELSE '{}'::jsonb END,
        last_activity_at = now()
    WHERE profile_id = %(profile)s
"""

MARK_SCREEN_WARNED_SQL = """
    UPDATE k_screen SET state = jsonb_set(state, '{k_warned}', to_jsonb(%s::int)) WHERE profile_id = %s
"""

#: R-K47: "Sigo aquí" starts the clock again; "Necesito más tiempo" does too and holds it for ``%s`` minutes
#: first (the due tests add ``k_hold`` to the stamp, which is never in the future).
RESTART_CLOCK_SQL = """
    UPDATE k_focus
    SET state = (state - 'k_warned' - 'k_hold') || CASE
            WHEN %(hold)s::int > 0 THEN jsonb_build_object('k_hold', %(hold)s::int) ELSE '{}'::jsonb END,
        last_activity_at = now()
    WHERE profile_id = %(profile)s
"""

MARK_IDLE_WARNED_SQL = """
    UPDATE k_focus
    SET state = jsonb_set(state, '{k_warned}', to_jsonb(%s::int))
    WHERE profile_id = %s AND NOT coalesce((state -> 'k_file') ? 'record', false)
"""

MARK_WARNED_SQL = """
    UPDATE k_focus
    SET state = jsonb_set(state, '{k_warned}', to_jsonb(%s::int))
    WHERE profile_id = %s AND (state -> 'k_file') ? 'record'
"""

ADD_DB_PERSON_SQL = """
    INSERT INTO k_people (profile_id, display_name, source, active, created_at, telegram_user_id, whatsapp)
    VALUES ('p-' || nextval('k_person_seq'), %s, 'db', true, %s, %s, %s)
    RETURNING profile_id
"""

DB_PEOPLE_SQL = """
    SELECT profile_id, display_name, telegram_user_id, whatsapp
    FROM k_people
    WHERE source = 'db' AND active
    ORDER BY profile_id
"""

PERSON_BY_TELEGRAM_SQL = "SELECT profile_id FROM k_people WHERE telegram_user_id = %s"

WHATSAPP_TAKEN_SQL = "SELECT 1 FROM k_people WHERE whatsapp = %s"

CREATE_INVITE_SQL = """
    INSERT INTO k_invites (code_hash, display_name, areas, created_by, created_at, expires_at)
    VALUES (%s, %s, %s, %s, %s, %s)
"""

TAKE_INVITE_SQL = """
    UPDATE k_invites
    SET used_at = %(now)s
    WHERE code_hash = %(code_hash)s AND used_at IS NULL AND expires_at > %(now)s
    RETURNING display_name, areas, created_by
"""

INVITE_USED_BY_SQL = "SELECT used_by FROM k_invites WHERE code_hash = %s"

SET_INVITE_USER_SQL = "UPDATE k_invites SET used_by = %s WHERE code_hash = %s"

REFUSE_INVITE_SQL = """
    UPDATE k_invites
    SET refused_at = %(now)s
    WHERE code_hash = %(code_hash)s AND refused_at IS NULL
        AND (used_at IS NOT NULL OR expires_at <= %(now)s)
    RETURNING 1
"""

CREATE_LINK_CODE_SQL = """
    INSERT INTO k_link_codes (code_hash, profile_id, created_by, created_at, expires_at, channel)
    VALUES (%s, %s, %s, %s, %s, %s)
"""

END_LINK_CODES_SQL = """
    UPDATE k_link_codes SET expires_at = %(now)s
    WHERE profile_id = %(profile_id)s AND used_at IS NULL AND expires_at > %(now)s
      AND (%(channel)s::text IS NULL OR channel = %(channel)s)
"""

TAKE_LINK_CODE_SQL = """
    UPDATE k_link_codes
    SET used_at = %(now)s
    WHERE code_hash = %(code_hash)s AND channel = %(channel)s AND used_at IS NULL AND expires_at > %(now)s
    RETURNING profile_id, created_by, channel
"""

LIVE_LINK_CODE_SQL = """
    SELECT 1 FROM k_link_codes
    WHERE code_hash = %(code_hash)s AND channel = %(channel)s AND used_at IS NULL AND expires_at > %(now)s
"""

#: Whether a database person has a Telegram, and a WhatsApp by number, code or learned id (R-K39).
CHANNELS_SQL = """
    SELECT p.telegram_user_id IS NOT NULL,
           p.whatsapp IS NOT NULL
           OR EXISTS (SELECT 1 FROM whatsapp_user_ids u WHERE u.profile_id = p.profile_id)
    FROM k_people p WHERE p.profile_id = %s AND p.source = 'db' AND p.active
"""

#: A used ``telegram`` code is what tells a linked Telegram from an invited one (R-K37).
TELEGRAM_BY_CODE_SQL = """
    SELECT 1 FROM k_link_codes WHERE profile_id = %s AND channel = 'telegram' AND used_at IS NOT NULL
"""

BIND_TELEGRAM_SQL = """
    UPDATE k_people SET telegram_user_id = %s
    WHERE profile_id = %s AND source = 'db' AND active AND telegram_user_id IS NULL
    RETURNING profile_id, display_name, telegram_user_id, whatsapp
"""

UNBIND_TELEGRAM_SQL = """
    UPDATE k_people SET telegram_user_id = NULL
    WHERE profile_id = %s AND source = 'db' AND active AND telegram_user_id IS NOT NULL
    RETURNING profile_id, display_name, telegram_user_id, whatsapp
"""

CODE_FAILURES_SQL = """
    SELECT count(*) FROM k_code_failures WHERE sender_key = %s AND failed_at > now() - interval '24 hours'
"""

PURGE_CODE_FAILURES_SQL = "DELETE FROM k_code_failures WHERE failed_at <= now() - interval '24 hours'"

ADD_CODE_FAILURE_SQL = "INSERT INTO k_code_failures (sender_key) VALUES (%s)"

OWN_AREAS_SQL = """
    SELECT area
    FROM k_grants
    WHERE profile_id = %s AND covers_profile_id = %s
"""

ADD_COVER_SQL = """
    INSERT INTO k_grants (profile_id, area, granted_by, granted_at, ends_at, covers_profile_id)
    VALUES (%s, %s, %s, %s, %s, %s)
    ON CONFLICT (profile_id, area, covers_profile_id) DO UPDATE
    SET granted_by = EXCLUDED.granted_by, granted_at = EXCLUDED.granted_at, ends_at = EXCLUDED.ends_at
"""

COVERS_OF_SQL = """
    SELECT covers_profile_id, area, ends_at
    FROM k_grants
    WHERE profile_id = %s AND covers_profile_id <> %s AND ends_at > %s
    ORDER BY covers_profile_id, area
"""

END_COVER_SQL = """
    UPDATE k_grants
    SET ends_at = %(now)s
    WHERE profile_id = %(holder)s AND covers_profile_id = %(covered)s
        AND (ends_at IS NULL OR ends_at > %(now)s)
"""


async def db_now(conn: AsyncConnection[Any]) -> datetime:
    """Return the database clock, for work that has no message time (startup, the CLI)."""
    cur = await conn.execute("SELECT now()")
    row = await cur.fetchone()
    if row is None:
        raise RuntimeError("SELECT now() returned no row")
    value: datetime = row[0]
    return value


@dataclass(frozen=True)
class Person:
    """An active person of the ERP: a profile id and the name shown in lists."""

    profile_id: str
    display_name: str


@dataclass(frozen=True)
class DbPerson:
    """A person the admin added in the bot, with the one channel address they use (R-K19)."""

    profile_id: str
    display_name: str
    telegram_user_id: int | None
    whatsapp: str | None


@dataclass(frozen=True)
class Invite:
    """An invite: the name and areas the new person gets, and who created it (R-K19)."""

    display_name: str
    areas: frozenset[str]
    created_by: str


@dataclass(frozen=True)
class LinkCode:
    """A code that links a channel address to a person already in the bot (R-K26, R-K36)."""

    profile_id: str
    created_by: str
    channel: str = "whatsapp"


@dataclass(frozen=True)
class Cover:
    """Areas ``holder`` holds on behalf of ``covered`` until ``ends_at`` (R-K20)."""

    holder: str
    covered: str
    areas: frozenset[str]
    ends_at: datetime


@dataclass(frozen=True, slots=True)
class By:
    """Who makes a change, and when."""

    actor: str
    at: datetime


@dataclass(frozen=True)
class AuditEntry:
    """One change to audit: who made it, through which module, what and on whom (R-K13)."""

    actor: str
    module: str
    action: str
    subject: str
    detail: dict[str, Any]


async def sync_config_people(conn: AsyncConnection[Any], people: Mapping[str, str], now: datetime) -> None:
    """Make the config-sourced people match ``people`` (profile id to display name) (R-K2).

    Listed people are upserted active; config people no longer listed turn inactive and
    stay in the table. People added through the database are untouched. Does not commit.
    """
    for profile_id, display_name in people.items():
        await conn.execute(UPSERT_CONFIG_PERSON_SQL, (profile_id, display_name, now))
    await conn.execute(DEACTIVATE_CONFIG_PEOPLE_SQL, (list(people),))


async def set_email(conn: AsyncConnection[Any], profile_id: str, email: str | None) -> str | None:
    """Set or remove (None) the person's e-mail and return the one before (R-A22). Does not commit.

    The row is locked while it is read, so two changes at once each see what they replaced.
    """
    cur = await conn.execute("SELECT email FROM k_people WHERE profile_id = %s FOR UPDATE", (profile_id,))
    row = await cur.fetchone()
    await conn.execute("UPDATE k_people SET email = %s WHERE profile_id = %s", (email, profile_id))
    return None if row is None else row[0]


async def list_people(conn: AsyncConnection[Any]) -> list[Person]:
    """Return the active people ordered by display name (R-K2). Does not commit."""
    cur = await conn.execute(LIST_PEOPLE_SQL)
    return [Person(profile_id=row[0], display_name=row[1]) for row in await cur.fetchall()]


async def lock_active(conn: AsyncConnection[Any], profile_ids: tuple[str, str]) -> bool:
    """Whether both people are still active, held so until the caller commits. Does not commit."""
    cur = await conn.execute(
        "SELECT 1 FROM k_people WHERE profile_id = ANY(%s) AND active FOR SHARE", (list(profile_ids),)
    )
    return len(await cur.fetchall()) == len(set(profile_ids))


async def person_names(conn: AsyncConnection[Any]) -> dict[str, str]:
    """Return everyone's name, removed people too: their records stay theirs (R-K34).

    For saying who did something; ``list_people`` is who is here now. Does not commit.
    """
    cur = await conn.execute("SELECT profile_id, display_name FROM k_people")
    return {str(profile_id): str(name) for profile_id, name in await cur.fetchall()}


async def people_emails(conn: AsyncConnection[Any], *, active_only: bool = False) -> frozenset[str]:
    """Return the e-mail of everyone who has one, lower-cased; ``active_only`` leaves out who left.

    Does not commit.
    """
    cur = await conn.execute(
        "SELECT lower(email) FROM k_people WHERE email IS NOT NULL AND (active OR NOT %s)", (active_only,)
    )
    return frozenset(row[0] for row in await cur.fetchall())


async def grant(conn: AsyncConnection[Any], profile_id: str, area: str, by: str, now: datetime) -> None:
    """Give ``profile_id`` an open grant on ``area``, replacing any existing one (R-K11).

    Does not commit.
    """
    await conn.execute(GRANT_SQL, (profile_id, area, by, now, OWN_GRANT))


async def grant_if_new(
    conn: AsyncConnection[Any], profile_id: str, area: str, by: str, now: datetime
) -> bool:
    """Give an own grant on ``area`` unless one is open; return whether it was new (R-K11).

    An own grant never ends, so a second press changes nothing and the database settles a race.
    Does not commit.
    """
    cur = await conn.execute(GRANT_NEW_SQL, (profile_id, area, by, now, OWN_GRANT))
    return cur.rowcount > 0


async def revoke(conn: AsyncConnection[Any], profile_id: str, area: str) -> bool:
    """Remove the person's own grant on ``area``; return False when there was none (R-K11).

    Does not commit.
    """
    cur = await conn.execute(REVOKE_SQL, (profile_id, area, OWN_GRANT))
    return cur.rowcount > 0


async def person_left(conn: AsyncConnection[Any], profile_id: str) -> bool:
    """Whether ``profile_id`` was deactivated; their grants may still be there (R-K19)."""
    cur = await conn.execute("SELECT 1 FROM k_people WHERE profile_id = %s AND NOT active", (profile_id,))
    return await cur.fetchone() is not None


async def granted_areas(conn: AsyncConnection[Any], profile_id: str, now: datetime) -> frozenset[str]:
    """Return the areas ``profile_id`` holds at ``now``, skipping ended grants (R-K11).

    Does not commit.
    """
    cur = await conn.execute(GRANTED_AREAS_SQL, (profile_id, now))
    return frozenset(row[0] for row in await cur.fetchall())


async def people_with_grant(conn: AsyncConnection[Any], area: str, now: datetime) -> list[tuple[str, bool]]:
    """Return each active profile id and whether it was granted ``area`` at ``now``. Does not commit."""
    cur = await conn.execute(PEOPLE_WITH_GRANT_SQL, (area, now))
    return [(row[0], row[1]) for row in await cur.fetchall()]


#: Postgres's name for the unique constraint on ``k_people.whatsapp`` (migration 0024): the only
#: clash from ``add_db_person`` that means the number is taken.
WHATSAPP_UNIQUE = "k_people_whatsapp_key"


async def add_db_person(
    conn: AsyncConnection[Any],
    display_name: str,
    *,
    telegram_user_id: int | None = None,
    whatsapp: str | None = None,
    now: datetime,
) -> DbPerson:
    """Add an active database person with the next ``p-<n>`` id (R-K19). Does not commit."""
    cur = await conn.execute(ADD_DB_PERSON_SQL, (display_name, now, telegram_user_id, whatsapp))
    row = await cur.fetchone()
    if row is None:
        raise RuntimeError("INSERT INTO k_people returned no row")
    return DbPerson(row[0], display_name, telegram_user_id, whatsapp)


async def db_people(conn: AsyncConnection[Any]) -> list[DbPerson]:
    """Return the active database people ordered by profile id (R-K19). Does not commit."""
    cur = await conn.execute(DB_PEOPLE_SQL)
    return [DbPerson(*row) for row in await cur.fetchall()]


async def person_by_telegram(conn: AsyncConnection[Any], telegram_user_id: int) -> str | None:
    """Return the profile id stored for a Telegram user id, active or not (R-K19). Does not commit."""
    cur = await conn.execute(PERSON_BY_TELEGRAM_SQL, (telegram_user_id,))
    row = await cur.fetchone()
    return None if row is None else str(row[0])


async def whatsapp_taken(conn: AsyncConnection[Any], number: str) -> bool:
    """Return whether a person, active or not, already has this WhatsApp number (R-K19).

    Does not commit.
    """
    cur = await conn.execute(WHATSAPP_TAKEN_SQL, (number,))
    return await cur.fetchone() is not None


async def create_invite(
    conn: AsyncConnection[Any], code_hash: str, invite: Invite, now: datetime, expires_at: datetime
) -> None:
    """Store an open invite under the hash of its code (R-K19). Does not commit."""
    row = (code_hash, invite.display_name, sorted(invite.areas), invite.created_by, now, expires_at)
    await conn.execute(CREATE_INVITE_SQL, row)


async def take_invite(conn: AsyncConnection[Any], code_hash: str, now: datetime) -> Invite | None:
    """Mark an unused, unexpired invite used and return it; None when it cannot be taken (R-K19).

    Does not commit.
    """
    cur = await conn.execute(TAKE_INVITE_SQL, {"now": now, "code_hash": code_hash})
    row = await cur.fetchone()
    return None if row is None else Invite(row[0], frozenset(row[1]), row[2])


async def invite_used_by(conn: AsyncConnection[Any], code_hash: str) -> str | None:
    """Return the profile id that used the invite, or None (R-K19). Does not commit."""
    cur = await conn.execute(INVITE_USED_BY_SQL, (code_hash,))
    row = await cur.fetchone()
    return None if row is None or row[0] is None else str(row[0])


async def set_invite_user(conn: AsyncConnection[Any], code_hash: str, profile_id: str) -> None:
    """Record which person the invite created (R-K19). Does not commit."""
    await conn.execute(SET_INVITE_USER_SQL, (profile_id, code_hash))


async def refuse_invite_once(conn: AsyncConnection[Any], code_hash: str, now: datetime) -> bool:
    """Stamp a used or expired invite as refused; True only the first time (R-K19).

    Does not commit.
    """
    cur = await conn.execute(REFUSE_INVITE_SQL, {"now": now, "code_hash": code_hash})
    return await cur.fetchone() is not None


async def create_link_code(
    conn: AsyncConnection[Any], code_hash: str, link: LinkCode, now: datetime, expires_at: datetime
) -> None:
    """Store the person's one open link code of its channel under its hash (R-K26, R-K29, R-K36).

    Does not commit.
    """
    await end_link_codes(conn, link.profile_id, now, link.channel)
    row = (code_hash, link.profile_id, link.created_by, now, expires_at, link.channel)
    await conn.execute(CREATE_LINK_CODE_SQL, row)


async def end_link_codes(
    conn: AsyncConnection[Any], profile_id: str, now: datetime, channel: str | None = None
) -> None:
    """Expire the person's unused link codes, of one channel or of all (R-K29). Does not commit."""
    await conn.execute(END_LINK_CODES_SQL, {"profile_id": profile_id, "now": now, "channel": channel})


async def take_link_code(
    conn: AsyncConnection[Any], code_hash: str, now: datetime, channel: str = "whatsapp"
) -> LinkCode | None:
    """Mark an unused, unexpired link code of ``channel`` used and return it, else None (R-K26).

    Does not commit.
    """
    params = {"code_hash": code_hash, "now": now, "channel": channel}
    cur = await conn.execute(TAKE_LINK_CODE_SQL, params)
    row = await cur.fetchone()
    return None if row is None else LinkCode(*row)


async def own_areas(conn: AsyncConnection[Any], profile_id: str) -> frozenset[str]:
    """Return the person's own grants, without covers (R-K20). Does not commit."""
    cur = await conn.execute(OWN_AREAS_SQL, (profile_id, OWN_GRANT))
    return frozenset(row[0] for row in await cur.fetchall())


async def add_cover(conn: AsyncConnection[Any], cover: Cover, by: str, now: datetime) -> None:
    """Give ``cover.holder`` the areas of ``cover.covered`` until ``cover.ends_at`` (R-K20).

    An existing row for the same area gets the new end. Does not commit.
    """
    for area in sorted(cover.areas):
        await conn.execute(ADD_COVER_SQL, (cover.holder, area, by, now, cover.ends_at, cover.covered))


async def covers_of(conn: AsyncConnection[Any], holder: str, now: datetime) -> list[Cover]:
    """Return the active covers ``holder`` has, one per covered person, by covered id (R-K20).

    Does not commit.
    """
    cur = await conn.execute(COVERS_OF_SQL, (holder, OWN_GRANT, now))
    by_covered: dict[str, tuple[set[str], datetime]] = {}
    for covered, area, ends_at in await cur.fetchall():
        areas, latest = by_covered.setdefault(covered, (set(), ends_at))
        areas.add(area)
        by_covered[covered] = (areas, max(latest, ends_at))
    return [
        Cover(holder, covered, frozenset(areas), ends_at) for covered, (areas, ends_at) in by_covered.items()
    ]


async def end_cover(conn: AsyncConnection[Any], holder: str, covered: str, now: datetime) -> None:
    """End the pair's active cover rows at ``now``; the rows stay (R-K20). Does not commit."""
    await conn.execute(END_COVER_SQL, {"now": now, "holder": holder, "covered": covered})


async def audit(conn: AsyncConnection[Any], now: datetime, entry: AuditEntry) -> None:
    """Write one audit row for ``entry`` (R-K13).

    Does not commit, so the row lands in the caller's transaction.
    """
    row = (now, entry.actor, entry.module, entry.action, entry.subject, Jsonb(entry.detail))
    await conn.execute(AUDIT_SQL, row)


async def audit_details(
    conn: AsyncConnection[Any], module: str, action: str, subject: str
) -> list[dict[str, Any]]:
    """The ``detail`` of each audit row of ``module``'s ``action`` on ``subject``, oldest first."""
    cur = await conn.execute(AUDIT_DETAILS_SQL, (module, action, subject))
    return [row[0] for row in await cur.fetchall()]


async def get_focus(conn: AsyncConnection[Any], profile_id: str) -> Focus | None:
    """Return the module conversation ``profile_id`` has open, or None (R-K8). Does not commit."""
    cur = await conn.execute(GET_FOCUS_SQL, (profile_id,))
    row = await cur.fetchone()
    if row is None:
        return None
    return Focus(module=row[0], step=row[1], state=row[2], last_activity_at=row[3])


async def set_focus(
    conn: AsyncConnection[Any],
    profile_id: str,
    module: str,
    step: str,
    state: dict[str, Any],
    now: datetime,
) -> None:
    """Open or move the person's one focus row and stamp its activity at ``now`` (R-K8).

    Does not commit.
    """
    await conn.execute(SET_FOCUS_SQL, (profile_id, module, step, Jsonb(state), now))


async def questions_due(conn: AsyncConnection[Any], focus: int, idle: int) -> list[str]:
    """Return who has a file question to warn or close, by the database clock (R-K47). Does not commit.

    The arguments are minutes. A focus older than ``focus`` is not listed: R-K8 has already ended it.
    """
    cur = await conn.execute(QUESTIONS_DUE_SQL, {"focus": focus, "idle": idle})
    return [row[0] for row in await cur.fetchall()]


async def mark_warned(conn: AsyncConnection[Any], profile_id: str, warned: int) -> None:
    """Note on the pending file how many warnings went out; the activity stamp stays (R-K47). No commit."""
    await conn.execute(MARK_WARNED_SQL, (warned, profile_id))


@dataclass(frozen=True)
class IdleFocus:
    """A module step due a warning or the close: whose and where (R-K47)."""

    profile_id: str
    module: str
    step: str


async def idle_due(conn: AsyncConnection[Any], focus: int, idle: int) -> list[IdleFocus]:
    """Return the module steps to warn or close, by the database clock (R-K47). Does not commit.

    The arguments are minutes. A focus older than ``focus`` is not listed: R-K8 has already ended it.
    """
    cur = await conn.execute(IDLE_DUE_SQL, {"focus": focus, "idle": idle})
    return [IdleFocus(*row) for row in await cur.fetchall()]


async def restart_clock(conn: AsyncConnection[Any], profile_id: str, hold_minutes: int) -> None:
    """Restart the person's idle clock now, held ``hold_minutes`` first (0: no hold); no commit (R-K47).

    The person's focus and their open screen each have a clock; the one they have is restarted.
    """
    args = {"hold": hold_minutes, "profile": profile_id}
    await conn.execute(RESTART_CLOCK_SQL, args)
    await conn.execute(RESTART_SCREEN_CLOCK_SQL, args)


async def stamp_screen(conn: AsyncConnection[Any], profile_id: str, module: str, now: datetime) -> None:
    """Note that the person left ``module``'s screen open at ``now``: the clock starts (R-K47). No commit."""
    await conn.execute(SET_SCREEN_SQL, (profile_id, module, now))


async def clear_screen(conn: AsyncConnection[Any], profile_id: str) -> None:
    """Forget the person's open screen; no error when none is open (R-K47). No commit."""
    await conn.execute(CLEAR_SCREEN_SQL, (profile_id,))


async def get_screen(conn: AsyncConnection[Any], profile_id: str) -> Focus | None:
    """Return the person's open screen as a ``Focus`` at the reserved ``SCREEN_STEP``, or None. No commit."""
    cur = await conn.execute(GET_SCREEN_SQL, (profile_id,))
    row = await cur.fetchone()
    if row is None:
        return None
    return Focus(module=row[0], step=SCREEN_STEP, state=row[1], last_activity_at=row[2])


async def screens_due(conn: AsyncConnection[Any], focus: int, idle: int) -> list[IdleFocus]:
    """Return who left a screen open that is due a warning or the close, by the database clock (R-K47).

    The arguments are minutes, as for ``idle_due``. No commit.
    """
    cur = await conn.execute(SCREEN_DUE_SQL, {"focus": focus, "idle": idle})
    return [IdleFocus(row[0], row[1], SCREEN_STEP) for row in await cur.fetchall()]


async def last_inbound_channel(conn: AsyncConnection[Any], profile_id: str) -> ChannelName | None:
    """Return the channel the person last wrote on, or None when nothing is recorded (R-1.10). No commit."""
    cur = await conn.execute(
        "SELECT channel FROM channel_windows WHERE recipient = %s ORDER BY last_inbound_at DESC LIMIT 1",
        (profile_id,),
    )
    row = await cur.fetchone()
    return None if row is None else row[0]


async def mark_idle_warned(conn: AsyncConnection[Any], profile_id: str, warned: int) -> None:
    """Note on the focus or open screen how many warnings went out; the stamp stays (R-K47). No commit."""
    await conn.execute(MARK_IDLE_WARNED_SQL, (warned, profile_id))
    await conn.execute(MARK_SCREEN_WARNED_SQL, (warned, profile_id))


async def close_focus(conn: AsyncConnection[Any], profile_id: str) -> None:
    """Close the person's focus; no error when none is open (R-K8). Does not commit."""
    await conn.execute(CLOSE_FOCUS_SQL, (profile_id,))


async def code_failures(conn: AsyncConnection[Any], sender_key: str) -> int:
    """Return how many codes this sender got wrong in the last 24 hours (R-K28). Does not commit."""
    cur = await conn.execute(CODE_FAILURES_SQL, (sender_key,))
    row = await cur.fetchone()
    return 0 if row is None else int(row[0])


async def add_code_failure(conn: AsyncConnection[Any], sender_key: str) -> None:
    """Record one wrong code and drop the ones too old to count (R-K28). Does not commit."""
    await conn.execute(PURGE_CODE_FAILURES_SQL)
    await conn.execute(ADD_CODE_FAILURE_SQL, (sender_key,))


async def whatsapp_linked(conn: AsyncConnection[Any], profile_id: str) -> bool:
    """Whether a code linked a WhatsApp to the person (R-K29). Does not commit."""
    return await whatsapp_ids.unnumbered_user_id(conn, profile_id) is not None


async def live_link_code(conn: AsyncConnection[Any], code_hash: str, now: datetime, channel: str) -> bool:
    """Whether the code would still link, without using it (E-D687). Does not commit."""
    params = {"code_hash": code_hash, "now": now, "channel": channel}
    cur = await conn.execute(LIVE_LINK_CODE_SQL, params)
    return await cur.fetchone() is not None


async def channels_of(conn: AsyncConnection[Any], profile_id: str) -> tuple[bool, bool] | None:
    """Whether a database person has Telegram and WhatsApp, or None for anyone else (R-K39).

    Does not commit.
    """
    cur = await conn.execute(CHANNELS_SQL, (profile_id,))
    row = await cur.fetchone()
    return None if row is None else (row[0], row[1])


async def telegram_by_code(conn: AsyncConnection[Any], profile_id: str) -> bool:
    """Whether a code linked the person's Telegram (R-K37). Does not commit."""
    cur = await conn.execute(TELEGRAM_BY_CODE_SQL, (profile_id,))
    return await cur.fetchone() is not None


async def bind_telegram(conn: AsyncConnection[Any], profile_id: str, user_id: int) -> DbPerson | None:
    """Give a database person without a Telegram this one (R-K36). Does not commit."""
    cur = await conn.execute(BIND_TELEGRAM_SQL, (user_id, profile_id))
    row = await cur.fetchone()
    return None if row is None else DbPerson(*row)


async def unlink_telegram(conn: AsyncConnection[Any], profile_id: str) -> DbPerson | None:
    """Forget the person's Telegram and end their open Telegram codes (R-K37). Does not commit."""
    cur = await conn.execute(UNBIND_TELEGRAM_SQL, (profile_id,))
    row = await cur.fetchone()
    await end_link_codes(conn, profile_id, await db_now(conn), "telegram")
    return None if row is None else DbPerson(*row)


async def came_by_whatsapp(conn: AsyncConnection[Any], profile_id: str) -> bool:
    """Whether a person added in chat has written on WhatsApp and had no Telegram of their own (E-D443).

    A Telegram linked later by code does not count. Does not commit.
    """
    cur = await conn.execute(
        "SELECT 1 FROM k_people p JOIN channel_windows w ON w.recipient = p.profile_id "
        "AND w.channel = 'whatsapp' "
        "WHERE p.profile_id = %s AND p.source = 'db' AND (p.telegram_user_id IS NULL OR EXISTS "
        "(SELECT 1 FROM k_link_codes c WHERE c.profile_id = p.profile_id AND c.channel = 'telegram' "
        "AND c.used_at IS NOT NULL))",
        (profile_id,),
    )
    return await cur.fetchone() is not None


async def unlink_whatsapp(conn: AsyncConnection[Any], profile_id: str) -> None:
    """Forget the person's code-linked WhatsApp and end their open link codes (R-K29). Does not commit."""
    await whatsapp_ids.unlink(conn, profile_id)
    await end_link_codes(conn, profile_id, await db_now(conn), "whatsapp")
