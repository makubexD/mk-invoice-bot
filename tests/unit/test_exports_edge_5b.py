"""R-E24, R-E21, R-E27, R-E39, R-E22: edge cases of typed values, files, sheets (review 5b)."""

from __future__ import annotations

from datetime import UTC, date, datetime, time
from decimal import Decimal
from io import BytesIO

import pytest
from PIL import Image

from invoicebot.kernel.files import FileText
from invoicebot.kernel.live_settings import IMAGE_MAX_BYTES, IMAGE_MAX_SIDE
from invoicebot.modules.exports import (
    bl,
    checks,
    images,
    invoice,
    issue_filed,
    mail_out,
    packing,
    packing_data,
    reminders,
    ticket,
)

D = Decimal


@pytest.mark.parametrize(
    "text",
    [
        "",
        "   ",
        "٣٠٠٠",
        "😀",
        "3,00,0.00",
        "3 000.00",
        "3.000,00",
        "3000 USD",
        "-5",
        "0",
        "1e5",
        "+5",
        "1" * 40,
        "9" * 11,
    ],
)
def test_typed_total_refuses_what_is_not_one_amount(text: str) -> None:
    """R-E25: other notations, full-width digits, empty or too big text are no total."""
    assert invoice.typed_total(text) is None


def test_typed_total_takes_a_padded_one_and_rounds_extra_decimals() -> None:
    """R-E25: a line break around the amount is dropped; a third decimal is rounded to cents."""
    assert invoice.typed_total(" 3,000.00\n") == D("3000.00")
    assert invoice.typed_total("3000.005") == D("3000.01")


@pytest.mark.parametrize(
    "text", ["", "TOTAL " * 5000, "IMPORTE TOTAL " + "9" * 5000, "IMPORTE TOTAL ３０００"]
)
def test_total_read_of_hostile_text_is_none_and_does_not_hang(text: str) -> None:
    """R-E24: endless or foreign text gives no total, quickly."""
    assert invoice.total_read(FileText(text)) is None


def test_invoice_check_of_a_text_with_no_figures() -> None:
    """R-E24: no figures leave the total and an unpriced line "?"; a priced line not found is "✗"."""
    wanted = invoice.Wanted(None, "USD", D(100), (invoice.Line(D(1), None), invoice.Line(D(2), D(5))))
    for text in ("😀", "x" * 100_000):
        result = invoice.check(FileText(text), wanted)
        assert result.total == "?"
        assert result.lines == ("?", "✗")


def test_invoice_number_read_ignores_foreign_text() -> None:
    """R-E24: no E001 or F-series number in odd text means no number; one with a "N°" is read."""
    assert invoice.number_read(FileText("")) is None
    assert invoice.number_read(FileText("Ｆ００１ - ００１２")) is None
    assert invoice.number_read(FileText("factura e001 - n° 00012")) == "E001-00012"


@pytest.mark.parametrize(
    "text", ["", "PESO NETO", "PESO NETO 18500 TN", "PESO NETO １８５００", "PESO NETO\n18500", "😀"]
)
def test_ticket_reads_no_weight_from_empty_or_foreign_text(text: str) -> None:
    """R-E21: a ticket that gives no clean kilos is asked, never guessed."""
    assert ticket.net_weight(text) is None


def test_ticket_with_two_different_weights_is_asked() -> None:
    """R-E21: two disagreeing "Peso Neto" values are not taken; the same one twice is."""
    assert ticket.net_weight("PESO NETO 18500 KG\nPESO NETO 17000 KG") is None
    assert ticket.net_weight("PESO NETO 18500 KG\r\nPESO NETO 18,500 KG") == D(18500)


@pytest.mark.parametrize(
    "text", ["", " ", "0", "40001", "-5", "3.000", "3 000", "18500 TN", "😀", "1" * 40]
)
def test_typed_ticket_weight_refuses_odd_text(text: str) -> None:
    """R-E21: a typed weight is a plain number of at most 40 000 kg; dot thousands are not guessed."""
    assert ticket.typed_weight(text) is None


@pytest.mark.parametrize("text", ["", "0,5", ".5", "1.5  kg", "0.000", "1.5 kgs", "-1", "1000", "😀"])
def test_typed_net_weight_refuses_odd_text(text: str) -> None:
    """R-E22: a unit's net weight needs a dot decimal, at most 3 decimals, and stays under the limit."""
    assert packing.typed_net_weight(text) is None


def test_typed_full_width_digits_are_digits() -> None:
    """A keyboard in full-width mode types the same numbers."""
    assert invoice.typed_total("３０００.００") == invoice.typed_total("3000.00")
    assert ticket.typed_weight("１８５００") == D(18500)
    assert packing.typed_net_weight("５") == D(5)


def test_spread_refuses_nothing_to_spread() -> None:
    """R-E23: no lines, a zero ticket or zero nets cannot be spread, and say so with an error."""
    for nets, kg in (([], D(100)), ([D(1)], D(0)), ([D(0)], D(5))):
        with pytest.raises(ValueError, match="cannot spread"):
            packing.spread(nets, kg)


def test_spread_adds_up_to_the_ticket() -> None:
    """R-E23: three equal lines of an odd total still add up exactly."""
    assert sum(packing.spread([D(1)] * 3, D(100))) == D(100)


_TEXT = "x" * 100_000


@pytest.mark.parametrize("text", ["", "\n\n", _TEXT, "1" * 100_000 + " CASES", "１００ ＣＡＳＥＳ", "😀"])
def test_bl_compare_of_empty_or_hostile_text_never_crosses_a_fact(text: str) -> None:
    """R-E27: a draft with no readable facts never gets a tick, and nothing raises."""
    wanted = bl.Wanted(
        "ACME SAC",
        "PAITA",
        None,
        {},
        (bl.Line("Mango Kent", D(100)), bl.Line("", D(5)), bl.Line("😀", D(5))),
        4,
        D(18000),
        D(3000),
    )
    found = bl.compare(text, wanted)
    assert all(check.mark in ("?", "✗") for check in found)
    assert not [check for check in found if check.mark == "✓"]


def test_bl_draft_button_changes_with_a_new_file_or_seal() -> None:
    """R-E29: the draft's buttons carry the file and the reseal count, so an older one matches nothing."""
    assert bl.draft_arg(1, {"file": 7}) == "1_7_0"
    assert bl.draft_arg(1, {"file": 7, "reseals": 2}) != bl.draft_arg(1, {"file": 7})


def _png(size: tuple[int, int] = (2, 2), mode: str = "RGB", fmt: str = "PNG") -> bytes:
    out = BytesIO()
    Image.new(mode, size).save(out, format=fmt)
    return out.getvalue()


@pytest.mark.parametrize(
    ("data", "reason"),
    [
        (b"", images.NOT_A_PICTURE),
        (b"\x00" * 100, images.NOT_A_PICTURE),
        (b"<svg/>", images.NOT_A_PICTURE),
        (_png()[:30], images.NOT_A_PICTURE),
        (_png(fmt="GIF"), images.NOT_A_PICTURE),
        (_png(fmt="BMP"), images.NOT_A_PICTURE),
        (_png((IMAGE_MAX_SIDE + 1, 1)), images.TOO_WIDE),
        (_png() + b"0" * (IMAGE_MAX_BYTES + 1), images.TOO_BIG),
    ],
)
def test_check_png_names_why_an_upload_is_refused(data: bytes, reason: str) -> None:
    """R-E39: empty, truncated, other formats, too wide or too big uploads get a reason."""
    assert images.check_png(data) == reason


@pytest.mark.parametrize(
    "data",
    [_png(), _png(mode="P"), _png(mode="L"), _png(mode="1"), _png(fmt="JPEG"), _png(mode="CMYK", fmt="JPEG")],
)
def test_check_png_rewrites_any_kept_mode_as_png(data: bytes) -> None:
    """R-E39: whatever mode a kept PNG or JPEG has, what is stored is a fresh PNG."""
    kept = images.check_png(data)
    assert isinstance(kept, bytes)
    assert kept.startswith(b"\x89PNG")


def test_rejection_and_observations_flatten_untrusted_text() -> None:
    """R-E7: SUNAT text with line breaks, tabs or no code is one capped line; blank notes vanish."""
    assert "\n" not in issue_filed.rejection("2001", "a\n\tb \r\n" * 500)
    assert len(issue_filed.rejection("x", "y" * 10_000)) <= 300
    assert issue_filed.observations(None) == ""
    assert issue_filed.observations("a\r\n\r\n  \nb") == "\na\nb"
    assert issue_filed.observations("😀\n" * 100).count("\n") <= 20


@pytest.mark.parametrize("record", ["", "abc", ":", ":documents:0", "1" * 5000])
def test_operation_of_a_foreign_record_raises_value_error_only(record: str) -> None:
    """R-E26: a record the module did not make is a ValueError, nothing stranger."""
    with pytest.raises(ValueError, match=r"invalid literal|int"):
        mail_out.operation_of(record)


def test_record_round_trips() -> None:
    """R-E26: the operation comes back from the record a send was kept under."""
    assert mail_out.operation_of(mail_out.record_of(12, "documents", 5)) == 12


@pytest.mark.parametrize("text", ["A--", "1 -", "---", "a", "ｅ００１-１２", "E001-12😀", ""])
def test_doc_number_pattern_on_odd_typed_text(text: str) -> None:
    """R-E25: 3 to 20 ASCII letters, digits, spaces or hyphens, led by a letter or digit."""
    expected = text in ("A--", "1 -")
    assert (checks.DOC_NUMBER.fullmatch(text.upper()) is not None) is expected


def _valid() -> list[list[packing_data.Cell]]:
    words = dict.fromkeys(packing_data.WORD_IDS, "w")
    data = packing_data.PackingList(
        "L", "Seller", "Buyer", "Paita", "Rotterdam", "15/12/2026", "", "40HC", "MSKU1234567", "S1", "S2",
        D(3000), D(20), D(100), words, (packing_data.Line(D(10), "Mango", D(5), D(60)),),
    )  # fmt: skip
    return [list(row) for row in packing_data.to_rows(data)]


def _set(
    rows: list[list[packing_data.Cell]], name: str, value: packing_data.Cell
) -> list[list[packing_data.Cell]]:
    return [[r[0], value, *r[2:]] if r[0] == name else r for r in rows]


def test_sheet_read_back_equals_what_was_written() -> None:
    """R-E39: a Sheet from to_rows reads back with no change, with or without trailing blank rows."""
    rows = _valid()
    assert packing_data.from_rows([*rows, [None] * 5]) == packing_data.from_rows(rows)


@pytest.mark.parametrize("rows", [[], [[]], [[None]], [[""]]])
def test_empty_sheet_is_a_named_error(rows: list[list[packing_data.Cell]]) -> None:
    """EM-083: a Sheet with nothing in it says which row is missing, not a crash."""
    with pytest.raises(packing_data.PackingListError):
        packing_data.from_rows(rows)


@pytest.mark.parametrize(
    ("name", "value"),
    [
        ("Peso bruto total (kg)", "NaN"),
        ("Peso bruto total (kg)", "１２"),
        ("Peso bruto total (kg)", "1e5"),
        ("Peso bruto total (kg)", D("-1")),
        ("Peso bruto total (kg)", D("Infinity")),
        ("Peso bruto total (kg)", D(10_000_000)),
        ("Peso bruto total (kg)", None),
        ("Pallets", D("2.5")),
        ("Vendedor", "   "),
        ("Vendedor", "-"),
        ("Vendedor", "\n".join(["x"] * 7)),
        ("Vendedor", "😀" * 500),
    ],
)
def test_bad_cell_is_a_named_error(name: str, value: packing_data.Cell) -> None:
    """EM-083: an odd number or text in a Sheet cell names its cell and never raises anything else."""
    with pytest.raises(packing_data.PackingListError):
        packing_data.from_rows(_set(_valid(), name, value))


def test_sheet_rows_that_nobody_can_name_are_refused() -> None:
    """EM-083: a duplicated, renamed or full-width-colon row is named, not dropped from the page."""
    rows = _valid()
    seller = next(r for r in rows if r[0] == "Vendedor")
    for extra in (seller, ["Vendedor：", "x"], ["Vendedor:", "x"], ["Nota", "x"]):
        with pytest.raises(packing_data.PackingListError):
            packing_data.from_rows([*rows, extra])


def test_sheet_with_one_line_too_many_is_refused() -> None:
    """EM-083: more than the most lines is an error naming the first extra one."""
    rows = _valid()
    line = next(r for r in rows if r[0] == "Línea")
    with pytest.raises(packing_data.PackingListError):
        packing_data.from_rows(rows + [line] * packing_data.MAX_LINES)


def test_sheet_line_with_a_broken_description_or_short_row() -> None:
    """EM-083: a two-line description, a blank one or a row cut short is named."""
    rows = _valid()
    at = next(i for i, r in enumerate(rows) if r[0] == "Línea")
    for bad in (["Línea", D(1), "a\nb", D(1), D(1)], ["Línea", D(1), "  ", D(1), D(1)], ["Línea", D(1), "x"]):
        changed = [*rows[:at], bad, *rows[at + 1 :]]
        with pytest.raises(packing_data.PackingListError):
            packing_data.from_rows(changed)


def test_seals_of_a_sheet_that_lost_the_row() -> None:
    """EM-083: sealing a Sheet with no seal rows names the missing row instead of writing nowhere."""
    with pytest.raises(packing_data.PackingListError):
        packing_data.with_seals([], "a", "b")


def test_blank_seals_print_a_dash() -> None:
    """R-E39: a seal cleared in the chat is written as the page's "nothing" mark, not as an empty cell."""
    rows = packing_data.with_seals(_valid(), "", "")
    assert [r[1] for r in rows if r[0] in ("Precinto aduana", "Precinto línea")] == ["-", "-"]


def test_next_reminder_never_goes_back_in_time() -> None:
    """R-E7: at the window's start or after its end, the next one is the next morning's start."""
    window = reminders.Window(time(8, 0), time(18, 0))
    tz = UTC
    for hour in (8, 18, 23, 3):
        now = datetime(2026, 12, 15, hour, 0, tzinfo=tz)
        assert reminders.next_due(now, date(2026, 12, 15), window) > now
