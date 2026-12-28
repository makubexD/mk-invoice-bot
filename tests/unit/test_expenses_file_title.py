"""R-G72: a listed Drive file's button title keeps the part that tells files apart."""

from __future__ import annotations

from invoicebot.channels.base import BUTTONS_LABEL_MAX_CHARS
from invoicebot.modules.expenses.screens_hand import file_title


def test_number_whole() -> None:
    """R-G72: the document number shows whole, without kind prefix or extension."""
    assert file_title("Factura_FL02-00016835.pdf") == "FL02-00016835"


def test_neighbours_differ() -> None:
    """R-G72: two numbers that differ at the end get two titles."""
    a = file_title("Factura_F001-00012345.pdf")
    b = file_title("Factura_F001-00012346.pdf")
    assert a != b
    assert a == "F001-00012345"


def test_long_hand_name_fits_and_differs() -> None:
    """R-G72: a long hand-named file fits 20 characters and keeps its end."""
    a = file_title("recibo de la reunion con el proveedor marzo.pdf")
    b = file_title("recibo de la reunion con el proveedor abril.pdf")
    assert 0 < len(a) <= BUTTONS_LABEL_MAX_CHARS
    assert a != b


def test_short_name() -> None:
    """R-G72: a short name still gives a title."""
    assert file_title("a.pdf") == "a"


def test_prefix_only_at_start() -> None:
    """R-G72: a word typed mid-name is not taken for the bot's kind prefix."""
    assert file_title("recibo marzo_F001-1.pdf") == "recibo marzo_F001-1"
    assert file_title("resumen_2024-01.pdf") == "resumen_2024-01"


def test_empty_stem_falls_back() -> None:
    """R-G72: a name with nothing left after stripping keeps the name."""
    assert file_title(".pdf") == ".pdf"
