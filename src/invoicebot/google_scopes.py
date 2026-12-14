"""What the ERP needs of each Google account (E-D049, R-Q9).

``auth-google`` and the chat sign-in ask Google for the same scopes, so the rule lives here.
"""

from collections.abc import Iterator, Sequence
from pathlib import Path

from invoicebot.auth.providers import DRIVE_SCOPE, GMAIL_COMPOSE_SCOPE, GMAIL_READ_SCOPE, SHEETS_SCOPE
from invoicebot.erp_seams import drive_account
from invoicebot.kernel.config import ErpConfig
from invoicebot.kernel.module_setup import SETUP, effective_erp_config
from invoicebot.kernel.setting_store import StoredSetting
from invoicebot.modules.expenses.settings import ExpenseSettings


def erp_google_scopes(config_dir: Path, choices: Sequence[StoredSetting] = ()) -> dict[str, list[str]]:
    """Return what the ERP needs of each Google account: its modules' and the company mailbox's.

    E-D049 for the enabled modules; R-Q9 for ``mail``, which needs no module. A module with
    settings saved from /admin counts too, so its files can be checked before it is on (R-A33).
    """
    erp = effective_erp_config(config_dir, choices)
    needs: dict[str, list[str]] = {}
    # A half-filled section of an enabled module must not stop the sign-in that completes it.
    if "expenses" in erp.enabled and _complete(ExpenseSettings, erp):
        expenses = ExpenseSettings.from_erp(erp)
        needs[expenses.account] = [DRIVE_SCOPE, SHEETS_SCOPE]
        needs.setdefault(expenses.mailbox_account, []).append(GMAIL_READ_SCOPE)
    bank = drive_account(erp)
    if bank is not None and DRIVE_SCOPE not in needs.setdefault(bank, []):
        needs[bank].append(DRIVE_SCOPE)
    if bank is not None and "sales" in erp.enabled and SHEETS_SCOPE not in needs[bank]:
        needs[bank].append(SHEETS_SCOPE)
    if erp.mail is not None:
        scopes = needs.setdefault(erp.mail.account, [])
        scopes.extend(scope for scope in (GMAIL_READ_SCOPE, GMAIL_COMPOSE_SCOPE) if scope not in scopes)
    for account, scope in _setup_scopes(erp, choices):
        if scope not in needs.setdefault(account, []):
            needs[account].append(scope)
    return needs


def _complete(model: type[ExpenseSettings], erp: ErpConfig) -> bool:
    try:
        model.from_erp(erp)
    except ValueError:
        return False
    return True


def _setup_scopes(erp: ErpConfig, choices: Sequence[StoredSetting]) -> Iterator[tuple[str, str]]:
    """Yield what the accounts of a module with saved settings need, complete or not."""
    paths = [row.key.removeprefix(SETUP).split(".") for row in choices if row.key.startswith(SETUP)]
    touched = {path[1] for path in paths if path[0] == "modules" and len(path) > 1}
    if ["operations_folder_id"] in paths:
        touched.add("expenses")  # its account is the ERP's Drive account
    for module in touched:
        section = erp.modules.get(module, {})
        if account := section.get("account") or erp.drive_account:
            yield from ((account, DRIVE_SCOPE), (account, SHEETS_SCOPE))
        if mailbox := section.get("mailbox_account"):
            yield mailbox, GMAIL_READ_SCOPE
