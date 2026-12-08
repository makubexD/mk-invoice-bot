"""R-S3: FakeSunat answers from a fixed table and raises R-S1 errors on demand."""

from __future__ import annotations

import re
from datetime import date
from pathlib import Path

import pytest

from invoicebot.sunat.fake import FAKE_RATE, FakeSunat
from invoicebot.sunat.port import (
    DocKey,
    SunatBlocked,
    SunatInvalid,
    SunatNotFound,
    SunatUnavailable,
)

FIXTURE = Path(__file__).parent.parent / "fixtures" / "sunat_fake.yaml"
RUC = "20000000001"
KEY = DocKey(RUC, "01", "E001", 40, "recibido")
KEY_TEXT = "20000000001-01-E001-40"


@pytest.fixture
def fake() -> FakeSunat:
    """A fresh FakeSunat loaded from the fixture file."""
    return FakeSunat.from_yaml(FIXTURE)


async def test_lookup_known_ruc(fake: FakeSunat) -> None:
    """R-S3: a known RUC returns its taxpayer with its establishments."""
    taxpayer = await fake.lookup_ruc(RUC)
    assert taxpayer.razon_social == "EJEMPLO SAC"
    assert taxpayer.source == "fake"
    assert [e.codigo for e in taxpayer.establishments] == ["0001"]


async def test_lookup_unknown_ruc(fake: FakeSunat) -> None:
    """R-S3: an unknown RUC raises SunatNotFound."""
    with pytest.raises(SunatNotFound, match="20000000009"):
        await fake.lookup_ruc("20000000009")


async def test_lookup_malformed_ruc(fake: FakeSunat) -> None:
    """R-S3: a RUC that is not 11 digits raises SunatInvalid."""
    with pytest.raises(SunatInvalid, match="ruc"):
        await fake.lookup_ruc("123")


async def test_fetch_spends_credits(fake: FakeSunat) -> None:
    """R-S3: a fetch returns the asked file and spends one credit per call."""
    first = await fake.fetch_document(KEY, frozenset({"pdf"}))
    assert [f.filename for f in first.files] == [f"{KEY_TEXT}.pdf"]
    assert first.files[0].content == b"%PDF-1.4 fake"
    assert first.credits_left == 99
    assert (await fake.fetch_document(KEY, frozenset({"pdf"}))).credits_left == 98


async def test_fetch_two_kinds_sorted(fake: FakeSunat) -> None:
    """R-S3: several kinds come back in sorted order."""
    fetched = await fake.fetch_document(KEY, frozenset({"xml", "pdf"}))
    assert [f.kind for f in fetched.files] == ["pdf", "xml"]


async def test_fetch_missing_kind(fake: FakeSunat) -> None:
    """R-S3: a kind the document lacks raises SunatNotFound and spends nothing."""
    with pytest.raises(SunatNotFound, match="cdr"):
        await fake.fetch_document(KEY, frozenset({"cdr"}))
    assert (await fake.fetch_document(KEY, frozenset({"pdf"}))).credits_left == 99


async def test_fetch_unknown_key(fake: FakeSunat) -> None:
    """R-S3: an unknown document raises SunatNotFound."""
    other = DocKey(RUC, "01", "E001", 41, "recibido")
    with pytest.raises(SunatNotFound, match="20000000001-01-E001-41"):
        await fake.fetch_document(other, frozenset({"pdf"}))


async def test_fail_and_clear_lookup(fake: FakeSunat) -> None:
    """R-S3: fail makes lookup raise the given error until clear."""
    fake.fail(RUC, SunatUnavailable(60))
    with pytest.raises(SunatUnavailable) as raised:
        await fake.lookup_ruc(RUC)
    assert raised.value.retry_after == 60
    fake.clear(RUC)
    assert (await fake.lookup_ruc(RUC)).ruc == RUC


async def test_fail_fetch(fake: FakeSunat) -> None:
    """R-S3: fail on a key text makes fetch raise the given error."""
    fake.fail(KEY_TEXT, SunatBlocked("quota"))
    with pytest.raises(SunatBlocked, match="quota"):
        await fake.fetch_document(KEY, frozenset({"pdf"}))


async def test_calls_recorded(fake: FakeSunat) -> None:
    """R-S3: calls lists each lookup and fetch in order."""
    await fake.lookup_ruc(RUC)
    await fake.fetch_document(KEY, frozenset({"pdf"}))
    assert fake.calls == [("lookup", RUC), ("fetch", KEY_TEXT)]


async def test_fetch_unknown_kind_is_invalid(fake: FakeSunat) -> None:
    """R-S3: a kind outside FILE_KINDS raises SunatInvalid and spends nothing."""
    with pytest.raises(SunatInvalid, match="txt"):
        await fake.fetch_document(KEY, frozenset({"pdf", "txt"}))
    assert (await fake.fetch_document(KEY, frozenset({"pdf"}))).credits_left == 99


async def test_fetch_unmetered_keeps_credits_none() -> None:
    """R-S3: a fake built with credits None answers with credits_left None."""
    fake = FakeSunat({}, {KEY_TEXT: {"pdf": b"x"}}, None)
    assert (await fake.fetch_document(KEY, frozenset({"pdf"}))).credits_left is None


@pytest.mark.parametrize(
    ("text", "reason"),
    [
        ("documents:\n  - pdf: x\n", "documents[0]: field 'key'"),
        ("documents:\n  - {key: 20000000001-01-E001-040, pdf: x}\n", "not canonical"),
        ("documents:\n  - {key: 20000000001-01-E001, pdf: x}\n", "is not <ruc>"),
        (
            "taxpayers:\n  - {ruc: '123', razon_social: A, estado: B, condicion: C, direccion_fiscal: D}\n",
            "ruc '123'",
        ),
    ],
)
def test_malformed_yaml_entry(tmp_path: Path, text: str, reason: str) -> None:
    """R-S3: a malformed YAML document or taxpayer raises ValueError naming the file and the problem."""
    path = tmp_path / "bad.yaml"
    path.write_text(text, encoding="utf-8")
    with pytest.raises(ValueError, match=rf"{re.escape(str(path))}.*{re.escape(reason)}"):
        FakeSunat.from_yaml(path)


def test_missing_file(tmp_path: Path) -> None:
    """R-S3: a missing file raises ValueError naming the path."""
    path = tmp_path / "absent.yaml"
    with pytest.raises(ValueError, match=re.escape(str(path))):
        FakeSunat.from_yaml(path)


_EST = "{codigo: '0001', tipo: SE, direccion: X"
_TAXPAYER = "ruc: '20000000001', razon_social: A, estado: B, condicion: C, direccion_fiscal: D"


@pytest.mark.parametrize(
    ("text", "reason"),
    [
        (
            f"taxpayers:\n  - {{{_TAXPAYER}, establishment: []}}\n",
            r"taxpayers\[0\]: unknown field 'establishment'",
        ),
        (
            f"taxpayers:\n  - {{{_TAXPAYER}, establishments: [{_EST}, foo: 1}}]}}\n",
            r"taxpayers\[0\]: unknown field 'foo'",
        ),
        (f"taxpayers:\n  - {{{_TAXPAYER}}}\n  - {{{_TAXPAYER}}}\n", r"taxpayers\[1\]: duplicate ruc"),
        (
            "documents:\n  - {key: 20000000001-01-E001-40, pdf: x}\n  - {key: 20000000001-01-E001-40}\n",
            r"documents\[1\]: duplicate key",
        ),
    ],
)
def test_yaml_unknown_field_and_duplicates(tmp_path: Path, text: str, reason: str) -> None:
    """R-S3: an unknown field or a duplicate ruc or key raises ValueError with the entry path."""
    path = tmp_path / "bad.yaml"
    path.write_text(text, encoding="utf-8")
    with pytest.raises(ValueError, match=reason):
        FakeSunat.from_yaml(path)


async def test_fetch_quota_exhausted_blocks() -> None:
    """R-S3: with no credits left a fetch raises SunatBlocked quota and credits stay at 0."""
    fake = FakeSunat({}, {KEY_TEXT: {"pdf": b"x"}}, 1)
    assert (await fake.fetch_document(KEY, frozenset({"pdf"}))).credits_left == 0
    for _ in range(2):
        with pytest.raises(SunatBlocked) as raised:
            await fake.fetch_document(KEY, frozenset({"pdf"}))
        assert raised.value.kind == "quota"


async def test_fail_reraise_does_not_grow_traceback(fake: FakeSunat) -> None:
    """R-S3: raising the same failed error twice keeps the traceback the same length."""
    fake.fail(RUC, SunatUnavailable(60))
    depths: list[int] = []
    for _ in range(2):
        with pytest.raises(SunatUnavailable) as raised:
            await fake.lookup_ruc(RUC)
        assert raised.value.retry_after == 60
        depth, tb = 0, raised.value.__traceback__
        while tb is not None:
            depth, tb = depth + 1, tb.tb_next
        depths.append(depth)
    assert depths[1] <= depths[0]


async def test_the_fake_answers_one_rate_and_can_be_told_to_fail(fake: FakeSunat) -> None:
    """R-Q15: a fixed rate, or the unavailable error a test asks for."""
    day = date(2027, 1, 4)
    assert await fake.exchange_rate(day) == FAKE_RATE
    fake.fail("2027-01-04", SunatUnavailable(None))
    with pytest.raises(SunatUnavailable):
        await fake.exchange_rate(day)
