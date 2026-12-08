"""The packing list's data and its Sheet rows (R-E37). All values are synthetic."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import replace
from decimal import Decimal

import pytest

from invoicebot.kernel.storage import Cell
from invoicebot.modules.exports.packing import spread
from invoicebot.modules.exports.packing_data import (
    MAX_LINES,
    WORD_IDS,
    Line,
    PackingList,
    PackingListError,
    from_rows,
    gross_difference,
    to_rows,
    with_lines,
    with_seals,
)
from invoicebot.modules.exports.texts_es import EXPORTS


def _line(quantity: str = "1000", gross: str = "22100") -> Line:
    return Line(Decimal(quantity), "Agua Ejemplo 600 ml", Decimal("7.2"), Decimal(gross))


def _list() -> PackingList:
    return PackingList(
        letterhead="",
        seller="Empresa Ejemplo SAC\nAv. Ejemplo 1",
        buyer="Cliente Uno SL",
        origin="Callao",
        destination="Algeciras",
        date="08/12/2026",
        remarks="",
        container_type="40' HC",
        container="ABCU1234567",
        seal_customs="A12345",
        seal_line="HL12345",
        tare_kg=Decimal("3900"),
        pallets=Decimal("20"),
        gross_total_kg=Decimal("22100"),
        words={text_id: EXPORTS.entries[text_id] for text_id in WORD_IDS},
        lines=(_line(),),
    )


def _number(rows: Sequence[Sequence[Cell]], name: str) -> int:
    return next(number for number, row in enumerate(rows, start=1) if row[0] == name)


def _typed(name: str, value: Cell, column: int = 1) -> tuple[list[list[Cell]], int]:
    """The list's rows with ``value`` typed in the row called ``name``."""
    rows = to_rows(_list())
    number = _number(rows, name)
    rows[number - 1][column] = value
    return rows, number


def _refused(rows: Sequence[Sequence[Cell]]) -> PackingListError:
    with pytest.raises(PackingListError) as caught:
        from_rows(rows)
    return caught.value


def test_from_rows_of_to_rows_is_the_same_list() -> None:
    """R-E37: a round trip."""
    assert from_rows(to_rows(_list())) == _list()


def test_every_page_word_has_its_text() -> None:
    """R-E37: EM-301 to EM-328, the two blocks included."""
    assert {*WORD_IDS, "EM-301", "EM-304"} == {f"EM-{number}" for number in range(301, 329)}
    assert {*WORD_IDS, "EM-301", "EM-304"} <= EXPORTS.entries.keys()


def test_from_rows_without_a_row_names_it() -> None:
    """R-E37: a removed row is refused."""
    rows = [row for row in to_rows(_list()) if row[0] != "Contenedor"]

    error = _refused(rows)

    assert (error.cell, error.name) == ("A", "Contenedor")


@pytest.mark.parametrize(
    ("name", "value", "column"),
    [
        ("Vendedor", None, 1),
        ("Vendedor", "-", 1),
        ("Comprador", "", 1),
        ("Título", "", 1),
        ("Contenedor", "x" * 91, 1),
        ("Membrete", "a\nb\nc\nd\ne", 1),
        ("Observaciones", "x" * 201, 1),
        ("Peso bruto total (kg)", "-", 1),
        ("Peso bruto total (kg)", "mucho", 1),
        ("Tara (kg)", None, 1),
        ("Pallets", Decimal("1.5"), 1),
        ("Línea", Decimal(0), 1),
        ("Línea", Decimal(-1), 1),
        ("Línea", "doce", 1),
        ("Línea", "", 2),
        ("Línea", "x" * 121, 2),
        ("Línea", Decimal(0), 3),
        ("Línea", None, 4),
        ("Línea", Decimal(10_000_000), 4),
    ],
)
def test_from_rows_refuses_a_value_and_names_its_cell(name: str, value: Cell, column: int) -> None:
    """R-E37: EM-083 names the cell."""
    rows, number = _typed(name, value, column)

    error = _refused(rows)

    assert error.cell == f"{'ABCDE'[column]}{number}"
    assert error.name.startswith(name)


def test_from_rows_refuses_a_renamed_line_instead_of_leaving_it_out() -> None:
    """R-E37: what the page would lose is said."""
    rows, number = _typed("Línea", "Lineas", 0)

    assert _refused(rows).cell == f"A{number}"


def test_from_rows_refuses_more_lines_than_the_page_takes() -> None:
    """R-E38: at most 500."""
    data = replace(_list(), lines=(_line(),) * (MAX_LINES + 1))

    assert _refused(to_rows(data)).name == "Línea"
    assert len(from_rows(to_rows(replace(data, lines=data.lines[:-1]))).lines) == MAX_LINES


def test_from_rows_refuses_a_list_without_lines() -> None:
    """R-E37: nothing to list."""
    assert _refused(to_rows(replace(_list(), lines=()))).name == "Línea"


def test_from_rows_reads_a_dash_as_nothing_and_numbers_typed_as_text() -> None:
    """R-E37: "-" prints nothing."""
    rows, _ = _typed("Título", "-")
    rows[_number(rows, "Tara (kg)") - 1][1] = "-"
    rows[_number(rows, "Línea") - 1][1] = "12"
    rows[_number(rows, "Contenedor") - 1][1] = Decimal("1234567")
    rows.append([None, "", None, None, None])

    data = from_rows(rows)

    assert data.words["EM-302"] == ""
    assert data.tare_kg is None
    assert data.lines[0].quantity == Decimal(12)
    assert data.container == "1234567"


def test_gross_difference_reports_a_total_unlike_the_lines() -> None:
    """R-E37: EM-084; the typed total is kept."""
    rows, _ = _typed("Peso bruto total (kg)", Decimal("22000"))
    data = from_rows(rows)

    assert data.gross_total_kg == Decimal("22000")
    assert gross_difference(data) == Decimal("22100")


def test_gross_difference_of_a_freshly_spread_list_is_none() -> None:
    """E-D454: the spread adds up exactly."""
    gross = spread([Decimal(7), Decimal(7), Decimal(7)], Decimal("100"))
    data = replace(
        _list(), gross_total_kg=Decimal("100"), lines=tuple(_line(gross=str(each)) for each in gross)
    )

    assert gross_difference(from_rows(to_rows(data))) is None


@pytest.mark.parametrize("count", [1, 3])
def test_with_lines_changes_only_the_lines_and_the_total(count: int) -> None:
    """E-D453: an edited word survives fewer or more lines."""
    rows, _ = _typed("Título", "Lista de empaque")
    rows = with_lines(rows, [_line(), _line()], Decimal("22100"))

    changed = with_lines(rows, [_line("5", "10")] * count, Decimal("30"))
    data = from_rows(changed)

    assert data.words["EM-302"] == "Lista de empaque"
    assert data.gross_total_kg == Decimal("30")
    assert data.lines == (_line("5", "10"),) * count
    assert len(changed) >= len(rows)  # a surplus row is blanked, so the Sheet's old one is overwritten


def test_with_seals_changes_only_the_seals() -> None:
    """E-D453: an edited word survives a new seal."""
    rows, _ = _typed("Título", "Lista de empaque")

    changed = with_seals(rows, "B999", "")

    assert [before for before, after in zip(rows, changed, strict=True) if before != after] == [
        rows[_number(rows, "Precinto aduana") - 1],
        rows[_number(rows, "Precinto línea") - 1],
    ]
    data = from_rows(changed)
    assert (data.seal_customs, data.seal_line, data.words["EM-302"]) == ("B999", "", "Lista de empaque")


def test_with_seals_without_the_row_names_it() -> None:
    """R-E37: a removed row is refused."""
    rows = [row for row in to_rows(_list()) if row[0] != "Precinto línea"]

    with pytest.raises(PackingListError, match="Precinto línea"):
        with_seals(rows, "B999", "C1")
