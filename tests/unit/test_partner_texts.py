"""R-PD10, R-PD11: the partner thread and mail texts, their labels and their owner-only readers."""

from __future__ import annotations

import pytest

from invoicebot.channels.base import BUTTONS_LABEL_MAX_CHARS, SenderRole
from invoicebot.kernel.access import areas_for
from invoicebot.kernel.readers import PARTNER_OWNER_TEXTS, PARTNER_SHARED_TEXTS, Reader
from invoicebot.kernel.text_check import LABEL, check_edit, fields
from invoicebot.modules.partner import texts_es

MESSAGE_IDS = [
    "PD-050",
    "PD-051",
    "PD-059",
    "PD-060",
    "PD-061",
    "PD-062",
    "PD-063",
    "PD-064",
    "PD-065",
    "PD-066",
    "PD-067",
    "PD-068",
    "PD-069",
]
LABEL_IDS = ["PD-053", "PD-054", "PD-055", "PD-056", "PD-057", "PD-058"]
NEW_IDS = MESSAGE_IDS + LABEL_IDS


def _filled(text_id: str) -> str:
    values = {
        name: texts_es.PARTNER.samples.get(f"{text_id}.{name}", texts_es.PARTNER.samples.get(name, ("", "")))[
            1
        ]
        for name in fields(texts_es.PARTNER.entries[text_id])
    }
    return texts_es.PARTNER.text(text_id, **values)


def _reader(role: SenderRole, areas: frozenset[str]) -> Reader:
    return Reader(role, areas, True, {"PD-": "colaborador"}, {}, {})


@pytest.mark.parametrize("text_id", MESSAGE_IDS)
def test_each_message_formats_with_its_placeholders(text_id: str) -> None:
    """R-PD10, R-PD11: each new message fills its placeholders with the catalog samples."""
    names = fields(texts_es.PARTNER.entries[text_id])
    for name in names:
        meaning, example = texts_es.PARTNER.samples.get(
            f"{text_id}.{name}", texts_es.PARTNER.samples.get(name, ("", ""))
        )
        assert meaning, name
        assert example, name
    filled = _filled(text_id)
    assert "{" not in filled
    assert "}" not in filled


@pytest.mark.parametrize("label_id", LABEL_IDS)
def test_each_label_is_a_label_that_fits(label_id: str) -> None:
    """R-PD10, R-PD11: each new button label is a LABEL within the button limit."""
    assert texts_es.PARTNER.kinds[label_id] is LABEL
    text = texts_es.PARTNER.entries[label_id]
    assert check_edit(text, text, LABEL) is None
    assert len(_filled(label_id)) <= BUTTONS_LABEL_MAX_CHARS


@pytest.mark.parametrize("text_id", NEW_IDS)
def test_each_new_id_is_owner_only(text_id: str) -> None:
    """R-PD10, R-PD11: each new text is in the owner set and not in the shared set."""
    assert text_id in PARTNER_OWNER_TEXTS
    assert text_id not in PARTNER_SHARED_TEXTS


@pytest.mark.parametrize("text_id", NEW_IDS)
def test_collaborator_does_not_read_the_new_texts(text_id: str) -> None:
    """R-PD10, R-PD11: a reader holding only colaborador never receives the new texts."""
    reader = _reader("sender", frozenset({"colaborador"}))
    assert reader.may_read(text_id, []) is False


@pytest.mark.parametrize("text_id", NEW_IDS)
def test_owner_reads_the_new_texts(text_id: str) -> None:
    """R-PD10, R-PD11: the owner reads the new texts without holding colaborador."""
    reader = _reader("owner", areas_for("owner", frozenset()))
    assert reader.may_read(text_id, []) is True


def test_collaborator_still_reads_the_desk_texts() -> None:
    """R-PD10: the owner-only set of the new texts leaves the collaborator's desk texts readable."""
    reader = _reader("sender", frozenset({"colaborador"}))
    assert reader.may_read("PD-010", []) is True
