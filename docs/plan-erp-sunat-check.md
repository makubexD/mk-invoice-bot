# Plan: check every incoming receipt with SUNAT

When a photo's reading reaches validation, ask SUNAT (through `mk_sunat.validate_document`, apiperu) whether that
document exists (D243). If it does, the six values sent are confirmed. In every other case the flow goes on as it does
today.

**Waits for:** the owner's answer below, and the `mk-sunat-api` release with `validate_document`.

## Owner answers, 2026-12-23

1. **A found receipt:** the issuer, type, series, number, date and total take a new source, shown as "SUNAT", and are
   no longer doubtful. The buttons go, and a held flow B mail is sent, only when nothing else is doubtful (IGV, base,
   buyer, a sum that does not add up, an old date).
2. **Voided and the other codes:** as documented. Codes 2, 3 and 4 follow BR-V02, BR-V05 and BR-V06, with their
   existing texts. apiperu's docs list only `"1"`, so SUNAT's numbering is assumed; any other code changes nothing.

3. **A receipt SUNAT does not have:** as BR-V01: filed, the existing summary line, and checked again after 24 h, at
   most 3 times. The daily re-check must ask apiperu too, so each missing receipt spends up to 4 calls.

**Not yet reworked:** the design and steps 2 to 5 below still treat every code but `"1"` as only logged. Rework them
for answers 2 and 3 (`sunat/verdict.py`, the `sunat_recheck` job), then review the plan at high before step 1.

## Design

- **Owner decisions:** D243 (every receipt issued to the company, never one it issued). From 2026-12-22: apiperu only
  validates (downloads stay as they are), 100 calls a month, buttons when the quota is out.
- **Which receipts:** the buyer is `owner.ruc` or `work.ruc` (so not a DNI boleta), and the issuer is neither.
- **Never a rejection.** `not_found` can mean the issuer has not reported it yet, so it changes nothing and is logged.
  A failure of any kind changes nothing and is logged by its class name.
- **When:** at `VALIDATING`, after the routing questions (buyer, date, duplicate), which are asked as today. It changes
  only the summary's doubt line and buttons and the mail hold.
- **Quota:** apiperu's own limit (`QuotaExhausted`, which changes nothing). No counter of ours: apiperu documents an
  HTTP 429 past the plan's limit (docs.apiperu.dev/errores). An edited receipt is checked again. Several candidates per receipt need a reader that offers alternatives; that belongs to the
  receipt-reading plan.
- **Capture only,** with the official `validez` check off (with it on, that check covers capture). ERP receipt users
  go through the same handler and are not checked. Mailbox filing and purchases are not checked either.
- **Off by default:** `sunat.apiperu.enabled: false`. On, it needs `apiperu_token` in the age store, checked at
  startup and on reload like the `validez` secrets.

## Step 1: spec, config and pin `[inline: spec text and a new pin]`

Files: `specs/05-open-questions.md` (D244: these decisions, citing D243), `specs/02-requirements.md` (a requirement
beside R-4.1 for this check; R-2.6 gains the new source), `specs/03-design.md`, `specs/erp/mvp1/spec.md` (R-S2's tag),
`config/example.yaml` and `src/invoicebot/config/models.py` (`sunat.apiperu.enabled`, the whole block optional),
`pyproject.toml` with `uv.lock` (the new tag), `tests/unit/test_config_models.py` (block absent is off; unknown key
refused).

Test: `uv run pytest -q tests/unit/test_config_models.py tests/unit/test_docs.py`

## Step 2: the port and its adapter `[worker]`

Files: `src/invoicebot/sunat/validator.py` (new: a `Validator` protocol, `async exists(reading) -> bool`),
`src/invoicebot/sunat/mk_adapter.py` (the implementation: it is the only module that may import `mk_sunat`, R-S2; the
timeout is `sunat.timeout_seconds`), `tests/unit/test_sunat_mk_adapter.py`.

Cases: `accepted` is true; `not_found` and `unknown` are false and log the state; each `mk_sunat` error, `DocKey`'s
included, is false and logs the class name only; a reading without issuer, type, series, a whole number, an ISO date or
a finite total is false with no request.

Test: `uv run pytest -q tests/unit/test_sunat_mk_adapter.py && uv run lint-imports`

## Step 3: the confirmed reading `[inline: decides which fields count as confirmed]`

Files: `src/invoicebot/extract/fields.py` (source `sunat`), `src/invoicebot/rules/messages_es.py` (its `SOURCE_DESC`
word), `src/invoicebot/extract/confirm.py` (`confirmed_by_sunat(reading)`: `ruc_emisor`, `tipo`, `serie`, `numero`,
`fecha_emision`, `total` get source `sunat`, confidence 1 and no flag), `tests/unit/test_extract_confirm.py`. Check
`pipeline/questions.py` `summary_buttons` and `pipeline/summary.py` treat `sunat` like `xml`.

Cases: the six fields change and no other; a doubtful `igv` stays doubtful; a failed base plus IGV sum still names
`total`; all confirmed and nothing else doubtful gives no buttons.

A rollback to the previous image cannot read an invoice saved with the new source. Say so in `deploy/README.md`.

Test: `uv run pytest -q tests/unit/test_extract_confirm.py`

## Step 4: use it `[inline: wiring and transaction order]`

Files: `src/invoicebot/pipeline/validate.py` (on the path with `validez` off; the new argument defaults to `None`),
`src/invoicebot/app.py` (scoped view `apiperu` with `apiperu_token`, the startup check, the `secrets:apiperu` reload
code; capture builds the adapter, the receipt users' view does not), `tests/integration/test_pipeline_validate.py`,
`tests/unit/test_app_wiring.py`.

Order: the receipt qualifies; call with no connection held; on true, save the confirmed reading in the transaction that
moves the invoice on.

| Case                                  | Expected                                  |
| ------------------------------------- | ----------------------------------------- |
| clear reading, found                  | one call                                  |
| doubtful, found, then `post_summary`  | no buttons                                |
| doubtful, not found or provider error | one call, buttons stay                    |
| flow B (buyer `work.ruc`), found      | one call, held mail released              |
| issuer is `owner.ruc` or `work.ruc`   | no call                                   |
| buyer is `owner.dni`                  | no call                                   |
| `/cancelar` during the call           | nothing saved                             |
| `validez` on                          | no apiperu call                           |
| switch off                            | no adapter built                          |
| switch on, no token                   | startup refused, reload `secrets:apiperu` |
| receipt user's receipt                | no call                                   |

Test: `uv run pytest -q tests/integration/test_pipeline_validate.py tests/unit/test_app_wiring.py`

## Step 5: docs and turn-on `[inline: owner-facing steps]`

Files: `docs/platform-map.md` (the new outbound call and what is sent: issuer RUC, type, series, number, date, total;
in the D243 table, capture is built and mailbox filing, purchases and ERP receipt users are not), `deploy/README.md`
(the token is already saved on the live host as `apiperu_token`; turn on by setting `sunat.apiperu.enabled` once the
deploy is settled, since the previous image refuses the new key).

Test: `uv run pytest -q tests/unit/test_docs.py`
