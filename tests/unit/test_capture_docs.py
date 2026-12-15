"""Q48, E-D723: the code of a download choice and the flows it is offered for."""

from pathlib import Path

import pytest

from invoicebot.config.loader import load_config
from invoicebot.config.models import DOCS_CHOICES, docs_choice_of
from invoicebot.kernel.capture_docs import capture_flows, dropped_by, is_docs_key
from invoicebot.rules.messages_es import MESSAGES, docs_desc

_CFG = load_config(Path(__file__).parents[2] / "config" / "example.yaml")


@pytest.mark.parametrize(
    ("required", "code"),
    [
        (["pdf"], "pdf"),
        (["xml"], "xml"),
        (["xml", "pdf"], "both"),
        (["pdf", "xml"], "both"),
        ([], None),
        (["cdr"], None),
    ],
)
def test_a_list_reads_as_its_choice_or_none(required: list[str], code: str | None) -> None:
    """Q48: the file's list shows as a choice, whatever its order; any other list matches none."""
    assert docs_choice_of(required) == code


def test_every_code_reads_back_as_itself() -> None:
    """Q48: a stored code and the list it reads as agree."""
    assert all(docs_choice_of(kinds) == code for code, kinds in DOCS_CHOICES.items())


def test_only_flows_that_fetch_are_offered() -> None:
    """Q48: Boletas a mi DNI fetches nothing, so it has no row."""
    assert [flow.name for flow in capture_flows(_CFG)] == ["personal_google", "work_microsoft"]


def test_a_choice_that_drops_a_kind_a_sink_expects_is_reported() -> None:
    """Q48: Trabajo's OneDrive folder expects both files, so "Solo el PDF" drops the XML."""
    work = next(flow for flow in capture_flows(_CFG) if flow.name == "work_microsoft")

    assert dropped_by(work, "pdf") == {"xml"}
    assert dropped_by(work, "both") == frozenset()


def test_only_the_docs_rows_are_docs_keys() -> None:
    """Q48: the generic settings list leaves the capture rows alone."""
    assert is_docs_key("capture/docs/work_microsoft")
    assert not is_docs_key("sunat/lookups")


@pytest.mark.parametrize(
    ("kinds", "named"), [(["pdf"], "el PDF"), (["pdf", "xml"], "el PDF y el XML"), (["xml"], "el XML")]
)
def test_br_f07_names_the_same_kinds_in_both_lines(kinds: list[str], named: str) -> None:
    """BR-F07, Q48: the first and the last line take the flow's kinds from one text."""
    text = MESSAGES["BR-F07"].format(
        manual_docs_desc=docs_desc(kinds), serie="F001", numero="1", fetcher_lines="x", gap_line=""
    )

    assert text.startswith(f"❗ No pude obtener {named} de F001-1.")
    assert f"Puedes enviarme {named} aquí" in text
