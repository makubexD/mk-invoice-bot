# Screens without "Volver" (approved; being built)

Owner, 2026-12-20: "Every option MUST have an easy way to go back to the previous menu." Later list pages got
"Volver" already (R-K45, `docs/plan-paged-lists-back.md`). This is the rest, for the owner to approve before it is
built. From a static read of the code on 2026-12-20.

## What "Volver" would do

| Kind                                         | "Volver" means                                                  |
| -------------------------------------------- | --------------------------------------------------------------- |
| **S** step: a question or list inside a flow | Ask the step before again. Answers after it are dropped.        |
| **F** first screen of a module's flow        | Back to the module's menu.                                      |
| **M** a module's first menu                  | "Salir" already closes it. No change.                           |
| **C** confirm ("¿…?") with "Cancelar"        | Already a way back: "Cancelar" returns. No change.              |
| **W** waits after something was saved        | "Volver" opens the saved record's card. Nothing is undone.      |
| **Q** question the bot started               | "Después" / "Más tarde" stays the way out; added where missing. |
| **N** pushed notice with its own actions     | Proposed: no "Volver" (nothing to go back to). Owner to decide. |

## The shared mechanism

A module's focus already holds the step and its draft. Proposed, in `kernel/screens.py`:

- Each step's state carries `back`: the button id that reopens the step before (or the module's menu).
- One helper, `back_row(ctx.focus, title)`, returns the "Volver" row; steps that list buttons append it.
- A typed step has no buttons today: it gets the one "Volver" button, and typed text still answers it.
- One `back` screen per module re-asks through the module's existing re-ask table (`REASK` in Gastos).
- Limits: a WhatsApp list has 10 rows and reply buttons are 3, so a screen with 3 buttons becomes a list, and a
  full list shows one row fewer. A file wait and a URL-only message need the button checked on a phone.

## Catalog

| Screen                                                         | Kind | Volver goes to                                                     |
| -------------------------------------------------------------- | ---- | ------------------------------------------------------------------ |
| CA-104 search words; CA-013 "¿Lo creo?"                        | F    | Catalog menu                                                       |
| CA-002 supplier RUC                                            | F    | suppliers list                                                     |
| CA-003/004/005/007/241 RUC retries and name                    | S    | the RUC question                                                   |
| CA-008 SUNAT warning; CA-010, CA-112 short name                | S    | RUC, or the name choice                                            |
| CA-113/114 new supplier categories                             | S    | short name                                                         |
| CA-011 supplier saved                                          | W    | supplier card (today "Listo")                                      |
| Supplier edits: CA-112, 122, 123, 124, 125, 126, 127, 128, 113 | S    | edit menu or card; moneda and banco one step back                  |
| Contact and branch: CA-131..135, 138..141                      | S    | the field before; the first field to the contacts or branches list |
| CA-213, CA-216, CA-220, CA-012, CA-232, CA-175, CA-015         | C    | no change                                                          |
| CA-234 alias                                                   | S    | names list                                                         |
| Customer: CA-150..155 (new and edit), CA-159, CA-123, CA-160   | S    | the field before; an edit to the customer card                     |
| CA-156 customer saved                                          | W    | customer card                                                      |
| Product: CA-161, 163..168                                      | S    | the field before; CA-161 to products                               |
| CA-171 rename, CA-173 merge search                             | S    | product card                                                       |
| CA-191, CA-131 group, CA-171 category name                     | S    | categories menu or the pick before                                 |
| CA-183, 184, 185, 187 prices                                   | S    | price history                                                      |
| CA-031 first load; CA-020 doubts                               | Q    | "Más tarde" stays                                                  |

## Sales

| Screen                                                  | Kind | Volver goes to                              |
| ------------------------------------------------------- | ---- | ------------------------------------------- |
| VE-002, VE-005 client                                   | F    | Sales menu                                  |
| VE-004 hits, VE-003 confirm                             | S    | VE-002                                      |
| VE-006 lines (draft saved)                              | W    | Sales menu; the draft stays                 |
| VE-007..013 line problems                               | S    | VE-006                                      |
| VE-018..023, 027, 028 prices and margin                 | S    | the price summary or the step before        |
| VE-029, 030, 034, 035, 036 terms, days, language, lines | S    | edit menu                                   |
| VE-032 ready card                                       | W    | quotations list                             |
| VE-040, VE-087 send problems                            | S    | the card                                    |
| VE-082, VE-069 cancel                                   | S    | the card (nothing cancelled yet)            |
| VE-085 purchases after a cancel                         | W    | the card; the sale stays cancelled          |
| VE-054..060, 064, 066, 068, 075, 078 payment            | S    | the question before; the first to the card  |
| VE-063, VE-065 split checks                             | C    | add "Cancelar"-equivalent to the card       |
| VE-061/062/067/095/096/100 saved payment left open      | W    | the card                                    |
| VE-069 close note                                       | W    | the balance question                        |
| VE-053, 014, 044..048, 527, 538, 086, 179               | N/Q  | proposed: none; "Más tarde" where it exists |

## Purchases

| Screen                                                        | Kind | Volver goes to                              |
| ------------------------------------------------------------- | ---- | ------------------------------------------- |
| CP-094, 096, 098 and the Compras list (CP-089/090, page 1)    | F    | Purchases menu                              |
| CP-097 suppliers of a category                                | S    | categories                                  |
| CP-095, 021, 023, 164, 100 lines                              | S    | product step                                |
| CP-002, 003, 005 supplier                                     | S    | lines                                       |
| CP-006, 166, 007, 008, 167 place and date                     | S    | the step before                             |
| CP-009, 012 ready to ask; CP-013/014 email                    | W    | request card                                |
| CP-015, 016, 022, 024, 025, 008 prices and offer              | S    | the question before; the first to the card  |
| CP-027, 033, 036, 037, 038, 040, 048, 063, 010, 039, 041, 042 | W    | request card ("Más tarde" stays on 036/037) |
| CP-046, 047 refund, sale changed                              | Q    | "Más tarde" stays                           |
| CP-049, 050, 051, 052, 059, 081 pay                           | S    | the question before; the first to the card  |
| CP-053..056, 070 payment or refund saved                      | W    | request card                                |
| CP-068, 069, 071, 072, 076, 214 refund and credit note        | S    | request card                                |
| CP-075, 175, 178 invoice; CP-065, 082, 186                    | S    | request card                                |
| CP-060..062, 077, 216 after the invoice                       | W    | request card                                |
| CP-019, 020, 217, 085, 194, 192, 536, 541 mail notices        | N/Q  | proposed: none; "Más tarde" where it exists |

`CP-074`'s button that returns to "Por pagar" reads "Esperar" (`CP-122`), not "Volver": check the text id
(`purchases/screens_owed.py`, `_missing`).

## Gastos

| Screen                                                       | Kind | Volver goes to                                                  |
| ------------------------------------------------------------ | ---- | --------------------------------------------------------------- |
| GA-002 proof; GA-034 pending/search (page 1)                 | F    | Gastos menu                                                     |
| GA-004, 005, 029, 006/048/049, 028                           | S    | the question before; the first to GA-002                        |
| GA-003/007 category (first page)                             | S    | payee; when changing a category, the card                       |
| GA-011, 012, 013 files and numbers                           | W    | the expense card                                                |
| GA-041, 018, 020, 022, 023, 037+566/580/581/589/592/593, 044 | Q    | add "Después" where missing (041, 020, 022, 044, 566, 581, 589) |

## Receipts (no "Volver" anywhere)

| Screen                             | Kind | Volver goes to         |
| ---------------------------------- | ---- | ---------------------- |
| RC-003 "¿La pagaste tú?"           | Q    | add "Después"          |
| RC-006 reason; RC-021 why rejected | S    | RC-003; the claim card |
| RC-009/010 card                    | Q    | add "Después"          |
| RC-015 category                    | S    | the claim card         |
| RC-027/028/032 lists               | F    | receipts menu          |

## Bank

| Screen                       | Kind | Volver goes to                                           |
| ---------------------------- | ---- | -------------------------------------------------------- |
| BA-001/003/004/018 status    | M    | add "Salir"                                              |
| Reminder, BA-006, BA-060     | Q    | "Más tarde" on the reminder; add it to BA-006 and BA-060 |
| BA-005, BA-007 ask to resend | N    | none                                                     |

Built (2026-12-20): "Salir" (BA-107, `ban_exit`) closes the waiting step on the status screens that wait for PDFs; BA-006 has "Más tarde". BA-060 is not changed: a third answer on a held file touches the kernel's held-file timeout (owner to decide).

## Exports

| Screen                                                                       | Kind | Volver goes to                                |
| ---------------------------------------------------------------------------- | ---- | --------------------------------------------- |
| EM-001 (menu); EM-107 closed                                                 | M; F | EM-107 to EM-001                              |
| EM-006, 008, 009, 010 confirmer, place, contact                              | S    | the step before; the first to the card        |
| EM-011 shipment card                                                         | F    | EM-001                                        |
| EM-013..016, 020..023, 035, 036, 040, 043, 060, 062, 065..067, 080, 090 asks | S    | the card                                      |
| EM-017 file wait; EM-030 new version                                         | S    | the card                                      |
| EM-019, 024, 041, 045, 047, 049..051, 055, 056, 063, 064, 083, 085 results   | W    | the card                                      |
| EM-002, 003, 018, 027, 028, 054, 059, 070..076, 082, 096, 611                | Q/N  | "Aún no", "Posponer" stay; else proposed none |

Built (2026-12-20): "Volver" is `emb_back_<operation>`, which closes the open question and shows the card. EM-006 and
EM-008 sent to an admin have no card yet, so they stay without it. EM-019 sent from the mail (`mail_in.py`) and EM-024,
EM-026 (guide results) are not changed. EM-010 goes back to EM-008.

## Results

| Screen                                              | Kind | Volver goes to |
| --------------------------------------------------- | ---- | -------------- |
| RS-001/008 card, RS-020 month, RS-010 list (page 1) | F    | Results menu   |
| RS-003 exchange rate                                | S    | the card       |

Built (2026-12-20): "Volver" (`res_home_0`) on the first list page and the month opens the newest container's card, which is the module's home; the card and RS-003 stay as they are ("Otros embarques" and "Mes" are their ways out).

## Admin

| Screen                                                                   | Kind | Volver goes to                            |
| ------------------------------------------------------------------------ | ---- | ----------------------------------------- |
| AD-001                                                                   | M    | no change                                 |
| AD-002, AD-018                                                           | F    | AD-001                                    |
| AD-003/019/020 people pickers (page 1), AD-169                           | S    | the menu that opened it                   |
| AD-021..023, AD-008..015, 016, 757..767 new person                       | S    | the step before; AD-016 (saved) to people |
| AD-140 join request                                                      | Q    | add "Después"                             |
| Asks and confirms with "Cancelar" (AD-048..063, 07x, 08x, 62x, 64x, 66x) | C    | no change                                 |
| AD-801 Google link                                                       | N    | the Google screen                         |

Built (2026-12-20): "Volver" is chosen by the step in the button id (`ad_prev_<step>`, no trail) and `ad_home` on AD-002 and AD-018; the join card (AD-140, pushed and from the list) has "Después" (`ad_jlater`), and AD-169 has "Volver" to AD-002. AD-801 and the confirms stay as they are.

## Capture (invoices) and the kernel

| Screen                                                | Kind | Volver goes to                          |
| ----------------------------------------------------- | ---- | --------------------------------------- |
| BR-R03/R04/R09/D06, S10, E03, V02/03/06               | Q    | "Cancelar" stays; no "Volver"           |
| Field picker and BR-E09 value                         | S    | the summary; the picker                 |
| Portal, captcha, fetch, delivery and bounce questions | Q    | add "Después" where there is no way out |
| K-010/K-011 "¿Qué hago con el archivo?"               | Q    | "Descartar" stays                       |
| Pending list (from K-012)                             | F    | the summary                             |

Built in phase 8b: the picker's last button "Volver" shows the summary again; "Después" (BR-S11) is the last button
of BR-F13, BR-D07 and the bounce notices; BR-E09 offers at most 2 likely values (2 + "Volver" = 3 reply buttons, one tap;
with 3 values WhatsApp would send a list). The cap is one constant, `MAX_LIKELY_VALUES`.

Capture is not an ERP module: a change there is its own plan.

## Decided (owner, 2026-12-20)

1. Pushed notices (kind **N**) get no "Volver".
2. Typed questions get a "Volver" button.
3. Build order: Gastos, Sales, Purchases, Catalog, Admin, Exports, then the rest.

Plan: `docs/plan-erp-back-button.md`.
