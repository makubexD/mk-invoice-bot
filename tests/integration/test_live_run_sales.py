"""docs/manual/live-run.md, "Ventas": the script played end to end on both channels (E9).

[manual] parts: opening the PDF and the mail on a real Gmail and Drive.
"""

from __future__ import annotations

from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest

from integration.catalog_chat import (  # noqa: F401  clean_catalog_chat is autouse once imported
    CHANNELS,
    OWNER,
    SENDER,
    CatalogChat,
    Channel,
    Replies,
    clean_catalog_chat,
)
from integration.expenses_fakes import FakeFolders, FakeSheet
from integration.mail_rig import FakeMail
from integration.sales_chat import OPERATIONS, add_category, add_product, sales_chat, sales_deps
from integration.sales_pay_chat import clean_payments, pay_chat  # noqa: F401  autouse once imported
from invoicebot.kernel import wiring
from invoicebot.kernel.files import MediaFile
from invoicebot.kernel.mail_watch import MailWatch
from invoicebot.kernel.store import db_now, grant
from invoicebot.modules import AVAILABLE
from invoicebot.modules.catalog import parties, prices
from invoicebot.modules.sales import proforma

pytestmark = pytest.mark.asyncio(loop_scope="session")

BUYER = "prueba@example.com"
_BOOK = "SELECT sheet_code, concept, in_usd FROM expenses_book_rows"
_CONCEPT = "Transferencia de Cliente Uno SL · COT-2026-001"
PHOTO = b"synthetic photo"


class Walk:
    """The script's set-up (a customer, a product with a supplier price) and one person's chat."""

    def __init__(self, pool: Any, tmp_path: Path, channel: Channel) -> None:
        self.pool = pool
        self.tmp_path = tmp_path
        self.channel = channel
        self.mail = FakeMail()
        self.sheet = FakeSheet()
        self.folders = FakeFolders(OPERATIONS)
        self.folders.add_top_folder("example-operations-folder-id")
        self.watches: list[MailWatch] = []
        self.chat: CatalogChat
        self.last = Replies()

    async def set_up(self, *, emails: tuple[str, ...] = (BUYER,), expenses: bool = True) -> None:
        category = await add_category(self.pool)
        product = await add_product(self.pool, "Inca Kola 500 ml", category)
        await self.sql(
            "INSERT INTO catalog_parties (kind, short_name, currency, country, emails)"
            " VALUES ('customer', 'Cliente Uno SL', 'USD', 'España', %s)",
            list(emails),
        )
        async with self.pool.connection() as conn:
            new = parties.NewSupplier(
                "20000000001", "Proveedor Uno", None, None, None, None, "unverified", None, (category,)
            )
            now = await db_now(conn)
            supplier = await parties.add_supplier(conn, new, actor=OWNER, now=now)
            price = prices.NewPrice(
                product, supplier.id, Decimal("1.00"), "USD", "caja", now.date(), "typed", OWNER
            )
            await prices.add_price(conn, price, actor=OWNER, now=now)
        self.chat = self.another(expenses=expenses)

    def another(self, sender: str = OWNER, *, expenses: bool = True) -> CatalogChat:
        deps = sales_deps(self.folders, self.sheet, self.mail)
        build = pay_chat if expenses else sales_chat
        return build(self.pool, self.tmp_path, self.channel, sender=sender, deps=deps)

    async def sql(self, statement: str, *params: Any) -> list[tuple[Any, ...]]:
        async with self.pool.connection() as conn:
            cur = await conn.execute(statement, params)
            return [] if cur.description is None else await cur.fetchall()

    async def say(self, text: str) -> Replies:
        self.last = await self.chat.send(text)
        return self.last

    async def tap(self, title: str) -> Replies:
        found = [b.id for s in self.last for b in s.buttons if b.title.startswith(title)]
        assert found, f"no button {title!r} in {self.titles()} after {self.rules()}"
        self.last = await self.chat.press(found[0])
        return self.last

    async def press(self, name: str, quote: int) -> Replies:
        self.last = await self.chat.press(f"ven_{name}_{quote}")
        return self.last

    async def file(self, name: str) -> Replies:
        self.last = await self.chat.send_file(name, "image/jpeg", PHOTO + name.encode())
        return self.last

    def rules(self) -> list[str | None]:
        return [s.rule_id for s in self.last]

    def titles(self) -> list[str]:
        return [b.title for s in self.last for b in s.buttons]

    def text(self) -> str:
        return "\n".join(s.text for s in self.last)

    async def quote(self, number: int = 1) -> int:
        rows = await self.sql("SELECT id FROM sales_quotes ORDER BY id")
        return int(rows[number - 1][0])

    async def told(self) -> list[dict[str, Any]]:
        """Run one watch pass and return the payloads it queued."""
        ((before,),) = await self.sql("SELECT coalesce(max(id), 0) FROM outbox")
        await self.watches[0].tick()
        rows = await self.sql("SELECT payload_json FROM outbox WHERE id > %s ORDER BY id", before)
        return [row[0] for row in rows]


@pytest.fixture
def walk(db_pool: Any, tmp_path: Path, channel: Channel, monkeypatch: pytest.MonkeyPatch) -> Walk:
    made = Walk(db_pool, tmp_path, channel)

    class Kept(MailWatch):
        def __init__(self, *args: Any, **kwargs: Any) -> None:
            super().__init__(*args, **kwargs)
            made.watches.append(self)

    monkeypatch.setattr(wiring, "MailWatch", Kept)
    return made


async def _draft(walk: Walk, quantity: str = "100") -> None:
    """Steps #1 to #5 up to the card, checking the script's replies."""
    await walk.say("/ventas")  # 1
    assert walk.rules() == ["VE-001"]
    await walk.tap("Nueva cotización")  # 2
    assert walk.rules() == ["VE-002"]
    await walk.say("uno")  # 3
    assert walk.rules() == ["VE-003"]
    await walk.tap("Es este")
    assert walk.rules() == ["VE-006"]
    await walk.say(f"{quantity} inca kola 500 ml")  # 4
    assert walk.rules() == ["VE-007"], (walk.text(), walk.titles())


async def _priced(walk: Walk, price: str = "inca kola a 1.50") -> None:
    """#5: suggested prices, typed prices and the terms, up to the card."""
    await walk.tap("Poner precios ya")
    assert "VE-019" in walk.rules() or "VE-018" in walk.rules(), walk.rules()
    await walk.tap("Escribir precios")
    await walk.say(price)
    assert "VE-029" in walk.rules(), (walk.rules(), walk.text())
    await walk.tap("Usar estas")
    assert walk.rules()[-2:] == ["VE-031", "VE-032"]


async def _sent(walk: Walk) -> int:
    """A sent quotation and the watch past its first look; returns its id."""
    await _draft(walk)
    await _priced(walk)
    await walk.tap("Enviar")
    assert "VE-038" in walk.rules(), (walk.rules(), walk.text())
    await walk.watches[0].tick()
    return await walk.quote()


async def _replied(walk: Walk) -> dict[str, Any]:
    """#13: the customer answers in the thread with a file; return what the creator is told."""
    ((thread,),) = await walk.sql("SELECT thread_id FROM sales_quotes ORDER BY id LIMIT 1")
    mail = walk.mail.add(
        thread, sender=BUYER, snippet="Conforme", attachment_names=("orden.pdf",), verified=True
    )
    walk.mail.files[mail.id] = (MediaFile("orden.pdf", "application/pdf", b"%PDF-1"),)
    notices = await walk.told()
    assert {n["rule_id"] for n in notices} == {"VE-044"}, notices
    return notices[0]


async def _pay(walk: Walk, quote: int, amount: str, evidence: str) -> None:
    """#15: amount, account, evidence and the summary."""
    await walk.press("pay", quote)
    assert walk.rules() == ["VE-054"]
    await walk.say(amount)
    assert walk.rules() == ["VE-055"]
    assert "Efectivo" in walk.titles()
    await walk.tap("Banco A Dólares")
    assert walk.rules() == ["VE-057"]
    await walk.file(evidence)
    assert walk.rules() == ["VE-059"]
    assert walk.titles() == ["Confirmar", "Cambiar fecha", "Cambiar"]


@pytest.mark.parametrize("channel", CHANNELS)
async def test_the_quotation_script(walk: Walk) -> None:
    """live-run #1-#7, #11, #13-#19 (R-Q20 to R-Q46): quote, send, reply, pay, correct."""
    await walk.set_up()
    quote = await _quote_and_send_steps(walk)
    await _reply_steps(walk)
    await _payment_steps(walk, quote)
    await _new_version_steps(walk, quote)


async def _quote_and_send_steps(walk: Walk) -> int:
    """live-run #1-#7 and #11."""
    await _draft(walk)
    assert any("1_Cotizacion" in str(c) for c in walk.folders.calls)  # 3
    await _priced(walk)

    await walk.tap("Ver PDF")  # 6
    assert walk.rules() == ["VE-043"]

    quote = await walk.quote()
    await walk.press("edit", quote)  # 7
    assert walk.rules() == ["VE-033"]
    assert walk.titles() == ["Precios", "Cantidades", "Condiciones de pago", "Validez", "Volver"]
    await walk.tap("Validez")
    assert walk.rules() == ["VE-034"]
    await walk.say("5")
    assert walk.rules() == ["VE-032"]

    await walk.tap("Enviar")  # 11
    assert walk.rules() == ["VE-038"], (walk.rules(), walk.text())
    [mail] = walk.mail.sent
    assert mail.subject == "[COT-2026-001] Cotización · Cliente Uno SL"
    assert mail.to == (BUYER,)
    ((state,),) = await walk.sql("SELECT state FROM sales_quotes")
    assert state == "sent"
    await walk.chat.press(f"ven_send_{quote}")  # a repeat press sends nothing
    assert len(walk.mail.sent) == 1
    await walk.watches[0].tick()
    return quote


async def _reply_steps(walk: Walk) -> None:
    """live-run #13 and #14."""
    notice = await _replied(walk)  # 13
    assert [b["title"] for b in notice["buttons"]] == ["Aceptó y pagó", "Aceptó, sin pago", "Otra cosa"]
    accept = next(b["id"] for b in notice["buttons"] if b["title"] == "Aceptó, sin pago")
    walk.last = await walk.chat.press(accept)  # 14
    assert walk.rules() == ["VE-047"]
    assert walk.titles() == ["Ver hilo", "Listo"]
    assert len(walk.mail.sent) == 1


async def _payment_steps(walk: Walk, quote: int) -> None:
    """live-run #15-#17 and #19."""
    await _pay(walk, quote, "100", "voucher.jpg")  # 15
    await walk.tap("Confirmar")
    assert walk.rules() == ["VE-061"]  # 16
    assert "faltan USD 50.00" in walk.text()
    assert walk.titles() == ["Sigue debiendo", "Cerrar con nota", "Corregir monto"]
    assert await walk.sql(_BOOK) == [("BANCOAD", _CONCEPT, Decimal("100.00"))]

    await walk.tap("Corregir monto")  # 19
    assert walk.rules() == ["VE-075"], (walk.rules(), walk.text())
    await walk.say("90")
    await walk.tap("Banco A Dólares")
    assert walk.rules() == ["VE-057"]
    await walk.file("voucher3.jpg")
    assert walk.rules() == ["VE-059"], (walk.rules(), walk.text())
    await walk.tap("Confirmar")
    assert "VE-076" in walk.rules()
    assert await walk.sql(_BOOK) == [("BANCOAD", _CONCEPT, Decimal("90.00"))]

    await _pay(walk, quote, "100", "voucher2.jpg")  # 17
    await walk.tap("Confirmar")
    assert walk.rules() == ["VE-063"]
    assert "Queda a favor" in walk.titles()
    await walk.tap("Queda a favor")
    assert walk.rules() == ["VE-067"]


async def _new_version_steps(walk: Walk, quote: int) -> None:
    """live-run #18."""
    await walk.press("open", quote)  # 18
    await walk.tap("Nueva versión")
    assert walk.rules() == ["VE-049"], (walk.rules(), walk.text())
    await walk.tap("Precios")
    await walk.say("inca kola a 2.00")
    assert walk.rules() == ["VE-024", "VE-029"], (walk.rules(), walk.text())
    await walk.tap("Usar estas")
    await walk.tap("Enviar")
    assert walk.rules() == ["VE-042"], (walk.rules(), walk.text())
    assert len(walk.mail.sent) == 2


@pytest.mark.parametrize("channel", CHANNELS)
async def test_missing_price_and_hand_edit_stop_the_send(walk: Walk) -> None:
    """live-run #8, #9 (R-Q29, R-Q31): no line leaves unpriced, a hand edit is shown first."""
    await walk.set_up()
    await _draft(walk)
    quote = await walk.quote()
    await walk.press("send", quote)  # 8
    assert walk.rules() == ["VE-027"]
    assert walk.titles() == ["Escribir precio", "Quitar línea"]
    assert walk.mail.sent == []

    await walk.tap("Escribir precio")
    await walk.say("1.50")
    if "VE-029" in walk.rules():
        await walk.tap("Usar estas")
    assert walk.rules()[-1] == "VE-032", (walk.rules(), walk.text())

    ((file_id,),) = await walk.sql("SELECT file_id FROM sales_versions")
    walk.sheet.named[file_id, proforma.TERMS] = [["Escrito a mano"]]
    await walk.tap("Enviar")  # 9
    assert walk.rules() == ["VE-040"]
    assert walk.titles() == ["Enviar así", "Ver PDF", "Cancelar"]
    await walk.tap("Cancelar")
    assert walk.mail.sent == []


@pytest.mark.parametrize("channel", CHANNELS)
async def test_no_customer_email_sends_nothing(walk: Walk) -> None:
    """live-run #10 (R-Q33): VE-039."""
    await walk.set_up(emails=())
    await _draft(walk)
    await _priced(walk)
    await walk.tap("Enviar")
    assert walk.rules() == ["VE-039"]
    assert walk.mail.sent == []


@pytest.mark.parametrize("channel", CHANNELS)
async def test_the_admin_is_told_and_sees_who_answered(walk: Walk) -> None:
    """live-run #12, #14 edge (R-Q33, R-Q39): VE-088 to the admin, VE-048 to the second presser."""
    await walk.set_up()
    admin = walk.chat
    walk.chat = walk.another(SENDER)
    await walk.chat.ready()
    async with walk.pool.connection() as conn:
        await grant(conn, SENDER, "ventas", OWNER, await db_now(conn))
    await walk.sql(
        "INSERT INTO k_people (profile_id, display_name, source, email, created_at)"
        " VALUES (%s, 'Daniel', 'config', 'daniel@example.com', now())"
        " ON CONFLICT (profile_id) DO UPDATE SET email = excluded.email",
        SENDER,
    )
    ((before,),) = await walk.sql("SELECT coalesce(max(id), 0) FROM outbox")
    await _sent(walk)
    queued = await walk.sql("SELECT payload_json FROM outbox WHERE id > %s ORDER BY id", before)
    assert "VE-088" in [row[0]["rule_id"] for row in queued]

    notice = await _replied(walk)
    accept = next(b["id"] for b in notice["buttons"] if b["title"] == "Aceptó, sin pago")
    await walk.chat.press(accept)
    second = await admin.press(accept)
    assert [s.rule_id for s in second] == ["VE-048"]


@pytest.mark.parametrize("channel", CHANNELS)
async def test_a_bounce_goes_back_to_draft(walk: Walk) -> None:
    """live-run #20 (R-Q46): VE-086, "Corregir correo" asks VE-087."""
    await walk.set_up(emails=("noexiste@example.invalid",))
    await _sent(walk)
    ((thread,),) = await walk.sql("SELECT thread_id FROM sales_quotes")
    ((send_id,),) = await walk.sql(
        "SELECT rfc_message_id FROM k_mail_sends WHERE state = 'sent' ORDER BY created_at DESC LIMIT 1"
    )
    walk.mail.message_ids["<report@mail.example.com>"] = send_id
    walk.mail.add(
        thread,
        "INBOX",
        report=True,
        bounced_id="<report@mail.example.com>",
        failed_to=("noexiste@example.invalid",),
    )
    [notice] = await walk.told()
    assert notice["rule_id"] == "VE-086"
    titles = [b["title"] for b in notice["buttons"]]
    assert titles == ["Corregir correo", "Ver tarjeta", "Más tarde"]
    walk.last = await walk.chat.press(notice["buttons"][0]["id"])
    assert walk.rules() == ["VE-087"]
    await walk.say(BUYER)
    ((state, emails),) = await walk.sql(
        "SELECT q.state, p.emails FROM sales_quotes q JOIN catalog_parties p ON p.id = q.customer_id"
    )
    assert state == "draft"
    assert BUYER in emails


@pytest.mark.parametrize("channel", CHANNELS)
async def test_cancel_draft_and_sent(walk: Walk) -> None:
    """live-run #21 (R-Q47): VE-080 and VE-081, the number stays taken, nothing is mailed."""
    await walk.set_up()
    await _draft(walk)
    await walk.press("cancel", await walk.quote())
    assert walk.rules() == ["VE-080"]
    await walk.tap("Anular")
    assert walk.rules() == ["VE-084"]

    await _draft(walk)
    await _priced(walk)
    await walk.tap("Enviar")
    ((number,),) = await walk.sql("SELECT number FROM sales_quotes ORDER BY id DESC LIMIT 1")
    assert number == "COT-2026-002"
    await walk.press("cancel", await walk.quote(2))
    assert walk.rules() == ["VE-081"]
    assert "Solo anular" in walk.titles()
    await walk.tap("Solo anular")
    assert walk.rules() == ["VE-084"]
    assert len(walk.mail.sent) == 1


@pytest.mark.parametrize("channel", CHANNELS)
async def test_cancel_a_paid_quotation_and_the_owed_list(walk: Walk) -> None:
    """live-run #22, #23 (R-Q45, R-Q47): Por cobrar, the reminder draft, then VE-082 and VE-083."""
    await walk.set_up()
    quote = await _sent(walk)
    notice = await _replied(walk)
    await walk.chat.press(next(b["id"] for b in notice["buttons"] if b["title"] == "Aceptó, sin pago"))

    await walk.say("/ventas")  # 23
    await walk.tap("Por cobrar")
    assert walk.rules() == ["VE-071"], (walk.rules(), walk.text())
    await walk.tap("COT-2026-001")
    assert walk.rules() == ["VE-073"], (walk.rules(), walk.text())
    assert "Recordar cliente" in walk.titles()
    drafts = len(walk.mail.drafts)
    await walk.tap("Recordar cliente")
    assert walk.rules() == ["VE-074"], (walk.rules(), walk.text())
    assert len(walk.mail.drafts) == drafts + 1
    assert len(walk.mail.sent) == 1

    await _pay(walk, quote, "150", "voucher.jpg")
    await walk.tap("Confirmar")
    writes = len(walk.sheet.writes)
    await walk.press("cancel", quote)  # 22
    assert walk.rules() == ["VE-082"], (walk.rules(), walk.text())
    assert walk.titles() == ["Devolución", "Queda a favor", "Otro"]
    await walk.tap("Devolución")
    assert walk.rules() == ["VE-083"], (walk.rules(), walk.text())
    assert len(walk.sheet.writes) == writes

    await walk.say("/ventas")
    await walk.tap("Por cobrar")
    assert walk.rules() == ["VE-072"]

    await walk.say("/catalogo")  # 24
    await walk.tap("Clientes")
    await walk.tap("Cliente Uno SL")
    await walk.tap("Ocultar cliente")
    await walk.tap("Ocultar")
    assert "CA-195" in walk.rules(), (walk.rules(), walk.titles())


@pytest.mark.parametrize("channel", CHANNELS)
async def test_without_ventas_or_with_sales_off(walk: Walk) -> None:
    """live-run precondition (R-Q4): no "Ventas" gets K-002; with expenses off no "Registrar pago"."""
    await walk.set_up(expenses=False)
    other = walk.another(SENDER, expenses=False)
    refused = await other.send("/ventas")
    assert [s.rule_id for s in refused] == ["K-002"]
    await _sent(walk)
    await walk.press("open", await walk.quote())
    assert "Registrar pago" not in walk.titles()


@pytest.mark.parametrize("channel", CHANNELS)
async def test_module_off(walk: Walk) -> None:
    """live-run precondition (R-Q1): with ``sales`` off, /ventas opens no sales menu."""
    factories = {name: AVAILABLE[name] for name in ("admin", "catalog")}
    chat = CatalogChat(
        walk.pool, walk.tmp_path, walk.channel, factories=factories, deps=sales_deps(), sender=OWNER
    )
    replies = await chat.send("/ventas")
    assert [s.rule_id for s in replies] == [None]
    assert "/ayuda" in replies[0].text
