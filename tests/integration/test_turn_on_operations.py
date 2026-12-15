"""R-A32, R-A33: ``results``, ``exports`` and ``inbox`` switched on from the chat as turn-on §7, §8, §10 say.

Each test turns on, in the chat and in manual/turn-on.md's order, what the module needs, then walks the
module's first check once. Google, the company mailbox and the channel's files are faked; every name,
number and address is invented. The accepted quotation is seeded: accepting one is the sales rehearsal's.
"""

from collections.abc import AsyncIterator, Sequence
from decimal import Decimal

import pypdfium2 as pdfium
import pytest
import pytest_asyncio

from integration import turn_on_chat
from integration.exports_chat import (
    accepted_quote,
    add_branch,
    add_person,
    add_supplier,
    clean_exports,  # noqa: F401  autouse once imported
)
from integration.inbox_chat import _empty_inbox  # noqa: F401  autouse once imported
from integration.results_chat import _no_results  # noqa: F401  autouse once imported
from integration.sales_pay_chat import clean_payments  # noqa: F401  autouse once imported
from integration.turn_on_chat import FOLDER, INVOICES, SPREADSHEET, Bot, Pool
from invoicebot.channels.base import OutboundMessage
from invoicebot.kernel.files import FileText, MediaFile
from invoicebot.kernel.text_store import delete_text

pytestmark = [pytest.mark.asyncio(loop_scope="session"), pytest.mark.usefixtures("empty_settings")]

bot = turn_on_chat.bot  # its fixture: the owner's chat with only admin on
_OPERATIONS = "folderOPER000000000000"
_PROFORMA = "sheetPROF0000000000000"
_BOOK = "sheetBOOK0000000000000"
_COPY = "sheetCOPY0000000000000"
_GUIDE = b"%PDF-1.4 guide"
_TICKET = b"%PDF-1.4 ticket"
_PROOF = b"proof"
_XML = b"<Invoice/>"
_VENDOR = "facturas@servicios-ejemplo.example"


@pytest_asyncio.fixture(autouse=True, loop_scope="session")
async def _no_letterhead(db_pool: Pool) -> AsyncIterator[None]:
    """The texts typed in "Mensajes" go; the packing tests expect the default seller."""
    yield
    async with db_pool.connection() as conn:
        for text_id in ("EM-301", "EM-304"):
            await delete_text(conn, text_id)


def _one(replies: Sequence[OutboundMessage], rule_id: str) -> OutboundMessage:
    [found] = [reply for reply in replies if reply.rule_id == rule_id]
    return found


def _fields(data: OutboundMessage) -> dict[str, str | None]:
    """What "Datos" lists: each setting and whether it is there."""
    return {b.title: b.description for b in data.buttons[:-1]}


async def _sales_on(bot: Bot) -> None:
    """Turn-on steps 2 to 6 in the chat: catalog, bank, expenses, then sales with its "Datos"."""
    await bot.switch_on("Catálogo")
    await bot.set_up_bank()
    await bot.datos("Gastos", "Correo de facturas", "owner")
    await bot.datos("Gastos", "Carpeta de facturas", FOLDER.format(INVOICES))
    await bot.datos("Gastos", "Libro de gastos", SPREADSHEET.format(_BOOK), "2026")
    await bot.datos("Gastos", "Copia contable", SPREADSHEET.format(_COPY), "2026")
    await bot.switch_on("Gastos")
    bot.folders.add_top_folder(_OPERATIONS)
    bot.sheet_tabs[_PROFORMA] = ("Cliente", "Datos")
    await bot.datos("Ventas", "Carpeta operaciones", FOLDER.format(_OPERATIONS))
    await bot.datos("Ventas", "Correo de la empresa", "owner")
    await bot.datos("Ventas", "Plantilla proforma", SPREADSHEET.format(_PROFORMA), "Cliente")
    await bot.switch_on("Ventas")


async def _another(bot: Bot, area: str | None) -> str:
    """A person added in the bot, given ``area``; the bot restarts to know them."""
    person = await add_person(bot.pool, "Ana Ejemplo", area=area)
    await bot.restart()
    return person


async def _message(bot: Bot, text_id: str, text: str) -> None:
    """ "Mensajes": find the text, "Cambiar", type it, "Guardar"."""
    await bot.say("/admin")
    await bot.press("Mensajes")
    await bot.say(text_id)
    await bot.press("Cambiar")
    await bot.say(text)
    _one(await bot.press("Guardar"), "AD-051")


async def test_results_on_after_sales_shows_a_result_the_list_and_the_month(bot: Bot) -> None:
    """R-W2, R-W5, R-W13, R-W16 to R-W18: §7 is refused before sales, then its first check."""
    await bot.module_card("Resultados")
    refused = await bot.press("Encender")
    _one(refused, "AD-618")
    assert "Antes tiene que funcionar: Ventas." in _one(refused, "AD-616").text

    await _sales_on(bot)
    await bot.switch_on("Resultados")
    _one(await bot.say("/resultados"), "RS-011")
    await bot.say("/admin")
    await bot.press("Ajustes")
    await bot.press("Gastos")
    marked = _one(await bot.press("Categorías embarque"), "AD-066")

    await accepted_quote(bot.pool, "COT-2026-001")
    asked = _one(await bot.say("/resultados"), "RS-003")
    result = _one(await bot.say("3.75"), "RS-001")
    listed = _one(await bot.press("Otros embarques"), "RS-010")
    month = _one(await bot.press("Mes"), "RS-020")
    other_admin = await _another(bot, "admin")
    refused = await bot.as_person(other_admin, "sender", "/resultados")

    assert marked.text.endswith("Agencia de carga\nFumigación\nPallets\nTransporte")
    assert "soles por 1 USD" in asked.text
    assert "COT-2026-001" in result.text
    assert "provisional" in result.text
    assert "Venta (proforma) USD 1,000.00 (T.C. 3.75): S/ 3,750.00" in result.text
    assert "COT-2026-001 · S/ 3,750.00" in listed.text
    assert "Por cobrar: USD 1,000.00" in month.text
    assert [reply.rule_id for reply in refused] == ["RS-009"]


async def _set_up_exports(bot: Bot) -> None:
    """§8 in the chat: "Datos" already holds what Ventas set; the letterhead, the seller and the anexo."""
    await _sales_on(bot)
    await bot.module_card("Embarques")
    data = _one(await bot.press("Datos"), "AD-623")
    assert _fields(data) == {"Cuenta Google": "puesto", "Carpeta operaciones": "puesto"}
    await bot.switch_on("Embarques")
    await _message(bot, "EM-301", "Empresa Ejemplo SAC · Av. Ejemplo 1, Lima")
    await _message(bot, "EM-304", "Empresa Ejemplo SAC")
    await bot.say("/admin")
    assert "Embarques" in [b.title for b in _one(await bot.press("Ajustes"), "AD-064").buttons]
    await bot.press("Empresa")
    await bot.press("Anexos")
    await bot.press("Agregar")
    await bot.say("0002")
    await bot.say("Av. Ejemplo 1, Lima")
    await bot.press("Guardar")


async def _open_card(bot: Bot) -> OutboundMessage:
    await bot.say("/embarques")
    return _one(await bot.press(_one(bot.last, "EM-001").buttons[0].title), "EM-011")


async def _loaded(bot: Bot) -> None:
    """ "Datos de carga" and "Datos de unidad", as the card asks them."""
    await bot.press("Datos de carga")
    await bot.say("abc90000002")
    await bot.press("40' HC")
    await bot.say("14/01")
    await bot.press("19:00")
    await bot.say("Valencia")
    await bot.press("Ya avisé")
    await bot.press("Datos de unidad")
    await bot.say("Contenedor: ABCU1234567\nPlaca: AAA-111")
    await bot.press("Correcto")


async def _packing_list(bot: Bot) -> tuple[OutboundMessage, OutboundMessage]:
    """The guide's PDF, then the ticket; return the guide's question and the packing list.

    The PDF goes in through "Archivos", past "Hacer guía": its sixteen questions are test_exports_guide's.
    """
    await bot.press("Archivos")
    await bot.press("Subir")
    asked = _one(await bot.press("Guía"), "EM-017")
    _one(await bot.send_file("application/pdf", _GUIDE), "EM-025")
    await _open_card(bot)
    await bot.press("Subir ticket")
    _one(await bot.send_file("application/pdf", _TICKET), "EM-041")
    await bot.press("Ver packing list")
    return asked, _one(await bot.say("7.5"), "EM-045")


async def test_exports_on_walks_a_container_to_its_packing_list(bot: Bot) -> None:
    """R-E4, R-E6, R-E8, R-E13, R-E23: §8's first check, from the question to the packing list and back."""
    await _set_up_exports(bot)
    await add_branch(bot.pool, await add_supplier(bot.pool, "Rosa Ejemplo"), "Almacén Ejemplo", anexo="0002")
    await accepted_quote(bot.pool, "COT-2026-002")
    bot.files[_GUIDE] = FileText("EG07-12 ABCU1234567 AAA-111")
    bot.files[_TICKET] = FileText("ABCU1234567 Peso Neto 22,100 kg")

    question = _one(await bot.tick("exports", "gate"), "EM-002")
    await bot.press("Confirmar")
    await bot.press("Almacén Ejemplo")
    _one(await bot.press("Rosa Ejemplo"), "EM-011")
    await _open_card(bot)
    await _loaded(bot)
    asked, listed = await _packing_list(bot)
    card = _one(await bot.press("Correcto"), "EM-011")
    [(folder, _)] = [args for called, args in bot.folders.calls if called == "create_spreadsheet"]
    pdf = bot.folders.files_in(str(folder))["COT-2026-002_packing_list.pdf"]
    printed = pdfium.PdfDocument(pdf)[0].get_textpage().get_text_bounded()
    await bot.press("Más")
    await bot.press("Anular embarque")
    [waiting] = _one(await bot.press("Anular embarque"), "EM-001").buttons

    assert "COT-2026-002" in question.text
    assert asked.text.endswith("Envíame el archivo (Guía), en foto o PDF.")
    assert "bruto 22,100 kg" in listed.text
    assert "✓ Ticket de balanza" in card.text
    assert "Empresa Ejemplo SAC" in printed
    assert "ABCU1234567" in printed
    # Cancelled, the quotation waits for a container again until Ventas cancels it too.
    assert waiting.title.startswith("COT-2026-002")
    assert waiting.id.startswith("emb_sale_")


def _invoice_mail(bot: Bot) -> None:
    """A stranger's invoice, its PDF and XML, lands in the company mailbox."""
    sent = bot.mail.add(
        "t1",
        subject="Factura F002-318",
        sender=_VENDOR,
        attachment_names=("F002-318.pdf", "F002-318.xml"),
        verified=True,
    )
    bot.mail.files[sent.id] = (
        MediaFile(b"%PDF-1.4 x", "application/pdf", "F002-318.pdf"),
        MediaFile(_XML, "application/xml", "F002-318.xml"),
    )
    bot.files[_XML] = FileText(
        "", doc="F002-318", total=Decimal("118.00"), currency="PEN", issuer="20000000001", kind="factura"
    )


async def test_inbox_lists_an_unmatched_mail_and_files_it_into_an_expense(bot: Bot) -> None:
    """R-A33, R-I1, R-I10, R-I12: the mailbox shows in inbox's own "Datos"; a stranger's mail is linked."""
    await bot.module_card("Correo sin atender")
    before = _fields(_one(await bot.press("Datos"), "AD-623"))
    await _sales_on(bot)
    await bot.module_card("Correo sin atender")
    after = _fields(_one(await bot.press("Datos"), "AD-623"))
    await bot.switch_on("Correo sin atender")
    await bot.mail_tick()  # the watcher notes where the mailbox is: older mail is not listed
    bot.files[_PROOF] = FileText("Monto: S/ 118.00\nFecha: 07/12/2026\nPara: SERVICIOS EJEMPLO")
    await bot.say("/gastos")
    await bot.press("Nuevo gasto")
    await bot.send_file("image/jpeg", _PROOF)
    await bot.press("Sin RUC")
    await bot.say("SERVICIOS EJEMPLO")
    await bot.press("Otra categoría")
    _one(await bot.press("Combustible"), "GA-008")

    _invoice_mail(bot)
    await bot.mail_tick()
    listed = _one(await bot.say("/correo"), "BZ-010")
    await bot.press("1")
    await bot.press("Vincular a un gasto")
    await bot.press("1")
    filed = _one(await bot.press("Es la factura"), "BZ-033")
    stranger = await _another(bot, None)
    refused = await bot.as_person(stranger, "sender", "/correo")

    assert before == {"Correo de la empresa": "falta"}
    assert after == {"Correo de la empresa": "puesto"}
    assert _VENDOR.replace(".", "․") in listed.text
    assert "factura archivada" in filed.text
    assert [reply.rule_id for reply in refused] == ["K-002"]


async def test_inbox_on_without_sales_takes_the_mailbox_from_its_own_datos(bot: Bot) -> None:
    """R-A33, R-I1: the company mail chosen in inbox's "Datos" is enough to turn it on."""
    await bot.datos("Correo sin atender", "Correo de la empresa", "owner")
    await bot.switch_on("Correo sin atender")

    _one(await bot.say("/correo"), "BZ-011")
