# "Volver" phase 2: Sales (R-K46)

Roadmap and mechanism: `docs/plan-erp-back-button.md`. Screens: `docs/mockups-back-button.md`. All new tests have an `R-K46` docstring. `sales/` is `src/invoicebot/modules/sales/`; test files are in `tests/integration/`. R-K46 is already in the spec (phase 1). No new texts: `VE-139` is "Volver", `VE-143` is "Cancelar".

## Rules for every step

- Where the way back is fixed, "Volver" is a plain button that names the quotation. Only the payment flow, whose state has an `ask` token, uses the trail (steps 9 to 11).
- A WhatsApp list holds 10 rows, and reply buttons are 3 (a fourth makes a list). No message may carry two buttons with the same id.
- A screen "Volver" opens must end or replace the focus of the question it leaves, so a later typed text is not taken by the old question.
- Nothing saved is undone.
- Append "Volver" as the last button. Existing tests that compare button lists for a changed screen are updated in the same step.

## Screens today

| Screen                                    | Sent by                                              | Buttons / typed input today                                  | Focus                          | "Volver" (step)         |
| ----------------------------------------- | ---------------------------------------------------- | ------------------------------------------------------------ | ------------------------------ | ----------------------- |
| VE-002                                    | `screens_new.ask_customer`                           | none / name                                                  | `new_customer` `{from?}`       | menu (1)                |
| VE-005                                    | `screens_new._show_hits`                             | none / name                                                  | `new_customer`                 | menu (1)                |
| VE-004                                    | `_show_hits`                                         | 8 customers, Más, Volver to page 1 / name                    | `new_customer` `{text, from?}` | VE-002 on page 1 (1)    |
| VE-003                                    | `_confirm`                                           | Es este, Otro cliente                                        | `new_confirm`                  | already there           |
| VE-006                                    | `create_draft`, `screens_lines.ask_next`             | none / lines                                                 | `lines` `{quote}`              | menu (2)                |
| VE-007                                    | `ask_next`                                           | Poner precios ya, Pedir a proveedor?, Salir                  | `lines` or none                | VE-006 (2)              |
| VE-009                                    | `ask_next`                                           | Crear, Parecidos, Quitar                                     | `lines`                        | VE-006 (2)              |
| VE-013                                    | `_offer`                                             | up to 8 products, Crear, Quitar                              | `lines`                        | VE-006 (2)              |
| VE-008                                    | `screens_lines._typed`, `screens_send._typed_lines`  | none / lines                                                 | `lines` or `send_quantities`   | VE-006 (3)              |
| VE-010                                    | `_make`, `_named`                                    | none / name                                                  | `product_name` `{quote, line}` | VE-006 (3)              |
| VE-011                                    | `_categories`                                        | 8 categories, Más / Volver                                   | `product_category`             | VE-006 (3)              |
| VE-012                                    | `_create`                                            | notice, the next question follows                            | none of its own                | none                    |
| VE-018, 019                               | `screens_prices._show`                               | Usar sugerido, margen, Escribir precios                      | not set                        | lines (4)               |
| VE-020                                    | `_show`, `_rated`                                    | margen, precios / T.C.                                       | `price_rate`                   | lines (4)               |
| VE-021, 022                               | `_adjust`, `_adjusted`                               | none / margin                                                | `price_adjust`                 | price summary (4)       |
| VE-023                                    | `_type_all`, `_typed_all`, `_save`                   | none / prices                                                | `price_all`                    | price summary (4)       |
| VE-028                                    | `_ask_price`, `_typed_one`                           | none / price                                                 | `price_one` `{quote, line}`    | price summary (4)       |
| VE-029                                    | `screens_send.ask_terms`                             | Dejar, Cambiar                                               | closed                         | edit menu (5)           |
| VE-030                                    | `_change_terms`, `_typed_terms`                      | none / text                                                  | `send_terms`                   | edit menu (5)           |
| VE-034                                    | `_ask_days`                                          | none / days                                                  | `send_validity`                | edit menu (5)           |
| VE-035                                    | `_ask_language`                                      | one per template                                             | unchanged                      | edit menu (5)           |
| VE-036                                    | `_change_lines`, `_typed_lines`, `blocked`           | none / lines                                                 | `send_quantities`              | edit menu (5)           |
| VE-027                                    | `screens_send.blocked`                               | Escribir precio, Pedir?, Quitar línea                        | unchanged                      | card (6)                |
| VE-032                                    | `screens_send._card`                                 | Enviar, Editar, Ver PDF                                      | closed                         | list (6)                |
| VE-087                                    | `send._ask_address`, `_typed_address`                | none / address                                               | `send_address`                 | card (7)                |
| VE-040                                    | `send._show_edit`                                    | Enviar así, Ver PDF, Cancelar (send card)                    | closed                         | already there           |
| VE-082                                    | `screens_cancel._ask_money`                          | three money choices                                          | closed                         | card (8)                |
| VE-069 (cancel)                           | `screens_cancel._ask_note`                           | none / note                                                  | `cancel_note`                  | card (8)                |
| VE-085                                    | `_offer_purchases`                                   | purchases, Más/Volver, Dejarlas (card)                       | closed                         | already there           |
| VE-054, 075                               | `screens_pay.ask_amount`                             | none / amount                                                | `pay_amount`                   | card (9)                |
| VE-055                                    | `_ask_account`                                       | up to 10 accounts                                            | `pay_account`                  | question before (9)     |
| VE-056                                    | `_ask_account_amount`                                | none / amount                                                | `pay_account_amount`           | question before (9)     |
| VE-057, 058                               | `_ask_proof`                                         | none / file                                                  | `pay_proof`                    | question before (10)    |
| VE-068                                    | `_after_account`                                     | one per reply file, or a file                                | `pay_proof`                    | question before (10)    |
| VE-078                                    | `_sent_proof`                                        | none / file                                                  | `pay_proof`                    | question before (10)    |
| VE-059                                    | `screens_pay.show`                                   | Confirmar, Cambiar fecha, Cambiar                            | `pay_confirm`                  | question before (10)    |
| VE-060                                    | `_ask_date`                                          | none / date                                                  | `pay_date`                     | VE-059 (10)             |
| VE-064, 066                               | `split._ask_part`, `_typed_part`                     | none / amount                                                | `pay_part`                     | question before (11)    |
| VE-063                                    | `split._over`                                        | Repartir?, Queda a favor, Corregir monto                     | `pay_over`                     | "Cancelar" to card (11) |
| VE-065                                    | `split._check`                                       | Confirmar, Cambiar                                           | `pay_split`                    | "Cancelar" to card (11) |
| VE-061, 062, 067, 095, 096, 100           | `screens_pay._answer_after_commit`                   | Corregir monto; 061/095 also Sigue debiendo, Cerrar con nota | closed                         | card (12)               |
| VE-069 (close)                            | `screens_pay._ask_note`                              | none / note                                                  | `pay_close_note` `{quote}`     | card (12)               |
| VE-053, 014, 044..048, 527, 538, 086, 179 | `screens_card`, `requests`, `replies`, `mail_events` | their own actions                                            | -                              | none (decided)          |

## Step 1: "Volver" on the customer questions `[worker]`

Files: `sales/screens_new.py`, `test_sales_new.py`, `test_sales_walk_2.py`.

- `ask_customer` (VE-002) and the VE-005 reply in `_show_hits`: `buttons=(button("home", ctx.texts["VE-139"]),)`.
- VE-004 in `_show_hits`: when `offset == 0`, append `button("new", ctx.texts["VE-139"], "" if source is None else source)` after the turns, `source` being `_source(ctx)`. Read it before `set_focus`. Later pages keep only their R-K45 "Volver". `_PAGE` stays 8 (8 + "Más" + "Volver" = 10).
- VE-003 is unchanged: "Otro cliente" already asks VE-002, and a second button with the id `ven_new...` would be a duplicate.

Tests: VE-002 and VE-005 have "Volver" that answers VE-001; VE-004 page 1 has "Volver" that asks VE-002, at most 10 rows; page 2 has exactly one "Volver", to page 1; while copying a quotation, "Volver" on VE-004 then picking a customer still copies.

Test: `uv run pytest -q tests/integration/test_sales_new.py tests/integration/test_sales_walk_2.py`

## Step 2: "Volver" on the lines and product choices `[worker]`

Files: `sales/screens_lines.py`, `sales/screens_new.py`, `test_sales_match.py`.

- `screens_lines.py`: add
  `async def ask_lines(ctx: ModuleContext, quote: records.Quote) -> None`: `set_focus(LINES, {"quote": quote.id})`, then reply `VE-006` with `record=quote.number` and `button("home", ctx.texts["VE-139"])`.
  Add `@screen("lines")`: `drafts.draft_or_card(ctx, seams, msg, arg)`, return on None, else `ask_lines`.
- `ask_next`: the `not kept` branch calls `ask_lines`.
- `screens_new.create_draft`: VE-006 gets the same `home` button; its focus condition is unchanged.
- VE-007: `ready` gets a last `button("lines", ctx.texts["VE-139"], quote.id)`.
- VE-009: the same button as a fourth.
- `_offer` (VE-013): the same button, and candidates are cut to `_OFFER_ROWS = 7` (`catalog_api.CANDIDATES_MAX` is 8; with Crear, Quitar and Volver that is 11 rows).

Tests: VE-006 "Volver" answers VE-001 and the draft is still there; VE-007, VE-009 and VE-013 "Volver" asks VE-006 and the saved lines are unchanged; VE-013 with 8 candidates has 10 rows; "Volver" on a quotation that is no longer a draft shows its card.

Test: `uv run pytest -q tests/integration/test_sales_match.py tests/integration/test_sales_new.py`

## Step 3: "Volver" while creating a product `[worker]`

Files: `sales/screens_lines.py`, `test_sales_match.py`.

- `_make` and the retry in `_named` (VE-010): `buttons=(button("lines", ctx.texts["VE-139"], quote_id),)`, `quote_id` from the focus state. Keep mypy strict: no `assert`.
- `_categories`: when `offset == 0`, append that button (quote id from `ctx.focus.state["quote"]`). Later pages keep their R-K45 row.
- `_typed`: when `typed.unread` and not `typed.lines`, the last VE-008 gets `button("lines", ..., quote.id)`. Otherwise VE-008 has no button, the next question brings its own.
- VE-012 is a notice: unchanged.

Tests: VE-010 "Volver" asks VE-006 and a text typed next is read as lines, not as a product name; VE-011 page 1 has "Volver" and at most 10 rows, page 2 has one "Volver" to page 1; only unreadable lines give a VE-008 with "Volver".

Test: `uv run pytest -q tests/integration/test_sales_match.py`

## Step 4: "Volver" on prices and margin `[worker]`

Files: `sales/screens_prices.py`, `test_sales_prices.py`.

- New `@screen("reprice")`, the way back to the price summary:
  - `draft_or_card`, return on None.
  - `await ctx.close_focus()`.
  - Read `version = records.current_version(...)` and `records.version_lines(ctx.conn, version.id)`.
  - If no line has a `cost_pen`, there is no summary: `await SCREENS["resume"](ctx, seams, msg, arg)` (import `SCREENS` from `sales.screens`).
  - Else `_suggest_after_commit(ctx, seams, msg, quote, _Terms(margin, version.rate))`, `margin` being `version.margin_pct`, or the settings' `margin_pct` when it is None (test `is None`, 0 is a real margin).
- VE-021/022 (both sends), VE-023 (all three sends) and VE-028 (`_ask_price` and the retry in `_typed_one`): one button `reprice_<quote.id>` titled `VE-139`.
- VE-018 and VE-019: a fourth button `resume_<quote.id>` titled `VE-139`.
- VE-020 (in `_show` and the retry in `_rated`): the same `resume` button. In `_show` it is the third button. `_rated` keeps sending VE-020 with only this button.

Tests: VE-018 "Volver" shows VE-007 (or the open line question); VE-022 "Volver" shows the summary again with the margin and rate it had, and a number typed afterwards is not taken as a margin; VE-023 "Volver" keeps prices already saved; VE-028 with no cost at all: "Volver" shows VE-007, not VE-028 again. Update the title list near line 197.

Test: `uv run pytest -q tests/integration/test_sales_prices.py`

## Step 5: "Volver" on terms, days, language and lines `[worker]`

Files: `sales/screens_send.py`, `test_sales_send_card.py`.

- `_edit`: call `await ctx.close_focus()` after `draft_or_card` succeeds. Without it, a text typed at the edit menu would still change the field that "Volver" left.
- Add `def _to_edit(ctx: ModuleContext, quote: records.Quote) -> Button` = `button("edit", ctx.texts["VE-139"], quote.id)`.
- Append it to: VE-029 (`ask_terms`, third button); VE-030 (`_change_terms` and the retry in `_typed_terms`); VE-034 (`_ask_days`); VE-035 (after the language rows); VE-036 (`_change_lines`, both retries in `_typed_lines`, and `blocked` when there are no lines).

Tests: each of the five has "Volver" that shows VE-033; after "Volver" from VE-030 a typed text does not change the terms; same for days on VE-034.

Test: `uv run pytest -q tests/integration/test_sales_send_card.py tests/integration/test_sales_versions.py`

## Step 6: "Volver" on the send card and the missing price `[worker]`

Files: `sales/screens_send.py`, `test_sales_send_card.py`.

- `_card` (VE-032): fourth button `button("list", ctx.texts["VE-139"])`.
- `blocked` (VE-027): last button `button("open", ctx.texts["VE-139"], quote.id)`.

Tests: VE-032 has "Enviar", "Editar", "Ver PDF", "Volver", and "Volver" shows VE-052; VE-027 has "Volver" that shows VE-051 and removes no line. Update the lists near lines 101 and 161.

Test: `uv run pytest -q tests/integration/test_sales_send_card.py tests/integration/test_sales_send.py`

## Step 7: "Volver" on the address question `[worker]`

Files: `sales/send.py`, `test_sales_send.py`.

- `_ask_address` and the retry in `_typed_address` (VE-087): `buttons=(button("open", ctx.texts["VE-139"], quote.id),)`.

Tests: VE-087 "Volver" shows the card, the customer's addresses are unchanged, and a mail address typed afterwards is not saved.

Test: `uv run pytest -q tests/integration/test_sales_send.py tests/integration/test_sales_mail_events.py`

## Step 8: "Volver" on the cancel questions `[worker]`

Files: `sales/screens_cancel.py`, `test_sales_cancel.py`.

- `_ask_money` (VE-082): fourth button `button("open", ctx.texts["VE-139"], quote.id)`.
- `_ask_note` (VE-069): that button alone.
- VE-080, VE-081 (they have "Volver") and VE-085 (it has "Dejarlas") are unchanged.

Tests: each of VE-082 and VE-069 has "Volver" that shows the card; the quotation is not cancelled; a note typed afterwards cancels nothing.

Test: `uv run pytest -q tests/integration/test_sales_cancel.py`

## Step 9: the trail in the payment flow; amount and account `[worker]`

Files: `sales/screens_pay.py`, `test_sales_pay_ask.py`.

Reference: `ask_at`, `back_row` and `@screen("back")` in `modules/expenses/screens.py` and `screens_proof.py`.

- Add `async def ask_at(ctx: ModuleContext, step_name: str, draft: Draft, *, same_flow: bool = False) -> None`:
  - `current` is `(ctx.focus.step, ctx.focus.state)` only when there is a focus and `ctx.focus.module == ctx.module.name`.
  - With `same_flow` and a `current`, replace `current`'s `ask` with `draft["ask"]` (step 11 uses it).
  - `await ctx.set_focus(step_name, with_trail(current, step_name, draft))` (`with_trail`, `step_back` from `invoicebot.kernel.screens`).
- Every `ctx.set_focus` of a `pay_*` step in this file uses `ask_at`: `ask_amount`, `_ask_account`, `_ask_account_amount`, `_ask_proof`, `_after_account`, `_sent_proof`, `show`, `_ask_date`. The close note (`_ask_note`) stays on `set_focus`, it has no `ask`.
- `open_draft`: the returned draft drops the keys `trail` and `field` (the trail is read from the focus, never carried in the draft). Its first condition also returns home when `ctx.focus.module != ctx.module.name`.
- Add `def back_row(ctx: ModuleContext, quote_id: int) -> Button`: raise `RuntimeError` without a focus; `trail = focus.state.get("trail") or []`. Empty: `button("open", ctx.texts["VE-139"], quote_id)`. Else `button("pback", ctx.texts["VE-139"], f"{quote_id}_{len(trail)}.{focus.step}_{focus.state['ask']}")`. Call it after `ask_at`.
- Add `@screen("pback")`, `arg` = `<quote>_<len>.<step>_<ask>`:
  - `quote_arg, _, rest = arg.partition("_")`.
  - If there is no focus, it is another module's, or its step does not start with `pay_` or `"ask"` is not in its state (the close note has none; read it with `.get`), or `str(focus.state.get("quote")) != quote_arg`: `await SCREENS["open"](ctx, seams, msg, quote_arg)`. Never go to home, which would take another module's focus.
  - If `rest != f"{len(trail)}.{step}_{ask}"`: `await ask_again(ctx, seams, msg)` (an old or second press goes back at most once).
  - `previous = step_back(state)`. None: open the card. Else `await ctx.set_focus(*previous)` and `await ask_again(ctx, seams, msg)`.
- `ask_again`: add an `ACCOUNT_AMOUNT` branch. Today it falls into `_ask_account`, which would turn "Volver" to VE-056 into VE-055. The branch calls `_ask_account_amount` with `account_of(...)`, or `_ask_account` when that is None.
- VE-054, VE-075 and VE-056 get `buttons=(back_row(ctx, quote.id),)`. VE-055 appends it to its rows.
- `accounts()` and `_ACCOUNT_ROWS` stay as they are (`account_of` uses them to validate). Only the rows `_ask_account` lists are cut to 9, to leave room for "Volver", with a `shortcut:` comment.

Tests: VE-054 and VE-075 "Volver" show the card, nothing saved; type the amount, "Volver" on VE-055 asks VE-054 again; an account of another currency, then VE-056 "Volver" asks VE-055; pressing the same "Volver" twice goes back once; "Volver" pressed while another module holds the focus shows the card and leaves that focus; 10 configured accounts give at most 10 rows; "Cambiar" on VE-059 gives a VE-054 whose "Volver" goes to the card.

Test: `uv run pytest -q tests/integration/test_sales_pay_ask.py tests/integration/test_sales_payments.py tests/integration/test_sales_correct.py`

## Step 10: "Volver" on evidence, confirm and date `[worker]`

Files: `sales/screens_pay.py`, `test_sales_pay_ask.py`.

- Move the VE-068 list into `_ask_proof`: after `ask_at(PROOF)`, if `draft` has `event` and that reply has more than one attachment, send VE-068 with the file rows plus `back_row`; else VE-057/058 with `back_row`. So going back to the evidence shows the same question. `_after_account` keeps the one-file case (`_with_reply_file`, which asks nothing) and otherwise calls `_ask_proof`.
- File rows are cut to `_FILE_ROWS = 9`, with a `shortcut:` comment (a tenth file can still be sent in the chat).
- VE-078 (`_sent_proof`): `back_row`.
- VE-059 (`show`): `(*_confirm_buttons(ctx, draft), back_row(ctx, quote.id))`, four buttons, so a list.
- VE-060 (`_ask_date`): `back_row`.
- Stale summary guard: with one `ask` for the whole flow, an old "Confirmar" could save values the person has since changed. `show` sets `draft["shown"] = new_ask()` before `ask_at`; `_confirm_buttons` puts `draft["shown"]` (not `ask`) in the three ids; `confirming` compares `arg` with `str(draft.get("shown"))`. Test: at VE-059, go back, change the amount, reach VE-059 again, press the first "Confirmar": nothing is written and the current summary is shown.

Tests: VE-057 and VE-078 "Volver" ask VE-055 (or VE-056 when that was asked); VE-059 "Volver" asks the evidence again, and after a single reply file it asks VE-055 without taking the file again; VE-060 "Volver" shows VE-059; with several reply files "Volver" from VE-059 shows VE-068; 12 reply files give 10 rows; nothing is written before "Confirmar". Update the title list near line 55.

Test: `uv run pytest -q tests/integration/test_sales_pay_ask.py tests/integration/test_sales_payments.py tests/integration/test_sales_replies.py tests/integration/test_sales_correct.py`

## Step 11: split payments `[worker]`

Files: `sales/split.py`, `test_sales_split.py`.

- Every `ctx.set_focus` (`_over`, `_ask_part`, the VE-066 branch, `_check`) uses `screens_pay.ask_at`.
- `pay_part` is one step asked several times. Its state gets `"field": str(len(draft["parts"]))`, in `_ask_part` and in the VE-066 branch (`"0"`), so the trail tells the parts apart. Do not put `field` in the draft passed on to `_check`.
- `_start` gives the draft a new `ask`, which would empty the trail: its first `_ask_part` calls `ask_at(..., same_flow=True)` (pass a `same_flow: bool = False` argument through `_ask_part`).
- VE-064 and VE-066 get `screens_pay.back_row(ctx, quote.id)`.
- VE-063 and VE-065 get a last button `button("open", ctx.texts["VE-143"], quote.id)` ("Cancelar": shows the card and drops the draft).
- Same stale guard as step 10: `_over` and `_check` set `draft["shown"] = new_ask()` before `ask_at`; `pfavor`, `pshare` and `psok` carry and check `shown` instead of `ask`. Test: after "Volver" and a changed amount, the old "Queda a favor" and "Confirmar" write nothing.

Tests: with three quotations, VE-064 for the second part, "Volver" asks the first part again and the second is dropped; "Volver" on the first part shows VE-063; "Cambiar" on VE-065 then "Volver" shows VE-063, not VE-065; VE-066 "Volver" goes before the first part; "Cancelar" on VE-063 and VE-065 shows the card and writes nothing; an old "Confirmar" afterwards writes nothing. Update the title list near line 138.

Test: `uv run pytest -q tests/integration/test_sales_split.py tests/integration/test_sales_correct.py`

## Step 12: saved payments and the close note `[worker]`

Files: `sales/screens_pay.py`, `test_sales_payments.py`, `test_sales_close.py`.

- `_answer_after_commit`: when the answer does not get `_owing_buttons`, append `button("open", ctx.texts["VE-139"], quote.id)` after "Corregir monto". VE-061 and VE-095 keep their three buttons, "Sigue debiendo" already opens the card. The Drive-down texts share the buttons.
- `_ask_note` (VE-069): `buttons=(button("open", ctx.texts["VE-139"], quote.id),)`.

Tests: VE-062 and VE-067 (and their Drive-down texts) have "Volver" that shows the card and the payment stays; VE-061 is unchanged; VE-069 "Volver" shows the card, the balance stays open, a note typed afterwards closes nothing. Update the list near line 215 of `test_sales_payments.py`.

Test: `uv run pytest -q tests/integration/test_sales_payments.py tests/integration/test_sales_close.py`

## Step 13: the other Sales tests and the roadmap `[inline: depends on every step]`

Files: `docs/plan-erp-back-button.md`, plus any test file that still expects an old button list.

- In `screens_lines.py`: `ask_next`'s no-lines branch calls `ask_lines` only when the focus is None or this module's, and `_OFFER_ROWS` gets a `shortcut:` comment (the 8th candidate is not listed; typing its exact name still matches it).
- Run the Sales test files only (the full suite runs in CI) and fix what still compares old button lists (likely `test_live_run_sales.py`, `test_sales_stale_draft.py`, `test_sales_mail_events.py`, `test_sales_walk_2.py`, `test_sales_card.py`, `test_sales_channels.py`).
- Roadmap: phase 2 gets this plan's name and "done" with the date.

Test: `uv run pytest -q tests/integration/test_sales_*.py tests/integration/test_live_run_sales.py`

## Open points

- VE-003, VE-040, VE-085, VE-061/095 already have a way back ("Otro cliente", "Cancelar", "Dejarlas", "Sigue debiendo"): nothing added.
- VE-069 (close note) goes to the card, not to the balance question: nothing can re-send that answer today.
- VE-027 goes to the quotation card (it comes from sending). VE-012 is a notice: no button.
- VE-091 and VE-076/077 are not in the mock-up: nothing added.
- `ask_at` will be in two modules; move it to the kernel when Purchases needs it.
- File waits (VE-057, 058, 068) and the four-button VE-032 should be tried on a phone.
