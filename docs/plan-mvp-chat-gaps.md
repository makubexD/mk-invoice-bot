# Plan: 9t20 `chat-gaps`

Roadmap: `docs/plan-mvp.md`, row 9t20. Branch: `feat/chat-gaps`. Decision: D226 (step 2).

From the 2026-11-29 roadmap audit: places where the sender or the owner gets no answer, or the wrong one. Paths are
under `src/invoicebot/` unless they start with `tests/` or `specs/`.

1. A URL typed after BR-F07, a summary or BR-F16 hides the open BR-F15 (`queue/outbox.last_question` returns the
   newest question), so `portal_offer.answer` returns False and nothing is sent.
2. `BR-F15_unread` echoes a printed URL that `portal_check._candidates` refused, calling it "no es una dirección
   completa".
3. An invoice in `FETCHING_DOCS` cannot be restarted from chat (`commands.REPROCESS_STATES`), so a portal added while
   it waits on email is never tried. `/cancelar` already works there.
4. A press on a decided or removed portal proposal answers nothing (`teach._answer_stale_press`).
5. The last wrong captcha answer (`ask_user_tries`) moves the chain on silently (`fetch._record_result`).
6. BR-R04's [Sí] and [Cambiar] carry no menu number, so an old [Sí] after an edit confirms the newer RUC (D220 says
   "the RUC it showed").
7. A `PENDING_USER` row with no `waiting_state`: `unpark` already refuses it (SQL guard), but
   `edits._editable_state` ignores the result and `apply_fields` routes from `PENDING_USER`.
8. A value press (or typed value) that confirms the stored value on a parked invoice unparks it, but the parked
   question is not sent again.
9. [Sí] never confirms a CE (`4`) or passport (`7`) buyer: `_confirm_buyer_fields` needs `buyer_document_type`, which
   knows only `6` and `1`.

Defaults taken without the owner (D226 records them; change them in review):

- (1) only a text that `looks_like_url` falls back, and only to an open portal question (BR-F02, BR-F15, BR-F14); a
  newer `BR-F02_dont_know` ends it; a URL with no portal question ever asked stays out of scope.
- (3) `/reprocesar` only; adding a portal does not re-run waiting invoices on its own.
- (6) BR-R04 buttons sent before the deploy (no menu number) answer BR-S02.
- (7) a `PENDING_USER` row with no `waiting_state` is a broken invariant: `RuntimeError`, the transaction rolls back.
- (9) CE and passport: 1–12 ASCII letters or digits that are neither RUC- nor DNI-shaped (SUNAT catalog 06).

Not in this phase: an issuer without a RUC getting nothing after `BR-F14_checking` (unreachable today: `fetch`
hides [🔗] without a RUC and `ruc_emisor` is required; kept as a carry-over); a refused printed URL hiding a
readable strip (new carry-over); SUNAT look-alike hosts (9t21).

## Step 1: rules and texts `[inline: user-facing copy]`

Files: `specs/06-business-rules.md`, `src/invoicebot/rules/catalog.py`, `src/invoicebot/rules/messages_es.py`.

- BR-F23 row after BR-F22: trigger "The portal rejects the last answer `ask_user_tries` allows (D226)", action "Send
  BR-F23, go on with the next fetcher". Text: `🔁 No pude con el captcha tras varios intentos; sigo con otras
opciones.` BR-F20's action ends with "; the last allowed try sends BR-F23".
- `BR-S06_decided` in the BR-S06 owner-answers paragraph: `Ese enlace del RUC {ruc_emisor} ya no espera una
decisión; no cambié nada.` `BR-S06_stale` keeps the "replaced by a newer link" case.
- BR-F15's row: a URL typed while a newer non-portal message is the latest question still answers the newest open
  BR-F02, BR-F14 or BR-F15 (D226).
- BR-E09_ok's note: a parked invoice gets its question again (D226).

Test: `uv run pytest -q tests/unit/test_rules_parity.py`

## Step 2: D226 and the spec lines `[inline: spec and decision text]`

Files: `specs/05-open-questions.md`, `specs/02-requirements.md`, `specs/03-design.md`.

- D226 row after D225 with items 1–9 above and the defaults; it amends D96 (`/reprocesar` states), D192 (BR-F15
  answer), D215 and D220 (BR-E09_ok, BR-R04 [Sí]).
- `/reprocesar`'s row in 02 adds `FETCHING_DOCS` (new fetch round, `reprocess_min_interval_s` applies). 03's state
  table: `FETCHING_DOCS` → `FETCHING_DOCS` on `/reprocesar`.

Test: `uv run pytest -q tests/unit/test_rules_parity.py`

## Step 3: an edit on a parked row without a waiting state fails loudly `[worker]`

Files: `src/invoicebot/store/invoices.py`, `tests/integration/test_invoices_store.py`.

- `unpark` keeps its SQL. When the UPDATE matches no row, it reads the state: `PENDING_USER` with a NULL
  `waiting_state` raises `RuntimeError(f"invoice {invoice_id} parked without a waiting state")`; any other state
  returns False as today. Docstring cites D226.
- Cases: (1) a `CONFIRMING` row → False, unchanged; (2) `PENDING_USER` with NULL `waiting_state` →
  `pytest.raises(RuntimeError, match="parked without a waiting state")`, row unchanged; (3) a parked row → restored
  to its `waiting_state`, True. Move the `PENDING_USER` case out of the existing parametrized not-parked test into
  case 2.

Test: `uv run pytest -q tests/integration/test_invoices_store.py -k unpark`

## Step 4: a confirmed value re-sends the parked question `[worker]`

Files: `src/invoicebot/pipeline/edits.py`, `tests/integration/test_pipeline_actions.py`.

- `_editable_state` reads `get_waiting` before `unpark` and returns the parked rule id with the state (a small frozen
  dataclass or tuple). In `apply_fields`' unchanged branch, after BR-E09_ok, when the invoice was parked: call
  `outbox.requeue_last(conn, invoice_id, <parked rule id>, timedelta(0), channel=msg.channel, to=msg.profile_id)`,
  as `commands._pendientes` does.
- Cases: (1) parked with a stored BR-R04 row, a value press with the stored value → outbox texts `BR-E09_ok` then
  `BR-R04`, state `CONFIRMING`; (2) the same with no stored question row → only `BR-E09_ok` (the existing test
  stays green); (3) a typed value equal to the stored one → as case 1; (4) a changed value → today's path, no
  requeue.

Test: `uv run pytest -q tests/integration/test_pipeline_actions.py -k parked`

## Step 5: BR-R04 buttons carry a menu number `[worker]`

Files: `src/invoicebot/pipeline/questions.py`, `src/invoicebot/pipeline/route.py`, `tests/unit/test_questions.py`.

- `buyer_question(invoice_id, reading, flow, menu)` builds `button_id(invoice_id, YES_ACTION, 0, menu)` and
  `button_id(invoice_id, CHANGE_ACTION, 0, menu)`, as BR-E09's values do. The route step stores
  `choices=(num_doc_adq,)` and `menu=` the decision's menu with the question.
- Cases: (1) ids are `"{id}:yes:0:{menu}"` and `"{id}:change:0:{menu}"`; (2) the text is unchanged.

Test: `uv run pytest -q tests/unit/test_questions.py -k buyer`

## Step 6: [Sí] and [Cambiar] check the menu `[worker]`

Files: `src/invoicebot/pipeline/actions.py`, `tests/integration/test_pipeline_actions.py`.

- `_yes` and `_change` on BR-R04 resolve the press with `replies.choice_at(…, press.menu)`; None answers BR-S02.
  `_confirm_buyer_fields` confirms only when the choice equals the current `num_doc_adq`.
- Cases: (1) the current [Sí] → both buyer fields confirmed `user`; (2) an old [Sí] after an edit re-asked BR-R04 →
  BR-S02, nothing confirmed; (3) a press with no menu number (pre-deploy button) → BR-S02; (4) the current
  [Cambiar] → today's change prompt. Update the existing yes/change tests' presses to carry the choice and menu.

Test: `uv run pytest -q tests/integration/test_pipeline_actions.py -k "yes or change"`

## Step 7: `buyer_number_fits` `[worker]`

Files: `src/invoicebot/extract/validate.py`, `tests/unit/test_extract_validate.py`.

- `buyer_number_fits(tipo: str, num_doc: str) -> bool`: `6` → `is_valid_ruc`; `1` → an eight-digit DNI; `4` and
  `7` → `^[0-9A-Z]{1,12}$` and `buyer_document_type(num_doc) is None`; anything else False. `buyer_document_type`
  is unchanged (`qr_payload` uses it to guess).
- Cases: `("4", "AB1234567")` True; `("7", "X123")` True; `("4", "40000000")` False; `("7", "")` False;
  `("7", "ab12")` False; `("6", <synthetic RUC from config/example.yaml>)` True; `("1", "4000000")` False;
  `("0", "123")` False.

Test: `uv run pytest -q tests/unit/test_extract_validate.py -k fits`

## Step 8: [Sí] confirms CE and passport buyers `[worker]`

Files: `src/invoicebot/pipeline/actions.py`, `tests/integration/test_pipeline_actions.py`.

- `_confirm_buyer_fields` uses `buyer_number_fits(tipo, num)` instead of `buyer_document_type(num) == tipo`.
- Cases: (1) [Sí] with `tipo_doc_adq` `4` and `AB1234567` → both fields confirmed `user`; (2) `7` with `X123` → the
  same; (3) `6` with a DNI-shaped number → not confirmed (as today); (4) the existing RUC and DNI cases still pass.

Test: `uv run pytest -q tests/integration/test_pipeline_actions.py -k buyer_type`

## Step 9: the sender hears when captcha tries run out `[worker]`

Files: `src/invoicebot/fetchers/chain.py`, `src/invoicebot/pipeline/fetch.py`,
`tests/integration/test_pipeline_fetch.py`.

- `chain` exposes `captcha_tries_left(history, tries) -> int` (the count `_captcha_or_none` uses today, which calls
  it). In `fetch._record_result`, a `CAPTCHA_WRONG` result with no tries left queues BR-F23 to the sender with the
  invoice id, in the same transaction, before the next fetch job is enqueued.
- Cases with `ask_user_tries=2`: (1) the second wrong answer → BR-F23 queued and the next fetcher's job enqueued;
  (2) the first wrong answer → BR-F20, no BR-F23; (3) a captcha timeout → BR-F05 only.

Test: `uv run pytest -q tests/integration/test_pipeline_fetch.py -k captcha`

## Step 10: a press on a decided proposal is answered `[worker]`

Files: `src/invoicebot/pipeline/teach.py`, `tests/integration/test_pipeline_teach.py`.

- `_answer_stale_press`: when the link is None or not `proposed`, the admin who pressed gets `BR-S06_decided` with
  `ruc_emisor`; nothing changes. The docstring says so (D226).
- Cases: (1) a second [Aprobar] → only `BR-S06_decided`, link unchanged; (2) a press after the link row is deleted
  → `BR-S06_decided`; (3) a press from a non-admin → nothing (as today). `test_press_second_press_changes_nothing`
  now expects `BR-S06_decided` (spec change, D226).

Test: `uv run pytest -q tests/integration/test_pipeline_teach.py -k press`

## Step 11: `BR-F15_unread` never echoes a refused printed URL `[worker]`

Files: `src/invoicebot/pipeline/portal_check.py`, `src/invoicebot/pipeline/portal_offer.py`,
`tests/integration/test_pipeline_portal_check.py`.

- Rename `portal_offer._ask_br_f15` to `ask_write_portal` (update its callers). In `portal_check._record`, with no
  candidate and no QR: `ask_unread` only when `reading.printed_url is None`, else `ask_write_portal`.
- Cases: (1) a refused printed `http://…`, no repair, no QR → `BR-F15` with [No sé], the URL in no outbox row; (2) a
  strip only → `BR-F15_unread` as today.

Test: `uv run pytest -q tests/integration/test_pipeline_portal_check.py -k unread`

## Step 12: a typed URL answers the newest open portal question `[worker]`

Files: `src/invoicebot/queue/outbox.py`, `src/invoicebot/pipeline/portal_offer.py`,
`tests/integration/test_pipeline_portal_offer.py`.

- `outbox.last_question_among(conn, recipient, rule_ids) -> tuple[str, int] | None`: the newest outbox row to the
  recipient whose rule id is in `rule_ids`. In `portal_offer.answer`, when `last_question` is not a portal question
  and the text `looks_like_url`, look up the newest among {BR-F02, BR-F14, BR-F15, BR-F02_dont_know}; a
  `BR-F02_dont_know` or a non-open invoice returns False; otherwise the URL takes `answer`'s usual branches for that
  invoice.
- Cases: (1) BR-F15 for A, then BR-F07 for A, then a URL → BR-F14 echo for A, candidate stored, True; (2) BR-F15
  for A, then a summary for B, then a URL → BR-F14 for A; (3) BR-F15, `BR-F02_dont_know`, BR-F07, a URL → False,
  nothing queued; (4) A is `DONE` → False; (5) "hola" after BR-F07 → False.

Test: `uv run pytest -q tests/integration/test_pipeline_portal_offer.py -k typed_url`

## Step 13: `/reprocesar` restarts an invoice in `FETCHING_DOCS` `[worker]`

Files: `src/invoicebot/pipeline/commands.py`, `tests/integration/test_commands.py`.

- `REPROCESS_STATES` gains `FETCHING_DOCS`; the too-soon check covers it (`reprocess_min_interval_s`). The requeue
  sets `FETCHING_DOCS` with `expected=FETCHING_DOCS`, starts a new fetch round and enqueues the fetch step with no
  delay. A running fetch's commit is superseded (`jobs.is_superseded`), so it writes nothing.
- Cases: (1) `/reprocesar <id>` on `FETCHING_DOCS` → `REPROCESS_STARTED`, a newer `fetch_round_at`, one runnable
  fetch job; (2) again within the interval → `REPROCESS_TOO_SOON`; (3) an older fetch job committing after the
  reprocess writes no attempt; (4) `/reprocesar` with no id lists the `FETCHING_DOCS` invoice.

Test: `uv run pytest -q tests/integration/test_commands.py -k reprocesar`
