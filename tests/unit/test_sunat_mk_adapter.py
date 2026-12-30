"""R-S2: the mk_sunat adapter maps types and errors and wraps nothing else."""

import asyncio
import time
from collections.abc import Awaitable, Callable
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from typing import Any, cast

import httpx
import mk_sunat
import psycopg
import pytest

from invoicebot.extract.fields import Field, Reading
from invoicebot.secrets import Secrets, SecretStore
from invoicebot.store.db import Pool
from invoicebot.store.invoices import CpStatus
from invoicebot.sunat.mk_adapter import (
    ADAPTER,
    APIPERU_ADAPTER,
    APIPERU_KEY,
    APIPERU_SECRETS,
    SECRETS,
    ApiperuValidator,
    MkSunatPort,
    PadronTables,
)
from invoicebot.sunat.port import (
    DocFile,
    DocKey,
    SunatBlocked,
    SunatDownloadsOff,
    SunatInvalid,
    SunatNotDownloadable,
    SunatNotFound,
    SunatUnavailable,
)

NOW = datetime(2026, 12, 1, tzinfo=UTC)
TIMEOUT = 7.5
ADAPTER_LOGGER = "invoicebot.sunat.mk_adapter"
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


def _fail_if_called(request: httpx.Request) -> httpx.Response:
    pytest.fail(f"no request may be sent, got {request.url}")


def _raising(error: BaseException) -> Any:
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


async def test_a_failed_download_logs_the_library_message_and_billing(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """R-S5: the library's message (HTTP status or httpx type) and the billing flag are logged."""
    error = mk_sunat.ProviderUnavailable("Perunio answered HTTP 502", may_have_billed=True)
    monkeypatch.setattr(mk_sunat, "fetch_document", _raising(error))

    with pytest.raises(SunatUnavailable):
        await _port().fetch_document(KEY, frozenset({"pdf"}))

    assert "ProviderUnavailable: Perunio answered HTTP 502 (may_have_billed=True)" in caplog.text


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
    assert raised.value.may_have_billed is True
    assert raised.value.paid_files == ()
    assert "ValueError" in caplog.text
    assert "20000000001" not in caplog.text


async def test_non_library_error_keeps_its_paid_files(monkeypatch: pytest.MonkeyPatch) -> None:
    """R-S5: a file already paid for survives a failure that is not a SunatError."""
    error = ValueError("x")
    vars(error)["paid_files"] = (LIB_PDF,)
    monkeypatch.setattr(mk_sunat, "fetch_document", _raising(error))

    with pytest.raises(SunatBlocked) as raised:
        await _port().fetch_document(KEY, frozenset({"pdf"}))

    assert raised.value.may_have_billed is True
    assert raised.value.paid_files == (DocFile("pdf", "a.pdf", LIB_PDF.content, "ab"),)


@pytest.mark.parametrize(
    ("attached", "expected"),
    [((LIB_PDF,), (DocFile("pdf", "a.pdf", LIB_PDF.content, "ab"),)), (None, ())],
)
async def test_cancelled_fetch_carries_port_files(
    monkeypatch: pytest.MonkeyPatch,
    attached: tuple[mk_sunat.DocFile, ...] | None,
    expected: tuple[DocFile, ...],
) -> None:
    """R-S5: a cancellation stays one, and carries what was paid for as port files."""
    error = asyncio.CancelledError()
    if attached is not None:
        vars(error)["paid_files"] = attached
    monkeypatch.setattr(mk_sunat, "fetch_document", _raising(error))

    with pytest.raises(asyncio.CancelledError) as raised:
        await _port().fetch_document(KEY, frozenset({"pdf"}))

    assert raised.value is error
    assert vars(raised.value)["paid_files"] == expected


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


async def test_real_library_cancel_keeps_the_file_already_read() -> None:
    """R-S5: cancelled during the second download, the real library hands over the first file."""
    second_started = asyncio.Event()

    answered: list[httpx.Request] = []

    async def answer(request: httpx.Request) -> httpx.Response:
        if answered:  # the first file was served; hold the second one
            second_started.set()
            await asyncio.Event().wait()
        answered.append(request)
        return httpx.Response(200, content=PDF_BODY)

    async with httpx.AsyncClient(transport=httpx.MockTransport(answer)) as client:
        call = asyncio.create_task(_port(client).fetch_document(KEY, frozenset({"pdf", "xml"})))
        async with asyncio.timeout(TIMEOUT):
            await second_started.wait()
        call.cancel()
        with pytest.raises(asyncio.CancelledError) as raised:
            await call

    assert [f.content for f in vars(raised.value)["paid_files"]] == [PDF_BODY]


async def test_without_a_key_a_download_is_refused_unasked() -> None:
    """R-S2, E-D660: no key means no request at all, so nothing can be billed."""
    async with httpx.AsyncClient(transport=httpx.MockTransport(_fail_if_called)) as client:
        port = MkSunatPort(_secrets({}), TIMEOUT, LOOKUP_TIMEOUT, NO_POOL, client)
        with pytest.raises(SunatDownloadsOff) as raised:
            await port.fetch_document(KEY, frozenset({"pdf"}))

    assert raised.value.may_have_billed is False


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


LISTED_DAY = date(2026, 12, 15)


def _rate_file(body: str) -> httpx.MockTransport:
    return httpx.MockTransport(lambda _request: httpx.Response(200, content=body.encode()))


async def test_todays_exchange_rate_is_the_selling_one() -> None:
    """R-Q15: the rate is the "venta" SUNAT lists for today."""
    async with httpx.AsyncClient(transport=_rate_file(f"{LISTED_DAY:%d/%m/%Y}|3.466|3.471|")) as client:
        assert await _port(client).exchange_rate(LISTED_DAY) == Decimal("3.471")


@pytest.mark.parametrize("body", ["01/01/2000|3.466|3.471|", "<html>Request Rejected</html>"])
async def test_a_file_without_todays_rate_is_unavailable(body: str) -> None:
    """R-Q15: another date or another page gives no rate."""
    async with httpx.AsyncClient(transport=_rate_file(body)) as client:
        with pytest.raises(SunatUnavailable):
            await _port(client).exchange_rate(LISTED_DAY)


async def test_a_day_the_file_does_not_list_is_unavailable() -> None:
    """R-Q15: SUNAT's file holds one day, so another day gives no rate, never that day's rate."""
    async with httpx.AsyncClient(transport=_rate_file(f"{LISTED_DAY:%d/%m/%Y}|3.466|3.471|")) as client:
        with pytest.raises(SunatUnavailable):
            await _port(client).exchange_rate(LISTED_DAY - timedelta(days=1))


async def test_a_day_not_listed_yet_is_logged_quietly(caplog: pytest.LogCaptureFixture) -> None:
    """R-Q15: an expected miss is not a warning."""
    async with httpx.AsyncClient(transport=_rate_file("01/01/2000|3.466|3.471|")) as client:
        with caplog.at_level("INFO"), pytest.raises(SunatUnavailable):
            await _port(client).exchange_rate(LISTED_DAY)
    assert [r.levelname for r in caplog.records if "exchange rate" in r.getMessage()] == ["INFO"]


async def test_an_unexpected_failure_reading_the_rate_is_unavailable_not_a_crash() -> None:
    """R-Q15: a failure outside the library's own errors still means "no rate", so pricing shows VE-020."""

    def broken(_request: httpx.Request) -> httpx.Response:
        raise RuntimeError("boom")

    async with httpx.AsyncClient(transport=httpx.MockTransport(broken)) as client:
        with pytest.raises(SunatUnavailable):
            await _port(client).exchange_rate(LISTED_DAY)


async def _ignore(reason: str) -> None:
    """Hear a refusal and do nothing."""


def _validator(on_refused: Callable[[str], Awaitable[None]] = _ignore) -> ApiperuValidator:
    secrets = SecretStore({APIPERU_KEY: "test-token"}).scoped(APIPERU_ADAPTER, set(APIPERU_SECRETS))
    return ApiperuValidator(secrets, TIMEOUT, on_refused)


def _reading(**overrides: str | None) -> Reading:
    values: dict[str, str | None] = {
        "ruc_emisor": "20000000001",
        "tipo": "01",
        "serie": "F001",
        "numero": "7",
        "fecha_emision": "2026-12-01",
        "total": "118.00",
        **overrides,
    }
    return Reading(
        fields={name: Field(value, "ocr", 1.0) for name, value in values.items() if value is not None},
        document_url=None,
    )


def _answering(monkeypatch: pytest.MonkeyPatch, result: str | BaseException) -> list[dict[str, Any]]:
    """Make the library answer the code ``result``, or raise it; return the calls it gets."""
    calls: list[dict[str, Any]] = []

    async def validate_document(cfg: object, key: mk_sunat.DocKey, **kwargs: Any) -> mk_sunat.Validation:
        calls.append({"key": key, **kwargs})
        if isinstance(result, BaseException):
            raise result
        return mk_sunat.Validation(estado="unknown", codigo=result)

    monkeypatch.setattr(mk_sunat, "validate_document", validate_document)
    return calls


@pytest.mark.parametrize("code", ["0", "1", "2", "3", "4"])
async def test_validator_passes_sunat_codes_through(monkeypatch: pytest.MonkeyPatch, code: str) -> None:
    """R-4.4: codes 0 to 4 become estado_cp with no issuer state."""
    calls = _answering(monkeypatch, code)

    status = await _validator().check(_reading())

    assert status == CpStatus(estado_cp=int(code), estado_ruc=None, cond_domi_ruc=None)
    assert calls == [
        {
            "key": mk_sunat.DocKey(
                ruc_emisor="20000000001", tipo="01", serie="F001", numero=7, modo="recibido"
            ),
            "issue_date": date(2026, 12, 1),
            "total": Decimal("118.00"),
            "client": None,
        }
    ]


def _info_messages(caplog: pytest.LogCaptureFixture) -> list[str]:
    """Return what the adapter logged at INFO."""
    return [
        record.getMessage()
        for record in caplog.records
        if record.name == ADAPTER_LOGGER and record.levelname == "INFO"
    ]


@pytest.mark.parametrize("code", ["0", "1", "2", "3", "4"])
async def test_validator_logs_the_code_apiperu_answered(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture, code: str
) -> None:
    """R-4.4, R-9.16: an answer is logged once, with its code and nothing of the receipt."""
    _answering(monkeypatch, code)
    caplog.set_level("INFO", logger=ADAPTER_LOGGER)
    reading = _reading()

    status = await _validator().check(reading)

    assert status == CpStatus(estado_cp=int(code), estado_ruc=None, cond_domi_ruc=None)
    messages = _info_messages(caplog)
    assert messages == [f"sunat: apiperu answered code {code}"]
    for name in ("ruc_emisor", "serie", "numero", "fecha_emision", "total"):
        assert reading.fields[name].value not in messages[0]


@pytest.mark.parametrize("code", ["5", "01"])
async def test_validator_unknown_code_is_no_answer(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture, code: str
) -> None:
    """R-4.4: any other code changes nothing, and is logged as a warning only."""
    _answering(monkeypatch, code)
    caplog.set_level("INFO", logger=ADAPTER_LOGGER)

    assert await _validator().check(_reading()) is None
    assert f"unknown code {code}" in caplog.text
    assert _info_messages(caplog) == []


@pytest.mark.parametrize(
    ("result", "overrides"),
    [
        pytest.param(mk_sunat.ProviderUnavailable("x"), {}, id="library-error"),
        pytest.param("1", {"total": None}, id="incomplete-reading"),
    ],
)
async def test_validator_with_no_answer_logs_no_answered_code(
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    result: str | BaseException,
    overrides: dict[str, str | None],
) -> None:
    """R-4.4: a library error and an incomplete reading log no answered code."""
    _answering(monkeypatch, result)
    caplog.set_level("INFO", logger=ADAPTER_LOGGER)

    assert await _validator().check(_reading(**overrides)) is None
    assert _info_messages(caplog) == []


@pytest.mark.parametrize(
    "error",
    [
        mk_sunat.AuthFailed("secret text"),
        mk_sunat.InvalidKey("secret text"),
        mk_sunat.ProviderUnavailable("secret text"),
        mk_sunat.QuotaExhausted("secret text"),
        mk_sunat.SourceChanged("secret text"),
    ],
)
async def test_validator_library_error_is_no_answer(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture, error: mk_sunat.SunatError
) -> None:
    """R-4.4: each library error gives no answer and only its class name is logged."""
    _answering(monkeypatch, error)

    assert await _validator().check(_reading()) is None
    assert type(error).__name__ in caplog.text
    assert "secret text" not in caplog.text


async def test_validator_bad_key_field_is_no_answer(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """R-4.4: a series the library's DocKey refuses asks nothing."""
    calls = _answering(monkeypatch, "1")

    assert await _validator().check(_reading(serie="??")) is None
    assert calls == []
    assert "InvalidKey" in caplog.text


@pytest.mark.parametrize(
    "overrides",
    [
        {"ruc_emisor": None},
        {"tipo": None},
        {"serie": None},
        {"numero": None},
        {"numero": "7a"},
        {"fecha_emision": None},
        {"fecha_emision": "01/12/2026"},
        {"total": None},
        {"total": "Infinity"},
    ],
)
async def test_validator_incomplete_reading_sends_nothing(
    monkeypatch: pytest.MonkeyPatch, overrides: dict[str, str | None]
) -> None:
    """R-4.4: a reading that cannot make the request is not asked about."""
    calls = _answering(monkeypatch, "1")

    assert await _validator().check(_reading(**overrides)) is None
    assert calls == []


async def test_validator_other_failure_is_no_answer(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """R-S2: any other failure gives no answer, so the queue never pays again."""
    _answering(monkeypatch, RuntimeError("secret text"))

    assert await _validator().check(_reading()) is None
    assert "RuntimeError at " in caplog.text
    assert "secret text" not in caplog.text


async def test_validator_cancellation_passes_through(monkeypatch: pytest.MonkeyPatch) -> None:
    """R-4.4: cancellation keeps its type."""
    _answering(monkeypatch, asyncio.CancelledError())

    with pytest.raises(asyncio.CancelledError):
        await _validator().check(_reading())


@pytest.mark.parametrize(
    ("error", "told"),
    [
        (mk_sunat.QuotaExhausted("x"), ["quota"]),
        (mk_sunat.AuthFailed("x"), ["auth"]),
        (mk_sunat.SourceChanged("x"), []),
    ],
)
async def test_validator_tells_only_a_refusal(
    monkeypatch: pytest.MonkeyPatch, error: BaseException, told: list[str]
) -> None:
    """BR-O12: a used-up quota or a refused token is reported; other errors are not."""
    _answering(monkeypatch, error)
    heard: list[str] = []

    async def on_refused(reason: str) -> None:
        heard.append(reason)

    assert await _validator(on_refused).check(_reading()) is None
    assert heard == told


async def test_validator_a_failed_alert_is_still_no_answer(monkeypatch: pytest.MonkeyPatch) -> None:
    """BR-O12: an alert that cannot be queued never makes the queue call apiperu again."""
    _answering(monkeypatch, mk_sunat.QuotaExhausted("x"))

    async def on_refused(reason: str) -> None:
        raise psycopg.OperationalError("down")

    assert await _validator(on_refused).check(_reading()) is None
