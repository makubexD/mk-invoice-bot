"""R-S1: the SunatPort types, errors and key text."""

from __future__ import annotations

import ast
import dataclasses
import sys
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest

from invoicebot.sunat.port import (
    DocFile,
    DocKey,
    Establishment,
    Fetched,
    SunatBlocked,
    SunatInvalid,
    SunatNotDownloadable,
    SunatNotFound,
    SunatPortError,
    SunatUnavailable,
    Taxpayer,
    doc_key_text,
)

NOW = datetime(2026, 11, 30, tzinfo=UTC)
KEY = DocKey("20000000001", "01", "E001", 40, "recibido")


def test_doc_key_builds_and_renders() -> None:
    """R-S1: a valid key builds and renders as ruc-tipo-serie-numero."""
    assert doc_key_text(KEY) == "20000000001-01-E001-40"


@pytest.mark.parametrize(
    ("ruc", "tipo", "serie", "numero", "bad_field"),
    [
        ("2000000001", "01", "E001", 40, "ruc_emisor"),
        ("20000000001", "02", "E001", 40, "tipo"),
        ("20000000001", "01", "e001", 40, "serie"),
        ("20000000001", "01", "E01", 40, "serie"),
        ("20000000001", "01", "../.", 40, "serie"),
        ("20000000001", "01", "E001", 0, "numero"),
    ],
)
def test_doc_key_rejects_bad_field(ruc: str, tipo: str, serie: str, numero: int, bad_field: str) -> None:
    """R-S1: a malformed ruc, tipo, serie or numero raises SunatInvalid naming the field."""
    with pytest.raises(SunatInvalid, match=f"DocKey.{bad_field}$"):
        DocKey(ruc, tipo, serie, numero, "recibido")


def test_unavailable_keeps_retry_after() -> None:
    """R-S1: SunatUnavailable carries retry_after."""
    assert SunatUnavailable(retry_after=30).retry_after == 30


def test_unavailable_without_delay_message() -> None:
    """R-S1: SunatUnavailable without retry_after has a clean message."""
    assert str(SunatUnavailable()) == "SUNAT unavailable"


def test_blocked_keeps_kind() -> None:
    """R-S1: SunatBlocked carries its kind."""
    assert SunatBlocked("quota").kind == "quota"


@pytest.mark.parametrize(
    "cls", [SunatInvalid, SunatNotFound, SunatNotDownloadable, SunatUnavailable, SunatBlocked]
)
def test_errors_share_a_base(cls: type[Exception]) -> None:
    """R-S1: every port error is a SunatPortError."""
    assert issubclass(cls, SunatPortError)


def test_error_defaults_carry_no_billing() -> None:
    """R-S1: a plain error says it did not bill and paid for no files."""
    err = SunatInvalid("x")
    assert err.may_have_billed is False
    assert err.paid_files == ()


def test_unavailable_keeps_billing_facts() -> None:
    """R-S1: SunatUnavailable keeps its message, retry_after and billing facts."""
    paid = DocFile("xml", "a.xml", b"x", "00")
    err = SunatUnavailable(30, may_have_billed=True, paid_files=(paid,))
    assert str(err) == "SUNAT unavailable (retry after 30s)"
    assert err.retry_after == 30
    assert err.may_have_billed is True
    assert err.paid_files == (paid,)


def test_unavailable_none_still_builds() -> None:
    """R-S1: SunatUnavailable(None) keeps the clean message."""
    assert str(SunatUnavailable(None)) == "SUNAT unavailable"


def test_blocked_keeps_billing_fact() -> None:
    """R-S1: SunatBlocked keeps kind and may_have_billed."""
    err = SunatBlocked("quota", may_have_billed=True)
    assert err.kind == "quota"
    assert err.may_have_billed is True


def test_not_downloadable_is_not_invalid() -> None:
    """E-D057: SunatNotDownloadable is a port error but never a SunatInvalid."""
    err = SunatNotDownloadable("guía")
    assert isinstance(err, SunatPortError)
    assert not isinstance(err, SunatInvalid)


def _instances() -> list[tuple[Any, str]]:
    doc_file = DocFile("xml", "a.xml", b"x", "00")
    establishment = Establishment("0000", "SE", "Calle 1", None)
    return [
        (KEY, "numero"),
        (doc_file, "filename"),
        (Fetched(KEY, (doc_file,), "sol", NOW, None), "provider"),
        (establishment, "codigo"),
        (Taxpayer("20000000001", "ACME", "ACTIVO", "HABIDO", "Calle 1", (establishment,), "sol", NOW), "ruc"),
    ]


@pytest.mark.parametrize(("obj", "field"), _instances())
def test_dataclasses_are_frozen(obj: Any, field: str) -> None:
    """R-S1: the port dataclasses cannot be mutated."""
    with pytest.raises(dataclasses.FrozenInstanceError):
        setattr(obj, field, "other")


def test_port_imports_only_the_standard_library() -> None:
    """R-S1: port.py imports only standard-library modules."""
    source = Path(__file__).parents[2] / "src" / "invoicebot" / "sunat" / "port.py"
    modules: set[str] = set()
    for node in ast.walk(ast.parse(source.read_text(encoding="utf-8"))):
        if isinstance(node, ast.Import):
            modules |= {alias.name.split(".")[0] for alias in node.names}
        elif isinstance(node, ast.ImportFrom) and node.module and node.level == 0:
            modules.add(node.module.split(".")[0])
    assert modules <= set(sys.stdlib_module_names)


def test_invoice_bytes_stay_out_of_reprs() -> None:
    """R-S1: repr of a DocFile, a Fetched and a SunatPortError never shows file content."""
    paid = DocFile("xml", "a.xml", b"SECRET", "00")
    fetched = Fetched(KEY, (paid,), "perunio", NOW, None)
    err = SunatPortError("boom", paid_files=(paid,))
    for obj in (paid, fetched, err):
        assert "SECRET" not in repr(obj)
