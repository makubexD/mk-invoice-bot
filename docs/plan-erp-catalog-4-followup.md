# Plan: ERP phase E3a · erp-catalog, part 4 follow-up: the coordinator's review

Roadmap: `docs/plan-erp.md`. Parent plan: `docs/plan-erp-catalog-4.md` (runs first; this one is the coordinator's
review of 2026-12-01, `mk-invoice-erp/docs/review-catalog-4-plan.md`, items 1, 2 and 7). Same lane, branch and
worktree. No migration.

## Step 1: An older question of the same flow opens the list `[worker]`

Files: `src/invoicebot/modules/catalog/screens_suppliers.py`,
`tests/integration/test_catalog_supplier_new_channels.py`.

`R-C22`. The coordinator's review: the token is per flow, so a button of an earlier question of the same flow carries
the current token. Decision: it writes nothing and opens the list, as `question_at` already does for the other flows.

1. `_warning_answered` also requires `ctx.focus.step == "sup_flagged"`; otherwise the suppliers list opens (no `_warn`).
2. `_category_press` requires `ctx.focus.step == "sup_categories"` the same way (its draft key check stays).
3. Cases, both channels: "No guardar" pressed while the categories are picked → the suppliers list, no CA-111, and the
   flow's draft is not dropped by it; "Guardar igual" pressed at the name question → the list; a category toggle
   pressed after the supplier was saved → the list, nothing changes.

Test: `uv run pytest -q tests/integration/test_catalog_supplier_new_channels.py`

## Step 2: The spec words the older-press rule `[inline: spec wording]`

Files: `specs/erp/mvp2a/spec.md`.

1. `R-C22`: replace the last added sentence with: "A choice button answers only the question it was shown in. A press
   of an older button of another flow shows the current question again; of an earlier question of the same flow it
   opens the list and writes nothing. The one exception is "Más tarde" of the doubt review (`R-C15`)."
2. `R-C15`: add "A "Más tarde" button always stops the review, whichever doubt it was shown with; pressed with no
   review on, it opens the home."

Test: `grep -q "earlier question of the same flow" specs/erp/mvp2a/spec.md && grep -q "always stops the review" specs/erp/mvp2a/spec.md`

## Step 3: The merge-search pager reads a safe page number `[worker]`

Files: `src/invoicebot/modules/catalog/screens_products.py`,
`tests/integration/test_catalog_product_card_channels.py`.

`R-C4`. The pager `prodfound page` (`_more_matches` → `_show_matches`, whose `LIMIT` is `page * rows`) reads its number
with `view.page_number` (part 4's Step 4); the check that opens the products list for a non-decimal number stays. Case, both
channels: `cat_prodfound_page_` plus 20 digits → the first page of matches, no error.

Test: `uv run pytest -q tests/integration/test_catalog_product_card_channels.py`
