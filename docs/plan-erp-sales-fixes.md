# Plan: three sales fixes (the questions of PR #172)

Branch `erp/sales-fixes` from `main`. `sales` is off and not deployed, so no stored data needs repair and there is no
migration. The owner decided the three questions on 2026-12-08 (E-D340 to E-D342). Stay out of the cancel code
(`screens_cancel.py`, the cancel SQL in `records.py`): another lane is on cancelling.

## Step 1: A quotation with a payment never lapses `[inline: the owner ruled out the worker]`

Files: `modules/sales/lapse.py`, `payments.py`, `screens_card.py`, `tests/integration/test_sales_lapse.py`,
`specs/erp/mvp2b/spec.md`.

- `lapse` takes only a quotation whose pay state is still "Pendiente" (no money received), read on the row it locks.
- A payment (or a correction) that gives money to a "Vencida" one puts it back to "Enviada": `lapse.revive`, called
  from `payments._add_shares`, clears `lapsed_at` and audits `unlapse`. It stops reading VE-053 and leaves VE-403 /
  VE-404. A correction that takes all its money away leaves it "Enviada", so the next pass may lapse it.
- The card of a paid "Enviada" one shows no "vence" date, since it will not lapse.
- Spec: R-Q37 says so; E-D340 replaces E-D318.

Cases: a part-paid "Enviada" past its validity stays "Enviada"; paying a "Vencida" one makes it "Enviada", opening it
shows VE-051 without "vence", and the next pass leaves it.

Test: `uv run pytest -q tests/integration/test_sales_lapse.py`

## Step 2: "Corregir monto" under every payment answer `[inline: the owner ruled out the worker]`

Files: `modules/sales/screens_pay.py`, `texts_es.py` (only if VE-062 / VE-067 need the buttons' text kind),
`tests/integration/test_sales_correct.py`, `specs/erp/mvp2b/spec.md`.

- VE-062 and VE-067 carry "Corregir monto" alone; VE-061 keeps its three. VE-095 in their place keeps the same button.
- Spec: R-Q44; E-D341 amends E-D313.

Cases: one payment of the whole total answers VE-062 with the button, and pressing it asks VE-075 and corrects to a
smaller amount (pay state back to "partial", VE-076); a payment above the total answers VE-067 with the button.

Test: `uv run pytest -q tests/integration/test_sales_correct.py tests/integration/test_sales_payments.py`

## Step 3: Drive down names the money in favour `[inline: the owner ruled out the worker; user-facing copy]`

Files: `modules/sales/screens_pay.py`, `texts_es.py`, `tests/integration/test_sales_payments.py`,
`specs/erp/mvp2b/spec.md`.

- New VE-096: "Pago registrado: {total} completo; quedan {extra} a favor del cliente en {number}. Aún no pude guardar
  {file} en Drive; lo vuelvo a intentar.\nFila en Gastos › {tab}:\n{row}". It replaces VE-095 when there is a favour.
- Spec: the copy table and E-D342.

Cases: with Drive down, a payment above the total answers VE-096 naming the extra; one below keeps VE-095.

Test: `uv run pytest -q tests/integration/test_sales_payments.py tests/unit/test_sales_texts.py`
