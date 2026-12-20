"""R-Q9: the company mailbox is built only when ``erp.yaml`` names its account."""

from pathlib import Path
from types import SimpleNamespace
from typing import cast

import httpx

from invoicebot.config.models import Config
from invoicebot.erp_google.company_mail import GmailCompanyMail
from invoicebot.erp_seams import SeamInputs, company_mail_account, with_company_mail
from invoicebot.kernel.wiring import ModuleDeps
from invoicebot.sunat.port import SunatPort


def _inputs(config_dir: Path, erp: str, *, google: bool = True) -> SeamInputs:
    (config_dir / "erp.yaml").write_text(erp, encoding="utf-8")
    settings = (
        SimpleNamespace(timeout_s=5.0, max_message_bytes=1000, accounts={"company": "Ventas@Empresa.example"})
        if google
        else None
    )
    limits = SimpleNamespace(media=SimpleNamespace(max_bytes=SimpleNamespace(pdf=1000)))
    cfg = cast(Config, SimpleNamespace(google=settings, limits=limits))
    return SeamInputs(cfg, config_dir, httpx.AsyncClient(), lambda _: None, ())  # type: ignore[arg-type, return-value]  # no call is made


def _deps() -> ModuleDeps:
    return ModuleDeps(cast(SunatPort, None), "20000000001")


def test_a_mail_section_gives_the_mailbox_and_its_account(tmp_path: Path) -> None:
    """R-Q9: the account is the one whose tokens the app holds."""
    inputs = _inputs(tmp_path, "mail:\n  account: company\n")

    deps = with_company_mail(_deps(), inputs)

    assert isinstance(deps.company_mail, GmailCompanyMail)
    assert deps.company_address == "ventas@empresa.example"  # R-E32: left out of a reply to all
    assert company_mail_account(inputs.erp_or_none()) == "company"


def test_no_mail_section_or_no_google_gives_none(tmp_path: Path) -> None:
    """R-Q9: no mail section means no watcher and no mail port."""
    assert with_company_mail(_deps(), _inputs(tmp_path, "enabled: []\n")).company_mail is None
    without_google = _inputs(tmp_path, "mail:\n  account: company\n", google=False)
    assert with_company_mail(_deps(), without_google).company_mail is None
