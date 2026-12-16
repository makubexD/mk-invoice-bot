"""Our own invoice and dispatch guide on a sale without a shipment, on both channels (R-Q79)."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from integration.catalog_chat import (  # noqa: F401  clean_catalog_chat is autouse once imported
    CHANNELS,
    DB_PERSON,
    SENDER,
    CatalogChat,
    Channel,
    clean_catalog_chat,
)
from integration.expenses_fakes import FakeFolders, FakeMedia
from integration.sales_chat import OPERATIONS, sales_chat, sales_deps
from integration.test_sales_card import _quote, clean_sales  # noqa: F401  clean_sales is autouse
from invoicebot.store.db import Pool

pytestmark = pytest.mark.asyncio(loop_scope="session")

_NUMBER = "COT-2027-0001"
_ROOT = "example-operations-folder-id"
_XML = b"<?xml version='1.0'?><Invoice/>"
_PDF = b"%PDF-1.4 guia"


async def _sql(pool: Pool, query: str, *params: object) -> list[Any]:
    async with pool.connection() as conn:
        cursor = await conn.execute(query, params)
        return await cursor.fetchall() if cursor.description else []


async def _hold(pool: Pool, quote_id: int) -> None:
    """What opening a shipment does to the quotation (R-E20)."""
    await _sql(pool, "UPDATE sales_quotes SET held_at = now(), agreed_version = 1 WHERE id = %s", quote_id)


class _Sale:
    """One accepted sale, the chat that works on it and the fake Drive."""

    def __init__(self, chat: CatalogChat, quote_id: int, folders: FakeFolders, media: FakeMedia) -> None:
        self.chat = chat
        self.quote_id = quote_id
        self.folders = folders
        self.media = media

    async def ask(self, kind: str) -> Any:
        return await self.chat.press(f"ven_attachkind_{self.quote_id}_{kind}")

    async def files(self, subfolder: str) -> dict[str, bytes]:
        """What the sale's subfolder holds; nothing when no folder was made."""
        folder_id: str = _ROOT
        for name in (f"{_NUMBER}_Cliente {_NUMBER}", subfolder):
            found = await self.folders.child(folder_id, name)
            if found is None:
                return {}
            folder_id = found.id
        return self.folders.files_in(folder_id)

    async def audited(self, pool: Pool) -> list[tuple[str, str]]:
        rows = await _sql(
            pool,
            "SELECT detail->>'kind', detail->>'name' FROM k_audit "
            "WHERE action = 'own_document' AND subject = %s ORDER BY id",
            f"quote:{_NUMBER}",
        )
        return [(kind, name) for kind, name in rows]


async def _sale(pool: Pool, tmp_path: Path, channel: Channel) -> _Sale:
    await _sql(pool, "DELETE FROM k_audit WHERE subject = %s", f"quote:{_NUMBER}")
    quote_id = await _quote(pool, _NUMBER, "accepted")
    folders = FakeFolders(OPERATIONS)
    folders.add_top_folder(_ROOT)
    deps = sales_deps(folders=folders)
    chat = sales_chat(pool, tmp_path, channel, deps=deps)
    await chat.send("/ventas")
    assert isinstance(deps.media, FakeMedia)
    return _Sale(chat, quote_id, folders, deps.media)


@pytest.mark.parametrize("channel", CHANNELS)
async def test_the_invoice_and_the_guide_are_filed_as_a_shipments_are(
    db_pool: Pool, tmp_path: Path, channel: Channel
) -> None:
    """R-Q79: each in its folder under its name, a second one numbered, audited and linked."""
    sale = await _sale(db_pool, tmp_path, channel)
    card = await sale.chat.press(f"ven_open_{sale.quote_id}")
    assert "Factura o guía" in [b.title for b in card[-1].buttons]
    which = await sale.chat.press(f"ven_attach_{sale.quote_id}")
    assert which[-1].rule_id == "VE-183"
    assert [b.title for b in which[-1].buttons] == ["Factura", "Guía", "Volver"]

    assert (await sale.ask("invoice"))[-1].rule_id == "VE-184"
    saved = await sale.chat.send_file("f.xml", "application/xml", _XML)
    await sale.ask("invoice")
    await sale.chat.send_file("f.xml", "text/xml", _XML)
    await sale.ask("guide")
    await sale.chat.send_file("g.pdf", "application/pdf", _PDF)

    assert saved[-1].rule_id == "VE-186"
    assert f"{_NUMBER}_Factura.xml" in saved[-1].text
    assert "https://" in saved[-1].text
    assert await sale.files("4_Documentos") == {
        f"{_NUMBER}_Factura.xml": _XML,
        f"{_NUMBER}_Factura_2.xml": _XML,
    }
    assert await sale.files("3_Carga") == {f"{_NUMBER}_Guía.pdf": _PDF}
    assert await sale.audited(db_pool) == [
        ("invoice", f"{_NUMBER}_Factura.xml"),
        ("invoice", f"{_NUMBER}_Factura_2.xml"),
        ("guide", f"{_NUMBER}_Guía.pdf"),
    ]


@pytest.mark.parametrize("channel", CHANNELS)
@pytest.mark.parametrize(
    "case",
    [
        ("image/jpeg", b"\xff\xd8\xff", None, "VE-185"),
        ("application/zip", b"PK", None, "VE-185"),
        ("application/pdf", b"<html>not a pdf</html>", None, "VE-185"),
        ("application/xml", b"%PDF-1.4 not xml", None, "VE-185"),
        ("application/pdf", b"%PDF-" + bytes(10 * 1024 * 1024), None, "VE-185"),
        ("application/pdf", _PDF, "put_file", "VE-187"),
        ("application/pdf", _PDF, "media", "VE-187"),
    ],
)
async def test_a_file_that_cannot_be_saved_records_nothing(
    db_pool: Pool, tmp_path: Path, channel: Channel, case: tuple[str, bytes, str | None, str]
) -> None:
    """R-Q79: VE-185 or VE-187, nothing in Drive or the audit log, and the same step takes the next file."""
    mime, data, broken, answer = case
    sale = await _sale(db_pool, tmp_path, channel)
    await sale.ask("invoice")
    if broken == "media":
        sale.media.fail()
    elif broken is not None:
        sale.folders.fail(broken)

    refused = await sale.chat.send_file("f", mime, data)

    assert refused[-1].rule_id == answer
    assert await sale.files("4_Documentos") == {}
    assert await sale.audited(db_pool) == []
    assert (await sale.chat.send("hola"))[-1].rule_id == "VE-184"
    assert (await sale.chat.send_file("f.pdf", "application/pdf", _PDF))[-1].rule_id == "VE-186"


@pytest.mark.parametrize("channel", CHANNELS)
async def test_a_shipment_opened_meanwhile_takes_the_files_instead(
    db_pool: Pool, tmp_path: Path, channel: Channel
) -> None:
    """R-Q79: with a shipment the card has no "Factura o guía" and an open step saves nothing."""
    sale = await _sale(db_pool, tmp_path, channel)
    await sale.ask("guide")
    await _hold(db_pool, sale.quote_id)

    answered = await sale.chat.send_file("g.pdf", "application/pdf", _PDF)

    assert [r.rule_id for r in answered] == ["VE-188", "VE-051"]
    assert "Factura o guía" not in [b.title for b in answered[-1].buttons]
    assert await sale.files("3_Carga") == {}
    assert await sale.audited(db_pool) == []
    assert (await sale.chat.press(f"ven_attach_{sale.quote_id}"))[-1].rule_id == "VE-051"


@pytest.mark.parametrize("state", ["draft", "sent", "lapsed", "cancelled"])
async def test_a_quotation_that_is_not_a_sale_takes_no_file(
    db_pool: Pool, tmp_path: Path, state: str
) -> None:
    """R-Q79: only an accepted quotation; an older button shows the card."""
    quote_id = await _quote(db_pool, _NUMBER, state)
    chat = sales_chat(db_pool, tmp_path, CHANNELS[0])
    await chat.send("/ventas")

    answered = await chat.press(f"ven_attachkind_{quote_id}_invoice")

    assert answered[-1].rule_id == "VE-051"
    assert "Factura o guía" not in [b.title for b in answered[-1].buttons]


@pytest.mark.parametrize("channel", CHANNELS)
async def test_a_sale_cancelled_meanwhile_saves_nothing(
    db_pool: Pool, tmp_path: Path, channel: Channel
) -> None:
    """R-Q79: VE-188 and the card; nothing in Drive or the audit log."""
    sale = await _sale(db_pool, tmp_path, channel)
    await sale.ask("invoice")
    await _sql(db_pool, "UPDATE sales_quotes SET state = 'cancelled' WHERE id = %s", sale.quote_id)

    answered = await sale.chat.send_file("f.pdf", "application/pdf", _PDF)

    assert [r.rule_id for r in answered] == ["VE-188", "VE-051"]
    assert await sale.files("4_Documentos") == {}
    assert await sale.audited(db_pool) == []


async def test_another_sellers_sale_takes_no_file(db_pool: Pool, tmp_path: Path) -> None:
    """R-Q49, R-Q79: its buttons answer nothing."""
    theirs = await _quote(db_pool, _NUMBER, "accepted", by=DB_PERSON)
    chat = sales_chat(db_pool, tmp_path, CHANNELS[0], sender=SENDER)
    await chat.ready()
    await _sql(
        db_pool,
        "INSERT INTO k_grants (profile_id, area, granted_by) VALUES (%s, 'ventas', 'example') "
        "ON CONFLICT DO NOTHING",
        SENDER,
    )
    await chat.send("/ventas")

    for button_id in (f"ven_attach_{theirs}", f"ven_attachkind_{theirs}_invoice"):
        replies = await chat.press(button_id)
        assert not [r for r in replies if (r.rule_id or "").startswith("VE-")]
