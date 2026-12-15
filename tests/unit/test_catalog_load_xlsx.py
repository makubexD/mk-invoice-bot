"""The first sheet's cell values of a spreadsheet, for the catalog's first load (R-C23)."""

from __future__ import annotations

import io
import zipfile

import pytest

from invoicebot.catalog_load.xlsx import MAX_COLUMNS, MAX_ROWS, NumberText, TooBig, first_sheet
from invoicebot.sinks.xlsx_patch import TemplateError

MAIN = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"
REL = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
PKG_REL = "http://schemas.openxmlformats.org/package/2006/relationships"
WORKBOOK = (
    f'<workbook xmlns="{MAIN}" xmlns:r="{REL}"><sheets>'
    '<sheet name="Primera" sheetId="1" r:id="rId1"/><sheet name="Segunda" sheetId="2" r:id="rId2"/>'
    "</sheets></workbook>"
)
RELS = (
    f'<Relationships xmlns="{PKG_REL}">'
    '<Relationship Id="rId1" Type="x" Target="worksheets/sheet1.xml"/>'
    '<Relationship Id="rId2" Type="x" Target="worksheets/sheet2.xml"/></Relationships>'
)
SECOND_SHEET = '<row r="1"><c r="A1" t="inlineStr"><is><t>otra hoja</t></is></c></row>'


def _sheet(rows: str) -> str:
    return f'<worksheet xmlns="{MAIN}"><sheetData>{rows}</sheetData></worksheet>'


def _shared(*strings: str) -> str:
    items = "".join(f"<si><t>{text}</t></si>" for text in strings)
    return f'<sst xmlns="{MAIN}">{items}</sst>'


def _book(rows: str, shared: str | None = None, extra: dict[str, bytes] | None = None) -> bytes:
    parts = {
        "xl/workbook.xml": WORKBOOK,
        "xl/_rels/workbook.xml.rels": RELS,
        "xl/worksheets/sheet1.xml": _sheet(rows),
        "xl/worksheets/sheet2.xml": _sheet(SECOND_SHEET),
    }
    if shared is not None:
        parts["xl/sharedStrings.xml"] = shared
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as package:
        for name, content in parts.items():
            package.writestr(name, content)
        for name, raw in (extra or {}).items():
            package.writestr(name, raw)
    return buffer.getvalue()


def test_shared_and_inline_strings_are_read_by_row() -> None:
    """R-C23: a shared string, an inline string and a plain row land in order."""
    rows = (
        '<row r="1"><c r="A1" t="s"><v>0</v></c><c r="B1" t="s"><v>1</v></c></row>'
        '<row r="2"><c r="A2" t="inlineStr"><is><t>Aceite Demo</t></is></c></row>'
    )

    assert first_sheet(_book(rows, _shared("Descripción", "Precio"))) == [
        ["Descripción", "Precio"],
        ["Aceite Demo"],
    ]


def test_a_gap_column_and_a_gap_row_are_empty() -> None:
    """R-C23: a cell reference places its value in its column; an unstored row is empty."""
    rows = (
        '<row r="1"><c r="A1"><v>1</v></c><c r="D1"><v>4</v></c></row><row r="3"><c r="B3"><v>2</v></c></row>'
    )

    assert first_sheet(_book(rows)) == [["1", "", "", "4"], [], ["", "2"]]


def test_a_number_is_returned_as_stored() -> None:
    """R-C23: no float round trip, a date stays its serial number."""
    rows = '<row r="1"><c r="A1"><v>1234.5</v></c><c r="B1" s="3"><v>46027</v></c></row>'

    assert first_sheet(_book(rows)) == [["1234.5", "46027"]]


def test_booleans_and_error_cells() -> None:
    """R-C23: a boolean is TRUE or FALSE; an error cell is empty."""
    rows = (
        '<row r="1"><c r="A1" t="b"><v>1</v></c><c r="B1" t="b"><v>0</v></c>'
        '<c r="C1" t="e"><v>#N/A</v></c></row>'
    )

    assert first_sheet(_book(rows)) == [["TRUE", "FALSE", ""]]


def test_rich_text_joins_its_runs_and_drops_the_phonetic_guide() -> None:
    """R-C23: a shared string in several runs reads as one text."""
    shared = (
        f'<sst xmlns="{MAIN}"><si><r><t>Aceite </t></r><r><t>Demo</t></r>'
        "<rPh><t>furigana</t></rPh></si></sst>"
    )
    rows = '<row r="1"><c r="A1" t="s"><v>0</v></c></row>'

    assert first_sheet(_book(rows, shared)) == [["Aceite Demo"]]


def test_only_the_first_sheet_is_read() -> None:
    """R-C23: the second sheet is ignored."""
    rows = '<row r="1"><c r="A1"><v>1</v></c></row>'

    assert first_sheet(_book(rows)) == [["1"]]


def test_a_cell_past_the_shared_strings_is_a_template_error() -> None:
    """R-C23: a bad shared-string index is refused, not read from the list's end."""
    for index in ("5", "-1", "x"):
        rows = f'<row r="1"><c r="A1" t="s"><v>{index}</v></c></row>'
        with pytest.raises(TemplateError, match="shared strings"):
            first_sheet(_book(rows, _shared("solo")))


def test_a_zip_bomb_is_refused_by_the_package_caps() -> None:
    """R-C23: a package that expands past the cap is not read."""
    bomb = _book('<row r="1"><c r="A1"><v>1</v></c></row>', extra={"xl/big.bin": bytes(21 * 1024 * 1024)})

    with pytest.raises(TemplateError, match="expands past"):
        first_sheet(bomb)


def test_not_a_zip_is_a_template_error() -> None:
    """R-C23: bytes that are not an xlsx package are refused."""
    with pytest.raises(TemplateError, match="not a zip"):
        first_sheet(b"not an xlsx")


def test_the_row_limit_is_exact() -> None:
    """R-C23: the last allowed row reads; one more is TooBig."""
    assert len(first_sheet(_book(f'<row r="{MAX_ROWS}"><c r="A{MAX_ROWS}"><v>1</v></c></row>'))) == MAX_ROWS
    with pytest.raises(TooBig, match="rows"):
        first_sheet(_book(f'<row r="{MAX_ROWS + 1}"><c r="A1"><v>1</v></c></row>'))


def test_more_than_the_column_limit_is_too_big() -> None:
    """R-C23: GT is column 202, past MAX_COLUMNS (200)."""
    assert MAX_COLUMNS == 200
    with pytest.raises(TooBig, match="columns"):
        first_sheet(_book('<row r="1"><c r="GT1"><v>1</v></c></row>'))


def test_only_a_number_cell_is_marked() -> None:
    """R-C23: a number cell is told apart from text and from a formula's string result."""
    rows = '<row r="1"><c r="A1"><v>12.345</v></c><c r="B1" t="str"><v>12.345</v></c></row>'

    ((number, formula),) = first_sheet(_book(rows))

    assert isinstance(number, NumberText)
    assert not isinstance(formula, NumberText)


def test_a_part_that_cannot_be_inflated_is_a_template_error() -> None:
    """R-C23: a corrupt workbook is refused, not an unhandled zlib error."""
    data = bytearray(_book('<row r="1"><c r="A1"><v>1</v></c></row>'))
    with zipfile.ZipFile(io.BytesIO(data)) as package:
        first = package.infolist()[0]
    start = first.header_offset + 30 + len(first.filename)
    data[start : start + 4] = b"\xff\xff\xff\xff"

    with pytest.raises(TemplateError):
        first_sheet(bytes(data))


@pytest.mark.parametrize(
    ("rows", "shared"),
    [('<row r="1">', None), ("", "<sst")],
    ids=["broken sheet part", "broken shared strings"],
)
def test_malformed_xml_in_a_part_is_a_template_error(rows: str, shared: str | None) -> None:
    """A part that is not well-formed XML is a TemplateError, so one bad file never stops a load."""
    with pytest.raises(TemplateError, match="cannot be parsed"):
        first_sheet(_book(rows, shared))


def test_a_part_with_a_doctype_is_a_template_error() -> None:
    """Input audit 4: no OOXML part has a DOCTYPE, so entity declarations are refused."""
    shared = '<!DOCTYPE sst [<!ENTITY x "y">]><sst xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"/>'
    with pytest.raises(TemplateError, match="DOCTYPE"):
        first_sheet(_book('<row r="1"/>', shared))
