# Plan: SUNAT issuing (E6d), assessment of 2026-12-21

Owner wish: issuing is the last turn-on, never a blocker; the happy path is assumed. Source plan:
`docs/plan-erp-exports-d.md` (steps 1 to 17, gate waived by E-D610). Spec: `specs/erp/mvp3/spec.md` R-E36, R-E40 to
R-E48, L1 to L9, O1 to O6. Nothing here reaches SUNAT: the only issuer is the fake, refused with `env: production`.

## What is built (merged in #251 and its follow-ups)

Every step of `plan-erp-exports-d.md` that needs no live SUNAT, with the code that holds it:

| Step    | Piece                                                                                                                    | Where                                                                 |
| ------- | ------------------------------------------------------------------------------------------------------------------------ | --------------------------------------------------------------------- |
| 2       | Issuer port (`Invoice`, `CreditNote`, `Guide`, `Prepared`, `Answer`, `IssueNotSent`, `IssueUnclear`) and the fake issuer | `sunat/issue_port.py`, `sunat/fake_issuer.py`                         |
| 3, 3b   | Switch (`issuing.kinds`, `environment`), series settings, "falta" rows                                                   | `modules/exports/settings.py`, `issue_setup.py`                       |
| 4       | Attempts and numbers (reserve, take waiting, sent, ticket, answer, filed)                                                | `modules/exports/issues.py`, migration `exports_issues`               |
| 5       | Texts EM-090 to EM-099 and EM-543 to EM-555                                                                              | `modules/exports/texts_es.py`                                         |
| 6       | Data to send and its digest (R-E41, R-E42)                                                                               | `modules/exports/issue_data.py`                                       |
| 7 to 12 | "Emitir", sending, accepted and rejected, unclear answers, what waits (R-E42 to R-E46)                                   | `screens_issue.py`, `issue_task.py`, `issue_filed.py`, `issue_off.py` |
| 13      | Test environment (R-E47)                                                                                                 | `issue_filed.py`, `screens_send.py`                                   |
| 15, 16  | Wiring (fake refused in production, off with a missing secret) and the config and guides                                 | `kernel/wiring.py`, `config/example.yaml`, `docs/turn-on.md`          |

Check made on 2026-12-21: each of R-E36 and R-E40 to R-E48 is cited in `src/` and in `tests/`, and each of EM-090 to
EM-099 and EM-543 to EM-555 is used in code or tests. R-E46 has a whole integration file
(`tests/integration/test_exports_issue_blocks.py`). No rule has no code or no test.

## What is missing

Only the real issuer, and it cannot be built yet:

- `mk-sunat-api` is at `v0.3.0` (exchange rate); `mk_sunat` reads only (download by key, RUC lookup, SIRE registers,
  rate). It has no XML builder, signing, sending, status or PDF. Its `docs/architecture-issuing.md` is an analysis
  (2026-12-08, nothing built or agreed) and `docs/contract-erp.md` does not cover L1 to L9.
- So plan step 14 (the adapter over the library, `sunat/mk_issuer.py`, the pin, its `httpx.MockTransport` tests) has
  nothing to wrap: no tag to pin, no error types to map, no field list for L1.

## Steps that need no live SUNAT or tag

None left. A step 14 written now would guess the library's types, and the adapter would be rewritten when the release
lands. The fake issuer already proves the bot's side of every rule (one document per `Prepared`, unclear answers,
"already registered", other environment refused).

## Steps

## Step 1: Record the assessment `[inline: a doc of conclusions, no code]`

Files: `docs/plan-sunat-issuing-2026-12-21.md`.

This file. Test: `plan-next --check docs/plan-sunat-issuing-2026-12-21.md`.

## For the owner: live-only steps, in order

1. **Library**: an issuing `mk-sunat-api` release covering L1 to L9 (XML for invoice, credit note and guide, signing
   with a certificate passed in, send, answer with code and CDR, ask by number or ticket, "already registered" as its
   own answer, PDF with QR, test and production chosen by the caller). Then step 14 (adapter, pin, tests against
   `httpx.MockTransport`) is a `[worker]`-sized job plus an inline review of the secrets and outbound request.
2. **Owner items**: O1 to O4 (series, digital certificate and its password, SOL user and password) put into the
   age-encrypted store; O5, a SOL sample XML, in the private samples folder.
3. **Value codes the bot does not hold** (district codes, product and unit codes, country code), decided with L1.
4. **Live check (plan step 17), owner present**: one document per kind in `test`, compared with the SOL sample; then,
   on the owner's word, one real document in `production`, checked in SOL. Results go in the "Gate record" of
   `plan-erp-exports-d.md` with no real number, name or RUC.
5. **Turn-on**: set `issuing` in the ERP config with `kinds` empty, then `test`, then `production` with
   `env: production` (see `docs/turn-on.md`).

Until the release exists the bot shows "falta" for the real issuer and every other path stays by hand (R-E45 offers
EM-096 for anything unresolved). Nothing about issuing blocks another module.
