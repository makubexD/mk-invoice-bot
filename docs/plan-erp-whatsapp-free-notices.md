# Plan: late WhatsApp notices cost nothing and are never lost

Brief: `../brief-whatsapp-zero-cost.md`. Owner rule 2026-12-07: no budget, no payment card on the WhatsApp account.
Decision E-D220. All steps are inline: the owner excludes `mk-exec`. PR, review, merge on `pr-ready` 0. No deploy.

Order outside the 24 h window (also when Meta answers 131047): the paid template only while switched on in /admin;
else Telegram when the person has it; else hold and send free when they next write.

**Coordinator, 2026-12-07 (after steps 1 and 2):** `origin/erp/quotations-a` (not merged) already holds module
messages (`kernel/held.py`, `k_held_messages`, `k_held_template`, migration 0033, `holding_transport`, E-D214,
commit 709a5d42). No second hold store and no clashing migration: reuse its design, cover capture BR- notices and
documents, and put its paid notice template behind the same off-by-default switch.

State: steps 1 and 2 are committed. Step 2's commit also holds the wiring, the /admin switch, specs and runbook. Lint,
mypy and import contracts passed. Full suite with `-n 4`: 8177 passed, 8 failed and 2 errors in `restore_drill`,
`schema`, `store_portal_probes` and `sunat_mk_lookup`, not yet checked against main (coverage 93.9%). Use
`TEST_DATABASE_URL=postgresql://invoicebot:invoicebot@localhost:5432/invoicebot_bank_test`. `-n 8` ran out of
Postgres connections while another lane was testing.

## Step 1: hold, move and release in the outbox `[inline: owner excludes mk-exec]`

Done.

Test: `uv run pytest -q tests/integration/test_outbox_held.py`

## Step 2: free by default, Telegram fallback and the /admin switch `[inline: owner excludes mk-exec]`

Done.

Test: `uv run pytest -q tests/integration/test_whatsapp_transport.py`

## Step 3: build on the quotations branch `[inline: owner excludes mk-exec]`

**Coordinator, 2026-12-07:** let the `erp/quotations-a` PR land first, then merge `origin/main` and build on it.
Chain any migration after 0033 (which sits on 0034). Never edit 0033.

A trial merge at 5ec24389 is on the local branch `wip/free-notices-quotations-merge`: take its conflict resolutions
(`WhatsAppBuilder` now reads the code pattern itself, to stay at 6 arguments), do not merge that branch. On it, ruff,
mypy and import contracts passed; the full suite had 8387 passed and 18 failed, left for steps 4 and 5:
`test_kernel_held`, `test_quotations_seams_flow`, `test_expenses_summary` (held path), `test_admin_settings*` and
`test_kernel_texts` (Avisos menu and texts).

Test: `uv run mypy src && uv run lint-imports`

## Step 4: one hold store, in `k_held_messages` `[inline: owner excludes mk-exec]`

- `park` (in `queue/held.py`) keeps moving to Telegram; to hold, it writes `k_held_messages` instead of the
  `last_error='held'` marker. Drop that marker, its release SQL and the selfcheck exclusion.
- Release stays the quotations one (on the person's inbound), also when ERP is off. Release copies the original outbox
  row (`outbox_id`), so documents, links and `invoice_id` survive: no new column, no migration.
- Retention and `has_pending_document` keep an outbox row, and its files, while its held entry is unreleased.
- `holding_transport` covers every message, capture's BR- and documents included, and merges with the
  `OutsideWindow` path so one place decides.
- Keep the bounds of `limits.held_notices` (per person cap, batches on release, admins told of a drop), although
  R-Q8 says held messages never expire: update R-Q8 and E-D214.

Test: `uv run pytest -q tests/integration/test_kernel_held.py tests/integration/test_outbox_held.py`

## Step 5: the notice template behind the switch, and docs `[inline: owner excludes mk-exec]`

- Their "Ver avisos" notice template is sent only while paid templates are on. Off: nothing is announced.
- Their Admin → Avisos screen (notice routes) and this plan's Ajustes group "Avisos" share a name: keep one entry
  point and rename mine if they clash.
- Reconcile R-Q8, R-1.10, BR-S04, R-K25, R-G28, the runbook and the E-D numbers (check every branch first).

Test: `uv run pytest -q --cov`
