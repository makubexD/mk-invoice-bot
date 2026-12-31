# Plan: a receipt from abroad ("Recibo del exterior")

Owner, 2026-12-30: a receipt from a seller abroad (an API or a subscription paid by card, in dollars) is not a
Peruvian invoice. It has no RUC and no `F001-123` number, SUNAT knows nothing of it, and it must not end as "SIN
FACTURA". "Nuevo gasto" reads it, asks once, and files it as the expense's document.

## Decisions

- **Row text.** The bot's own format, `(NN_Name) -- <number>`. `parse_concept` and the sync read it, so there is no
  free text per expense.
- **Date.** The receipt's date, unless the person types another one (the bank's) at the question. A bank line links
  within `matching.MAX_DAYS` (3) either way.
- **Seller.** Asked with GA-004 when no label gives it. No English layout labels it. Added to the catalog with no RUC
  question.
- **One file.** The receipt is saved once, as `Recibo_<number>.<ext>`, the expense's document. No `Pago_01` copy.
- **Only "Nuevo gasto".** "Registrar pago" gains the better amount and date, and asks nothing new.
- **Not built:** the seller read from the layout, currencies other than soles and dollars, filing a receipt on a
  hand-typed row.

Ids: R-G78, E-D887, GA-744 to GA-747, migration 0108. Fixtures use a made-up seller, buyer and number.

## Step 1: Spec `[inline: worker unavailable]`

Files: `specs/erp/mvp4a/spec.md`. Add R-G78 and E-D887; R-G4 points to R-G78.
Test: `git diff --check`.

## Step 2: The kind `recibo` `[inline: worker unavailable]`

Files: `migrations/versions/0108_foreign_receipt.py`, `src/invoicebot/modules/expenses/records.py`,
`src/invoicebot/modules/expenses/api.py`, `src/invoicebot/modules/expenses/reconcile_compare.py`,
`tests/integration/test_expenses_foreign_receipt.py`, `tests/integration/test_ops_reconcile_compare.py`.
Widen the CHECK on `invoice_kind` with `recibo` (precedent 0093). `_invoice_fields` accepts it. The compare's
`_DOC_NUMBER` takes only a series and number a file name can give (`ops/reconcile_names.py`): a receipt's row is no
"row without file".
Cases: `file_document` with kind `recibo` stores kind, number, total and currency, names the file
`Recibo_<number>.pdf` and turns the pending row into `(NN_Name) -- <number>`; kind `ticket` is still a `ValueError`.
Test: `uv run pytest -q tests/integration/test_expenses_foreign_receipt.py tests/integration/test_schema.py
tests/integration/test_ops_reconcile_compare.py`.

## Step 3: The reader `[inline: worker unavailable]`

Files: `src/invoicebot/modules/expenses/reading.py`, `tests/unit/test_expenses_reading.py`.
`ProofReading.receipt_no`: the value of an "Invoice number" line, else of a "Receipt number" line; letters, digits and
dashes, 4 to 40 long; None when the text holds a Peruvian number (`DOC`). With one, the amount is the "Amount paid"
line's and `other_amounts` is False; with no such line the present rules hold. `_DATE` also reads
`December 15, 2026`.
Cases:

- subtotal 20.00, "Total excluding tax" 20.00, tax 1.20, total 21.20, amount paid 21.20 → 21.20 USD, no other
  amounts, 2026-12-15, the receipt number;
- both numbers printed → the invoice number;
- no "Amount paid" line → the present reading, other amounts True;
- "Amount paid $0.00" → the present reading;
- a number of 41 characters, or with a slash → None;
- a text with `F001-123` → None;
- `Dec 15, 2026` read; `Foo 15, 2026` and `February 30, 2026` passed over; a future month-first date passed over;
- every present case unchanged.

Test: `uv run pytest -q tests/unit/test_expenses_reading.py`.

## Step 4: The question and the filing `[inline: worker unavailable]`

Files: `src/invoicebot/modules/expenses/screens_proof.py`, `src/invoicebot/modules/expenses/screens_new.py`,
`src/invoicebot/modules/expenses/texts_es.py`, `tests/integration/test_expenses_foreign_receipt.py`.
Once every field is known, a "Nuevo gasto" draft with a receipt number asks GA-744 (seller, number, amount, date) with
"Sí", "No es del exterior" (GA-745) and "Volver". A typed amount or date replaces the one shown and asks again.
"Sí" goes on: an unknown seller is added with no RUC, no open expense is offered (R-G75), then account and category.
The category press creates the expense and files the receipt in one transaction, under `env.lock`. GA-747 confirms.
Cases, on both channels where a screen is sent:

- the whole flow: vendor with no RUC, one payment in dollars with no proof document, document `Recibo_…pdf`, state
  `filed`, one pending row with the number, GA-747;
- a typed amount, then a typed date → both replace and the question comes back; other text → the same question;
- "No es del exterior" → GA-731, then today's flow with `Pago_01` and a missing invoice;
- the same number for the same seller → GA-746, nothing saved;
- Drive down at the category press → nothing saved;
- a stale "Sí" → the open question again; "Volver" from the next question → GA-744;
- "Registrar pago" with the receipt → no GA-744.

Test: `uv run pytest -q tests/integration/test_expenses_foreign_receipt.py tests/integration/test_expenses_new_channels.py`.

## Step 5: Docs `[inline: worker unavailable]`

Files: `docs/platform-map.md`, `docs/manual/erp-modules.md`. The new path and what the person sees.
Test: `git diff --check`.
