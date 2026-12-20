# Plan: E10 tax trail, phase A

Spec: `specs/erp/tax/spec.md` (R-TX1 to R-TX11, E-D770 to E-D777). Texts: `src/invoicebot/modules/tax/texts_es.py`
(written; change no wording). The module is `tax`, area `admin`, command `/impuestos`, button prefix `imp_`, off by
default. Model the module on `modules/results/` (package shape, `screens.TABLE` dispatch) and `modules/bank/`
(settings, files). Tests are flat: `tests/unit/test_tax_*.py`, `tests/integration/test_tax_*.py`; every test
docstring starts with its requirement ID. Run only the step's own tests plus `uv run ruff check src tests migrations`,
`uv run ruff format --check src tests migrations`, `uv run mypy src`, `uv run lint-imports`. Never the full suite.

## Step 1: tables and store functions `[worker]`

Files: `migrations/versions/0076_tax_trail.py`, `src/invoicebot/modules/tax/__init__.py`,
`src/invoicebot/modules/tax/records.py`, `tests/integration/test_tax_records.py`.

Migration (plain SQL via `op.execute`, down_revision = the current single head):

- `tax_months(id identity PK, year smallint, month smallint CHECK 1..12, amount numeric(14,2) NULL CHECK (amount >= 0),
UNIQUE(year, month))`
- `tax_refunds(id identity PK, year smallint, month smallint CHECK 1..12, amount numeric(14,2) CHECK (amount > 0),
filed_on date, state text CHECK IN ('filed','approved','rejected','paid'), decided_on date NULL)`, plus a unique
  index on (year, month) WHERE state <> 'rejected'.
- `tax_links(book_row_id bigint PRIMARY KEY, month_id bigint NULL REFERENCES tax_months, refund_id bigint NULL
REFERENCES tax_refunds, CHECK (num_nonnulls(month_id, refund_id) = 1))`
- `tax_files(id identity PK, month_id NULL FK, refund_id NULL FK, kind text CHECK IN ('guide','proof','refund'),
drive_file_id text, name text, added_by text, added_at timestamptz DEFAULT now(),
CHECK (num_nonnulls(month_id, refund_id) = 1), CHECK ((kind = 'refund') = (refund_id IS NOT NULL)))`

`records.py`: frozen dataclasses and async functions taking the caller's connection, never committing:
`month_id(conn, year, month) -> int` (get or create); `set_amount(conn, year, month, amount)`;
`months(conn, year) -> list[Month]` and `get_month(conn, year, month) -> Month`, where `Month(year, month, amount:
Decimal | None, row_ids: tuple[int, ...], guides: tuple[str, ...], proofs: tuple[str, ...])` holds file names, newest
last; `link_month(conn, row_id, year, month) -> bool` and `link_refund(conn, row_id, refund_id) -> bool` (False when
the row is already linked); `linked_rows(conn) -> set[int]`; `add_file(conn, kind, drive_file_id, name, person,
*, month_id=None, refund_id=None)`; `file_count(conn, month_id, kind) -> int`;
`add_refund(conn, year, month, amount, filed_on) -> int | None` (None when a live one exists);
`refunds(conn) -> list[Refund]` newest month first; `get_refund(conn, refund_id) -> Refund | None`;
`refund_files(conn, refund_id) -> list[str]`;
`decide_refund(conn, refund_id, state, on) -> bool`: 'approved' only from 'filed'; 'rejected' and 'paid' from
'filed' or 'approved'; anything else returns False.

Tests (real Postgres): month_id twice gives one row; get_month of an unknown month is empty and creates nothing;
a row linked to a month cannot be linked again (month or refund) → False; second live refund of a month → None; after
rejecting it a new one is accepted; each allowed transition True; approved→approved, paid→rejected, rejected→paid False.

Test: `uv run pytest -q tests/integration/test_tax_records.py`

## Step 2: month state and the book door `[worker]`

Files: `src/invoicebot/modules/tax/state.py`, `src/invoicebot/modules/expenses/api.py`,
`tests/unit/test_tax_state.py`, `tests/integration/test_tax_book.py`.

`expenses/api.py`: add frozen `BookMove(id, day: date, account: str, concept: str, amount: Decimal)` and
`async def book_moves(conn, *, out: bool, since: date) -> list[BookMove]`: rows of `expenses_book_rows` with
`state = 'present'`, `row_date >= since`, soles column (`out_pen` when out, else `in_pen`) > 0, newest first
(row_date desc, id desc); `account` is `sheet_code`. Also `async def present_moves(conn, ids) -> list[BookMove]` for
the given row ids still `present` (amount = whichever soles column is set), oldest first. Put the SQL where the other
book-row SQL of the module lives if `api.py` only delegates.

`state.py` (pure): `month_line(month: records.Month, paid: bool) -> str` returning the text id: not paid and amount
set → `DUE_LINE`; not paid, a guide but no amount → `NO_AMOUNT_LINE`; not paid, no guide, no amount →
`FILES_ONLY_LINE`; paid, no guide and no amount → `NO_GUIDE_LINE`; paid, guide or amount, no proof →
`NO_PROOF_LINE`; paid, proof, guide → `COMPLETE_LINE`; paid, proof, no guide → `NO_GUIDE_LINE`. "Guide" means a guide
file or an amount only for `NO_PROOF_LINE`; `COMPLETE_LINE` needs a guide file. `closed_months(today, first: tuple
[int,int]) -> list[tuple[int,int]]`: months from the one before today's back to `first`, newest first.

Tests: each state case above; closed_months from 2026-12-20 with first 2026-10 → [(2026,11),(2026,10)]; across a year;
first after today → []. book_moves: out/in filter, since bound, `gone` and `pending` rows excluded, order;
present_moves skips a gone id.

Test: `uv run pytest -q tests/unit/test_tax_state.py tests/integration/test_tax_book.py`

## Step 3: the module, its settings and registration `[worker:medium]`

Files: `src/invoicebot/modules/tax/{ids.py,settings.py,module.py,screens.py}`, `modules/__init__.py`,
`kernel/readers.py`, `modules/admin/texts_es.py`, `modules/admin/module_fields.py`,
`tests/unit/test_tax_module.py`, plus the all-modules test helpers that list every module if a test fails for `tax`.

- `ids.py` as `results/ids.py`: NAME "tax", AREA "admin", COMMAND "/impuestos", PREFIX "imp_".
- `settings.py`: frozen pydantic `TaxSettings` from `erp.modules["tax"]`: `folder_id: FolderId`,
  `first_month: str = "2026-01"` (pattern `^20\d\d-(0[1-9]|1[0-2])$`), property `first -> tuple[int, int]`.
  LiveSection with `Setting("tax.folder_id", FILES, "IM-060", FolderKind(deps.folders.look))` and
  `Setting("tax.first_month", SCHEDULES, "IM-061", TextKind(max_chars=7), "IM-062")`, as `bank/api.py` does.
- `module.py`: `build` raises `ModuleOff` when `expenses` is not enabled (kind "needs", ("expenses",)) or
  `deps`/`deps.folders`/`deps.media` is None; catalog `texts_es.TAX`, commands `(MenuEntry("/impuestos", "IM-101"),)`.
  The handler dispatches `screens.TABLE` like `results/module.py`; `screens.py` holds the TABLE and a home screen that
  replies IM-002 for now.
- Register in `AVAILABLE`; add `"IM-": "admin"` and `"imp_": "admin"` to `kernel/readers.py`; give the module its
  description text in `admin/texts_es.py` as the others have (a new `AD-` id: "Impuestos del mes y devoluciones de
  IGV.") and its "Datos" field `tax.folder_id` in `admin/module_fields.py` as bank's folder is declared.

Tests: needs expenses → ModuleOff("needs"); builds with the seams; first_month "2026-13" rejected, default 2026-01.

Test: `uv run pytest -q tests/unit/test_tax_module.py tests/unit/test_module_health.py tests/unit/test_admin_setting_ids.py`

## Step 4: home, month card and payments `[worker:medium]`

Files: `modules/tax/screens.py`, `modules/tax/screens_pay.py`, `modules/tax/module.py`,
`tests/integration/test_tax_screens.py`.

Follow `results/screens_month.py` for buttons and replies and how integration tests drive a module (see an existing
`tests/integration/test_results_*.py`). Today is `msg.received_at` in `ctx.timezone` (E-D007).

- Home (IM-001): title year = today's year; lines = `records.months(year)` within [first month, today], newest first,
  each worded by `state.month_line` with the capitalised Spanish month name (`bank_api.month_name`) and the typed
  amount; then IM-507 when refunds in 'filed'/'approved' exist (count, summed amount). No lines → IM-002. Buttons: the
  two latest of `closed_months` (label = month name capitalised), "Otro mes", "Devoluciones" (screen added in step 6;
  add the button there).
- "Otro mes": IM-027 with `closed_months`, paged with "Más", "Volver".
- Month card (IM-010): guide = newest guide file name with IM-509 (amount or IM-517), or amount alone with file
  IM-508; payment = IM-510 per linked present move (`expenses.api.present_moves`), joined with ", ", or IM-508; proof =
  newest proof name or IM-508. "Paid" means at least one linked present move. Buttons: "Marcar pago", "Adjuntar
  archivo" (step 5), "Escribir importe" (step 5), "Volver".
- "Marcar pago" (IM-011): `book_moves(out=True, since=first day of the month)` minus `records.linked_rows`, 8 to a
  page with numbered buttons, "Más", "No está" and "Volver" (both return to the card). None → IM-025 with "Volver".
  A tap re-checks the row is still listed, links it, audits `tax_payment`, shows the card; already linked → IM-026;
  gone → IM-030.
  A month outside [first, previous month] in a button argument → IM-030.

Tests: non-admin gets no answer from the module; empty home; home line for a due month; other-month list bounds;
mark a payment → card shows it and state changes; second press of the same row → IM-026; month before first → IM-030.

Test: `uv run pytest -q tests/integration/test_tax_screens.py`

## Step 5: attach files and type the amount `[worker:high: reasoning: file intake from a channel into Drive across transactions, with size and type caps]`

Files: `modules/tax/files.py`, `modules/tax/screens_files.py`, `modules/tax/module.py`,
`tests/integration/test_tax_files.py`.

Follow how `modules/bank/handler.py` and `bank/intake.py` take a file at a focus step (`FileSteps`, `deps.media`,
type check with `kernel/files.kind_of`, the Drive work outside the database transaction via `ctx.after_commit`).

- "Adjuntar archivo" → IM-012 ["Guía"] ["Constancia"] ["Volver"] → focus step `tax_file` with the month and kind →
  IM-013. `FileSteps(frozenset({"tax_file"}), <no record>, "tax_file")`.
- A file there: PDF/JPG/PNG by content, else IM-019 (focus stays). IM-016, then the job: read the media (size capped by
  the media limits), `ensure_folder(folder_id, "Impuestos {year}")`, `put_file` named `Guia_MM-YYYY.ext` or
  `Constancia_MM-YYYY.ext` (from the second on `_2`, `_3`), then in a transaction `add_file`; notify IM-017; for a
  guide, open the `tax_amount` step and send IM-014. Any storage failure → IM-018, nothing stored.
- `files.py` holds the reusable `async def save(task, folders, folder_id, year, month, kind, data, person) -> str`
  (the name), used by the job and later by the inbox.
- "Escribir importe" → focus `tax_amount` → IM-014. Typed text: an amount (use `kernel/amounts`/`typed_lines` as
  Gastos does, > 0, at most 2 decimals) → `set_amount`, audit, card; else IM-015. Add `tax_amount` to `text_steps`.

Tests (fake folders and media): guide saved with its name and then amount asked; proof; second guide gets `_2`;
a text file → IM-019 and nothing saved; storage down → IM-018 and no row; amount "1,240.00" saved; "abc" and "-5" → IM-015.

Test: `uv run pytest -q tests/integration/test_tax_files.py`

## Step 6: refunds `[worker:medium]`

Files: `modules/tax/screens_refunds.py`, `modules/tax/screens.py`, `modules/tax/files.py`,
`tests/integration/test_tax_refunds.py`.

- Home gets "Devoluciones". IM-020 lines IM-512 (`period` = "ago-2026", state IM-513..516 with dd/mm of filed_on or
  decided_on), at most 8 with numbered buttons and "Más", then "Nueva solicitud", "Volver". Empty → IM-022.
- "Nueva solicitud" → IM-023 with the last six closed months → focus `tax_refund` → IM-024. Text `<amount>` or
  `<amount> dd/mm` (the latest such day not after today; invalid or future → IM-031) → `add_refund`; taken → IM-028.
- Card IM-021 (files = names or IM-508). Buttons by state: filed → "Aprobada", "Marcar abono", "Rechazada",
  "Adjuntar archivo", "Volver"; approved → without "Aprobada"; rejected/paid → "Adjuntar archivo", "Volver".
  A decision that `decide_refund` refuses → IM-030. Audit each.
- "Marcar abono" (IM-029): `book_moves(out=False, since=first day of the request's month)` not linked, as step 4; a tap
  links the row and sets 'paid' in one transaction.
- "Adjuntar archivo" on a refund: the step-5 flow with kind 'refund', file name `Devolucion_MM-YYYY.ext`.

Tests: new request with and without date; bad date; duplicate month; approve then credit; rejected has no decision
buttons; a stale "Aprobada" press on a paid request → IM-030; credit listed only for inflows; file on a refund.

Test: `uv run pytest -q tests/integration/test_tax_refunds.py`

## Step 7: the 08:00 line `[worker]`

Files: `modules/tax/summary.py`, `modules/tax/module.py`, `tests/integration/test_tax_summary.py`.

As `modules/inbox/summary.py`: `lines` returns one `SummaryLine("IM-040", {"month": name, "amount": money})` per month
that has an amount and no linked present move, oldest first; `pending` returns one `PendingItem` per such month opening
its card. Money is formatted as the other screens do.

Tests: none unpaid → []; a due month → the line; paid → gone; a month with a guide file but no amount → no line.

Test: `uv run pytest -q tests/integration/test_tax_summary.py`

## Step 8: "Un mes de impuestos" in /correo `[worker:medium]`

Files: `modules/tax/api.py`, `modules/inbox/screens_tax.py`, `modules/inbox/{screens.py,module.py,texts_es.py,records.py}`,
`tests/integration/test_inbox_tax.py`.

- New inbox text `BZ-114` "Un mes de impuestos" (LABEL, constant `TAX_MONTH`), and `BZ-047` "¿Qué son estos archivos?".
- The mail card gets that button when `ctx.module_on("tax")` and the mail has files (R-TX10).
- Press → closed months (tax's `api.months_buttons` data, paged) → "Guía"/"Constancia" (tax texts) → as
  `screens_link.Linking`: `records.start_link`, BZ-045, `ctx.after_commit` job: `mail.attachments`, save each PDF/JPG/PNG
  through `tax.api.save_mail_files(...)`, then `records.finish_seen(conn, hold)` (new: state 'seen', E-D776) and notify
  IM-032; none saved → release, IM-033; any failure → release and BZ-035, as `_give_back` does.
- `tax/api.py`: what inbox needs (the settings holder for the folder, months, save). Pass it in as `expenses_seams` is,
  without a global; if a seam object is needed, follow `SeamSlot` in `kernel/wiring.py`.

Tests: button absent with tax off; files saved into the month and mail marked seen; a mail with no usable file →
IM-033 and back on the list; a second press files nothing.

Test: `uv run pytest -q tests/integration/test_inbox_tax.py tests/integration/test_inbox_link.py`

## Step 9: docs `[inline: owner-facing prose]`

Files: `docs/plan-erp.md`, `docs/owner-questions.md`, `docs/mockups-e10-tax-trail.md`, `docs/turn-on.md`,
`config/erp.example.yaml`.

Test: `uv run pytest -q tests/unit/test_check_erp_config.py`
