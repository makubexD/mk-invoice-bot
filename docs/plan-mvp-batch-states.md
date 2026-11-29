# Plan: 9t18 `batch-states`

Roadmap: `docs/plan-mvp.md`, row 9t18. Branch: `feat/batch-states`.

The `batches.state` values are named in four places (9z11 review leftover): `"sent"` is defined three times
(`importer`, `pipeline/actions`, `pipeline/deliver`), `"prepared"` three times, `"sending"` and `"failed"` in
`pipeline/deliver`, `"review"` in `pipeline/review`, `"bounced"` in `store/flow_b`. One schema fact gets one home
(CLAUDE.md, DRY): `store/flow_b.py`, which owns the `batches` table and `BatchState`. No behavior changes.

Not in this phase: the `'sent'` and `'review'` literals inside SQL text (`store/invoices.py`, `store/payments.py`,
`store/forget.py`, `store/flow_b.py`); they are part of each query and the integration tests pin them.

## Step 1: one home for the batch states `[inline: a mechanical import move across 11 modules, too small to delegate]`

Files: `src/invoicebot/store/flow_b.py`, `src/invoicebot/importer.py`, `src/invoicebot/pipeline/{actions,
bounce_watch,commands,deliver,folder_status,laptop,overrides,resume,review}.py`.

- `store/flow_b.py` defines, each with its existing comment: `PREPARED_BATCH_STATE: Literal["prepared"]`,
  `SENDING_BATCH_STATE: Literal["sending"]`, `REVIEW_BATCH_STATE: Literal["review"]`, `SENT_BATCH_STATE`,
  `FAILED_BATCH_STATE`, `BOUNCED_BATCH_STATE` (kept).
- `importer`, `pipeline/actions`, `pipeline/deliver` and `pipeline/review` drop their own definitions; every module
  imports the constants from `invoicebot.store.flow_b`, never through another pipeline module.
- `grep -rn 'BATCH_STATE\s*[:=]' src` finds definitions only in `store/flow_b.py`.

Test: `uv run pytest -q tests/unit/test_importer.py tests/integration/test_flow_b_store.py
tests/integration/test_pipeline_deliver.py tests/integration/test_pipeline_review.py
tests/integration/test_pipeline_bounce_watch.py tests/integration/test_pipeline_laptop.py
tests/integration/test_import_claims.py tests/integration/test_commands.py`
