"""The mail that asks a supplier for prices (R-Q56): plain text, and the same as HTML with a table."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from html import escape
from typing import Any

from psycopg import AsyncConnection

from invoicebot.kernel.amounts import plain
from invoicebot.kernel.mail import MailDraft
from invoicebot.modules.catalog import api as catalog_api
from invoicebot.modules.purchases import ids, records

_AREAS = frozenset({ids.AREA})
#: The role of the supplier's contact the mail greets (§5).
_CONTACT_ROLE = "ventas"
#: Stands where the table goes while the text around it is escaped; no text or name can hold it.
_TABLE = "\0"


async def request_mail(
    conn: AsyncConnection[Any],
    texts: Mapping[str, str],
    request: records.Request,
    supplier: catalog_api.Party,
    sender: str,
) -> MailDraft:
    """The mail of what the request asked (version 0), to the supplier's quote address.

    ``sender`` is the name that signs it.
    """
    asked = await records.get_version(conn, request.id, 0)
    lines = [] if asked is None else await records.version_lines(conn, asked.id)
    rows = [await _row(conn, line) for line in lines]
    place, address, anexo = await _place(conn, texts, request.place_branch_id)
    text = texts["CP-202"].format(
        contact=await _contact(conn, supplier.id),
        table=_TABLE,
        place=place,
        address=address,
        anexo=anexo,
        date="" if request.deliver_on is None else f"{request.deliver_on:%d/%m}",
    )
    # "Hola {contact}," with no contact, and a place with no address.
    text = text.replace(" ,", ",", 1).replace(" ()", "")
    text = f"{text}\n{texts['CP-213'].format(sender=sender)}"
    columns = texts["CP-203"].split(";")
    written = "\n".join(" · ".join(cell for cell in row if cell) for row in rows)
    before, _, after = text.partition(_TABLE)
    subject = texts["CP-201"].format(group=await _group(conn, lines), number=request.number)
    return MailDraft(
        (supplier.quote_email or "",),
        f"{before}{written}{after}",
        subject=" ".join(subject.split()),
        html=f"{_paragraph(before)}{_table(columns, rows)}{_paragraph(after)}",
    )


async def follow_up(
    conn: AsyncConnection[Any],
    texts: Mapping[str, str],
    supplier: catalog_api.Party,
    sender: str,
    text_id: str,
    values: Mapping[str, str],
) -> MailDraft:
    """One of the replies CP-204 to CP-212 to the supplier's quote address, signed by ``sender``."""
    template = texts[text_id]
    contact = await _contact(conn, supplier.id) if "{contact}" in template else ""
    text = template.format(contact=contact, **values)
    if not contact:
        text = text.replace("Hola ,", "Hola,", 1)
    return MailDraft((supplier.quote_email or "",), f"{text}\n{texts['CP-213'].format(sender=sender)}")


async def _row(conn: AsyncConnection[Any], line: records.Line) -> tuple[str, ...]:
    """The cells of CP-203: quantity, unit, name, how many each holds and no remark."""
    product = await catalog_api.get_product(conn, _AREAS, line.product_id)
    name = "" if product is None else product.name
    holds = f"x {product.factor}" if product is not None and product.factor > 1 else ""
    return plain(line.quantity), line.unit or "", name, holds, ""


async def _place(
    conn: AsyncConnection[Any], texts: Mapping[str, str], branch_id: int | None
) -> tuple[str, str, str]:
    branch = None if branch_id is None else await catalog_api.get_branch(conn, _AREAS, branch_id)
    if branch is None:
        return texts["CP-190"], "", ""
    anexo = f"anexo {branch.anexo_code}" if branch.anexo_code else ""
    if anexo and branch.address:
        anexo = f", {anexo}"
    return branch.name, branch.address or "", anexo


async def _contact(conn: AsyncConnection[Any], supplier_id: int) -> str:
    for contact in await catalog_api.supplier_contacts(conn, _AREAS, supplier_id):
        if (contact.role or "").strip().casefold() == _CONTACT_ROLE:
            return contact.name
    return ""


async def _group(conn: AsyncConnection[Any], lines: Sequence[records.Line]) -> str:
    """The category of the first line's product."""
    product = await catalog_api.get_product(conn, _AREAS, lines[0].product_id) if lines else None
    for category in await catalog_api.product_categories(conn, _AREAS):
        if product is not None and category.id == product.category_id:
            return category.name
    return ""


def _paragraph(text: str) -> str:
    lines = escape(text.strip("\n")).replace("\n", "<br>\n")
    return f"<p>{lines}</p>\n"


def _table(columns: Sequence[str], rows: Sequence[Sequence[str]]) -> str:
    head = "".join(f"<th>{escape(column)}</th>" for column in columns)
    body = "".join("<tr>" + "".join(f"<td>{escape(cell)}</td>" for cell in row) + "</tr>\n" for row in rows)
    return f'<table border="1" cellpadding="4">\n<tr>{head}</tr>\n{body}</table>\n'
