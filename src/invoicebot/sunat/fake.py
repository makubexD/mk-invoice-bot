"""An in-memory ``SunatPort`` over a fixed table of taxpayers and documents (R-S3).

Tests use it, and E3a uses it until config picks ``mk_sunat``. It can be told to
raise any R-S1 error for a given RUC or document key.
"""

from __future__ import annotations

import hashlib
from collections.abc import Callable, Mapping
from dataclasses import replace
from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any, cast

import yaml

from invoicebot.sunat.port import (
    FILE_KINDS,
    DocFile,
    DocKey,
    Establishment,
    Fetched,
    FileKind,
    SunatBlocked,
    SunatInvalid,
    SunatNotFound,
    SunatPortError,
    Taxpayer,
    doc_key_text,
    is_ruc,
)

_DEFAULT_CREDITS = 100
_SOURCE = "fake"
#: The rate the fake answers for every day.
FAKE_RATE = Decimal("3.750")


def _text(entry: Mapping[str, Any], field: str) -> str:
    """Return a required string field of a YAML entry, or raise ValueError."""
    value = entry.get(field)
    if not isinstance(value, str):
        raise ValueError(f"field {field!r} must be a string")
    return value


def _optional_text(entry: Mapping[str, Any], field: str) -> str | None:
    """Return an optional string field of a YAML entry: None when absent or null."""
    return None if entry.get(field) is None else _text(entry, field)


def _entry(raw: object, what: str) -> Mapping[str, Any]:
    """Return ``raw`` as a mapping, or raise ValueError."""
    if not isinstance(raw, dict):
        raise ValueError(f"{what} must be a mapping")
    return cast("Mapping[str, Any]", raw)


_ESTABLISHMENT_FIELDS = frozenset({"codigo", "tipo", "direccion", "ubigeo"})
_TAXPAYER_FIELDS = frozenset(
    {"ruc", "razon_social", "estado", "condicion", "direccion_fiscal", "establishments"}
)


def _reject_unknown(entry: Mapping[str, Any], allowed: frozenset[str]) -> None:
    """Raise ValueError naming the first field of ``entry`` that is not in ``allowed``."""
    unknown = set(entry) - allowed
    if unknown:
        raise ValueError(f"unknown field {sorted(unknown, key=str)[0]!r}")


def _establishment(raw: object) -> Establishment:
    """Build one establishment from its YAML entry."""
    entry = _entry(raw, "establishment")
    _reject_unknown(entry, _ESTABLISHMENT_FIELDS)
    return Establishment(
        codigo=_text(entry, "codigo"),
        tipo=_text(entry, "tipo"),
        direccion=_text(entry, "direccion"),
        ubigeo=_optional_text(entry, "ubigeo"),
    )


def _taxpayer(raw: object) -> Taxpayer:
    """Build one taxpayer from its YAML entry."""
    entry = _entry(raw, "taxpayer")
    _reject_unknown(entry, _TAXPAYER_FIELDS)
    raw_establishments = entry.get("establishments", [])
    if not isinstance(raw_establishments, list):
        raise ValueError("field 'establishments' must be a list")
    ruc = _text(entry, "ruc")
    if not is_ruc(ruc):
        raise ValueError(f"taxpayer ruc {ruc!r} is not 11 digits")
    return Taxpayer(
        ruc=ruc,
        razon_social=_text(entry, "razon_social"),
        estado=_text(entry, "estado"),
        condicion=_text(entry, "condicion"),
        direccion_fiscal=_text(entry, "direccion_fiscal"),
        establishments=tuple(_establishment(item) for item in raw_establishments),
        source=_SOURCE,
        fetched_at=datetime.now(UTC),
    )


def _document(raw: object) -> tuple[str, dict[str, bytes]]:
    """Build one ``(key text, files by kind)`` pair from its YAML entry."""
    entry = _entry(raw, "document")
    key = _canonical_key(_text(entry, "key"))
    _reject_unknown(entry, frozenset({"key", *FILE_KINDS}))
    files = {kind: _text(entry, kind).encode() for kind in FILE_KINDS if kind in entry}
    return key, files


def _canonical_key(key: str) -> str:
    """Return ``key`` if it is exactly what ``doc_key_text`` builds, so a fetch can reach it."""
    try:
        ruc, tipo, serie, numero = key.split("-")
        built = DocKey(ruc, tipo, serie, int(numero), "recibido")
    except (ValueError, SunatInvalid) as err:
        raise ValueError(f"document key {key!r} is not <ruc>-<tipo>-<serie>-<numero>") from err
    if doc_key_text(built) != key:
        raise ValueError(f"document key {key!r} is not canonical (numero without zeros)")
    return key


def _section(data: Mapping[str, Any], name: str) -> list[object]:
    """Return a top-level YAML list, empty when absent."""
    items = data.get(name, [])
    if not isinstance(items, list):
        raise ValueError(f"{name!r} must be a list")
    return items


def _build_all[T](
    items: list[object], name: str, build: Callable[[object], T], identity: Callable[[T], str], label: str
) -> list[T]:
    """Build every entry of a section; ValueError carries ``name[i]: `` and rejects a duplicate."""
    built: list[T] = []
    seen: set[str] = set()
    for index, item in enumerate(items):
        try:
            value = build(item)
            ident = identity(value)
            if ident in seen:
                raise ValueError(f"duplicate {label} {ident!r}")
        except ValueError as err:
            raise ValueError(f"{name}[{index}]: {err}") from err
        seen.add(ident)
        built.append(value)
    return built


def _credits(data: Mapping[str, Any]) -> int | None:
    """Return the YAML credits: default when absent, None when null."""
    if "credits" not in data:
        return _DEFAULT_CREDITS
    value = data["credits"]
    if value is not None and (not isinstance(value, int) or isinstance(value, bool)):
        raise ValueError("'credits' must be an integer or null")
    return value


class FakeSunat:
    """A ``SunatPort`` answering from fixed tables; ``fail`` makes it raise on demand."""

    def __init__(
        self,
        taxpayers: Mapping[str, Taxpayer],
        documents: Mapping[str, Mapping[str, bytes]],
        credits: int | None = _DEFAULT_CREDITS,  # noqa: A002  R-S3 names this parameter
    ) -> None:
        """Copy the tables; ``credits`` of None means unmetered."""
        self._taxpayers = dict(taxpayers)
        self._documents = {key: dict(files) for key, files in documents.items()}
        self._credits = credits
        self._failures: dict[str, SunatPortError] = {}
        self.calls: list[tuple[str, str]] = []

    @classmethod
    def from_yaml(cls, path: Path) -> FakeSunat:
        """Load the tables from a YAML file; ValueError names the path on any problem."""
        try:
            data = yaml.safe_load(path.read_text(encoding="utf-8"))
            data = {} if data is None else _entry(data, "file")
            taxpayers = _build_all(
                _section(data, "taxpayers"), "taxpayers", _taxpayer, lambda t: t.ruc, "ruc"
            )
            documents = _build_all(_section(data, "documents"), "documents", _document, lambda d: d[0], "key")
            starting_credits = _credits(data)
        except (OSError, yaml.YAMLError, ValueError) as err:
            raise ValueError(f"cannot load fake SUNAT file {path}: {err}") from err
        return cls({t.ruc: t for t in taxpayers}, dict(documents), starting_credits)

    def fail(self, target: str, error: SunatPortError) -> None:
        """Raise ``error`` on every call whose RUC or key text equals ``target``."""
        self._failures[target] = error

    def clear(self, target: str) -> None:
        """Stop failing calls for ``target``."""
        self._failures.pop(target, None)

    async def fetch_document(self, key: DocKey, kinds: frozenset[str]) -> Fetched:
        """Return the wanted kinds of a known document, spending one credit."""
        text = doc_key_text(key)
        self.calls.append(("fetch", text))
        if text in self._failures:
            raise self._failures[text].with_traceback(None)
        if not kinds <= FILE_KINDS:
            raise SunatInvalid(f"unknown kind {sorted(kinds - FILE_KINDS)[0]!r}")
        if self._credits is not None and self._credits <= 0:
            raise SunatBlocked("quota")
        files = self._documents.get(text)
        if files is None:
            raise SunatNotFound(f"unknown document {text}")
        missing = kinds - files.keys()
        if missing:
            raise SunatNotFound(f"document {text} has no {sorted(missing)[0]}")
        if self._credits is not None:
            self._credits -= 1
        return Fetched(
            key=key,
            files=tuple(_doc_file(text, kind, files[kind]) for kind in sorted(kinds)),
            provider="perunio",
            fetched_at=datetime.now(UTC),
            credits_left=self._credits,
        )

    async def lookup_ruc(self, ruc: str, conn: object | None = None) -> Taxpayer:  # noqa: ARG002  # port signature; the fake has no database
        """Return a known taxpayer, stamped with the time of the call; ``conn`` is unused."""
        self.calls.append(("lookup", ruc))
        if ruc in self._failures:
            raise self._failures[ruc].with_traceback(None)
        if not is_ruc(ruc):
            raise SunatInvalid("invalid ruc")
        taxpayer = self._taxpayers.get(ruc)
        if taxpayer is None:
            raise SunatNotFound(f"unknown ruc {ruc}")
        return replace(taxpayer, fetched_at=datetime.now(UTC))

    async def exchange_rate(self, day: date) -> Decimal:
        """Return ``FAKE_RATE``; ``fail`` on the day's ISO text makes it raise."""
        target = day.isoformat()
        self.calls.append(("rate", target))
        if target in self._failures:
            raise self._failures[target].with_traceback(None)
        return FAKE_RATE


def _doc_file(key_text: str, kind: str, content: bytes) -> DocFile:
    """Build the DocFile of one kind."""
    return DocFile(
        kind=cast("FileKind", kind),
        filename=f"{key_text}.{kind}",
        content=content,
        sha256=hashlib.sha256(content).hexdigest(),
    )
