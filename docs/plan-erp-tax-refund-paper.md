# Plan: tax refund record: real dates, the deposit proposed, the paper read

Brief: `backlog/claimed/1229-1920-expenses-1229-1912-tax-refund-record-real-dates-and-fewer-taps.md`. Spec:
`specs/erp/tax/spec.md` (R-TX7, R-TX8 amended; R-TX20 to R-TX22 new). Every name, address and amount in code, tests
and specs is synthetic. The DeepSeek worker is off: every step is inline. Own tests, ruff, mypy, lint-imports; CI runs
the suite. Reviews: `py-code-reviewer` per PR; `py-security-auditor` on the PR that reads the paper (untrusted text).
No deploy.

Decisions taken by the reconciliation lane under the owner's "take the recommended answer" (the owner may overrule):
no backfill of the earlier 2026 refunds; the form and resolution numbers are not stored; reading the page uses the
bot's own receipt-reader photo and PDF text paths, and a new paid service or dependency is a stop-and-ask.

PRs: gap 1 is merged (#844: `tax_refunds.paid_on`, migration 0101, refund 1 corrected by the migration). PR B is
steps 1 to 3 (gap 3: the deposit proposed). PR C is steps 4 to 6 (gap 2: the paper read, and the approval day).

## Step 1: spec and the refund-proposal table `[inline: worker unavailable]`

Files: `specs/erp/tax/spec.md`, `migrations/versions/0102_tax_refund_proposals.py`, `tests/integration/test_schema.py`.
Spec R-TX20: a soles inflow equal to the amount of exactly one open request (`filed` or `approved`) is proposed as
its credit; R-TX21: a new request that exactly one unlinked inflow from its month on matches is offered that row first.
Expand-only table `tax_refund_proposals` (line key, `refund_id` FK to `tax_refunds`, `state` open/done/refused,
`created_at`), primary key the line key.
Test: `uv run pytest -q tests/integration/test_schema.py` (table, FK, state check).

## Step 2: propose the deposit of an open request `[inline: worker unavailable]`

Files: `modules/tax/refund_proposal.py`, `modules/tax/screens_proposal.py`, `modules/tax/module.py`,
`modules/tax/texts_es.py`.
Same pattern as `proposal.py` (R-TX16): for each unanswered soles inflow line, with no receipt hold and no earlier
proposal, whose amount equals exactly one open request, hold the line, insert the proposal and notify the owner
("Es el abono de la devolución de {month} (S/ {amount}). ¿Lo registro?", Sí / No es eso). A new screen `rprop`: Sí
answers the line with the settings' refund name, links the row and sets the request paid on the line's day in the
same transaction; No closes it `refused` and asks the line plainly. Stale taps answer IM-030. Hooked into the
periodic `tax_proposals` pass.
Test: `uv run pytest -q tests/integration/test_refund_proposal.py` (one match proposed; two requests of one amount
not proposed; outflow and dollar lines not proposed; refused never again; Sí links and pays; amount changed at the
tap falls back; stale button).

## Step 3: a new request offers its single matching inflow `[inline: worker unavailable]`

Files: `modules/tax/screens_refunds.py`, `modules/tax/texts_es.py`, `tests/integration/test_tax_screens.py`.
In `_credit`, when exactly one offered inflow has the request's amount, show it alone with "Sí, es ese" (links and
pays as `_credit_row`) and the full list behind "Otro"; otherwise the list as today.
Test: `uv run pytest -q tests/integration/test_tax_screens.py -k refund` (one match; two matches list; none lists).
Then ruff, mypy, lint-imports; open PR B.

## Step 4: the approval day `[inline: worker unavailable]`

Files (as built): `modules/tax/records.py`, `modules/tax/screens_refunds.py`, `tests/integration/test_tax_refunds.py`.
"Aprobada" waits for the resolution day typed as `dd/mm` (today when nothing is typed) before it decides, as the
filing day is typed; `decide_refund` keeps `decided_on` as the resolution day (R-TX7 amended).
Test: `uv run pytest -q tests/integration/test_tax_records.py tests/integration/test_tax_refunds.py`.

## Step 5: read a resolution `[inline: worker unavailable]`

Files: `modules/tax/refund_read.py`, `tests/unit/test_tax_refund_read.py`.
Pure functions over the page's text: period, amount, day filed and resolution day, each only when exactly one
distinct value fits a strict pattern; amounts and dates validated at the boundary (R-I5). Read the receipt reader's
photo and PDF text paths first and say here how a photo is read and what it costs; a new paid service stops the plan.
As built: a photo is read by the receipt reader's local Tesseract and a PDF by its text layer, so a read costs nothing
(no paid service). Test: `uv run pytest -q tests/unit/test_tax_refund_read.py` (the synthetic page; two amounts gives None; bad date;
no period).

## Step 6: send the resolution, get the proposal `[inline: worker unavailable]`

Files (as built): `modules/tax/screens_resolution.py` (new; the page read and the Sí / No), `modules/tax/screens_refunds.py`
(the `RESOLUTION_STEP` and the month question), `modules/tax/texts_es.py`, `specs/erp/tax/spec.md`,
`tests/integration/test_tax_refunds.py`.
A photo or PDF sent in "Devoluciones" is read; a full read proposes the record in one message (Sí / No), then files
the page; an unreadable or doubtful one says so and falls back to the typed path (R-TX22).
Test: `uv run pytest -q tests/integration/test_tax_refunds.py -k resolution`. Then ruff, mypy, lint-imports; open PR C.
