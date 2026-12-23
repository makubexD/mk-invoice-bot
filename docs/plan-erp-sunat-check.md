# Plan: check every incoming receipt with SUNAT

When a photo's reading is complete, ask SUNAT (through `mk_sunat.validate_document`, apiperu) whether that document
exists (D243). If it does and fields were doubtful, they are confirmed and no question is asked. In every other case
the flow goes on as it does today.

**Waits for:** the `mk-sunat-api` release with `validate_document` (its `docs/plan-sunat-validate.md`). Do not start
before the tag exists.

## Design

- **Owner decisions:** D243 (every receipt issued to the company, never one it issued). From 2026-12-22: apiperu only
  validates (downloads stay as they are), 100 calls a month, buttons when the quota is out.
- **Never ours:** no call when `ruc_emisor` is `owner.ruc` or `work.ruc`. The filter is on the issuer, not the buyer,
  since flow B receipts are issued to the employer and are checked too.
- **Never a rejection.** `not_found` can mean the issuer has not reported it yet, so it changes nothing and is logged.
  A failure of any kind changes nothing and is logged by its class name.
- **Scope:** the capture pipeline, with the official `validez` check off (with it on, that check already covers
  capture). The other ways a receipt comes in are listed as not built (step 5).
- **Budget:** one call per receipt, the values as read. The owner expects a low volume, so no calls are held back for
  doubtful readings. Several candidates (at most 3) need a reader that offers alternatives; that belongs to the
  receipt-reading plan, which must then fit them in the 100. A retried job may spend a second call.
- **Its own small port**, not a `SunatPort` method: capture is the only caller.
- **Off by default:** no `apiperu_token` in the store means nothing is sent.

## Open for the owner

- A clear receipt that SUNAT does not have is only logged. Telling the sender in the summary is new chat text: build
  it only if the owner asks for it.

## Step 1: spec, config and pin `[inline: spec text and a new pin]`

Files: `specs/05-open-questions.md` (D244: the decisions above, citing D243), `config/example.yaml` and
`src/invoicebot/config/models.py` (`sunat.apiperu.monthly_calls`, default 100), `pyproject.toml` with `uv.lock` (the
new `mk-sunat-api` tag).

Test: `uv run pytest -q tests/unit/test_config_models.py tests/unit/test_docs.py`

## Step 2: the monthly quota `[worker]`

Files: `src/invoicebot/store/sunat_quota.py` (new), `tests/integration/test_sunat_quota.py` (new).

`async take(conn, limit: int) -> bool`: one SQL statement on the `kv` table, key `apiperu_calls:<YYYY-MM>` with the
month from `now()` in Lima, that adds one and returns true only while the count stays at or under `limit`.

Cases: first call is true; call number `limit` is true; the next is false and the count stays at `limit`; `limit=0` is
always false; a row for an earlier month does not count.

Test: `uv run pytest -q tests/integration/test_sunat_quota.py`

## Step 3: the port and its adapter `[worker]`

Files: `src/invoicebot/sunat/validator.py` (new: `Validator` protocol, `async exists(reading) -> bool`),
`src/invoicebot/sunat/apiperu.py` (new: the adapter over `validate_document`, token from a scoped `Secrets` view),
`tests/unit/test_sunat_apiperu.py` (new, `httpx.MockTransport`).

Cases: `accepted` is true; `not_found` and `unknown` are false and log the state; each `mk_sunat` error is false and
logs the class name only; a reading without issuer, type, series, number, date or total is false with no request.

Test: `uv run pytest -q tests/unit/test_sunat_apiperu.py && uv run lint-imports`

## Step 4: use it on every complete reading `[inline: decides which fields count as confirmed]`

Files: `src/invoicebot/pipeline/validate.py` (on the path with `validez` off), `src/invoicebot/extract/confirm.py` (a
`confirmed_by_sunat(reading)` beside `confirmed_by_xml`), `src/invoicebot/app.py` (build the adapter only when the
token is there), `tests/integration/test_pipeline_validate.py`.

Order: the reading is complete and the issuer is not us; take one quota unit in its own transaction; call with no
connection held; on true with doubtful fields, save the confirmed reading in the transaction that moves the invoice on.

| Case                              | Expected                          |
| --------------------------------- | --------------------------------- |
| clear reading, found              | one call, filed as today          |
| clear reading, not found          | one call, filed as today          |
| doubtful, found                   | one call, no buttons              |
| doubtful, not found               | one call, buttons stay            |
| clear reading, quota out          | no call, filed as today           |
| doubtful, quota out               | no call, buttons stay             |
| issuer is `owner.ruc`             | no call, no quota taken           |
| issuer is `work.ruc`              | no call, no quota taken           |
| no token                          | no call, no quota taken           |
| flow B receipt (buyer `work.ruc`) | one call                          |
| reading not complete              | no call, no quota taken, as today |

Test: `uv run pytest -q tests/integration/test_pipeline_validate.py`

## Step 5: docs and turn-on `[inline: owner-facing steps]`

Files: `docs/platform-map.md` (the new outbound call and what is sent: issuer RUC, type, series, number, date, total;
in the D243 table, capture is built and mailbox filing, purchases and the ERP receipts module are not),
`deploy/README.md` (the token is `apiperu_token` in the age store; it is already saved on the live host).

Test: `uv run pytest -q tests/unit/test_docs.py`
