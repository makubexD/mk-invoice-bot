"""R-A32, R-A33: ``sales`` and ``purchases`` set up and switched on from the chat (docs/turn-on.md 6 and 9).

The app's own module control, seam builders and module factories run; Google, the mailbox and the channel's
files are fakes and every name, address and amount is invented. No real account, SUNAT or mail is used.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from dataclasses import replace
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

import httpx
import pytest
import pytest_asyncio

from integration.catalog_db import clear_catalog
from integration.expenses_db import clear_expenses
from integration.expenses_fakes import FakeFolders, FakeMedia, FakeSheet
from integration.mail_rig import FakeMail, clear_mail_tables
from integration.sales_chat import add_category, add_product
from integration.settings_shop import EXAMPLE_CONFIG
from integration.task_context import task_context
from integration.test_purchases_supplier import _seed
from integration.test_turn_on_from_chat import (
    _BOOK,
    _COPY,
    _FOLDER,
    _INVOICES,
    _PROOF,
    _ROOT,
    _SPREADSHEET,
    _TABLES,
    Pool,
    _Bot,
)
from invoicebot.auth.msal_cache import AuthRequired
from invoicebot.channels.base import OutboundMessage
from invoicebot.config.loader import load_config
from invoicebot.config.models import Google
from invoicebot.kernel import store, wiring
from invoicebot.kernel.files import MediaFile
from invoicebot.kernel.mail_watch import MailWatch
from invoicebot.kernel.wiring import ModuleDeps

pytestmark = [pytest.mark.asyncio(loop_scope="session"), pytest.mark.usefixtures("empty_settings")]

_TEMPLATE = "sheetPROFORMA00000000"
_BUYER = "compras@example.com"
_YEAR = datetime.now(ZoneInfo("America/Lima")).year
_NUMBER = f"COT-{_YEAR}-001"


class _NotSignedIn:
    """The token source of an account nobody has signed in yet (turn-on step 3 not done)."""

    def __init__(self, account: str) -> None:
        self._account = account

    async def token(self) -> str:
        raise AuthRequired(self._account)


class _Rig(_Bot):
    """The turn-on bot with the company mailbox and the proforma template faked."""

    mail: FakeMail
    watches: list[MailWatch]

    fake_mail: bool = True
    mailbox_signed_out: bool = False

    def token_source(self, account: str) -> Any:
        return _NotSignedIn(account) if self.mailbox_signed_out else None

    def tune(self, deps: ModuleDeps) -> ModuleDeps:
        if deps.company_mail is None or not self.fake_mail:
            return deps
        return replace(deps, company_mail=self.mail)

    def show(self) -> str:
        """The text of every message the last step answered."""
        return " | ".join(m.text for m in self.last)

    def titles(self) -> list[str]:
        return [b.title for m in self.last for b in m.buttons]


async def _clear_operations(pool: Pool) -> None:
    """No quotation, request, number or mail state from another test."""
    await clear_mail_tables(pool)
    async with pool.connection() as conn:
        await conn.execute(
            "TRUNCATE sales_shares, sales_receipts, sales_events, sales_lines, sales_versions, sales_quotes,"
            " purchases_requests CASCADE"
        )
        await conn.execute("DELETE FROM k_numbers")


@pytest_asyncio.fixture(loop_scope="session")
async def rig(db_pool: Pool, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> AsyncIterator[_Rig]:
    """A bot with only ``admin`` on, one Google account and an empty company mailbox."""
    watches: list[MailWatch] = []

    class Kept(MailWatch):
        def __init__(self, *args: Any, **kwargs: Any) -> None:
            super().__init__(*args, **kwargs)
            watches.append(self)

    monkeypatch.setattr(wiring, "MailWatch", Kept)
    async with db_pool.connection() as conn:
        await clear_expenses(conn)
        await clear_catalog(conn)
        for table in _TABLES:
            await conn.execute(f"DELETE FROM {table}")  # noqa: S608  fixed table names, _TABLES
    await _clear_operations(db_pool)
    (tmp_path / "erp.yaml").write_text("enabled: [admin]\n", encoding="utf-8")
    cfg = load_config(EXAMPLE_CONFIG).model_copy(
        update={"google": Google(client_id="x", accounts={"owner": "o@example.com"})}
    )
    folders = FakeFolders(_ROOT)
    folders.add_top_folder(_INVOICES)
    transport = httpx.MockTransport(lambda _: httpx.Response(500))
    async with httpx.AsyncClient(transport=transport) as http:
        bot = _Rig(db_pool, tmp_path, cfg, folders, FakeSheet(), FakeMedia(), http)
        bot.id_prefix = "rehearse-"
        bot.mail = FakeMail()
        bot.watches = watches
        await bot.restart()
        yield bot
    async with db_pool.connection() as conn:
        await clear_expenses(conn)
        await clear_catalog(conn)
        await conn.execute("DELETE FROM outbox")
        await conn.execute("DELETE FROM channel_windows WHERE recipient = %s", (cfg.owner.profile,))
        for table in _TABLES:
            await conn.execute(f"DELETE FROM {table}")  # noqa: S608  fixed table names, _TABLES
    await _clear_operations(db_pool)


async def _set_up_base(rig: _Rig) -> None:
    """Turn-on steps 2 to 4: the catalog, the bank and the Gastos book, as the chat does them."""
    await rig.set_up_bank()
    await rig.datos("Gastos", "Correo de facturas", "owner")
    await rig.datos("Gastos", "Carpeta de facturas", _FOLDER.format(_INVOICES))
    await rig.datos("Gastos", "Libro de gastos", _SPREADSHEET.format(_BOOK), "2026")
    await rig.datos("Gastos", "Copia contable", _SPREADSHEET.format(_COPY), "2026")
    await rig.switch_on("Gastos")
    await rig.module_card("Catálogo")
    await rig.press("Encender")
    await rig.press("Confirmar")
    await rig.restart()


async def _sales_on(rig: _Rig) -> None:
    """Turn-on step 6 in the chat: the four "Datos", then "Encender"."""
    await _set_up_base(rig)
    await rig.datos("Ventas", "Cuenta Google", "owner")
    await rig.datos("Ventas", "Carpeta operaciones", _FOLDER.format(_ROOT))
    await rig.datos("Ventas", "Correo de la empresa", "owner")
    await rig.datos("Ventas", "Plantilla proforma", _SPREADSHEET.format(_TEMPLATE), "2026")
    await rig.switch_on("Ventas")


async def _told(rig: _Rig, watch: MailWatch) -> list[OutboundMessage]:
    """What one look at the mailbox told the chat, from the outbox."""
    ((last,),) = await _sql(rig, "SELECT coalesce(max(id), 0) FROM outbox")
    await watch.tick()
    rows = await _sql(rig, "SELECT payload_json FROM outbox WHERE id > %s ORDER BY id", last)
    return [OutboundMessage.model_validate(row[0]) for row in rows]


async def _run(rig: _Rig, name: str, key: str) -> None:
    """Run one periodic task of a module once, as its loop does."""
    assert rig.chat is not None
    module = rig.chat.front_door.registry.by_name(name)
    assert module is not None
    task = next(task for task in module.periodic if task.key == key)
    await task.run(task_context(rig.pool, module, datetime.now(UTC)))


async def _sql(rig: _Rig, statement: str, *params: Any) -> list[tuple[Any, ...]]:
    async with rig.pool.connection() as conn:
        cur = await conn.execute(statement, params)
        return [] if cur.description is None else await cur.fetchall()


async def _draft_quote(rig: _Rig) -> None:
    """A customer with one address, a product and a priced draft quotation on screen."""
    category = await add_category(rig.pool)
    await add_product(rig.pool, "Agua Ejemplo 1 L", category)
    await _sql(
        rig,
        "INSERT INTO catalog_parties (kind, short_name, currency, country, emails)"
        " VALUES ('customer', 'Cliente Uno SL', 'PEN', 'España', %s)",
        [_BUYER],
    )
    await rig.say("/ventas")
    await rig.press("Nueva cotización")
    await rig.say("uno")
    await rig.press("Es este")
    await rig.say("10 agua ejemplo 1 l")
    await rig.press("Poner precios ya")
    await rig.say("2")
    await rig.press("Usar estas")
    assert rig.titles() == ["Enviar", "Editar", "Ver PDF"]


async def test_sales_turned_on_from_the_chat_sells_gets_paid_and_lists_what_is_owed(rig: _Rig) -> None:
    """R-A33, R-Q33, R-Q38, R-Q40, R-Q41, R-Q45: step 6's first check on fakes."""
    await _sales_on(rig)
    await _draft_quote(rig)

    await rig.press("Enviar")
    watch = rig.watches[-1]
    await watch.tick()
    [draft] = rig.mail.sent
    assert draft.to == (_BUYER,)
    assert [f.name for f in draft.files] == [f"{_NUMBER}_proforma_v1.pdf"]

    ((thread,),) = await _sql(rig, "SELECT thread_id FROM sales_quotes")
    rig.mail.add(thread, sender=_BUYER, snippet="Conforme, gracias")
    [notice] = await _told(rig, watch)
    assert notice.rule_id == "VE-044"
    rig.last = [notice]
    await rig.press("Aceptó y pagó")
    await rig.say("5")
    await rig.press("Banco A")
    await rig.send_file("image/jpeg", _PROOF)
    await rig.press("Confirmar")
    assert await _sql(rig, "SELECT state, pay_state FROM sales_quotes") == [("accepted", "partial")]

    await rig.say("/ventas")
    await rig.press("Por cobrar (1)")
    assert _NUMBER in rig.titles()
    await _run(rig, "expenses", "sync")
    assert rig.sheet.writes[-1][4][:4] == (
        "BA",
        f"{datetime.now(ZoneInfo('America/Lima')):%d/%m/%Y}",
        f"Transferencia de Cliente Uno SL · {_NUMBER}",
        5,
    )


async def test_purchases_turned_on_from_the_chat_asks_orders_pays_and_files_the_invoice(rig: _Rig) -> None:
    """R-A33, R-Q56, R-Q60, R-Q65, R-Q67, R-Q72: step 9's first check on fakes."""
    await _sales_on(rig)
    await rig.switch_on("Compras")
    (alfa,), _products = await _seed(rig.pool, ["Bebidas Alfa"], ["Gaseosa A 500 ml"])
    await _sql(rig, "UPDATE catalog_parties SET quote_email = %s WHERE id = %s", "ventas@example.com", alfa)
    await rig.say("/compras")
    await rig.press("Por producto")
    await rig.say("gaseosa")
    await rig.press("Gaseosa A 500 ml")
    await rig.say("10")
    await rig.press("Otro proveedor")
    await rig.say("alfa")
    await rig.press("Bebidas Alfa")
    await rig.press("Sede")
    await rig.say("20/12")
    await rig.press("Enviar")
    watch = rig.watches[-1]
    await watch.tick()
    [asked] = rig.mail.sent
    assert asked.to == ("ventas@example.com",)

    thread = next(m.thread_id for m in rig.mail.messages.values() if m.sent)
    reply = rig.mail.add(
        thread,
        sender="ventas@example.com",
        snippet="Adjunto precios",
        verified=True,
        attachment_names=("precios.pdf",),
    )
    rig.mail.files[reply.id] = (MediaFile(b"%PDF-1.4 precios", "application/pdf", "precios.pdf"),)
    [notice] = await _told(rig, watch)
    assert notice.rule_id == "CP-019"
    rig.last = [notice]
    await rig.press("Escribir precios")
    await rig.press("Sin IGV")
    await rig.say("2")
    await rig.press("No dice")
    await rig.press("Confirmar pedido")
    assert len(rig.mail.sent) == 2
    await rig.press("Pagar")
    await rig.say("23.60")
    await rig.press("Banco A")
    await rig.send_file("image/jpeg", _PROOF)
    assert await _sql(rig, "SELECT amount, currency FROM expenses_payments") == [(Decimal("23.60"), "PEN")]
    assert await _sql(rig, "SELECT count(*) FROM expenses_expenses") == [(1,)]

    await rig.press("Listo")
    await rig.say("/compras")
    await rig.press("Por pagar (1)")
    await rig.press(_NUMBER)
    await rig.press("Ya la tengo")
    await rig.send_file("application/pdf", b"%PDF-1.4 factura")
    await rig.say("F001-7")
    await rig.say("23.60")
    assert rig.last[-1].rule_id == "CP-060"
    await rig.say("/compras")
    assert "Por pagar (0)" in rig.titles()


async def test_a_bounced_quotation_goes_back_to_draft_and_can_be_cancelled(rig: _Rig) -> None:
    """R-Q46, R-Q47: step 6's check of a mail to an address that does not exist, then "Anular" and hiding."""
    await _sales_on(rig)
    await _draft_quote(rig)
    await rig.press("Enviar")
    watch = rig.watches[-1]
    await watch.tick()
    ((thread,),) = await _sql(rig, "SELECT thread_id FROM sales_quotes")
    ((send_id,),) = await _sql(
        rig, "SELECT rfc_message_id FROM k_mail_sends WHERE state = 'sent' ORDER BY created_at DESC LIMIT 1"
    )
    rig.mail.message_ids["report-1"] = send_id
    rig.mail.add(thread, "INBOX", report=True, bounced_id="report-1", failed_to=(_BUYER,))

    [told] = await _told(rig, watch)

    assert told.rule_id == "VE-086"
    assert await _sql(rig, "SELECT state FROM sales_quotes") == [("draft",)]
    rig.last = [told]
    await rig.press("Ver tarjeta")
    await rig.press("Anular")
    await rig.press("Anular")
    assert await _sql(rig, "SELECT state FROM sales_quotes") == [("cancelled",)]
    await rig.say("/catalogo")
    await rig.press("Clientes")
    await rig.press("Cliente Uno SL")
    await rig.press("Ocultar cliente")
    await rig.press("Ocultar")
    assert await _sql(rig, "SELECT short_name, hidden_at IS NOT NULL FROM catalog_parties") == [
        ("Cliente Uno SL", True)
    ]


async def test_a_mailbox_nobody_signed_in_keeps_the_draft_and_says_so(
    rig: _Rig, caplog: pytest.LogCaptureFixture
) -> None:
    """R-Q33: step 3 skipped: the first "Enviar" fails softly, the draft stays, the log says why."""
    rig.fake_mail = False
    rig.mailbox_signed_out = True
    await _sales_on(rig)
    await _draft_quote(rig)

    await rig.press("Enviar")

    assert "No pude preparar o enviar el correo ahora" in rig.show()
    assert await _sql(rig, "SELECT state FROM sales_quotes") == [("draft",)]
    assert "SignInNeeded" in {getattr(r, "error_type", None) for r in caplog.records}


async def test_sales_turned_on_before_gastos_offers_no_payment(rig: _Rig) -> None:
    """E-D310, R-Q40: no Gastos book, so no "Registrar pago" on a sent quotation."""
    await rig.datos("Ventas", "Cuenta Google", "owner")
    await rig.datos("Ventas", "Carpeta operaciones", _FOLDER.format(_ROOT))
    await rig.datos("Ventas", "Correo de la empresa", "owner")
    await rig.datos("Ventas", "Plantilla proforma", _SPREADSHEET.format(_TEMPLATE), "2026")
    await rig.switch_on("Ventas")
    await _draft_quote(rig)
    await rig.press("Enviar")
    await rig.watches[-1].tick()
    await rig.say("/ventas")
    await rig.press("Cotizaciones")
    await rig.press(_NUMBER)

    assert await _sql(rig, "SELECT state FROM sales_quotes") == [("sent",)]
    assert "Anular" in rig.titles()
    assert "Registrar pago" not in rig.titles()


async def test_a_person_can_be_given_ventas_and_compras_once_they_are_on(rig: _Rig) -> None:
    """R-K18: the person's screen offers both areas after their modules are switched on."""
    await _sales_on(rig)
    await rig.switch_on("Compras")
    async with rig.pool.connection() as conn:
        await store.add_db_person(conn, "Ana Ejemplo", whatsapp="51999999999", now=datetime.now(UTC))
    await rig.say("/admin")
    await rig.press("Permisos")
    await rig.press("Ver permisos")
    await rig.press("Ana Ejemplo")

    titles = rig.titles()

    assert {"Dar Ventas", "Dar Compras"} <= set(titles)
    await rig.press("Dar Ventas")
    assert "Quitar Ventas" in rig.titles()
