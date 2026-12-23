"""The "Captura (11)" script of ``docs/manual/live-run.md``, played on capture's own intake and jobs (E9).

Messages enter through ``handle_inbound`` and each job runs its real handler; Google and the photo
download are faked. The happy path uses a QR boleta to the owner's DNI, the shortest flow that ends
DONE without a real portal. A real photo, Drive and Sheets are [manual] in the script.
"""

from __future__ import annotations

import hashlib
from dataclasses import replace
from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path
from uuid import uuid4
from zoneinfo import ZoneInfo

import cv2
import numpy as np
import pytest

from integration.test_flow_dni import (
    EXAMPLE,
    ISSUER_RUC,
    PARSING_RULES_PATH,
    SERIE_BOLETA,
    TIPO_BOLETA,
    _config,
    _dispatch,
    _fetch,
    _Google,
    _newest_job,
    _payload,
    _read_photo,
    _route,
    _state,
    _validate,
)
from integration.test_pipeline_route import UNKNOWN_BUYER_RUC, _ocr_buyer_reading, _reading
from invoicebot.channels.base import Attachment, InboundMessage
from invoicebot.channels.buttons import button_id
from invoicebot.config.loader import load_config
from invoicebot.config.models import Config
from invoicebot.pipeline.extract import ROUTE_STEP, ExtractInputs, flows_by_profile, make_extract_handler
from invoicebot.pipeline.gaps import GapContext
from invoicebot.pipeline.handlers import EXTRACT_STEP
from invoicebot.pipeline.intake import handle_inbound
from invoicebot.pipeline.steps import DELIVER_STEP
from invoicebot.queue.jobs import enqueue
from invoicebot.states import FAILED, RECEIVED, ROUTING
from invoicebot.store.db import Pool
from invoicebot.store.invoices import (
    FileRecord,
    add_file,
    create_invoice,
    load_reading,
    save_reading,
    set_state,
)

#: One queued message: its rule id, its text and its buttons as ``(title, id)``.
Queued = tuple[str | None, str, list[tuple[str, str]]]


def _today(cfg: Config) -> str:
    return datetime.now(ZoneInfo(cfg.owner.timezone)).date().isoformat()


def _qr(cfg: Config, numero: str) -> str:
    return _payload(_today(cfg), tipo=TIPO_BOLETA, serie=SERIE_BOLETA, numero=numero)


async def _send(
    pool: Pool, cfg: Config, profile: str, text: str | None = None, button: str | None = None
) -> list[Queued]:
    """Deliver one text or button press and return what it queued for the sender."""
    message = InboundMessage(
        channel="whatsapp",
        external_id=f"ext-{uuid4().hex}",
        profile_id=profile,
        sender_role="owner",
        text=text or "",
        button_id=button,
        received_at=datetime.now(UTC),
    )
    mark = await _mark(pool, profile)
    async with pool.connection() as conn:
        await handle_inbound(
            conn,
            message,
            max_queued_per_sender=cfg.limits.max_queued_per_sender,
            media_max_bytes=cfg.limits.media.max_bytes,
            timezone=cfg.owner.timezone,
        )
    return await _queued(pool, profile, mark)


async def _mark(pool: Pool, profile: str) -> int:
    async with pool.connection() as conn:
        cur = await conn.execute('SELECT coalesce(max(id), 0) FROM outbox WHERE "to" = %s', (profile,))
        row = await cur.fetchone()
    assert row is not None
    return int(row[0])


async def _queued(pool: Pool, profile: str, after: int = 0) -> list[Queued]:
    async with pool.connection() as conn:
        cur = await conn.execute(
            'SELECT payload_json FROM outbox WHERE "to" = %s AND id > %s ORDER BY id', (profile, after)
        )
        rows = await cur.fetchall()
    return [
        (
            payload.get("rule_id"),
            str(payload["text"]),
            [(b["title"], b["id"]) for b in payload.get("buttons") or []],
        )
        for (payload,) in rows
    ]


async def test_a_photo_is_read_filed_and_announced(db_pool: Pool, tmp_path: Path) -> None:
    """live-run #1, #2, #11: BR-S09, the BR-R10 summary without buttons, then BR-D18."""
    cfg, profile = _config()

    invoice_id = await _read_photo(db_pool, cfg, profile, _qr(cfg, "82001"), tmp_path)
    [ack] = await _queued(db_pool, profile)
    assert ack[0] == "BR-S09"
    assert f"#{invoice_id}" in ack[1]

    await _route(db_pool, cfg, invoice_id)
    await _validate(db_pool, cfg, invoice_id)
    await _fetch(db_pool, cfg, invoice_id, tmp_path)
    async with _dispatch(db_pool, cfg, _Google(), tmp_path) as dispatch:
        await dispatch(await _newest_job(db_pool, invoice_id, DELIVER_STEP))

    assert await _state(db_pool, invoice_id) == ("DONE", "BR-D18")
    queued = await _queued(db_pool, profile)
    [summary] = [each for each in queued if each[0] == "BR-R10"]
    assert "➡️ Boletas a mi DNI" in summary[1]
    assert summary[2] == []  # 2: delivery has started, so no buttons (D206)
    assert queued[-1][0] == "BR-D18"
    old = await _send(db_pool, cfg, profile, button=button_id(invoice_id, "cancel"))
    assert [rule for rule, _, _ in old] == ["BR-S02"]  # 11: an old button


async def test_several_photos_in_a_row_are_held_back(db_pool: Pool) -> None:
    """live-run #1: BR-S01 once the sender's queue is full."""
    cfg, profile = _config()
    one = cfg.model_copy(update={"limits": cfg.limits.model_copy(update={"max_queued_per_sender": 1})})

    for _ in range(2):
        await _photo(db_pool, one, profile)

    assert [rule for rule, _, _ in await _queued(db_pool, profile)] == ["BR-S09", "BR-S01"]


async def test_the_same_invoice_again_is_refused(db_pool: Pool, tmp_path: Path) -> None:
    """live-run #7: BR-E04 names the first one."""
    cfg, profile = _config()
    first = await _read_photo(db_pool, cfg, profile, _qr(cfg, "82007"), tmp_path)
    await _route(db_pool, cfg, first)
    mark = await _mark(db_pool, profile)

    second = await _read_photo(db_pool, cfg, profile, _qr(cfg, "82007"), tmp_path)
    await _route(db_pool, cfg, second)

    assert await _state(db_pool, second) == ("CANCELLED", "BR-E04")
    [refused] = [text for rule, text, _ in await _queued(db_pool, profile, mark) if rule == "BR-E04"]
    assert f"(#{first})" in refused
    assert f"RUC {ISSUER_RUC}" in refused


async def test_a_blurry_photo_is_asked_for_and_the_data_typed(db_pool: Pool, tmp_path: Path) -> None:
    """live-run #8: BR-E01, then the typed lines are read."""
    cfg, profile = _config()
    invoice_id = await _read_blank(db_pool, cfg, profile, tmp_path)
    assert await _state(db_pool, invoice_id) == ("EXTRACT_FAILED", "BR-E01")
    assert (await _queued(db_pool, profile))[-1][0] == "BR-E01"

    day = f"{date.fromisoformat(_today(cfg)):%d/%m/%Y}"
    typed = f"ruc={ISSUER_RUC} serie=F001 numero=82008 fecha={day} total=49.90"
    await _send(db_pool, cfg, profile, typed.replace(" ", "\n"))

    assert (await _state(db_pool, invoice_id))[0] == ROUTING
    async with db_pool.connection() as conn:
        reading = await load_reading(conn, invoice_id)
    assert reading is not None
    assert [(reading.value(k), reading.fields[k].source) for k in ("serie", "numero")] == [
        ("F001", "user"),
        ("82008", "user"),
    ]
    assert reading.amount("total") == Decimal("49.90")


async def test_estado_and_pendientes(db_pool: Pool, tmp_path: Path) -> None:
    """live-run #5-#6: the empty lists, then one waiting invoice in both."""
    cfg, profile = _config()
    [(_, empty, _)] = await _send(db_pool, cfg, profile, "/estado")
    assert empty == "Aún no tengo comprobantes tuyos."
    [(_, nothing, _)] = await _send(db_pool, cfg, profile, "/pendientes")
    assert nothing == "No tienes comprobantes pendientes."

    invoice_id = await _read_blank(db_pool, cfg, profile, tmp_path)

    [(_, listed, _)] = await _send(db_pool, cfg, profile, "/estado")
    assert f"#{invoice_id}" in listed
    assert f"Para ver uno: /estado {invoice_id}" in listed
    [(_, one, _)] = await _send(db_pool, cfg, profile, f"/estado {invoice_id}")
    assert one.startswith(f"El comprobante #{invoice_id} está ")
    assert "Último aviso: " in one
    [(_, waiting, _)] = await _send(db_pool, cfg, profile, "/pendientes")
    assert waiting.startswith("Esto espera algo de ti:")
    assert f"#{invoice_id} · " in waiting


async def test_cancel_and_reprocess(db_pool: Pool, tmp_path: Path) -> None:
    """live-run #9-#10: the picker, a late press, /reprocesar, a typo id."""
    cfg, profile = _config()
    [(_, none, _)] = await _send(db_pool, cfg, profile, "/cancelar")
    assert none == "No tienes comprobantes que pueda cancelar."
    invoice_id = await _read_blank(db_pool, cfg, profile, tmp_path)

    [(_, refused, _)] = await _send(db_pool, cfg, profile, f"/reprocesar {invoice_id}")
    assert "esperando una mejor foto" in refused
    async with db_pool.connection() as conn:
        await set_state(conn, invoice_id, FAILED, rule_id="BR-S03")
    [(_, again, _)] = await _send(db_pool, cfg, profile, f"/reprocesar {invoice_id}")
    assert again == f"Vuelvo a intentar el comprobante #{invoice_id}."
    assert (await _state(db_pool, invoice_id))[0] == RECEIVED
    assert await _newest_job(db_pool, invoice_id, EXTRACT_STEP)
    [(rule, _, _)] = await _send(db_pool, cfg, profile, "/reprocesar 999999999")
    assert rule == "BR-S07"

    other = await _read_blank(db_pool, cfg, profile, tmp_path)
    [(_, pick, buttons)] = await _send(db_pool, cfg, profile, "/cancelar")
    assert pick == "¿Cuál quieres cancelar?"
    press = next(data for title, data in buttons if title.startswith(f"#{other}"))
    [(_, gone, _)] = await _send(db_pool, cfg, profile, button=press)
    assert gone == f"🚫 Cancelado: no registraré el comprobante #{other}."
    late = await _send(db_pool, cfg, profile, button=press)
    [(_, refused, _)] = late
    assert refused.startswith(f"El comprobante #{other} ya está ")
    assert refused.endswith("ya no se puede cancelar.")


async def _photo(pool: Pool, cfg: Config, profile: str) -> int | None:
    """Deliver one photo message; return the invoice it opened, if any."""
    message = InboundMessage(
        channel="whatsapp",
        external_id=f"ext-{uuid4().hex}",
        profile_id=profile,
        sender_role="owner",
        attachments=[Attachment(kind="photo", media_ref=uuid4().hex, mime="image/png", size=1024)],
        received_at=datetime.now(UTC),
    )
    async with pool.connection() as conn:
        result = await handle_inbound(
            conn,
            message,
            max_queued_per_sender=cfg.limits.max_queued_per_sender,
            media_max_bytes=cfg.limits.media.max_bytes,
            timezone=cfg.owner.timezone,
        )
    return result.invoice_id


async def _read_blank(pool: Pool, cfg: Config, profile: str, tmp_path: Path) -> int:
    """A photo with nothing readable on it, taken through extraction."""
    ok, encoded = cv2.imencode(".png", np.full((800, 800), 255, dtype=np.uint8))
    assert ok
    blank = tmp_path / f"{uuid4().hex}.png"
    blank.write_bytes(encoded.tobytes())
    invoice_id = await _photo(pool, cfg, profile)
    assert invoice_id is not None
    data = blank.read_bytes()
    record = FileRecord("photo", str(blank), "ref", hashlib.sha256(data).hexdigest(), len(data))
    async with pool.connection() as conn, conn.transaction():
        await add_file(conn, invoice_id, record)
        await enqueue(conn, invoice_id, EXTRACT_STEP)
    await make_extract_handler(
        pool,
        ExtractInputs(
            cfg.extraction,
            cfg.limits.media,
            PARSING_RULES_PATH,
            frozenset({cfg.owner.ruc, cfg.work.ruc}),
            cfg.routing,
            cfg.owner.ruc,
            flows_by_profile(cfg.profiles),
            data_dir=None,
        ),
        GapContext(profiles=cfg.profiles, gaps_cfg=cfg.gaps),
        helper_prefix=(),
    )(await _newest_job(pool, invoice_id, EXTRACT_STEP))
    return invoice_id


@pytest.mark.parametrize(("known", "rule"), [(True, "BR-R04"), (False, "BR-R11")])
async def test_an_unclear_buyer_is_asked_about(db_pool: Pool, known: bool, rule: str) -> None:
    """live-run #3, #6: BR-R04 with "Sí" and "Cambiar", or BR-R11 with "Corregir cliente" and "Cancelar"."""
    cfg, profile = _config()
    today = date.fromisoformat(_today(cfg))
    reading = (
        _ocr_buyer_reading(today, buyer=cfg.owner.ruc) if known else _reading(today, buyer=UNKNOWN_BUYER_RUC)
    )
    async with db_pool.connection() as conn, conn.transaction():
        invoice_id = await create_invoice(conn, profile, "whatsapp")
        await save_reading(conn, invoice_id, reading)
        await set_state(conn, invoice_id, ROUTING)
        await enqueue(conn, invoice_id, ROUTE_STEP)

    await _route(db_pool, cfg, invoice_id)

    asked = (await _queued(db_pool, profile))[-1]
    assert asked[0] == rule
    titles = [title for title, _ in asked[2]]
    assert titles[-1] == "Cancelar"
    assert titles[:-1] == (["Sí", "Cambiar"] if known else ["Corregir cliente"])
    [(_, waiting, _)] = await _send(db_pool, cfg, profile, "/pendientes")
    assert f"#{invoice_id} · " in waiting


async def test_corregir_asks_the_field_and_shows_the_summary_again(db_pool: Pool, tmp_path: Path) -> None:
    """live-run #2, #4, #6: "Sí" answers the waiting question; a printed reading offers "Corregir"."""
    cfg, profile = _config()
    async with db_pool.connection() as conn, conn.transaction():
        invoice_id = await create_invoice(conn, profile, "whatsapp")
        today = date.fromisoformat(_today(cfg))
        reading = _ocr_buyer_reading(today, buyer=cfg.owner.ruc)
        total = replace(reading.fields["total"], source="ocr")
        await save_reading(conn, invoice_id, replace(reading, fields={**reading.fields, "total": total}))
        await set_state(conn, invoice_id, ROUTING)
        await enqueue(conn, invoice_id, ROUTE_STEP)
    await _route(db_pool, cfg, invoice_id)
    [yes, _, _] = (await _queued(db_pool, profile))[-1][2]

    await _send(db_pool, cfg, profile, button=yes[1])
    await _route(db_pool, cfg, invoice_id)
    await _validate(db_pool, cfg, invoice_id)
    await _fetch(db_pool, cfg, invoice_id, tmp_path)

    [summary] = [each for each in await _queued(db_pool, profile) if each[0] == "BR-R01"]
    assert [title for title, _ in summary[2]] == ["✏️ Corregir", "✖️ Anular"]
    [(_, which, fields)] = await _send(db_pool, cfg, profile, button=summary[2][0][1])
    assert "¿qué dato corrijo?" in which
    total_button = next(data for title, data in fields if title == "✏️ total")
    await _send(db_pool, cfg, profile, button=total_button)
    await _send(db_pool, cfg, profile, "45.50")
    mark = await _mark(db_pool, profile)
    await _route(db_pool, cfg, invoice_id)
    await _validate(db_pool, cfg, invoice_id)
    await _fetch(db_pool, cfg, invoice_id, tmp_path)

    again = (await _queued(db_pool, profile, mark))[0][1]
    assert "Total: S/ 45.50" in again
    assert "tú: total" in again


async def test_a_sender_without_the_flow_is_refused(db_pool: Pool) -> None:
    """live-run precondition: BR-R05 for a profile that may not use the invoice's flow (R-3.8)."""
    cfg, profile = _config()
    example = load_config(EXAMPLE)
    limited = cfg.model_copy(update={"profiles": {profile: example.profiles["asistente"]}})
    async with db_pool.connection() as conn, conn.transaction():
        invoice_id = await create_invoice(conn, profile, "whatsapp")
        today = date.fromisoformat(_today(cfg))
        await save_reading(conn, invoice_id, _reading(today, buyer=cfg.work.ruc))  # not her flow
        await set_state(conn, invoice_id, ROUTING)
        await enqueue(conn, invoice_id, ROUTE_STEP)

    await _route(db_pool, limited, invoice_id)

    assert await _state(db_pool, invoice_id) == ("CANCELLED", "BR-R05")
    [(_, text, _)] = await _queued(db_pool, profile)
    assert text.startswith("No tienes permiso para registrar comprobantes de ")
