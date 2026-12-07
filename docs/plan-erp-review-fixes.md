# Fixes from the post-merge reviews of #115/#117 and #118

Three gaps in R-C22 ("a press of the same question's button from an earlier flow shows the current question again")
and one weak test. Each was checked against `origin/main` at `5ed1e78`. All steps run in the main session, with
`TEST_DATABASE_URL` ending in `erp_sunat_test`. No deploy.

Paths: `screens_*.py` are in `src/invoicebot/modules/catalog/`. Channel tests run on both channels. Steps 1 to 3
write their failing test first (step 4 pins behavior that already passes). Existing tests that press one of these
buttons by a fixed id take it from the shown buttons (`chat.choose`) instead. No existing expected result changes.
`erp/catalog-load` touches none of the files below.

## Step 1: "Use the searched text" belongs to its flow `[inline: coordinator forbids mk-exec]`

Files: `screens_products.py`, `tests/integration/test_catalog_product_new_channels.py`.

- Today the older "aceite girasol" button, pressed after a newer search, goes on with the newer text.
- `_ask_name` stamps the draft (`choices.stamped`), with or without a searched text, and builds
  `choice_id("prodsearched", None, draft)`.
- `_take_searched` reads `_draft_at(ctx, "prod_name", "ask")`: none opens the products list; a token mismatch calls
  `_ask_name` again.
- Cases:
  - older button after a second search: CA-161 again with the newer text's button, no product saved;
  - current button: goes on with its text;
  - older button when the current new product has no searched text: CA-161 again, list not opened.
- Run: `uv run pytest -q tests/integration/test_catalog_product_new_channels.py`

## Step 2: The new-supplier name and RUC buttons belong to their flow `[inline: coordinator forbids mk-exec]`

Files: `screens_suppliers.py`, `tests/integration/test_catalog_supplier_new_channels.py`.

- Today an earlier flow's suggestion opens the list and drops the current unsaved supplier.
- `_ask_name` stamps the draft; the suggestion is `choice_id("supname", None, draft)`, "Escribir otro" is
  `choice_id("supother", None, draft)`. The "RUC is in the id" comment goes.
- `_take_suggestion`, `_type_another`: no draft with `legal_name`, or not at `sup_name`, opens the list (this check
  comes first, the unverified draft has no `legal_name`); a token mismatch calls `_ask_name` again.
- The RUC picker moves into `_offer_rucs(ctx, draft)`, which stamps and builds
  `choice_id("suppick", f"r{ruc}", draft)`; `_picked_ruc` calls it again on a token mismatch, else strips the `r`
  and keeps the `in rucs` check.
- Cases:
  - flow A's suggestion in flow B: CA-010 for B again; a typed name still reaches CA-113; neither RUC stored;
  - flow A's "Escribir otro" in flow B: CA-010 for B again;
  - an older picker's button during a newer picker: CA-110 with the newer RUCs;
  - an older "Escribir otro" at the CA-241 question: the list opens, nothing stored.
- Run: `uv run pytest -q tests/integration/test_catalog_supplier_new_channels.py`

## Step 3: The rename, move and hide category picker belongs to its flow `[inline: coordinator forbids mk-exec]`

Files: `screens_categories.py`, `tests/integration/test_catalog_categories_channels.py`,
`tests/integration/test_catalog_cleanup_role_channels.py`.

- Today a row of an earlier "Renombrar" picker is accepted by a later one.
- `_ask_which` stamps the draft and builds `choice_id("catpick", f"{action}{category.id}", draft)` and, for "Más",
  `choice_id("catpick", f"page{page + 1}", draft)`; `_category_press` reads them with `choice_of` and asks CA-194
  again on a mismatch.
- Cases: "Renombrar" started twice, a row of the first picker: CA-194 again, not CA-171. A current row and "Más"
  still work.
- Run: `uv run pytest -q tests/integration/test_catalog_categories_channels.py tests/integration/test_catalog_cleanup_role_channels.py`

## Step 4: Pin the "not retried" test `[inline: coordinator forbids mk-exec]`

File: `tests/unit/test_fetchers_perunio.py`.

- `test_fetch_timeout_that_cannot_keep_its_paid_file_is_not_retried` asserts only `is not FetchReason.TIMEOUT`.
- Assert `result.reason is FetchReason.OK` and `len(port.asked) == 1`.
- Run: `uv run pytest -q tests/unit/test_fetchers_perunio.py`

## Not in this plan

- Owner decision: the buyer DNI hash in the gap marker (#121, `pipeline/route.py`), and the host check of old
  `UNROUTED_BUYER` issues and `gaps` rows that goes with it.
- Noted by the #115 review, not findings to fix now: `cat_create`/`cat_similar` use the current search text (the next
  question shows it); `supcat` and the `cus_*` steps update records under the add right (no area has add without
  edit).
