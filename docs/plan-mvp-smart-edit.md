# Plan: MVP phase 9y · smart-edit

Roadmap: `docs/plan-mvp.md`, row 9y (widened by D214). Branch `feat/smart-edit`, from `feat/portal-guide` (it holds
9t6's D213 buyer match). 9t4 `portal-guide` stays paused at its step 19; 9t7 and 9t8 come after this phase (D214).

What the owner saw in live #58 to #62 (2026-11-25 to 2026-11-28):

- `⚠️ Revisa` names the doubtful fields without their values, so the sender cannot tell what was read.
- [✏️ Corregir] answers with a free-text prompt (`campo=valor`, one per line) and no way to pick a field.
- A field the sender already confirmed, BR-R04's buyer included, stays in `⚠️ Revisa`: no confirmation is recorded
  apart from an edit (source `user`) or an XML (source `xml`).
- A correction re-enters `ROUTING`, and validation starts a new fetch round. The next mailbox wait counts as a first
  wait again and reposts BR-F13. While the edit prompt waits for text, BR-F13's buttons stay live, so two prompts are
  open at once.
- Live #62's buyer was `owner.ruc`, its `CLIENTE:` name almost exactly the padrón's, and BR-R04 still asked.

Decision this plan proposes (step 1):

- **D215 Fields are asked one by one** (implements D214's 9y part; amends D189, D213, BR-E09).
  1. **The summary.** `⚠️ Revisa` lists each doubtful field with its value read (`total 45.50`). The summary's
     buttons are one `✏️ {field}` button per doubtful field, then [✏️ Corregir] and [✖️ Anular]. With more than
     three buttons, WhatsApp shows them as a list. The D189 condition is unchanged: no buttons when no required field
     was printed.
  2. **[✏️ Corregir].** It sends a field picker: the askable fields (`REQUIRED` plus `num_doc_adq`), the doubtful
     ones first.
  3. **A field button.** A `✏️ {field}` press, from the summary or the picker, sends BR-E09. BR-E09 asks only that
     field, with the likely values as buttons: the value read first, then for `num_doc_adq` the own RUCs
     (`owner.ruc`, `work.ruc`) not yet offered, and for `tipo` the other supported tipo. It pins that field as the
     profile's edit target.
  4. **The answer.** A value press, or a typed text without `=` while a field is pinned, is checked by the same
     validator as `campo=valor`.
     - A bad answer replies with the validator's error and keeps the pin.
     - An answer equal to the stored value confirms the field: it is saved as the sender's (source `user`,
       confidence 1.0, no flag) and answered with one line. Routing does not run again, and no summary is
       reposted.
     - A different value is an edit, as today: re-route, then the summary is reposted.
  5. **BR-R04 [Sí].** It confirms `num_doc_adq` and `tipo_doc_adq` in the same way.
  6. **BR-F13.** It goes out once per invoice: a later fetch round does not resend it. Its buttons answer BR-S02
     while a field is pinned, and work again once the answer is in.
  7. **The own buyer.** An inferred buyer (D213) that is `owner.ruc`, with a name ratio of 0.9 or more, is stored
     with source `padron`. Its confidence is the ratio and its flag stays `inferred`. `ℹ️ Deducido` still lists it,
     and BR-R04 does not ask, because only an `ocr` or `pdf` inferred buyer is doubtful (D214).
  8. **BR-E09's spec row** becomes this field prompt, with no state change. R-2.4 no longer sends a doubtful field
     to `CONFIRMING`: it goes on with the summary's `⚠️ Revisa` (D80, D126, D189).

Out of scope: better OCR (9t7), unknown portals (9t8), Telegram reply keyboards or text prefill (neither channel can
preload a typed answer, so the value read is a button), editing `igv` or the buyer's name.

## Step 1: D215 and spec rows `[inline: spec text, owner decisions and user-facing copy]`

Files: `specs/05-open-questions.md`, `specs/02-requirements.md`, `specs/06-business-rules.md`,
`src/invoicebot/rules/messages_es.py`, `src/invoicebot/rules/catalog.py`.

- `specs/05-open-questions.md`: add a D215 row after D214 with the decision above. Add "(amended by D215)" after the
  titles of D189 and D213.
- `specs/02-requirements.md`:
  - R-2.4 outcomes (line 75): "any other failed check, or a required field below `review_threshold`, is listed with
    its value in the summary's `⚠️ Revisa` and the invoice goes on (D80, D215)". `CONFIRMING` stays only for
    D126's cases.
  - R-3.4 and R-3.5: the per-field buttons, the picker, BR-E09's one-field answer, and confirming by an unchanged
    value (D215).
- `specs/06-business-rules.md`:
  - BR-E09 row. Condition: "A field button was pressed (D215)". State: `—`. Text:
    `✏️ Comprobante #{id}: leí {field_desc} {value}. Si está bien, toca ✅; si no, escríbeme el valor correcto.`
    with the likely values as buttons. Add a sub-row `BR-E09_ok`: `✅ Listo, queda confirmado: {fields_desc}.`
  - BR-R04 condition: also "not an own buyer matched at ≥ 0.9 (D215)".
  - Summary line 7: `⚠️ Revisa: {fields_values_desc}`. Rewrite the buttons paragraph for the field buttons, and
    line 111's BR-F13 sentence to "once per invoice (D215)".
- `rules/messages_es.py`:
  - `MESSAGES["BR-E09"]` and `MESSAGES["BR-E09_ok"]` copied verbatim from spec 06.
  - `FIELD_PICK = "✏️ Comprobante #{id}: ¿qué dato corrijo?"` and `BUTTON_ASK = "✏️ {field}"`, as non-spec constants
    with `#:` comments.
- `rules/catalog.py`: BR-E09's state becomes the catalog's no-change marker (check how BR-F16 writes it).

Test: `uv run pytest -q tests/unit/test_rules_parity.py tests/unit/test_messages_es.py` and
`npx prettier --check specs/05-open-questions.md specs/02-requirements.md specs/06-business-rules.md`.

## Step 2: an own buyer matched at 0.9 routes silently `[worker]`

Files: `src/invoicebot/extract/buyer_match.py`, `src/invoicebot/pipeline/extract.py`,
`tests/unit/test_extract_buyer_match.py`, `tests/integration/test_pipeline_route.py`.

- `buyer_match.py`:
  - `_is_match` returns the name ratio (`float | None`: None when it is below `MIN_BUYER_NAME_RATIO` or the name is
    too short), not a bool.
  - Add `MIN_OWN_BUYER_NAME_RATIO = 0.9` (D215).
  - `match_buyer(reading, names_by_ruc, own_ruc)` takes the owner's RUC. When the single match is `own_ruc` and its
    ratio is ≥ `MIN_OWN_BUYER_NAME_RATIO`, `num_doc_adq` and `tipo_doc_adq` get source `"padron"` and the ratio as
    confidence, flag `"inferred"`. Any other match is unchanged.
  - Update the docstrings (D215).
- `pipeline/extract.py` `_with_buyer_match`: pass `inputs.cfg.owner.ruc` (or the field that already holds it in
  `ExtractInputs`; add an `owner_ruc` field only if none exists).
- Unit tests (`D215`):
  - (a) Own RUC, ratio 0.95: source `padron`, confidence 0.95, flag `inferred`.
  - (b) Own RUC, ratio 0.8: source `ocr` as before.
  - (c) Work RUC, ratio 0.95: source `ocr`.
  - (d) The existing D213 cases still pass.
- Route tests (`D215`):
  - (e) A `padron` inferred `owner.ruc` buyer routes to the summary without BR-R04.
  - (f) `test_inferred_ocr_buyer_asks_confirmation_at_high_confidence` still asks.

Test: `uv run pytest -q tests/unit/test_extract_buyer_match.py tests/integration/test_pipeline_route.py`.

## Step 3: `⚠️ Revisa` shows each field's value `[worker]`

Files: `src/invoicebot/rules/messages_es.py`, `src/invoicebot/pipeline/summary.py`, `tests/unit/test_summary.py`,
`tests/unit/test_messages_es.py`.

- `messages_es.py`: add `fields_values_desc(pairs: Sequence[tuple[str, str]]) -> str`. It gives `{desc} {value}` per
  pair, comma separated and joined like `fields_desc`; a missing value shows as `?`.
- `summary.py`: `SUMMARY_REVIEW` is filled with `fields_values_desc`. Each value is shown as the summary's first lines
  show it: reuse the fecha and total formatting already in `summary_text`, extracted into one private helper if it is
  inline, not a second copy.
- Tests (`D215`):
  - (a) A doubtful total reads `⚠️ Revisa: total 45.50`.
  - (b) A missing fecha shows `fecha ?`.
  - (c) The fecha is shown `dd/mm/yyyy`.
  - (d) The order is still `review_fields`' order.
  - (e) `fields_values_desc` on one and on three pairs.

Test: `uv run pytest -q tests/unit/test_summary.py tests/unit/test_messages_es.py tests/unit/test_rules_parity.py`.

## Step 4: the field prompt and the picker, as pure functions `[worker]`

Files: `src/invoicebot/pipeline/field_ask.py` (new), `tests/unit/test_field_ask.py` (new).

- Module docstring: "Builds D215's per-field buttons, picker and BR-E09 prompt; no I/O."
- `ASKABLE_FIELDS: tuple[str, ...] = (*REQUIRED, "num_doc_adq")`.
- `ASK_ACTION = "ask"`, `VALUE_ACTION = "value"`, and `ASK_MENU = 0`: an ask press's menu is fixed, and its choice is
  the field's index in `ASKABLE_FIELDS`.
- `field_buttons(invoice_id, names) -> list[Button]`: one `BUTTON_ASK` button per name, titles cut to
  `BUTTON_TITLE_MAX`, ids `button_id(invoice_id, ASK_ACTION, ASKABLE_FIELDS.index(name), ASK_MENU)`.
- `picker(invoice_id, review) -> tuple[str, list[Button]]`: `FIELD_PICK` and `field_buttons` over `ASKABLE_FIELDS`,
  the names in `review` first (in `review` order), then the rest.
- `likely_values(name, reading, own_rucs, tipos) -> list[str]`: the value read first (when present), then:
  - for `num_doc_adq`, the `own_rucs` in sorted order;
  - for `tipo`, the other `tipos`;
  - no duplicates, at most 3 values.
- `field_prompt(invoice_id, name, reading, values, menu) -> tuple[str, list[Button]]`: BR-E09's text, with
  `{value}` the value read or `?`. One `✅ {value}` button per value, ids
  `button_id(invoice_id, VALUE_ACTION, i, menu)`.
- Tests (`D215`):
  - (a) `field_buttons` ids round-trip through `parse_button_id`.
  - (b) A long title is cut to 20 characters.
  - (c) The picker puts `total`, `fecha_emision` first for that review, then the rest in `ASKABLE_FIELDS` order.
  - (d) `likely_values` for a buyer read as `work.ruc` gives `[work, owner]`.
  - (e) It gives `[read]` for `total`.
  - (f) It gives `["03", "01"]` for a tipo read `03`.
  - (g) A missing value gives only the extra values.
  - (h) `field_prompt` text and button ids.

Test: `uv run pytest -q tests/unit/test_field_ask.py`.

## Step 5: the summary carries the field buttons `[worker]`

Files: `src/invoicebot/pipeline/questions.py`, `src/invoicebot/pipeline/summary_post.py`,
`tests/unit/test_questions.py`, `tests/integration/test_pipeline_summary_post.py`.

- `questions.py` `summary_buttons(invoice_id, reading, review)`: when the D189 condition holds, return
  `field_buttons(invoice_id, review)` and then [✏️ Corregir] [✖️ Anular]. Otherwise return `[]`, as now. Update the
  docstring.
- `summary_post.py` `post_summary`: compute `review_fields(reading, cfg.extraction, today)` once (the text already
  needs it; pass the same list to `summary_text` if it accepts one, else compute it next to it) and pass it to
  `summary_buttons`.
- Tests (`D215`):
  - (a) Two doubtful fields give 4 buttons in order: field, field, Corregir, Anular.
  - (b) No doubtful field gives Corregir and Anular only.
  - (c) An XML-confirmed reading still has no buttons (the existing test).
  - (d) Integration: a posted summary with a doubtful total carries the `ask` button for `total`.

Test: `uv run pytest -q tests/unit/test_questions.py tests/integration/test_pipeline_summary_post.py`.

## Step 6: the edit pin can name a field `[worker:low]`

Files: `src/invoicebot/store/invoices.py`, `tests/integration/test_invoices_store.py`.

- `mark_editing(conn, profile_id, invoice_id, field)`: `field: str | None`. It stores
  `{EDITING_KEY: field or True}`. Update the two existing callers by passing `None`, and the docstring.
- `editing_field(conn, invoice_id) -> str | None`: the pinned field name, or None for `true` or no pin.
- Tests (`D215`):
  - (a) A pin with a field reads back that field.
  - (b) A plain pin reads None.
  - (c) Pinning another invoice clears the first one.
  - (d) `clear_editing` clears a field pin.

Test: `uv run pytest -q tests/integration/test_invoices_store.py`.

## Step 7: one home for the next menu number `[worker:low]`

Files: `src/invoicebot/pipeline/route.py`, `src/invoicebot/pipeline/questions.py`.

- Move `route._next_menu` to `questions.next_menu` (public, same body and docstring). `route.py` imports it. Step 9
  is its second caller.

Test: `uv run pytest -q tests/integration/test_pipeline_route.py tests/unit/test_questions.py`.

## Step 8: button actions get the field-ask setup; [✏️ Corregir] sends the picker `[worker]`

Files: `src/invoicebot/pipeline/actions.py`, `src/invoicebot/pipeline/intake.py`,
`src/invoicebot/pipeline/intake_config.py`, `tests/integration/test_pipeline_actions.py`.

Button actions get no config today (`handle_press(conn, msg, laptop_flows)`), and D215's picker and field prompt need
the review threshold, the owner's clock, the own RUCs and the tipos. They arrive as one setup, passed in (DIP); the
shared `Action` signature does not change.

- `actions.py`:
  - `@dataclass(frozen=True) class FieldAskSetup`: `own_rucs: frozenset[str]`, `tipos: tuple[str, ...]`,
    `extraction: Extraction`, `timezone: str`, with a docstring (D215).
  - `handle_press(conn, msg, laptop_flows, field_ask: FieldAskSetup | None)`. At dispatch it binds `field_ask` with
    `functools.partial` only into the actions that take it (today `_edit`); `ACTIONS` keeps the plain `Action` shape.
  - `_edit`: the `EXTRACT_FAILED` branch is unchanged. Otherwise it sends `picker(...)` with its buttons, the review
    from `review_fields(reading, field_ask.extraction, owner_today(...))`, or `()` when `field_ask` is None (a caller
    without config). Keep `mark_editing(..., None)`. Drop `EDIT_PROMPT` from `actions.py` and from
    `rules/messages_es.py` when nothing else uses it.
- `intake.py`: `IntakeRoles` gains `field_ask: FieldAskSetup | None = None` (docstring: None for a caller without
  config, as `NO_ROLES`); `_handle_press` passes `roles.field_ask` to `handle_press`.
- `intake_config.py`: `field_ask_setup(cfg) -> FieldAskSetup` from `cfg.owner.ruc`, `cfg.work.ruc`,
  `cfg.extraction.supported_tipos`, `cfg.extraction` and `cfg.owner.timezone`; `intake_settings` sets it.
- Other `handle_press` callers (`tests/integration/test_ops_forget.py`) pass `None`.
- Tests (`D215`):
  - (a) [Corregir] in `FETCHING_DOCS` sends the picker with the doubtful fields first. This replaces
    `test_edit_in_fetching_docs_sends_the_edit_prompt`.
  - (b) The existing BR-E01 edit tests still pass.

Test: `uv run pytest -q tests/integration/test_pipeline_actions.py tests/integration/test_intake.py tests/integration/test_ops_forget.py`.

## Step 9: a field press sends BR-E09 `[worker]`

Files: `src/invoicebot/pipeline/actions.py`, `src/invoicebot/pipeline/replies.py`,
`tests/integration/test_pipeline_actions.py`.

- `replies.py`: `ask_press_is_live(press)`: an `ASK_ACTION` press is live when its menu is `ASK_MENU` and its choice
  indexes `ASKABLE_FIELDS`; it is checked there, not against the stored choices. The state gate is unchanged.
- `actions.py`: a new `ask` action, valid in `EDITABLE - {PENDING_USER}`, bound to `field_ask` as `_edit` is. A press
  that fails `ask_press_is_live` answers BR-S02. Then:
  1. `likely_values` (`field_ask.own_rucs`, `field_ask.tipos`; empty when `field_ask` is None);
  2. a fresh menu from `questions.next_menu` (step 7);
  3. store `{"choices": values, "menu": menu}`;
  4. `mark_editing(..., field=name)`;
  5. send `field_prompt` with rule id `BR-E09`.
- Tests (`D215`):
  - (a) An ask press for `total` sends BR-E09 with `✅ <total>`, pins `total` and stores the choices.
  - (b) An ask press with choice 9 is stale (BR-S02).
  - (c) An ask press in `DONE` is stale.

Test: `uv run pytest -q tests/integration/test_pipeline_actions.py tests/integration/test_pipeline_route.py`.

## Step 10: one field's answer is checked, then confirms or edits `[worker]`

Files: `src/invoicebot/pipeline/edits.py`, `tests/integration/test_intake.py`.

- `edits.py`: split `apply_edits` so its body after target lookup is
  `apply_fields(conn, msg, invoice_id, fields: Mapping[str, str])`. `apply_edits` calls it, and its behaviour is
  unchanged.
- In `apply_fields`, when every field's value equals the stored reading's value:
  - save them as `Field(value, "user", FULL_CONFIDENCE)`;
  - `clear_editing`;
  - reply `BR-E09_ok` once, with `fields_desc` of the confirmed fields;
  - do not drop answers, change state or enqueue.
- Tests (`D215`):
  - (a) `total=<same value>` in `FETCHING_DOCS` saves source `user`, keeps the state and answers, enqueues nothing,
    and sends `BR-E09_ok`.
  - (b) `total=<new value>` re-routes as before.
  - (c) `cliente=<same RUC>` keeps `buyer_ok` and `flow`.

Test: `uv run pytest -q tests/integration/test_intake.py`.

## Step 11: a value press or a bare typed answer answers the pinned field `[worker]`

Files: `src/invoicebot/pipeline/intake.py`, `src/invoicebot/pipeline/actions.py`, `tests/integration/test_intake.py`,
`tests/integration/test_pipeline_actions.py`.

- `actions.py`: a new `value` action, valid in `EDITABLE - {PENDING_USER}`.
  - The value is `choice_at(...)`, and the field is `editing_field(...)`. No pinned field means BR-S02.
  - It goes through `_VALIDATORS` (by `parse_edits(f"{field}={value}")`), then `apply_fields`.
- `intake.py` `_store_with_overrides`: before the portal `answer`, when the text has no `=` and the edit target's pin
  is a field, parse `f"{field}={text.strip()}"`.
  - On errors, reply `error_text` and keep the pin.
  - Otherwise call `apply_fields`.
  - A text with `=` keeps today's path.
- Tests (`D215`):
  - (a) A `✅` press on a pinned total confirms it (`BR-E09_ok`).
  - (b) A typed `45,90` on a pinned total re-routes with `45.90`.
  - (c) A typed `abc` on a pinned total answers `EDIT_INVALID` and keeps the pin.
  - (d) A typed `31/02/2026` on a pinned fecha answers BR-E03.
  - (e) A value press with no pin is stale.
  - (f) A bare text with no pin still reaches the portal answer (the existing BR-F14 tests pass).

Test: `uv run pytest -q tests/integration/test_intake.py tests/integration/test_pipeline_actions.py`.

## Step 12: BR-R04 [Sí] confirms the buyer `[worker]`

Files: `src/invoicebot/pipeline/actions.py`, `tests/integration/test_pipeline_actions.py`.

- `_yes`: besides `{"buyer_ok": True}`, save the reading with `num_doc_adq` and `tipo_doc_adq` as
  `Field(value, "user", FULL_CONFIDENCE)` when present, in the same transaction.
- Tests (`D215`):
  - (a) After [Sí], both fields have source `user`, and the reposted summary has no `⚠️ Revisa` and no
    `ℹ️ Deducido` for the buyer.
  - (b) [Cambiar] leaves the fields as they were.

Test: `uv run pytest -q tests/integration/test_pipeline_actions.py`.

## Step 13: BR-F13 once per invoice, gated while a field is asked `[worker]`

Files: `src/invoicebot/pipeline/fetch.py`, `src/invoicebot/pipeline/docs_help.py`,
`tests/integration/test_pipeline_fetch.py`, `tests/integration/test_pipeline_docs_help.py`.

- `fetch.py` `_wait_notice`: in the inbox branch, return before building the text when
  `last_text(conn, invoice_id, RULE_DOCS_NEEDED)` is not None (D215). Other fetchers' waiting line is unchanged.
- `docs_help.py` `_still_asks_docs`: True when BR-F13 was sent for the invoice
  (`last_text(...) is not None`) and `editing_field(...)` is None. Otherwise it answers BR-S02 as now. Update the
  docstring: a summary reposted after BR-F13 no longer makes its buttons stale (D215).
- Tests (`D215`):
  - (a) A second fetch round's first inbox wait sends no second BR-F13.
  - (b) The first round still sends it once (the existing tests).
  - (c) [📎] after a reposted summary works.
  - (d) [📎] while `total` is pinned answers BR-S02.
  - (e) [📎] after the pinned answer is in works.

Test: `uv run pytest -q tests/integration/test_pipeline_fetch.py tests/integration/test_pipeline_docs_help.py`.

## Step 14: end-to-end conversation `[worker]`

Files: `tests/integration/test_conversation_fake.py`.

- Tests (`D215`), on the fake channel:
  - (a) A photo with a doubtful total. The summary shows `total <value>` and a `✏️ total` button. A press sends
    BR-E09, `✅` confirms it, and nothing is reposted.
  - (b) The same, typing a new total. The summary is reposted without `⚠️ Revisa`, and the outbox holds one BR-F13.
  - (c) [✏️ Corregir], then `fecha`, then a typed date. This re-routes with the new date.
- Keep `test_total_edit_reroutes_and_shows_the_new_summary` passing.

Test: `uv run pytest -q tests/integration/test_conversation_fake.py`.

## Step 15: live check `[inline: live run, needs the owner's Telegram]`

Files: `specs/spikes/ocr-harden.md` (a `smart-edit` section, aggregates only).

- Deploy the branch image to the local host and keep a rollback tag (`live-<date>-pre-smart-edit`).
- The owner sends #62's photo again:
  - check the own-buyer route without BR-R04;
  - check the values in `⚠️ Revisa`;
  - tap a field, confirm it, then correct another;
  - check that one BR-F13 is in the outbox and that its buttons answer BR-S02 only while a field is pinned.
- Record the result. Roll back if any check fails.

Test: `npx prettier --check specs/spikes/ocr-harden.md`.
