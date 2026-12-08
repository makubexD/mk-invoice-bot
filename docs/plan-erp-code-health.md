# ERP code health pass

Owner, 2026-12-08: reusable, understandable, well organised code. Behaviour and user texts do not change; existing
tests pass unchanged, except imports. No migration. `modules/exports` is not touched.

## Audit (2026-12-08, `src/invoicebot` on origin/main)

Layering is clean: no module imports another module except through its `api`, the kernel imports no module, and
`.importlinter` enforces both. The steps below are the duplication and size items worth their risk.

**Left alone, other lanes are editing them:** the files E6a (#183) changes outside `modules/exports` (among them
`sales/records.py`, `drive.py`, `screens_pay.py`, `kernel/registry.py`, `front_door.py`, `erp_seams.py`), and the
purchases mail fixes' `purchases/mail_events.py`, `purchases/texts_es.py` and `kernel/mail_send.py`.

**Considered and skipped:**

- The modules' `drive.py`, `ids.py` and `settings.py`: they look alike but hold each module's own names, keys and
  filing rules, which change for different reasons.
- `money()` in catalog and expenses: they print USD differently (`US$`, `USD`), so one home would change a text.
- Per-line catalog reads in the purchases and sales screens and summaries: a handful of rows, not a measured hot path.
- Splitting `app.py` and `cli.py` into files: tests patch names by module path.
- Second copies with separate reasons to change (accent stripping, the two Graph clients' constructors, the pipeline's
  two `_reply` helpers).

## Step 1: One hardened XML parser `[inline: owner rule, no DeepSeek worker]`

Files: `src/invoicebot/xml_parser.py` (new), `extract/ubl.py`, `sinks/xlsx_patch.py`, `tests/unit/test_xml_parser.py`.
Change: the parser options that keep untrusted XML safe (R-2.12) live once, in `hardened_parser()`.
Test: `uv run pytest -q tests/unit/test_xml_parser.py tests/unit/test_extract_ubl.py tests/unit/test_sinks_xlsx_patch.py`

## Step 2: One "JSON body or None" reader `[inline: owner rule, no DeepSeek worker]`

Files: `net/http.py`, `channels/telegram/client.py`, `channels/whatsapp/client.py` and its importers,
`sinks/onedrive.py`, `sinks/mailer_graph.py`, `tests/unit/test_net_http.py`.
Change: four copies become `json_or_none(response)` in `net/http.py`.
Test: `uv run pytest -q tests/unit/test_net_http.py tests/unit/test_telegram_client.py tests/unit/test_whatsapp_client.py tests/unit/test_sinks_onedrive.py tests/unit/test_sinks_mailer_graph.py`

## Step 3: One Telegram integer reader and one stored-overrides reader `[inline: owner rule, no DeepSeek worker]`

Files: `channels/telegram/client.py`, `parse.py`, `setup.py`, `store/flow_b.py`, `pipeline/overrides.py`, `pipeline/deliver.py`.
Change: `int_value` (three copies) and `stored_overrides` (R-7.4, two copies) are public in one module and imported
(`channels/telegram/client.py` and `store/flow_b.py`, which their users already import).
Test: `uv run pytest -q tests/unit/test_telegram_parse.py tests/unit/test_telegram_client.py tests/unit/test_telegram_setup.py tests/integration/test_pipeline_overrides.py tests/integration/test_pipeline_deliver.py`

## Step 4: A kernel screen table, used by expenses `[inline: shared design]`

Files: `kernel/screens.py` (new), `modules/expenses/screens.py`, `handler.py`, `screens_proof.py`,
`tests/unit/test_kernel_screens.py`.
Change: `ScreenTable` holds a module's button screens and typed steps, registers them (a second screen of one name
raises), builds its buttons and dispatches a message to a screen, else the home. `today(ctx)` is the message's date in
the owner's time zone. Expenses keeps its names (`SCREENS`, `screen`, `button`), and keeps its rule that a message
with a file is never read as the menu command.
Test: `uv run pytest -q tests/unit/test_kernel_screens.py tests/integration/test_expenses_new_channels.py tests/integration/test_expenses_card_channels.py`

## Step 5: Sales uses the screen table `[inline: shared design]`

Files: `modules/sales/screens.py`, `handler.py`.
Test: `uv run pytest -q tests/integration/test_sales_new.py tests/integration/test_sales_card.py`

## Step 6: Split the app's runtime wiring `[inline: judgment on the wiring order]`

Files: `app.py`.
Change: `_runtime` (171 lines) keeps the start checks, clients and lifetimes; building the job handlers and the
background tasks move to their own functions in the same module. Same order of effects.
Test: `uv run pytest -q tests/unit/test_app.py tests/unit/test_app_wiring.py tests/unit/test_app_erp.py tests/integration/test_app_channels.py tests/integration/test_app_reload.py`

## Step 7: Purchases uses the screen table; one `By` `[inline: shared design]`

Only after the purchases mail fixes are merged: merge origin/main first.
Files: `modules/purchases/screens.py`, `handler.py`, `audit.py`, `modules/sales/audit.py`, `kernel/store.py`.
Change: purchases takes the table and `today`; `By` (who changes, and when) moves to `kernel/store.py` and both
modules' `audit.py` re-export it.
Test: `uv run pytest -q tests/integration/test_purchases_new.py tests/integration/test_purchases_card.py tests/integration/test_sales_records.py`

## Done (2026-12-08)

All seven steps built. Full suite: 10325 passed, 93% coverage. A trial merge with E6a (#183) is clean and its exports
and sales tests pass.

Left for a next pass:

- E6a's `exports/screens.py` can take `ScreenTable`; its audit can take `kernel.store.By`.
- The sales `screens_pay.today` copy stayed: E6a edits that file.
- `cli.py` still reads three response bodies inline, not with `json_or_none`.
- `SCREENS` and `STEPS` are plain dicts, so a direct write would skip the duplicate check.
- `_Started` in `app.py` repeats most of `_ViewSteps`' fields.
- `test_xml_parser.py` proves only that entities are not expanded.
