# "Volver" phase 8b: Capture's picker, "Después" and the review follow-ups (R-K46)

Roadmap: `docs/plan-erp-back-button.md`; 8a: `docs/plan-erp-back-button-capture.md`. Screens: `docs/mockups-back-button.md`,
section "Capture (invoices) and the kernel". Capture is not an ERP module: no focus trail, each button runs an existing
action. All new tests have an `R-K46` docstring. Tests in `tests/unit/` and `tests/integration/`.

## Decisions made here

- **Picker to the summary.** The picker's last button "Volver" (action `summary`, a press on the invoice) queues the
  summary again, built from the saved inputs (`SUMMARY_KEY`) and today's reading, with the buttons of an editable
  invoice. It is a new function beside `post_summary` that does not touch the `posted` mark, so the first post still
  happens once. `FieldAskSetup` gains `flows` (the flow lines need them); the handlers still hold no `Config`.
- **"Después"** is one press action, `later`, valid in every state, that replies BR-S11 ("Queda pendiente. Cuando
  quieras, sigue por donde lo dejaste.") and changes nothing. It is added to the questions that have no way out:
  BR-F13 (documents needed), BR-D07 (draft ready, only "Ya lo envié") and the bounce notices BR-D26/BR-D27.
- **Left as is, with the reason.** The captcha question is answered by typing and expires by itself (D209), so it needs
  no button. The key-failure questions (BR-K..) already carry "Anular"; BR-F14/BR-F02 carry "No sé".
- **Cap of likely values.** BR-E09 with 3 values plus "Volver" is 4 buttons, which WhatsApp sends as a list (one more
  tap). Decision: cap at 2 (`MAX_LIKELY_VALUES = 2`) so the prompt stays 3 reply buttons; a third value is still
  typed. Mock-up row added to `docs/mockups-back-button.md`; the owner can reverse it with one constant.
- **`EDIT_ACTION` has one home:** `pipeline/field_ask.py`. `actions.py` and `questions.py` import it from there;
  `questions.py` stops re-exporting it.

## Step 1: texts `[inline: copy]`

Files: `src/invoicebot/rules/messages_es.py`. `BUTTON_LATER = "Después"` next to `BUTTON_BACK`, and the `BR-S11` entry
above (check `BR-S11` is free in `MESSAGES` and in `specs/06`; take the next free id otherwise and use it below).
Test: `uv run pytest -q tests/unit/test_messages_es.py` if it exists.

## Step 2: one home for `EDIT_ACTION`, cap of 2 `[worker]`

Files: `src/invoicebot/pipeline/field_ask.py`, `src/invoicebot/pipeline/questions.py`, `src/invoicebot/pipeline/actions.py`,
`tests/unit/test_field_ask.py`. `MAX_LIKELY_VALUES = 2`. In `questions.py` replace `from ...field_ask import EDIT_ACTION as
EDIT_ACTION` by a plain import of what it uses; in `actions.py` import `EDIT_ACTION` from `field_ask`. Update the
8a test that expects 3 values (4 buttons) to the new cap. Cases:

1. `likely_values` for `num_doc_adq` with the read value and two own RUCs returns 2 values (read value first);
2. a prompt with 2 values has 3 buttons, the last "Volver" with the `edit` press id;
3. a prompt with no values has only "Volver".
   Test: `uv run pytest -q tests/unit/test_field_ask.py tests/integration/test_pipeline_actions.py -k "field or edit or ask"`.

## Step 3: Volver on BR-E09 of a failed invoice gives BR-E01 `[worker]`

Files: `tests/integration/test_pipeline_actions.py`. One test: an `EXTRACT_FAILED` invoice with required fields still
missing, BR-E09 asked for one field, the `edit` press (Volver) queues BR-E01's text listing read and missing fields with
`unreadable_buttons`. Use the file's existing helpers for a failed invoice and a BR-E09 ask.
Test: `uv run pytest -q tests/integration/test_pipeline_actions.py -k "volver or unreadable"`.

## Step 4: the summary again `[worker]`

Files: `src/invoicebot/pipeline/summary_post.py`, `tests/integration/test_pipeline_summary_post.py` (or the file that
tests `post_summary`; find it with grep). Split the body of `post_summary` after the `posted` check into
`async def summary_message(conn, invoice_id, saved, *, flows, extraction, timezone, found_lines=())` returning the
rule id, text and buttons; `post_summary` calls it with `cfg.flows`, `cfg.extraction`, `cfg.owner.timezone` (behaviour
unchanged). Add `async def repost_summary(conn, invoice_id, *, flows, extraction, timezone) -> bool` that locks the
invoice, reads `SUMMARY_KEY`, returns False when no inputs were saved, else queues the same message and does NOT set
`posted`. Cases:

1. after `post_summary`, `repost_summary` queues a second message with the same text and buttons;
2. `repost_summary` before any `save_summary_inputs` queues nothing and returns False;
3. `repost_summary` never changes the `posted` mark (a later `post_summary` on an unposted invoice still posts).
   Test: the file above.

## Step 5: the picker's "Volver" `[worker]`

Files: `src/invoicebot/pipeline/field_ask.py`, `src/invoicebot/pipeline/actions.py`, `src/invoicebot/pipeline/intake_config.py`,
`tests/integration/test_pipeline_actions.py`. `SUMMARY_ACTION = "summary"` in `field_ask.py`; `picker` appends
`Button(id=button_id(invoice_id, SUMMARY_ACTION), title=BUTTON_BACK)`. `FieldAskSetup.flows: Mapping[str, Flow]`, set
from `cfg.flows` in `field_ask_setup` (and in the test's own `FieldAskSetup(...)`). `_summary` action (valid in
`EDITABLE - {PENDING_USER}`, like `edit`; add to `VALID_STATES` and `ASKED_RULES` is not needed: it answers any
message, as `ASK_ACTION` does) calls `repost_summary`; with no saved inputs or no setup it answers the picker's own
text again (no dead button). Cases:

1. the picker's last button is "Volver" with the `summary` press id, and the picker has at most 10 buttons;
2. pressing it queues the summary again with the field buttons of an editable invoice;
3. pressing it on an invoice with no saved summary re-sends the picker;
4. pressing it on a DONE invoice gets BR-S02.
   Test: `uv run pytest -q tests/integration/test_pipeline_actions.py tests/unit/test_field_ask.py -k "summary or picker"`.

## Step 6: "Después" `[worker]`

Files: `src/invoicebot/pipeline/actions.py`, `src/invoicebot/pipeline/questions.py`, `src/invoicebot/pipeline/deliver.py`,
`src/invoicebot/pipeline/bounce_watch.py`, `tests/integration/test_pipeline_actions.py`. `LATER_ACTION = "later"` and
`later_button(invoice_id)` in `questions.py` (title `BUTTON_LATER`). `VALID_STATES[LATER_ACTION] = ALL_STATES`; the
action queues `MESSAGES["BR-S11"]` for the sender and changes nothing (add it to `KEEPS_PIN_ACTIONS`, so a pending
[Editar] survives). Append `later_button` last to `docs_needed_buttons` (BR-F13), to the BR-D07 draft reply
(`_draft_reply` returns a list of two buttons; fix its caller) and to the bounce buttons. Cases:

1. `docs_needed_buttons` ends with "Después" with or without the portal offer;
2. the BR-D07 draft reply and the bounce notices carry "Ya lo envié" then "Después";
3. a `later` press in FETCHING_DOCS, BATCHED and DONE queues BR-S11 and leaves the state unchanged;
4. a `later` press keeps a pending [Editar] pin.
   Test: `uv run pytest -q tests/integration/test_pipeline_actions.py tests/unit/test_questions.py` plus the tests of
   `deliver` and `bounce_watch` that assert those buttons (grep `BUTTON_SENT` in `tests/`); update their expectations.

## Finish

Own tests above, then `uv run ruff check src tests scripts migrations && uv run ruff format --check src tests scripts
migrations`, `uv run mypy src`, `uv run lint-imports`. `specs/erp/mvp0/spec.md` R-K46: replace the "not built yet"
clause by the picker's "Volver" to the summary and "Después" on BR-F13, BR-D07 and the bounce notices; name the BR-E09
failed-invoice case (Step 3). `docs/plan-erp-back-button.md` phase 8 row: "8a, 8b done". Add the mock-up rows to
`docs/mockups-back-button.md` (picker Volver, "Después", cap of 2).
