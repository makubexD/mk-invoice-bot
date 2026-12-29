# Recurring service lines and a review of the categories (proposal, 2026-12-29)

For the owner to read and answer. Nothing here is built. Source: brief 1229-1850, facts read on live 2026-12-29.
Values are synthetic or generic: no names, codes or RUCs.

## 1. Two lists, both called "categories"

| List                                    | Where                                            | Used when                                             |
| --------------------------------------- | ------------------------------------------------ | ----------------------------------------------------- |
| A. Answer kinds of an unknown bank line | fixed in code (R-G58 to R-G65, E-D738 to E-D741) | a bank line has no document and no match              |
| B. Expense categories                   | `catalog_categories`, 13 rows, 2 hidden          | a line becomes an expense (folder + invoice expected) |

"Otros" in list B is not the same as "Otro" in list A. The monthly phone payment is neither an expense with an
invoice nor a one-off: it is a **plain book row that repeats**.

## 2. What repeats in the real book (2026, first two words, count)

| Kind of row                             | Count            | Asked today?                   | Proposed home                                | Document?       |
| --------------------------------------- | ---------------- | ------------------------------ | -------------------------------------------- | --------------- |
| ITF                                     | 65               | no, automatic                  | stays automatic                              | no              |
| Commission on transfers / "Comision de" | 14 + 11          | no, automatic                  | stays automatic                              | no              |
| Transfers between own accounts          | 14               | asked                          | list A: "Cambio de moneda" family, unchanged | no              |
| Statement sending fee                   | 11               | no, automatic                  | stays automatic                              | no              |
| Card maintenance                        | 11               | no, automatic                  | stays automatic                              | no              |
| Loan to partner                         | 6                | asked                          | list A: "Préstamo de socio", unchanged       | no              |
| Tax payments                            | 5                | proposed (R-TX17)              | unchanged                                    | the tax guide   |
| Monthly phone payment                   | 13 since 2024-12 | asked, answered "Otro" + typed | **new: recurring line (below)**              | open question 1 |
| Monthly software subscription (card)    | monthly          | asked                          | **same mechanism**                           | open question 1 |

Result: the only kinds that cost the owner typing are the monthly services. No new expense category is needed for
them (list B stays as it is): a service with no folder is not an expense.

## 3. Finding: E-D741 already remembers, but only in part

E-D741 keys the remembered counterpart by direction and the letters of the description, and offers the latest
answer that wrote a row first, next to "Otra cosa". So from the second month the phone line may already be offered.
What is missing, and what the owner saw: (a) the first month still needs "Otro" + typing; (b) the offer reads as a
generic remembered counterpart, not as "Es Pago celular (S/ 51.63). ¿Lo anoto?"; (c) the key is the letters of the
whole text, so a bank that changes wording breaks it. To be checked in code before building.

## 4. Two ways to stop typing

**Option 1 (recommended): remember by stable part, propose with one tap.** After one "Otro" answer the bot stores
the stable part of the bank text (the service code) with the typed name. The next time a line carries that part,
the bot proposes "Es {name} (S/ {amount}). ¿Lo anoto?" with Sí / No es eso, as the tax line does (R-TX17). Sí writes
the plain row and links the line. No es eso falls back to today's question. Cost: one store keyed by stable part,
one new screen text, spec rows. Risk: a wrong stable part (too short) proposes the wrong name, so the part is the
longest code-like token, and No es eso is always there.

**Option 2: a named kind "Servicio mensual" with a saved list of names.** The question gets a button, then a pick
of the saved names or a new one. Cost: one more button on every unknown line, a list to maintain, still two taps
and the owner chooses the name each month.

Option 1 needs no list to maintain and no extra tap from the second month. Option 2 is easier to explain but keeps
a choice per month.

## 5. Spec impact (before building)

- R-G58 to R-G65 are the receipt-side rules and do not change.
- E-D741 (remembered counterpart) is amended: the key becomes the stable part, and the offer becomes the one-tap
  proposal. A new E-D row records the amendment.
- E-D738 and E-D739 stay: the row written is the typed or remembered name, plain, no folder.
- `catalog_categories` does not change.

## 6. Questions that are the owner's

1. Does a monthly service get a folder and its constancia (the bank mail says "Documento autorizado para fines
   tributarios"), or stay a plain row as today? Recommendation: plain row; file the constancia later if the
   accountant asks.
2. Option 1 or Option 2? Recommendation: Option 1.
3. Should the proposal also apply to the software subscription on the card? Recommendation: yes, same mechanism.
4. Proposed final lists: list A unchanged plus the remembered proposal; list B unchanged (no "Servicios"
   category) unless the owner wants services as expenses with documents (question 1).
