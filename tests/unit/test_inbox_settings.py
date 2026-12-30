"""R-I14, R-I21: the inbox's mail-invoice switch and limits, their defaults and their checks."""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from invoicebot.kernel.config import ErpConfig
from invoicebot.modules.inbox.settings import MIB, InboxSettings


def _erp(**section: object) -> ErpConfig:
    return ErpConfig(modules={"inbox": section})


def test_a_missing_section_gives_the_defaults_with_the_switch_off() -> None:
    """R-I14: off unless the section turns it on."""
    settings = InboxSettings.from_erp(ErpConfig())
    assert settings.mail_invoices is False
    assert (settings.max_pdfs_per_mail, settings.max_reads_per_day) == (3, 40)
    assert (settings.max_registered_per_day, settings.max_pdf_bytes) == (10, 5 * MIB)


def test_the_switch_alone_keeps_the_other_defaults() -> None:
    """R-I21: setting the switch changes nothing else."""
    settings = InboxSettings.from_erp(_erp(mail_invoices=True))
    assert settings.mail_invoices is True
    assert settings.max_pdfs_per_mail == 3


@pytest.mark.parametrize(
    "values",
    [{"unknown": 1}, {"max_pdfs_per_mail": 0}, {"max_pdf_bytes": 100}, {"max_registered_per_day": 101}],
)
def test_a_bad_section_is_refused(values: dict[str, object]) -> None:
    """R-I21: an unknown key or a limit out of range fails at the boundary."""
    with pytest.raises(ValidationError):
        InboxSettings.from_erp(_erp(**values))
