"""The proforma's printed markup and rate in TERMS for a partner's approved version (R-PD9)."""

from __future__ import annotations

import asyncio
from collections.abc import Sequence
from datetime import date
from decimal import Decimal

import pytest

from invoicebot.kernel.storage import Cell
from invoicebot.modules.sales import proforma
from invoicebot.modules.sales.records import Line

LINES = [
    Line(
        "Mantel ejemplo",
        Decimal("3"),
        product_id=1,
        unit="u",
        price=Decimal("950.67"),
        cost_pen=Decimal("3100.00"),
    )
]
TERMS = "Al contado"
TOTAL = Decimal("2852.01")
HEADING = proforma.Heading("COT-2026-014", "Cliente Ejemplo SAC", date(2026, 12, 21), date(2026, 12, 23))
RATE_DATE = date(2026, 12, 21)


class _Sheets:
    """Named ranges that read back as Sheets does: no empty cells or rows at the end."""

    def __init__(self) -> None:
        self.named: dict[str, list[list[Cell]]] = {}

    async def write_named(self, spreadsheet_id: str, name: str, rows: Sequence[Sequence[Cell]]) -> None:
        self.named[name] = [list(row) for row in rows]

    async def read_named(self, spreadsheet_id: str, name: str) -> list[list[Cell]]:
        return [list(row) for row in self.named[name]]


def _approval(
    *,
    guarded: bool = True,
    state: str = "approved",
    source: str = "sunat",
    rate: Decimal = Decimal("3.75"),
) -> proforma.Approval:
    return proforma.Approval(
        guarded=guarded,
        state=state,
        markup_method="on_total",
        markup_pct=Decimal("12"),
        rate=rate,
        rate_date=RATE_DATE,
        rate_source=source,
    )


def _written(approval: proforma.Approval | None) -> tuple[_Sheets, proforma.Content]:
    sheets = _Sheets()
    content = proforma.content_of(LINES, TOTAL, TERMS, approval)
    asyncio.run(proforma.write(sheets, "file", HEADING, content, "%d/%m/%Y"))
    return sheets, content


@pytest.mark.parametrize(
    ("source", "tail"),
    [
        ("sunat", "T.C. venta SUNAT 3,7500 del 21/12/2026"),
        ("typed", "T.C. aplicado 3,7500 del 21/12/2026"),
    ],
)
def test_approved_terms_end_with_the_rate_wording(source: str, tail: str) -> None:
    """R-PD9: sunat and typed rates print their wording, method and no cost or PEN."""
    sheets, _ = _written(_approval(source=source))

    terms = sheets.named[proforma.TERMS][0][0]

    assert terms == f"{TERMS}\nMargen aplicado: 12 % sobre el total\n{tail}"
    assert terms.endswith(tail)
    for banned in ("S/", "PEN", "3100", "costo"):
        assert banned not in terms


def test_a_write_read_back_and_write_again_keeps_one_rate_line() -> None:
    """R-PD9: a hand edit strips the trailing rate line so the next write adds it once."""
    approval = _approval()
    sheets, content = _written(approval)
    found = asyncio.run(proforma.read(sheets, "file"))
    assert not proforma.is_hand_edit(found, proforma.digest(content), content)

    sheets.named[proforma.LINES][0][2] = "Mantel editado"
    found = asyncio.run(proforma.read(sheets, "file"))
    assert proforma.is_hand_edit(found, proforma.digest(content), content)
    edit = proforma.hand_edit(found, LINES, proforma.digest(content), content)
    assert edit.terms == TERMS

    again = proforma.content_of(edit.lines, edit.total, edit.terms, approval)
    asyncio.run(proforma.write(sheets, "file", HEADING, again, "%d/%m/%Y"))
    printed = sheets.named[proforma.TERMS][0][0]

    assert printed == content.terms[0][0]
    assert printed.count("Margen aplicado:") == 1
    assert printed.count("T.C. venta SUNAT") == 1


def test_hand_edited_terms_are_stored_without_the_rate_line() -> None:
    """R-PD9, R-Q31: a person's terms keep their text and lose only the bot's rate line."""
    sheets, content = _written(_approval())
    rate_line = content.terms[0][0].removeprefix(f"{TERMS}\n")
    sheets.named[proforma.TERMS] = [[f"A 30 días\n{rate_line}"]]

    edit = proforma.hand_edit(
        asyncio.run(proforma.read(sheets, "file")), LINES, proforma.digest(content), content
    )

    assert edit.terms == "A 30 días"


def test_a_guarded_unapproved_or_unguarded_version_keeps_its_terms_unchanged() -> None:
    """R-PD9: only a guarded, approved version prints the rate line; others stay byte for byte."""
    plain = proforma.content_of(LINES, TOTAL, TERMS)
    for approval in (
        None,
        _approval(guarded=False),
        _approval(state="draft"),
        _approval(state="pending_approval"),
    ):
        content = proforma.content_of(LINES, TOTAL, TERMS, approval)
        assert content.terms == plain.terms == [[TERMS]]
        assert content.rate_line is None
        assert proforma.digest(content) == proforma.digest(plain)

    sheets = _Sheets()
    asyncio.run(proforma.write(sheets, "file", HEADING, plain, "%d/%m/%Y"))
    assert sheets.named[proforma.TERMS] == [[TERMS]]


@pytest.mark.parametrize(
    ("line_pcts", "method"),
    [
        ((Decimal("15"), Decimal("15")), "15 % por línea"),
        ((Decimal("15"), Decimal("20.5")), "por línea: 15 %, 20.5 %"),
    ],
)
def test_a_per_line_version_prints_the_method_and_each_markup(
    line_pcts: tuple[Decimal, Decimal], method: str
) -> None:
    """R-PD9: a per-line version prints its method and the percentages applied."""
    approval = proforma.Approval(
        guarded=True,
        state="approved",
        markup_method="per_line",
        line_pcts=line_pcts,
        rate=Decimal("3.75"),
        rate_date=RATE_DATE,
        rate_source="sunat",
    )

    content = proforma.content_of(LINES, TOTAL, TERMS, approval)

    assert f"Margen aplicado: {method}\n" in content.terms[0][0]
