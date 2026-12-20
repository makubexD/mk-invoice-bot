"""Build what the ERP modules reach outside with, for the app and the Menú listing (R-G2, R-K17).

Nothing here signs in or calls out: an account without a token fails later, inside the module, and a
setup that cannot be built leaves the deps as they were, so the module refuses itself and capture runs.
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Collection, Mapping
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

import httpx
import yaml
from psycopg import AsyncConnection

from invoicebot.auth.msal_cache import AuthRequired
from invoicebot.config.models import Config
from invoicebot.erp_google.company_mail import GmailCompanyMail
from invoicebot.erp_google.drive import GoogleFolders
from invoicebot.erp_google.mail import GmailSearch
from invoicebot.erp_google.sheets import GoogleSheetRows
from invoicebot.fetchers.gmail import GmailMailbox
from invoicebot.filetext import HelperReader
from invoicebot.kernel.config import DRIVE_ACCOUNT_USERS, ErpConfig, load_usable_erp_config
from invoicebot.kernel.files import Media, MediaSlot
from invoicebot.kernel.pdf_unlock import PdfUnlocker
from invoicebot.kernel.wiring import ModuleDeps
from invoicebot.modules.bank.settings import BankSettings
from invoicebot.modules.expenses.settings import ExpenseSettings
from invoicebot.modules.exports.issue_setup import ISSUER, SECRET_NAMES
from invoicebot.modules.exports.settings import IssuingConfig
from invoicebot.pdfunlock.unlock import HelperUnlocker
from invoicebot.pipeline.questions import RULE_CAP
from invoicebot.queue.worker import HEAVY
from invoicebot.sinks.base import TokenSource
from invoicebot.states import CANCELLED, DONE
from invoicebot.store.invoices import set_state
from invoicebot.sunat.fake_issuer import FakeIssuer

logger = logging.getLogger(__name__)


class LateSeams:
    """What the modules are built with before it exists: the channels' media and the Google tokens.

    The tokens are built only after the app's fail-closed checks, which come after the modules.
    """

    def __init__(self) -> None:
        self.media = MediaSlot()
        self._tokens: Mapping[str, TokenSource] = {}

    def tokens(self, account: str) -> TokenSource:
        """Return a source that reads ``account``'s tokens once :meth:`fill` has given them."""
        return _LateToken(self, account)

    def fill(self, media: Media, tokens: Mapping[str, TokenSource]) -> None:
        """Set the real media and the token source of each account; called once."""
        self.media.fill(media)
        self._tokens = tokens

    def source(self, account: str) -> TokenSource | None:
        """The real source of ``account``, None before :meth:`fill` or for an unknown one."""
        return self._tokens.get(account)

    async def token(self, account: str) -> str:
        """Return ``account``'s access token.

        Raises:
            AuthRequired: the account has no source or needs a sign-in.
        """
        source = self._tokens.get(account)
        if source is None:
            raise AuthRequired(account)
        return await source.token()


@dataclass(frozen=True)
class _LateToken:
    late: LateSeams
    account: str

    async def token(self) -> str:
        return await self.late.token(self.account)


@dataclass(frozen=True)
class SeamInputs:
    """What the seams are built from; ``tokens`` returns the token source of a Google account."""

    cfg: Config
    config_dir: Path
    http: httpx.AsyncClient
    tokens: Callable[[str], TokenSource]
    helper_prefix: tuple[str, ...]
    #: Read in place of the file's config: for a check of modules the file does not enable.
    override: ErpConfig | None = None

    def erp(self) -> ErpConfig:
        """Return the ERP config the seams are built for.

        Raises:
            ValueError, yaml.YAMLError, OSError: the file cannot be used.
        """
        return self.override or load_usable_erp_config(self.config_dir)

    def erp_or_none(self) -> ErpConfig | None:
        """As :meth:`erp`, None when the file cannot be used; the kernel logs why."""
        try:
            return self.erp()
        except (ValueError, yaml.YAMLError, OSError):
            return None


def expenses_settings(erp: ErpConfig | None) -> ExpenseSettings | None:
    """Return the settings of an enabled ``expenses``, or None when it is off or its config is bad.

    The kernel logs why a bad config turns the modules off, so nothing is logged here.
    """
    if erp is None or "expenses" not in erp.enabled:
        return None
    try:
        return ExpenseSettings.from_erp(erp)
    except ValueError:
        return None


def with_expenses(deps: ModuleDeps, inputs: SeamInputs) -> ModuleDeps:
    """Return ``deps`` with Drive, Sheets, the mailbox and the file reader when ``expenses`` is on."""
    settings = expenses_settings(inputs.erp_or_none())
    if settings is None:
        return deps
    cfg = inputs.cfg
    google = cfg.google
    if google is None:
        logger.error("expenses needs the google config: its module cannot start")
        return deps
    account, mailbox = settings.account, settings.mailbox_account
    gmail = GmailMailbox(
        inputs.http, inputs.tokens(mailbox), mailbox, google.timeout_s, google.max_message_bytes
    )
    return replace(
        deps,
        folders=GoogleFolders(inputs.http, inputs.tokens(account), account=account),
        sheets=GoogleSheetRows(inputs.http, inputs.tokens(account), account=account),
        mail=GmailSearch(gmail, cfg.limits.media.max_bytes.pdf),
        reader=HelperReader(cfg.extraction, cfg.limits.media, inputs.helper_prefix, HEAVY),
    )


async def release_receipt(conn: AsyncConnection[Any], invoice_id: int) -> None:
    """Cancel the finished capture invoice of a rejected claim, freeing its document (E-D495)."""
    await set_state(conn, invoice_id, CANCELLED, rule_id=RULE_CAP, expected=DONE)


#: The modules that keep their files in the operations folder.
_OPERATIONS_MODULES = ("sales", "purchases", "exports")


def drive_account(erp: ErpConfig) -> str | None:
    """Return the ERP's Drive account when ``bank`` or an operations module is on, else None."""
    return erp.drive_account if set(DRIVE_ACCOUNT_USERS) & set(erp.enabled) else None


def with_sales(deps: ModuleDeps, inputs: SeamInputs) -> ModuleDeps:
    """Return ``deps`` with Drive and Sheets when an operations module is on (E-D269)."""
    erp = inputs.erp_or_none()
    if erp is None or inputs.cfg.google is None:
        return deps
    account = drive_account(erp)
    if not set(_OPERATIONS_MODULES) & set(erp.enabled) or account is None:
        return deps
    return replace(
        deps,
        folders=deps.folders or GoogleFolders(inputs.http, inputs.tokens(account), account=account),
        sheets=deps.sheets or GoogleSheetRows(inputs.http, inputs.tokens(account), account=account),
    )


def company_mail_account(erp: ErpConfig | None) -> str | None:
    """Return ``mail.account``, None when there is none (R-Q9)."""
    return None if erp is None or erp.mail is None else erp.mail.account


def with_company_mail(deps: ModuleDeps, inputs: SeamInputs) -> ModuleDeps:
    """Return ``deps`` with the company mailbox when ``erp.yaml`` has a ``mail`` section (R-Q9)."""
    account, google = company_mail_account(inputs.erp_or_none()), inputs.cfg.google
    if account is None or google is None:
        return deps
    mailbox = GmailCompanyMail(
        inputs.http,
        inputs.tokens(account),
        account,
        timeout_s=google.timeout_s,
        max_message_bytes=google.max_message_bytes,
    )
    return replace(
        deps,
        company_mail=mailbox,
        company_address=google.accounts.get(account, "").lower(),
        mail_pdf_bytes=inputs.cfg.limits.media.max_bytes.pdf,
    )


def with_bank(
    deps: ModuleDeps,
    inputs: SeamInputs,
    unlocker: Callable[[Mapping[str, Any]], PdfUnlocker],
    *,
    runs_helper: bool = True,
) -> ModuleDeps:
    """Return ``deps`` with Drive and the PDF unlocker when ``bank`` is on and can be built.

    ``unlocker`` gets the validated ``modules.bank`` section and is not called otherwise, so no
    password is read while ``bank`` is off. A caller whose helper will open PDFs needs
    ``inputs.helper_prefix``, the sandbox: the helper opens a sent PDF with the passwords of the
    accounts on (E-D127, E-D302).
    The Menú listing passes ``runs_helper=False``.
    """
    try:
        erp = inputs.erp()
        if "bank" not in erp.enabled:
            return deps
        if runs_helper and not inputs.helper_prefix:
            logger.error("bank needs the helper sandbox (HELPER_SANDBOX): its module cannot start")
            return deps
        account = drive_account(erp)
        if account is None:
            logger.error("bank needs modules.expenses.account: its module cannot start")
            return deps
        section = BankSettings.from_erp(erp).model_dump()
    except (ValueError, yaml.YAMLError, OSError) as error:
        # The type only: a validation message can echo the values of the file.
        logger.error("bank's config is invalid: its module cannot start (%s)", type(error).__name__)
        return deps
    if inputs.cfg.google is None:
        logger.error("bank needs the google config: its module cannot start")
        return deps
    folders = deps.folders or GoogleFolders(inputs.http, inputs.tokens(account), account=account)
    return replace(deps, folders=folders, pdf_unlocker=unlocker(section))


def with_issuer(deps: ModuleDeps, inputs: SeamInputs, secrets_held: Collection[str]) -> ModuleDeps:
    """Return ``deps`` with the SUNAT issuer when ``modules.exports`` has an ``issuing`` key (R-E40, R-E45).

    The issuer is built even with no kind listed, so attempts already sent are still asked about. A host
    without the key builds none. Only the fake issuer exists (E-D610): it is refused with ``env: production``,
    and ``environment: production`` needs ``env: production``. While a kind is listed, what keeps issuing off
    is named in ``issuing_off``: the missing secrets by name (never a value), ``env: production``, ``issuer``.
    """
    deps = replace(deps, secrets_held=frozenset(secrets_held))  # /admin shows these whatever the key says
    erp = inputs.erp_or_none()
    if erp is None or "exports" not in erp.enabled or "issuing" not in erp.modules.get("exports", {}):
        return deps
    try:
        issuing = IssuingConfig.model_validate(erp.modules["exports"]["issuing"] or {})
    except ValueError:
        return deps  # the module refuses the bad value itself
    host_production = inputs.cfg.env == "production"
    off = (
        *(name for name in SECRET_NAMES if name not in secrets_held),
        *(("env: production",) if issuing.environment == "production" and not host_production else ()),
        *((ISSUER,) if host_production else ()),
    )
    if off:
        return replace(deps, issuing_off=off) if issuing.kinds else deps
    return replace(deps, issuer=FakeIssuer(issuing.environment))


class _NoSignIn:
    """A token source for seams that are built and never called."""

    def __init__(self, account: str) -> None:
        self._account = account

    async def token(self) -> str:
        """Refuse: nothing here may reach Google."""
        raise AuthRequired(self._account)


def dry_deps(
    bare: ModuleDeps,
    cfg: Config,
    config_dir: Path,
    http: httpx.AsyncClient,
    erp: ErpConfig | None = None,
) -> ModuleDeps:
    """Return the seams startup would build, to see which modules can start; none is ever used.

    No password is loaded and no token read: for the Menú listing and the config check.
    """
    seams = SeamInputs(cfg, config_dir, http, _NoSignIn, (), erp)
    unlocker = HelperUnlocker(read_password=lambda _name: None, slot=HEAVY)
    bare = replace(bare, receipt_release=release_receipt)
    deps = with_bank(with_expenses(bare, seams), seams, lambda _section: unlocker, runs_helper=False)
    return with_company_mail(with_sales(deps, seams), seams)
