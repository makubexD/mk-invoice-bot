# Plan: MVP phase 9t11 · smart-edit-leftovers

Roadmap: `docs/plan-mvp.md`, new row 9t11 (D220). Branch `feat/smart-edit-leftovers`, from `main`. Offline work only: no
live run is needed. 9t5 `sunat-api` stays parked.

The 9y `smart-edit` finish review left four findings unfixed (project memory, 2026-11-28). This phase fixes them.

1. **A value press on a parked invoice is stale.** `pipeline/actions.py` `VALID_STATES[VALUE_ACTION]` is
   `EDITABLE - {PENDING_USER}` and `ASKED_RULES` has no entry for it, so `replies.resolve_reply` answers BR-S02 for a
   [✅ {value}] press once the invoice is parked, while the same value typed goes through `edits.apply_fields`, whose
   `_editable_state` unparks first (D94). Fix: a value press is valid on `PENDING_USER` too; `_value` already sends
   BR-S02 when no field is pinned or the choice is from another menu, and `answer_field` unparks like a typed answer.
2. **`InboundMessage.text` has no length cap.** Only the webhook body is capped (`api/intake_route.MAX_BODY_BYTES`, 1
   MiB). Fix: `INBOUND_TEXT_MAX_CHARS = 4096` (both channels' own text limit) in `channels/base.py`, a `max_length` on
   the field, and each adapter drops a longer message as malformed before it builds one.
3. **BR-R04 [Sí] confirms `tipo_doc_adq` unseen.** The BR-R04 text shows only `{num_doc_adq}`, but
   `actions._confirm_buyer_fields` saves both buyer fields as `user`. Fix: [Sí] confirms `num_doc_adq`, and
   `tipo_doc_adq` only when it is the type that number has (`6` for a valid RUC, `1` for eight digits).
4. **Own RUCs are offered to every profile.** `intake_config.field_ask_setup` gives every sender `owner.ruc` and
   `work.ruc` as BR-E09 values for `documento del cliente`, so a profile without `work_microsoft` sees the employer's
   RUC. Fix: per profile, the own RUCs that the routing rules of that profile's flows name.

## Decision (D220, to add in step 1)

**The 9y review follow-ups** (smart-edit-leftovers plan, 9t11, 2026-11-28; amends D215). A BR-E09 value press on a
parked invoice resumes it as the typed answer does (D94). A channel message's text is at most 4096 characters; a longer
one is dropped as malformed. BR-R04 [Sí] confirms the buyer number it showed, and the buyer document type only when that
number has that type. BR-E09 offers for `documento del cliente` only the own RUCs (`owner.ruc`, `work.ruc`) that a
routing rule of one of the sender's flows names.

## Step 1: D220, spec rows and roadmap row `[inline: spec text]`

Files: `specs/05-open-questions.md`, `specs/06-business-rules.md`, `docs/plan-mvp.md`.

- `specs/05-open-questions.md`: a D220 row after D219 with the decision above; "(amended by D220)" added after D215's
  title, next to its "(amended by D216)".
- `specs/06-business-rules.md`: BR-E09's condition column, "then for `documento del cliente` the owner's and work RUCs"
  becomes "then for `documento del cliente` the own RUCs of the sender's flows (D220)", and "A value press" becomes "A
  value press (on a parked invoice too, D94, D220)"; line 45's "(BR-E09, BR-R04 [Sí])" becomes "(BR-E09, BR-R04 [Sí] for
  the RUC it showed and its matching document type, D220)".
- `docs/plan-mvp.md`: a 9t11 row after 9t8: `smart-edit-leftovers` (2026-11-28; plan:
  `docs/plan-mvp-smart-edit-leftovers.md`, D220), outcome "the 9y review follow-ups: a value press resumes a parked
  invoice, a channel text is capped at 4096 characters, BR-R04 [Sí] confirms only what it showed, each sender is offered
  only their own flows' RUCs", in the same column layout as the 9t8 row.

Test: `git diff --stat` shows only these three files, and `grep -c D220 specs/05-open-questions.md` is at least 1.

## Step 2: a value press resumes a parked invoice `[worker]`

Files: `src/invoicebot/pipeline/actions.py`, `tests/integration/test_pipeline_actions.py`.

- `VALID_STATES[VALUE_ACTION]` becomes `EDITABLE`. The comment above the three `EDITABLE - {PENDING_USER}` lines keeps
  saying it for `EDIT_ACTION` and `ASK_ACTION`; add one line for `VALUE_ACTION`:
  `# A value press answers the pinned field and unparks through apply_fields, as a typed answer does (D94, D220).`
- `_value`'s docstring adds: "On a `PENDING_USER` invoice :func:`answer_field` unparks it first (D94, D220)."
- Tests, next to `test_value_press_with_no_pin_is_stale`, each with the `_park` helper (waiting state `CONFIRMING`,
  waiting rule `BR-R04`) after pinning, with docstrings starting `D220, D94:`:
  - `test_value_press_on_a_parked_invoice_confirms_the_stored_value`: a CONFIRMING invoice with a reading whose `total`
    is `10.00` at confidence 0.1, `field_choices` `["10.00"]`, `field_menu` 3, `total` pinned, then parked; a value
    press with choice 0, menu 3 → the invoice row is `(CONFIRMING, "BR-R04")`, `"editing"` is not in its flow data, the
    texts' rule ids are `["BR-E09_ok"]`.
  - `test_value_press_on_a_parked_invoice_with_another_value_routes_again`: the same, with `field_choices`
    `["10.00", "12.00"]` and choice 1 → the invoice state is `ROUTING`, its jobs include one `route` job, and the stored
    reading's `total` is `12.00` with source `user`.
  - `test_value_press_on_a_parked_invoice_with_no_pin_is_stale`: parked with `field_choices` but no pin → the row stays
    `(PENDING_USER, "BR-S08")` and the texts are exactly BR-S02 with `state_desc(PENDING_USER)`.
  - `test_value_press_on_a_parked_invoice_from_another_menu_is_stale`: pinned and parked, press menu 2 while
    `field_menu` is 3 → the row stays `(PENDING_USER, "BR-S08")`, BR-S02 only.

Test: `uv run pytest -q tests/integration/test_pipeline_actions.py`

## Step 3: channel text capped at 4096 characters `[worker]`

Files: `src/invoicebot/channels/base.py`, `src/invoicebot/channels/whatsapp/parse.py`,
`src/invoicebot/channels/telegram/parse.py`, `tests/unit/test_channels_base.py`.

- `channels/base.py`: `#: D220: the most text one channel message carries; WhatsApp and Telegram allow 4096.`
  `INBOUND_TEXT_MAX_CHARS = 4096`, and
  `InboundMessage.text: str = Field(default="", max_length=INBOUND_TEXT_MAX_CHARS)`.
- `whatsapp/parse.py` `_parse_message`: after `content` is known, a `content.text` longer than `INBOUND_TEXT_MAX_CHARS`
  returns `None` (the malformed path), before `InboundMessage(...)`.
- `telegram/parse.py`: the same check on the message's text after `_command_text(replace_unsafe_chars(...))`, returning
  `_empty()`; computed once into a local and passed as `text=`.
- Tests in `tests/unit/test_channels_base.py` (docstrings `R-1.9, D220:`):
  - `InboundMessage` with `text` of 4096 characters builds; with 4097 raises `ValidationError` (`match="4096"`).

Test: `uv run pytest -q tests/unit/test_channels_base.py`

## Step 4: adapter tests for the text cap `[worker]`

Files: `tests/unit/test_whatsapp_parse.py`, `tests/unit/test_telegram_parse.py`.

Using each file's existing payload helpers, with docstrings `R-1.9, D220:`:

- WhatsApp: a text message whose body is 4096 `a` characters parses to one message with that text; with 4097 it parses
  to no message and no unknown sender; an image whose caption is 4097 characters parses to no message.
- Telegram: a private text message of 4096 characters gives one message; of 4097, an empty `ParsedUpdate` (no messages,
  no unknown senders); a photo with a 4097-character caption, no message.

Test: `uv run pytest -q tests/unit/test_whatsapp_parse.py tests/unit/test_telegram_parse.py`

## Step 5: BR-R04 [Sí] confirms only what it showed `[worker]`

Files: `src/invoicebot/extract/validate.py`, `src/invoicebot/extract/qr_payload.py`,
`src/invoicebot/pipeline/actions.py`, `tests/unit/test_extract_validate.py`.

- Move `qr_payload._infer_buyer_type` and `DNI_LENGTH` to `extract/validate.py` as the public
  `buyer_document_type(num_doc: str) -> str | None` (same body and docstring, citing D79 and D220), next to
  `is_valid_ruc`; it returns `RUC_DOCUMENT_TYPE` from `extract/fields.py` instead of the literal `"6"`, and a new
  `DNI_DOCUMENT_TYPE = "1"` constant in `extract/fields.py` beside `RUC_DOCUMENT_TYPE` instead of `"1"`. `qr_payload`
  imports and calls it; no behavior change there.
- `actions._confirm_buyer_fields`: saves `num_doc_adq` as `user` at `FULL_CONFIDENCE` when the reading has it, and
  `tipo_doc_adq` likewise only when the reading has both and `buyer_document_type(num_doc_adq) == tipo_doc_adq`;
  otherwise `tipo_doc_adq` is left as read. `BUYER_FIELDS` goes away if nothing else uses it. Docstring: "Save the buyer
  number BR-R04 showed, and its document type when the number has that type, as `user` at full confidence (D215, D220)."
- Unit tests in `tests/unit/test_extract_validate.py`, one parametrized `test_buyer_document_type` (docstring
  `D79, D220:`): a valid RUC from `config/example.yaml`'s synthetic values (or one the file's tests already use) →
  `"6"`; an eleven-digit number with a wrong check digit → `None`; `"40000000"` → `"1"`; `"4000000"` → `None`;
  `"４０００００００"` (full-width digits) → `None`; `""` → `None`.

Test: `uv run pytest -q tests/unit/test_extract_validate.py tests/unit/test_extract_qr_payload.py`

## Step 6: BR-R04 [Sí] integration tests `[worker]`

Files: `tests/integration/test_pipeline_actions.py`.

Next to the existing [Sí] (`yes`) tests, using their helpers, each pressing [Sí] on a CONFIRMING BR-R04 invoice, with
docstrings `BR-R04, D220:`:

- reading `num_doc_adq` = a valid RUC (ocr, 0.7) and `tipo_doc_adq` `"6"` (ocr, 0.7, flag `inferred`) → both stored with
  source `user` and confidence 1.0.
- the same RUC with `tipo_doc_adq` `"1"` → `num_doc_adq` is `user` 1.0; `tipo_doc_adq` keeps value `"1"`, source `ocr`,
  confidence 0.7.
- `num_doc_adq` only → `num_doc_adq` is `user` 1.0 and the reading has no `tipo_doc_adq`.
- `tipo_doc_adq` `"6"` only (no number) → `tipo_doc_adq` keeps source `ocr`, confidence 0.7.

If an existing [Sí] test asserts that a mismatched `tipo_doc_adq` becomes `user`, it changes to the D220 behavior in
this step; no other test changes.

Test: `uv run pytest -q tests/integration/test_pipeline_actions.py -k "yes or buyer"`

## Step 7: own RUCs per profile `[worker]`

Files: `src/invoicebot/pipeline/intake_config.py`, `src/invoicebot/pipeline/actions.py`,
`tests/unit/test_intake_config.py`, `tests/integration/test_pipeline_actions.py`.

- `actions.FieldAskSetup.own_rucs` becomes `own_rucs_by_profile: Mapping[str, frozenset[str]]` (docstring: the own RUCs
  each profile's flows route, D220). `handle_press` (the `_ask` path) reads
  `field_ask.own_rucs_by_profile.get(msg.profile_id, frozenset())`.
- `intake_config.field_ask_setup` builds it: for each profile id in `cfg.profiles`, the values of
  `rule.when.get("num_doc_adq", [])` over `cfg.routing.rules` whose `rule.flow` is in that profile's `flows`, kept only
  when they are `cfg.owner.ruc` or `cfg.work.ruc`. Split into a small helper `_own_rucs_of(cfg, flows)` to stay under
  the complexity cap.
- Unit tests in `tests/unit/test_intake_config.py` (docstrings `BR-E09, D220:`), on `load_config(EXAMPLE_CONFIG)`: `yo`
  → `{owner.ruc, work.ruc}`; `asistente` (only `personal_google`) → `{owner.ruc}`; a copy of the config whose
  `asistente` has `flows: ["personal_dni"]` → `frozenset()` (the DNI is not a RUC).
- Integration: existing tests that pass `field_ask_setup(load_config(EXAMPLE_CONFIG))` with a random `_profile()` and
  expect own RUCs among the values build their `FieldAskSetup` with `own_rucs_by_profile={profile_id: ...}` instead; add
  `test_field_press_for_the_buyer_offers_only_the_senders_own_rucs` (docstring `BR-E09, D220:`): a `num_doc_adq` field
  press by a profile mapped to `{owner.ruc}` stores `field_choices` = `[read value, owner.ruc]` (no `work.ruc`), and by
  an unmapped profile, `[read value]`.

Test: `uv run pytest -q tests/unit/test_intake_config.py tests/integration/test_pipeline_actions.py`
