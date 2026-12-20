# "Volver" phase 7a: Receipts (R-K46)

Roadmap: `docs/plan-erp-back-button.md`. Screens: `docs/mockups-back-button.md` (Receipts table). Phase 7b (Bank) and 7c (Results) get their own plans and PRs when they start. All new tests have an `R-K46` docstring. Code is in `src/invoicebot/modules/receipts/`; tests in `tests/integration/test_receipts_back_1220.py`, built like `test_receipts_flow.py` (same imports and fixtures).

## Rules

- No trail: every way back is fixed, so each is a plain button that names the claim (`TABLE.button("<name>", title, claim_id)`). "Volver" is the existing `BUTTON_BACK` (RC-043); no new "Volver" text.
- A button that opens another screen first ends the focus of the question it leaves (`ctx.close_focus()`), so a later typed text is not taken by the old question.
- Nothing saved is undone. Append the new button last. WhatsApp reply buttons are 3; a fourth makes a list, so check the counts below.
- Lists RC-027/028/032: the list is the module's home (`HOME`), there is no menu above it, so no change. Rows already open a card.

## Screens

| Screen                               | Sent by                         | New button                   | Opens                                                                                                                                                 |
| ------------------------------------ | ------------------------------- | ---------------------------- | ----------------------------------------------------------------------------------------------------------------------------------------------------- |
| RC-003 "¿La pagaste tú?"             | `listing._show`, `screens._ask` | "Después" (`rc_later`)       | says it stays pending (`LATER`, RC-045); touches nothing                                                                                              |
| RC-006 reason (focus `reason`)       | `screens._answer`               | "Volver" (`rc_askpaid_<id>`) | closes focus, asks RC-003 again; the claim must still be `ASKING` and the sender's own, else `SETTLED`                                                |
| RC-009/010 admin card                | `screens.send_card`             | "Después" (`rc_later`)       | same `LATER` reply                                                                                                                                    |
| RC-021 why rejected (focus `reject`) | `approval._ask_reason`          | "Volver" (`rc_card_<id>`)    | closes focus, shows the card again to the person who pressed (`send_card(ctx, seams, claim, (ctx.person,))`); claim must be `PENDING`, else `SETTLED` |
| RC-015 category, first page only     | `approval._ask_category`        | "Volver" (`rc_card_<id>`)    | same as above; later pages keep their own "Volver" to page 1                                                                                          |

Button counts: RC-003 has 2 + Después = 3; the card has 2 + Después = 3; RC-021 has 1 + Volver = 2; RC-015 page 1 has 8 + "Más categorías" + Volver = 10 (a list, within the limit).

## Step 1: texts and the "Después" screen `[worker]`

Files: `texts_es.py`, `screens.py`.

- `texts_es.py`: add `BUTTON_LATER = "RC-044"` ("Después") and `LATER = "RC-045"` ("Queda pendiente. Toca uno de los botones del mensaje cuando quieras."), their entries in the texts mapping, `BUTTON_LATER` in the `LABEL` kinds tuple, and `LATER` next to the other message ids as the file does for them.
- `screens.py`: `@TABLE.screen("later")` replying `t.LATER` (touches no state, docstring cites R-K46); `later_button(texts)` returning `TABLE.button("later", texts[t.BUTTON_LATER])`; `paid_buttons` appends it; the `buttons` tuple in `send_card` appends it.
- Fix existing tests that compare these button lists (`tests/integration/test_receipts_*.py`, `test_erp_receipt_users.py`, `test_live_run_receipts.py`).
- Test: `tests/integration/test_receipts_back_1220.py` with: pressing "Después" on RC-003 replies `LATER` and leaves the claim `ASKING` with no focus change; the same on the admin card leaves the claim `PENDING`.
- Run: `uv run pytest -q tests/integration/test_receipts_back_1220.py tests/integration/test_receipts_flow.py`.

## Step 2: "Volver" at the reason question `[worker]`

Files: `screens.py`, test file.

- `_answer` sends `ASK_REASON` with one button `TABLE.button("askpaid", texts[BUTTON_BACK], claim.id)`; the re-ask inside `_reason` (wrong input) keeps it too. New screen `askpaid`: `_own` claim in state `ASKING`, else reply `SETTLED`; close the focus; reply `ASK_PAID` with `paid_buttons` and `values_of(claim)`.
- Tests: Volver at the reason asks "¿La pagaste tú?" again with no focus left; typing after it does not submit the claim; pressing "No la pagué yo" then asks the reason again and a typed line submits; Volver on a claim already submitted replies `SETTLED`; another person's claim replies `SETTLED`.
- Run: the test file and `test_receipts_flow.py`.

## Step 3: "Volver" at the rejection reason and the category `[worker]`

Files: `approval.py`, test file.

- `_ask_reason` sends `(skip, back)` with `back = TABLE.button("card", texts[BUTTON_BACK], claim_id)`. `_ask_category` appends the same button when `start == 0` and categories exist. New screen `card`: `_pending(ctx, seams, arg)` else `SETTLED`; `close_question` of the reject focus (use the existing `_close_question`); `send_card(ctx, seams, claim, (ctx.person,))`.
- Tests: Volver at the rejection reason shows the card again and a later typed line rejects nothing; Volver on the first category page shows the card, then "Aprobar" works again; page 2 has no card button (only its page "Volver"); a claim already decided replies `SETTLED`.
- Run: the test file and `test_receipts_flow.py`, `test_receipts_walk_1215.py`.

## Step 4: spec and docs `[worker]`

Files: `specs/erp/receipts/spec.md` (the screens table, add RC-044/045), `docs/plan-erp-back-button.md` (phase 7: write "7a Receipts done", Bank and Results still open), `docs/mockups-back-button.md` only if it lists the lists as changed.

- Run: `uv run ruff format --check` on docs is not needed; the repo's formatter (`npx prettier --write` on the changed md files).

## Step 5: finish `[inline: review and merge]`

Ruff, mypy, lint-imports and the touched tests; push; PR; `py-code-reviewer`; `gh pr checks --watch`; merge on `pr-ready 0`.
