# Plan: reimbursements (the new shape of `receipts`)

Spec: `specs/erp/receipts/spec.md` (R-U1 to R-U20, E-D490 to E-D500) and R-G40 in `specs/erp/mvp4a/spec.md`.
Every step runs inline: the owner does not use the DeepSeek worker. Tests start their docstring with the rule ID.

Branch `erp/reimbursements`. Migration `0047` collides with `erp/exports-hardening` (also `0047`): whoever merges
second rechains. `erp/admin-modules` (R-A29, E-D480) changes what "needs a module" means; check at merge time.

## Step 1: claims table and store `[inline: no DeepSeek worker]`

Files: `migrations/versions/0047_receipt_claims.py`, `src/invoicebot/modules/receipts/claims.py`,
`kernel/registry.py` (`ReadReceipt`), `tests/integration/test_receipt_claims.py`, `expenses_db.py`, `test_schema.py`.

Table `receipts_claims`: id, invoice_id (unique), sender, ruc, tipo, serie, numero, vendor, total, currency,
issued_on, sha256, file_name, mime, seen_in_capture, state (`asking`, `pending`, `approved`, `rejected`, `closed`),
paid_by_sender, reason, expense_id, asked_at, created_at, decided_at, file_purged. `claims.py` holds the frozen
`Claim` and the SQL: add, get (for update), set paid, submit, approve, reject, close, list by state or sender,
others holding the same document, mark asked, purgeable.

Test: `uv run pytest -q tests/integration/test_receipt_claims.py`: add then get; a second add of the same invoice id
does nothing; `others` finds the same RUC-tipo-serie-número or sha256 and skips rejected ones; each state change only
from its allowed state (returns False otherwise); schema test still passes.

## Step 2: what expenses answers `[inline: no DeepSeek worker]`

Files: `src/invoicebot/modules/expenses/api.py`, `tests/integration/test_expenses_api.py` (or a new
`test_expenses_repayment.py`).

`invoice_filed(conn, party_id, doc) -> bool` and `repayment(conn, expense_id) -> Literal["open", "paid",
"cancelled"]` (paid: payments in the invoice currency reach the invoice total) (R-G40).

Test cases: no such number False, filed True; no payment open; partial open; full paid; annulled cancelled.

## Step 3: a module can send a file `[inline: no DeepSeek worker]`

Files: `src/invoicebot/kernel/registry.py`, `src/invoicebot/kernel/context.py`, test of the kernel context.

`ModuleContext.send_file(profile_id, text_id, document, **values)`: one outbox document row whose caption is the
text (R-U11, R-U19). Test: the row carries the document and goes to the person's channel; area check applies.

## Step 4: a summary under another area `[inline: no DeepSeek worker]`

Files: `src/invoicebot/kernel/registry.py`, `src/invoicebot/kernel/summary.py`, summary test.

`Module.summary_area: str | None`; `_sources` uses it in place of `area` (E-D496). Test: a `recibos` module with
`summary_area="gastos"` is listed for a `gastos` holder and not for a `recibos`-only person.

## Step 5: the module shell and the view `[inline: no DeepSeek worker]`

Files: `modules/receipts/{api,texts_es}.py` (delete `settings.py`), `kernel/wiring.py`, `erp_seams.py`, `app.py`,
`cli.py`, `modules/__init__.py`, `wiring/receipts.py`, `.importlinter`, `config/erp.example.yaml`, `tests/unit/test_receipts_module.py`.

`build` raises `ModuleOff` when `expenses` is not enabled; no settings, no header writer, no receipts Google
account, `receipt_folders`/`receipt_sheets` gone. Catalog RC-003 to RC-035 equal to the spec. Import contract:
receipts imports only `expenses.api` and `catalog.api` of other modules. The view's flow has no sinks and `target_of`
becomes "is the module on", so the tree stays green. RC-004, 005, 013, 014 and 022 are button labels (capped at 20
characters). The header-writer and settings tests go because R-U5 and E-D242 are withdrawn.

Test cases: without expenses ModuleOff; with it the module builds with area `recibos`; texts equal `spec_rows`;
`uv run lint-imports`.

## Step 6: capture reads, the claim is taken `[inline: no DeepSeek worker]`

Files: `kernel/registry.py`, `wiring/receipts.py`, `store/invoices.py`, `app.py`, `tests/unit/test_wiring_receipts.py`,
`tests/integration/test_erp_receipt_users.py`.

Wiring may not import a module: `Module.take_claim` takes a kernel dataclass of what capture read, as
`before_filing` does. A receipt user's `DELIVER_STEP` job copies the PDF, else the photo, to
`<data_dir>/receipts/<invoice id>.<ext>`, then in one transaction records the claim and sets the invoice `DONE`,
then deletes capture's photo (R-U9, E-D490). `release` (cancel the capture invoice) is passed to the module through
`ModuleDeps` (E-D495).

Test cases: no Drive or Sheet call; claim has RUC, document, total, sha256; invoice DONE; running the job twice
leaves one claim; `seen_in_capture` true when another profile holds the document; stale job does nothing; the owner's
own photo still runs the owner's handler and sinks. "Filed in their folder and row" goes (R-U5 withdrawn). Cancelling
a DONE invoice needs a catalogued rule id: use capture's existing one.

## Step 7: the two questions and the admin's card `[inline: no DeepSeek worker]`

Files: `modules/receipts/{screens,api}.py`, `tests/integration/test_reimbursement_sender.py`.

Periodic task (every 5 s) sends RC-003, one open claim per sender at a time (E-D500). Buttons set `paid_by_sender` and open the `reason` step.
The typed line submits the claim, answers RC-007 and sends each of the owner and config admins the file, then the
card (R-U10, R-U11, R-U17, R-U18).

Test cases: asked once; three claims are asked in order and each reason lands on its own claim; another person's press is refused with RC-008; empty or over 200 characters asks again;
card text for paid and not paid; duplicate flags RC-011 and RC-012; nothing filed (R-U12).

## Step 8: approve and reject `[inline: no DeepSeek worker]`

Files: `modules/receipts/{approval,api}.py`, `tests/integration/test_reimbursement_approval.py`.

[Aprobar] lists the expense categories; picking one creates the expense and files the invoice under the expenses
lock (opened at approval time, E-D499), adds the history note, syncs after commit and tells both (R-U13). [Rechazar] asks RC-021 with [Sin motivo],
releases the capture invoice and tells the sender (R-U14).

Test cases: expense has folder, invoice file and no payment or book row; new vendor added once (local padrón only, no paid call), known one reused;
document already on an expense answers RC-016; a second press answers RC-008; a database person with `admin` cannot
approve (E-D491); storage failure answers RC-031 and leaves the claim pending; not-paid claim ends `closed`.

## Step 9: the list, repayment, summary and clean-up `[inline: no DeepSeek worker]`

Files: `modules/receipts/{listing,api}.py`, `tests/integration/test_reimbursement_listing.py`.

`/reembolsos` (R-U6, R-U15), the periodic repayment watch (R-U16), the summary source (E-D496, nothing unless the reader is an admin) and the 30-day file
purge (R-U20).

Test cases: sender sees only own; admin sees pending and to-repay with the expense button; full payment closes and
tells the sender once; annulled expense rejects; summary lines for the owner only, none for a database `gastos` holder; purge after 30 days, not before.

## Step 10: front door and both channels `[inline: no DeepSeek worker]`

Files: `kernel/front_door.py`, `kernel/menu.py`, `tests/integration/test_reimbursement_channels.py`.

K-018 stays the help of a person with `recibos` only (R-U3, R-U8). End to end on Telegram and WhatsApp: photo, two
answers, approve, "Registrar pago" with the proof, sender told; book row only after the proof; a WhatsApp admin
outside the window gets nothing paid (R-U19).

## Step 11: docs `[inline: no DeepSeek worker]`

Files: `docs/turn-on.md`, `docs/architecture.md` (only if it names the receipts folder).

Receipts now needs `expenses`; no folder or tab; the steps of a first live test.

## Finish

`py-code-reviewer` and `py-security-auditor` on the whole diff (Opus, high), lint, types, imports, full suite with
coverage, PR, merge on `pr-ready` 0.
