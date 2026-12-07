# Plan: close what keeps `bank` off

Settles every item under "Settle with the owner before turning it on" in `docs/runbook.md` (Estados de cuenta), bounds
the SUNAT settle at shutdown (left by #135) and replaces a real-looking test DNI. No module is enabled and nothing is
deployed. `specs/erp/admin` and `docs/plan-erp.md` are not touched. Every step is test first and runs inline: no
`mk-exec`.

## Verdicts

| Open item                                         | Verdict                                       |
| ------------------------------------------------- | --------------------------------------------- |
| Every password is tried on every PDF              | Accepted limit                                |
| No sandbox when off; `/tmp` and home writable     | Accepted limit                                |
| Answer larger than the client's cap               | Fixed (step 2)                                |
| Inert `/Encrypt` in an xref-stream copy           | Accepted limit (checked with `pdfinfo`)       |
| Answer types not checked                          | Fixed (step 3)                                |
| PDF with no password accepted                     | Accepted limit: it is the BA-005 way out      |
| Never-encrypted PDF filed as sent                 | Accepted limit                                |
| Totals of the sent PDF when Drive has the month   | Accepted limit (D11; copies differ each save) |
| `password_secret` may name any secret             | Fixed (step 4)                                |
| No limit on PDFs waiting to be read               | Accepted limit: one at a time, a backlog fits |
| Taking `admin` away does not stop sent statements | Accepted limit                                |

## Step 1: bound the SUNAT settle at shutdown `[inline: no mk-exec]`

- `src/invoicebot/app.py`: `SUNAT_SETTLE_S = 10.0`; `_settled` waits at most that, then cancels the records and logs
  `SUNAT records abandoned at shutdown` once.
- `deploy/compose.live.yml`: `stop_grace_period: 100s`.
- `specs/erp/mvp4a/spec.md`: E-D124.
- `tests/unit/test_app_erp_settle.py`: a record that ends is waited for; a stuck one is cancelled and logged once; the
  grace period is longer than the reset drain + ERP wait + upload finish + SUNAT settle.

Test: `uv run pytest -q tests/unit/test_app_erp_settle.py`

## Step 2: the unlock helper's answer always fits `[inline: no mk-exec]`

- `src/invoicebot/pdfunlock/__init__.py`: `MAX_TEXT_CHARS`, imported by both sides.
- `src/invoicebot/pdfunlock/__main__.py`: a copy without security larger than `max_bytes` answers `unreadable`.
- `src/invoicebot/pdfunlock/unlock.py`: the output cap holds the largest copy plus the longest text with every
  character JSON-escaped (12 bytes).
- Tests: helper: a copy over `max_bytes` is `unreadable`. Client: the cap holds that longest answer.

Test: `uv run pytest -q tests/unit/test_pdfunlock_helper.py tests/unit/test_pdfunlock_client.py`

## Step 3: the client checks the answer's types `[inline: no mk-exec]`

- `src/invoicebot/pdfunlock/unlock.py`: a frozen strict pydantic model reads the answer; base64 is validated; the
  error never chains the answer, which holds the statement's text.
- Tests: a `text` that is not a string, a missing `text`, a `pdf` that is not base64 and an `unlocked` with no `pdf`
  each raise `RuntimeError` with no cause.

Test: `uv run pytest -q tests/unit/test_pdfunlock_client.py`

## Step 4: a statement password's secret starts with `bank_` `[inline: no mk-exec]`

- `src/invoicebot/modules/bank/settings.py`: the pattern requires `bank_`; the `sol_` validator goes, since the
  pattern covers it.
- `config/erp.example.yaml`: say so in the comment. `specs/erp/mvp4a/spec.md`: E-D125.
- Tests: `sol_clave`, `telegram_token` and `bank_` are rejected; `bank_ba_pen` and `null` pass.

Test: `uv run pytest -q tests/unit/test_bank_settings.py`

## Step 5: an obviously fake test DNI `[inline: no mk-exec]`

- `40382716` → `40000001` and `40382799` → `40000002` (the `40000000` convention of `config/example.yaml`) in
  `tests/integration/test_pipeline_route.py`, and the same value in `test_intake.py`, `test_conversation_fake.py` and
  `tests/unit/test_questions.py`.

Test: `uv run pytest -q tests/unit/test_questions.py tests/integration/test_pipeline_route.py tests/integration/test_intake.py tests/integration/test_conversation_fake.py`

## Step 6: write the accepted limits and why `[inline: runbook copy]`

- `docs/runbook.md` (Estados de cuenta): the open list becomes "Accepted limits", each with its reason; drop "cannot be
  turned on yet" and "only after the open items above"; the `password_secret` row says `bank_`.
- `specs/erp/mvp4a/spec.md`: E-D126.

Test: `uv run python scripts/check_erp_config.py config/erp.example.yaml`
