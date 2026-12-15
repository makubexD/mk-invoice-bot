"""R-C28: the seed file is validated strictly, all its problems are listed, and none holds a value."""

from __future__ import annotations

import json
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest

from invoicebot.catalog_load import seed as seed_module
from invoicebot.catalog_load.seed import DOUBT_MESSAGES_MAX, SeedError, doubts_messages, read_seed
from invoicebot.channels.base import TEXT_MAX_CHARS

SUPPLIER: dict[str, Any] = {"key": "s1", "name": "Proveedor Demo", "ruc": "20000000001", "kind": "goods"}
PRODUCT: dict[str, Any] = {
    "supplier_key": "s1",
    "description": "Aceite Demo 1 L",
    "unit": "unidad",
    "cost": 10.5,
    "currency": "PEN",
    "seen_on": "2026-01-15",
    "source_ref": "gastos!B2",
}


def _write(tmp_path: Path, content: dict[str, Any] | str) -> Path:
    path = tmp_path / "seed.json"
    body = content if isinstance(content, str) else json.dumps({"version": 1} | content)
    path.write_text(body, encoding="utf-8")
    return path


def test_valid_seed_is_read(tmp_path: Path) -> None:
    """R-C28: a valid v1 file is read, a JSON number cost becomes a Decimal."""
    seed = read_seed(_write(tmp_path, {"suppliers": [SUPPLIER], "products": [PRODUCT], "doubts": []}))

    assert seed.suppliers[0].kind == "goods"
    assert seed.products[0].cost == Decimal("10.5")


def test_unknown_key_is_refused_and_every_problem_is_listed(tmp_path: Path) -> None:
    """R-C28: unknown keys and bad values are all reported at once, by place and never by value."""
    bad = {
        "suppliers": [{**SUPPLIER, "color": "rojo", "kind": "magic", "ruc": "SECRET-123"}],
        "products": [{**PRODUCT, "currency": "EUR"}],
    }

    with pytest.raises(SeedError) as raised:
        read_seed(_write(tmp_path, bad))

    errors = raised.value.errors
    assert len(errors) == 4
    assert any(e.startswith("suppliers.0.color") for e in errors)
    assert not any("SECRET" in e or "rojo" in e for e in errors)


@pytest.mark.parametrize(
    ("seed", "problem"),
    [
        ({"suppliers": [SUPPLIER, SUPPLIER]}, "key: duplicate"),
        ({"suppliers": [SUPPLIER, {**SUPPLIER, "key": "s2"}]}, "ruc: duplicate"),
        ({"suppliers": [SUPPLIER], "products": [{**PRODUCT, "supplier_key": "zz"}]}, "unknown"),
        ({"suppliers": [{**SUPPLIER, "emails": ["nope"]}]}, "value_error"),
        ({"suppliers": [SUPPLIER], "products": [{**PRODUCT, "cost": -1}]}, "greater_than"),
        ({"version": 2}, "literal_error"),
        ({"suppliers": [SUPPLIER], "products": [], "version": None}, "literal_error"),
    ],
)
def test_bad_seed_is_refused(tmp_path: Path, seed: dict[str, Any], problem: str) -> None:
    """R-C28: a cross-reference or value problem is named."""
    with pytest.raises(SeedError) as raised:
        read_seed(_write(tmp_path, seed))

    assert any(problem in error for error in raised.value.errors)


@pytest.mark.parametrize(
    ("seed", "place"),
    [
        ({"suppliers": [{**SUPPLIER, "trade_names": ["Demo"]}]}, "suppliers.0.trade_names: extra_forbidden"),
        ({"suppliers": [{**SUPPLIER, "notes": "algo"}]}, "suppliers.0.notes: extra_forbidden"),
        (
            {"suppliers": [SUPPLIER], "products": [{**PRODUCT, "pack": "x24"}]},
            "products.0.pack: extra_forbidden",
        ),
    ],
    ids=["trade_names", "notes", "pack"],
)
def test_a_field_the_catalog_does_not_store_is_refused_by_name(
    tmp_path: Path, seed: dict[str, Any], place: str
) -> None:
    """R-C28, E-D691: a field that would not be kept is refused, never taken silently."""
    with pytest.raises(SeedError) as raised:
        read_seed(_write(tmp_path, seed))

    assert raised.value.errors == [place]


def test_an_integer_over_the_digit_limit_is_a_seed_error_not_a_traceback(tmp_path: Path) -> None:
    """R-C28: a number of 5,000 digits is refused as "not JSON", like any other bad file."""
    with pytest.raises(SeedError) as raised:
        read_seed(_write(tmp_path, '{"x": ' + "1" * 5000 + "}"))

    assert raised.value.errors == ["file: not JSON (ValueError)"]


def test_text_that_is_not_json_is_refused(tmp_path: Path) -> None:
    """R-C28: a file that is not JSON gives one error that holds none of its text."""
    with pytest.raises(SeedError) as raised:
        read_seed(_write(tmp_path, "{secret"))

    assert raised.value.errors == ["file: not JSON (JSONDecodeError)"]


def test_file_over_the_cap_is_refused_unread(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """R-C28: a file bigger than the cap is refused before it is parsed."""
    monkeypatch.setattr(seed_module, "SEED_MAX_BYTES", 5)

    with pytest.raises(SeedError, match="refused"):
        read_seed(_write(tmp_path, {"suppliers": []}))


def test_doubts_become_one_numbered_message(tmp_path: Path) -> None:
    """R-C28: the doubts go to the owner as one list; a seed without any gives none."""
    seed = read_seed(
        _write(
            tmp_path,
            {
                "doubts": [
                    {"text": "¿Es el mismo aceite?", "options": ["sí", "no"]},
                    {"text": "Otra:\nen dos líneas"},
                ]
            },
        )
    )

    assert doubts_messages(seed) == (
        "Dudas de la carga:\n1. ¿Es el mismo aceite? (sí; no)\n2. Otra:\nen dos líneas",
    )
    assert doubts_messages(read_seed(_write(tmp_path, {}))) == ()


def _doubts(tmp_path: Path, doubts: list[dict[str, Any]]) -> tuple[str, ...]:
    return doubts_messages(read_seed(_write(tmp_path, {"doubts": doubts})))


def _units(text: str) -> int:
    return len(text.encode("utf-16-le")) // 2


@pytest.mark.parametrize("filler", ["x", "😀"])
def test_many_and_long_doubts_are_split_without_losing_any(tmp_path: Path, filler: str) -> None:
    """R-C28: doubts past one message, even one longer than a message, are sent whole in several."""
    long = {"text": "Larga", "options": [filler * 400] * 14}
    messages = _doubts(tmp_path, [long, *({"text": f"Duda {n}"} for n in range(2, 41))])

    assert 1 < len(messages) <= DOUBT_MESSAGES_MAX
    assert all(_units(message) <= TEXT_MAX_CHARS for message in messages)
    whole = "".join(messages)
    assert whole.count(filler) == 400 * 14
    assert all(f"{n}. Duda {n}" in whole for n in range(2, 41))


def test_doubts_that_do_not_fit_are_counted_in_the_last_message(tmp_path: Path) -> None:
    """R-C28: past the most messages sent, the last one says how many stayed in the file."""
    messages = _doubts(tmp_path, [{"text": f"Duda {n} " + "x" * 450} for n in range(1, 101)])

    sent = sum(message.count("Duda ") for message in messages)
    assert len(messages) == DOUBT_MESSAGES_MAX
    assert messages[-1].endswith(f"\ny {100 - sent} más en el archivo")
    assert all(_units(message) <= TEXT_MAX_CHARS for message in messages)


def test_duplicates_and_unknown_references_are_listed_with_the_schema_errors(tmp_path: Path) -> None:
    """R-C28: one run reports the schema problems together with the duplicate keys and references."""
    seed = {
        "version": 1,
        "suppliers": [SUPPLIER, {**SUPPLIER, "kind": "other"}],
        "products": [{**PRODUCT, "supplier_key": "missing", "currency": "EUR"}],
    }

    with pytest.raises(SeedError) as raised:
        read_seed(_write(tmp_path, seed))

    assert "suppliers.1.kind: literal_error" in raised.value.errors
    assert "products.0.currency: literal_error" in raised.value.errors
    assert "suppliers.0.key: duplicate" in raised.value.errors
    assert "suppliers.1.key: duplicate" in raised.value.errors
    assert "products.0.supplier_key: unknown" in raised.value.errors


@pytest.mark.parametrize("suppliers", ["no list", [1, None, {"key": 7, "ruc": ["x"]}]])
def test_a_file_of_the_wrong_shape_is_refused_without_crashing(tmp_path: Path, suppliers: object) -> None:
    """R-C28: the cross checks read the raw file, so any shape ends in the list of problems."""
    seed = {"version": 1, "suppliers": suppliers, "products": [PRODUCT, "x"]}

    with pytest.raises(SeedError):
        read_seed(_write(tmp_path, seed))


def test_unknown_key_with_control_characters_is_cleaned_in_the_error(tmp_path: Path) -> None:
    """R-C28, R-12.8: an unknown key's escape sequence never reaches the terminal."""
    seed = {"suppliers": [{**SUPPLIER, "\x1b]52;c;x\x07": 1}]}

    with pytest.raises(SeedError) as raised:
        read_seed(_write(tmp_path, seed))

    assert not any("\x1b" in error or "\x07" in error for error in raised.value.errors)
    assert any(error.endswith(": extra_forbidden") for error in raised.value.errors)


@pytest.mark.parametrize("address", ["Ventas <a@b.com>", "a@b.com, x@evil.com", "sin-arroba"])
def test_seed_email_that_is_not_one_plain_address_is_refused(tmp_path: Path, address: str) -> None:
    """R-C28: a supplier's address is held to the same check as the chat's."""
    with pytest.raises(SeedError):
        read_seed(_write(tmp_path, {"suppliers": [{**SUPPLIER, "emails": [address]}]}))
