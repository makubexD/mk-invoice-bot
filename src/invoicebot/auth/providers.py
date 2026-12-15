"""The accounts each provider signs in and the scopes they need (R-6.5, R-7.9, D85, D129).

Microsoft: the app and the ``auth-microsoft`` command build an account's provider the same
way: the client id comes from config, the encrypted MSAL cache lives under
``data_dir/tokens``, and the age identity decrypts it.

Google: ``google_accounts`` lists the accounts a Google sink or a ``gmail`` inbox names,
and ``google_scopes_for`` derives each one's scopes from config alone (D129), so signing
in asks for no scope the account's flows do not use.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from pathlib import Path

import httpx

from invoicebot.auth.msal_cache import MsalHttp, PinnedAccount, TokenProvider
from invoicebot.config.models import (
    PERSONAL_MICROSOFT_ACCOUNT,
    Config,
    GoogleSheetsSink,
    files_accounts,
    gmail_inbox_accounts_in,
    google_accounts_in,
    google_sink_accounts_in,
    mail_read_accounts,
    mail_send_accounts,
    smtp_send_accounts,
)
from invoicebot.secrets import load_identity
from invoicebot.settings import Settings
from invoicebot.sinks.onedrive import GraphDrive

#: The scopes every account signs in with: token refresh only (R-7.9).
BASE_SCOPES = ("offline_access",)
#: Reading and writing the invoice files in the account's OneDrive (R-7.9).
FILES_SCOPE = "Files.ReadWrite"
#: Reading the invoice mailbox a flow's ``email_inbox`` fetcher searches (R-6.5, D98).
MAIL_READ_SCOPE = "Mail.Read"
#: The scope the invoice email needs; only a Graph mailer from the account adds it (R-7.9).
MAIL_SEND_SCOPE = "Mail.Send"
#: The scope the ``smtp`` mail mode signs in with to send through SMTP (D205).
SMTP_SEND_SCOPE = "https://outlook.office.com/SMTP.Send"
#: An ``smtp`` account reads its bounce reports and makes a draft from the Sent copy (D207).
MAIL_READWRITE_SCOPE = "Mail.ReadWrite"
#: Where each account's encrypted MSAL cache lives under ``data_dir`` (D85).
TOKENS_DIRECTORY = "tokens"
#: The scope that returns an id_token naming the signed-in mailbox (R-6.5, D138).
OPENID_SCOPE = "openid"
#: The scope that adds the mailbox and its verified flag to the id_token (R-6.5, D138).
EMAIL_SCOPE = "email"
#: The scopes that only name the signed-in user. Google grants ``email`` back as
#: ``userinfo.email``, so the granted-scope check skips these; the id_token proves them
#: (R-6.5, D138).
IDENTITY_SCOPES = (OPENID_SCOPE, EMAIL_SCOPE)
#: The Drive scope a Google sink's account signs in with (R-6.5, D129).
DRIVE_FILE_SCOPE = "https://www.googleapis.com/auth/drive.file"
#: The whole Drive, for the ERP: it works in folders the owner made, which ``drive.file`` cannot see (E-D049).
DRIVE_SCOPE = "https://www.googleapis.com/auth/drive"
#: The Sheets scope an account needs only for the owner's existing sheet (R-6.5, D145).
SHEETS_SCOPE = "https://www.googleapis.com/auth/spreadsheets"
#: The Gmail scope a ``gmail`` inbox's account signs in with (R-6.5, D129).
GMAIL_READ_SCOPE = "https://www.googleapis.com/auth/gmail.readonly"
#: Saving and sending drafts in the company mailbox (R-Q9, P4).
GMAIL_COMPOSE_SCOPE = "https://www.googleapis.com/auth/gmail.compose"
#: Read-only Drive access, for the catalog's first load only (R-C23).
DRIVE_READ_SCOPE = "https://www.googleapis.com/auth/drive.readonly"


def build_token_provider(
    settings: Settings,
    cfg: Config,
    account: str,
    scopes: Sequence[str],
) -> TokenProvider:
    """Build the real provider: client id from config, cache under ``data_dir/tokens`` (D85).

    Raises:
        ValueError: ``AGE_IDENTITY_PATH`` is unset, so no cache can be decrypted, or
            ``account`` has no mailbox in ``microsoft.accounts`` (D164).
    """
    if settings.age_identity_path is None:
        raise ValueError("AGE_IDENTITY_PATH must be set to sign in (R-7.9)")
    mailbox = cfg.microsoft.accounts.get(account)
    if mailbox is None:
        raise ValueError(f"microsoft.accounts has no mailbox for account '{account}' (D164)")
    return TokenProvider(
        client_id=cfg.microsoft.client_id,
        account=PinnedAccount(account, mailbox),
        scopes=scopes,
        cache_path=settings.data_dir / TOKENS_DIRECTORY / f"{account}.msal.age",
        identity=load_identity(settings.age_identity_path),
        http=MsalHttp(timeout_s=cfg.microsoft.timeout_s),
    )


def google_token_path(data_dir: Path, account: str) -> Path:
    """Return the encrypted refresh token file of one Google account (D128)."""
    return data_dir / TOKENS_DIRECTORY / f"{account}.google.age"


def scopes_for(cfg: Config, account: str) -> tuple[str, ...]:
    """Return the scopes ``account`` needs for the configured flows (R-6.5, R-7.9, D98, D207)."""
    scopes = list(BASE_SCOPES)
    if account in files_accounts(cfg):
        scopes.append(FILES_SCOPE)
    if account in mail_send_accounts(cfg):
        scopes.append(MAIL_SEND_SCOPE)
    if account in mail_read_accounts(cfg):
        scopes.append(MAIL_READ_SCOPE)
    if account in smtp_send_accounts(cfg):
        scopes.append(MAIL_READWRITE_SCOPE)
    return tuple(scopes)


def smtp_scopes_for(cfg: Config, account: str) -> tuple[str, ...]:
    """Return the SMTP scope ``account`` needs: only an ``smtp`` mailer sends from it (D205)."""
    return (SMTP_SEND_SCOPE,) if account in smtp_send_accounts(cfg) else ()


def microsoft_accounts(cfg: Config) -> frozenset[str]:
    """Return every account a flow uses, each with a scope beyond ``offline_access`` (R-6.5, R-7.9, D98)."""
    candidates = (
        files_accounts(cfg) | mail_send_accounts(cfg) | smtp_send_accounts(cfg) | mail_read_accounts(cfg)
    )
    return frozenset(
        account
        for account in candidates
        if len(scopes_for(cfg, account)) > len(BASE_SCOPES) or smtp_scopes_for(cfg, account)
    )


def delivery_accounts(cfg: Config) -> frozenset[str]:
    """Return the used accounts whose sign-in delivers files or mail (R-6.5, R-7.9, D98)."""
    delivery = {FILES_SCOPE, MAIL_SEND_SCOPE}
    return frozenset(
        account
        for account in microsoft_accounts(cfg)
        if delivery.intersection(scopes_for(cfg, account)) or smtp_scopes_for(cfg, account)
    )


def _google_sink_accounts(cfg: Config) -> set[str]:
    """Return the accounts a Google sink names across every flow (R-6.5, D129)."""
    return {account for flow in cfg.flows.values() for account in google_sink_accounts_in(flow)}


def _existing_sheet_accounts(cfg: Config) -> set[str]:
    """Return the accounts whose sheets sink is the owner's existing sheet (R-6.5, D145)."""
    return {
        sink.account
        for flow in cfg.flows.values()
        for sink in flow.sinks
        if isinstance(sink, GoogleSheetsSink) and sink.existing
    }


def _gmail_inbox_accounts(cfg: Config) -> set[str]:
    """Return the accounts a ``gmail`` inbox fetcher searches (R-6.5, D129)."""
    return {account for flow in cfg.flows.values() for account in gmail_inbox_accounts_in(flow)}


def google_accounts(cfg: Config, erp_scopes: Mapping[str, Sequence[str]] | None = None) -> set[str]:
    """Return every account a Google sink, a ``gmail`` inbox or the ERP names (R-6.5, D129, D138)."""
    named = {account for flow in cfg.flows.values() for account in google_accounts_in(flow)}
    return named | set(erp_scopes or ())


def google_scopes_for(
    cfg: Config,
    account: str,
    erp_scopes: Mapping[str, Sequence[str]] | None = None,
    *,
    catalog_load: bool = False,
) -> list[str]:
    """Return the Google scopes ``account`` needs for the flows and the ERP (R-6.5, D129, E-D049).

    ``erp_scopes`` maps an account to what the ERP modules need of it; the caller builds it.

    ``catalog_load`` adds the read scopes of the catalog's first load (R-C23): Drive and Gmail, read-only.
    An account no flow names then gets just those.

    Raises:
        ValueError: no Google sink, ``gmail`` inbox or ERP module names ``account`` and ``catalog_load``
            is off.
    """
    scopes: list[str] = []
    if account in _google_sink_accounts(cfg):
        scopes.append(DRIVE_FILE_SCOPE)
    if account in _existing_sheet_accounts(cfg):
        scopes.append(SHEETS_SCOPE)
    if account in _gmail_inbox_accounts(cfg):
        scopes.append(GMAIL_READ_SCOPE)
    scopes.extend((erp_scopes or {}).get(account, ()))
    if catalog_load:
        scopes.extend((DRIVE_READ_SCOPE, GMAIL_READ_SCOPE))
    if not scopes:
        raise ValueError(f"no Google sink or gmail inbox names account {account!r}")
    return list(dict.fromkeys((*IDENTITY_SCOPES, *scopes)))


def personal_drive(settings: Settings, cfg: Config, http: httpx.AsyncClient) -> GraphDrive:
    """Build the personal OneDrive drive the backup and ``invoice forget`` use (D119, D196)."""
    account = PERSONAL_MICROSOFT_ACCOUNT
    provider = build_token_provider(settings, cfg, account, scopes_for(cfg, account))
    return GraphDrive(http, provider, cfg.microsoft.timeout_s, account=account)
