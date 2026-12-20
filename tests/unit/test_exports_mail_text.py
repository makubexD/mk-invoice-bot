"""R-E34: what is read from the forwarder's mail."""

from __future__ import annotations

from datetime import time
from decimal import Decimal

import pytest

from invoicebot.modules.exports import mail_text
from invoicebot.modules.exports.mail_text import Loading


@pytest.mark.parametrize(
    ("text", "found"),
    [
        ("La carga es el 12 de diciembre a las 19hr.", Loading(12, 12, time(19, 0))),
        ("Llenado: lunes 7 setiembre, 7:30 pm", Loading(7, 9, time(19, 30))),
        ("Fecha de carga: 05/01/2027 08:00", Loading(5, 1, time(8, 0))),
        ("Cargamos el 3-feb", Loading(3, 2, None)),
        ("El cargamento llegó el 3-feb", None),
        ("La carga cambia del 12/12 al 15/12", Loading(15, 12, None)),
        ("Carga el 12 de diciembre, confirmar en 48 horas", Loading(12, 12, None)),
        ("Cierre de carga: 10/12 12:00", None),
        ("Zarpe 12 de diciembre", None),
        ("La carga es el 19", None),
        ("Carga 99/99", None),
    ],
)
def test_loading_reads_only_a_loading_line_with_day_and_month(text: str, found: Loading | None) -> None:
    """R-E34: a day with its month, and the hour if given."""
    assert mail_text.loading(text) == found


@pytest.mark.parametrize(
    ("text", "hour"),
    [
        ("carga 10/12 de 8 a 10 am", time(8, 0)),
        ("carga 10/12 de 11 a 1 pm", time(11, 0)),
        ("carga 10/12 de 8 a 10 pm", time(20, 0)),
        ("carga 10/12 de 2:00 a 4:00 pm", time(14, 0)),
        ("carga 10/12 entre las 8 y las 10 am", time(8, 0)),
        ("carga 10/12 de 8 a 10 hrs", time(8, 0)),
        ("carga 10/12 de 12 a 2 pm", time(12, 0)),
        ("carga 10/12 de 8:30 a 10 am", time(8, 30)),
        ("carga 10/12 de 8-10 am", time(8, 0)),
        ("carga 10/12 2 contenedores a las 10 am", time(10, 0)),
        ("carga 10/12 5pm de 8 a 10 am", time(17, 0)),
        ("carga 10/12 de 10 a 12 am", time(10, 0)),
        ("carga 10/12 de 11 a 12 am", time(11, 0)),
        ("carga 10/12 de 2 a 3 contenedores, de 8 a 10 am", time(8, 0)),
        ("carga 10/12 de 20 a 25 cajas de 8 a 10 am", time(8, 0)),
        ("carga 10/12 de 8 – 10 am", time(8, 0)),
        ("carga 10/12 de 8—10 am", time(8, 0)),
        ("carga 10/12 lote de 3 5pm", time(17, 0)),
        ("carga 10/12 desde las 8 hasta las 10 am", time(8, 0)),
        ("carga 10/12 de 8.30 a 10 am", time(8, 30)),
    ],
)
def test_loading_a_time_range_offers_its_start(text: str, hour: time) -> None:
    """R-E11: "de 8 a 10 am" starts the load at 08:00, not 10:00."""
    found = mail_text.loading(text)
    assert found is not None
    assert found.hour == hour


@pytest.mark.parametrize(
    "older",
    [
        "> Fecha de carga: 10/12",
        "El lun, 7 dic 2026, Agencia <a@b.example> escribió:\nFecha de carga: 10/12",
        "On Mon, Dec 7, Agencia wrote:\nFecha de carga: 10/12",
        "-----Mensaje original-----\nFecha de carga: 10/12",
        "De: Agencia\nEnviado: lunes\nPara: x\nFecha de carga: 10/12",
        "________________________________\nFecha de carga: 10/12",
    ],
)
def test_latest_leaves_out_the_older_message(older: str) -> None:
    """R-E34: a quoted message below the reply is not what the forwarder says now."""
    assert mail_text.loading(mail_text.latest(f"Gracias.\n{older}")) is None


def test_unit_facts_need_a_truck_and_drop_what_fails_its_check() -> None:
    """R-E34: R-E13's labels; a bad value is not offered."""
    text = "Saludos\nContenedor: ABCU1234567\nPlaca: ABC-123\nTara: mucha\nChofer: Juan Prueba"

    assert mail_text.unit_facts(text) == {
        "container": "ABCU1234567",
        "plate_tractor": "ABC-123",
        "driver_name": "Juan Prueba",
    }
    assert mail_text.unit_facts("Tara: 3,900 kg\nPrecinto: X1")["tare_kg"] == Decimal(3900)


def test_unit_facts_ignore_a_signature() -> None:
    """R-E34: an address and one container number assign no truck."""
    assert mail_text.unit_facts("Contenedor: ABCU1234567\nDirección: Av. Uno 1\nTerminal: Puerto") == {}


def test_unit_facts_leave_out_a_signature_ruc_and_address_beside_a_truck() -> None:
    """A bare "RUC:" and "Dirección:" under a real assignment are the signature's, not the carrier's."""
    truck = "Contenedor: ABCU1234567\nPlaca: ABC-123\n"

    assert mail_text.unit_facts(truck + "RUC: 20000000001\nDirección: Av. Uno 1") == {
        "container": "ABCU1234567",
        "plate_tractor": "ABC-123",
    }
    kept = mail_text.unit_facts(
        truck + "Transportista: X SAC\nRUC: 20000000001\nTerminal: Puerto\nDirección: Av. Uno 1"
    )
    assert kept["carrier_ruc"] == "20000000001"
    assert kept["terminal_address"] == "Av. Uno 1"


def test_unit_facts_keep_an_explicitly_labelled_ruc_and_address() -> None:
    """A "RUC transportista:" or "Dirección terminal:" names its owner; only the bare labels need a name."""
    truck = "Contenedor: ABCU1234567\nPlaca: ABC-123\n"

    kept = mail_text.unit_facts(truck + "RUC transportista: 20000000001\nDirección terminal: Av. Uno 1")

    assert kept["carrier_ruc"] == "20000000001"
    assert kept["terminal_address"] == "Av. Uno 1"


def test_unit_facts_drop_a_bare_signature_ruc_after_a_terminal_line() -> None:
    """A bare "RUC:" after "Terminal:" is the signature's, never the carrier's or the terminal's."""
    truck = "Contenedor: ABCU1234567\nPlaca: ABC-123\n"

    kept = mail_text.unit_facts(truck + "Transportista: X SAC\nTerminal: Puerto\nRUC: 20000000001")

    assert "carrier_ruc" not in kept
    assert "terminal_ruc" not in kept


@pytest.mark.parametrize(
    ("text", "found"),
    [
        ("El contenedor sale a inspección en puerto.", True),
        ("Salió canal rojo", True),
        ("Sin inspección, todo conforme", False),
        ("No habrá inspección", False),
        ("Adjunto el booking", False),
    ],
)
def test_inspection(text: str, found: bool) -> None:
    """R-E34: an announced inspection, not one that will not happen."""
    assert mail_text.inspection(text) is found


@pytest.mark.parametrize(
    ("text", "kind"),
    [
        ("BOOKING CONFIRMATION\nBooking 99887766", "booking"),
        ("BILL OF LADING\nDRAFT\nBooking No 99887766", "bl_draft"),
        ("Bill of Lading\nShipped on board", "bl_final"),
        ("Declaración Aduanera de Mercancías\nBill of lading 1", "dam"),
        ("Ticket de pesaje\nPeso Neto: 20,000", "ticket"),
        ("Cotización de flete, booking pendiente", None),
    ],
)
def test_document_kind_goes_by_the_files_own_words(text: str, kind: str | None) -> None:
    """R-E34: booking, ticket, BL draft, BL or DAM; anything else is only announced."""
    assert mail_text.document_kind(text) == kind


@pytest.mark.parametrize("tare", ["3.800 kg", "3.800", "12.345 kg"])
def test_a_tare_with_a_dot_for_thousands_is_asked_not_read(tare: str) -> None:
    """R-E34: ``3.800`` is 3800 kg to some and 3.8 to others, so it is not offered as either."""
    text = f"Contenedor: ABCU1234567\nPlaca: ABC-123\nTara: {tare}"
    assert "tare_kg" not in mail_text.unit_facts(text)
