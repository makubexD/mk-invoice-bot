# Plan: 9t22 `ops-tidy`

Roadmap: `docs/plan-mvp.md`, row 9t22. Branch: `feat/ops-tidy`. Decision: D228 (step 1).

From the 2026-11-29 roadmap audit (carry-overs of the `review-ui` live check and review, the `portal-guide`,
`portal-url` and `whatsapp` reviews and `widen-b-fetch`): ops and owner tidy-ups, all offline. Paths are under
`src/invoicebot/` unless they start with `tests/`, `config/`, `scripts/` or `specs/`.

1. [Enviar] takes about 50 s to BR-D10 and the log gives only the `deliver` step's total. Every Graph user
   (`GraphDrive`, `GraphMailer`, `GraphMailbox`, `_GraphBounceReader`) shares `app._runtime`'s plain `http` client
   with Telegram, WhatsApp, Google and SUNAT, and no client has event hooks.
2. A Telegram press whose callback `message` has no `reply_markup` still settles (`channels/telegram/parse._url_rows`
   gives `[]`), so the edit sends an empty keyboard; a second racing press gets Telegram's 400 "message is not
   modified", logged as a WARNING (`api/telegram_webhook._settle_keyboard`).
3. The ack and the keyboard edit each get their own 5 s `asyncio.timeout` (`ANSWER_TIMEOUT_SECONDS`), one after the
   other in the webhook request.
4. `pipeline/review.remove_review_files` fails the deliver job when `mail/<id>` is a symlink.
5. `retrieval.captcha.ask_user_timeout_s` allows up to 900 s; PEBSA's captcha lives 180–240 s and no portal records
   its captcha's life.
6. `pipeline/fetch._commit_run` sets `committed = True` inside the transaction block, before the COMMIT runs, so a
   failed COMMIT leaves `out_dir`.
7. The asked captcha PNG has no `\x89PNG` check (`fetchers/portal._asked_result` treats it as kind `pdf`).
8. A cancel or a forget leaves `captchas/<id>/` on disk (`store/forget.py` and `pipeline/captcha.py` carry
   `shortcut:` comments saying so).
9. `config/checks._portal_problems` never renders a portal's `pick` or `calendar` fields, so a bad template fails
   every fetch as `technical` instead of failing the config load.
10. A redelivered `portal_check` job (`pipeline/portal_check._record`) overwrites, through
    `store/portal_candidates.save`'s upsert, a correction the sender typed meanwhile and sends a second BR-F14.
11. Nothing proves `app._portal_handlers` gives the check handler the probe's guarded client.
12. A WhatsApp media id is checked against its pattern only at download (`channels/whatsapp/media.py`), so a bad id
    is retried five times and ends BR-S03; Telegram drops it at parse (`_is_file_id`). The pattern is defined twice
    (`media.MEDIA_ID_PATTERN`, `client._MEDIA_ID_PATTERN`).

Defaults taken without the owner (D228 records them; change them in review):

- (1) Graph gets its own `httpx.AsyncClient` (same timeout) with a timing hook; each response logs `graph call` with
  `method`, `host`, `path` (template), `status`, `duration_ms`. The path template drops the query, keeps the API version
  (`v1.0`, `beta`) and segments of ASCII letters only, and replaces every other segment with `{id}`; a host other than
  `graph.microsoft.com` (upload sessions) logs `path` as `-` and at DEBUG; Graph calls log at INFO. Skipping what a
  reviewed re-run does not need waits for those numbers from a live run.
- (2) No `reply_markup` (or no `inline_keyboard`) on the pressed message: nothing to settle. A `TelegramError` whose
  description contains `message is not modified` logs at DEBUG.
- (3) One deadline of `ANSWER_TIMEOUT_SECONDS` for all acks and edits of a request (`asyncio.timeout_at`); what is
  left when it passes is skipped with one WARNING.
- (4) A symlinked `mail/<id>` is unlinked, never followed; its target is untouched.
- (5) New optional `PortalCaptcha.life_s` (`ge=30`); a portal whose `life_s` is below `ask_user_timeout_s` is a
  blocking config problem. `config/portals/pebsa.yaml` sets `life_s: 180`.
- (8) The daily housekeeping sweeps `captchas/` as it sweeps `tmp/` (terminal or unknown invoices, cancelled
  included); forget removes `captchas/<id>` with the other derived paths.
- (9) The render check lives with the renderer (`fetchers/browser/form.py`, since `config` is a leaf) and runs from
  `runtime_config` (startup and reload) and `scripts/check_config.py`.
- (10) `_record` writes nothing when the invoice already has a portal candidate row: either the sender corrected it
  or an earlier run of the check already offered one. A duplicate job still costs one probe.
- (12) `channels/whatsapp/parse._media_fields` drops an attachment whose id fails `media.MEDIA_ID_PATTERN`, the one
  home of the pattern.

Not in this phase: a review document row that ends `dead` keeps `mail/<id>/` while its invoice is not terminal, on
purpose (`/revisar` re-posts it from those files); the probe holding the only worker for 20 s; a redirect after the
captcha replay; the BR-F19 and `ask_user_tries` messages.

## Step 1: D228 and the spec lines `[inline: spec and decision text]`

Files: `specs/05-open-questions.md`.

- D228 row after D227 with items 1–12 and the defaults above; it amends D192 (10), D195 (2, 3) and D209 (5, 7, 8).
  Each amended row gets `(amended by D228)` after its title.

Test: `uv run pytest -q tests/unit/test_rules_parity.py`

## Step 2: Graph call timing hook `[worker]`

Files: `src/invoicebot/net/graph_timing.py` (new), `tests/unit/test_net_graph_timing.py` (new).

- Module docstring: logs each outbound Graph call's duration, no ids or tokens (D228).
- `GRAPH_HOST = "graph.microsoft.com"`. `path_template(path: str) -> str` per default (1): split on `/`, keep empty
  segments, `v1.0`, `beta` and segments of ASCII letters only, replace any other segment with `{id}`; the query is not
  part of `path` (callers pass `request.url.path`).
- `timing_hooks() -> dict[str, list[Callable[..., Awaitable[None]]]]` returning `{"request": [_start],
"response": [_log]}`: `_start` stores `time.perf_counter()` in `request.extensions["graph_started"]`; `_log` reads
  it from `response.request.extensions` and logs `graph call` with `extra={"method", "host", "path", "status",
"duration_ms"}`: INFO for `GRAPH_HOST`, DEBUG with `path` `-` for any other host.
- Tests (docstrings start with `D228:`), with an `httpx.AsyncClient(event_hooks=timing_hooks(),
transport=httpx.MockTransport(...))` and `caplog`:
  - `path_template("/v1.0/me/drive/items/01ABCDEF2GHIJ/children")` is `/v1.0/me/drive/items/{id}/children`.
  - `path_template("/v1.0/me/drive/root:/Facturas/2026:/children")` is `/v1.0/me/drive/{id}/Facturas/{id}/children`.
  - `path_template("/v1.0/me/sendMail")` is unchanged.
  - A GET to `https://graph.microsoft.com/v1.0/me/drive/items/01X9?select=id` answering 201 logs one INFO record
    with method `GET`, host `graph.microsoft.com`, path `/v1.0/me/drive/items/{id}`, status 201, an int
    `duration_ms` ≥ 0, and no `select=` and no `01X9` anywhere in the record.
  - A PUT to `https://api.onedrive.com/up/abc` logs one DEBUG record with path `-`.

Test: `uv run pytest -q tests/unit/test_net_graph_timing.py`

## Step 3: Graph users get the timed client `[worker]`

Files: `src/invoicebot/app.py`, `tests/unit/test_app.py`.

- In `_runtime`, next to `http`, open `httpx.AsyncClient(timeout=HTTP_TIMEOUT_S, event_hooks=timing_hooks()) as
graph_http` and pass it, instead of `http`, to every `GraphDrive`, `GraphMailer`, `GraphMailbox` and
  `_bounce_readers` construction; follow the existing parameter threading (no global). Telegram, WhatsApp, Google,
  SUNAT and padrón keep `http`.
- Test (docstring `D228:`): the existing wiring tests in `tests/unit/test_app.py` pass; add one asserting that the
  helper that builds the Graph sinks (whichever function in `app.py` constructs `GraphDrive`/`GraphMailer`) hands
  them the client it is given, with a sentinel client. If no such seam exists without restructuring, stop and say so.

Test: `uv run pytest -q tests/unit/test_app.py tests/unit/test_app_wiring.py`

## Step 4: a press on a message without buttons settles nothing `[worker]`

Files: `src/invoicebot/channels/telegram/parse.py`, `tests/unit/test_telegram_parse.py`.

- The callback branch adds a `SettledKeyboard` only when the pressed `message` has a `reply_markup` with an
  `inline_keyboard` list; otherwise `settled` is empty. Update the docstring (D228).
- Tests (docstrings `D195, D228:`): the existing "settles with no keyboard" case (around line 333) now expects
  `settled == []`; a message whose `reply_markup` has `inline_keyboard: []` gives `settled == []`; a message with a
  callback button and a URL button still settles to the URL row.

Test: `uv run pytest -q tests/unit/test_telegram_parse.py`

## Step 5: one deadline for ack and edit, "not modified" at DEBUG `[worker]`

Files: `src/invoicebot/api/telegram_webhook.py`, `tests/integration/test_telegram_webhook.py`.

- `receive` computes one deadline (`asyncio.get_running_loop().time() + ANSWER_TIMEOUT_SECONDS`) before the ack
  loop; `_answer_callback_query` and `_settle_keyboard` take it and use `asyncio.timeout_at(deadline)`. A
  `TimeoutError` still logs its one WARNING per call, as today.
- `_settle_keyboard`: a `TelegramError` whose description contains `message is not modified` logs
  `editMessageReplyMarkup not modified` at DEBUG; any other error keeps the WARNING. Read how `TelegramError`
  exposes the description in `channels/telegram/client.py`; do not change that module.
- Tests (docstrings `D195, D228:`):
  - The existing 400-on-edit case keeps one WARNING for a 400 with another description.
  - A 400 with description `Bad Request: message is not modified: ...` logs no WARNING and one DEBUG record.
  - An ack that takes longer than the deadline (a `MockTransport` handler that sleeps, with
    `ANSWER_TIMEOUT_SECONDS` monkeypatched to 0.05) leaves no time for the edit: the edit's request is never made
    or is cancelled, and the response is still 200.

Test: `uv run pytest -q tests/integration/test_telegram_webhook.py`

## Step 6: a symlinked review folder is unlinked `[worker]`

Files: `src/invoicebot/pipeline/review.py`, `tests/integration/test_pipeline_review.py`.

- `remove_review_files` (or its `_remove_tree`): when the path `is_symlink()`, `unlink()` it and log
  `review folder was a link` at WARNING with the invoice id; never follow it. Docstring cites D228.
- Test (docstring `D228:`): `mail/<id>` is a symlink to a directory outside `data_dir` holding a file; after the
  call the link is gone, the target directory and its file remain, and nothing raises.

Test: `uv run pytest -q tests/integration/test_pipeline_review.py`

## Step 7: a captcha's life bounds the ask timeout `[worker]`

Files: `src/invoicebot/config/models.py`, `src/invoicebot/config/checks.py`, `config/portals/pebsa.yaml`,
`tests/unit/test_config_checks.py`.

- `PortalCaptcha.life_s: int | None = Field(default=None, ge=30)`, documented as the seconds a portal's captcha
  image stays valid (D228).
- `_portal_problems` (or a new private helper it calls, under the complexity cap) adds a blocking problem with code
  `CAPTCHA_OUTLIVED` when a portal has `captcha.life_s` below `cfg.retrieval.captcha.ask_user_timeout_s`, naming the
  portal key and both values. Follow the file's existing `Problem` construction.
- `config/portals/pebsa.yaml`: `life_s: 180` under `captcha`. Check `config/example.yaml`'s
  `ask_user_timeout_s`; if it is above 180, stop and say so (do not change it).
- Tests (docstrings `D228:`): `life_s` 180 with timeout 300 gives one blocking `CAPTCHA_OUTLIVED`; 180 with timeout
  120 gives none; no `life_s` gives none; `life_s: 10` fails model validation.

Test: `uv run pytest -q tests/unit/test_config_checks.py tests/unit/test_config_models.py`

## Step 8: `committed` only after the COMMIT `[worker]`

Files: `src/invoicebot/pipeline/fetch.py`, `tests/integration/test_pipeline_fetch.py`.

- In `_commit_run`, set `committed = True` after the `async with ... conn.transaction():` block exits, not inside
  it; the early `return` for a job that is no longer current stays as is.
- Test (docstring `D228:`): make the COMMIT fail (e.g. a deferred constraint or a monkeypatched transaction exit
  that raises after `_record_run`; pick the least invasive way the file's fixtures allow) and assert `out_dir` is
  removed and the error propagates. If no way exists without mocking the database, write the test with a deferred
  constraint trigger created in the test, and drop it after.

Test: `uv run pytest -q tests/integration/test_pipeline_fetch.py`

## Step 9: the asked captcha must be a PNG `[worker]`

Files: `src/invoicebot/channels/media_limits.py`, `src/invoicebot/fetchers/portal.py`,
`tests/unit/test_fetchers_portal.py` (or `tests/integration/test_fetchers_portal.py`, whichever holds the
`_asked_result` cases).

- Make `media_limits._PNG_SIGNATURE` public as `PNG_SIGNATURE` (update its users). If `uv run lint-imports` forbids
  `fetchers` importing `channels.media_limits`, move the constant to `fetchers/base.py` next to the PDF magic check
  and import it from there in `media_limits` instead.
- `_asked_result`: a captcha file whose first 8 bytes are not the PNG signature ends the result as `technical` with
  the same shape the size check uses on failure; drop the `shortcut:` comment that the check closes.
- Tests (docstrings `D209, D228:`): a file starting `\x89PNG\r\n\x1a\n` passes as before; a file starting `%PDF-`
  ends `technical`.

Test: `uv run pytest -q tests/unit/test_fetchers_portal.py tests/unit/test_channels_media_limits.py` (use the
existing file names)

## Step 10: cancelled and forgotten invoices lose their captcha files `[worker]`

Files: `src/invoicebot/ops/housekeeping.py`, `src/invoicebot/ops/forget.py`, `tests/integration/test_ops_housekeeping.py`,
`tests/integration/test_ops_forget.py`.

- `housekeep` sweeps the captcha directory (`data_dir / <the captcha directory constant from pipeline/captcha.py>`)
  with `_remove_stale(pool, ..., "captchas")`, as it does `tmp/`, and counts it in its log like the others.
- `_plan_files` lists `data_dir / <captcha directory> / str(invoice_id)` among the derived candidates.
- Remove the `shortcut:` comments in `store/forget.py` and `pipeline/captcha.py` that this closes only if they say
  exactly this; otherwise leave them and say so.
- Tests (docstrings `D209, D228:`): a `CANCELLED` invoice's `captchas/<id>/` is removed by `housekeep`; a
  `WAITING_CAPTCHA` one's is kept; forget removes `captchas/<id>/`.

Test: `uv run pytest -q tests/integration/test_ops_housekeeping.py tests/integration/test_ops_forget.py`

## Step 11: a portal's field templates render at config load `[worker]`

Files: `src/invoicebot/fetchers/browser/form.py`, `src/invoicebot/runtime_config.py`, `scripts/check_config.py`,
`tests/unit/test_browser_form_render.py`.

- `form.py`: public `field_problems(portal: Portal) -> list[str]` renders `render_fields(portal, SAMPLE)` with a
  module constant `SAMPLE` `FetchInvoice` built from `config/example.yaml`'s synthetic values (every field
  `FetchInvoice` has, buyer document included) and returns the `ValueError` messages (empty list when it renders).
- `runtime_config`: for each active portal, a non-empty `field_problems` is a blocking problem (code
  `PORTAL_FIELDS_INVALID`, portal key and message), next to the `run_checks` ones; `scripts/check_config.py` prints
  them the same way. Use the existing `Problem` type from `config/checks`. `uv run lint-imports` must pass; if a
  contract forbids `runtime_config` importing `fetchers.browser.form`, stop and say so.
- Tests (docstrings `D228:`): every portal in `config/portals/*.yaml` gives `[]`; a portal whose `pick` names an
  unknown placeholder gives one message; one whose calendar `cell` does gives one message.

Test: `uv run pytest -q tests/unit/test_browser_form_render.py tests/unit/test_runtime_config.py`

## Step 12: a later portal check never overwrites a candidate `[worker]`

Files: `src/invoicebot/pipeline/portal_check.py`, `tests/integration/test_pipeline_portal_check.py`.

- `_record`, after the state check: when `portal_candidates.get(conn, invoice_id)` is not None, return without
  writing (D228). Update its docstring and the handler's with one sentence each.
- Tests (docstrings `D192, D228:`):
  - A check run on an invoice whose candidate row already holds a typed correction leaves the row's URL as typed
    and queues no outbox message.
  - Running the same job twice queues exactly one BR-F14.
  - The existing cases still pass.

Test: `uv run pytest -q tests/integration/test_pipeline_portal_check.py`

## Step 13: the portal check gets the probe's client `[worker]`

Files: `tests/unit/test_app.py`.

- Test (docstring `D192, D228:`): monkeypatch `invoicebot.app.make_portal_check_handler` with a recorder, call
  `_portal_handlers(pool, sentinel_client, probe_deps)` with sentinels (as the file's other `_portal_handlers` test
  does), and assert the recorder got `sentinel_client`. Check it fails if `_portal_handlers` passes another value
  (temporarily, not committed).

Test: `uv run pytest -q tests/unit/test_app.py`

## Step 14: a bad WhatsApp media id is dropped at parse `[worker]`

Files: `src/invoicebot/channels/whatsapp/parse.py`, `src/invoicebot/channels/whatsapp/client.py`,
`tests/unit/test_whatsapp_parse.py`.

- `_media_fields` returns None when the id does not `re.fullmatch(media.MEDIA_ID_PATTERN, ...)`, as Telegram's
  `_is_file_id` does. `client.py` imports `MEDIA_ID_PATTERN` from `channels/whatsapp/media.py` instead of its own
  `_MEDIA_ID_PATTERN` (if that import is circular, move the constant to a module both import and say so).
- Tests (docstrings `D228:`): an image with id `../x` and a document with id of 129 characters parse with no
  attachment, the same way a missing id does today; a valid id still parses.

Test: `uv run pytest -q tests/unit/test_whatsapp_parse.py tests/unit/test_whatsapp_client.py`

## Step 15: carry-overs marked done `[inline: roadmap text]`

Files: `docs/plan-mvp.md`.

- In the carried-over sections, mark the items this phase closed as `Done (9t22 (D228), ops-tidy 2026-11-29):`, as
  9t21 did; the `dead` review row item becomes `Known, accepted (D228):`; the Graph timing item keeps its second half
  ("skip what a reviewed re-run does not need") open for a live run.

Test: `uv run pytest -q tests/unit/test_rules_parity.py`
