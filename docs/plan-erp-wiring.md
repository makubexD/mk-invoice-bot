# Plan: ERP wiring, shutdown and the open expenses decisions

Coordinator's order after #131. `bank` stays **off** in config. Nothing under `modules/bank/` or housekeeping
changes. Every step runs inline (never `mk-exec`). Tests run with
`TEST_DATABASE_URL=postgresql://invoicebot:invoicebot@localhost:5432/erp_wiring_test`.

## Already on main

- `app.py` already awaits `FrontDoor.settle()` on shutdown (`_erp_settled`, #131). What is left: no test, no
  deadline, and the live container has no stop timeout, so podman kills it after 10 s (step 2).
- Every path that uploads an expense document holds `env.lock` (#131), so two uploads at once can no longer save
  one twice. What is left: prove it (step 6). The reuse of another file by name is still open (step 5).

## Decisions

- E-D093 (owner): an emailed invoice is never filed on its own; it is offered. Capture's invoices are unchanged.
- E-D092 (owner): each book row remembers its spreadsheet and tab. Rows of another tab are never matched or
  reported gone; a later concept rewrite goes to the row's own tab. The monthly check still reads every row.
- E-D120: `bank` uses the ERP's Drive account, `modules.expenses.account`, even with `expenses` off
  (`BankSettings` takes no `account` key).
- E-D121: shutdown waits at most 45 s for after-commit jobs, and the live container is given 60 s to stop.
- E-D122: a Drive file found by name is reused only when its content is the same; otherwise the new file gets
  `_02`, `_03`. An "Otro documento" is never named `Factura_…` or `Boleta_…`.

E-D111 is taken on `erp/paid-rare`, hence the jump.

## Step 1: wire `bank` into the composition root `[inline: composition root; no worker]`

Files: `src/invoicebot/erp_seams.py`, `src/invoicebot/app.py`, `src/invoicebot/cli.py`,
`tests/unit/test_erp_seams_bank.py` (new).

- `erp_seams.py`: `drive_account(config_dir)` returns `modules.expenses.account` when `bank` is enabled.
  `with_bank(deps, inputs, unlocker)` returns `deps` unchanged unless `bank` is enabled, its section validates
  (`BankSettings.from_erp`), `cfg.google` is set and the account exists; else it adds `folders` (when none yet) and
  `pdf_unlocker=unlocker(section)`.
- `app.py`: pass `partial(build_unlocker, store, helper_prefix=prefixes.image, slot=HEAVY)`; add bank's account to
  `_erp_google_accounts`.
- `cli.py`: `_menu_registry` passes an unlocker with `passwords=()` and `slot=HEAVY`; `_erp_google_scopes` asks the
  full Drive scope for bank's account.

Cases:

- `bank` enabled alone with `modules.expenses.account` → `folders` and `pdf_unlocker` set; the registry holds `bank`.
- `bank` off → `deps` unchanged and the unlocker factory is never called.
- `bank` on, no `modules.expenses.account` → `deps` unchanged.
- `bank` and `expenses` on → one `folders`, `pdf_unlocker` set.
- the Menú registry with `bank` on keeps every module.
- sign-in scopes with `bank` alone → the account gets the full Drive scope.

Test: `uv run pytest -q tests/unit/test_erp_seams_bank.py`

## Step 2: bounded settle on shutdown `[inline: composition root; no worker]`

Files: `src/invoicebot/app.py`, `deploy/compose.live.yml`, `tests/unit/test_app_erp_settle.py` (new).

- `ERP_SETTLE_S = 45`; `_erp_settled` waits under `asyncio.timeout`, and on expiry logs an error that jobs were
  abandoned and goes on with the shutdown.
- `stop_grace_period: 60s` on the `app` service. Check that podman-compose 1.6.0 passes it to the container.

Cases:

- a running job finishes before the context exits.
- a job that never ends → the context exits after the deadline and logs one error.
- the compose file's grace period is longer than `ERP_SETTLE_S`.

Test: `uv run pytest -q tests/unit/test_app_erp_settle.py`

## Step 3: an emailed invoice is only offered `[inline: filing rule; no worker]`

Files: `src/invoicebot/modules/expenses/candidates.py`, `src/invoicebot/modules/expenses/invoices.py`,
`tests/integration/test_expenses_invoices.py`.

- `Candidate.mailed: bool = False`, set by `candidates.mailed`; `_certain` is false for a mailed one.
- Tests that relied on a mailed invoice filing itself now deliver it through capture; none is dropped.

Cases:

- one mailed candidate with the paid total → GA-020 with its button, nothing filed.
- the same candidate delivered by capture → filed, GA-019.
- the same number from both → capture's wins and is filed.
- a person picks the mailed one → filed.

Test: `uv run pytest -q tests/integration/test_expenses_invoices.py tests/integration/test_expenses_invoice_pick.py`

## Step 4: book rows remember their tab `[inline: data model; no worker]`

Files: `migrations/versions/0029_expenses_book_tab.py` (new), `src/invoicebot/modules/expenses/records.py`,
`book.py`, `book_owner.py`, `expenses.py` as needed, `tests/integration/test_expenses_book_tab.py` (new).

- Migration: nullable `spreadsheet_id` and `tab` on `expenses_book_rows`.
- Set both when an append chooses its row and when an owner row is inserted. A placed row with neither (older) takes
  the configured book at the next sync. Tab names compare without case.
- Owner sync matches only the configured book's rows; the occurrence counter still counts every book.
- A rewrite and an unfinished append read the row's own book.

Cases:

- tab switched to an empty new tab → no row gone, no GA-021; old rows stay `present`.
- the new tab holds a row equal to an old one → it is recorded, no key clash.
- an invoice arrives after the switch → column C changes in the old tab, nothing in the new one.
- a row deleted from the configured tab is still reported once.
- an append interrupted before the switch is confirmed in the old tab, not appended again.
- a new payment after the switch goes to the new tab.

Test: `uv run pytest -q tests/integration/test_expenses_book_tab.py tests/integration/test_expenses_book_owner.py tests/integration/test_expenses_book_clear.py tests/integration/test_expenses_sync.py`

## Step 5: reuse a Drive file only when it is the same file `[inline: data safety; no worker]`

Files: `src/invoicebot/kernel/storage.py`, `src/invoicebot/erp_google/drive.py`,
`src/invoicebot/modules/expenses/drive.py`, `api.py`, `changes.py`, `tests/integration/expenses_fakes.py`,
`tests/integration/test_expenses_drive_names.py` (new).

- `DriveItem.md5: str | None = None`, read from Drive's `md5Checksum`.
- `save_file` returns the id and the name used: an equal-content file is reused, a different one moves on to the
  next suffix. Both callers record the name returned.
- The "other" kind prefixes `Otro_` to a label starting `Factura_` or `Boleta_`.

Cases:

- leftover file, same bytes → reused, no upload.
- leftover file, other bytes → `Factura_<n>_02.pdf` uploaded and recorded.
- an existing entry with no checksum → treated as different.
- "Otro documento" `Factura_F001-1.pdf`, then the invoice F001-1 → two files, the invoice keeps its name.
- a staged proof whose name is taken by other bytes → saved under the suffix, the document row holds that name.
- the Google adapter returns the checksum it is sent.

Test: `uv run pytest -q tests/integration/test_expenses_drive_names.py tests/integration/test_expenses_drive.py tests/integration/test_expenses_attach_channels.py`

## Step 6: prove two uploads at once save one copy `[inline: tiny test]`

Files: `tests/integration/test_expenses_after.py`.

Case: two jobs that upload the same staged proof run together on `_RacyFolders` → one file on Drive. Check once
that it fails with `env.lock` taken out.

Test: `uv run pytest -q tests/integration/test_expenses_after.py`

## Step 7: spec and runbook `[inline: tiny docs edit]`

Files: `specs/erp/mvp4a/spec.md`, `docs/runbook.md`.

- R-G20: a mailed candidate is only offered. E-D092 and E-D093 become decided; add E-D120 to E-D122.
- Runbook §19: replace the "composition-root change" instruction with what `erp.yaml` needs for `bank` (still off,
  its open items stay); the first-run mail warning goes; the year switch is: make the new tab, change `book.tab` and
  `accountants_copy.tab`, check, restart. Never rename or delete an old tab; rows typed there afterwards are not
  read; do not copy old rows into the new one.

Test: `npx prettier --check docs/runbook.md specs/erp/mvp4a/spec.md`
