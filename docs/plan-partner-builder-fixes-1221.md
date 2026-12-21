# Plan: partner builder, review fixes (2026-12-21)

One round of fixes for the findings of `py-code-reviewer` and `py-security-auditor` on PR of
`docs/plan-partner-builder-1221.md`. Branch `feat/partner-builder-1221`. Requirements: R-PD4, R-PD7, R-PD8, R-PD10.
Deferred to the PR body, not built here: the SUNAT rate read inside the message transaction in preview and submit, one
home for the R-PD7 price rule and for the OWNER_PREFIX/PD-041 mirrors, import-linter contracts for sales and partner,
the stale PD-041 stamp, SUNAT-less owner screens fallback.

## Step 1: A hand edit of a guarded approved quotation makes a new pending version in the same transaction `[worker:high: reasoning: lock, version split and every write path interact]`

Files: `src/invoicebot/modules/sales/drive.py`, `src/invoicebot/modules/sales/send.py`,
`src/invoicebot/modules/sales/approval.py`, `tests/integration/test_partner_hand_edit.py`.

Today only `send._prepare` drops the approval, and it rewrites the approved row in one transaction and restores it in a
later one. Replace that with one rule in `drive._take`, which every write path (Enviar, Ver PDF, the card, keep) uses:
inside its locked transaction, when the quotation is guarded (`operation_id` set) and the current version is
`approved`, call `records.new_version` first, so the hand edit lands on the new version, then set that version to
`pending_approval` with no rate, date, source or approver (the `approval` module already owns that update; reuse it).
The approved version is never rewritten. When the current version is guarded and `pending_approval` or `rejected`,
`_take` does not take the edit and `_bring_up_to_date` writes nothing (the version is locked, VE-545). Draft and
unguarded versions behave as before. `_take` returns whether it split, and `drive` returns that to its callers so
`send` can send PD-041 (through the existing `approval.owner_notice` and `owner_buttons`) after the commit, read the
rate after the commit, and never offer "Enviar así" for a guarded quotation (check `guarded`, not "a snapshot exists").
Delete `snapshot_approved`, `new_pending_version`, `ApprovedSnapshot` and their SQL from `approval.py`. If the partner
module is off, still split and say VE-545 style "espera la aprobación"; no PD-041 is sent.
Tests (`R-PD10`): hand edit then Enviar, then Ver PDF, then the card, then keep: each leaves the old version
`approved` and unchanged, one new `pending_approval` version holding the edit, one PD-041, no mail; a second press
creates no third version; a hand edit on a `pending_approval` guarded version is not taken; an unguarded quotation is
unchanged (VE-040 with "Enviar así"); a failure after `_take` (patch `owner_notice` to raise) leaves the split
committed and the approved version intact.
Test: `uv run pytest -q tests/integration/test_partner_hand_edit.py tests/integration/test_sales_send.py tests/integration/test_sales_send_gate.py`.

## Step 2: Lines keep `markup_pct` and `cost_old` through copies and hand edits `[worker]`

Files: `src/invoicebot/modules/sales/records.py`, `src/invoicebot/modules/sales/proforma.py`,
`tests/integration/test_partner_hand_edit.py`.

`records.Line`, `_INSERT_LINE_SQL`, `_LINES_SQL`, `_COPY_LINES_SQL` (check it copies them) and `proforma._line` carry
`markup_pct` and `cost_old` like `cost_pen`. A line whose text is edited by hand keeps its cost and markup (match by
position), a line added by hand has none. Test (`R-PD7`): a `per_line` quotation with two different line markups,
hand edited and re-approved: both markups survive on the new version and the approved prices equal cost / rate x (1 +
pct/100) per line.
Test: `uv run pytest -q tests/integration/test_partner_hand_edit.py tests/unit/test_sales_proforma.py tests/unit/test_sales_proforma_partner.py`.

## Step 3: Drafts only: submit, markup and lines `[worker]`

Files: `src/invoicebot/modules/sales/api.py`, `src/invoicebot/modules/partner/screens_markup.py`,
`src/invoicebot/modules/partner/approve.py`, `tests/integration/test_partner_submit.py`.

`append_line` and the two markup `UPDATE`s add `AND state = 'draft'` (or check under the lock) and return False when
the version is not a draft; the partner screens answer PD-049 and close the focus on False. `Enviar al dueño` on a
`per_line` version refuses with PD-028 while any line has no `markup_pct` or no `cost_pen`. `approve_with_rate` answers
PD-049 when the current version's id is not the `version_id` of the button. Tests (`R-PD4`): a typed line after the
quotation was submitted is refused and the version is unchanged; submit with a `per_line` gap is PD-028; a stale
version id on Aprobar is PD-049.
Test: `uv run pytest -q tests/integration/test_partner_submit.py tests/integration/test_partner_approve.py tests/integration/test_partner_markup.py`.

## Step 4: Typed rate bounds, one rate format, `detail` only for partner quotations `[worker]`

Files: `src/invoicebot/modules/partner/approve.py`, `src/invoicebot/modules/partner/screens_markup.py`,
`src/invoicebot/modules/partner/screens_owner.py`, `tests/integration/test_partner_approve.py`.

`parse_rate`: ASCII digits only, at most 6 decimals, value from 0.5 to below 1000, and the rate is quantized to 6
decimals before `Rate(...)` and before the prices are computed. The preview in `screens_markup.py` shows the rate with
`approve.rate_text` (four decimals) instead of its own two-decimal formatter. `detail` refuses (PD-070) a version whose
quotation has no `operation_id`. The `PD-070` action text for Aprobar, Devolver and Rechazar says what they are, not
"ver eso" (keep the existing text id if one fits, else reuse the generic refusal). Tests: `0,4`, `0,0000001`, `3,1234567`, `٣,٧` are refused;
`3,75` and `3.7512` are accepted; the preview shows `3,7500`-style; `detail` of a non-partner version is PD-070.
Test: `uv run pytest -q tests/integration/test_partner_approve.py tests/integration/test_partner_markup.py tests/integration/test_admin_partner.py`.

## Step 5: Spec notes `[worker]`

Files: `specs/erp/partner/spec.md`.

R-PD10: the hand edit is taken by `drive` in the same transaction as the new pending version, from any of Enviar, Ver
PDF, the card and keep; a locked guarded version takes no edit. Add an owner question under the open ones: a price typed
by hand into the sheet is replaced at re-approval by cost / rate x (1 + markup), only text, quantity and terms survive.
Test: `uv run pytest -q tests/unit/test_docs.py`.

## Step 6: Re-review fixes: cost follows the product, no zero prices, long typed rates `[worker]`

Files: `src/invoicebot/modules/sales/proforma.py`, `src/invoicebot/modules/partner/approve.py`,
`tests/integration/test_partner_hand_edit.py`, `tests/integration/test_partner_approve.py`.

`proforma._line` takes `cost_pen`, `markup_pct` and `cost_old` from the record line with the same text first (as it did
before step 2), and falls back to the row position only when no text matches. `approve_with_rate` answers PD-049's
neighbour for a priceless line: it refuses (PD-028 text, nothing approved) when any line has no `cost_pen`, or no
`markup_pct` under `per_line`; the owner is told by the same reply. `parse_rate` limits the whole-number part with the
pattern `^[0-9]{1,3}(?:[.,][0-9]{1,6})?$` so a 23-digit rate is refused instead of raising `InvalidOperation`.
Tests (`R-PD10`, `R-PD7`, `R-PD8`): deleting or reordering a sheet row gives every other line its own cost and markup;
a row added by hand makes Aprobar refuse and approve nothing; a 23-digit rate is refused.
Test: `uv run pytest -q tests/integration/test_partner_hand_edit.py tests/integration/test_partner_approve.py tests/unit/test_sales_proforma.py`.
