"""E-D037: the unlock client maps the helper's answer and keeps passwords out of argv and ``repr``."""

from __future__ import annotations

import asyncio
import base64
import json
import logging
import sys
from collections.abc import Mapping, Sequence
from typing import Any

import pytest

from invoicebot.kernel.pdf_unlock import PdfLocked, PdfUnreadable
from invoicebot.pdfunlock import MAX_TEXT_CHARS
from invoicebot.pdfunlock import unlock as unlock_module
from invoicebot.pdfunlock.unlock import HelperUnlocker, build_unlocker
from invoicebot.secrets import SecretStore

NAMES = ("bank_a",)
PASSWORD = "s3cret-pass"  # noqa: S105 - synthetic test password
PDF = b"%PDF-original"


class FakeHelper:
    """Replaces ``run_helper``: records argv and stdin, answers with a fixed line."""

    def __init__(self, answer: dict[str, Any]) -> None:
        self.answer = answer
        self.argv: Sequence[str] = ()
        self.stdin = b""
        self.max_output_bytes = 0

    async def __call__(
        self,
        argv: Sequence[str],
        stdin: bytes,
        env: Mapping[str, str],
        timeout_s: float,
        max_output_bytes: int,
    ) -> bytes:
        self.argv, self.stdin, self.max_output_bytes = argv, stdin, max_output_bytes
        return json.dumps(self.answer).encode("ascii")


def _use(monkeypatch: pytest.MonkeyPatch, answer: dict[str, Any]) -> FakeHelper:
    fake = FakeHelper(answer)
    monkeypatch.setattr(unlock_module, "run_helper", fake)
    return fake


async def test_plain_answer_returns_the_input_bytes(monkeypatch: pytest.MonkeyPatch) -> None:
    """E-D037: ``plain`` keeps the original bytes and was_locked is False."""
    _use(monkeypatch, {"state": "plain", "text": "hola"})
    result = await HelperUnlocker(read_password=_known).unlock(PDF, NAMES)
    assert (result.text, result.data, result.was_locked) == ("hola", PDF, False)


async def test_plain_answer_with_a_copy_returns_the_decoded_copy(monkeypatch: pytest.MonkeyPatch) -> None:
    """R-G33: ``plain`` with ``pdf`` returns the copy, not the encrypted input; no password was needed."""
    copy = b"%PDF-copy"
    _use(monkeypatch, {"state": "plain", "text": "hola", "pdf": base64.b64encode(copy).decode("ascii")})
    result = await HelperUnlocker(read_password=_known).unlock(PDF, ())
    assert (result.data, result.was_locked) == (copy, False)


async def test_unlocked_answer_returns_the_decoded_copy(monkeypatch: pytest.MonkeyPatch) -> None:
    """E-D037: ``unlocked`` returns the decoded copy and was_locked is True."""
    copy = b"%PDF-copy"
    _use(monkeypatch, {"state": "unlocked", "text": "hola", "pdf": base64.b64encode(copy).decode("ascii")})
    result = await HelperUnlocker(read_password=_known).unlock(PDF, NAMES)
    assert (result.data, result.was_locked) == (copy, True)


async def test_locked_answer_raises_pdf_locked(monkeypatch: pytest.MonkeyPatch) -> None:
    """E-D037: ``locked`` raises PdfLocked."""
    _use(monkeypatch, {"state": "locked"})
    with pytest.raises(PdfLocked):
        await HelperUnlocker(read_password=_known).unlock(PDF, NAMES)


async def test_unreadable_answer_raises_pdf_unreadable(monkeypatch: pytest.MonkeyPatch) -> None:
    """E-D037: ``unreadable`` raises PdfUnreadable."""
    _use(monkeypatch, {"state": "unreadable"})
    with pytest.raises(PdfUnreadable):
        await HelperUnlocker(read_password=_known).unlock(PDF, ())


@pytest.mark.parametrize("answer", [{"state": "weird"}, {"nostate": 1}, {"state": "unlocked", "text": "x"}])
async def test_unexpected_answer_raises_runtime_error(
    monkeypatch: pytest.MonkeyPatch, answer: dict[str, Any]
) -> None:
    """E-D037: an answer outside the documented states is a RuntimeError, so the job retries."""
    _use(monkeypatch, answer)
    with pytest.raises(RuntimeError):
        await HelperUnlocker(read_password=_known).unlock(PDF, ())


@pytest.mark.parametrize(
    "answer",
    [
        {"state": "plain", "text": ["private text"]},
        {"state": "plain"},
        {"state": "plain", "text": "private text", "pdf": 7},
        {"state": "unlocked", "text": "private text", "pdf": "not base64!"},
    ],
    ids=["text-not-a-string", "no-text", "pdf-not-a-string", "pdf-not-base64"],
)
async def test_answer_of_the_wrong_types_is_a_runtime_error_without_the_answer(
    monkeypatch: pytest.MonkeyPatch, answer: dict[str, Any]
) -> None:
    """R-9.1: the helper reads an untrusted PDF, so its answer is checked; no error carries the text."""
    _use(monkeypatch, answer)
    with pytest.raises(RuntimeError) as raised:
        await HelperUnlocker(read_password=_known).unlock(PDF, ())
    assert raised.value.__cause__ is None
    assert raised.value.__context__ is None or raised.value.__suppress_context__
    assert "private text" not in str(raised.value)


def _known(_name: str) -> str:
    return PASSWORD


def _build(store: SecretStore, section: Mapping[str, Any]) -> HelperUnlocker:
    return build_unlocker(store, section, helper_prefix=(), slot=asyncio.Semaphore(1))


async def test_output_cap_holds_the_largest_answer(monkeypatch: pytest.MonkeyPatch) -> None:
    """R-9.1: the largest copy plus the longest text, every character escaped, is not cut off."""
    fake = _use(monkeypatch, {"state": "plain", "text": ""})
    await HelperUnlocker(read_password=_known, max_bytes=1000).unlock(PDF, ())
    longest = {
        "state": "unlocked",
        "text": "\U0001f600" * MAX_TEXT_CHARS,  # outside the BMP: 12 bytes once escaped
        "pdf": base64.b64encode(bytes(1000)).decode("ascii"),
    }
    assert len(json.dumps(longest) + "\n") <= fake.max_output_bytes


async def test_helper_prefix_comes_first_in_argv(monkeypatch: pytest.MonkeyPatch) -> None:
    """D147: the sandbox prefix wraps the helper's own argv."""
    fake = _use(monkeypatch, {"state": "plain", "text": ""})
    await HelperUnlocker(read_password=_known, helper_prefix=("sandbox", "--")).unlock(PDF, ())
    assert list(fake.argv[:3]) == ["sandbox", "--", sys.executable]


async def test_concurrent_unlocks_run_the_helper_one_after_the_other(monkeypatch: pytest.MonkeyPatch) -> None:
    """R-9.1: two ``unlock`` calls on one unlocker never run two helpers at once."""
    events: list[str] = []

    async def slow_helper(*_args: object) -> bytes:
        events.append("start")
        await asyncio.sleep(0.01)
        events.append("end")
        return b'{"state": "plain", "text": ""}'

    monkeypatch.setattr(unlock_module, "run_helper", slow_helper)
    unlocker = HelperUnlocker(read_password=_known)
    await asyncio.gather(unlocker.unlock(PDF, NAMES), unlocker.unlock(PDF, NAMES))
    assert events == ["start", "end", "start", "end"]


async def test_slot_held_elsewhere_keeps_the_helper_from_starting(monkeypatch: pytest.MonkeyPatch) -> None:
    """R-9.1: while another heavy job holds the slot, no helper process starts."""
    fake = _use(monkeypatch, {"state": "plain", "text": ""})
    slot = asyncio.Semaphore(1)
    await slot.acquire()
    task = asyncio.create_task(HelperUnlocker(read_password=_known, slot=slot).unlock(PDF, ()))
    await asyncio.sleep(0.01)
    assert not fake.argv
    slot.release()
    await task
    assert fake.argv


async def test_passwords_travel_on_stdin_only(monkeypatch: pytest.MonkeyPatch) -> None:
    """E-D037: the passwords are in stdin and in no argv item; the argv is this interpreter plus the caps."""
    fake = _use(monkeypatch, {"state": "plain", "text": ""})
    await HelperUnlocker(read_password=_known, max_bytes=123, max_pages=4).unlock(PDF, NAMES)
    assert json.loads(fake.stdin)["passwords"] == [PASSWORD]
    assert all(PASSWORD not in item for item in fake.argv)
    assert list(fake.argv) == [sys.executable, "-P", "-m", "invoicebot.pdfunlock", "123", "4"]


async def test_repr_holds_no_password_and_no_bytes(monkeypatch: pytest.MonkeyPatch) -> None:
    """E-D037: ``repr`` of the unlocker and of its result shows neither passwords nor bytes."""
    _use(monkeypatch, {"state": "plain", "text": "private text"})
    unlocker = HelperUnlocker(read_password=_known)
    result = await unlocker.unlock(PDF, NAMES)
    for text in (repr(unlocker), repr(result)):
        assert PASSWORD not in text
        assert "PDF-original" not in text
        assert "private text" not in text


def _section(**second: Any) -> dict[str, Any]:
    return {
        "accounts": [
            {"code": "BA-PEN", "password_secret": "bank_ba_pen"},
            {"code": "BB-USD", "password_secret": "bank_bb_usd", **second},
            {"code": "BC-PEN"},
        ]
    }


async def test_build_unlocker_reads_the_named_secrets_and_logs_a_missing_one(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """E-D037: a stored secret is read; a missing one is skipped and logged by name only."""
    fake = _use(monkeypatch, {"state": "plain", "text": ""})
    unlocker = _build(SecretStore({"bank_ba_pen": PASSWORD}), _section())
    with caplog.at_level(logging.ERROR):
        await unlocker.unlock(PDF, ("bank_ba_pen", "bank_bb_usd"))
    assert json.loads(fake.stdin)["passwords"] == [PASSWORD]
    assert [(r.getMessage(), r.__dict__["secret"]) for r in caplog.records] == [
        ("bank password secret missing", "bank_bb_usd")
    ]
    assert PASSWORD not in caplog.text


async def test_build_unlocker_reads_only_the_names_of_each_call(monkeypatch: pytest.MonkeyPatch) -> None:
    """E-D302: an account off at start is read once a call names it, and no other one is."""
    fake = _use(monkeypatch, {"state": "plain", "text": ""})
    store = SecretStore({"bank_ba_pen": PASSWORD, "bank_bb_usd": "other"})
    unlocker = _build(store, _section(active=False))
    await unlocker.unlock(PDF, ("bank_ba_pen",))
    assert json.loads(fake.stdin)["passwords"] == [PASSWORD]
    await unlocker.unlock(PDF, ("bank_ba_pen", "bank_bb_usd"))
    assert json.loads(fake.stdin)["passwords"] == [PASSWORD, "other"]


async def test_a_pdf_over_the_limit_is_unreadable_without_starting_the_helper(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """E-D037: data larger than ``max_bytes`` fails before any process starts."""
    fake = _use(monkeypatch, {"state": "plain", "text": ""})
    with pytest.raises(PdfUnreadable):
        await HelperUnlocker(read_password=_known, max_bytes=3).unlock(PDF, ())
    assert not fake.argv


def test_build_unlocker_passes_the_prefix_and_the_slot_on() -> None:
    """D147: the unlocker it builds runs sandboxed and in the slot it was given."""
    slot = asyncio.Semaphore(1)
    unlocker = build_unlocker(SecretStore({}), {}, helper_prefix=("sandbox",), slot=slot)
    assert unlocker.helper_prefix == ("sandbox",)
    assert unlocker.slot is slot
