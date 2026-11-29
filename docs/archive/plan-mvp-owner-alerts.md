# Plan: 9t19 `owner-alerts`

Roadmap: `docs/plan-mvp.md`, row 9t19. Branch: `feat/owner-alerts`. Decision: D225 (step 1).

Three carry-overs that leave the owner uninformed, approved by the owner on 2026-11-29 ("whatever can help the
experience and facilitate the user is more than welcome"):

1. The bounce watch (D207) ends silently on `AuthRequired`: it only logs `bounce watch blocked`, so an expired
   Microsoft login hides every later bounce. Delivery and fetch already send BR-D01's admin alert in that case.
2. A bounced mail (batch `bounced`, invoice `DONE`) is absent from `/pendientes`: `store/invoices.list_pending`
   matches only `PENDING_USER`, `MANUAL_REQUIRED`, `WAITING_FOR_USER`, or `BATCHED` with a waiting batch. Once the
   BR-D26/BR-D27 message scrolls away, the owner cannot find the invoice.
3. D213's buyer match (`pipeline/extract._routing_rucs`) takes the RUCs of every routing rule, so a near misread can
   write `work.ruc` on an assistant's invoice. D220 already limits BR-E09 to the sender's flows
   (`intake_config._own_rucs_of`).

Not in this phase: a [Reintentar] resend for a bounced mail (9x `inbox-match`).

## Step 1: D225 and the spec lines `[inline: spec and decision text]`

Files: `specs/05-open-questions.md`, `specs/06-business-rules.md`, `specs/02-requirements.md`.

- D225 row after D224: (a) an `AuthRequired` in the `bounce_check` job sends BR-D01's admin alert (`BR-D01_admin`,
  provider `microsoft`, the watch's account) once, as the watch ends; the batch and invoice are untouched, as
  before; (b) `/pendientes` lists an invoice whose batch is `bounced`, with no `remind_days` wait, on the line
  `#{id} · {issuer} · el correo rebotó; reenvíalo y toca [Ya lo envié]`; (c) D213's buyer match uses only the RUCs
  of the routing rules of the sender's flows (as D220 for BR-E09); a sender with no flows matches none.
- BR-D01's trigger cell names the bounce watch too (D225). S11.4 (or the `/pendientes` requirement) gains the bounced
  line. D213's row gets "(narrowed by D225)".

Test: `uv run pytest -q tests/unit/test_rules_parity.py`

## Step 2: the bounce watch alerts the owner on an expired login `[worker]`

Files: `src/invoicebot/pipeline/bounce_watch.py`, `tests/integration/test_pipeline_bounce_watch.py`.

- In `make_bounce_check_handler.handle`, the `except AuthRequired` branch still logs and ends the watch, and in one
  transaction calls `pipeline.outgoing.queue_admin_alert(conn, cfg.profiles, RULE_AUTH_ADMIN,
MESSAGES[RULE_AUTH_ADMIN].format(provider=MICROSOFT, account=<the watch's account>))` (`RULE_AUTH_ADMIN`,
  `MICROSOFT` from `pipeline.pending_auth`). The docstring says the owner is told (D225).
- Cases: (1) `AuthRequired` from `find_bounce` → one outbox row per admin profile with the BR-D01_admin text naming
  `microsoft` and the account, batch state still `sent`, invoice still `DONE`; (2) a `GraphError` → no outbox row (as
  today); (3) the existing blocked-watch tests keep passing.

Test: `uv run pytest -q tests/integration/test_pipeline_bounce_watch.py`

## Step 3: `list_pending` returns bounced mails `[worker]`

Files: `src/invoicebot/store/invoices.py`, `src/invoicebot/pipeline/commands.py`,
`tests/integration/test_invoices_store.py`.

- `list_pending` gains `bounced_batch_state: str`; its WHERE adds `OR (b.state = %(bounced)s)` with no
  `remind_days` condition; `PendingRow` gains `batch_bounced: bool` (true for that branch). `_pendientes` passes
  `BOUNCED_BATCH_STATE` from `store.flow_b`.
- Cases: (1) an invoice `DONE` with a `bounced` batch is listed at once, `batch_bounced` true; (2) `DONE` with a
  `sent` batch is not listed; (3) another profile's bounced invoice is not listed; (4) existing pending tests pass.

Test: `uv run pytest -q tests/integration/test_invoices_store.py -k pending`

## Step 4: the bounced `/pendientes` line `[worker]`

Files: `src/invoicebot/rules/messages_es.py`, `src/invoicebot/pipeline/commands.py`,
`tests/integration/test_commands.py`.

- `messages_es.PENDING_BOUNCED_LINE = "#{id} · {issuer} · el correo rebotó; reenvíalo y toca [Ya lo envié]"`, next to
  `PENDING_BATCH_LINE`, with the same "not a spec 06 row" comment. `_pending_line` returns it when
  `row.batch_bounced`, before the batch-prepared branch.
- Cases: (1) `/pendientes` with one bounced invoice replies with that line (id and razón social filled); (2) a bounced
  and a `PENDING_USER` invoice both appear, each with its own line; (3) existing `/pendientes` tests pass.

Test: `uv run pytest -q tests/integration/test_commands.py -k pendientes`

## Step 5: the D213 buyer match uses only the sender's flows `[worker]`

Files: `src/invoicebot/pipeline/extract.py`, `src/invoicebot/app.py`, `tests/integration/conftest.py`,
`tests/integration/test_pipeline_extract.py`.

- `ExtractInputs` gains `flows_by_profile: Mapping[str, frozenset[str]]`, built in `app.py` from `cfg.profiles`
  (`{pid: frozenset(p.flows)}`). `_routing_rucs(routing, flows)` keeps only rules whose `flow` is in `flows`; the
  handler passes `inputs.flows_by_profile.get(invoice.profile_id, frozenset())`. Update every `ExtractInputs(...)`
  constructor (`grep -rn "ExtractInputs(" src tests`).
- Cases: (1) a near-misread buyer RUC of `work.ruc` on a profile whose flows do not route `work.ruc` is NOT matched
  (stays as read, no `inferred`); (2) the same reading on a profile whose flow routes `work.ruc` is matched as
  today; (3) a profile with no flows matches nothing.

Test: `uv run pytest -q tests/integration/test_pipeline_extract.py -k buyer`
