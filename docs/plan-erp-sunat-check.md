# Plan: check every incoming receipt with SUNAT

When a photo's reading reaches validation, ask SUNAT (through `mk_sunat.validate_document`, apiperu) whether that
document exists (D243). If it does, the six values sent are confirmed. In every other case the flow goes on as it does
today.

**Waits for:** a `mk-sunat-api` release with `validate_document` (merged there, not yet tagged).

## Owner answers, 2026-12-23

1. **A found receipt:** the issuer, type, series, number, date and total take a new source, shown as "SUNAT", and are
   no longer doubtful. The buttons go, and a held flow B mail is sent, only when nothing else is doubtful (IGV, base,
   buyer, a sum that does not add up, an old date).
2. **Voided and the other codes:** as documented. Codes 2, 3 and 4 follow BR-V02, BR-V05 and BR-V06, with their
   existing texts. apiperu's docs list only `"1"`, so SUNAT's numbering is assumed; any other code changes nothing.

3. **A receipt SUNAT does not have:** as BR-V01: filed, the existing summary line, and checked again after 24 h, at
   most 3 times. The daily re-check must ask apiperu too, so each missing receipt spends up to 4 calls.

## Design

- **Owner decisions:** D243 (every receipt issued to the company, never one it issued) and the answers above. From
  2026-12-22: apiperu only validates (downloads stay as they are), 100 calls a month, buttons when the quota is out.
- **Which receipts:** the buyer is `owner.ruc` or `work.ruc` (so not a DNI boleta), and the issuer is neither.
- **One verdict path.** apiperu's code, `"0"` to `"4"`, becomes `CpStatus.estado_cp` with no issuer state. It is
  stored by `set_sunat_status` and judged by `sunat/verdict.py` as the validez answer is: BR-V01, V02, V05, V06, and
  BR-V03 from the padrón. The Excel export reads it unchanged.
- **Confirmed values:** codes 1 and 3 give the six values sent the source `sunat`. Codes 0, 2 and 4 do not. A confirmed summary keeps its buttons when
  anything else is doubtful.
- **No answer** (a `mk_sunat` error, the quota included, a code outside 0 to 4, or a reading that cannot make the
  request) is not BR-V04: no line, no re-check, the buttons stay. The stored status is set to null, so an edited
  receipt never keeps the old values' answer. It is logged by class name or code.
- **Re-check (BR-V01):** after 24 h, at most 3 times, so at most 4 calls for one reading. A re-check with no answer
  counts and is tried again 24 h later. Before calling, an apiperu re-check ends
  quietly unless the stored code is 0, the count is under 3 and no newer re-check job exists (`is_superseded`): an edit
  leaves the old job queued. After the call it writes nothing if any of the six values changed meanwhile. A job that
  runs again after a crash may call twice; accepted. As D125, a re-check never changes the state or the reading: one that finds
  code 1 releases no held mail, and one that finds 2 or 4 alerts the admins.
- **When:** at `VALIDATING`, after the routing questions (buyer, date, duplicate), which are asked as today. An
  edited receipt goes through routing again and is checked again.
- **Quota:** apiperu's own limit. No counter of ours: apiperu documents an HTTP 429 past the plan's limit
  (docs.apiperu.dev/errores). Several candidates per receipt need a reader that offers alternatives; that belongs to
  the receipt-reading plan.
- **Capture only,** with the official `validez` check off (with it on, that check covers capture). ERP receipt users
  go through the same handler and are not checked. Mailbox filing and purchases are not checked either.
- **Off by default:** `sunat.apiperu.enabled: false`. On, it needs `apiperu_token` in the age store, checked at
  startup and on reload like the `validez` secrets.

## Step 1: spec, config and pin `[inline: spec text and a new pin]`

Files: `specs/05-open-questions.md` (D244: these decisions, citing D243; BR-V04 does not apply to apiperu),
`specs/02-requirements.md` (a requirement beside R-4.1 for this check; R-2.6 gains the new source; R-3.4 keeps the buttons on a
doubtful summary that SUNAT confirmed),
`specs/06-business-rules.md` (BR-V01, V02, V05, V06 also read apiperu's code), `specs/03-design.md`,
`specs/erp/mvp1/spec.md` (R-S2's tag), `config/example.yaml` and `src/invoicebot/config/models.py`
(`sunat.apiperu.enabled`, the whole block optional), `pyproject.toml` with `uv.lock` (the new tag),
`tests/unit/test_config_models.py` (block absent is off; unknown key refused).

Test: `uv run pytest -q tests/unit/test_config_models.py tests/unit/test_docs.py`

## Step 2: the port and its adapter `[worker]`

Files: `src/invoicebot/sunat/validator.py` (new: a `Validator` protocol, `async check(reading) -> CpStatus | None`),
`src/invoicebot/sunat/mk_adapter.py` (the implementation: it is the only module that may import `mk_sunat`, R-S2; the
timeout is `sunat.timeout_seconds`), `tests/unit/test_sunat_mk_adapter.py`.

The code is read from `Validation.codigo`, not `estado`, which folds 2, 3 and 4 into `unknown`.

Cases: each of `"0"` to `"4"` gives that `estado_cp` with `estado_ruc` and `cond_domi_ruc` `None`; `"5"` and `"01"`
give `None` and log the code; each `mk_sunat` error, `DocKey`'s included, gives `None` and logs the class name only; a
reading without issuer, type, series, a whole number, an ISO date or a finite total gives `None` with no request; any other `Exception`
gives `None` and logs its class name and `error_where`, as the download path does (R-S2: the queue must never retry
and pay again); cancellation passes through.

Test: `uv run pytest -q tests/unit/test_sunat_mk_adapter.py && uv run lint-imports`

## Step 3: the confirmed reading `[inline: decides which fields count as confirmed]`

Files: `src/invoicebot/extract/fields.py` (source `sunat`), `src/invoicebot/rules/messages_es.py` (its `SOURCE_DESC`
word), `src/invoicebot/extract/confirm.py` (`confirmed_by_sunat(reading)`: `ruc_emisor`, `tipo`, `serie`, `numero`,
`fecha_emision`, `total` get source `sunat`, confidence 1 and no flag), `src/invoicebot/pipeline/questions.py` (`summary_buttons`: today it returns none once no required field was printed,
which these six always would be; show them too when `review` is not empty and a required field is `sunat`),
`tests/unit/test_extract_confirm.py`, `tests/unit/test_questions.py`. Check that `pipeline/summary.py` treats `sunat`
like `xml`.

Cases: the six fields change and no other; a doubtful `igv` stays doubtful; a failed base plus IGV sum still names
`total`; all confirmed and nothing else
doubtful gives no buttons; all confirmed and `igv` doubtful gives the `igv` button, [Corregir] and [Anular]; QR and
XML readings behave as today.

A rollback to the previous image cannot read an invoice saved with the new source. Say so in `deploy/README.md`.

Test: `uv run pytest -q tests/unit/test_extract_confirm.py tests/unit/test_questions.py`

## Step 4: check at validation `[inline: transaction order]`

Files: `src/invoicebot/pipeline/validate.py` (on the path with `validez` off; the new `validator` argument defaults to
`None`; one function says whether a reading qualifies), `tests/integration/test_pipeline_validate.py`, `tests/integration/test_pipeline_deliver.py` (the mail hold is decided
at delivery, from the stored reading: with an `if_doubtful` mailer, a confirmed reading is sent and one with a doubtful
`igv` is held).

Order: the receipt qualifies; call with no connection held; then, in the transaction that moves the invoice on, save
the status, the confirmed reading (codes 1 and 3) and the verdict.

| Case                                  | Expected                                             |
| ------------------------------------- | ---------------------------------------------------- |
| clear reading, code 1                 | one call, no SUNAT line                              |
| doubtful, code 1, then `post_summary` | no buttons                                           |
| code 3                                | BR-V05 line, fields confirmed                        |
| code 0                                | BR-V01 line, buttons stay, re-check in 24 h          |
| code 2, code 4                        | `CONFIRM_INVALID` with BR-V02, BR-V06; not confirmed |
| no answer                             | moved on, no line, no re-check, status null          |
| issuer not `HABIDO` in the padrón     | BR-V03 line                                          |
| flow B (buyer `work.ruc`), code 1     | confirmed sources saved                              |
| issuer is `owner.ruc` or `work.ruc`   | no call                                              |
| buyer is `owner.dni`                  | no call                                              |
| `/cancelar` during the call           | nothing saved                                        |
| `validez` on                          | no apiperu call                                      |

Test: `uv run pytest -q tests/integration/test_pipeline_validate.py tests/integration/test_pipeline_deliver.py`

## Step 5: re-check and wiring `[inline: wiring]`

Files: `src/invoicebot/pipeline/sunat_recheck.py` (the handler takes the function that asks, and the status that
judges a missing answer: none for `validez`, as today, and code 0 for apiperu), `src/invoicebot/app.py` (three
handlers: `validez`, else apiperu, else `skip_recheck`; today `secrets is None` would skip every apiperu re-check;
scoped view `apiperu` with `apiperu_token`, the startup check, the `secrets:apiperu` reload code; capture builds the
adapter, the receipt users' view does not), `tests/integration/test_pipeline_sunat_recheck.py`,
`tests/unit/test_app_wiring.py`.

| Case                                   | Expected                                         |
| -------------------------------------- | ------------------------------------------------ |
| apiperu on, `validez` off, code 0      | the queued job is served by the apiperu re-check |
| code 0 every time                      | 4 calls in all, then no job                      |
| no answer on a re-check                | counted, next in 24 h, never minutes             |
| no answer on all 3 re-checks           | 4 calls in all                                   |
| re-check finds 1                       | status stored, reading and state unchanged       |
| code 0, edit, then code 1 or no answer | the old job makes no call                        |
| code 0, edit, code 0 again             | 4 calls for the new reading                      |
| reading changed during the call        | nothing stored                                   |
| re-check finds 2 or 4                  | admin alert                                      |
| reading no longer qualifies            | no call                                          |
| `validez` on                           | re-check behaves as today                        |
| switch off                             | no adapter built, `skip_recheck`                 |
| switch on, no token                    | startup refused, reload `secrets:apiperu`        |
| receipt user's receipt                 | no call                                          |

Test: `uv run pytest -q tests/integration/test_pipeline_sunat_recheck.py tests/unit/test_app_wiring.py`

## Step 6: docs and turn-on `[inline: owner-facing steps]`

Files: `docs/platform-map.md` (the new outbound call and what is sent: issuer RUC, type, series, number, date, total;
in the D243 table, capture is built and mailbox filing, purchases and ERP receipt users are not), `deploy/README.md`
(the token is already saved on the live host as `apiperu_token`; turn on by setting `sunat.apiperu.enabled` once the
deploy is settled, since the previous image refuses the new key).

Test: `uv run pytest -q tests/unit/test_docs.py`
