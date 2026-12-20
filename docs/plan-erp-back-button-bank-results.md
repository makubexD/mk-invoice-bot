# "Volver" phases 7b and 7c: Bank and Results (R-K46)

Roadmap: `docs/plan-erp-back-button.md`. Screens: `docs/mockups-back-button.md` (Bank and Results tables). All new tests have an `R-K46` docstring. Tests go in `tests/unit/` or `tests/integration/` as the module's existing tests do (`test_results_module.py`, `test_bank_channels.py`: copy their imports and fixtures).

## Rules

- No trail: every way back is a plain button. Nothing saved is undone. Append the new button last. Reply buttons are 3; a fourth makes a list (10 rows max).
- Results has no menu above its home. Its home (`HOME`) is the newest container's card, so the card (RS-001/008) and the rate question (RS-003, which already has "Otros embarques" and "Mes") get no new button. "Volver" on the first page of the list (RS-010) and on the month (RS-020) opens that home.
- Bank: BA-001/003/004/018 are the status screens (module's first screen): they get "Salir" while the step waits for PDFs. BA-006 gets "Más tarde". BA-005/007 get nothing (kind N). **BA-060** (the held-file question, `kernel/held_files.py`) is **not changed**: a third answer there touches the kernel's held-file timeout and needs an owner decision; it is listed in the PR body.

## Step 1: "Volver" at the Results list and month `[worker]`

Files: `src/invoicebot/modules/results/screens_list.py`, `screens_month.py`, test file `tests/integration/test_results_back_1220.py` (or the unit test file Results already uses for screens; follow `test_results_module.py`).

- `screens_list.py`: after the page-turn buttons, when `offset == 0` append `screens.button("home", ctx.texts["RS-105"], 0)` (before the "Mes" button is fine, but keep "Mes" last as today). Later pages keep their "Volver" to page 0.
- `screens_month.py`: append `screens.button("home", ctx.texts["RS-105"], 0)` to `buttons`.
- Update existing tests that compare these button lists.
- Tests: the list's first page has a "Volver" (id `res_home_0`) and later pages still have "Volver" to page 0 (`res_list_0`); pressing the first opens the newest container's card (RS-001); the month screen has the "Volver" and pressing it opens the same card.
- Run: the Results test files only.

## Step 2: "Salir" on the bank status and "Más tarde" on BA-006 `[worker]`

Files: `src/invoicebot/modules/bank/ids.py`, `texts_es.py`, `handler.py`, `intake.py`, tests.

- `ids.py`: `EXIT = "ban_exit"`.
- `texts_es.py`: `"BA-107": "Salir"` with its `LABEL` kind and a constant `EXIT = "BA-107"`, as BA-102/106 are done.
- `handler.py`: `_status` appends a `Button(id=ids.EXIT, title=ctx.texts[EXIT])` when it set the waiting focus (gaps or unrecorded), last; `__call__` treats `ids.EXIT` like `ids.LATER` (`intake.close_own_focus`, nothing is sent).
- `intake.py` `_not_a_statement`: the buttons are the capture button (if any) plus `Button(id=ids.LATER, title=ctx.texts[LATER])`.
- Fix the existing tests that compare these button lists (`test_bank_channels.py`, `test_bank_edge*.py`, `test_bank_any_time.py`).
- Tests: while waiting the status has "Salir" last and pressing it closes the bank focus with no reply; with nothing missing there is no "Salir"; BA-006 carries "Más tarde" and pressing it closes the focus with no reply.
- Run: `uv run pytest -q` on the bank test files that mention these buttons.

## Step 3: spec and finish `[inline: review and merge]`

Files: `specs/erp/` receipts-style requirement R-K46 note if the earlier phases listed their screens there (follow phase 7a's docs commit); `docs/mockups-back-button.md` (mark Bank and Results built, BA-060 left).

Run ruff, mypy and lint-imports; the `py-code-reviewer`; PR; merge on `pr-ready` 0.
