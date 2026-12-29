"""The partner module as other modules see it (R-PD14); they import nothing else of the partner.

Every function takes the caller's connection and never commits; the caller owns the transaction.
"""

from invoicebot.modules.partner.ids import OWNER_PREFIX
from invoicebot.modules.partner.screens_owner import OwnerSeams, owner_table
from invoicebot.modules.partner.store import (
    Company,
    EmailChecker,
    add_email,
    company_emails,
    create_company,
    create_operation,
    deactivate_company,
    get_company,
    list_companies,
    remove_email,
    rename_company,
    set_person_company,
)
from invoicebot.modules.partner.way import OwnerWords, owner_way

__all__ = [
    "OWNER_PREFIX",
    "Company",
    "EmailChecker",
    "OwnerSeams",
    "OwnerWords",
    "add_email",
    "company_emails",
    "create_company",
    "create_operation",
    "deactivate_company",
    "get_company",
    "list_companies",
    "owner_table",
    "owner_way",
    "remove_email",
    "rename_company",
    "set_person_company",
]
