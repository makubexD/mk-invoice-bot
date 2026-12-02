"""R-S2: the mk_sunat adapter maps types and errors and wraps nothing else."""

import asyncio
import dataclasses
import time
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from typing import Any, cast

import httpx
import mk_sunat
import psycopg
import pytest

from invoicebot.secrets import SecretMissing, Secrets, SecretStore
from invoicebot.store import padron
from invoicebot.store.db import Pool
from invoicebot.sunat.mk_adapter import ADAPTER, SECRETS, MkSunatPort, PadronTables
from invoicebot.sunat.port import (
    DocFile,
    DocKey,
    SunatBlocked,
    SunatInvalid,
    SunatNotDownloadable,
    SunatNotFound,
    SunatUnavailable,
)

NOW = datetime(2026, 12, 1, tzinfo=UTC)
TIMEOUT = 7.5
LOOKUP_TIMEOUT = 0.05
#: The fetch cases never touch the padrón, so no pool is needed.
NO_POOL = cast("Pool", None)
KEY = DocKey("20000000001", "01", "F001", 1, "recibido")
LIB_KEY = mk_sunat.DocKey(ruc_emisor="20000000001", tipo="01", serie="F001", numero=1, modo="recibido")
LIB_PDF = mk_sunat.DocFile(kind=mk_sunat.FileKind.pdf, filename="a.pdf", content=b"%PDF-1.4 x", sha256="ab")
PDF_BODY = b"%PDF-1.4 synthetic"


def _secrets(values: dict[str, str]) -> Secrets:
    return SecretStore(values).scoped(ADAPTER, set(SECRETS))


def _port(client: httpx.AsyncClient | None = None) -> MkSunatPort:
    return MkSunatPort(_secrets({"perunio_api_key": "test-key"}), TIMEOUT, LOOKUP_TIMEOUT, NO_POOL, client)


def _pool() -> Pool:
    """A pool whose connections are never used: the padrón reads are patched out."""

    class _Pool:
        @asynccontextmanager
        async def connection(self) -> AsyncIterator[None]:
            yield None

    return cast("Pool", _Pool())


def _fail_if_called(request: httpx.Request) -> httpx.Response:
    pytest.fail(f"no request may be sent, got {request.url}")


def _raising(error: Exception) -> Any:
    async def fetch(*args: object, **kwargs: object) -> None:
        raise error

    return fetch


async def test_fetch_maps_the_library_result(monkeypatch: pytest.MonkeyPatch) -> None:
    """R-S2: a library Fetched becomes a port Fetched, field by field."""
    lib_fetched = mk_sunat.Fetched(
        key=LIB_KEY, files=(LIB_PDF,), provider="perunio", fetched_at=NOW, credits_left=41
    )

    async def fetch(*args: object, **kwargs: object) -> mk_sunat.Fetched:
        return lib_fetched

    monkeypatch.setattr(mk_sunat, "fetch_document", fetch)

    fetched = await _port().fetch_document(KEY, frozenset({"pdf"}))

    assert fetched.files == (DocFile("pdf", "a.pdf", LIB_PDF.content, "ab"),)
    assert fetched.key == KEY
    assert fetched.provider == "perunio"
    assert fetched.credits_left == 41
    assert fetched.fetched_at == NOW


@pytest.mark.parametrize(
    ("error", "expected"),
    [
        (mk_sunat.InvalidKey("x"), SunatInvalid),
        (mk_sunat.InvalidRuc("x"), SunatInvalid),
        (mk_sunat.NotFound("x"), SunatNotFound),
        (mk_sunat.NotDownloadable("x"), SunatNotDownloadable),
        (mk_sunat.ProviderUnavailable("x"), SunatUnavailable),
        (mk_sunat.QuotaExhausted("x"), SunatBlocked),
        (mk_sunat.AuthFailed("x"), SunatBlocked),
        (mk_sunat.SourceChanged("x"), SunatBlocked),
    ],
)
async def test_fetch_maps_each_library_error(
    monkeypatch: pytest.MonkeyPatch, error: mk_sunat.SunatError, expected: type[Exception]
) -> None:
    """R-S2: each library error becomes its port error."""
    monkeypatch.setattr(mk_sunat, "fetch_document", _raising(error))

    with pytest.raises(expected) as raised:
        await _port().fetch_document(KEY, frozenset({"pdf"}))

    assert type(raised.value) is expected


@pytest.mark.parametrize(
    ("error", "kind"),
    [
        (mk_sunat.QuotaExhausted("x"), "quota"),
        (mk_sunat.AuthFailed("x"), "auth"),
        (mk_sunat.SourceChanged("x"), "changed"),
    ],
)
async def test_fetch_blocked_keeps_its_kind(
    monkeypatch: pytest.MonkeyPatch, error: mk_sunat.SunatError, kind: str
) -> None:
    """R-S2: quota, auth and changed map to the matching SunatBlocked kind."""
    monkeypatch.setattr(mk_sunat, "fetch_document", _raising(error))

    with pytest.raises(SunatBlocked) as raised:
        await _port().fetch_document(KEY, frozenset({"pdf"}))

    assert raised.value.kind == kind


async def test_not_downloadable_is_not_invalid(monkeypatch: pytest.MonkeyPatch) -> None:
    """E-D057: a NotDownloadable never becomes a SunatInvalid, though the library makes it an InvalidKey."""
    monkeypatch.setattr(mk_sunat, "fetch_document", _raising(mk_sunat.NotDownloadable("guía")))

    with pytest.raises(SunatNotDownloadable) as raised:
        await _port().fetch_document(KEY, frozenset({"pdf"}))

    assert not isinstance(raised.value, SunatInvalid)


async def test_unavailable_carries_retry_and_billing(monkeypatch: pytest.MonkeyPatch) -> None:
    """R-S2: ProviderUnavailable keeps retry_after, may_have_billed and the paid files."""
    error = mk_sunat.ProviderUnavailable("x", may_have_billed=True, paid_files=(LIB_PDF,), retry_after=30)
    monkeypatch.setattr(mk_sunat, "fetch_document", _raising(error))

    with pytest.raises(SunatUnavailable) as raised:
        await _port().fetch_document(KEY, frozenset({"pdf"}))

    assert raised.value.retry_after == 30
    assert raised.value.may_have_billed is True
    assert raised.value.paid_files == (DocFile("pdf", "a.pdf", LIB_PDF.content, "ab"),)


async def test_blocked_carries_billing(monkeypatch: pytest.MonkeyPatch) -> None:
    """R-S2: SourceChanged keeps may_have_billed."""
    monkeypatch.setattr(
        mk_sunat, "fetch_document", _raising(mk_sunat.SourceChanged("x", may_have_billed=True))
    )

    with pytest.raises(SunatBlocked) as raised:
        await _port().fetch_document(KEY, frozenset({"pdf"}))

    assert raised.value.kind == "changed"
    assert raised.value.may_have_billed is True


async def test_unmapped_library_error_is_blocked_changed_with_its_billing(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """R-S5: a SunatError the table lacks becomes SunatBlocked("changed") and keeps the paid files."""

    class Other(mk_sunat.SunatError):
        pass

    error = Other("x", may_have_billed=True, paid_files=(LIB_PDF,))
    monkeypatch.setattr(mk_sunat, "fetch_document", _raising(error))

    with pytest.raises(SunatBlocked) as raised:
        await _port().fetch_document(KEY, frozenset({"pdf"}))

    assert raised.value.kind == "changed"
    assert raised.value.may_have_billed is True
    assert raised.value.paid_files == (DocFile("pdf", "a.pdf", LIB_PDF.content, "ab"),)
    assert "Other" in caplog.text


async def test_non_library_error_from_fetch_is_blocked_changed(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """R-S5: a ValueError from the library is SunatBlocked("changed"), logged by type only."""
    monkeypatch.setattr(mk_sunat, "fetch_document", _raising(ValueError("20000000001 secret detail")))

    with pytest.raises(SunatBlocked) as raised:
        await _port().fetch_document(KEY, frozenset({"pdf"}))

    assert raised.value.kind == "changed"
    assert "ValueError" in caplog.text
    assert "20000000001" not in caplog.text


@pytest.mark.parametrize("error", [ValueError("not iso"), psycopg.errors.UndefinedTable("gone")])
async def test_padron_failure_is_unavailable(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture, error: Exception
) -> None:
    """R-S1: a bad load time or a table swapped away is SunatUnavailable, logged without the RUC."""

    async def broken(self: PadronTables, ruc: str) -> None:
        raise error

    monkeypatch.setattr(PadronTables, "buscar", broken)

    with pytest.raises(SunatUnavailable):
        await _port().lookup_ruc("20000000001")

    assert type(error).__name__ in caplog.text
    assert "20000000001" not in caplog.text


async def test_padron_row_that_fails_to_build_is_invalid(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """R-S1: one RUC's bad padrón row is SunatInvalid, so a recheck goes on; the log has no RUC."""
    entry = padron.PadronEntry(
        row=padron.PadronRow(ruc="20000000001", razon_social="X", estado="ACTIVO", condicion="HABIDO"),
        address=padron.PadronAddress(*[""] * len(dataclasses.fields(padron.PadronAddress))),
    )

    async def loaded_at(conn: object) -> datetime:
        return NOW

    async def one_entry(conn: object, ruc: str) -> padron.PadronEntry:
        return entry

    def cannot_build(**fields: str) -> None:
        raise ValueError("bad row 20000000001")

    monkeypatch.setattr(padron, "loaded_at", loaded_at)
    monkeypatch.setattr(padron, "entry", one_entry)
    monkeypatch.setattr(mk_sunat, "Contribuyente", cannot_build)
    port = MkSunatPort(_secrets({"perunio_api_key": "k"}), TIMEOUT, LOOKUP_TIMEOUT, _pool(), None)

    with pytest.raises(SunatInvalid):
        await port.lookup_ruc("20000000001")

    assert "ValueError" in caplog.text
    assert "20000000001" not in caplog.text


@pytest.mark.parametrize("kinds", [frozenset({"zip"}), frozenset[str]()])
async def test_bad_kinds_never_reach_the_library(
    monkeypatch: pytest.MonkeyPatch, kinds: frozenset[str]
) -> None:
    """R-S2: an empty or unknown kind set is SunatInvalid and the library is not called."""
    monkeypatch.setattr(mk_sunat, "fetch_document", _raising(AssertionError("library called")))

    with pytest.raises(SunatInvalid):
        await _port().fetch_document(KEY, kinds)


async def test_bad_check_digit_is_invalid() -> None:
    """R-S2: the library's RUC check digit refuses a key and the port says SunatInvalid."""
    bad = DocKey("20000000002", "01", "F001", 1, "recibido")

    with pytest.raises(SunatInvalid):
        await _port().fetch_document(bad, frozenset({"pdf"}))


async def test_guia_is_not_downloadable_and_sends_nothing() -> None:
    """E-D057: a guía key is SunatNotDownloadable before any request leaves."""
    guia = DocKey("20000000001", "09", "T001", 1, "recibido")
    async with httpx.AsyncClient(transport=httpx.MockTransport(_fail_if_called)) as client:
        with pytest.raises(SunatNotDownloadable):
            await _port(client).fetch_document(guia, frozenset({"pdf"}))


async def test_real_library_downloads_through_a_mock_transport() -> None:
    """R-S15: the real library, with HTTP mocked, returns the file body (no network)."""

    def answer(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, content=PDF_BODY)

    async with httpx.AsyncClient(transport=httpx.MockTransport(answer)) as client:
        fetched = await _port(client).fetch_document(KEY, frozenset({"pdf"}))

    assert [f.content for f in fetched.files] == [PDF_BODY]
    assert fetched.provider == "perunio"


def test_missing_key_fails_at_startup() -> None:
    """R-S2: a store without perunio_api_key raises SecretMissing when the port is built."""
    with pytest.raises(SecretMissing):
        MkSunatPort(_secrets({}), TIMEOUT, LOOKUP_TIMEOUT, NO_POOL)


def test_fetch_config_is_perunio_only() -> None:
    """R-S2: the library config names only Perunio, no SOL, and the given timeout."""
    cfg = _port()._fetch_cfg
    assert cfg.providers == ("perunio",)
    assert cfg.sol_enabled is False
    assert cfg.timeout_seconds == TIMEOUT


async def test_lookup_has_its_own_deadline(monkeypatch: pytest.MonkeyPatch) -> None:
    """R-S1: a slow padrón read is SunatUnavailable at the lookup deadline, not the fetch one."""

    async def slow(self: PadronTables, ruc: str) -> None:
        await asyncio.sleep(1)

    monkeypatch.setattr(PadronTables, "buscar", slow)
    started = time.monotonic()

    with pytest.raises(SunatUnavailable):
        await _port().lookup_ruc("20000000001")

    assert time.monotonic() - started < 0.5
