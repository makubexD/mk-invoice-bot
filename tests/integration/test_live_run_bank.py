"""live-run "Estados de cuenta": docs/manual/live-run.md played end to end on the fakes (R-G29..R-G34).

Not faked, marked [manual] in the script: opening the Drive link and folder (steps 2 and 4), a real bank PDF
(step 3) and the server's real restart (step 9).
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from datetime import date, timedelta
from decimal import Decimal
from pathlib import Path
from uuid import uuid4

import pytest
import pytest_asyncio

from bank_pdfs import month_lines_of, range_lines, statement_pdf
from integration.catalog_chat import (  # noqa: F401  clean_catalog_chat is autouse once imported
    CHANNELS,
    OWNER,
    SENDER,
    CatalogChat,
    Channel,
    Replies,
    clean_catalog_chat,
)
from integration.catalog_db import COMPANY_RUC, catalog_fake_sunat
from integration.expenses_db import clear_expenses
from integration.expenses_fakes import SETTINGS as EXPENSES
from integration.expenses_fakes import FakeFolders, FakeMedia
from integration.test_admin_modules import _Control
from integration.test_bank_channels import (
    NOW,
    PASSWORD,
    PDF,
    PEN_PDF,
    SETTINGS,
    USD_PDF,
    Pool,
    _Owner,
)
from invoicebot.kernel import store as kernel_store
from invoicebot.kernel.config import ErpConfig
from invoicebot.kernel.setting_store import stored_settings
from invoicebot.kernel.texts import merge
from invoicebot.kernel.texts_es import KERNEL
from invoicebot.kernel.wiring import ModuleDeps
from invoicebot.modules import AVAILABLE
from invoicebot.modules.admin.module_fields import NEW_ACCOUNT
from invoicebot.modules.bank import ids
from invoicebot.modules.bank.texts_es import BANK
from invoicebot.modules.expenses import month_check
from invoicebot.pdfunlock.unlock import HelperUnlocker

pytestmark = [pytest.mark.asyncio(loop_scope="session"), pytest.mark.usefixtures("empty_settings")]

_PEN_NAME = "2026-11_BA_SOL_1234.pdf"
_USD_NAME = "2026-11_BB_DOL_5678.pdf"
_OLD_PEN_NAME = "2026-11_BA-PEN_PEN_1234.pdf"
_OLD_USD_NAME = "2026-11_BB-USD_USD_5678.pdf"
#: "Nueva cuenta": each question's id, then the answer; True is a button.
_NEW_ACCOUNT = (
    ("AD-518", "BCP", False),
    ("AD-633", "Soles", True),
    ("AD-634", "4321", False),
    ("AD-638", "2026-11", False),
)
_BCP_ACCOUNT = {
    "code": "BCP-S",
    "name": "BCP",
    "currency": "PEN",
    "last4": "4321",
    "first_month": "2026-11",
    "sheet_code": "BCP",
    "bank_folder": "BCP",
    "currency_folder": "SOLES",
}


class _Walk(_Owner):
    """The person of the script: ``/admin`` and the bank over one Drive tree."""

    def __init__(
        self,
        pool: Pool,
        tmp_path: Path,
        channel: Channel,
        *,
        bank: dict[str, object] | None = SETTINGS,
        sender: str = OWNER,
        folders: FakeFolders | None = None,
    ) -> None:
        super().__init__(pool, tmp_path, channel)
        self.folders = folders or self.folders
        self.control = _Control()
        self.control.file_accounts = SETTINGS["accounts"]
        deps = ModuleDeps(
            sunat=catalog_fake_sunat(),
            company_ruc=COMPANY_RUC,
            folders=self.folders,
            media=FakeMedia(),
            pdf_unlocker=HelperUnlocker(read_password=lambda _name: PASSWORD),
            control=self.control,
        )
        names = ("admin", "catalog") if bank is None else ("admin", "catalog", "bank")
        factories = {name: AVAILABLE[name] for name in names}
        self.chat = CatalogChat(pool, tmp_path, channel, factories=factories, deps=deps, sender=sender)
        self.chat.erp_modules = {} if bank is None else {"bank": bank}

    async def say(self, text: str) -> Replies:
        self.chat.at(NOW)
        return await self.chat.send(text)

    async def tap(self, replies: Replies, title: str) -> Replies:
        """Press the button titled ``title`` among ``replies``."""
        [button] = [b for sent in replies for b in sent.buttons if b.title == title]
        return await self.press(button.id)

    async def statements(self) -> Replies:
        """``/admin`` > "Estados de cuenta"."""
        return await self.tap(await self.say("/admin"), "Estados de cuenta")

    def stored(self, bank: str, currency: str) -> dict[str, bytes]:
        return self.folders.files_in(self.folders.mkdir(f"root/{bank}/{currency}/2026"))


@pytest_asyncio.fixture(autouse=True, loop_scope="session")
async def _no_statements(db_pool: Pool) -> AsyncIterator[None]:
    async with db_pool.connection() as conn:
        await clear_expenses(conn)
    yield
    async with db_pool.connection() as conn:
        await clear_expenses(conn)


@pytest.fixture(params=CHANNELS)
def channel(request: pytest.FixtureRequest) -> Channel:
    chosen: Channel = request.param
    return chosen


@pytest.fixture
def walk(db_pool: Pool, tmp_path: Path, channel: Channel) -> _Walk:
    return _Walk(db_pool, tmp_path, channel)


def _ids(replies: Replies) -> list[str]:
    return [sent.rule_id for sent in replies]


def _titles(replies: Replies) -> list[str]:
    return [b.title for sent in replies for b in sent.buttons]


async def test_script_from_the_first_screen_to_the_last_statement(walk: _Walk) -> None:
    """R-G29, R-G33: live-run #1 to #5, BA-001, BA-010, BA-002, BA-011, BA-008, BA-004."""
    opened = await walk.statements()
    assert _ids(opened) == ["BA-001"]
    assert "(2)" in opened[0].text
    assert _titles(opened) == ["Ver carpeta", "Salir"]
    assert await walk.focus() == ("bank", ids.WAITING)

    folder = await walk.tap(opened, "Ver carpeta")
    assert _ids(folder) == ["BA-010"]
    assert folder[0].text.endswith("https://drive.google.com/drive/folders/root")

    first = await walk.send(USD_PDF)
    assert _ids(first) == ["BA-002"]
    assert "Banco B · dólares · noviembre 2026. Quité la clave y lo guardé como" in first[0].text
    assert first[0].text.endswith("Por enviar: 1.")

    last = await walk.send(PEN_PDF)
    assert _ids(last) == ["BA-011"]
    assert "Lo guardé como" in last[0].text
    assert "hasta noviembre" in last[0].text

    assert walk.stored("Banco A", "Soles") == {_PEN_NAME: PEN_PDF}
    [(name, saved)] = walk.stored("Banco B", "Dolares").items()
    assert name == _USD_NAME
    assert b"/Encrypt" in USD_PDF
    assert b"/Encrypt" not in saved

    done = await walk.statements()
    assert _ids(done) == ["BA-004"]
    focus = await walk.focus()
    assert focus is None or focus[0] != "bank"
    assert await walk.remind(NOW) == []  # #8: nothing is sent once all are in sync


async def test_the_same_pdf_again_while_one_is_missing(walk: _Walk) -> None:
    """R-G33: live-run #5, BA-008 changes nothing."""
    await walk.statements()
    await walk.send(PEN_PDF)

    again = await walk.send(PEN_PDF)

    assert _ids(again) == ["BA-008"]
    assert again[0].text.endswith(f"Ya tenía {_PEN_NAME}. No cambié nada.")
    assert list(walk.stored("Banco A", "Soles")) == [_PEN_NAME]


async def test_missing_older_months(db_pool: Pool, tmp_path: Path, channel: Channel) -> None:
    """R-G29: live-run #1, BA-003 counts the older months and names the last one."""
    accounts = [{**account, "first_month": "2026-10"} for account in SETTINGS["accounts"]]
    walk = _Walk(db_pool, tmp_path, channel, bank={**SETTINGS, "accounts": accounts})

    opened = await walk.statements()

    assert _ids(opened) == ["BA-003"]
    assert "(2) además de noviembre:" in opened[0].text
    assert await walk.focus() == ("bank", ids.WAITING)


async def test_only_older_months_missing_still_waits(db_pool: Pool, tmp_path: Path, channel: Channel) -> None:
    """R-G31, E-D670: live-run #1, BA-003 takes the older PDF when the last month is already filed."""
    accounts = [{**account, "first_month": "2026-10"} for account in SETTINGS["accounts"]]
    walk = _Walk(db_pool, tmp_path, channel, bank={**SETTINGS, "accounts": accounts})
    await walk.statements()
    await walk.send(PEN_PDF)
    await walk.send(USD_PDF)

    again = await walk.statements()

    assert _ids(again) == ["BA-003"]
    assert "además" not in again[0].text
    assert await walk.focus() == ("bank", ids.WAITING)
    october = statement_pdf(range_lines("1234", "SOLES", date(2026, 10, 1), date(2026, 10, 31)))
    assert _ids(await walk.send(october)) == ["BA-002"]


async def test_screen_counts_an_account_whose_last_month_is_only_in_drive_with_older_gaps(
    db_pool: Pool, tmp_path: Path, channel: Channel
) -> None:
    """R-G31, E-D670: BA-003 names the older gap and says the last month is still to be registered."""
    accounts = [{**SETTINGS["accounts"][0], "first_month": "2026-10"}, SETTINGS["accounts"][1]]
    walk = _Walk(db_pool, tmp_path, channel, bank={**SETTINGS, "accounts": accounts})
    await walk.statements()
    await walk.send(PEN_PDF)
    folder = walk.folders.mkdir("root/Banco B/Dolares/2026")
    await walk.folders.put_file(folder, _OLD_USD_NAME, b"kept by hand", PDF)

    opened = await walk.statements()

    assert _ids(opened) == ["BA-003"]
    assert "además de noviembre" in opened[0].text


async def test_screen_lists_an_account_whose_last_month_is_only_in_drive_with_the_last_month_missing(
    walk: _Walk,
) -> None:
    """R-G31, E-D670: BA-001 lists the account missing the last month and the one only in Drive."""
    folder = walk.folders.mkdir("root/Banco B/Dolares/2026")
    await walk.folders.put_file(folder, _USD_NAME, b"kept by hand", PDF)

    opened = await walk.statements()

    assert _ids(opened) == ["BA-001"]
    assert "(2)" in opened[0].text
    assert "Banco A · soles" in opened[0].text
    assert "Banco B · dólares" in opened[0].text


async def test_files_only_in_drive(walk: _Walk) -> None:
    """R-G31, R-G33: live-run #5, BA-018 lists them; sending one records it with BA-512."""
    for bank, currency, name in (("Banco A", "Soles", _OLD_PEN_NAME), ("Banco B", "Dolares", _OLD_USD_NAME)):
        folder = walk.folders.mkdir(f"root/{bank}/{currency}/2026")
        await walk.folders.put_file(folder, name, b"kept by hand", PDF)

    opened = await walk.statements()
    assert _ids(opened) == ["BA-018"]
    assert await walk.focus() == ("bank", ids.WAITING)

    filed = await walk.send(PEN_PDF)

    assert _ids(filed) == ["BA-002"]
    assert "Ya estaba en Drive como" in filed[0].text
    assert walk.stored("Banco A", "Soles") == {_OLD_PEN_NAME: b"kept by hand"}
    left = await walk.statements()
    assert _ids(left) == ["BA-018"]
    assert "Banco B" in left[0].text
    assert "Banco A" not in left[0].text  # its totals are recorded now


@pytest.mark.parametrize(
    ("pdf", "rule_id", "said"),
    [
        (
            statement_pdf(range_lines("9999", "SOLES", date(2026, 11, 1), date(2026, 11, 30))),
            "BA-006",
            "no parece un estado de cuenta de tus cuentas",
        ),
        (
            statement_pdf(range_lines("1234", "SOLES", date(2026, 11, 1), date(2026, 11, 15))),
            "BA-007",
            "no es un mes completo",
        ),
        (
            statement_pdf(month_lines_of("5678", "USD", "NOVIEMBRE", 2026), password="otra"),  # noqa: S106  # synthetic
            "BA-005",
            "Envíamelo sin clave",
        ),
        (
            statement_pdf(range_lines("1234", "DOLARES", date(2026, 11, 1), date(2026, 11, 30))),
            "BA-009",
            "no es la de Banco A · soles",
        ),
    ],
    ids=["other-account", "part-month", "wrong-password", "wrong-currency"],
)
async def test_refusals(walk: _Walk, pdf: bytes, rule_id: str, said: str) -> None:
    """R-G33: live-run #6, each refusal keeps nothing and the bank goes on waiting."""
    await walk.statements()

    refused = await walk.send(pdf)

    assert _ids(refused) == [rule_id]
    assert said in refused[0].text
    assert _titles(refused) == (["Es una factura", "Más tarde"] if rule_id == "BA-006" else [])
    assert not [call for call in walk.folders.calls if call[0] == "put_file"]
    assert await walk.focus() == ("bank", ids.WAITING)
    if rule_id == "BA-006":
        before = await walk.invoices()
        await walk.tap(refused, "Es una factura")
        assert await walk.invoices() == before + 1


async def test_the_reminder_and_remind_me_tomorrow(walk: _Walk) -> None:
    """R-G32: live-run #7 and #8, no "Enviar estados" when the reminder could open the step itself."""
    await walk.chat.ready()

    asked = await walk.remind(NOW)

    assert _ids(asked) == ["BA-001"]
    assert _titles(asked) == ["Confirmar", "Más tarde", "Ver carpeta"]
    assert await walk.focus() == ("bank", ids.WAITING)
    assert await walk.tap(asked, "Más tarde") == []
    assert await walk.focus() is None
    assert await walk.tap(asked, "Más tarde") == []  # the old button, pressed twice
    assert _ids(await walk.remind(NOW + timedelta(days=1))) == ["BA-001"]


async def test_the_reminder_during_another_conversation(walk: _Walk) -> None:
    """R-G32: live-run #7, with a flow open the reminder adds "Enviar estados" and leaves the flow."""
    await walk.chat.ready()
    async with walk.pool.connection() as conn:
        await kernel_store.set_focus(conn, OWNER, "catalog", "buscar", {}, await kernel_store.db_now(conn))

    asked = await walk.remind(NOW)

    assert _titles(asked) == ["Enviar estados", "Confirmar", "Más tarde", "Ver carpeta"]
    assert await walk.focus() == ("catalog", "buscar")
    await walk.tap(asked, "Enviar estados")
    assert await walk.focus() == ("bank", ids.WAITING)


async def test_the_reminder_settings_are_under_horarios(walk: _Walk) -> None:
    """R-A27: live-run #7, the day and time are set in "Ajustes" > "Horarios"."""
    schedules = await walk.tap(await walk.tap(await walk.say("/admin"), "Ajustes"), "Horarios")

    assert {"Aviso estados: día", "Aviso estados: hora"} <= set(_titles(schedules))


async def test_text_while_waiting_shows_the_status_again(walk: _Walk) -> None:
    """R-G29: live-run #1, a wrong turn answers with what is missing and goes on waiting."""
    await walk.statements()

    answered = await walk.say("hola")

    assert _ids(answered) == ["BA-001"]
    assert await walk.focus() == ("bank", ids.WAITING)


async def test_someone_without_admin(db_pool: Pool, tmp_path: Path, channel: Channel) -> None:
    """R-G29: live-run #1, only owner and admin reach the statements."""
    walk = _Walk(db_pool, tmp_path, channel, sender=SENDER)

    assert _ids(await walk.press(ids.OPEN)) == ["K-002"]
    assert _ids(await walk.say("/admin")) == ["K-002"]


async def test_an_admin_who_is_not_the_owner(db_pool: Pool, tmp_path: Path, channel: Channel) -> None:
    """R-G29, R-A34: live-run #1 and #9, an admin reaches the statements but cannot add an account."""
    walk = _Walk(db_pool, tmp_path, channel, sender=SENDER)
    await walk.chat.ready()
    async with db_pool.connection() as conn:
        await kernel_store.grant(conn, SENDER, "admin", OWNER, await kernel_store.db_now(conn))

    assert _ids(await walk.statements()) == ["BA-001"]
    modules = await walk.tap(await walk.say("/admin"), "Módulos")
    data = await walk.tap(await walk.tap(modules, "Estados de cuenta"), "Datos")
    assert _ids(data) == ["AD-651"]
    assert "Nueva cuenta" not in _titles(data)
    assert _ids(await walk.press(NEW_ACCOUNT)) == ["AD-156"]


async def test_the_module_off(db_pool: Pool, tmp_path: Path, channel: Channel) -> None:
    """R-K6: live-run precondition, no button and an old one does nothing."""
    walk = _Walk(db_pool, tmp_path, channel, bank=None)

    assert "Estados de cuenta" not in _titles(await walk.say("/admin"))
    assert await walk.press(ids.OPEN) == []


async def _open_new_account(walk: _Walk) -> Replies:
    modules = await walk.tap(await walk.say("/admin"), "Módulos")
    data = await walk.tap(await walk.tap(modules, "Estados de cuenta"), "Datos")
    return await walk.tap(data, "Nueva cuenta")


async def _answer_all(walk: _Walk, answers: tuple[tuple[str, str, bool], ...]) -> Replies:
    shown = await _open_new_account(walk)
    for rule_id, value, is_button in answers:
        assert _ids(shown) == [rule_id]
        shown = await (walk.tap(shown, value) if is_button else walk.say(value))
    return shown


async def test_a_new_account_is_asked_saved_and_listed(
    db_pool: Pool, tmp_path: Path, channel: Channel
) -> None:
    """R-A34: live-run #9 and #10, AD-518, AD-633, AD-634, AD-638, AD-643, AD-630, then Cuentas."""
    walk = _Walk(db_pool, tmp_path, channel)

    preview = await _answer_all(walk, _NEW_ACCOUNT)
    assert _ids(preview) == ["AD-643"]
    assert preview[0].text.endswith("Cuenta BCP\nCarpeta: BCP/SOLES\nArchivo: 2026-11_BCP_SOL_4321.pdf")
    saved = await walk.tap(preview, "Guardar")
    assert _ids(saved) == ["AD-630"]
    assert walk.control.restarts == 1

    async with db_pool.connection() as conn:
        rows = await stored_settings(conn)
        applied = walk.control.in_use(rows)  # what the server loads on restart
        assert {row.key: row.value for row in rows} == {"setup/modules.bank.accounts.BCP-S": _BCP_ACCOUNT}
    bank = {**SETTINGS, "accounts": applied.modules["bank"]["accounts"]}
    restarted = _Walk(db_pool, tmp_path, channel, bank=bank, folders=walk.folders)
    settings = await restarted.tap(await restarted.say("/admin"), "Ajustes")
    accounts = await restarted.tap(settings, "Cuentas")
    assert "Cuenta BCP-S" in _titles(accounts)
    card = await restarted.tap(accounts, "Cuenta BCP-S")
    assert "Nombre: BCP" in card[0].text
    assert "Código del libro: BCP" in card[0].text
    status = await restarted.statements()
    assert "(3)" in status[0].text


async def test_a_second_account_of_the_same_bank_and_currency_is_saved_as_the_next_code(
    walk: _Walk,
) -> None:
    """R-A34, E-D748: live-run #9, a second BCP account of soles is BCP-S2 and the first stays."""
    await walk.tap(await _answer_all(walk, _NEW_ACCOUNT), "Guardar")
    second_answers = (
        ("AD-518", "BCP", False),
        ("AD-633", "Soles", True),
        ("AD-634", "8765", False),
        ("AD-638", "2026-11", False),
    )

    preview = await _answer_all(walk, second_answers)
    assert _ids(preview) == ["AD-643"]
    await walk.tap(preview, "Guardar")

    async with walk.pool.connection() as conn:
        stored = {row.key: row.value for row in await stored_settings(conn)}
    assert stored == {
        "setup/modules.bank.accounts.BCP-S": _BCP_ACCOUNT,
        "setup/modules.bank.accounts.BCP-S2": {
            "code": "BCP-S2",
            "name": "BCP 8765",
            "currency": "PEN",
            "last4": "8765",
            "first_month": "2026-11",
            "sheet_code": "BCP 8765",
            "bank_folder": "BCP",
            "currency_folder": "SOLES",
        },
    }


@pytest.mark.parametrize(
    ("bank", "currency", "last4"),
    [("Banco A", "Soles", "1234"), ("Banco B", "Dólares", "5678")],
    ids=["pen", "usd"],
)
async def test_a_new_account_refuses_a_clash_by_last_four_and_currency(
    walk: _Walk, bank: str, currency: str, last4: str
) -> None:
    """R-A34: live-run #9, AD-644 for a clash of last four in one currency."""
    answers = (
        ("AD-518", bank, False),
        ("AD-633", currency, True),
        ("AD-634", last4, False),
        ("AD-638", "2026-11", False),
    )
    refused = await _answer_all(walk, answers)

    assert _ids(refused) == ["AD-644"]


async def test_a_cancelled_new_account_stores_nothing(walk: _Walk) -> None:
    """R-A34: live-run #9, "Cancelar" at the summary leaves the accounts as they were."""
    preview = await _answer_all(walk, _NEW_ACCOUNT)

    await walk.tap(preview, "Cancelar")

    async with walk.pool.connection() as conn:
        keys = [row.key for row in await stored_settings(conn)]
    assert not [key for key in keys if "BCP-S" in key]
    assert walk.control.restarts == 0


async def test_the_month_check_reads_the_filed_statements(walk: _Walk) -> None:
    """R-G34: live-run #11, BA-503 to BA-506 from the statements sent in chat."""
    erp = ErpConfig(enabled=("expenses", "bank"), modules={"expenses": EXPENSES, "bank": SETTINGS})
    drive = FakeFolders(EXPENSES["facturas_folder_id"])

    async def lines() -> list[tuple[str, str]]:
        async with walk.pool.connection() as conn:
            found = await month_check.run(conn, erp, drive.root_id, drive.children, 2026, 11)
        texts = merge([KERNEL, BANK])
        return [(line.text_id, line.render(texts).strip()) for line in found.bank]

    async def book(amount_in: str, amount_out: str) -> None:
        async with walk.pool.connection() as conn:
            await conn.execute(
                "INSERT INTO expenses_book_rows (origin, idem_key, sheet_code, row_date, date_text, "
                "concept, in_pen, out_pen, state) "
                "VALUES ('owner', %s, 'BA', %s, 'x', 'x', %s, %s, 'present')",
                (uuid4().hex, date(2026, 11, 20), Decimal(amount_in), Decimal(amount_out)),
            )

    await walk.statements()
    await walk.send(PEN_PDF)
    [pen, usd] = await lines()
    assert (pen[0], usd[0]) == ("BA-504", "BA-505")
    assert pen[1].startswith("✗ ")
    assert "difiere del estado de cuenta" in pen[1]
    assert usd[1].endswith("falta el estado de cuenta.")

    await book("1200.00", "800.00")
    [pen, usd] = await lines()
    assert pen[0] == "BA-503"
    assert pen[1].endswith("igual que el estado de cuenta.")

    no_totals = month_lines_of("5678", "USD", "NOVIEMBRE", 2026, total_in=None, total_out=None)
    await walk.send(statement_pdf(no_totals))
    [pen, usd] = await lines()
    assert usd[0] == "BA-506"
    assert usd[1].endswith("no pude leer los totales.")
