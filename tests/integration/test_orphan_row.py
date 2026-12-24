"""Integration tests for the notice of a row filed before its PDF and left behind (BR-D30)."""

from pathlib import Path
from typing import Any
from uuid import uuid4

from psycopg import AsyncConnection
from psycopg_pool import AsyncConnectionPool

from invoicebot.config.loader import load_config
from invoicebot.config.models import Config
from invoicebot.pipeline.orphan_row import release_orphan_row
from invoicebot.states import CANCELLED
from invoicebot.store.invoices import (
    claim_natural_key,
    create_invoice,
    pending_row,
    set_flow,
    set_pending_row,
    set_state,
)

EXAMPLE = Path(__file__).parents[2] / "config" / "example.yaml"
FLOW = "personal_google"
OTHER_SHEET_FLOW = "personal_dni"
LABEL = "Facturas de prueba"
ADMINS = ("admin_a", "admin_b")


def _config(*admins: str) -> Config:
    cfg = load_config(EXAMPLE)
    sender = cfg.profiles["yo"].model_copy(update={"admin": False})
    profiles = {"yo": sender}
    profiles.update({admin: sender.model_copy(update={"admin": True}) for admin in admins})
    return cfg.model_copy(update={"profiles": profiles})


def _key() -> str:
    """Return a Clave of this test's own: the session's database outlives each test."""
    return f"20000000001|01|F001|{uuid4().hex}"


async def _filed(conn: AsyncConnection[Any], key: str) -> int:
    """Return an invoice with a pending row for ``key`` in FLOW."""
    invoice_id = await create_invoice(conn, "yo", "telegram")
    await set_flow(conn, invoice_id, FLOW)
    await set_pending_row(conn, invoice_id, (key, FLOW))
    return invoice_id


async def _holder(conn: AsyncConnection[Any], flow: str, key: str) -> int:
    """Return another invoice in ``flow`` that claimed ``key``."""
    holder = await create_invoice(conn, "yo", "telegram")
    await set_flow(conn, holder, flow)
    await claim_natural_key(conn, holder, key)
    return holder


async def _release(conn: AsyncConnection[Any], cfg: Config, invoice_id: int, key: str) -> None:
    await release_orphan_row(conn, cfg.profiles, cfg.flows, invoice_id, (key, FLOW), LABEL)


async def _notices(conn: AsyncConnection[Any], invoice_id: int) -> list[tuple[str, str, str]]:
    cur = await conn.execute(
        """
        SELECT "to", payload_json->>'rule_id', payload_json->>'text'
        FROM outbox
        WHERE invoice_id = %s
        ORDER BY "to"
        """,
        (invoice_id,),
    )
    return [(str(to), str(rule_id), str(text)) for to, rule_id, text in await cur.fetchall()]


async def test_each_admin_is_told_the_clave_and_flow(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """BR-D30: every admin gets one notice with the Clave and flow label; the sender none."""
    key = _key()
    async with db_pool.connection() as conn:
        invoice_id = await _filed(conn, key)
        await _release(conn, _config(*ADMINS), invoice_id, key)
        notices = await _notices(conn, invoice_id)
        left = await pending_row(conn, invoice_id)

    assert [(to, rule_id) for to, rule_id, _ in notices] == [(admin, "BR-D30") for admin in ADMINS]
    assert all(key in text and LABEL in text for _, _, text in notices)
    assert left is None


async def test_no_admins_queues_nothing(db_pool: AsyncConnectionPool[AsyncConnection[Any]]) -> None:
    """BR-D30: with no admin there is no notice, and the row is still let go."""
    key = _key()
    async with db_pool.connection() as conn:
        invoice_id = await _filed(conn, key)
        await _release(conn, _config(), invoice_id, key)
        notices = await _notices(conn, invoice_id)
        left = await pending_row(conn, invoice_id)

    assert notices == []
    assert left is None


async def test_a_live_holder_in_the_same_sheet_takes_the_row(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """BR-D30: a live invoice with the Clave in that sheet covers the row, so nobody is told."""
    key = _key()
    async with db_pool.connection() as conn:
        invoice_id = await _filed(conn, key)
        holder = await _holder(conn, FLOW, key)
        await _release(conn, _config(*ADMINS), invoice_id, key)
        notices = await _notices(conn, invoice_id)
        taken = await pending_row(conn, holder)
        left = await pending_row(conn, invoice_id)

    assert notices == []
    assert taken == (key, FLOW)
    assert left is None


async def test_a_holder_in_another_sheet_does_not_cover_the_row(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """BR-D30: the same Clave in another sheet is another row, so the admins are told."""
    key = _key()
    async with db_pool.connection() as conn:
        invoice_id = await _filed(conn, key)
        holder = await _holder(conn, OTHER_SHEET_FLOW, key)
        await _release(conn, _config(*ADMINS), invoice_id, key)
        notices = await _notices(conn, invoice_id)
        taken = await pending_row(conn, holder)

    assert len(notices) == len(ADMINS)
    assert taken is None


async def test_a_cancelled_holder_does_not_cover_the_row(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """BR-D30: a cancelled holder is not live, so the admins are told."""
    key = _key()
    async with db_pool.connection() as conn:
        invoice_id = await _filed(conn, key)
        holder = await _holder(conn, FLOW, key)
        await set_state(conn, holder, CANCELLED, rule_id="BR-E04")
        await _release(conn, _config(*ADMINS), invoice_id, key)
        notices = await _notices(conn, invoice_id)

    assert len(notices) == len(ADMINS)


async def test_a_rolled_back_release_queues_nothing(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """BR-D30: the notice is part of the caller's transaction."""
    key = _key()
    async with db_pool.connection() as conn:
        invoice_id = await _filed(conn, key)
        await conn.commit()
        await _release(conn, _config(*ADMINS), invoice_id, key)
        await conn.rollback()
        notices = await _notices(conn, invoice_id)
        left = await pending_row(conn, invoice_id)

    assert notices == []
    assert left == (key, FLOW)


async def test_a_holder_with_another_pending_row_does_not_cover_the_row(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """BR-D30: a holder still tracking its own older row leaves this one to the admins."""
    key = _key()
    async with db_pool.connection() as conn:
        invoice_id = await _filed(conn, key)
        holder = await _holder(conn, FLOW, key)
        await set_pending_row(conn, holder, ("older-key", FLOW))
        await _release(conn, _config(*ADMINS), invoice_id, key)
        notices = await _notices(conn, invoice_id)
        kept = await pending_row(conn, holder)

    assert [to for to, _, _ in notices] == list(ADMINS)
    assert kept == ("older-key", FLOW)
