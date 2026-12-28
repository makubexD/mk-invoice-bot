"""Integration tests for the SUNAT recheck step and its admin alert (BR-V01, BR-V02, BR-V04, D125)."""

from __future__ import annotations

import asyncio
import itertools
import logging
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, replace
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any, cast
from uuid import uuid4

import httpx
import pytest
from psycopg import AsyncConnection
from psycopg_pool import AsyncConnectionPool

from invoicebot.app import _validation_handlers
from invoicebot.channels.base import InboundMessage
from invoicebot.config.loader import load_config
from invoicebot.config.models import Config, ValidezApi
from invoicebot.extract.fields import Field, Reading
from invoicebot.pipeline.edits import Edits, apply_fields
from invoicebot.pipeline.resume import retry_documents
from invoicebot.pipeline.steps import SUNAT_RECHECK_STEP
from invoicebot.pipeline.sunat_recheck import _read, _record, make_sunat_recheck_handler
from invoicebot.pipeline.validate import VALIDATE_STEP, ask_sunat_again, give_up_waiting
from invoicebot.queue.jobs import Job
from invoicebot.queue.retry import backoff_minutes
from invoicebot.secrets import Secrets, SecretStore
from invoicebot.store.invoices import (
    CpStatus,
    create_invoice,
    load_reading,
    save_reading,
    set_flow,
    set_state,
    set_sunat_status,
)
from invoicebot.sunat.token import ADAPTER, SECRETS
from invoicebot.sunat.verdict import decide

pytestmark = pytest.mark.asyncio(loop_scope="session")

EXAMPLE = Path(__file__).resolve().parents[2] / "config" / "example.yaml"
# Both values come from tests/synthetic_rucs.txt; no real RUC appears in this file.
OWNER_RUC = "20000000001"
ISSUER_RUC = "51900000000"
WORK_FLOW = "work_microsoft"
FULL_PROFILE = "yo"
FACTURA = "01"
TOTAL = "49.90"
CLIENT_ID = "synthetic-client-id"
CLIENT_CREDENTIAL = "synthetic-client-secret"
ACCESS_VALUE = "synthetic-access-token"
ENDPOINT_TEMPLATE = "https://api-seguridad.example.test/v1/clientesextranet/{client_id}/oauth2/token/"
API_URL = "https://api.example.test/v1/contribuyente/contribuyentes/{ruc}/validarcomprobante"
#: Each invoice gets its own numero, so one test's reading never hides another's.
_NEXT_NUMERO = itertools.count(50000)


def _config(profile_id: str) -> Config:
    """Return the example config for ``profile_id`` with the synthetic owner RUC and a test API."""
    cfg = load_config(EXAMPLE)
    return cfg.model_copy(
        update={
            "profiles": {profile_id: cfg.profiles[FULL_PROFILE]},
            "owner": cfg.owner.model_copy(update={"ruc": OWNER_RUC}),
            "sunat": cfg.sunat.model_copy(
                update={
                    "validez_api": ValidezApi(
                        enabled=True, token_url=ENDPOINT_TEMPLATE, api_url=API_URL, timeout_s=5
                    )
                }
            ),
        }
    )


def _secrets() -> Secrets:
    """The adapter's scoped view over synthetic client credentials."""
    return SecretStore({"sunat_client_id": CLIENT_ID, "sunat_client_secret": CLIENT_CREDENTIAL}).scoped(
        ADAPTER, set(SECRETS)
    )


def _field(value: str) -> Field:
    """Return a QR-read field at full confidence."""
    return Field(value=value, source="qr", confidence=1.0)


def _reading(fecha: date) -> Reading:
    """Build a complete reading from the synthetic issuer RUC with its own numero."""
    return Reading(
        fields={
            "ruc_emisor": _field(ISSUER_RUC),
            "tipo": _field(FACTURA),
            "serie": _field("F001"),
            "numero": _field(str(next(_NEXT_NUMERO))),
            "igv": _field("7.61"),
            "total": _field(TOTAL),
            "fecha_emision": _field(fecha.isoformat()),
        },
        document_url=None,
    )


def _incomplete_reading(fecha: date) -> Reading:
    """Build a reading without its total, which SUNAT cannot validate (R-4.1)."""
    return Reading(
        fields={
            "ruc_emisor": _field(ISSUER_RUC),
            "tipo": _field(FACTURA),
            "serie": _field("F001"),
            "numero": _field(str(next(_NEXT_NUMERO))),
            "fecha_emision": _field(fecha.isoformat()),
        },
        document_url=None,
    )


async def _today(pool: AsyncConnectionPool[AsyncConnection[Any]]) -> date:
    """Return today in Lima from the database clock, as the handler sees it."""
    async with pool.connection() as conn:
        cur = await conn.execute("SELECT (now() AT TIME ZONE 'America/Lima')::date")
        row = await cur.fetchone()
    assert row is not None
    return cast(date, row[0])


async def _fetching_invoice(
    pool: AsyncConnectionPool[AsyncConnection[Any]],
    profile_id: str,
    reading: Reading,
    rechecks: int,
) -> int:
    """Save ``reading`` on an invoice in FETCHING_DOCS carrying ``rechecks`` answers."""
    async with pool.connection() as conn, conn.transaction():
        invoice_id = await create_invoice(conn, profile_id, "whatsapp")
        await save_reading(conn, invoice_id, reading)
        await set_flow(conn, invoice_id, WORK_FLOW)
        await set_state(conn, invoice_id, "FETCHING_DOCS")
        await set_sunat_status(
            conn, invoice_id, CpStatus(estado_cp=0, estado_ruc="00", cond_domi_ruc="00"), rechecks=rechecks
        )
    return invoice_id


def _job(job_id: int, invoice_id: int) -> Job:
    """Build the leased job row the recheck handler receives."""
    return Job(
        id=job_id,
        invoice_id=invoice_id,
        step=SUNAT_RECHECK_STEP,
        attempts=0,
        crashes=0,
        lease_until=datetime.now(UTC),
    )


def _sunat_handler(
    estado_cp: object = 1,
    *,
    estado_ruc: object = "00",
    cond_domi_ruc: object = "00",
    validez_status: int = 200,
) -> httpx.MockTransport:
    """Answer the token endpoint with a token and the validez endpoint with ``estado_cp``."""

    def handler(request: httpx.Request) -> httpx.Response:
        if "oauth2/token" in str(request.url):
            return httpx.Response(200, json={"access_token": ACCESS_VALUE, "expires_in": 3600})
        return httpx.Response(
            validez_status,
            json={
                "success": True,
                "data": {
                    "estadoCp": estado_cp,
                    "estadoRuc": estado_ruc,
                    "condDomiRuc": cond_domi_ruc,
                },
            },
        )

    return httpx.MockTransport(handler)


def _unreachable(request: httpx.Request) -> httpx.Response:
    """Fail a test whose handler makes an unexpected HTTP request."""
    pytest.fail(f"unexpected HTTP request: {request.method} {request.url}")


async def _run(
    pool: AsyncConnectionPool[AsyncConnection[Any]],
    cfg: Config,
    invoice_id: int,
    *,
    transport: httpx.MockTransport,
    job_id: int = 1,
) -> None:
    """Run the recheck handler on ``invoice_id`` with the given transport."""
    async with httpx.AsyncClient(transport=transport) as http:
        handler = make_sunat_recheck_handler(pool, http, _secrets(), cfg)
        await handler(_job(job_id, invoice_id))


async def _invoice(conn: AsyncConnection[Any], invoice_id: int) -> tuple[str, str | None]:
    """Return ``(state, rule_id)`` of an invoice."""
    cur = await conn.execute("SELECT state, rule_id FROM invoices WHERE id = %s", (invoice_id,))
    row = await cur.fetchone()
    assert row is not None
    return row[0], row[1]


async def _sunat_json(conn: AsyncConnection[Any], invoice_id: int) -> Any:
    """Return the stored ``sunat_status_json`` of an invoice."""
    cur = await conn.execute("SELECT sunat_status_json FROM invoices WHERE id = %s", (invoice_id,))
    row = await cur.fetchone()
    assert row is not None
    return row[0]


async def _jobs(conn: AsyncConnection[Any], invoice_id: int) -> list[str]:
    """Return the steps of the invoice's queued jobs, in insertion order."""
    cur = await conn.execute("SELECT step FROM jobs WHERE invoice_id = %s ORDER BY id", (invoice_id,))
    return [str(step) for (step,) in await cur.fetchall()]


async def _run_after_minutes(conn: AsyncConnection[Any], invoice_id: int) -> float | None:
    """Return how many minutes from now the invoice's recheck job runs, or None when absent."""
    cur = await conn.execute(
        """
        SELECT EXTRACT(EPOCH FROM (run_after - now())) / 60
        FROM jobs
        WHERE invoice_id = %s AND step = %s
        """,
        (invoice_id, SUNAT_RECHECK_STEP),
    )
    row = await cur.fetchone()
    return None if row is None else float(row[0])


async def _outbox(conn: AsyncConnection[Any], profile_id: str) -> list[tuple[str, str | None, Any]]:
    """Return the outbox's ``(text, rule_id, buttons)`` rows for ``profile_id``, oldest first."""
    cur = await conn.execute(
        """
        SELECT payload_json->>'text', payload_json->>'rule_id', payload_json->'buttons'
        FROM outbox
        WHERE "to" = %s
        ORDER BY id
        """,
        (profile_id,),
    )
    rows = await cur.fetchall()
    return [(str(text), rule_id, buttons) for text, rule_id, buttons in rows]


async def test_missing_then_authorized_stores_one_and_schedules_nothing(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """BR-V01: a recheck answering estadoCp 1 stores rechecks 1 and schedules nothing more."""
    profile_id = f"{FULL_PROFILE}-{uuid4().hex}"
    cfg = _config(profile_id)
    reading = _reading(await _today(db_pool))
    invoice_id = await _fetching_invoice(db_pool, profile_id, reading, rechecks=0)

    await _run(db_pool, cfg, invoice_id, transport=_sunat_handler(1))

    async with db_pool.connection() as conn:
        row = await _invoice(conn, invoice_id)
        status = await _sunat_json(conn, invoice_id)
        jobs = await _jobs(conn, invoice_id)
        outbox = await _outbox(conn, profile_id)
    assert row == ("FETCHING_DOCS", None)
    assert status["estado_cp"] == 1
    assert status["rechecks"] == 1
    assert jobs == []
    assert outbox == []


async def test_three_missing_answers_stop_after_the_third(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """BR-V01: three estadoCp 0 answers stop rechecking after the third."""
    profile_id = f"{FULL_PROFILE}-{uuid4().hex}"
    cfg = _config(profile_id)
    invoice_id = await _fetching_invoice(db_pool, profile_id, _reading(await _today(db_pool)), rechecks=0)

    for run in range(3):
        await _run(db_pool, cfg, invoice_id, transport=_sunat_handler(0), job_id=run + 1)

    async with db_pool.connection() as conn:
        status = await _sunat_json(conn, invoice_id)
        jobs = await _jobs(conn, invoice_id)
        outbox = await _outbox(conn, profile_id)
    assert status["estado_cp"] == 0
    assert status["rechecks"] == 3
    # The first two runs schedule the next one; the third is at the cap and stops.
    assert jobs == ["sunat_recheck", "sunat_recheck"]
    assert [rule for _, rule, _ in outbox] == ["BR-V01_admin"]
    assert "Sin prueba: ninguno." in outbox[0][0]


async def test_annulled_answer_alerts_the_admin_and_leaves_the_state(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """BR-V02: a recheck answering estadoCp 2 alerts the admin and changes no state."""
    profile_id = f"{FULL_PROFILE}-{uuid4().hex}"
    cfg = _config(profile_id)
    reading = _reading(await _today(db_pool))
    invoice_id = await _fetching_invoice(db_pool, profile_id, reading, rechecks=1)

    await _run(db_pool, cfg, invoice_id, transport=_sunat_handler(2))

    async with db_pool.connection() as conn:
        row = await _invoice(conn, invoice_id)
        status = await _sunat_json(conn, invoice_id)
        jobs = await _jobs(conn, invoice_id)
        outbox = await _outbox(conn, profile_id)
    assert row == ("FETCHING_DOCS", None)
    assert status["estado_cp"] == 2
    assert status["rechecks"] == 2
    assert jobs == []
    assert outbox == [
        (
            f"⚠️ SUNAT ahora dice que el comprobante #{invoice_id} "
            f"(F001-{reading.value('numero')}) está ANULADO.",
            "BR-V02_admin",
            [],
        )
    ]


async def test_outage_reschedules_on_the_backoff(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """BR-V04: an outage keeps the stored answer, increments rechecks and reschedules for the next attempt."""
    profile_id = f"{FULL_PROFILE}-{uuid4().hex}"
    cfg = _config(profile_id)
    invoice_id = await _fetching_invoice(db_pool, profile_id, _reading(await _today(db_pool)), rechecks=1)

    await _run(db_pool, cfg, invoice_id, transport=_sunat_handler(1, validez_status=500))

    async with db_pool.connection() as conn:
        row = await _invoice(conn, invoice_id)
        status = await _sunat_json(conn, invoice_id)
        jobs = await _jobs(conn, invoice_id)
        minutes = await _run_after_minutes(conn, invoice_id)
        outbox = await _outbox(conn, profile_id)
    assert row == ("FETCHING_DOCS", None)
    assert status["estado_cp"] == 0
    assert status["rechecks"] == 2
    assert jobs == ["sunat_recheck"]
    # It stored recheck 2, so the one it schedules is recheck 3.
    assert minutes == pytest.approx(backoff_minutes(3), abs=0.1)
    assert outbox == []


async def test_an_outage_keeps_the_last_answer_and_bumps_rechecks(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """BR-V04: a recheck with no answer keeps the stored answer and only bumps rechecks."""
    profile_id = f"{FULL_PROFILE}-{uuid4().hex}"
    cfg = _config(profile_id)
    invoice_id = await _fetching_invoice(db_pool, profile_id, _reading(await _today(db_pool)), rechecks=1)
    async with db_pool.connection() as conn, conn.transaction():
        await set_sunat_status(
            conn,
            invoice_id,
            CpStatus(estado_cp=1, estado_ruc="00", cond_domi_ruc="00"),
            rechecks=1,
        )

    async with db_pool.connection() as conn:
        before = await _sunat_json(conn, invoice_id)

    await _run(db_pool, cfg, invoice_id, transport=_sunat_handler(1, validez_status=500))

    async with db_pool.connection() as conn:
        stored = await _sunat_json(conn, invoice_id)
    assert stored["estado_cp"] == 1
    assert stored["rechecks"] == 2
    assert {key: value for key, value in stored.items() if key != "rechecks"} == {
        key: value for key, value in before.items() if key != "rechecks"
    }


async def test_each_backoff_recheck_is_scheduled_further_out(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """BR-V04: the second BR-V04 recheck waits longer than the first."""
    profile_id = f"{FULL_PROFILE}-{uuid4().hex}"
    cfg = _config(profile_id)
    first = await _fetching_invoice(db_pool, profile_id, _reading(await _today(db_pool)), rechecks=0)
    second = await _fetching_invoice(db_pool, profile_id, _reading(await _today(db_pool)), rechecks=1)

    await _run(db_pool, cfg, first, transport=_sunat_handler(1, validez_status=500), job_id=1)
    await _run(db_pool, cfg, second, transport=_sunat_handler(1, validez_status=500), job_id=2)

    async with db_pool.connection() as conn:
        first_minutes = await _run_after_minutes(conn, first)
        second_minutes = await _run_after_minutes(conn, second)
    assert first_minutes == pytest.approx(backoff_minutes(2), abs=0.1)
    assert second_minutes == pytest.approx(backoff_minutes(3), abs=0.1)
    assert second_minutes > first_minutes


async def test_cancelled_invoice_is_skipped(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """R-4.1: an invoice cancelled before its recheck runs is left untouched."""
    profile_id = f"{FULL_PROFILE}-{uuid4().hex}"
    cfg = _config(profile_id)
    invoice_id = await _fetching_invoice(db_pool, profile_id, _reading(await _today(db_pool)), rechecks=1)
    async with db_pool.connection() as conn, conn.transaction():
        await set_state(conn, invoice_id, "CANCELLED", rule_id="BR-D06")

    await _run(db_pool, cfg, invoice_id, transport=httpx.MockTransport(_unreachable))

    async with db_pool.connection() as conn:
        row = await _invoice(conn, invoice_id)
        status = await _sunat_json(conn, invoice_id)
        jobs = await _jobs(conn, invoice_id)
        outbox = await _outbox(conn, profile_id)
    assert row == ("CANCELLED", "BR-D06")
    assert status["rechecks"] == 1
    assert jobs == []
    assert outbox == []


async def test_validation_off_skips_a_queued_recheck(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """D125: with validation off the app's recheck handler returns and leaves the invoice untouched."""
    profile_id = f"{FULL_PROFILE}-{uuid4().hex}"
    cfg = _config(profile_id)
    invoice_id = await _fetching_invoice(db_pool, profile_id, _reading(await _today(db_pool)), rechecks=0)
    handler = _validation_handlers(cfg, db_pool, cast(Any, None), None, None)[SUNAT_RECHECK_STEP]

    await handler(_job(1, invoice_id))

    async with db_pool.connection() as conn:
        row = await _invoice(conn, invoice_id)
        status = await _sunat_json(conn, invoice_id)
        jobs = await _jobs(conn, invoice_id)
        outbox = await _outbox(conn, profile_id)
    assert row == ("FETCHING_DOCS", None)
    assert status["rechecks"] == 0
    assert jobs == []
    assert outbox == []


async def test_cancelled_between_read_and_record_writes_nothing(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """D125: a cancellation after the read leaves the stored answer and the admins alone."""
    profile_id = f"{FULL_PROFILE}-{uuid4().hex}"
    cfg = _config(profile_id)
    invoice_id = await _fetching_invoice(db_pool, profile_id, _reading(await _today(db_pool)), rechecks=1)
    async with db_pool.connection() as conn:
        recheck = await _read(conn, invoice_id)
    assert recheck is not None
    async with db_pool.connection() as conn, conn.transaction():
        await set_state(conn, invoice_id, "CANCELLED", rule_id="BR-D06")

    status = CpStatus(estado_cp=2, estado_ruc="00", cond_domi_ruc="00")
    async with db_pool.connection() as conn, conn.transaction():
        await _record(conn, recheck, cfg, status, decide(status, None))

    async with db_pool.connection() as conn:
        row = await _invoice(conn, invoice_id)
        stored = await _sunat_json(conn, invoice_id)
        jobs = await _jobs(conn, invoice_id)
        outbox = await _outbox(conn, profile_id)
    assert row == ("CANCELLED", "BR-D06")
    assert stored["estado_cp"] == 0
    assert stored["rechecks"] == 1
    assert jobs == []
    assert outbox == []


async def test_a_recheck_superseded_by_a_newer_count_writes_nothing(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """D125: a count another check changed after the read leaves the invoice and the queue alone."""
    profile_id = f"{FULL_PROFILE}-{uuid4().hex}"
    cfg = _config(profile_id)
    invoice_id = await _fetching_invoice(db_pool, profile_id, _reading(await _today(db_pool)), rechecks=0)
    async with db_pool.connection() as conn:
        recheck = await _read(conn, invoice_id)
    assert recheck is not None
    async with db_pool.connection() as conn, conn.transaction():
        await set_sunat_status(
            conn,
            invoice_id,
            CpStatus(estado_cp=3, estado_ruc="00", cond_domi_ruc="00"),
            rechecks=1,
        )

    async with db_pool.connection() as conn, conn.transaction():
        await _record(conn, recheck, cfg, None, decide(None, None))

    async with db_pool.connection() as conn:
        stored = await _sunat_json(conn, invoice_id)
        jobs = await _jobs(conn, invoice_id)
        outbox = await _outbox(conn, profile_id)
    assert stored["estado_cp"] == 3
    assert stored["rechecks"] == 1
    assert jobs == []
    assert outbox == []


async def test_incomplete_reading_ends_the_recheck_quietly(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
    caplog: pytest.LogCaptureFixture,
) -> None:
    """D125: a recheck of a reading SUNAT cannot validate logs a warning and leaves the invoice alone."""
    profile_id = f"{FULL_PROFILE}-{uuid4().hex}"
    cfg = _config(profile_id)
    reading = _incomplete_reading(await _today(db_pool))
    invoice_id = await _fetching_invoice(db_pool, profile_id, reading, rechecks=1)

    with caplog.at_level(logging.WARNING):
        await _run(db_pool, cfg, invoice_id, transport=_sunat_handler(1))

    async with db_pool.connection() as conn:
        row = await _invoice(conn, invoice_id)
        stored = await _sunat_json(conn, invoice_id)
        jobs = await _jobs(conn, invoice_id)
        outbox = await _outbox(conn, profile_id)
    assert row == ("FETCHING_DOCS", None)
    assert stored["rechecks"] == 1
    assert jobs == []
    assert outbox == []
    assert "sunat recheck skipped: incomplete reading" in caplog.text


# R-4.4: the apiperu re-check, with the validez API off.

WORK_RUC = "20999999990"


class _Apiperu:
    """A ``Validator`` that answers ``codes`` in order, then the last one again (``None`` is no answer)."""

    def __init__(self, *codes: int | None) -> None:
        self.calls = 0
        self.meanwhile: Callable[[], Awaitable[None]] | None = None
        self._codes = codes

    async def check(self, reading: Reading) -> CpStatus | None:
        code = self._codes[min(self.calls, len(self._codes) - 1)]
        self.calls += 1
        if self.meanwhile is not None:
            await self.meanwhile()
        return None if code is None else CpStatus(code, None, None)


@dataclass(frozen=True)
class _Received:
    """A receipt made out to the company, with the handlers the app registers for it."""

    pool: AsyncConnectionPool[AsyncConnection[Any]]
    profile_id: str
    cfg: Config
    invoice_id: int
    reading: Reading
    validator: _Apiperu

    def handlers(self) -> dict[str, Any]:
        unused = cast(Any, None)
        return _validation_handlers(self.cfg, self.pool, unused, None, self.validator)

    async def validate(self) -> None:
        """Run the validate step on the stored reading, from VALIDATING."""
        async with self.pool.connection() as conn, conn.transaction():
            await set_state(conn, self.invoice_id, "VALIDATING", rule_id="BR-R02")
        await self.handlers()[VALIDATE_STEP](_job(1, self.invoice_id))

    async def queued(self) -> list[int]:
        """Return the ids of the queued recheck jobs, oldest first."""
        async with self.pool.connection() as conn:
            cur = await conn.execute(
                "SELECT id FROM jobs WHERE invoice_id = %s AND step = %s ORDER BY id",
                (self.invoice_id, SUNAT_RECHECK_STEP),
            )
            return [int(job_id) for (job_id,) in await cur.fetchall()]

    async def run(self, job_id: int) -> None:
        """Run one queued recheck and delete its job, as the worker does."""
        await self.handlers()[SUNAT_RECHECK_STEP](_job(job_id, self.invoice_id))
        async with self.pool.connection() as conn, conn.transaction():
            await conn.execute("DELETE FROM jobs WHERE id = %s", (job_id,))

    async def drain(self) -> None:
        """Run queued rechecks until none is left, at most ten."""
        for _ in range(10):
            if not (jobs := await self.queued()):
                return
            await self.run(jobs[0])
        pytest.fail("the recheck never stops")

    async def status(self) -> tuple[int | None, int]:
        """Return the stored ``(estado_cp, rechecks)``."""
        async with self.pool.connection() as conn:
            stored = await _sunat_json(conn, self.invoice_id)
        return stored["estado_cp"], stored["rechecks"]

    async def save(self, **changes: str) -> Reading:
        """Store the reading with ``changes``, as an edit does."""
        fields = {**self.reading.fields, **{name: _field(value) for name, value in changes.items()}}
        reading = Reading(fields=fields, document_url=None)
        async with self.pool.connection() as conn, conn.transaction():
            await save_reading(conn, self.invoice_id, reading)
        return reading


async def _received(pool: AsyncConnectionPool[AsyncConnection[Any]], *codes: int | None) -> _Received:
    """Save a receipt SUNAT is asked about and run its validate step."""
    profile_id = f"{FULL_PROFILE}-{uuid4().hex}"
    cfg = _config(profile_id)
    cfg = cfg.model_copy(update={"work": cfg.work.model_copy(update={"ruc": WORK_RUC})})
    reading = _reading(await _today(pool))
    reading = Reading(fields={**reading.fields, "num_doc_adq": _field(WORK_RUC)}, document_url=None)
    async with pool.connection() as conn, conn.transaction():
        invoice_id = await create_invoice(conn, profile_id, "whatsapp")
        await save_reading(conn, invoice_id, reading)
        await set_flow(conn, invoice_id, WORK_FLOW)
    received = _Received(pool, profile_id, cfg, invoice_id, reading, _Apiperu(*codes))
    await received.validate()
    return received


@pytest.mark.parametrize("later", [0, None])
async def test_apiperu_missing_receipt_costs_four_calls(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], later: int | None
) -> None:
    """R-4.4, BR-V01: the check and three rechecks, then no job, answered or not."""
    received = await _received(db_pool, 0, later)

    await received.drain()

    assert received.validator.calls == 4
    assert await received.status() == (0, 3)


async def test_apiperu_recheck_with_no_answer_is_counted_and_tried_tomorrow(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """R-4.4: no answer on a recheck counts and waits 24 hours, never minutes."""
    received = await _received(db_pool, 0, None)
    (first,) = await received.queued()

    await received.run(first)

    async with db_pool.connection() as conn:
        minutes = await _run_after_minutes(conn, received.invoice_id)
    assert await received.status() == (0, 1)
    assert 1439 <= minutes <= 1441


async def test_apiperu_recheck_that_finds_it_changes_no_reading_and_starts_the_chain(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """R-4.4, D125, D260: a later code 1 is stored, the reading stays and the fetch chain starts."""
    received = await _received(db_pool, 0, 1)

    await received.drain()

    async with db_pool.connection() as conn:
        stored = await load_reading(conn, received.invoice_id)
        cur = await conn.execute("SELECT state FROM invoices WHERE id = %s", (received.invoice_id,))
        row = await cur.fetchone()
    assert await received.status() == (1, 1)
    assert stored == received.reading
    assert row == ("FETCHING_DOCS",)


@pytest.mark.parametrize("after_edit", [1, None])
async def test_apiperu_old_recheck_makes_no_call_after_an_edit_settles_it(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], after_edit: int | None
) -> None:
    """R-4.4: once the edited receipt is not missing, the old job calls nothing."""
    received = await _received(db_pool, 0, after_edit)
    await received.save(serie="F002")
    await received.validate()

    await received.drain()

    assert received.validator.calls == 2


async def test_apiperu_edit_still_missing_costs_four_calls_for_the_new_reading(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """R-4.4: the edit's own chain replaces the old one."""
    received = await _received(db_pool, 0)
    await received.save(serie="F002")
    await received.validate()

    await received.drain()

    assert received.validator.calls == 1 + 4


async def test_apiperu_recheck_stores_nothing_when_the_reading_changed_during_the_call(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """R-4.4: an answer about values that are gone is dropped."""
    received = await _received(db_pool, 0, 1)

    async def meanwhile() -> None:
        await received.save(numero="999999")

    received.validator.meanwhile = meanwhile
    (first,) = await received.queued()

    await received.run(first)

    assert await received.status() == (0, 0)
    assert await received.queued() == []


@pytest.mark.parametrize(("code", "rule"), [(2, "BR-V02"), (4, "BR-V06")])
async def test_apiperu_recheck_that_finds_it_annulled_asks_the_sender(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], code: int, rule: str
) -> None:
    """R-4.4, BR-V02, BR-V06, D260: a later 2 or 4 asks the sender, as a first answer does."""
    received = await _received(db_pool, 0, code)

    await received.drain()

    async with db_pool.connection() as conn:
        cur = await conn.execute(
            """SELECT payload_json->>'rule_id' FROM outbox WHERE "to" = %s ORDER BY id""",
            (received.profile_id,),
        )
        rules = [rule for (rule,) in await cur.fetchall()]
    assert rules == ["BR-V01", rule]
    async with db_pool.connection() as conn:
        cur = await conn.execute("SELECT state FROM invoices WHERE id = %s", (received.invoice_id,))
        assert await cur.fetchone() == ("CONFIRM_INVALID",)


async def test_apiperu_recheck_of_a_receipt_that_no_longer_qualifies_makes_no_call(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """D243: an edit to a DNI buyer ends the recheck."""
    received = await _received(db_pool, 0)
    await received.save(num_doc_adq="00000001")

    await received.drain()

    assert received.validator.calls == 1


async def test_apiperu_old_recheck_makes_no_call_while_an_edit_waits_for_an_answer(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """R-4.4: an edited receipt not yet validated is not asked by the old job."""
    received = await _received(db_pool, 0)
    msg = InboundMessage(
        channel="whatsapp",
        external_id=uuid4().hex,
        profile_id=received.profile_id,
        sender_role="owner",
        received_at=datetime.now(UTC),
    )
    async with db_pool.connection() as conn, conn.transaction():
        await set_state(conn, received.invoice_id, "FETCHING_DOCS")
        await apply_fields(conn, msg, received.invoice_id, Edits({"serie": "F002"}, ()), key_downloads=False)
        await set_state(conn, received.invoice_id, "CONFIRMING", rule_id="BR-E03")

    await received.drain()

    assert received.validator.calls == 1


async def _facts(received: _Received) -> tuple[str, str | None, list[str], list[str]]:
    """Return the invoice's state, rule, queued steps and outbox rule ids."""
    async with received.pool.connection() as conn:
        cur = await conn.execute("SELECT state, rule_id FROM invoices WHERE id = %s", (received.invoice_id,))
        state, rule = await cur.fetchone() or ("", None)
        cur = await conn.execute(
            "SELECT step FROM jobs WHERE invoice_id = %s ORDER BY id", (received.invoice_id,)
        )
        steps = [step for (step,) in await cur.fetchall()]
        cur = await conn.execute(
            """SELECT payload_json->>'rule_id' FROM outbox WHERE "to" = %s ORDER BY id""",
            (received.profile_id,),
        )
        return state, rule, steps, [rule_id for (rule_id,) in await cur.fetchall()]


async def test_code_0_starts_no_fetch_and_records_no_attempt(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """BR-V01, D260: a receipt SUNAT lacks waits in VALIDATING: no fetch job, no attempt, one notice."""
    received = await _received(db_pool, 0)

    state, rule, steps, notices = await _facts(received)
    async with db_pool.connection() as conn:
        cur = await conn.execute(
            "SELECT count(*) FROM fetch_attempts WHERE invoice_id = %s", (received.invoice_id,)
        )
        attempts = await cur.fetchone()
    assert (state, rule) == ("VALIDATING", "BR-R02")
    assert steps == [SUNAT_RECHECK_STEP]
    assert notices == ["BR-V01"]
    assert attempts == (0,)


async def test_recheck_with_code_1_starts_the_chain_once(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """BR-V01, D260: a re-check that answers 1 starts the fetch chain and tells the sender, once."""
    received = await _received(db_pool, 0, 1)
    (first,) = await received.queued()

    await received.run(first)

    state, rule, steps, notices = await _facts(received)
    assert (state, rule) == ("FETCHING_DOCS", "BR-R02")
    assert steps == ["fetch", "fetch_progress"]
    assert notices == ["BR-V01", "BR-V01_found"]


async def test_two_rechecks_racing_start_the_chain_only_once(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """BR-V01, D260: a second re-check that read the same count finds the chain started and adds nothing."""
    received = await _received(db_pool, 0, 1)
    (first,) = await received.queued()
    handler = received.handlers()[SUNAT_RECHECK_STEP]

    await asyncio.gather(handler(_job(first, received.invoice_id)), handler(_job(first, received.invoice_id)))

    state, _, steps, notices = await _facts(received)
    assert state == "FETCHING_DOCS"
    assert steps.count("fetch") == 1
    assert notices.count("BR-V01_found") == 1


async def test_last_recheck_still_missing_goes_manual_with_br_v07_and_the_admin_alert(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """BR-V01, BR-V07, D260: never registered: MANUAL_REQUIRED with BR-V07 and the admin alert."""
    received = await _received(db_pool, 0)

    await received.drain()

    state, rule, steps, notices = await _facts(received)
    assert (state, rule) == ("MANUAL_REQUIRED", "BR-V07")
    assert steps == []
    assert notices.count("BR-V07") == 1
    assert notices.count("BR-V01_admin") == 1
    assert "fetch" not in steps


async def test_reintentar_asks_sunat_again_and_a_code_1_starts_the_chain(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """BR-V07, D260: [Reintentar] goes back to VALIDATING with a fresh count; code 1 starts the chain."""
    received = await _received(db_pool, 0, 0, 0, 0, 1)
    await received.drain()

    async with db_pool.connection() as conn, conn.transaction():
        assert await retry_documents(conn, received.invoice_id, "MANUAL_REQUIRED")
    state, _, steps, _ = await _facts(received)
    assert (state, steps) == ("VALIDATING", [VALIDATE_STEP])

    await received.handlers()[VALIDATE_STEP](_job(1, received.invoice_id))

    state, _, steps, _ = await _facts(received)
    assert state == "FETCHING_DOCS"
    assert "fetch" in steps


async def test_recheck_with_no_answer_while_waiting_tries_again_tomorrow(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """BR-V01, BR-V04, D260: a silent SUNAT does not shorten the wait of a receipt it reported missing."""
    received = await _received(db_pool, 0)
    (first,) = await received.queued()
    async with db_pool.connection() as conn, conn.transaction():
        await conn.execute("DELETE FROM jobs WHERE id = %s", (first,))
        recheck = await _read(conn, received.invoice_id)
        assert recheck is not None
        await _record(conn, recheck, received.cfg, None, decide(None, None))

    async with db_pool.connection() as conn:
        minutes = await _run_after_minutes(conn, received.invoice_id)
    assert 1439 <= minutes <= 1441


async def test_recheck_with_code_3_starts_the_chain_and_tells_the_sender(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """BR-V05, D260: an authorized receipt found by a re-check starts the chain like code 1."""
    received = await _received(db_pool, 0, 3)
    (first,) = await received.queued()

    await received.run(first)

    state, _, steps, notices = await _facts(received)
    assert state == "FETCHING_DOCS"
    assert "fetch" in steps
    assert "BR-V01_found" in notices


async def test_reintentar_is_refused_for_a_manual_invoice_with_another_rule(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """BR-V07, D260: only a receipt SUNAT never registered goes back to validation."""
    received = await _received(db_pool, 0)
    async with db_pool.connection() as conn, conn.transaction():
        await set_state(conn, received.invoice_id, "MANUAL_REQUIRED", rule_id="BR-F07")
        assert not await ask_sunat_again(conn, received.invoice_id)


async def test_give_up_waiting_leaves_an_invoice_that_moved_on(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """BR-V07, D260: an invoice no longer in VALIDATING is not moved to MANUAL_REQUIRED."""
    received = await _received(db_pool, 0)
    async with db_pool.connection() as conn, conn.transaction():
        await set_state(conn, received.invoice_id, "CANCELLED", rule_id="BR-D06")
        assert not await give_up_waiting(conn, received.invoice_id)


async def test_cancel_during_the_sunat_call_wins_over_code_0(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """BR-V01, D95, D260: a sender who cancels during the call gets no wait notice and no re-check."""
    profile_id = f"{FULL_PROFILE}-{uuid4().hex}"
    cfg = _config(profile_id)
    cfg = cfg.model_copy(update={"work": cfg.work.model_copy(update={"ruc": WORK_RUC})})
    reading = _reading(await _today(db_pool))
    reading = Reading(fields={**reading.fields, "num_doc_adq": _field(WORK_RUC)}, document_url=None)
    async with db_pool.connection() as conn, conn.transaction():
        invoice_id = await create_invoice(conn, profile_id, "whatsapp")
        await save_reading(conn, invoice_id, reading)
        await set_flow(conn, invoice_id, WORK_FLOW)
        await set_state(conn, invoice_id, "VALIDATING", rule_id="BR-R02")
    validator = _Apiperu(0)

    async def cancel() -> None:
        async with db_pool.connection() as conn, conn.transaction():
            await set_state(conn, invoice_id, "CANCELLED", rule_id="BR-D06")

    validator.meanwhile = cancel
    unused = cast(Any, None)
    await _validation_handlers(cfg, db_pool, unused, None, validator)[VALIDATE_STEP](_job(1, invoice_id))

    received = _Received(db_pool, profile_id, cfg, invoice_id, reading, validator)
    state, _, steps, notices = await _facts(received)
    assert (state, steps, notices) == ("CANCELLED", [], [])


def _with_total(reading: Reading, source: str, confidence: float) -> Reading:
    """Return ``reading`` with its total read by ``source`` at ``confidence``."""
    total = Field(value=TOTAL, source=source, confidence=confidence)
    return replace(reading, fields={**reading.fields, "total": total})


@pytest.mark.parametrize(
    ("source", "confidence", "rechecks", "flag", "alerts"),
    [
        ("ocr", 0.6, 2, "conflict", 1),
        ("llm", 0.6, 2, "conflict", 1),
        ("ocr", 1.0, 2, None, 1),
        ("ocr", 0.6, 1, None, 0),
    ],
)
async def test_the_last_missing_answer_flags_what_nothing_proves(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
    source: str,
    confidence: float,
    rechecks: int,
    flag: str | None,
    alerts: int,
) -> None:
    """BR-V01, D246: the third code 0 flags the weak printed fields and alerts; the state stays."""
    profile_id = f"{FULL_PROFILE}-{uuid4().hex}"
    reading = _with_total(_reading(await _today(db_pool)), source, confidence)
    invoice_id = await _fetching_invoice(db_pool, profile_id, reading, rechecks=rechecks)

    await _run(db_pool, _config(profile_id), invoice_id, transport=_sunat_handler(0))

    async with db_pool.connection() as conn:
        stored = await load_reading(conn, invoice_id)
        outbox = await _outbox(conn, profile_id)
        assert await _invoice(conn, invoice_id) == ("FETCHING_DOCS", None)
        assert len(await _jobs(conn, invoice_id)) == (1 if rechecks < 2 else 0)
    assert stored is not None
    assert stored.fields["total"].flag == flag
    assert stored.fields["ruc_emisor"].flag is None
    assert len(outbox) == alerts
    if flag is not None:
        assert "Sin prueba: ninguno." not in outbox[0][0]


async def test_the_last_missing_answer_doubts_a_number_without_a_lasting_conflict(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """BR-V01, D246: a number the readers agreed on loses confidence, which a later code 1 restores."""
    profile_id = f"{FULL_PROFILE}-{uuid4().hex}"
    reading = _reading(await _today(db_pool))
    serie = replace(reading.fields["serie"], source="ocr", confidence=0.6, flag=None)
    reading = replace(reading, fields={**reading.fields, "serie": serie})
    invoice_id = await _fetching_invoice(db_pool, profile_id, reading, rechecks=2)

    await _run(db_pool, _config(profile_id), invoice_id, transport=_sunat_handler(0))

    async with db_pool.connection() as conn:
        stored = await load_reading(conn, invoice_id)
    assert stored is not None
    assert (stored.fields["serie"].confidence, stored.fields["serie"].flag) == (0.0, None)


@pytest.mark.parametrize(("stored_code", "alerts"), [(True, 1), (False, 0)])
async def test_no_answer_at_the_cap_alerts_only_with_a_stored_code_0(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], stored_code: bool, alerts: int
) -> None:
    """BR-V01, BR-V04: no answer on the third check counts the stored code 0, and nothing without one."""
    profile_id = f"{FULL_PROFILE}-{uuid4().hex}"
    reading = _with_total(_reading(await _today(db_pool)), "ocr", 0.6)
    invoice_id = await _fetching_invoice(db_pool, profile_id, reading, rechecks=2)
    if not stored_code:
        async with db_pool.connection() as conn, conn.transaction():
            await conn.execute(
                "UPDATE invoices SET sunat_status_json = %s WHERE id = %s",
                ('{"rechecks": 2}', invoice_id),
            )

    await _run(db_pool, _config(profile_id), invoice_id, transport=_sunat_handler(validez_status=500))

    async with db_pool.connection() as conn:
        assert len(await _outbox(conn, profile_id)) == alerts


@pytest.mark.parametrize("change", ["edit", "cancel"])
async def test_a_change_during_the_call_is_not_overwritten(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], change: str
) -> None:
    """BR-V01, D246: an edit or a cancel while SUNAT is asked leaves the reading alone and alerts nobody."""
    profile_id = f"{FULL_PROFILE}-{uuid4().hex}"
    reading = _with_total(_reading(await _today(db_pool)), "ocr", 0.6)
    invoice_id = await _fetching_invoice(db_pool, profile_id, reading, rechecks=2)
    edited = replace(reading, fields={**reading.fields, "numero": _field("1")})
    answer = _sunat_handler(0)

    async def handler(request: httpx.Request) -> httpx.Response:
        if "oauth2/token" not in str(request.url):
            async with db_pool.connection() as conn, conn.transaction():
                if change == "edit":
                    await save_reading(conn, invoice_id, edited)
                else:
                    await set_state(conn, invoice_id, "CANCELLED", rule_id="BR-D06")
        return await answer.handle_async_request(request)

    await _run(db_pool, _config(profile_id), invoice_id, transport=httpx.MockTransport(handler))

    async with db_pool.connection() as conn:
        stored = await load_reading(conn, invoice_id)
        outbox = await _outbox(conn, profile_id)
    assert stored is not None
    assert stored.fields["total"].flag is None
    assert stored.value("numero") == ("1" if change == "edit" else reading.value("numero"))
    assert outbox == []
