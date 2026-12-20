"""R-A32, R-A33, R-A34: ``bank`` and ``expenses`` set up and switched on from the chat work after the restart.

The app's own module control, seam builders and module factories run, put together as the app's startup
does; Google, the channel's files and the secret store are faked. No real account, RUC or document is used.
"""

from datetime import UTC, datetime

import pytest

from bank_pdfs import month_lines_of, statement_pdf
from integration import turn_on_chat
from integration.turn_on_chat import FOLDER, INVOICES, PASSWORD, SPREADSHEET, Bot
from invoicebot.kernel.files import FileText
from invoicebot.modules.bank.coverage import last_closed
from invoicebot.modules.bank.names import month_name

pytestmark = [pytest.mark.asyncio(loop_scope="session"), pytest.mark.usefixtures("empty_settings")]

_BOOK = "sheetBOOK0000000000000"
_COPY = "sheetCOPY0000000000000"
_PROOF = b"proof"
bot = turn_on_chat.bot  # its fixture: the owner's chat with only admin on


async def test_bank_switched_on_from_the_chat_files_a_statement(bot: Bot) -> None:
    """R-G33: the account typed in the chat, with its password's name, files its PDF."""
    # The last closed month on the clock the bank reads, so that it is the only one missing.
    year, month = last_closed(datetime.now(UTC), bot.cfg.owner.timezone)
    await bot.set_up_bank(f"{year}-{month:02d}")
    await bot.say("/admin")
    await bot.press("Estados de cuenta")

    lines = month_lines_of("1234", "SOLES", month_name(month).upper(), year)
    pdf = statement_pdf(lines, password=PASSWORD)
    [answer] = await bot.send_file("application/pdf", pdf)

    assert answer.rule_id == "BA-011"
    assert f"{year}-{month:02d}_BANCO-A_SOL_1234.pdf" in answer.text


async def test_expenses_switched_on_after_bank_writes_the_book_row(bot: Bot) -> None:
    """R-G15: after the second restart a new expense lands in the book under the bank's code."""
    bot.files[_PROOF] = FileText("Monto: S/ 300.00\nFecha: 07/12/2026\nPara: GRIFO SUR")
    await bot.set_up_bank()
    await bot.datos("Gastos", "Correo de facturas", "owner")
    await bot.datos("Gastos", "Carpeta de facturas", FOLDER.format(INVOICES))
    await bot.datos("Gastos", "Libro de gastos", SPREADSHEET.format(_BOOK), "2026")
    await bot.datos("Gastos", "Copia contable", SPREADSHEET.format(_COPY), "2026")
    await bot.switch_on("Gastos")

    await bot.say("/gastos")
    await bot.press("Nuevo gasto")
    await bot.send_file("image/jpeg", _PROOF)
    await bot.press("Sin RUC")
    await bot.say("GRIFO SUR")
    await bot.press("Otra categoría")
    await bot.press("Combustible")

    [row] = await bot.sheet.read(_BOOK, "2026", 7, 7, "A", "E")
    assert row[:3] == ["BANCO A", "07/12/2026", "(01_GRIFO SUR) -- FACTURA PENDIENTE"]
