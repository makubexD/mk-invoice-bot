"""The config capture sees for a receipt user."""

from datetime import UTC, datetime
from pathlib import Path

import pytest

from invoicebot.channels.base import InboundMessage
from invoicebot.config.loader import load_config
from invoicebot.config.models import SHEETS_KEY_COLUMN, Config, GoogleDriveSink, GoogleSheetsSink
from invoicebot.kernel.store import DbPerson
from invoicebot.modules.receipts.settings import HEADER
from invoicebot.wiring import receipts

_TARGET = receipts.ReceiptTarget(
    "owner", "1ExampleReceiptsFolderId000", "1ExampleReceiptsSheetId0000", "Recibos"
)
_PERSON = DbPerson("p-7", "Eva Ejemplo", 100000007, None)


@pytest.fixture(scope="module")
def cfg() -> Config:
    return load_config(Path("config/example.yaml"))


def _named(name: str) -> DbPerson:
    return DbPerson("p-7", name, None, None)


@pytest.mark.parametrize(
    ("name", "folder"),
    [
        ("Eva Ejemplo", "Eva Ejemplo (p-7)"),
        ("../../etc", "etc (p-7)"),
        ("=SUM(A1) {fecha}", "SUMA1 fecha (p-7)"),
        ("a/b\\c", "abc (p-7)"),
        ("🙂 ..", "p-7"),
        ("x" * 60, "x" * 40 + " (p-7)"),
    ],
)
def test_the_folder_name_is_never_a_path_or_a_template(name: str, folder: str) -> None:
    """R-U5, E-D242: only safe characters and the person id."""
    assert receipts.folder_name(_named(name)) == folder


def test_the_view_has_only_the_receipts_flow(cfg: Config) -> None:
    """R-U4: none of the owner's flows, no fetcher, no required document."""
    seen = receipts.view(cfg, _PERSON, _TARGET)

    assert list(seen.flows) == [receipts.FLOW]
    flow = seen.flows[receipts.FLOW]
    assert (flow.fetchers, flow.required_docs, flow.reimbursement) == ([], [], None)
    assert seen.profiles["p-7"].flows == [receipts.FLOW]
    assert not seen.profiles["p-7"].admin
    assert not seen.gaps.teach_via_chat


def test_only_the_company_ruc_routes_and_nothing_is_asked(cfg: Config) -> None:
    """R-U4: one rule for ``owner.ruc``; another buyer is refused."""
    routing = receipts.view(cfg, _PERSON, _TARGET).routing

    assert [(r.when, r.flow) for r in routing.rules] == [({"num_doc_adq": [cfg.owner.ruc]}, receipts.FLOW)]
    assert routing.unmatched == "reject"


def test_files_and_rows_carry_the_person(cfg: Config) -> None:
    """R-U5: their folder under the receipts folder, their name in "Persona"."""
    drive, sheet = receipts.view(cfg, _PERSON, _TARGET).flows[receipts.FLOW].sinks

    assert isinstance(drive, GoogleDriveSink)
    assert isinstance(sheet, GoogleSheetsSink)
    assert (drive.root_folder_id, drive.path) == (
        "1ExampleReceiptsFolderId000",
        "Eva Ejemplo (p-7)/{fecha:%Y}/{fecha:%m}",
    )
    assert (sheet.spreadsheet_id, sheet.tab) == ("1ExampleReceiptsSheetId0000", "Recibos")
    assert sheet.columns["Persona"] == "Eva Ejemplo (p-7)"


def test_the_owner_config_is_untouched(cfg: Config) -> None:
    """E-D240: a copy; the running config keeps its flows and profiles."""
    flows, profiles = set(cfg.flows), set(cfg.profiles)

    receipts.view(cfg, _PERSON, _TARGET)

    assert (set(cfg.flows), set(cfg.profiles)) == (flows, profiles)


@pytest.mark.parametrize(
    ("button_id", "taken"),
    [("/pendientes", True), ("/reprocesar 7", True), ("/pagado 7", False), ("7:status", True)],
)
def test_takes_button_passes_only_the_listed_commands(button_id: str, taken: bool) -> None:
    """R-U3: a command button obeys the same list as a typed command; other presses are capture's."""
    msg = InboundMessage(
        channel="telegram",
        external_id="e",
        profile_id="p-1",
        sender_role="sender",
        button_id=button_id,
        received_at=datetime(2026, 12, 1, tzinfo=UTC),
    )

    assert receipts.takes(msg) is taken


def test_the_header_is_the_sheet_sink_columns() -> None:
    """R-U2, R-U5: the header the module writes can never drift from the rows capture writes."""
    person = DbPerson("p-1", "Ana", None, None)
    target = receipts.ReceiptTarget("owner", "1ExampleFolderId0000", "1ExampleSheetId00000", "Recibos")

    [sink] = [s for s in receipts._flow(person, target).sinks if isinstance(s, GoogleSheetsSink)]

    assert (SHEETS_KEY_COLUMN, *sink.columns) == HEADER
