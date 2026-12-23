# Plan: confirm an unclear receipt with SUNAT before asking

When a receipt's reading is complete but doubtful, ask SUNAT (through `mk_sunat.validate_document`, apiperu) whether
that document exists. If it does, the doubtful fields are confirmed and no question is asked. Otherwise the flow asks
as it does today.

**Waits for:** the `mk-sunat-api` release with `validate_document` (its `docs/plan-sunat-validate.md`). Do not start
before the tag exists.

## Design

- **Owner decisions (2026-12-22):** apiperu for validation only (downloads stay Perunio); any receipt may be sent; 100
  calls a month; only unclear receipts; buttons when the quota is out.
- **Never a rejection.** `not_found` can mean the issuer has not reported it yet, so it changes nothing. A failure of
  any kind changes nothing and is logged by its class name.
- **Its own small port**, not a `SunatPort` method: capture is the only caller.
- **One candidate:** the values as read. Several candidates (at most 3 per receipt) need a reader that offers
  alternatives; that belongs to the receipt-reading plan.
- **Off by default:** no `apiperu_token` in the store means nothing is sent. The official `validez` check is left as it
  is.

## Step 1: spec, config and pin `[inline: spec text and a new pin]`

Files: `specs/05-open-questions.md` (the next free D number: the decisions above), `config/example.yaml` and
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

Cases: `accepted` is true; `not_found` and `unknown` are false; each `mk_sunat` error is false and logs the class name
only; a reading without issuer, type, series, number, date or total is false with no request.

Test: `uv run pytest -q tests/unit/test_sunat_apiperu.py && uv run lint-imports`

## Step 4: use it for a doubtful reading `[inline: decides which fields count as confirmed]`

Files: `src/invoicebot/pipeline/validate.py` (on the path with `validez` off), `src/invoicebot/extract/confirm.py` (a
`confirmed_by_sunat(reading)` beside `confirmed_by_xml`), `src/invoicebot/app.py` (build the adapter only when the
token is there), `tests/integration/test_pipeline_validate.py`.

Order: the reading is complete and `review_fields` is not empty; take one quota unit in its own transaction; call with
no connection held; on true, save the confirmed reading in the transaction that moves the invoice on.

Cases: a clear reading makes no call; doubtful and found has no buttons; doubtful and not found keeps them; quota out
makes no call and keeps them; no token makes no call.

Test: `uv run pytest -q tests/integration/test_pipeline_validate.py`

## Step 5: docs and turn-on `[inline: owner-facing steps]`

Files: `docs/platform-map.md` (the new outbound call and what is sent: issuer RUC, type, series, number, date, total),
`deploy/README.md` (the token is `apiperu_token` in the age store; it is already saved on the live host).

Test: `uv run pytest -q tests/unit/test_docs.py`
