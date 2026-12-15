"""The sample page "Ver PDF" sends from /admin: invented data, drawn as a real list is (R-E49).

It is no operation's document: nothing goes to Drive and no record changes.
"""

from __future__ import annotations

import asyncio
import secrets
from collections.abc import Mapping
from decimal import Decimal
from functools import partial
from pathlib import Path
from typing import Any

from psycopg import AsyncConnection

from invoicebot.channels.base import SAMPLES_DIRECTORY, Document
from invoicebot.kernel.live_settings import Sample, SampleRefused
from invoicebot.modules.exports import images, packing_data, packing_pdf
from invoicebot.modules.exports.packing_file import printed
from invoicebot.modules.exports.settings import ExportsSettings

_CAPTION = "EM-590"
_FILE_NAME = "packing-muestra.pdf"
#: Invented lines with six-digit totals, the widest a list is likely to print.
_LINES = (
    packing_data.Line(Decimal(8000), "Producto de muestra A", Decimal(10), Decimal(82000)),
    packing_data.Line(Decimal(1500), "Producto de muestra B", Decimal("12.5"), Decimal(19500)),
    packing_data.Line(Decimal(500), "Producto de muestra C", Decimal(8), Decimal("4345.67")),
)


def _invented(settings: ExportsSettings, texts: Mapping[str, str]) -> packing_data.PackingList:
    text = partial(printed, texts)
    return packing_data.PackingList(
        letterhead=text("EM-301"),
        seller=text("EM-304") or "Empresa de muestra",
        buyer="Cliente de muestra\nAvenida Ejemplo 123\nPaís de muestra",
        origin=settings.loading_port,
        destination="PUERTO DE MUESTRA",
        date="31/01/2026",
        remarks="Muestra sin valor.",
        container_type="40' HC",
        container="MSCU0000000",
        seal_customs="AA000000",
        seal_line="BB000000",
        tare_kg=Decimal(3900),
        pallets=Decimal(20),
        gross_total_kg=sum((line.gross_kg for line in _LINES), Decimal(0)),
        words={text_id: text(text_id) for text_id in packing_data.WORD_IDS},
        lines=_LINES,
    )


def _write(path: Path, pdf: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    half = path.with_suffix(".part")
    half.write_bytes(pdf)
    half.replace(path)


async def _make(
    data_dir: Path,
    conn: AsyncConnection[Any],
    settings: ExportsSettings,
    texts: Mapping[str, str],
    person: str,  # noqa: ARG001 - Sample.make's signature
) -> Document:
    try:
        # Through the Sheet's rows and back: a text a real list refuses is refused here the same way.
        data = packing_data.from_rows(packing_data.to_rows(_invented(settings, texts)))
    except packing_data.PackingListError as error:
        raise SampleRefused("EM-083", cell=error.cell, field=error.name) from error
    pictures = await images.pictures(conn)
    pdf = await asyncio.to_thread(packing_pdf.draw, data, pictures, settings.design)
    # One file per press: a sample still waiting in the outbox keeps its own bytes and size.
    path = (data_dir / SAMPLES_DIRECTORY / f"{secrets.token_hex(16)}.pdf").resolve()
    await asyncio.to_thread(_write, path, pdf)
    return Document(path=str(path), filename=_FILE_NAME, mime="application/pdf", size=len(pdf))


def of(data_dir: Path) -> Sample:
    """The sample of the packing list, written under ``data_dir``."""
    return Sample(_CAPTION, partial(_make, data_dir))
