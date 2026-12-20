# Open points of statement reading and matching (brief 1220-0257, PRs #598 and #599)

Branch `erp/bank-statement-open-points-1220`.

**Rules for every step.** Synthetic data. Write the test first and see it fail for the right reason; if it does not
fail, stop and report (the PR says so and the point is left). Integration tests use this lane's own
`TEST_DATABASE_URL`; never the full suite locally. No migration. Bank and expenses stay off; no deploy. Spanish texts
are copied exactly as written here.

**Finish.** Full-tier review (money in the book), PR, merge on pr-ready 0. Move the brief to `../backlog/done/`.

## Step 1: a resent statement that still cannot be read has its own admin notice `[worker]`

Files: `src/invoicebot/modules/bank/intake.py`, `src/invoicebot/modules/bank/texts_es.py`, `specs/erp/mvp4a/spec.md`,
`tests/integration/test_bank_intake_lines.py`.

`_already_filed` notifies the admins with BA-024 or BA-025, which say "Guardé el PDF" although nothing new was saved.
`_tell_admins` sends, from `_already_filed` only, two new texts (same values as today's):

- BA-027: `{account} · {period}. Volvieron a enviar el estado y sigo sin escribir nada en el libro: las líneas no
suman los totales del estado.\n{figure}: líneas {lines}, estado {total}.`
- BA-028: `{account} · {period}. Volvieron a enviar el estado y sigo sin escribir nada en el libro: no pude leer los
totales del estado.`

Add both rows to the message table of the spec, after BA-026. In `texts_es.py` also add the samples BA-027 needs,
like BA-024's (`"BA-027.lines": ("lo que suman las líneas", "S/ 1,100.00")`).

Tests: resend of an unread statement that still does not add up sends BA-027; still unreadable sends BA-028; the
first filing still sends BA-024 / BA-025.

Test: `uv run pytest -q tests/integration/test_bank_intake_lines.py`

## Step 2: ask the owner about a different PDF for a filed month `[inline: product decision and user-facing copy]`

A different PDF accepted for an already filed, never-read month writes its lines and totals while Drive keeps the
first file. Which file is the truth is the owner's call: add a question with a mock-up to `docs/owner-questions.md`.
No code.

Test: `npx prettier --check docs/owner-questions.md`

## Step 3: fee rows reach the sheet in the run of a refused statement `[worker]`

Files: `src/invoicebot/modules/expenses/sync.py`, `tests/integration/test_expenses_reconcile.py`.

`reconcile.run` raises `StorageRefused` after matching the other statements, so `_match_statements` skips
`book.append_pending` and their `Comisión bancaria` rows wait for the next run. Append the pending rows whether or
not the matching was refused (its own `_skipping_refused("the book append", refused)` block). `append_pending` with
nothing pending writes nothing.

Test case: two statements to match, the first one (with an ITF row to confirm) has its sheet call refused, the second
has a fee line: after one sync
run the fee row is in the sheet and the run still reports the refusal.

Test: `uv run pytest -q tests/integration/test_expenses_reconcile.py`

## Step 4: a confirmation the sheet did not take is retried `[worker]`

Files: `src/invoicebot/modules/bank/store.py`, `src/invoicebot/modules/bank/api.py`,
`src/invoicebot/modules/expenses/reconcile.py`, `tests/integration/test_expenses_reconcile.py`.

`_reconcile` stamps the month matched even when `_confirm_itf` could not write `ITF`; the ITF pass skips linked rows,
so the row stays `ITF -- calculado`. A new bank query (exposed through `bank_api`) returns
`(account_code, book_row_id, amount)` of the lines with `book_row_id IS NOT NULL AND answer IS NULL`. Never use
`linked_rows`: it also holds rows that are only asked about. In `reconcile.run`, before the statements loop, call
`_confirm_itf` again for each such row that is `kind = 'itf'`, `state = 'present'`, `concept <> book.ITF_CONFIRMED`,
with the currency of the line's account (skip accounts not in `accounts`), only when the row's out amount equals the
line's amount. Skip a row that was confirmed before: an `itf_corrected` audit of `book:<id>` with
`new_concept = book.ITF_CONFIRMED` (the owner relabelled it since). A `StorageRefused` of one row is handled like a
refused statement. An `ambiguous` or `not_written` row is retried every run with a warning, as the ITF pass does:
accepted.

Test cases: the sheet does not take the confirmation in the first run (write does nothing): the month is matched and
the row is still calculated; the second run writes `ITF` with the same amount; a third run writes nothing. An ITF row
with an open difference question, and one answered `gone`, are not touched. A confirmed row the owner relabelled
`ITF -- sin verificar` is left alone. A PEN and a USD account share a sheet code: the PEN row is retried with its PEN
amount. A row standing on two sheet lines is not written. A refused retry is reported and the other statements are
still matched.

Test: `uv run pytest -q tests/integration/test_expenses_reconcile.py`

## Step 5: a moved bot ITF row prefers the line with its own concept `[worker]`

Files: `src/invoicebot/modules/expenses/book_owner.py`, `tests/integration/test_expenses_itf_pass.py`.

In the owner sync, `_match_present` and `_settle_unsure` treat lines of all the row's ITF concepts as equal, so a
moved `ITF -- calculado` row can claim an owner-typed `ITF` line of the same date and amount. When some free lines
equal to the row carry exactly its stored concept (`same_values(cells, row, {row.concept})`), only those are its
equals; else all equals as today. One helper for both places, and the same preference at the row's own place: keep
the place when it holds the stored concept, or when no other free line holds it exactly. `book._rewrite_change` has
the same gap: name it in the PR, don't change it.

Test cases: bot row `ITF -- calculado`, the owner inserts an `ITF` line with the same date and amount at the bot
row's stored `sheet_row`, pushing the bot line down: the sync leaves the bot row present on its moved line with its
concept, and the `ITF` line becomes an owner row. A bot row the owner relabelled `ITF` in place, or relabelled and
moved (no line with the old concept), is still claimed.

Test: `uv run pytest -q tests/integration/test_expenses_itf_pass.py`
