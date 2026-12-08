# Plan: approved people send receipts

Second PR of `../brief-join-by-approval.md`. Spec: `specs/erp/receipts/spec.md`. Owner's answers: the finish notes of
`docs/plan-erp-join-approval.md`. All steps inline (the owner said never to use mk-exec). No deploy.

Test database for this lane: its name ends in `_test` (`join_test`).

## Step 1: Spec `[inline: design]`

Files: `specs/erp/receipts/spec.md`, `specs/erp/mvp0/spec.md`. R-U1 to R-U8, E-D240 to E-D242, texts K-018 and K-019;
R-K11, R-K15 and R-K21 name the exception.

Test: `uv run pytest -q tests/unit/test_kernel_texts.py`

## Step 2: The `recibos` area `[inline: user asked, no mk-exec]`

Files: `src/invoicebot/kernel/registry.py`, `migrations/versions/0036_receipts_area.py`, the cover query in
`kernel/store.py`. The area is in `AREAS` and `INVITE_AREAS`, never passed by a cover; the migration widens the area
checks of `k_grants` and `k_invites`.

Test: `uv run pytest -q tests/unit/test_kernel_registry.py tests/integration/test_kernel_store.py tests/unit/test_admin_handler.py`

## Step 3: The `receipts` module `[inline: user asked, no mk-exec]`

Files: `src/invoicebot/modules/receipts/` (settings, catalog `RC-`, `api.py`), `config/erp.example.yaml`. Settings:
`account`, `folder_id`, `spreadsheet_id`, the last two edited in "Ajustes" with the existing folder and sheet checks.

Test: `uv run pytest -q tests/unit/test_receipts_module.py`

## Step 4: The person's view of capture `[inline: design]`

Files: `src/invoicebot/wiring/receipts.py`, `tests/unit/test_wiring_receipts.py`. A pure function from the config, the
person and the settings to the config capture runs with (R-U4, R-U5), and the folder name.

Test: `uv run pytest -q tests/unit/test_wiring_receipts.py`

## Step 5: Messages reach capture `[inline: security gate]`

Files: `kernel/front_door.py`, `kernel/texts_es.py`, `wiring/receipts.py`, the wiring that builds the front door. The
gate of R-U2, R-U3 and R-U7.

Test: `uv run pytest -q tests/integration/test_erp_receipt_users.py tests/integration/test_erp_db_people_capture.py`

## Step 6: Jobs are processed and filed `[inline: design]`

Files: `app.py`, `wiring/receipts.py`. A job of a receipt user's invoice runs the capture handler built from that
person's view; every other job is untouched. Test: a photo from a database person ends filed in their folder and row;
another buyer is refused; a config profile's invoice is handled as before.

Test: `uv run pytest -q tests/integration/test_erp_receipt_users.py`

## Step 7: Menu and welcome `[inline: user-facing]`

Files: `kernel/menu.py`, `kernel/context.py`, `wiring/telegram.py` (R-U8).

Test: `uv run pytest -q tests/integration/test_kernel_menu.py tests/integration/test_erp_receipt_users.py`

## Step 8: Runbook `[inline: docs]`

Files: the ERP runbook and `docs/architecture.md`: how to turn receipts on (module in `erp.yaml`, folder and sheet in
"Ajustes"). The receipts tab needs its header in row 1, which nothing writes: `Clave`, then the columns of
`wiring/receipts.py`.

Test: `uv run pytest -q tests/unit`

## Handoff after step 5

The owner's request for this run: build, PR, review (security auditor too), merge on `pr-ready` 0. Never use mk-exec.
No deploy. `TEST_DATABASE_URL=postgresql://invoicebot:invoicebot@localhost:5432/join_test`.

For step 6:

- `wiring/receipts.py` has `view()`, `target_of()` and `intake()`; reuse them.
- Capture steps that read the config and so need the person's view: extract (`flows_by_profile` in `app.py`), route,
  validate, SUNAT recheck, fetch and deliver. `_deliver_registry` picks by flow name from `cfg.flows`, so build the
  receipts deliverer from the view. Check also `on_dead=notify_dead` and the start-up `reevaluate`.
- A job has `invoice_id`; the invoice head gives `profile_id`; `erp.services.db_senders.get()` gives the person.
- Prove the path end to end with real handlers: filed under the person's folder and row, another buyer refused.

## Finish notes (2026-12-07)

Reviewed (code and security); fixed in one round. Not deployed, receipts off. Open limits are in the spec's "Known
limits". Not fixed, all low: the `recibos` grant is checked at the message's time, not the clock; config load does not
reserve the flow name `recibos`; no test sends forged buttons from a receipt user (the ownership checks were traced by
the audit).
