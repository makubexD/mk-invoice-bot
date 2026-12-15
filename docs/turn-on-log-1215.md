# Turn-on log, 2026-12-15 (self-achievable modules, trial copies)

Brief: turn on the modules that need nothing from the owner, with the trial copies in Drive, SUNAT lookups last.
Result: **stopped at the first module, `bank`, on a missing Google permission. Nothing was turned on or changed.**

## Granted scopes, checked by name (2026-12-15)

Read from a token refresh's reply inside the live app container; names only, no token printed.

| Account      | Granted                                      | Needed by the ERP (`erp_google_scopes`)                                                                        |
| ------------ | -------------------------------------------- | -------------------------------------------------------------------------------------------------------------- |
| `owner`      | `drive.file`, `openid`, `userinfo.email`     | `drive` (bank, expenses, sales), `spreadsheets` (expenses, sales), Gmail read and compose for the company mail |
| `invoices_a` | `gmail.readonly`, `openid`, `userinfo.email` | `gmail.readonly` for the Gastos mailbox; `gmail.compose` for the company mail (sales)                          |

## Per module

| Module                 | Result                                                                                                                                                                 |
| ---------------------- | ---------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `bank`                 | **Blocked.** Its Drive account holds only `drive.file`, which sees only files the bot made; the trial EECC folder and Gastos copies are not among them. Needs `drive`. |
| `expenses`             | Not started: needs `drive` and `spreadsheets` on the same account, and `bank` first.                                                                                   |
| `receipts`             | Not started: needs `expenses`.                                                                                                                                         |
| `sales`                | Not started: needs `drive`, `spreadsheets` and Gmail compose on the company mailbox (`invoices_a` has read only).                                                      |
| `results`              | Not started: needs `sales`.                                                                                                                                            |
| `inbox`                | Not started: needs the Gastos mailbox set in `expenses` first.                                                                                                         |
| `exports`, `purchases` | Not started: both need `sales`.                                                                                                                                        |

Also missing for `bank`: no `bank_…` secret exists (none is needed for statements without a password; the trial EECC
file names were not read, because the account cannot list them yet).

## What was changed

Nothing: no module switched, no `erp.yaml` or secret edit, no Drive write, no mail.

## What the owner has to do (one consent each)

1. Sign `owner` in again for `drive` and `spreadsheets` (Ajustes → Google, or `auth-google owner`). Choose the account
   and paste the trial folder links in "Datos" first, so the consent screen lists them (turn-on.md, step 3).
2. Sign `invoices_a` in again for `gmail.compose`, once `mail.account` is set (needed only for `sales`).

Then rerun the brief from `bank`.
