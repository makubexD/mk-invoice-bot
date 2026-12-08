# ERP code health, second pass

The "Left for a next pass" list of `docs/plan-erp-code-health.md`. Behaviour and user texts do not change; existing
tests pass unchanged. No migration, no deploy.

## Not in this pass

- **Already done:** `exports/screens.py` uses `ScreenTable`, and `exports/audit.py` takes `kernel.store.By`.
- **Later, `cli.py` and `json_or_none`:** `cli.py` is being edited by `erp/admin-modules` and `erp/reimbursements`.
- **Later, `_Started` and `_ViewSteps`:** `app.py` is being edited by the same two lanes.

- **Not on the list:** `modules/results` keeps its own plain `SCREENS` and `STEPS` and writes into them;
  `results/module.py` is in the admin-modules lane.

## Step 1: Sales takes the kernel's `today` `[inline: owner rule, no DeepSeek worker]`

Files: `src/invoicebot/modules/sales/screens_pay.py`.
Change: delete its copy of `today` and import `today` from `kernel/screens.py`.
Test: `uv run pytest -q tests/integration/test_sales_payments.py tests/integration/test_sales_pay_ask.py`

## Step 2: A screen table is read only from outside `[inline: owner rule, no DeepSeek worker]`

Files: `src/invoicebot/kernel/screens.py`, `tests/unit/test_kernel_screens.py`.
Change: `ScreenTable.screens` and `steps` are `MappingProxyType` views; only `screen()` and `step()` add, so the
duplicate check cannot be skipped.
Cases: writing a name into `screens` raises `TypeError`; the same for `steps`.
Test: `uv run pytest -q tests/unit/test_kernel_screens.py && uv run mypy src`

## Step 3: Prove the other XML parser limits `[inline: owner rule, no DeepSeek worker]`

Files: `tests/unit/test_xml_parser.py`.
Cases (R-2.12): a document naming an external DTD file parses without loading it (`docinfo.externalDTD` is None); a
document nested 300 deep raises `XMLSyntaxError`.
`no_network` gets no test of its own: with no DTD loaded and no entity resolved, nothing asks for the network.
Test: `uv run pytest -q tests/unit/test_xml_parser.py`

## Done (2026-12-08)

All three steps built. Full suite: 11135 passed. The review's three low findings are fixed, among them two more
copies of `today` in the sales price and send screens.

Left for a next pass: the two items under "Later" above, and `modules/results` onto `ScreenTable`.
