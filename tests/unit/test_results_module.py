"""R-W3, specs/erp/results: results are computed when asked; the module sends and stores nothing by itself."""

from __future__ import annotations

from invoicebot.kernel.config import ErpConfig
from invoicebot.modules.results import module


def test_the_module_has_no_job_summary_or_mail_of_its_own() -> None:
    """R-W3: nothing is sent on its own, so no daily task, periodic task, summary or mail handler."""
    built = module.build(ErpConfig(enabled=("sales", "results")), None, None)  # type: ignore[arg-type]  # build ignores roles
    assert built.daily == ()
    assert built.periodic == ()
    assert built.before_summary is None
    assert built.summary is None
    assert built.mail is None
