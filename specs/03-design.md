# 03 · Design

## 1. Architecture overview

```
 WhatsApp Cloud API / Telegram ──HTTPS──► Tailscale Funnel or Cloudflare quick tunnel (local host, D201) ──► app (single Python process, asyncio) ◄── Postgres
                                                      │
   ┌──────────────────────────────────────────────────┼───────────────────────────────────────────┐
   │ channels/        ← port: Channel (whatsapp, telegram), canonical in/out messages (PT-1)      │
   │ api/webhook      → verify signature → dedupe (channel, msg id) → persist → enqueue → 200     │
   │                    (Postgres down → 503, the channel retries)                                │
   │ api/             REST /api/v1 (OpenAPI) + MCP server, scoped tokens (v1.1)                   │
   │ queue/           Postgres job queue (SKIP LOCKED, lease + retry + backoff)                   │
   │ worker/          1 async worker loop; HEAVY semaphore = 1 (extract / unlock helpers)         │
   │ pipeline/        state machine per invoice (see §4)                                          │
   │ routing/         ordered rules → flow id (no menu unless unmatched, see §12)                 │
   │ rules/           business-rule catalog BR-* → state + es-PE message (spec 06)                │
   │ extract/         qr → ocr → merge → validate (+ padron); no llm_fallback yet (E3b)           │
   │ sunat/           validez API client (token cache), apiperu check                             │
   │ fetchers/        chain: qr_url → portal_registry → qr_link → email_inbox → perunio → manual  │
   │ sinks/           google_drive, google_sheets, onedrive, excel_template, mailer               │
   │ net/             outbound request guard shared by httpx and Chromium (R-5.10)                │
   │ secrets.py       age loader; per-adapter secret scoping (R-9.9, R-9.10)                      │
   │ config/          declarative YAML: flows, fetchers, sinks, routing, templates                │
   │ ops/             daily tasks (asyncio): housekeeping, retention, backups, self-checks        │
   │ store/           Postgres: messages, invoices, jobs, batches, files, outbox, events, kv      │
   │ events/          signed event webhooks to subscribers via the outbox (v1.1, empty today)     │
   │ gaps/            gap service → outbox → GitHub App (issue in ops repo) + owner chat alert    │
   └──────────────────────────────────────────────────────────────────────────────────────────────┘
         ▲ on demand only: chromium-headless-shell (Playwright), tesseract (subprocess)
```

**Pattern map:**

- **Hexagonal (ports and adapters):** channels, fetchers and sinks.
- **Chain of Responsibility:** fetchers.
- **State machine:** invoice lifecycle.
- **Strategy:** email trigger modes.
- **Registry:** portals and flows.
- **Rules engine (ordered predicates, first match):** routing.
- **Observer/outbox:** gap events fan out to a GitHub issue and an owner chat alert without blocking the pipeline.
- **Outbox:** outgoing chat messages (WhatsApp, Telegram), GitHub calls and event webhooks are persisted, then sent, so they're retry-safe.
- **Published contract (P10):** REST, MCP and events are the only way other systems (Jarvis, n8n) reach the bot. The bot never calls into them except to deliver events.

## 2. Tech stack (chosen for a 2 GB RAM host, D42)

| Concern            | Choice                                                                                                                                                                                                                                                                                                                                                                                                  | Why                                                                                                                                                                                                                                     |
| ------------------ | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- | --------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| Language           | Python 3.12, `uv`                                                                                                                                                                                                                                                                                                                                                                                       | Best OCR, QR, openpyxl and Playwright ecosystem                                                                                                                                                                                         |
| HTTP server        | FastAPI (on Starlette) + uvicorn (1 worker, `--loop uvloop`)                                                                                                                                                                                                                                                                                                                                            | Async; OpenAPI for the REST contract (R-12.1) at little extra cost                                                                                                                                                                      |
| MCP server         | Official `mcp` Python SDK, streamable HTTP, mounted in the same app (v1.1)                                                                                                                                                                                                                                                                                                                              | R-12.2; no extra process                                                                                                                                                                                                                |
| Models / config    | pydantic v2 + `pydantic-settings`, YAML                                                                                                                                                                                                                                                                                                                                                                 | Validation of config and extracted data                                                                                                                                                                                                 |
| HTTP client        | `httpx` (shared AsyncClients, HTTP/2 off, pooled)                                                                                                                                                                                                                                                                                                                                                       | Thin REST to Meta, Google, Graph and SUNAT; avoids the heavy `google-api-python-client`                                                                                                                                                 |
| DB / queue / cache | **Postgres 16** via `psycopg` 3 (async, small pool); Alembic with plain-SQL migrations                                                                                                                                                                                                                                                                                                                  | D40: safe concurrent writes, remote querying for the API, queue via `FOR UPDATE SKIP LOCKED`, `LISTEN/NOTIFY` to wake the worker                                                                                                        |
| QR                 | `zxing-cpp`, then OpenCV's built-in detector (`opencv-python-headless`)                                                                                                                                                                                                                                                                                                                                 | Cascade                                                                                                                                                                                                                                 |
| OCR                | Tesseract 5 + `spa` (apt), invoked as a subprocess                                                                                                                                                                                                                                                                                                                                                      | Memory is freed when it exits                                                                                                                                                                                                           |
| Images             | OpenCV headless; decode to grayscale, then downscale the long side to ≤ 2000 px                                                                                                                                                                                                                                                                                                                         | Bounded memory                                                                                                                                                                                                                          |
| Browser            | Playwright + `chromium-headless-shell`, one helper process per fetch, exits with it (D82)                                                                                                                                                                                                                                                                                                               | Never resident                                                                                                                                                                                                                          |
| Excel              | The mapped cells are patched inside the `.xlsx` package (stdlib `zipfile` + `lxml` on the sheet XML); every other part is copied unchanged; template SHA-256 pinned in config. `openpyxl` is not a dependency of the app or its tests                                                                                                                                                                   | A test on the owner's real template (2026-11-12) showed an openpyxl load-and-save drops its 3 drawn shapes, its custom metadata and the cached value of the total; Graph's Excel API is unsupported on personal OneDrive; R-7.4, R-7.10 |
| XML                | `lxml` with UBL 2.1 XPaths (ported from Greenter), parser with `resolve_entities=False`, `no_network=True`, `load_dtd=False`; `DOCTYPE` rejected; 2 MB cap. No signature checks in the MVP (D57)                                                                                                                                                                                                        | Fast, small; R-2.12                                                                                                                                                                                                                     |
| Auth               | Google OAuth refresh token (manual HTTP), `msal` token cache for Graph                                                                                                                                                                                                                                                                                                                                  |                                                                                                                                                                                                                                         |
| Padrón RUC         | Postgres table `padron(ruc bigint PRIMARY KEY, razon_social, estado, condicion)`, refreshed weekly by streaming the ZIP into `COPY` on a staging table, then swapping. SUNAT updates the ZIP daily; it is ~395 MB, so a weekly refresh costs ~1.6 GB/month of bandwidth, ~0.4 GB free disk (see §8); 0027 adds address columns                                                                          | Indexed lookup, ~0 app RAM                                                                                                                                                                                                              |
| LLM fallback       | Optional adapter behind an `LLMExtractor` port; thin `httpx` call to an OpenAI-compatible endpoint. Default **DeepSeek `deepseek-flash`** (accepts images, ~1,024 tokens per image), **per-flow opt-in, never flow B** (D43). **Not built** (optional, E3b)                                                                                                                                             | D24, D43, R-2.11                                                                                                                                                                                                                        |
| Secrets            | One file encrypted with `age` (the only mechanism), decrypted into memory at start; `.env` for non-secret settings only. The live database password is a file outside the repo, read through `passfile` (D148)                                                                                                                                                                                          | R-9.9                                                                                                                                                                                                                                   |
| Deploy             | Docker Compose: `app` (mem_limit 900m) + `postgres` (mem_limit 300m, `shared_buffers=64MB`); on the local MVP host (D141) a separate Compose project `invoicebot-live` (D148) behind a host tunnel (D146, D201); 1–2 GB swapfile on host. **One path (D46):** CI on `main` deploys (§15), off until a VPS (D31); the live host runs `deploy/deploy-live.sh`. Local dev uses the same Compose file (D31) |                                                                                                                                                                                                                                         |
| n8n                | **Optional** event subscriber (R-12.4)                                                                                                                                                                                                                                                                                                                                                                  | See below                                                                                                                                                                                                                               |

### Note on n8n (open question Q1)

You chose "code + n8n". On a small host, n8n (250–450 MB resident) **plus** a Chromium fetch (≈300 MB) plus OCR can exceed the budget.

**Design decision:** the Python core implements every adapter natively, through thin REST calls. n8n, like Jarvis, is an **optional event subscriber** (R-12.4): it receives the signed `invoice.delivered` event with the invoice JSON and file URLs, and can call back through the REST API.

2 GB is now the baseline host (D42), and that is still tight for n8n beside a Chromium fetch. Enable it when:

- a. n8n runs on another machine, or
- b. `memprofile.py` shows enough headroom on the bot's host during a browser job.

You keep visual customization when you want it, and the core never depends on it.

## 3. Data model (Postgres)

```
messages(channel TEXT, external_id TEXT, profile_id, kind, received_at, payload_json,
         invoice_id NULL /*the invoice this message belongs to; resolves a quoted message (R-1.5)*/,
         PRIMARY KEY (channel, external_id))                          -- idempotency (R-1.8)
invoices(id INTEGER PK, profile_id, origin_channel /*whatsapp|telegram|console*/, flow_id, state,
         natural_key TEXT UNIQUE NULL /*<profile_id>|ruc_emisor|tipo|serie|numero: unique per profile (D93)*/,
         ruc_emisor, tipo, serie, numero, fecha, moneda, base, igv, total,
         ruc_adq, razon_social, fields_json /*value+source+confidence*/,
         sunat_status_json /*estado_cp, estado_ruc, cond_domi_ruc, checked_at, rechecks (D125)*/, batch_id NULL, rule_id NULL, waiting_state NULL /*for PENDING_USER*/,
         flow_data_json /*data only this invoice's flow uses: folder ref and seq, comercio, claimed amount, reason overrides (D75)*/,
         payment_id NULL /*R-7.12, D107*/,
         waiting_rule_id NULL, fetch_round_at NULL /*start of the current fetch round*/,
         error, created_at, updated_at)
files(id PK, invoice_id, kind /*photo|pdf|xml|xlsx|captcha*/, local_path NULL,
      remote_ref NULL, sha256, size, xml_trust NULL /*post-MVP, D57*/, created_at)
jobs(id PK, invoice_id, step, run_after, attempts, crashes, lease_until, last_error) -- queue
batches(id PK, flow_id, state /*open|prepared|review|sending|sent|failed|bounced*/, opened_at, sent_at,
        email_ref /*the SMTP Message-ID of an smtp send (D207)*/)
payments(id PK, flow_id, profile_id, paid_on DATE, amount NUMERIC, created_at)   -- R-7.12; one row per reimbursement
payment_proposals(id PK, profile_id, flow_id, paid_on DATE, amount NUMERIC, sets_json,
                  state /*pending|confirmed|rejected|expired*/, created_at)      -- /pagado buttons (D107)
mail_jobs(job_id TEXT PK, invoice_id, created_at, receipt_at NULL, receipt_error NULL,
          stale_alerted_at NULL, overdue_alerted_at NULL)                      -- laptop_outlook jobs (D108, D109)
fetch_attempts(id PK, invoice_id, fetcher, portal_key, ok, reason /*enum code*/, ms, at) -- R-5.7
upload_rejections(invoice_id, media_ref, rule_id, created_at, PRIMARY KEY(invoice_id, media_ref)) -- D103
outbox(id PK, channel /*whatsapp|telegram|github|event|console*/, to /*profile id, repo or subscriber*/,
       payload_json, template NULL, state /*pending|sent|dead*/, attempts, created_at, invoice_id NULL,
       run_after, last_error NULL, sent_at NULL,
       channel_message_id NULL /*the channel's id for the sent message; a quote of it resolves its invoice (D102)*/)  -- outbox pattern; run_after drives retry backoff
gaps(fingerprint TEXT PK, kind, subject, state /*open|reported|fixed|closed|ignored*/,
     hint_url NULL, count, first_seen, last_seen, last_alert_at, issue_url NULL,
     raised_at NULL /*when count first reached the kind's threshold, D115*/,
     raised_with NULL /*digest of the portal file when the gap was raised*/)
invoice_gaps(invoice_id, fingerprint, PRIMARY KEY(invoice_id, fingerprint))
taught_links(ruc_emisor bigint PK, url, profile_id, state /*proposed|approved|rejected*/,
             approved_at NULL, at, version)                           -- R-11.4, R-10.2
portal_teach_asks(profile_id PK, ruc_emisor bigint, asked_at, after_outbox_id)   -- D276: the store an admin pressed [Enseñar el portal] for
learned_portals(ruc_emisor PK, link_version, entry, state /*trial|worked|approved|rejected*/,
                created_at, updated_at)                               -- D219
portal_proposals(id PK, profile_id, at)                        -- D275: /portal attempts per profile, pruned after a day
portal_probes(ruc_emisor, link_version, invoice_id, state, tries, outcome, report_json, updated_at) -- D193
portal_captchas(invoice_id, portal_key, form_json, image_path, answer, asked_at, expires_at) -- D209
google_signin(state_hash, account, scopes, verifier, channel, recipient, expires_at, used_at, created_at)
whatsapp_user_ids(user_id PK, profile_id UNIQUE, number NULL, linked_at)
portal_candidates(invoice_id PK FK ON DELETE CASCADE, url, updated_at) -- BR-F14's offered URL, D191
capture_drive_files(invoice_id FK ON DELETE CASCADE, kind, position, account, file_id, name, sha256, folder_id; PK invoice_id+kind+position) -- the Drive files the reader uploaded, D265
expenses_foreign_moved(capture_id PK, moved_at) -- a receipt made out to another buyer whose files Gastos moved, E-D882
pending_actions(id PK, kind, invoice_id, requested_by /*token name or profile*/,
                state /*pending|approved|rejected|expired*/, created_at, decided_at) -- R-12.8
llm_usage(id PK, invoice_id, provider, model, tokens_in, tokens_out, cost_usd, at)  -- R-2.11
ops_state(key PK, last_at)             -- last run of a daily task, last self-alert per key (D114)
kv(key PK, value, expires_at)          -- UNLOGGED; token cache; excluded from plain dumps (R-9.9)
padron(ruc bigint PK, razon_social, estado, condicion, ubigeo and the other address columns)
-- llm_usage, pending_actions, api_tokens, event_subscribers and events exist, but nothing writes them yet
api_tokens(id PK, name, token_hash, scopes text[], created_at, last_used_at, revoked_at)   -- R-12.3
event_subscribers(id PK, name, url, secret_ref, event_types text[], active)              -- R-12.4
events(id PK, type, version, invoice_id NULL, payload_json, created_at)                   -- delivered via outbox
channel_windows(channel, recipient /*profile id*/, last_inbound_at,
                PRIMARY KEY (channel, recipient))   -- WhatsApp 24 h service window (R-1.10)
```

Natural key: `"<profile_id>|ruc_emisor|tipo|serie|numero"`, with `numero` without leading zeros. It is set once confirmed.

`flow_data_json`, the `prepared` batch state and the `eml` and `manifest` file kinds arrive in a new expand-only migration in the `file-b` phase; `ops_state`, `gaps.raised_at` and `jobs.created_at` (for retention) arrive with `widen-b-gaps-ops`; `payment_id`, `payments`, `payment_proposals` and `mail_jobs` arrive with `widen-b-deliver` (S11.11, S11.15), their first callers, and `outbox.channel_message_id` with the quote match of D102. Merged revisions are not edited.

- **Profiles** (people) live in config, not in a table: each links one WhatsApp number and one Telegram user id (R-1.9). `profile_id` is the config key. With the ERP on, invited people also live in `k_people`.
- **Retention (R-9.12):** `messages.payload_json` is nulled after 30 days; `outbox`, `events` and `jobs` rows are deleted after 90 days (pending and held outbox rows are kept); `invoices` are kept. A nightly housekeeping job enforces it.

## 4. Invoice state machine

Main path:

```
RECEIVED ─► EXTRACTING ─► ROUTING ─► VALIDATING ─► FETCHING_DOCS ─► DELIVERING ─► DONE                    (flow A)
            qr → ocr →                                 ▲   │            └─► BATCHED ─(batch sent)─► DONE   (flow B)
            llm fallback: not built                    │   ▼
                                                    WAITING_CAPTCHA
```

Side states and exits (each row names the rule that causes it):

| From                                          | Trigger                                                                                                                 | To                                                                                                   |
| --------------------------------------------- | ----------------------------------------------------------------------------------------------------------------------- | ---------------------------------------------------------------------------------------------------- |
| EXTRACTING                                    | QR, XML and OCR miss required fields, and the LLM is off for the flow, fails, or hit its cap (BR-E01, BR-E08)           | EXTRACT_FAILED                                                                                       |
| EXTRACTING                                    | Unsupported or oversized media (BR-E07)                                                                                 | CANCELLED                                                                                            |
| EXTRACT_FAILED                                | The user sends the data as `campo=valor` (a better photo starts a new invoice; if it quotes this one, this one closes)  | ROUTING                                                                                              |
| ROUTING                                       | BR-R03, BR-R04, BR-R09, BR-E03, any `source=llm` field, or `confirm_mode: always` (BR-S10, D126)                        | CONFIRMING                                                                                           |
| ROUTING                                       | The flow is decided and nothing needs asking (D124)                                                                     | VALIDATING (the summary goes out after the first fetch try, D206)                                    |
| ROUTING                                       | `unmatched: reject` (BR-R07), a flow not allowed for the profile (BR-R05), or a duplicate (BR-E04)                      | CANCELLED                                                                                            |
| CONFIRMING                                    | The user answers: confirms, picks, edits (D92)                                                                          | ROUTING (the answer is stored and the route step runs again; it then moves to VALIDATING)            |
| VALIDATING                                    | `estadoCp` 2 or 4 (BR-V02, BR-V06)                                                                                      | CONFIRM_INVALID                                                                                      |
| VALIDATING                                    | Any other answer, an outage (BR-V04) or validation off (D124, D125)                                                     | FETCHING_DOCS                                                                                        |
| CONFIRM_INVALID                               | The user continues / cancels                                                                                            | FETCHING_DOCS / CANCELLED                                                                            |
| EXTRACT_FAILED, CONFIRMING, CONFIRM_INVALID   | No answer within `question_timeout` (BR-S08)                                                                            | PENDING_USER (the waiting state is stored in `waiting_state`)                                        |
| PENDING_USER                                  | The user answers the pending question, directly or from `/pendientes`                                                   | the stored waiting state                                                                             |
| WAITING_CAPTCHA                               | The user answers / times out (BR-F05), D209                                                                             | FETCHING_DOCS (same fetcher / next fetcher)                                                          |
| FETCHING_DOCS                                 | A portal says the invoice doesn't exist yet (D65)                                                                       | stays FETCHING_DOCS ("esperando al portal"); retried on the portal's schedule, then the next fetcher |
| FETCHING_DOCS                                 | The chain ends in `manual` (BR-F07)                                                                                     | MANUAL_REQUIRED                                                                                      |
| FETCHING_DOCS, MANUAL_REQUIRED                | `/reprocesar <id>` (D226)                                                                                               | FETCHING_DOCS (a new fetch round; `reprocess_min_interval_s` applies)                                |
| MANUAL_REQUIRED                               | The user sends the files (R-1.5) / a linked gap is fixed (R-11.9)                                                       | DELIVERING / FETCHING_DOCS                                                                           |
| DELIVERING                                    | A token expired or was revoked (BR-D01)                                                                                 | PENDING_AUTH, then DELIVERING after re-auth                                                          |
| DELIVERING                                    | The Excel template is missing, invalid or its hash doesn't match (BR-D02)                                               | MANUAL_REQUIRED                                                                                      |
| ROUTING (flow B)                              | Total above `reimbursement_cap` (BR-D06)                                                                                | CONFIRMING                                                                                           |
| DELIVERING (flow B)                           | Total to be filed above the cap and not accepted (BR-D06)                                                               | CONFIRMING                                                                                           |
| CONFIRMING (asked at delivery)                | [Continuar]                                                                                                             | DELIVERING                                                                                           |
| DELIVERING (flow B)                           | Every sink done; added to its batch (a batch of one with `per_invoice`, R-7.5)                                          | BATCHED                                                                                              |
| BATCHED                                       | The batch is `sent` (R-7.8): Graph accepted the email, the laptop wrote its receipt, or the sender tapped [Ya lo envié] | DONE (files purged; the `invoice.delivered` event is v1.1)                                           |
| DELIVERING (flow B, `send: review`)           | Folder and Excel filed; the mail waits for review (BR-D19, D194)                                                        | BATCHED; the batch is `review`; nothing is sent                                                      |
| BATCHED (batch `review`)                      | [Enviar] (BR-D21, D194)                                                                                                 | DELIVERING (`reviewed`; the first mail mode runs)                                                    |
| BATCHED (batch `prepared`, no laptop job)     | `/revisar <id>` on a `review` flow (D194)                                                                               | DELIVERING (the delivery posts the review)                                                           |
| BATCHED                                       | The email can't be prepared or sent after retries (BR-D03)                                                              | stays BATCHED; the batch goes `failed`                                                               |
| BATCHED (batch `failed`)                      | `/reprocesar <id>` (S4.9, D96)                                                                                          | DELIVERING (the delivery runs again and re-adds the invoice to a batch)                              |
| any before DELIVERING                         | `/cancelar`, BR-E05                                                                                                     | CANCELLED                                                                                            |
| any except BATCHED, DONE and CANCELLED (D190) | A transient error 5 times, or the worker dies twice on the same job (BR-S03)                                            | FAILED                                                                                               |
| FAILED                                        | `/reprocesar <id>`                                                                                                      | FETCHING_DOCS; RECEIVED (download or extract again) when it never got a flow (D190)                  |

Terminal states: `DONE`, `CANCELLED`, `FAILED` (reprocessable).

**apiperu check (R-4.4, D244).** With `sunat.apiperu.enabled` and the validez API off, `VALIDATING` asks apiperu (`mk_sunat.validate_document`, only from `sunat/mk_adapter.py`) with no database connection held, then saves the status, the confirmed reading and the verdict in the transaction that moves the invoice on. Its code is judged by `sunat/verdict.py` as `estadoCp`. No answer stores a null status. Its BR-V01 re-check asks apiperu again. A used-up quota or a refused token alerts the admins (BR-O12).

- Each transition is a single Postgres transaction (state update + next job insert + outbox message), and it writes the **rule ID** that caused it (`invoices.rule_id`). A rule ID is required only for the states in `NEEDS_RULE` (`states.py`), so `/estado` can explain _why_ an invoice is stopped; other transitions may clear it.
- **Payment** is not an invoice state. A `DONE` flow B invoice gets `payment_id` from `/pagado` (R-7.12), and the folder rename and move run as jobs (R-7.11).
- With `confirm_mode: auto`, the "Editar" and "Cancelar" buttons from the summary are accepted in any state before `DELIVERING`. An edit re-enters `ROUTING`. A button pressed later gets BR-S02.

## 5. Extraction pipeline detail

1. **Load:**
   - Check the byte cap for the media type, and read the image header: more than 40 megapixels is rejected **before decoding** (R-1.11, BR-E07).
   - Decode to grayscale with `cv2.imdecode`, so no color copy is kept, then downscale to ≤ 2000 px on the long side.
     The QR cascade (steps 2–3) and OCR (step 4) both run on every photo, and step 5 merges their readings (D81).

2. **QR cascade** (`extract/qr.py`, D247; stop at the first data payload that parses as SUNAT; a URL payload is kept only when no variant gives data, R-2.8). Image variants (`extract/image.py`): the original, a 2× upscale, the bottom 40% at 3×, a sharpened copy, then three rotations.
   1. zxing-cpp `read_barcodes(formats=QRCode|PDF417)` (older CPEs used PDF417) on every variant, with both the local-average and the global-histogram binarizer and errors returned. Only a valid result is parsed. A QR code located but not valid sets the status `checksum_failed`; its corners are kept from every variant, mapped to the original image (D252). A failure on a symbol also read on the same variant is ignored; one on another variant counts only while no URL was kept. A fieldless URL that fails on the original and reads on a later variant is still reported `checksum_failed`.
   2. OpenCV's `QRCodeDetector` over the variants, only when step 1 gave neither a SUNAT payload nor a failed code. A URL payload with no fields is not a SUNAT payload.
   3. **Rescue** of a bent code: straighten it from each position the failed code was located at, on any variant, mapped to the original image, and decode again; positions in groups of three, the typical versions (11 to 13) of a group first, where the code is large enough for them, then its other versions, smallest first; at most 2 s (D252). While a URL was kept, only a failure on the original variant is rescued. A rescued payload is judged like any other (D217 unchanged).
   - The helper reports only closed sets (R-9.16): decoder `zxing`, `opencv`, `rescue`; QR status `decoded`, `checksum_failed`, `not_found`.
3. **QR parse:**
   - Split on `|`, strip, and map by position. Real payloads have 9 to 11 parts; a payload whose document-type part is wrong, empty or missing (the serie follows the RUC) or whose buyer-type part is wrong or empty is repaired from the serie letter and the buyer number (D79).
   - Validate the RUC check digit, `tipo` in `extraction.supported_tipos`, the serie regex, decimals, and the date (`yyyy-mm-dd` per RS 114-2019 Anexo VI; `dd/mm/yyyy` tolerated).
   - A payload starting with `http` becomes `document_url`.
4. **OCR** (subprocess `tesseract - - -l spa --psm 4 --oem 1`, 30 s timeout):
   - Preprocess: deskew → CLAHE → adaptive Gaussian threshold (S0.3, `specs/spikes/ocr.md`). A perspective warp fired on no real photo and hurt the renders, so it is not used.
   - Rule file `config/parsing_rules.yaml`, keyword-anchored regexes:
     - `R\.?U\.?C\.?\s*:?\s*(\d{11})`
     - `(FACTURA|BOLETA)\s+ELECTR[OÓ]NICA`
     - serie-número `([FBE][A-Z0-9]{3}|\d{4})\s*[-–]\s*(\d{1,8})`
     - date formats
     - `(IMPORTE\s+)?TOTAL(\s+A\s+PAGAR)?\s*:?\s*S/?\.?\s*([\d.,]+)`
     - `IGV`, `OP\.?\s*GRAVADA`
     - `RECARGO|SERVICIO`, `ICBPER`, `DESCUENTO` (R-2.14)
   - The serie's last three characters map `O Q D` to `0` and `I L` to `1` before validation: Tesseract reads `F001` as `FOO1` (S0.3).
   - The first 11-digit RUC with a valid check digit near the header is the issuer; the second one is the buyer. The owner's own RUC read as the issuer is swapped to the buyer (D199, D222).
   - **Printed portal URL (D189, D191):** a URL found in the text becomes `printed_url`. When there is none, a photo's helper finds the line matching the rule `printed_url_anchor` (`CONSULT… EN`), crops six bands under it from the deskewed gray page, upscales each 3× and reads it again (`eng`, `--psm 7`), keeping the most confident read; on a long, narrow photo (at most 1600 px wide, twice as tall as wide) whose text has no anchor, the anchor is first looked for in a read of the lower 60% enlarged to 1800 px wide (`find_enlarged_anchor`), and the rule accepts up to three junk characters after `en` (`extract/url_strip.py`, `specs/spikes/portal-guess.md`). The result, reduced to URL characters and capped at 120, is `url_strip`; it is repaired into a URL only in the bot process, when BR-F14 is offered (`pipeline/portal_guess.py`, with the approved taught hosts and the issuer's name). [🔗] queues a `portal_check` job, which tries the candidates of the printed URL or the strip through the request guard and offers the first that answers (`pipeline/portal_check.py`, `net/url_probe.py`, D192).
5. **Merge (D81, D211):** the OCR and QR readings are joined field by field (`extract/merge.py`).
   - A field both give with the same value gets confidence 1.0, unless both only inferred it.
   - When they disagree, the QR value wins. The OCR value stays, flagged `conflict` (R-2.6, shown on the D80 warning line), only when the QR field is inferred or the QR is contradicted: the two share anchor fields (`ruc_emisor`, `total`, `fecha_emision`) and agree on none that decides (D210, D211, D217).
   - A field only one of them gives comes from that one, with its own confidence and flag.
   - Between OCR passes (D216), the best pass wins each field, and a field another pass read differently is flagged `conflict` (`tipo`, `fecha_emision`, `total`, the `serie`/`numero` pair as one; never `ruc_emisor` or a QR field). Corroboration may raise its confidence but keeps the flag, so it stays on the warning line.
   - `document_url` is the QR's when it has one, else the OCR's.
6. **XML and PDF:**
   - **XML** (the downloaded file, and the golden set's expected values): a light, hardened UBL read (`extract/ubl.py`, R-2.12) of the match fields and the amounts (R-2.7, D57). No signature checks in the MVP. Built in phase 3 (S7.3, S7.7 moved, D55).
   - **PDF input** (D58, D122): opened only in the extract helper with `pypdfium2` (`extract/pdf.py`); more than `limits.media.max_pdf_pages` pages → BR-E07. Page 1 is rendered at 200 dpi for the QR; a page-1 text layer with at least `extraction.pdf_min_text_chars` characters is read (all pages' text, D272) by the OCR rule parser (source `pdf`); a PDF without text goes through steps 2–5 on the render.
7. **Enrich:**
   - Padrón lookup gives `razon_social`, `estado` and `condicion`.
   - `comercio` is not resolved here: a flow that needs it (flow B's folder name) looks it up in the store directory after routing, and asks BR-R09 then if the brand is ambiguous (R-7.1).
8. **Score:**
   - Per-field confidence: QR = 1.0, padrón = 1.0, a field the QR confirms = 1.0, OCR scaled by the Tesseract word confidence and by cross-checks.
   - A field is doubtful when its confidence is below `extraction.review_threshold` (0.8), it is in conflict or it fails its R-2.4 check. The summary highlights doubtful fields.
9. **LLM fallback** (D43, R-2.11; **not built**, optional E3b), only when steps 2–5 miss required fields **and** `llm_fallback` is enabled for the flow (never flow B) **and** the monthly cap isn't reached:
   - Send the image downscaled to ≤ 1024 px on the long side (about one image-token block), with no other invoice data.
   - Parse the JSON answer into fields with `source=llm`, confidence ≤ 0.5, and run them through the same validators (R-2.4). A field that fails is dropped, not kept as text.
   - Record tokens and cost in `llm_usage`. At the cap, skip with BR-E08.
   - Any `source=llm` field forces `CONFIRMING`.

## 6. Fetcher chain

Interface: `async def fetch(invoice: FetchInvoice, out_dir: Path) -> FetchResult(reason, files, portal_key, challenge)` (`fetchers/base.py`). `reason` is an enum code, never response text. Each adapter is built with what it needs:

- the browser, which runs in a helper process per fetch (D82),
- save and resume for image captchas (D209): the helper saves the form and exits, the sender's answer starts a new one,
- the HTTP client, wrapped by the request guard (R-5.10),
- **only the secrets the adapter declares** (R-9.10).

Default order for flow A: `qr_url → portal_registry → qr_link → email_inbox → perunio → manual` (`sunat_sol` is not listed until S0.4 is done, D153). When a fetcher fails for good, the chain moves to the **next** fetcher (R-5.1).

**Store directory** (D47, R-5.8): two folders of small files in the private ops repo, `stores/` and `portals/` (D258); the bot reads a clone of it. The examples below use a synthetic RUC.

```yaml
# stores/20000000001.yaml: one file per issuer RUC
ruc: "20000000001"
razon_social: "EJEMPLO RESTAURANTES S.A.C."
tipo: restaurante
brands: # one RUC can run several brands
  - comercio: LaLena # short name used in folder names
    serie_prefix: [F014, F011] # picks the brand; no match and several brands -> one-tap question
portal: nubefact # key of a file in portals/
notes: ""
```

```yaml
# portals/nubefact.yaml: one file per portal site, shared by all its stores
adapter: generic_form # the only adapter built; there are no Python adapters yet
url: "https://.../buscar"
fields: # CSS selector -> expression
  "#ruc": "{ruc_emisor}"
  "#tipo": { select: "{tipo}" }
  "#serie": "{serie}"
  "#numero": "{numero}"
  "#fecha": "{fecha:%d/%m/%Y}"
  "#total": "{total:.2f}"
captcha: { image: "#captchaImg", input: "#captcha", solver: [user] } # or none | image | recaptcha; solver [user] only, no local OCR yet (D209)
submit: "#btnBuscar"
downloads: { xml: "a:has-text('XML')", pdf: "a:has-text('PDF')" }
status: active # active | todo | broken
```

- **Seeding the directory:** the owner supplies each store's page, fields and captcha; RUC, legal name and short name are pre-filled from the owner's past invoices (S0.6). New issuers default to the next fetcher. A portal learned from a link taught in chat is used at once, in any state but `rejected`; the owner's approval marks it `approved` (D219).
- **Provider pages (D267):** a store with no portal entry and none learned still gets `portal_registry` when the receipt's link (QR, printed address or strip, repaired as BR-F14 does) is a provider's public query page. `fetchers/provider_portals.py` holds that entry in code (Bizlinks: `Documento` pick, `nuSerieNumero` as `{serie}-{numero:0>8}`, total with two decimals, the read-only date through its jQuery UI picker, the issuer's RUC; downloads `#btnDescargarPdfProveedor` and `#btnDescargarXML`; not found is the dialog saying the data match no document). The entry is keyed `learned-<ruc>`; a found fetch saves it as a `worked` learned entry, so the issuer's next receipt needs no link. Date-picker cells may name `{mes0}`, the month counted from zero.
- **`sunat_sol` (flow A):**
  - Playwright login with the secondary SOL user, navigate to "Consulta de comprobantes de pago", query by issuer, serie and número, download the XML.
  - SOL credentials are typed only when `page.url` matches the SUNAT origins hard-coded in source (R-9.10).
  - The selectors live in a file so they're easy to fix when SUNAT changes the UI.
  - **Site file (D134):** `config/sunat_sol.yaml` holds `status`, a `login` block (`url`, `ruc`, `user`, `password`, `submit`) and a `query` block shaped like a portal file, run by the portal form filler. The SUNAT origins live in `invoicebot/sunat_origins.py`; the credentials reach their own helper entry (`python -m invoicebot.fetchers.browser.sol`) on stdin only. Registered only when `sunat.sol.enabled` and the file is `active`; startup refuses a `sol_ruc` other than `owner.ruc`.
  - **To validate manually in Phase 0 (S0.4, still a blocker):** that this menu actually offers the XML for received invoices. SIRE Compras returns rows, not XML, so it can't replace this fetcher.
- **`email_inbox`:**
  - Each flow names its mailbox (D98): `flows.<name>.email_inbox: {provider, account, retry_schedule}`. Flow B reads the bot's Outlook.com mailbox (`account: bot`, `Mail.Read`) through Graph: `$search` on the exact and zero-padded serie-número, then on the serie, the 25 newest messages with attachments received since the invoice date minus one day, an attachment name matching `{serie}-0*{numero}`, at most 5 XMLs downloaded; a sign-in needed waits on the retry schedule (D100).
  - A flow may name more mailboxes under `also: [{provider, account}]`; they share the main one's `retry_schedule` (D278). All are searched at the same time and their mails are read as one list, newest first, so the download caps and the PDF rules of D242 hold across them. A mailbox that fails is left out; the fetch is `auth_required` or `technical` only when none answers. `FetchResult.sign_ins` names the accounts that need a sign-in.
  - Gmail query `has:attachment (filename:xml OR filename:pdf) "{term}"`, one per search term. Both mailboxes keep only mails received since the invoice date minus one day. A dedicated invoice mailbox is preferred (R-6.5).
  - Parse the XML with the hardened parser (R-2.12) and match it against the invoice (R-5.6).
  - Retry schedule: +5 min, +1 h, +6 h, +24 h, because issuers send asynchronously. Each retry is a scheduled job, so nothing waits in the worker; meanwhile the invoice stays in `FETCHING_DOCS` with "esperando correo". After the last retry fails, the chain moves to the **next fetcher** (with the default order, `manual`).
- **`qr_url` (D101):** follows `document_url` only when it is `https` and its host is `sunat.gob.pe` (or a subdomain) or the host of a file in `portals/`, through the request guard, re-checking each redirect (at most 3); keeps the answer only when it is a PDF or an XML.
- **XML handling (R-2.12, D57):** every XML, whatever its source, is parsed with the hardened parser (§2) and accepted only if it matches the invoice (R-5.6). Signature checks and BR-F10 are post-MVP.
- **Not found yet (D65):** a portal's "no such invoice" (its file's `not_found` selector) is a scheduled retry (`retry_schedule` in the portal file, default 1 h, 6 h, 24 h, 72 h), not a failure; a technical error is a failure (BR-F03 counts it).
- **Chain position (D82):** read from the invoice's `fetch_attempts`, not stored: an `ok` attempt ends the chain, a final failure moves to the next fetcher, and `not_found_yet` attempts up to the length of `retry_schedule` mean wait. A fetcher not built yet is skipped.
- **Portal file keys beyond the example above** (found on La Leña's site, `specs/spikes/portals.md`): `not_found`; `tipo_labels` (SUNAT tipo → the site's label, as `{tipo_label}`); `allow_http` (D76); `retry_schedule`; `doc_adq_labels` (buyer document type → the site's option, D218); `captcha.life_s` (D228); and two field kinds besides text and `select`: `pick: <option selector>` (click the field, then the option) and `calendar: {cell, prev}` (a read-only date picker: step back with `prev` until `cell` shows). `captcha: none` is the default.
- **Request guard (R-5.10):** one module, `net/guard.py`, used by `httpx` (a custom transport) and by Chromium's guard proxy (`fetchers/browser/proxy.py`; route interception only drops unneeded resources): `https` only (or `http` to the host of a portal whose file sets `allow_http`, D76), DNS resolved once and the connection pinned to a public IP, private/loopback/link-local/CGNAT ranges blocked, every redirect re-checked, `file:`/`data:` blocked. There is no separate browser container. A block returns an enum reason (BR-F08).
- **`manual`:** marks the state and composes the message listing the failed fetchers and reasons.

## 7. Sinks and flows (declarative)

`config/example.yaml` shows the full shape. Key ideas:

- **Flows are config (D53).** A flow lists `accepted_tipos`, `fetchers` (ordered), `required_docs`, and `sinks` (ordered); routing rules pick it by buyer and type. A new flow, sink or mail mode is a new config entry or a new module behind an existing port, registered in one mapping; no `if flow == …` in the pipeline.- A sink receives a `DeliveryContext` (invoice, files, previous sink outputs such as Drive links) and returns refs that later sinks or the final message can use. Flow A's refs are flat values (D131): the Drive sink returns `link_folder`, `link_photo`, `link_pdf`, `link_xml`, the Sheets sink `link_row`.
- **Flow A (D129–D133):** `DELIVER_STEP` dispatches by the flow's first sink kind (D132). `invoicebot google-setup --flow <name>` creates the flow's Drive root folder, only when the flow has a Drive sink, and its Sheet with the header, so `drive.file` is enough (D129). A flow whose sheets sink sets `existing: true` uses the owner's own sheet instead: `google-setup` adds the missing tab with the header, or checks row 1 and exits 1 when it differs, and never edits another tab (D145). Files go to `{root}/{YYYY}/{MM}/`, reused by name on a retry. The Sheet's column A, `Clave`, holds the natural key; a known key updates its row, a new one appends (D130). `DONE` sends BR-D16, or BR-D17 when the PDF is missing (D133).
- Template expressions use a tiny safe formatter (`str.format_map` with a restricted namespace plus formatting filters), not Jinja, to save memory. Email subjects and bodies use the same formatter.
- **Formula injection (R-6.6, R-7.10):** Sheets writes use `valueInputOption=RAW`; Excel text cells are written as strings; in invoice rows and Excel, any text starting with `= + - @`, tab or carriage return gets a leading `'` (ERP module rows rely on `RAW` alone, R-6.6). The Excel template's SHA-256 is pinned in config.
- **Flow B (D48, D49, D61–D71):** `DELIVERING` builds the invoice's folder, patches the Excel and stores the PDF and XML on each storage target, then prepares the email through the first configured mail mode. Each invoice is a batch of one. The batch is `prepared` until R-7.8 says it is `sent`; then the invoice is `DONE` and a job renames the folder `_Sent`. `/pagado` later renames it `_PAID_…` and moves it into the year folder. The `_Sent` and `_PAID_…` suffixes and the year folder are fixed in code (`sinks/folders.py`, `pipeline/folder_status.py`), not config. A flow (placeholders; `config/example.yaml` has the full form):
- **Review and links (D194):** with the mailer's `send: review` (or `if_doubtful`, when a field needs review, D203), `DELIVERING` stops after the folder and Excel: the attachments are posted as chat documents, then BR-D19 with [Enviar] [Cancelar]; [Enviar] sets `flow_data.reviewed` and runs `deliver` again, which reuses the saved folder and sequence (D88) and the crash rules of D89. The folder's `webUrl` is read once after filing (`FolderLinks.web_url`) and kept as `flow_data.folder_url`. The canonical outbound message carries `links` (Telegram URL buttons, a text line elsewhere) and at most one `document` (one outbox row each).

```yaml
work_microsoft:
  label: "Trabajo (Microsoft)"
  accepted_tipos: ["01"] # facturas only (BR-R08)
  fetchers: [qr_url, portal_registry, qr_link, email_inbox, manual]
  required_docs: [pdf, xml]
  manual_uploads: [pdf, xml] # what the sender may send for a stuck invoice (R-1.5)
  email_inbox:
    provider: graph
    account: bot
    # also: [{ provider: gmail, account: invoices_b }] # more mailboxes, searched together (D278)
    retry_schedule: ["5m", "1h", "6h", "24h"]
  deliver_without_docs: false
  reimbursement: { cap: 50.00, track_payments: true } # BR-D06, /pagado
  sinks:
    - kind: onedrive_folder
      targets: [onedrive_personal] # later: onedrive_work
      root: "/Reembolsos"
      folder: "{fecha:%Y}-{fecha:%m}-Support_{seq}_{comercio}"
      files:
        { pdf: "{profile.legal_name}.pdf", xml: "{profile.legal_name}.xml" }
    - kind: excel_template
      template: "/data/templates/reembolsos.xlsx" # a local file on the host, never in git (D86)
      template_sha256: "0000000000000000000000000000000000000000000000000000000000000000" # the real file's hash
      output: "Formato de reembolsos.xlsx"
      sheet: "Template"
      cells:
        {
          C13: "{motivo}",
          B16: "{fecha:%d/%m/%Y}",
          C16: "{descripcion}",
          E16: "{serie}-{numero}",
          F16: "{base}",
          G16: "{igv}",
          H16: "{service_charge}",
          I16: "{total}",
        }
      defaults: { motivo: "Support release", descripcion: "Cena en {comercio}" }
    - kind: mailer
      trigger: per_invoice
      modes: [graph] # also by config: smtp, inbox_rule, laptop_outlook, dry_run
      account: personal # the only account a mailer takes
      to: ["me@example.com"] # MVP: the owner's test inbox; HR's address only in the host's private config
      subject: "Support release {fecha:%d/%m/%Y}"
      body: "Hola,\nAdjunto los documentos solicitados para el reembolso."
      attach: [excel_template, pdf, xml]
# top level, next to `flows:`
env: development # production is required for mail.send_enabled: true (R-7.7, D89)
mail: {
    send_enabled: false,
    owner_work_address: null,
    confirm_timeout: 24h,
    agent_stale_after: 4h,
  } # D108, D109
microsoft: { client_id: "00000000-0000-0000-0000-000000000000", timeout_s: 30 } # D84, your Entra app id
```

## 8. Resource budget and efficiency tactics

- **One uvicorn worker.** CPU work (OpenCV), Tesseract and Chromium run in subprocesses (D78), so their memory is returned to the OS when they exit. `HEAVY = asyncio.Semaphore(1)` lets one extract or unlock helper run at a time.
- **Browser lifecycle (D82):** no `BrowserPool`. Each fetch starts `python -m invoicebot.fetchers.browser`, which launches Chromium's headless shell with one context and exits with it, so Chromium is never resident while idle (S0.9: 224 MB peak, about 4 s cold start).
  - Launch flags: `--disable-dev-shm-usage --no-zygote` (only with Chromium's sandbox off, D168) `--renderer-process-limit=1 --disable-gpu --blink-settings=imagesEnabled=false` (images are re-enabled only for captcha pages).
  - Block fonts, media and analytics with route interception.
- **Heavy libraries stay out of the bot process:** image reading runs in a helper process per photo (`python -m invoicebot.extract`, D78), like Tesseract and Chromium, so `cv2` and `zxingcpp` are never imported by the app and their memory returns to the system. The same rule applies to any later heavy library (Playwright, the OCR preprocessing). Idle RSS target: about 60 MB, to be measured in `ops` (S12.1). In the image, each helper runs in `unshare` namespaces (D147): the extract helper with no network, an empty `/proc` and the runtime config hidden; the browser helpers with a size-capped `$TMPDIR`, the runtime config hidden and Chromium's own sandbox on.
- **The portal probe (D193)** is a third entry of the browser helper (`python -m invoicebot.fetchers.browser.probe`), with the same sandbox, guard proxy and limits as a portal fetch and images off; it runs once per taught link version, approved or not (D219), plus the busy retries.
- **Bounded queues:** at most 20 invoices with work due now per sender profile (each counted once; a job parked or waiting for a later retry does not count). Over the limit, the new message is stored but not enqueued, and the sender gets BR-S01.
- **Postgres:** small footprint (`shared_buffers=64MB`, `max_connections=20`, app pool of 5), indices on `invoices(state)`, `jobs(run_after)`, `invoices(natural_key)`. The worker sleeps on `LISTEN jobs` instead of polling.
- **Files:** stream downloads to `/data/tmp/{invoice_id}/`, with a SHA-256 stored per file. Identical photos are not deduplicated here; routing catches the duplicate by its natural key (BR-E04). Purge after `DONE` (flow B: only once the batch is `sent`, never while `BATCHED`), plus a nightly housekeeping cron, which keeps the PDF and XML of a `DONE` invoice in a OneDrive-folder flow for a resend (R-7.8, R-9.7); the documents kept for the chat stay `chat_documents` days (30, D206).
- **Kept cases (R-2.16, D245):** `<data_dir>/learning/{invoice_id}/` holds a copy of each photo (made at download) and a record of its reading, outside `tmp/`, so delivery and housekeeping leave it. `invoice forget --purge` and a data reset remove it. It is never sent, uploaded or backed up.
- **Padrón import:** stream-unzip, parse line by line, and stream into `COPY padron_staging`, then swap tables in one transaction (drop `padron`, rename the staging table and its primary key; D123). `ops/padron_refresh.py` downloads and imports it weekly (S12.4), and catches up a missed or failed week once a day after that time until it succeeds (never loaded: it waits for the weekday; D239); `scripts/import_padron.py <zip>` imports a ZIP by hand. Peak RAM stays under 50 MB. The ZIP is ~395 MB (updated daily by SUNAT; we refresh weekly): keep ≥ 1 GB free disk for the download plus the staging table, and delete the ZIP after the swap.
- **Measure, don't guess:** a `scripts/memprofile.py` runs generated synthetic photos through the pipeline and records one max-RSS peak (D160). CI fails if the peak is over 800 MB (R-9.1).

## 9. Security

- Webhook: HMAC SHA-256 check with the app secret. Verify-token handshake on GET.
- Allowlist: `profiles:` in config. Each profile is one person: `name`, `legal_name`, a WhatsApp number and/or a Telegram user id, `preferred_channel`, allowed `flows`, and `admin`. ERP people also live in the database (`k_people`), with invites and join requests. Non-allowlisted senders are logged with a hashed id (R-9.12).
- **Secrets (R-9.9):** one secrets file encrypted with `age` (`systemd-creds`, which R-9.9 also allows, is not built), decrypted into memory at start and never written back in plain text. `.env` holds only non-secret settings. The token caches (`msal`, Google refresh token) are stored encrypted with the same key; the `kv` table is UNLOGGED and excluded from plain dumps.
- **Per-adapter secrets (R-9.10):** an adapter declares the secret names it needs, and the loader hands it only those. Only `sunat_sol` gets SOL credentials, and it types them only on SUNAT origins hard-coded in source. SOL credentials never leave the host: paid CPE APIs never receive them.
- Telegram: webhook secret token (`X-Telegram-Bot-Api-Secret-Token`) checked on every call; allowlist by user id.
- API and MCP (v1.1, not built): bearer tokens stored as hashes, scopes `read`/`write`, revocable (R-12.3). Event webhooks are signed with HMAC-SHA256 per subscriber over `timestamp.body` (R-12.8).
- A missing secret fails closed: an empty token or secret disables the endpoint, it never skips the check.
- SOL: secondary user with only the query options.
- **Untrusted input:** outbound fetches go through the request guard (§6, R-5.10); XML through the hardened parser (R-2.12); sheet and Excel writes are formula-safe (§7); GitHub issue text is built from typed fields only (§13, R-11.12).
- **Logs (R-9.16):** a redaction filter masks every loaded secret and the Telegram bot token (which appears in API URLs); a test proves it.
- **Commands (R-10.1):** a command acts only on the sender profile's own invoices unless the sender is an admin; an unknown or foreign id gets the same answer (BR-S07).
- **CI (R-9.17):** gitleaks, pip-audit and bandit; no `pull_request_target`; no self-hosted runners; fork PR runs need approval; `yaml.safe_load` everywhere. While the repo is public, CI rejects images with EXIF data and any valid RUC not on the synthetic allowlist. A store file's own RUC is the one exception (D47).
- **OAuth (R-6.5, R-7.9):** Google: capture's sinks use `drive.file` (+ `spreadsheets` only for an existing sheet); the ERP uses the whole `drive` (E-D049), `gmail.readonly` and `gmail.compose`, and the catalog's first load `drive.readonly`. The OAuth app is in production status; `auth-google` uses a loopback redirect with PKCE (the chat sign-in returns through `GET /google/callback`), and the refresh token is age-encrypted in `tokens/<account>.google.age` (D128). Microsoft: minimal Graph scopes; device code only, for the personal account (D91).

## 10. Repository layout (planned)

```
mk-invoice-bot/
  specs/                 # this spec set
  config/                example.yaml, erp.example.yaml, parsing_rules.yaml, sunat_sol.yaml (stores/ and portals/ are in the ops repo, D258)
  src/invoicebot/
    app.py               # FastAPI app, routes, lifespan
    api/{webhook,telegram_webhook,intake_route,register_invoice,google_callback}.py  # REST and MCP (R-12) are v1.1
    events/              # placeholder (v1.1)
    settings.py
    channels/{base,console}.py; channels/{whatsapp,telegram}/   # console: dev-only rehearsal channel (D165)
    store/{db,invoices,...}.py   # migrations/ holds Alembic plain-SQL revisions
    queue/{jobs,worker,outbox,retry,held}.py
    states.py; pipeline/
    routing/router.py    # ordered rules → flow id
    rules/catalog.py     # BR-* ids → (state, message key); parity test vs specs/06
    rules/messages_es.py # es-PE message templates, keyed by rule ID
    gaps/kinds.py; github/{app_token,issue_text,transport}.py; pipeline/gaps.py   # D117; stubs.py is post-MVP (D44)
    net/guard.py         # outbound request guard (R-5.10)
    secrets.py           # age, per-adapter scoping (R-9.9, R-9.10)
    ops/{daily,backup,selfcheck,...}.py
    extract/{image,qr,ocr,ocr_parse,validate,padron,ubl,pdf,...}.py
    sunat/{validez,port,factory,...}.py
    fetchers/{base,chain,qr_url,portal,email_inbox,gmail,graph_mail,sunat_sol,perunio,...}.py
    fetchers/browser/    # the Chromium helper process (D82)
    sinks/{base,google_drive,google_sheets,onedrive,onedrive_folder,excel_template,mailer,mailer_smtp,mailer_graph,...}.py
                         # onedrive.py and mailer_graph.py are the Graph clients (D84)
    auth/{google_oauth,msal_cache,...}.py   # msal_cache: one age-encrypted cache per account (D85); google_oauth: tokens/<account>.google.age (D128)
    wiring/; catalog_load/; erp_google/
    kernel/; modules/<name>/   # the ERP (specs/erp/)
  scripts/{auth_google.py,auth_microsoft.py,import_padron.py,memprofile.py,check_config.py,restore_drill.sh,...}
  .github/workflows/{ci.yml,deploy.yml}   # gap-watch.yml is post-MVP (D44)
  tests/{unit,integration,golden,fixtures,deploy,laptop}/
  migrations/
  deploy/{Dockerfile,docker-compose.yml,compose.live.yml,deploy.sh,deploy-live.sh,systemd/,...}
```

## 11. Testing strategy

- **Unit tests:**
  - QR payload parser (variants), RUC check digit, regex rules (table-driven), UBL parser, state machine transitions, cell-mapping formatter.
- **Golden set (D54):** two sets with the same `expected.json` format, one file per image: the required fields (R-2.13), the buyer, `base`, `igv`, `service_charge`, `icbper`, `discounts`, `has_qr`, and `razon_social`. The format is D127: `{"has_qr": bool, "fields": {name: value}}`, one `<name>.json` beside each `<name>.<jpg|png|pdf>`. The **committed** set (`tests/golden/`, ≥ 10) is drawn by a generator script with synthetic RUCs (S3.9) and runs in CI as a regression check. The **private** set (the owner's photos, each with its official XML as the source of `expected.json`, ≥ 30) stays outside git and is measured locally against R-2.9; the result goes to `specs/spikes/accuracy.md`.
- **Contract tests:**
  - `httpx.MockTransport` with handwritten responses for Meta, Google, Graph and SUNAT (no recorded fixtures).
  - Fake channel for end-to-end conversation tests.
- **Portal adapters:** a smoke test command `invoicebot portal-test <key> <sample-invoice>` that you run by hand, because live portals stay out of CI.
- **Resource test:** `memprofile.py` (R-9.1) and a latency report (R-9.2).

## 12. Routing (replaces the flow menu)

```python
@dataclass(frozen=True)
class CompiledRule:    # compiled once at config load
    id: str            # "BR-R01"
    flow: str
    when: Mapping[str, frozenset[str]]   # field -> allowed values (sets → O(1) membership)
def route(reading, profile_flows, rules, flows, unmatched) -> RouteResult:   # (flow, rule); first match wins
```

- Rules come from the `routing:` section of the config. `{owner.ruc}` and `{work.ruc}` are resolved at load time.
- Unmatched → `RouteResult(flow=None, rule="BR-R03")` with `unmatched: ask`, or `RouteResult(flow=None, rule="BR-R07")` with `unmatched: reject`. BR-R03's candidates are the sender's profile flows that accept the `tipo` (`pipeline/questions.py`). A matched flow outside the profile is BR-R05; one that doesn't accept the `tipo` is BR-R08.
- BR-R03 asks with one button per candidate flow plus Cancelar. WhatsApp allows 3 reply buttons, so above that the channel sends a list message (up to 10 rows).
- The low-confidence check (BR-R04) runs **after** the match, using `fields["num_doc_adq"].confidence`.
- The extract stage first stores a buyer D248 trusts at full confidence with no flag, so BR-R04 does not ask: a QR buyer flagged `inferred` that is `owner.ruc` or `work.ruc` (issuer read and not ours), and `owner.dni` on a sure boleta from an `inferred` QR or from OCR tied to a buyer label (on the label's line, or starting one of the next lines with `DNI`, with no loyalty or staff word between or above). Nothing is trusted when the printed total or date disputes the QR and neither agrees; the DNI also needs a read issuer and no misread buyer RUC. A QR buyer of our own RUC is held back by a misread printed buyer RUC more than three digits from it. A buyer OCR read as exactly `owner.ruc` or `work.ruc` is trusted too, whatever its confidence, when it has no flag, a QR that is not `inferred` names the reading's issuer, that issuer is not ours, nothing disputes the QR, the QR does not type the buyer as a DNI or other document, and no OCR pass (a scanned PDF's one read included) read a third RUC (D277). When D199 moves an own RUC to the buyer although a sure QR names it as the issuer (`work.ruc`; `owner.ruc` is BR-E12), the buyer is flagged `conflict`, so BR-R04 asks. Before that, `merge` swaps an OCR issuer and buyer that the QR shows crossed: both RUCs crossed (D227), or, on a QR with no buyer, the OCR buyer being the QR's issuer (D277).
- Adding a flow C (for example, a second company) means a new `flows:` entry plus one routing rule. The code stays the same.

## 13. Gap service and GitHub alerts (D44, D45)

```
pipeline ──raise_gap(conn, ctx, sighting)──► store.gaps.upsert_gap()  (same DB tx as the transition)
                                               │ new or re-alert due?
                                               ▼
                       outbox rows: github.issue (ops repo) ; chat.admin (owner's preferred channel)
                                               ▼ (worker, retries with backoff, daily budget ≤ 20 GitHub writes)
                                GitHub REST via the shared httpx client (no extra dependency)
```

- **Where:** issues go only to the **private ops repo** (`gaps.github.repo`, placeholder `owner/mk-invoice-bot-ops`). The main repo gets no bot writes in the MVP.
- **Idempotency:**
  - The fingerprint is the gaps PK.
  - Before creating anything, the issue search uses the label `gap` plus a hidden marker `<!-- gap:fingerprint -->` in the body, so a lost DB row never duplicates an issue. A natural person's RUC is hidden from the marker, so such a gap searches only for its row's random `<!-- gap-ref:… -->` marker, which a retry carries again (D235, D236).
- **Issue text (R-11.12):** rendered by `github/issue_text.py` (a constant, D117) with typed fields only: the 11-digit issuer RUC, the padrón business name, the CPE type, fetcher reason codes, and the URL (if any) reduced to `https://host/path` with characters in `[A-Za-z0-9._~/-]`, inside a code fence. `@` is stripped. No OCR text, no sender text, no counts or dates. A RUC that starts with `10` is replaced by `persona`, and such an issuer's business name is left out (D235). A snapshot test covers the template.
- **Lifecycle:** the bot opens the issue (REPORTED). The owner fixes the capability in the main repo and merges; CI deploys (§15). At the next start (a `SIGHUP` reload is a restart), `reevaluate()` (`pipeline/reevaluate.py`) marks the gap FIXED and re-enqueues the linked invoices. When one of them gets past the failing step (or, with no linked invoice left, right after the re-check), the gap is CLOSED and the bot closes the issue with a comment (spec 06 §3).
- **CI and portal status (R-11.6):** `ci.yml` runs lint, typecheck, tests, the rules↔catalog parity test (R-11.1) and, on `main`, `check_config.py`. The cards are validated with the same pydantic models as the app by the **ops repo's `Stores check`** (D258), which runs `check_config.py --pr` of a pinned bot commit over the directory: a `todo`/`broken` portal entry fails only a **pull request that adds or changes its file** there; elsewhere it is only printed in the check step's log, so deploys and unrelated PRs never freeze (D83). The owner sets `status: broken` by hand when BR-F03 reports a broken portal.
- **Owner alert (chat):** `🧩 Falta configurar: {kind_desc} — {subject}. Issue: {issue_url}`. Sent once per fingerprint per `realert_days`; "digest" kinds are batched into one daily message. It goes to each `admins` profile on its preferred channel. On WhatsApp it is a free-form service message inside the 24 h window; outside it, it follows R-1.10 (Telegram, else held; the paid `admin_alert` template only when switched on).
- **Credential (D45):** a **GitHub App** installed only on the ops repo, with the **Issues** permission only. The bot signs a JWT with the App's private key (from the encrypted secrets file) and exchanges it for a short-lived installation token, cached in memory until 5 minutes before it expires (D117). Failure to get a token (key revoked, App uninstalled, permission missing) raises BR-D05 at most daily, and the row is rescheduled with the outbox's `SendLater`, which does not count an attempt; so are writes over the daily budget and GitHub 5xx answers.
- **Thresholds and alerts (D115, D116):** `raise_gap` always upserts; the gap is raised once, when its count reaches the kind's threshold (spec 06 §3). With GitHub enabled the owner alert is queued when the issue opens, with its link; with GitHub disabled, when the gap is raised. The daily digest task sends the digest kinds and alerts, without a link, a raised gap still without an issue after 24 h (R-11.11).
- **Learned link files (D255, R-5.11):** an approved learned link and a veto are also kept as a file in the ops repo. `github/learned_link_file.py` builds and validates the file; the outbox op `learned_link` opens its issue (label `learned-link`), counted in the same daily budget. The workflow and scripts under `deploy/ops-repo/` are the source of what runs in the ops repo: they validate the issue again, open the pull request and merge it when nothing is in doubt. `learned_links_load.py` (`invoicebot learned-links-load`) restores missing rows and every veto from the files.
- **Budget:** the gap service holds no memory. It is one table plus outbox rows, and it sends ≤ 20 GitHub calls a day.
- **End of development (S16.2, D52):** once the ops repo takes the writes, a `PORTAL_MISSING` gap also opens a PR that adds `stores/<ruc>.yaml` and `portals/<key>.yaml` from templates with `status: todo`, so CI stays red until the owner completes it. The App gets Contents and Pull requests on the ops repo for this only (D258 moved the cards there); YAML is written with a serializer plus a parse-back equality check, and nothing is pushed to the default branch. **Post-MVP (D44, E16):** the `gap-watch` workflow and bot-made `status: broken` flips.

## 14. Integration contract (D39, P10, R-12)

v1.1, not built: there is no REST or MCP route, `events/` is a placeholder, and nothing writes the `pending_actions`, `api_tokens` or `events` tables. This section is the design.

```
                ┌──────────── mk-invoice-bot ────────────┐
 Jarvis / n8n ──┤ REST /api/v1  (read, write scopes)      │
 future apps  ──┤ MCP  /mcp     (same scopes, same rules) │
                │ events ──HMAC POST──► subscribers ──────┼──► Jarvis / n8n
                └─────────────────────────────────────────┘
```

- **Dependency direction:** consumers depend on the bot's published contract. The bot depends on no consumer. An unreachable subscriber only delays its own events (outbox retries).
- **Same rules everywhere:** a write through REST or MCP (`reprocess_invoice`, `cancel_invoice`, `attach_document`) creates a `pending_actions` row and asks the owner in chat (BR-S05). Only after approval does it go through the same state machine and business rules as the chat command; it is recorded with the client token name.
- **Event envelope:** `{id, type, version, occurred_at, invoice: {id, natural_key, flow_id, state, totals…}, untrusted: {issuer_name: {value, trust: "untrusted", source}, printed_urls: […]}, links: {api, files}}`. Typed data and untrusted text are separate; untrusted values are capped at 120 characters with control characters and markdown stripped; raw OCR or LLM text is never included (R-12.8). File links point to the sinks (Drive or OneDrive), never to bot-local paths.
- **Signing and replay (R-12.8):** headers `X-Signature: sha256=HMAC(secret, timestamp + "." + body)` and `X-Timestamp`. Subscribers reject requests older than 5 minutes and dedupe by event `id`.
- **Exposure (R-12.8):** the API and MCP are reachable only through the tunnel behind an access policy (e.g. Cloudflare Access) plus tokens; the MCP endpoint validates `Origin`.
- **`invoice.delivered`** is emitted when the invoice reaches `DONE`: flow A after all sinks, flow B when its batch is sent.
- **Versioning:** `/api/v1`, MCP tool names stay stable, and events carry `version`. A breaking change creates v2 and keeps v1 for at least one release (R-12.6).
- **What Jarvis adds (outside this repo):** natural-language questions over invoices (MCP read tools), reminders from `invoice.manual_required` and `gap.raised`, and fetching documents through the owner's workstation. None of it is needed for the bot to work.

## 15. Deploy and operations (D46, R-9.11 to R-9.15)

- **One deploy path (D46):** a green CI run on `main` triggers `deploy.yml`. It is off until `DEPLOY_ENABLED` is `true` (D31); the live host is deployed by hand with `deploy/deploy-live.sh <tag>` (D148). Steps 2, 4 and 5 are `deploy/deploy.sh`:
  1. build and push the image;
  2. `pg_dump` the database to the host before migrating (gzip, mode 600, not encrypted; R-9.11's encryption is the nightly backup's);
  3. `deploy.sh` installs no store or portal files. The app reads `stores/` and `portals/` from `DIRECTORY_DIR` (the ops repo clone; `deploy-live.sh` requires it, and `deploy.sh` fetches and checks it before anything changes and moves it only once the migrations are done, D258) and `sunat_sol.yaml` beside `config.yaml`, which the live `CONFIG_DIR` gets only by hand (it may hold the owner's edits); `scripts/check_config_drift.py <config.yaml>` lists the repo's `sunat_sol.yaml` keys it lacks. `parsing_rules.yaml` is in the image. A deploy never touches the host's private `config.yaml` (D59), which is read alone, with no git-tracked defaults merged in;
  4. run migrations, start the new image, and check `/health`;
  5. on failure, roll back to the previous image (migrations are expand/contract, so the previous image still works, R-9.13).
  - For a `config.yaml` change, `deploy.sh --config <file>`, run by hand, validates it, installs `config.yaml` only and sends `SIGHUP`; the app validates it again and restarts into it (R-9.6, D155), then `reevaluate()` resumes the affected invoices (R-11.9).
  - There is no pull timer on the host and no `deploy.config_pull` setting.
- **Daily tasks (D114):** `ops/daily.py` wakes every 5 minutes and runs each task (backup at `ops.backup.at`, retention, the gap digest at `gaps.digest_at`, local times) once per local day, recorded in `ops_state`.
- **Backups (R-9.11, D119):** a nightly job runs `pg_dump` (excluding the data of `kv` and `padron`) and tars the config, encrypts both to an `age` public key (the private key is kept off the host), and uploads them off-site. RPO ≤ 24 h. `scripts/restore_drill.sh` restores the latest dump into an empty Postgres and runs smoke queries; the drill is run before go-live and after schema changes. A failed backup raises BR-O04.
- **Retention (R-9.12):** see §3.
- **Health (R-9.14):** `/health` runs `SELECT 1` and returns 503 when the DB is unreachable, and 503 (no task named in the body; the admin command `/salud` names them) when the supervisor saw selfcheck, daily, outbox, the start-up gap check (`reevaluate`) or the Menú loop end three times in an hour (in-memory record, `ops/supervision.py`), or startup failed closed (D174, D124; D241). The same module records the periodic tasks failing three or more runs in a row (BR-O08), which only `/salud` names. An external uptime check (any free monitor) polls it through the tunnel.
- **Self-alerts (R-9.14):** a self-check runs every 5 minutes for outbox backlog (BR-O01), disk usage (BR-O02), overdue jobs (BR-O07), stopped daily tasks (BR-O09) and an old padrón (BR-O10). A dead job (BR-S03) and a rejected channel token (BR-O03) alert when they happen. The host's webhook watch asks the app to tell the owner on Telegram when it cannot mend things (BR-O11, D240). A job handler runs at most as long as its lease (300 s); after that it counts as a failed attempt, so a hung one is retried and in the end alerts as a dead job. Alerts go to the admins on their preferred channel; the BR-O alerts are rate-limited per condition.
- **Postgres down (R-9.15):** the webhook can't persist, so it returns 503 and does not acknowledge. Meta and Telegram retry, so no message is lost while the outage is shorter than their retry window. Documented in the runbook.

## 16. Flow B delivery without work-tenant consent (D61, D63)

The work tenant may never approve the bot's app. Everything signed in to the work account lives on the owner's devices, so the bot reaches it indirectly:

```
            personal OneDrive (owner's MSA, Graph)                       work account (no consent)
 bot ──► folders + _outbox/<job>.json ──sync──► laptop agent ──► work OneDrive folder (synced client)
  │                                    ◄─sync── _outbox/receipts/        └──► Outlook classic (COM) ──► HR
  │
  └──► bot mailbox (Outlook.com, Graph) ──email──► owner's work inbox ──Outlook rule──► HR
                    ▲                                                     └─► copy back to the bot mailbox (confirmation)
```

- **Accounts:** the owner's personal Microsoft account (OneDrive only), a dedicated Outlook.com mailbox for the bot (sends and reads only its own mail), and no work account (`graph_work`, `onedrive_work`: out of scope, D91). One MSAL token cache each, in the encrypted store.
- **`inbox_rule`** is always on and needs no laptop. Its rule is documented in the runbook: _from_ the bot mailbox, _subject starts with_ `Support release` → _forward to_ HR. The forward can't be observed (auto-forwards don't appear in Sent Items, and Microsoft 365 usually blocks auto-forwarding to outside addresses, so a copy back to the bot is not relied on): the rule is trusted, and the sender has a [No llegó] button (D67).
- **`laptop_outlook`** sends a clean email (no `RV:`), but only while the laptop is on. The agent rejects a job whose HMAC doesn't verify or whose attachments leave the folder (R-7.14). The files, as built (`sinks/laptop_job.py`, `scripts/laptop_agent.ps1`):
  - **Job** `_outbox/<job_id>.json`: `{"type": "job", "created_at", "job_id", "invoice_id", "folder", "to": [...], "subject", "body", "attachments": [file names inside that folder], "hmac"}`. `job_id` is 32 lowercase hex characters (`uuid4().hex`); `folder` is relative to the personal OneDrive root (D111). The file is canonical JSON (sorted keys, no spaces, ASCII escapes), and `hmac` is the hex HMAC-SHA256 of the canonical JSON of every other field, keyed with the age-store secret `laptop_agent_key` (D108). `created_at` is UTC (`yyyy-MM-ddTHH:mm:ssZ`); the agent refuses a job older than 7 days.
  - **Receipt** `_outbox/receipts/<job_id>.json`, under 4 KiB, with exactly `{"type": "receipt", "job_id", "sent_at", "hmac"}` (ISO 8601 with a timezone) or `{"type": "receipt", "job_id", "error", "hmac"}` (at most 500 characters). `hmac` is signed like the job's, over the receipt's other fields with the same key. The agent writes it atomically, then deletes the job file; `parse_receipt` rejects any other key set or an `hmac` that doesn't verify. The bot (`pipeline/laptop.py`) applies each receipt in its own transaction and deletes the file once applied; one it can't apply stays on the drive and is logged.
  - **Agent log** `agent.log` beside the script (`-LogFile` overrides it), on the laptop only: a refused job is logged with its id and the reason, never its content.
- **Mail modes and how each completes** (D108; the sink lists them in order, `config/example.yaml`). Delivery picks its path from a mapping keyed by `completion`:

  | Mode             | Sends through                                                 | `completion` | Batch becomes `sent` when                         | Done rule |
  | ---------------- | ------------------------------------------------------------- | ------------ | ------------------------------------------------- | --------- |
  | `graph`          | Graph, account `personal`                                     | `accepted`   | Graph accepts the message                         | BR-D10    |
  | `smtp`           | SMTP with OAuth (`AUTH XOAUTH2`), the sink's `account` (D205) | `accepted`   | the SMTP server accepts the message               | BR-D10    |
  | `inbox_rule`     | Graph, account `bot`, to `mail.owner_work_address` only       | `accepted`   | Graph accepts the mail; the rule is trusted (D67) | BR-D13    |
  | `laptop_outlook` | job file → laptop agent → Outlook classic                     | `receipt`    | the agent's sent receipt arrives                  | BR-D10    |
  | `dry_run`        | an `.eml` the owner sends                                     | `tap`        | the sender taps [Ya lo envié]                     | BR-D08    |

- **No double sending:** one automatic mode sends; another mode is used only when the sender asks (BR-D11).
- **Why not a mobile app:** Android never lets one app use another app's sign-in, and Intune's app protection treats a custom app like WhatsApp when it hands files to Outlook or OneDrive. A native app would need the same tenant consent to send as the owner. The laptop is the one place where "already signed in" can be used (the OneDrive sync folder and Outlook classic's COM interface).
- **To verify (S0.11):** the rule's forward to an internal address works; mail from the bot's Outlook.com mailbox with three attachments reaches the work inbox and not Junk; Outlook classic sends through COM without a security prompt and the script is allowed to run; the work OneDrive client uploads files a script writes; a work folder shared with the personal account can (or can't) be listed through Graph with the personal sign-in (expected: can't, so the laptop agent stays the route); WhatsApp → Outlook/OneDrive sharing on the managed phone (expected: blocked).
