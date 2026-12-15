# Mock-up: a typed amount or date that is refused says why (question 37)

In Gastos, when the proof did not give the amount or the date and the person types it, a value that does not read
(`15,50`, `S/ 15,5`, a future date, `29/02/2026`) brings back the same GA-004 "No pude leer {field} en la
constancia. Escribe el dato." It blames the proof, not the typing. All values are invented. Nothing is built.

## Amount

Today:

```text
Bot:   No pude leer el monto en la constancia. Escribe el dato.
Tú:    15,50
Bot:   No pude leer el monto en la constancia. Escribe el dato.
```

Proposed (the focus stays on the amount):

```text
Bot:   No pude leer el monto en la constancia. Escribe el dato.
Tú:    15,50
Bot:   No entendí «15,50». Escríbelo como 15.50
```

## Date

```text
Bot:   No pude leer la fecha en la constancia. Escribe el dato.
Tú:    29/02/2026
Bot:   No entendí «29/02/2026». Escríbela como dd/mm/aaaa, una fecha que exista y que no sea futura.
```

## Payee

A typed payee is never refused (any non-empty text up to the limit), so it gets no hint.

## Build (step 2, after the owner chooses the wording)

`_typed` in `expenses/screens_proof.py` replies with the hint text when `_typed_field` returns None for the amount or
the date, and keeps `FIELD_STEP` focus on the same field; a good value passes as today. Test: at `FIELD_STEP` with
field amount, `15,50` re-asks with the hint and keeps the focus; `15.50` goes on.
