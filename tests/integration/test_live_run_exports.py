"""The "Embarques (14)" script of ``docs/manual/live-run.md``, played on the fake channels (E9).

The owner ``o`` is the admin; ``ana`` is the forwarder, whose one area is ``contenedor``. Most buttons
are pressed by the label the script names, so a wrong label fails there; a few (opening a card,
confirming, Ventas' cancel and old buttons) are pressed by id. The customer's mail (step 1), the real
mail to the loading contact (step 8), SOL (step 10), real Drive (step 13) and the second account are
[manual] in the script.
"""

from __future__ import annotations

import re
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path

import pytest

from integration.catalog_chat import (
    DB_CHATTER,
    OWNER,
    CatalogChat,
    Channel,
    Replies,
    Sent,
    clean_catalog_chat,  # noqa: F401  autouse once imported
)
from integration.expenses_fakes import FakeFolders, FakeReader, NewFileSheets
from integration.exports_chat import (
    accepted_quote,
    add_branch,
    add_supplier,
    clean_exports,  # noqa: F401  autouse once imported
    exports_chat,
    run_gate,
    sent,
)
from integration.purchases_chat import clean_purchases  # noqa: F401  autouse once imported
from integration.sales_chat import FACTORIES as SALES_FACTORIES
from integration.sales_chat import OPERATIONS, SALES_SECTION, sales_deps, with_data_dir
from integration.test_exports_invoice_chat import _matching
from integration.test_exports_packing_file import seller  # noqa: F401  autouse once imported
from invoicebot.channels.base import OutboundMessage
from invoicebot.kernel import store
from invoicebot.kernel.files import FileText
from invoicebot.modules.exports import records
from invoicebot.modules.sales import api as sales_api
from invoicebot.modules.sales import records as sales_records
from invoicebot.store.db import Pool

pytestmark = pytest.mark.asyncio(loop_scope="session")

_GUIDE = b"%PDF-1.4 guide"
_TICKET = b"%PDF-1.4 ticket"
_XML = b"<Invoice/>"
_BL = b"%PDF-1.4 bl draft"
_DAM = b"%PDF-1.4 dam"
_PASTE = "Contenedor: ABCU1234567\nPlaca: ABC-123"
_GUIDE_QUESTIONS = {"EM-021": "", "EM-022": "A12345 HL12345", "EM-023": "20"}
_GUIDE_FACTS = {  # by the label EM-021 asks for
    "DAM": "118-2027-40-012345",
    "Transportista": "Transportes Ejemplo",
    "RUC transportista": "20000000001",
    "MTC": "MTC-1",
    "Conductor": "Juan Ejemplo",
    "DNI": "00000001",
    "Licencia": "Q00000001",
    "TUC": "TUC-1",
    "Carreta": "BBB-222",
    "TUC carreta": "TUC-2",
    "Terminal": "Terminal Ejemplo",
    "RUC terminal": "20000000001",
}


def _one(replies: Replies, text_id: str) -> Sent:
    found = [reply for reply in replies if reply.rule_id == text_id]
    assert len(found) == 1, f"{text_id} not once in {[(r.rule_id, r.text) for r in replies]}"
    return found[0]


def _button(message: Sent | OutboundMessage, title: str) -> str:
    """The id of the button labelled ``title``."""
    found = [button.id for button in message.buttons if button.title == title]
    assert found, f"no {title!r} among {[b.title for b in message.buttons]} under {message.text!r}"
    return found[0]


async def _tap(chat: CatalogChat, message: Sent | OutboundMessage, title: str) -> Replies:
    return await chat.press(_button(message, title))


def _world(
    pool: Pool, tmp_path: Path, files: dict[bytes, FileText], folders: FakeFolders | None = None
) -> CatalogChat:
    """The admin's chat with fake Drive, Sheets and file reading."""
    deps = sales_deps(folders or FakeFolders(OPERATIONS), NewFileSheets())
    deps = replace(with_data_dir(deps, tmp_path), reader=FakeReader(files))
    chat = exports_chat(pool, tmp_path, "telegram", deps=deps)
    chat.company_anexos = [("0002", "Av. Ejemplo 1")]
    return chat


def _files() -> dict[bytes, FileText]:
    return {
        _GUIDE: FileText("EG07-12 ABCU1234567 ABC-123"),
        _TICKET: FileText("ABCU1234567 Peso Neto 22,100 kg"),
        _BL: FileText("PORT OF LOADING: CALLAO"),
        _DAM: FileText(""),
    }


async def _forwarder(pool: Pool, tmp_path: Path, channel: Channel = "telegram") -> CatalogChat:
    """``ana``, whose one area is ``contenedor`` (the script's second account)."""
    chat = exports_chat(pool, tmp_path, channel, sender=DB_CHATTER)
    await _only_area(pool, chat, "contenedor")
    return chat


async def _only_area(pool: Pool, chat: CatalogChat, area: str) -> None:
    """Leave ``chat``'s person with ``area`` alone."""
    profile_id = await chat.ready()
    async with pool.connection() as conn:
        await conn.execute("DELETE FROM k_grants WHERE profile_id = %s", (profile_id,))
        await store.grant(conn, profile_id, area, OWNER, await store.db_now(conn))


async def _live(pool: Pool, quote_id: int) -> records.Operation:
    async with pool.connection() as conn:
        operation = await records.live_operation(conn, quote_id)
    assert operation is not None
    return operation


async def _card(chat: CatalogChat, op: int) -> Sent:
    return _one(await chat.press(f"emb_open_{op}"), "EM-011")


async def _confirmed(pool: Pool, chat: CatalogChat) -> tuple[int, int]:
    """Steps 1-4 in short: an accepted quotation, confirmed, loading at Patio with its contact chosen."""
    await add_branch(pool, await add_supplier(pool, "Rosa"), "Patio")
    quote_id = await accepted_quote(pool, "COT-2027-001")
    asked = _one(await chat.press(f"emb_ok_{quote_id}"), "EM-008")
    contacts = _one(await _tap(chat, asked, "Patio"), "EM-010")
    await _tap(chat, contacts, "Rosa")
    return quote_id, (await _live(pool, quote_id)).id


async def _load(chat: CatalogChat, op: int) -> Replies:
    """Step 7: "Datos de carga", to the notice."""
    _one(await _tap(chat, await _card(chat, op), "Datos de carga"), "EM-013")
    day = await chat.send("BKG123")
    kind = _one(day, "EM-035")
    _one(await _tap(chat, kind, "40' HC"), "EM-014")
    hour = _one(await chat.send("20/01"), "EM-015")
    assert "Otra hora" in [button.title for button in hour.buttons]
    _one(await _tap(chat, hour, "19:00"), "EM-016")
    return await chat.send("Valencia")


async def _guide_data(chat: CatalogChat, op: int) -> Sent:
    """Steps 9 and 10, to the guide's data (EM-024)."""
    await _tap(chat, _one(await _load(chat, op), "EM-018"), "No avisar")
    _one(await _tap(chat, await _card(chat, op), "Datos de unidad"), "EM-020")
    replies = await chat.send(_PASTE)
    await _tap(chat, _one(replies, "EM-019"), "Correcto")

    asked = await _tap(chat, await _card(chat, op), "Hacer guía")
    questions: list[str] = []  # facts one at a time, seals and pallets among them
    while asked[-1].rule_id in _GUIDE_QUESTIONS:
        [message] = asked
        questions.append(message.rule_id)
        answer = _GUIDE_QUESTIONS[message.rule_id]
        asked = await chat.send(answer or _GUIDE_FACTS[message.text.split("Falta: ")[1].rstrip(".")])
    assert {"EM-021", "EM-022", "EM-023"} <= set(questions)
    data = _one(asked, "EM-024")
    assert "Contenedor: ABCU1234567" in data.text
    return data


async def _unit_and_guide(chat: CatalogChat, op: int) -> Sent:
    """Steps 9 and 10, to the saved guide."""
    data = await _guide_data(chat, op)
    _one(await _tap(chat, data, "Subir guía"), "EM-017")
    return _one(await chat.send_file("guia.pdf", "application/pdf", _GUIDE), "EM-025")


async def _to_closed(chat: CatalogChat, pool: Pool, op: int, files: dict[bytes, FileText]) -> None:
    """Step 11: ticket, packing list, invoice, sending, BL, "Zarpó", DAM."""
    _one(await _tap(chat, await _card(chat, op), "Subir ticket"), "EM-017")
    weighed = _one(await chat.send_file("ticket.pdf", "application/pdf", _TICKET), "EM-041")
    await _tap(chat, weighed, "Ver packing list")
    listed = _one(await chat.send("0.5"), "EM-045")
    await _tap(chat, listed, "Correcto")

    files[_XML] = await _matching(pool, op)
    data = _one(await _tap(chat, await _card(chat, op), "Subir factura"), "EM-047")
    _one(await _tap(chat, data, "Subir factura"), "EM-017")
    _one(await chat.send_file("factura.xml", "application/xml", _XML), "EM-048")

    forwarder = _one(await _tap(chat, await _card(chat, op), "Enviar"), "EM-053")
    _one(await _tap(chat, forwarder, "Ya los envié"), "EM-011")

    _one(await _tap(chat, await _card(chat, op), "Subir BL"), "EM-017")
    draft = _one(await chat.send_file("bl.pdf", "application/pdf", _BL), "EM-055")
    _one(await _tap(chat, draft, "Conforme"), "EM-058")

    _one(await _tap(chat, await _card(chat, op), "Zarpó"), "EM-060")
    today = datetime.now(UTC).date()  # dates ahead of today: a fixed one goes wrong part of the year
    sail, arrival = (f"{today + timedelta(days=days):%d/%m}" for days in (5, 25))
    _one(await chat.send(f"{sail}\nNave Ejemplo\n{arrival}"), "EM-011")
    _one(await _tap(chat, await _card(chat, op), "Subir DAM"), "EM-017")
    asked = _one(await chat.send_file("dam.pdf", "application/pdf", _DAM), "EM-069")
    _one(await _tap(chat, asked, "Cerrar operación"), "EM-061")


async def test_the_forwarder_is_asked_and_confirms(db_pool: Pool, tmp_path: Path) -> None:
    """R-E4, R-E5, R-E6; live-run #1-#4: EM-002, EM-006, EM-003, "Aún no", then EM-007 and EM-008."""
    await add_branch(db_pool, await add_supplier(db_pool, "Rosa"), "Patio")
    await accepted_quote(db_pool, "COT-2027-001")
    forwarder = await _forwarder(db_pool, tmp_path)
    forwarder_id = await forwarder.ready()
    chat = _world(db_pool, tmp_path, {})
    await chat.send("/embarques")

    await run_gate(chat, db_pool)
    [asked] = await sent(db_pool, "EM-002")
    who = _one(await _tap(chat, asked, "Quién confirma"), "EM-006")
    assert [button.title for button in who.buttons] == ["Ana"]
    await _tap(chat, who, "Ana")

    [question] = await sent(db_pool, "EM-003")
    assert question.recipient == forwarder_id
    _one(await _tap(forwarder, question, "Aún no"), "EM-005")
    again = _one(await _tap(chat, asked, "Quién confirma"), "EM-006")
    await _tap(chat, again, "Ana")
    [_, repeated] = await sent(db_pool, "EM-003")
    _one(await _tap(forwarder, repeated, "Confirmar"), "EM-007")

    [told] = await sent(db_pool, "EM-008")
    assert told.recipient == OWNER
    assert "Va al puerto" in [button.title for button in told.buttons]
    _one(await _tap(chat, told, "Patio"), "EM-010")


@pytest.mark.parametrize("channel", ["telegram", "whatsapp"])
async def test_the_forwarder_opens_nothing_else(db_pool: Pool, tmp_path: Path, channel: Channel) -> None:
    """R-E5; live-run #5: the no-area answer to the command, a typed text and a file."""
    forwarder = await _forwarder(db_pool, tmp_path, channel)

    command = await forwarder.send("/embarques")
    typed = await forwarder.send("hola")
    attached = await forwarder.send_file("dam.pdf", "application/pdf", _DAM)

    for replies in (command, typed, attached):
        assert [r.rule_id for r in replies] == ["K-006"]


async def test_the_list_the_card_and_the_loading_notice(db_pool: Pool, tmp_path: Path) -> None:
    """R-E11, R-E12; live-run #6-#8: EM-001, the card, EM-013 to EM-016 and EM-018."""
    chat = _world(db_pool, tmp_path, {})
    _, op = await _confirmed(db_pool, chat)

    listed = _one(await chat.send("/embarques"), "EM-001")
    assert listed.buttons[0].title.startswith("COT-2027-001 · ")
    assert listed.buttons[0].description
    card = _one(await chat.press(listed.buttons[0].id), "EM-011")
    assert "Cobrado: " in card.text

    notice = _one(await _load(chat, op), "EM-018")

    assert "Aviso de carga para Rosa (Alfa)" in notice.text
    after = _one(await _tap(chat, notice, "Ya avisé"), "EM-011")
    assert "✓ Carga" in after.text


async def test_the_unit_and_the_guide(db_pool: Pool, tmp_path: Path) -> None:
    """R-E13, R-E15, R-E17; live-run #9-#10: EM-020, EM-019, EM-022 to EM-025."""
    chat = _world(db_pool, tmp_path, _files())
    _, op = await _confirmed(db_pool, chat)

    saved = await _unit_and_guide(chat, op)

    assert "EG07-00000012" in saved.text


async def test_the_documents_to_the_closed_operation(db_pool: Pool, tmp_path: Path) -> None:
    """R-E9, R-E21 to R-E30; live-run #11, #13: to EM-061, then the Drive folders."""
    files = _files()
    folders = FakeFolders(OPERATIONS)
    chat = _world(db_pool, tmp_path, files, folders)
    _, op = await _confirmed(db_pool, chat)
    await _unit_and_guide(chat, op)
    more = await _more(chat, op)
    assert "Correos" not in [button.title for button in more.buttons]  # no mail in the booking yet

    await _to_closed(chat, db_pool, op, files)

    operation = await _operation_by_id(db_pool, op)
    assert operation.state == "closed"
    await _only_contenedor_shown(chat, db_pool, tmp_path)
    await _filed_in_drive(folders)
    assert [b.title for b in (await _card(chat, op)).buttons] == ["Archivos"]


async def _filed_in_drive(folders: FakeFolders) -> None:
    """Step 13's Drive check: the operation's folder, its three subfolders and their files (R-E9)."""
    [operation] = [
        item for item in await folders.children(OPERATIONS) if item.name.startswith("COT-2027-001_")
    ]
    inside = {item.name: item.id for item in await folders.children(operation.id)}
    assert {"3_Carga", "4_Documentos", "5_Correos"} <= set(inside)
    documents = ("packing_list.pdf", "packing_list_datos", "Factura.xml", "BL_borrador.pdf", "DAM.pdf")
    for subfolder, kinds in (("3_Carga", ("Ticket.pdf", "Guía.pdf")), ("4_Documentos", documents)):
        names = {item.name for item in await folders.children(inside[subfolder])}
        # A document whose number was read ends in it (R-E9).
        for kind in kinds:
            stem, _, extension = f"COT-2027-001_{kind}".partition(".")
            suffix = re.escape(f".{extension}") if extension else ""
            assert any(re.fullmatch(f"{re.escape(stem)}(_[^.]+)?{suffix}", n) for n in names), (
                subfolder,
                kind,
            )


async def _only_contenedor_shown(chat: CatalogChat, pool: Pool, tmp_path: Path) -> None:
    """Step 13's /admin check: "Ver permisos" shows the forwarder with "Contenedor" alone."""
    await _forwarder(pool, tmp_path)
    menu = await chat.send("/admin")
    areas = await _tap(chat, menu[-1], "Permisos")
    shown = await _tap(chat, areas[-1], "Ver permisos")
    of_ana = _one(await _tap(chat, shown[-1], "Ana"), "AD-004")
    assert "Ana tiene: Contenedor." in of_ana.text


async def _operation_by_id(pool: Pool, op: int) -> records.Operation:
    async with pool.connection() as conn:
        operation = await records.get_operation(conn, op)
    assert operation is not None
    return operation


async def _more(chat: CatalogChat, op: int) -> Sent:
    """The card's "Más"."""
    return _one(await _tap(chat, await _card(chat, op), "Más"), "EM-109")


async def test_a_proforma_change_makes_a_new_version(db_pool: Pool, tmp_path: Path) -> None:
    """R-E2, R-E20; live-run #12: EM-030, "Crear v2", the Ventas edit, EM-031 and "Usar v2"."""
    chat = _world(db_pool, tmp_path, {})
    quote_id, op = await _confirmed(db_pool, chat)

    asked = _one(await _tap(chat, await _more(chat, op), "Cambiar proforma"), "EM-030")
    created = await _tap(chat, asked, "Crear v2")
    assert [reply.rule_id for reply in created if (reply.rule_id or "").startswith("VE-")]
    await _ventas_edit(db_pool, quote_id)
    shown = _one(await _tap(chat, await _card(chat, op), "Usar v2"), "EM-031")
    assert "v2: 2 cajas, USD 2,000.00 (antes USD 1,000.00)" in shown.text
    _one(await _tap(chat, shown, "Usar"), "EM-032")


async def _ventas_edit(pool: Pool, quote_id: int) -> None:
    """Step 12's edit of v2 in Ventas: one more case, and its PDF."""
    # shortcut: written to the store; the Ventas walk plays the edit screens and the PDF.
    async with pool.connection() as conn, conn.transaction():
        by = sales_api.By(OWNER, await store.db_now(conn))
        quote = await sales_records.get_quote(conn, quote_id)
        assert quote is not None
        line = sales_records.Line("Agua Ejemplo", Decimal(2), price=Decimal(1000))
        await sales_records.replace_lines(conn, by, quote, (line,))
        await sales_records.set_pdf(conn, quote, "pdf-new", "v.pdf", stale=False)


async def test_someone_with_only_embarques_is_sent_to_ventas(db_pool: Pool, tmp_path: Path) -> None:
    """R-E2, E-D419; live-run #6, #12: no "Cobrado" line, no proforma buttons, EM-034 for an old one."""
    chat = _world(db_pool, tmp_path, {})
    quote_id, op = await _confirmed(db_pool, chat)
    worker = exports_chat(db_pool, tmp_path, "telegram", sender=DB_CHATTER)
    await _only_area(db_pool, worker, "embarques")

    await _tap(chat, _one(await _tap(chat, await _more(chat, op), "Cambiar proforma"), "EM-030"), "Crear v2")
    await _ventas_edit(db_pool, quote_id)
    card = await _card(worker, op)
    assert "Cobrado" not in card.text
    assert "Usar v2" not in [button.title for button in card.buttons]
    assert "Cambiar proforma" not in [button.title for button in (await _more(worker, op)).buttons]
    _one(await worker.press(f"emb_adopt_{op}_2"), "EM-034")  # an old button


async def test_a_cancelled_sale_and_then_the_shipment(db_pool: Pool, tmp_path: Path) -> None:
    """R-E8; live-run #14: "Solo anular" in Ventas, EM-033 on the card, then "Anular embarque"."""
    chat = _world(db_pool, tmp_path, {})
    quote_id, op = await _confirmed(db_pool, chat)

    question = _one(await chat.press(f"ven_cancel_{quote_id}"), "VE-081")
    await _tap(chat, question, "Solo anular")

    card = _one(await chat.press(f"emb_open_{op}"), "EM-033")
    asked = _one(await _tap(chat, card, "Anular embarque"), "EM-012")
    await _tap(chat, asked, "Anular embarque")
    assert (await _operation_by_id(db_pool, op)).state == "cancelled"


async def test_repeats_and_wrong_answers_change_nothing_twice(db_pool: Pool, tmp_path: Path) -> None:
    """R-E6, R-E11; live-run #3, #7: a second "Confirmar", a bad date, and /cancelar (not scripted)."""
    chat = _world(db_pool, tmp_path, {})
    quote_id, op = await _confirmed(db_pool, chat)

    _one(await chat.press(f"emb_ok_{quote_id}"), "EM-004")
    await _tap(chat, await _card(chat, op), "Datos de carga")
    await chat.send("BKG123")
    await chat.press(f"emb_hc_{op}")
    _one(await chat.send("31/02"), "EM-066")
    hour = _one(await chat.send("20/01"), "EM-015")
    _one(await _tap(chat, hour, "19:00"), "EM-016")
    await chat.send("/cancelar")
    after = await chat.send("Valencia")

    assert not {"EM-018", "EM-066"} & {reply.rule_id for reply in after}
    assert (await _operation_by_id(db_pool, op)).destination_port is None


async def test_with_the_module_off_there_is_no_command(db_pool: Pool, tmp_path: Path) -> None:
    """R-K6; live-run precondition: "Embarques" not turned on, so /embarques is not a command."""
    deps = with_data_dir(sales_deps(), tmp_path)
    chat = CatalogChat(db_pool, tmp_path, "telegram", factories=SALES_FACTORIES, deps=deps, sender=OWNER)
    chat.erp_modules = {"sales": SALES_SECTION}

    replies = await chat.send("/embarques")

    [help_text] = replies  # capture answers, as for any unknown command
    assert "/ayuda" in help_text.text
    assert "embarques" not in help_text.text.lower()


async def test_another_area_does_not_open_embarques(db_pool: Pool, tmp_path: Path) -> None:
    """R-K12; live-run #5: someone whose one area is ``ventas``."""
    chat = _world(db_pool, tmp_path, {})
    other = exports_chat(db_pool, tmp_path, "telegram", sender=DB_CHATTER)
    await _only_area(db_pool, other, "ventas")
    await chat.send("/embarques")

    replies = await other.send("/embarques")

    assert [reply.rule_id for reply in replies] == ["K-002"]


async def test_a_guide_done_by_hand_needs_no_pdf(db_pool: Pool, tmp_path: Path) -> None:
    """R-E17; live-run #10: "Cambiar peso" limits, then "Ya la hice en SOL" closes the step."""
    chat = _world(db_pool, tmp_path, _files())
    _, op = await _confirmed(db_pool, chat)
    data = await _guide_data(chat, op)

    _one(await _tap(chat, data, "Cambiar peso"), "EM-036")
    _one(await chat.send("0"), "EM-066")
    _one(await chat.send("100001"), "EM-066")
    again = _one(await chat.send("100000"), "EM-024")
    assert "Peso bruto: 100,000 kg" in again.text
    done = await _tap(chat, again, "Ya la hice en SOL")

    assert "✓ Guía de remisión" in _one(done, "EM-011").text
    assert "EM-025" not in [reply.rule_id for reply in done]


async def test_a_guide_that_differs_is_accepted_by_hand(db_pool: Pool, tmp_path: Path) -> None:
    """R-E17; live-run #10: EM-026 for another container, then "Vale la guía" keeps the guide's."""
    files = _files() | {_GUIDE: FileText("EG07-12 ZZZU7654321 ABC-123")}
    chat = _world(db_pool, tmp_path, files)
    _, op = await _confirmed(db_pool, chat)
    data = await _guide_data(chat, op)

    _one(await _tap(chat, data, "Subir guía"), "EM-017")
    warned = _one(await chat.send_file("guia.pdf", "application/pdf", _GUIDE), "EM-026")

    assert "Haré otra" in [button.title for button in warned.buttons]
    _one(await _tap(chat, warned, "Vale la guía"), "EM-025")
    async with db_pool.connection() as conn:
        unit = await records.get_unit(conn, op)
    assert unit is not None
    assert unit.container == "ZZZU7654321"  # the operation takes the guide's value


async def test_a_branch_without_anexo_warns(db_pool: Pool, tmp_path: Path) -> None:
    """R-E6; live-run #4: EM-009 when the loading place has no anexo code."""
    await add_branch(db_pool, await add_supplier(db_pool, "Rosa"), "Patio", anexo=None)
    quote_id = await accepted_quote(db_pool, "COT-2027-001")
    chat = _world(db_pool, tmp_path, {})
    asked = _one(await chat.press(f"emb_ok_{quote_id}"), "EM-008")

    _one(await _tap(chat, asked, "Patio"), "EM-009")
