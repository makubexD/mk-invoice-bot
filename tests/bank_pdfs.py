"""Synthetic bank-statement PDFs, built in memory with no PDF library (E-D037 spike).

One page, Helvetica, one uncompressed content stream with one ``Tj`` per line. With a password the file is
encrypted with the standard security handler, RC4 128-bit (``/V 2 /R 3``), so tests can prove that a password
can be removed. Only synthetic values: no real account numbers.
"""

from __future__ import annotations

import hashlib
import os
from collections.abc import Sequence
from datetime import date

_PAD = bytes.fromhex("28BF4E5E4E758A4164004E56FFFA01082E2E00B6D0683E802F0CA9FE6453697A")


def _rc4(key: bytes, data: bytes) -> bytes:
    s = list(range(256))
    j = 0
    for i in range(256):
        j = (j + s[i] + key[i % len(key)]) % 256
        s[i], s[j] = s[j], s[i]
    out = bytearray()
    i = j = 0
    for byte in data:
        i = (i + 1) % 256
        j = (j + s[i]) % 256
        s[i], s[j] = s[j], s[i]
        out.append(byte ^ s[(s[i] + s[j]) % 256])
    return bytes(out)


def _pad(password: str) -> bytes:
    return (password.encode("latin-1") + _PAD)[:32]


def _owner_entry(owner: str, user: str) -> bytes:
    key = hashlib.md5(_pad(owner)).digest()  # noqa: S324 - the PDF standard handler mandates MD5
    for _ in range(50):
        key = hashlib.md5(key).digest()  # noqa: S324 - same
    data = _pad(user)
    for i in range(20):
        data = _rc4(bytes(b ^ i for b in key), data)
    return data


def _file_key(owner_entry: bytes, perms: int, file_id: bytes, user: str) -> bytes:
    h = hashlib.md5(  # noqa: S324 - same
        _pad(user) + owner_entry + perms.to_bytes(4, "little", signed=True) + file_id
    ).digest()
    for _ in range(50):
        h = hashlib.md5(h[:16]).digest()  # noqa: S324 - same
    return h[:16]


def _user_entry(key: bytes, file_id: bytes) -> bytes:
    data = hashlib.md5(_PAD + file_id).digest()  # noqa: S324 - same
    for i in range(20):
        data = _rc4(bytes(b ^ i for b in key), data)
    return data + bytes(16)


def _object_key(key: bytes, num: int) -> bytes:
    material = key + num.to_bytes(3, "little") + (0).to_bytes(2, "little")
    return hashlib.md5(material).digest()[:16]  # noqa: S324 - same


def _escape(text: str) -> str:
    return text.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")


def _pdf_from_ops(ops: Sequence[str], *, password: str | None = None, padding: int = 0) -> bytes:
    """Assemble a one-page PDF whose content stream runs ``ops``."""
    stream = "\n".join(ops).encode("latin-1")
    if padding:  # a content-stream comment: size without text
        stream += b"\n%" + os.urandom(padding).translate(None, b"\r\n")  # random: stays large when saved
    file_id = os.urandom(16)
    key = b""
    encrypt = ""
    if password is not None:
        perms = -4
        owner = _owner_entry(os.urandom(8).hex(), password)
        key = _file_key(owner, perms, file_id, password)
        user = _user_entry(key, file_id)
        stream = _rc4(_object_key(key, 4), stream)
        encrypt = (
            f" /Encrypt << /Filter /Standard /V 2 /R 3 /Length 128 /P {perms}"
            f" /O <{owner.hex()}> /U <{user.hex()}> >>"
        )
    bodies = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 595 842] /Contents 4 0 R"
        b" /Resources << /Font << /F1 5 0 R >> >> >>",
        b"<< /Length %d >>\nstream\n" % len(stream) + stream + b"\nendstream",
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
    ]
    out = bytearray(b"%PDF-1.4\n")
    offsets = []
    for number, body in enumerate(bodies, start=1):
        offsets.append(len(out))
        out += b"%d 0 obj\n" % number + body + b"\nendobj\n"
    xref = len(out)
    out += b"xref\n0 %d\n0000000000 65535 f \n" % (len(bodies) + 1)
    for offset in offsets:
        out += b"%010d 00000 n \n" % offset
    ident = file_id.hex()
    trailer = f"trailer\n<< /Size {len(bodies) + 1} /Root 1 0 R /ID [<{ident}> <{ident}>]{encrypt} >>\n"
    out += trailer.encode("latin-1") + b"startxref\n%d\n%%%%EOF\n" % xref
    return bytes(out)


def statement_pdf(lines: Sequence[str], *, password: str | None = None, padding: int = 0) -> bytes:
    """A one-page PDF with one text line per entry; encrypted when ``password`` is given.

    ``padding`` adds that many bytes that show no text.
    """
    ops = ["BT", "/F1 12 Tf", "14 TL", "50 780 Td"]
    ops += [f"({_escape(line)}) Tj T*" for line in lines]
    ops.append("ET")
    return _pdf_from_ops(ops, password=password, padding=padding)


def placed_pdf(items: Sequence[tuple[str, float, float]]) -> bytes:
    """A one-page PDF drawing each ``(text, x, y)`` at that baseline, in the order given."""
    ops = ["BT", "/F1 12 Tf"]
    ops += [f"1 0 0 1 {x} {y} Tm ({_escape(text)}) Tj" for text, x, y in items]
    ops.append("ET")
    return _pdf_from_ops(ops)


def sized_placed_pdf(items: Sequence[tuple[str, float, float, float]]) -> bytes:
    """A one-page PDF drawing each ``(text, x, y, size)`` at that baseline and font size, in order."""
    ops = ["BT"]
    ops += [f"/F1 {size} Tf 1 0 0 1 {x} {y} Tm ({_escape(text)}) Tj" for text, x, y, size in items]
    ops.append("ET")
    return _pdf_from_ops(ops)


def _money(value: float | None, label: str) -> list[str]:
    return [] if value is None else [f"{label} {value:,.2f}"]


def range_lines(  # noqa: PLR0913 - signature fixed by the plan; later steps call it
    last4: str,
    currency_word: str,
    start: date,
    end: date,
    *,
    total_in: float | None = 1200.0,
    total_out: float | None = 800.0,
    closing: float | None = 5000.0,
) -> list[str]:
    """A statement that reports a date range (``Periodo: dd/mm/yyyy al dd/mm/yyyy``)."""
    return [
        "ESTADO DE CUENTA",
        f"Cuenta: 191-****{last4}",
        f"Moneda: {currency_word}",
        f"Periodo: {start:%d/%m/%Y} al {end:%d/%m/%Y}",
        *_money(total_in, "Total abonos"),
        *_money(total_out, "Total cargos"),
        *_money(closing, "Saldo final"),
    ]


def month_lines_of(  # noqa: PLR0913 - signature fixed by the plan; later steps call it
    last4: str,
    currency_code: str,
    month_name: str,
    year: int,
    *,
    total_in: float | None = 1200.0,
    total_out: float | None = 800.0,
    closing: float | None = 5000.0,
) -> list[str]:
    """A statement that reports a whole month (``Mes: NOVIEMBRE 2026``)."""
    return [
        "EXTRACTO MENSUAL",
        f"Nro. de cuenta 0011-0000-0000{last4}",
        f"Moneda {currency_code}",
        f"Mes: {month_name} {year}",
        *_money(total_in, "Depositos"),
        *_money(total_out, "Retiros"),
        *_money(closing, "Saldo al cierre"),
    ]
