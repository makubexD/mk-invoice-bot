# Plan: ERP phase E4b · erp-bank-statements

Roadmap: `docs/plan-erp.md` (row E4b). Spec: `specs/erp/mvp4a/spec.md` (scope row E4b, requirements R-G29–R-G35, data
table `bank_statements`, texts BA-001–BA-009 and the `{bank_lines}` of GA-023, decisions E-D027, E-D036–E-D038,
E-D047). Mock-up: operations page, section 7 "Bank statements". E4a's plan: `docs/plan-erp-expenses.md`.

No migration: `bank_statements` (with its unique `(account_code, year, month)`) is created by E4a's `0028_expenses`,
on `main` since PR #113. This plan adds no revision; if a step seems to need a column, stop and tell the coordinator.

Two pull requests, like E4a's migration gate:

- Part 1, Steps 1–12: the PDF spike, settings, names, header reading, the unlock helper and its seam, coverage, the
  texts, daily-task buttons and focus, the reminder and `bank.api.month_lines`. No module is registered, nothing
  reaches the chat. Merged at Step 12, so E4a part 3's monthly check (R-G19) can call `month_lines`.
- Part 2, Steps 13–18, after E4a part 2 is merged: the module and its screens, Admin → "Estados de cuenta", the
  statement intake, channel parity, the config check and the runbook.

Lane setup:

- Worktree `~/WorkspaceMaku/Development/invoice-bot-wt/bank`, branch `erp/bank-statements` from `origin/main` at
  `a9f9617`. Run it with `/next docs/plan-erp-bank-statements.md`.
- In that shell: `export TEST_DATABASE_URL=postgresql://invoicebot:invoicebot@localhost:5432/erp_bank_test`. Under
  pytest-xdist (`-n`) `tests/integration/conftest.py` gives each worker its own database; the targeted test commands
  below run without `-n`.
- Never touch the live bot, its database, its secrets, a deploy script, the owner's Drive or the `EECC` folder. No test
  reaches the network: Drive is E4a's `FakeFolders`, the helper process runs locally on synthetic PDFs.
- Synthetic PDFs only, built in memory by `tests/bank_pdfs.py` (Step 1) with invented banks ("Banco A", "Banco B"),
  invented last digits and invented passwords. A real statement never enters the repo, a test, a log or the `mk-exec`
  worker.
- Core files (`app.py`, `api/intake_route.py`, `config/models.py`, `pipeline/`, `rules/messages_es.py`) are not
  edited. The capture session may be changing `pipeline/*`, `rules/*` and `queue/outbox.py`: read them, never edit.

What E4b takes from E4a and never edits:

- `src/invoicebot/kernel/storage.py` (`Folders`, `DriveItem`, `StorageUnavailable`) and
  `tests/integration/expenses_fakes.py` (`FakeFolders`), E4a part 1 (needed from Step 7).
- E4a part 2's file steps (R-G26: the front door hands a file to a module step that declares files), the kernel's "Es
  una factura" button, `ModuleDeps.folders`, the media seam (`ModuleDeps.media`) and the chat harness's file sending
  (needed from Step 13).
- E4a part 3's Google Drive adapter and the full Drive scope (E-D049), needed before `bank` is enabled live.
- Every file under `src/invoicebot/modules/expenses/` and `tests/integration/expenses_*.py`. Bank and expenses reach
  each other only through `api` (R-G2): bank never imports expenses and never reads an `expenses_` table; expenses calls
  `bank.api.month_lines` (Step 11), the named seam of R-G34.

Kernel edits E4b makes (kernel is not core): Step 9 (`TaskContext` buttons and `open_focus`) and Step 13
(`ModuleDeps.pdf_unlocker`). If `main` already has an equal change when the step starts, keep it and add only what is
missing.

The composition root is core: `app.py` and `cli.py` build `ModuleDeps`. Passing the PDF unlocker there (one argument,
written out in Step 18's runbook text) is the coordinator's change. Until it lands, `bank` stays out of `enabled` in
`erp.yaml`; the merged code is inert.

Decided while planning (spec gaps and readings; the lane does not re-ask them, the coordinator may amend them):

- D1, `month_lines` (R-G34): the caller passes the book's month totals per `(sheet_code, currency)`; bank compares them
  with `bank_statements`. Expenses keeps its rows to itself and bank its statements.
- D2, file name (R-G33): `<CODE>` in `YYYY-MM_<CODE>_<CUR>_<last4>.pdf` is the account's `code` (unique per account,
  E4a's settings check it). The mock-up's `BANCOB` was a bank name; two accounts of one bank would clash.
- D3, backlog (R-G32): BA-003 whenever a month before the last closed one is missing, even when the last closed month
  is filed for every account (then "además de {month}" overstates; flagged to the coordinator). Its `{n}` counts the
  older missing statements and its lines name only older months, as the mock-up does.
- D4, month lists: four or more consecutive months read `jul a oct` (mock-up), shorter runs `ago, set, oct`; a month
  outside the last closed month's year carries its year (`dic 2025`). Abbreviations: ene, feb, mar, abr, may, jun,
  jul, ago, set, oct, nov, dic.
- D5, reminder days: the daily task runs at 09:00 owner time (no key in R-G30); before `reminder_day` in a month it
  sends nothing, from that day on it sends every day while an active account is out of sync.
- D6, "no flow open" (R-G32): the owner has no focus, or only one older than `focus_timeout_minutes` (R-K8). Capture's
  own pending questions are not a focus.
- D7, "Recordarme mañana" ends the focus only when it is the bank's; it sends nothing (the spec gives no text).
- D8, Admin → "Estados de cuenta": when something is missing the screen also opens the step "esperando estados", so a
  PDF sent next is a statement, as after the reminder.
- D9, two texts the spec lacks (Step 8, user-facing copy): BA-010 answers "Ver carpeta" with the `EECC` folder link;
  BA-011 replaces BA-002 when the statement just filed was the last one missing ("Faltan 0." otherwise).
- D10, a Drive failure during intake raises `StorageUnavailable`: the kernel answers K-001 (R-K14), nothing is
  recorded, sending the PDF again works. The file is uploaded first and the row recorded after it, in the message's
  savepoint.
- D11, a month whose file is already in the year folder (standard or legacy name) but has no `bank_statements` row:
  the row is recorded from the PDF just sent (its totals, the existing file's id and name), no second file is
  uploaded, and the answer is BA-008. This also heals an upload whose commit failed.
- D12, bank lines: when both sides differ the line names both (`entradas S/ 10.00 y salidas S/ 12.50`); amounts are
  absolute differences; an account whose first month is after the checked month gets no line.
- D13, intake answers: a PDF no password opens → BA-005; a corrupt PDF, a photo or a PDF whose header gives no
  configured account or no currency → BA-006; BA-009's `{currency}` is the word (`dólares`).
- D14, header layouts: the real banks' labels are unknown here. Step 4 reads the synthetic layouts of Step 1 and a
  small fixed set of Spanish labels; the owner's first real statement is checked in a Claude session (never the
  worker), and a missing label becomes a fixes plan.
- D15, passwords (R-G30): each account names its secret (`password_secret`), declared in scope `bank`. The module never
  sees a password: the unlocker outside `modules/` holds them and runs the helper process (E-D037).

## Step 1: Spike: pdfium removes a statement's password `[inline: spike, E-D037 decides whether a PDF library is needed]`

Files: `tests/bank_pdfs.py`, `tests/unit/test_bank_pdfs.py`.

1. `tests/bank_pdfs.py` builds synthetic statements in memory, with no new dependency:
   - `statement_pdf(lines: Sequence[str], *, password: str | None = None) -> bytes`: a one-page PDF written by hand
     (catalog, pages, one page, Helvetica, one uncompressed content stream with one `Tj` per line). With a password it
     is encrypted with the standard security handler, RC4 128-bit (`/V 2 /R 3`), user password `password`, a random
     owner password, computed with `hashlib.md5` and a short pure-Python RC4.
   - `range_lines(last4, currency_word, start: date, end: date, *, total_in, total_out, closing)`: `ESTADO DE CUENTA`,
     `Cuenta: 191-****<last4>`, `Moneda: <SOLES|DOLARES>`, `Periodo: <dd/mm/yyyy> al <dd/mm/yyyy>`,
     `Total abonos <1,200.00>`, `Total cargos <800.00>`, `Saldo final <5,000.00>`.
   - `month_lines_of(last4, currency_code, month_name, year, *, total_in, total_out, closing)`: `EXTRACTO MENSUAL`,
     `Nro. de cuenta 0011-0000-0000<last4>`, `Moneda <USD|PEN>`, `Mes: <NOVIEMBRE> <2026>`, `Depositos <…>`,
     `Retiros <…>`, `Saldo al cierre <…>`.
   - A total passed as `None` leaves its line out (totals unreadable, R-G33).
2. With pypdfium2 (already a dependency): open the plain PDF; open the encrypted one with no password (password
   error), a wrong one (error) and the right one (opens); save it with the `FPDF_REMOVE_SECURITY` flag (through
   `document.save` or `raw.FPDF_SaveAsCopy`) and reopen the copy with no password; its text equals the original's.
3. If no password-free copy can be saved, or its text differs: stop and tell the coordinator (E-D037: one PDF library
   in its own pull request); the rest of this plan waits. Write in the commit which call saved the copy.
4. Cases: a plain range statement → pdfium's text holds every line; an encrypted month statement → no password fails,
   `"wrong"` fails, the right one opens, the saved copy opens with no password and has the same text; `total_in=None`
   → no `Depositos` line.

Test: `uv run pytest -q tests/unit/test_bank_pdfs.py`

## Step 2: The bank package and its settings `[worker]`

Files: `src/invoicebot/modules/bank/__init__.py`, `src/invoicebot/modules/bank/ids.py`,
`src/invoicebot/modules/bank/settings.py`, `tests/unit/test_bank_settings.py`.

1. `__init__.py`: the docstring "The ERP bank module: monthly bank statements (R-G29)."
2. `ids.py`: `NAME = "bank"`, `AREA = "admin"`, `PREFIX = "ban_"`, `RECORD = "Estados de cuenta"`, buttons
   `OPEN = "ban_open"`, `SEND = "ban_send"`, `LATER = "ban_later"`, `FOLDER = "ban_folder"`, step
   `WAITING = "esperando_estados"`, task key `TASK = "statements"`.
3. `settings.py` (pydantic, frozen, `extra="forbid"`), section `modules.bank` of `erp.yaml` (R-G30):
   - `BankAccount`: `code` (`^[A-Z0-9-]{1,12}$`), `name` (display name, 1–40 characters), `currency`
     (`Literal["PEN", "USD"]`), `last4` (`^\d{4}$`), `bank_folder` and `currency_folder` (not empty, no `/`),
     `format` (`Literal["range", "month"]`), `first_month` (`YYYY-MM`; property `first -> tuple[int, int]`),
     `legacy_pattern: str | None` (compiles, holds the named groups `year` and `month`), `sheet_code` (not empty),
     `password_secret: str | None` (`^[a-z][a-z0-9_]{0,40}$`, never `sol_…`, which only SOL may declare),
     `active: bool = True`. The keys `code`, `name`, `currency`, `sheet_code` and `active` are the ones E4a's
     `expenses.settings.Account` reads (E-D047): never rename them.
   - `BankSettings`: `statements_folder_id: str`, `reminder_day: int = Field(1, ge=1, le=28)`,
     `accounts: tuple[BankAccount, ...]` (at least one; codes unique; two active accounts never share
     `(last4, currency)`); `active_accounts` and `account(code)`; `from_erp(erp)` raises
     `ValueError("modules.bank is missing")` without the section.
4. Cases: a section with `BA-PEN` (Banco A, PEN, `1234`, range, a legacy pattern, `password_secret: bank_ba_pen`) and
   `BB-USD` (Banco B, USD, `5678`, month, no pattern, no secret) → two accounts, `BA-PEN.first == (2026, 1)`; no
   section → ValueError; an unknown key → ValidationError; `last4: "12a4"`, `currency: "EUR"`, `format: "week"`,
   `first_month: "2026-13"`, `reminder_day: 29`, `bank_folder: "A/B"`, `password_secret: "sol_clave"` → each a
   ValidationError; `legacy_pattern: "("` and a pattern without a `month` group → errors; two `BA-PEN` → an error
   naming `BA-PEN`; two active accounts with `1234`/`PEN` → error; the same pair with one inactive → valid.

Test: `uv run pytest -q tests/unit/test_bank_settings.py`

## Step 3: Names, months and labels `[worker]`

Files: `src/invoicebot/modules/bank/names.py`, `tests/unit/test_bank_names.py`.

1. Months: `MONTHS` (`enero` … `diciembre`), `MONTH_ABBR` (D4), `month_name(m)`, `month_of_name(text) -> int | None`
   (case- and accent-insensitive; full names, abbreviations, `setiembre`/`septiembre`, `set`/`sep`).
2. `statement_file_name(account, year, month)` → `YYYY-MM_<code>_<currency>_<last4>.pdf` (R-G33, D2).
3. `parse_file_name(name, accounts) -> tuple[str, int, int] | None` (code, year, month): the standard name of a
   configured account (`.pdf` in any case), else the first account whose `legacy_pattern` fully matches (`month` as 1–2
   digits or a month name; `year` as 4 digits, or 2 digits read as `20yy`); a month outside 1–12 → None.
4. Labels: `currency_word` (`soles`, `dólares`); `account_label(account)` → `Banco A · soles` (BA texts);
   `account_title(account)` → the name cut to 14 characters, `·` and the currency code (`Banco A · PEN`, at most 20:
   rows and GA-023 bank lines); `money(amount, currency)` → `S/ 1,200.00`, `USD 1,200.00`.
5. `month_runs(months, last_year) -> str` (D4) and `capped(lines, limit=9) -> list[str]` (at most 9 entries, then the
   line `y {n} más`, spec §4).
6. Cases: `statement_file_name(BA-PEN, 2026, 11)` → `2026-11_BA-PEN_PEN_1234.pdf`, which `parse_file_name` reads back
   as `("BA-PEN", 2026, 11)`; `2026-11_BA-PEN_USD_1234.pdf` → None; legacy `EECC BA NOV 2025.pdf` with
   `EECC BA (?P<month>\w{3}) (?P<year>\d{4})\.pdf` → `("BA-PEN", 2025, 11)`; legacy `EECC BA 13 2025.pdf` with a
   digit pattern → None; `month_of_name("Setiembre") == 9`, `month_of_name("SEP") == 9`, `month_of_name("xyz")` None;
   `month_runs` of ago–oct 2026 → `ago, set, oct`, jul–oct → `jul a oct`, nov 2025–ene 2026 with `last_year=2026` →
   `nov 2025, dic 2025, ene`; a 20-character name → 14 characters + ` · PEN`; `money(Decimal("1200"), "PEN")` →
   `S/ 1,200.00`; `capped` of 12 lines → 9 lines and `y 3 más`.

Test: `uv run pytest -q tests/unit/test_bank_names.py`

## Step 4: Reading a statement's header `[worker]`

Files: `src/invoicebot/modules/bank/statement.py`, `tests/unit/test_bank_statement.py`.

1. Pure functions over the PDF's text (D14):
   - account candidates: on each line holding `cuenta` (case-insensitive), every token of digits, `-`, `*` and spaces
     with at least 4 digits or asterisks, separators removed; an active account is a candidate when such a token ends
     with its `last4`;
   - currency: on the first line holding `moneda`, else in the first 15 lines: `SOLES`, `S/`, `PEN` → PEN; `DOLARES`,
     `DÓLARES`, `US$`, `USD` → USD; both kinds on that line, or none → no currency;
   - period by the account's `format`: `range` reads `dd/mm/yyyy` `al|a|-|hasta` `dd/mm/yyyy` on a line holding
     `periodo` or `del`, one calendar month when the start is day 1 and the end that month's last day; `month` reads a
     line holding `mes` or `periodo` with exactly one month name and a 4-digit year (two month names → not one month);
     the period text is kept for BA-007 (`01/11/2026 al 15/11/2026`, or the line's month words);
   - totals: the last amount (`[\d,]+\.\d{2}`, commas as thousands) on the first line starting, case- and
     accent-insensitively, with `total abonos`, `abonos`, `total depositos`, `depositos`, `entradas` or `creditos`
     (in); `total cargos`, `cargos`, `total retiros`, `retiros`, `salidas` or `debitos` (out); `saldo final` or
     `saldo al cierre` (closing); a missing line → None.
2. `match(text, accounts) -> Matched | NotStatement | WrongCurrency | NotOneMonth` (frozen dataclasses): no candidate
   or no currency → `NotStatement`; a candidate with the read currency → that account; candidates but none with it →
   `WrongCurrency(account, currency)`; no period → `NotStatement`; not one month →
   `NotOneMonth(account, period_text)`; else `Matched(account, year, month, total_in, total_out, closing)`.
3. Cases (texts from Step 1's line helpers; one through pdfium's text of `statement_pdf`):
   - range, `1234`, SOLES, 01/11/2026 al 30/11/2026, 1,200.00 / 800.00 / 5,000.00 → `Matched(BA-PEN, 2026, 11)` with
     the three Decimals; the same through pdfium → the same;
   - month, `5678`, USD, `Mes: NOVIEMBRE 2026` → `Matched(BB-USD, 2026, 11)`; `Mes: SETIEMBRE 2026` → month 9;
   - 01/11/2026 al 15/11/2026 → `NotOneMonth` with `01/11/2026 al 15/11/2026`; 15/10/2026 al 14/11/2026 →
     `NotOneMonth`; `Mes: OCTUBRE - NOVIEMBRE 2026` → `NotOneMonth`;
   - last4 `9999`, or no currency word → `NotStatement`; an inactive account's last4 → `NotStatement`;
   - BA-PEN's `1234` with `DOLARES` and no USD account ending `1234` → `WrongCurrency(BA-PEN, "USD")`;
   - no totals lines → `Matched` with three None; `Total abonos 12,345,678.90` → `Decimal("12345678.90")`;
   - an invoice-like text (`FACTURA ELECTRONICA`, a synthetic RUC, `TOTAL 118.00`) → `NotStatement`.

Test: `uv run pytest -q tests/unit/test_bank_statement.py`

## Step 5: The unlock helper process `[worker]`

Files: `src/invoicebot/pdfunlock/__init__.py`, `src/invoicebot/pdfunlock/__main__.py`, `docs/architecture.md`,
`tests/unit/test_pdfunlock_helper.py`.

1. `python -m invoicebot.pdfunlock <max_bytes> <max_pages>` reads one JSON object on stdin,
   `{"pdf": <base64>, "passwords": [<str>, …]}`: a password is never an argument and the helper never opens a path.
2. Before decoding it caps its address space, CPU time and file writes, as `extract/__main__.py` does; input above
   `max_bytes` → `unreadable`.
3. It opens the PDF with pypdfium2 with no password, then with each password in order, and prints exactly one JSON
   line: `{"state": "plain", "text": …}` (opened with no password; no bytes returned, the original is kept),
   `{"state": "unlocked", "text": …, "pdf": <base64 of the copy saved as Step 1 proved>}`, `{"state": "locked"}` or
   `{"state": "unreadable"}` (not a PDF, or more than `max_pages` pages). `text` is every page's text joined by `\n`.
   It never prints a password, which password worked, or the input.
4. `docs/architecture.md`: the component diagram gains the node `pdfunlock` (helper process, like `extract`), so
   `tests/unit/test_docs.py` keeps passing.
5. Cases (`subprocess.run([sys.executable, "-m", "invoicebot.pdfunlock", …])` over Step 1's PDFs): plain → `plain`
   with `Moneda` in the text; encrypted with `["wrong", "right"]` → `unlocked` and the returned PDF opens with no
   password; with `["wrong"]` → `locked`; `b"not a pdf"` → `unreadable`; input above `max_bytes` → `unreadable`; the
   stdout of every case lacks `right`.

Test: `uv run pytest -q tests/unit/test_pdfunlock_helper.py tests/unit/test_docs.py`

## Step 6: The unlock seam and its client `[worker]`

Files: `src/invoicebot/kernel/pdf_unlock.py`, `src/invoicebot/pdfunlock/unlock.py`, `.importlinter`,
`tests/unit/test_pdfunlock_client.py`.

1. `kernel/pdf_unlock.py`: `UnlockedPdf(text: str, data: bytes, was_locked: bool)` with `data` out of `repr`;
   `PdfLocked` and `PdfUnreadable` exceptions; the protocol `PdfUnlocker.unlock(data: bytes) -> UnlockedPdf`. For a
   plain PDF `data` is the input; for a locked one, the password-free copy.
2. `pdfunlock/unlock.py`: `HelperUnlocker(passwords, timeout_s=30, max_bytes=20_000_000, max_pages=50)` with
   `passwords: tuple[str, ...]` out of `repr`; `unlock` runs Step 5's helper through `invoicebot.helper.run_helper`, the
   JSON on stdin, and maps the states; a helper timeout or crash propagates (the kernel answers K-001, R-K14).
   `build_unlocker(store: SecretStore, bank_section: Mapping[str, Any]) -> HelperUnlocker` reads the
   `password_secret` of every active account through `store.scoped("bank", names)`; a secret the store lacks is
   skipped with `logger.error("bank password secret missing", extra={"secret": name})`, never a value.
3. `.importlinter`: `invoicebot.pdfunlock` joins the forbidden list of `modules-import-seams-only`: a module gets the
   seam, never the helper or the secrets.
4. Cases (`run_helper` replaced by a fake that records argv and stdin): `plain` →
   `UnlockedPdf(was_locked=False, data=<input>)`; `unlocked` → the decoded copy, `was_locked=True`; `locked` →
   `PdfLocked`; `unreadable` → `PdfUnreadable`; the passwords are in stdin and in no argv item; `repr(unlocker)` and
   `repr(result)` hold no password and no bytes; `build_unlocker` with `bank_ba_pen` stored and `bank_bb_usd` missing
   → one password and one error log naming `bank_bb_usd`; an inactive account's secret is not read.

Test: `uv run pytest -q tests/unit/test_pdfunlock_client.py && uv run lint-imports`

## Step 7: Filed statements and coverage `[worker]`

Files: `src/invoicebot/modules/bank/store.py`, `src/invoicebot/modules/bank/coverage.py`,
`tests/integration/test_bank_coverage.py`.

Start: `git fetch && git merge origin/main`. If `main` lacks `src/invoicebot/kernel/storage.py` or
`tests/integration/expenses_fakes.py` (E4a part 1), stop and tell the coordinator. Use both as they are.

1. `store.py` (async, takes `conn`, never commits): `StatementRow` (every `bank_statements` column);
   `filed_months(conn, codes) -> dict[str, set[tuple[int, int]]]`; `get_statement(conn, code, year, month)`;
   `statements_of_month(conn, year, month) -> dict[str, StatementRow]`; `record_statement(conn, …) -> StatementRow`
   (`INSERT … ON CONFLICT (account_code, year, month) DO NOTHING RETURNING`, else the existing row).
2. `coverage.py` (R-G31): `last_closed(now, tz) -> tuple[int, int]` (the month before `now`'s local month);
   `year_folder(folders, settings, account, year, *, create: bool) -> str | None` (`statements_folder_id` →
   `bank_folder` → `currency_folder` → `YYYY` with `child`, or `ensure_folder` at each level when `create`);
   `missing(conn, folders, settings, last) -> dict[str, list[tuple[int, int]]]`: per active account, every month from
   `first` to `last` that has no `bank_statements` row and no file in its year folder that `parse_file_name` reads as
   that account and month. Each year folder is listed once; a missing folder means nothing filed there; it never
   creates; accounts with nothing missing are left out; `StorageUnavailable` propagates.
3. Cases (`FakeFolders`, the lane's test database):
   - first month 2026-09, last closed 2026-11, nothing filed → `{"BA-PEN": [(2026, 9), (2026, 10), (2026, 11)]}`;
   - `2026-10_BA-PEN_PEN_1234.pdf` in `EECC/Banco A/Soles/2026` and a row for 2026-11 → `[(2026, 9)]`; a legacy-named
     file for 2026-09 too → BA-PEN absent;
   - a BB-USD file in BA-PEN's folder does not count for BA-PEN; a sub-folder named like a statement is ignored;
   - a first month after the last closed one, or an inactive account → never listed;
   - first 2025-11, last 2026-01 → both year folders read, each listed once (`FakeFolders` call count);
   - `missing` creates no folder; `year_folder(create=True)` creates the missing levels once;
   - `record_statement` twice for one month → one row, the second call returns the first row;
   - `last_closed` at 2026-12-01 05:30 UTC (00:30 in Lima) → (2026, 11); at 2026-12-01 03:00 UTC (30/11 in Lima) →
     (2026, 10).

Test: `uv run pytest -q tests/integration/test_bank_coverage.py`

## Step 8: The BA texts `[inline: user-facing copy]`

Files: `src/invoicebot/modules/bank/texts_es.py`, `specs/erp/mvp4a/spec.md`, `tests/unit/test_bank_texts.py`.

1. `BANK = Catalog("BA-", {…})`: BA-001–BA-009 exactly as spec §4, plus the two texts of D9, added to spec §4 in the
   same commit with a line "E4b, decided while planning":
   - BA-010, the answer to "Ver carpeta" (proposal): `Carpeta de los estados de cuenta: {link}`, where `link` is
     `https://drive.google.com/drive/folders/<statements_folder_id>`;
   - BA-011, the last missing statement filed (proposal):
     `{account} · {month} {year}. {action} {name}.\nYa están todos los estados de cuenta hasta {last}.`

   The lane may reword both; keep the placeholders.

2. Pieces: the titles "Estados de cuenta", "Enviar estados", "Recordarme mañana", "Ver carpeta"; the `{action}` values
   "Quité la clave y lo guardé como" and "Lo guardé como"; the four GA-023 bank lines of spec §4 as templates over
   `title`, `amount_in`, `amount_out` and `diffs`, and the diff pieces `entradas {amount}` and `salidas {amount}`
   joined by `y` (D12).
3. Cases: every BA text formats with its placeholders; every title is at most 20 characters; `merge` of the kernel,
   admin, catalog and bank catalogs raises nothing; BA-001–BA-009 equal the spec's strings.

Test: `uv run pytest -q tests/unit/test_bank_texts.py`

## Step 9: Daily tasks send buttons and can open a focus `[worker]`

Files: `src/invoicebot/kernel/registry.py`, `src/invoicebot/kernel/daily.py`, `src/invoicebot/kernel/wiring.py`,
`tests/integration/test_kernel_daily.py`.

1. `TaskContext.notify(…, buttons: tuple[Button, ...] = ())` passes them to `queue_message` (spec R-G20: a message a
   daily job sends carries its own buttons).
2. `TaskContext.open_focus(conn, profile_id, step, state) -> bool`: takes the advisory lock the front door takes for
   that person (`_LOCK_SQL` and `LOCK_PREFIX`; move both to `kernel/store.py` if importing them from the front door
   would cycle); with no focus, or one older than the focus timeout, it sets the focus on the task's module at `step`
   with `now()` as its activity and returns True; otherwise it changes nothing and returns False (R-G32, R-K8, D6).
3. `KernelTaskContext` gains `focus_timeout: timedelta`; `module_daily_tasks` takes it; `erp_wiring` passes
   `timedelta(minutes=erp.focus_timeout_minutes)`.
4. Cases: notify with two buttons → the outbox row carries both; without → as today; `open_focus` with no focus →
   True and a `k_focus` row (module, step, state); with a fresh `catalog` focus → False, the row unchanged; with a
   focus older than the timeout → True, replaced; the existing tests of both files pass unchanged.

Test: `uv run pytest -q tests/integration/test_kernel_daily.py tests/integration/test_kernel_wiring.py`

## Step 10: The monthly reminder `[worker]`

Files: `src/invoicebot/modules/bank/reminder.py`, `tests/integration/test_bank_reminder.py`.

1. `status_message(missing, last, settings) -> Status(text_id, values, record)`, shared with the Admin screen (Step
   13): nothing missing → BA-004 (`month` = the last closed month's name), record `Estados de cuenta`; only the last
   closed month missing → BA-001, `n` = accounts missing it, `lines` = their `account_label`s (`capped`), record
   `Estados de cuenta · <month name>`; any older month missing → BA-003 (D3): `n` = older missing statements,
   `month` = the last closed month's name, `lines` = one `Banco A · soles: <month_runs of its older months>` per
   account (`capped`), record `Estados de cuenta`.
2. `reminder_task(settings, folders) -> ModuleTask(key=TASK, at=time(9, 0), run=…)` (R-G32, D5): before
   `reminder_day` in the owner's month → nothing; `missing(...)` empty → nothing; else in one transaction
   `ctx.open_focus(conn, ctx.owner, WAITING, {})`, then notify the owner with the status and buttons "Recordarme
   mañana", "Ver carpeta" when the focus opened, or "Enviar estados", "Recordarme mañana", "Ver carpeta" when it did
   not.
3. Cases (`FakeFolders`, a `KernelTaskContext` with an injected clock):
   - 2026-12-01 09:00, BA-PEN and BB-USD missing only 2026-11 → `Admin · Estados de cuenta · noviembre` /
     `Faltan 2:\nBanco A · soles\nBanco B · dólares\nEnvíamelos como PDF, en cualquier orden.`, focus
     `bank`/`esperando_estados`, buttons "Recordarme mañana", "Ver carpeta";
   - BA-PEN missing 2026-08 to 11 and BB-USD 2026-07 to 11 → BA-003:
     `Faltan 7 estados de cuenta anteriores además de noviembre:\nBanco A · soles: ago, set, oct\nBanco B · dólares: jul a oct`;
   - older months missing, November filed for both → BA-003 (D3);
   - everything filed → nothing queued, no focus;
   - `reminder_day: 5`: on the 3rd nothing; on the 5th and the 6th one message each;
   - the owner holds a fresh `catalog` focus → it stays, the buttons start with "Enviar estados";
   - Drive raises `StorageUnavailable` → the task raises (R-C21 logs it), nothing queued.

Test: `uv run pytest -q tests/integration/test_bank_reminder.py`

## Step 11: `bank.api.month_lines` `[worker]`

Files: `src/invoicebot/modules/bank/api.py`, `src/invoicebot/modules/bank/checks.py`, `.importlinter`,
`tests/integration/test_bank_month_lines.py`.

1. `api.py`, the bank's only public module (R-G2): `BookTotals(total_in: Decimal, total_out: Decimal)`,
   `BankLine(account_code: str, ok: bool, text: str)` and `async month_lines(conn, erp, year, month, book)` with
   `erp: ErpConfig`, `book: Mapping[tuple[str, str], BookTotals]`, returning `tuple[BankLine, ...]` (R-G34, D1).
   `book` is keyed `(sheet_code, currency)`: the caller sums its book rows of that sheet code dated in the month (`in_pen`/`out_pen` for PEN, `in_usd`/`out_usd` for USD); a missing key is zero in
   and out. No `modules.bank` → `()`. Its docstring says that E4a part 3's monthly check (R-G19) calls it and appends
   each `text` to GA-023's `{bank_lines}`, and that a line with `ok=False` is one of the check's items.
2. `checks.py`: per active account whose first month is not after `(year, month)`, in config order: no statement row →
   missing line; `total_in` or `total_out` null → unreadable line; both equal the book's → ok line with the book's
   amounts; else the diff line naming each differing side with the absolute difference (D12). Titles are
   `account_title` (`Banco A · PEN`), amounts `money`.
3. `.importlinter`: a contract `bank-internals-private`: `invoicebot.modules.admin` and `invoicebot.modules.catalog`
   import `invoicebot.modules.bank` only through `invoicebot.modules.bank.api` (E4a adds `expenses` to it when its
   module imports `bank.api`).
4. Cases (BA-PEN, sheet code `BCA`):
   - statement 1,200.00 in / 800.00 out, book equal → ok,
     `\nBanco A · PEN: entradas S/ 1,200.00 y salidas S/ 800.00, igual que el estado de cuenta.`;
   - book out 787.50 → `\n✗ Banco A · PEN: el libro difiere del estado de cuenta en salidas S/ 12.50.`;
   - both differ → `… en entradas S/ 10.00 y salidas S/ 12.50.`;
   - no statement → `\n✗ Banco A · PEN: falta el estado de cuenta.`; `total_out` null →
     `\n✗ Banco A · PEN: no pude leer los totales.`;
   - a USD account → `USD` amounts; no book key and a 0.00 / 0.00 statement → ok;
   - an inactive account, or one whose first month is later → no line; no `modules.bank` → `()`.

Test: `uv run pytest -q tests/integration/test_bank_month_lines.py && uv run lint-imports`

## Step 12: Merge part 1 and wait for E4a part 2 `[inline: lane gate]`

1. The usual review of the diff since `a9f9617` (`py-code-reviewer`, `py-security-auditor`: passwords and the
   encrypted original), the full suite, push `erp/bank-statements`, open the pull request "ERP E4b part 1: bank
   statement reading, coverage, reminder and month_lines" (nothing reaches the chat: no module is registered), merge
   when `pr-ready` exits 0, without `--delete-branch` (the lane's worktree has the branch checked out).
2. Tell the coordinator that `bank.api.month_lines` is on `main`, with its signature (Step 11), for E4a part 3's
   monthly check (R-G19, R-G34).
3. Stop until `main` holds E4a part 2: file steps (R-G26), the kernel's "Es una factura" button,
   `ModuleDeps.folders`, the media seam and the chat harness's file sending. Then `git merge origin/main` and go on.
   If part 2 shaped or named one of them differently, adapt Steps 13–16 to its names; stop and tell the coordinator
   only when one is absent.

Test: `uv run pytest -q tests/unit/test_bank_settings.py tests/unit/test_bank_names.py tests/unit/test_bank_statement.py tests/integration/test_bank_coverage.py tests/integration/test_bank_reminder.py tests/integration/test_bank_month_lines.py`

## Step 13: The module and its screens `[worker]`

Files: `src/invoicebot/kernel/wiring.py`, `src/invoicebot/modules/bank/api.py`, `src/invoicebot/modules/bank/handler.py`,
`tests/integration/test_bank_screens_channels.py`.

1. `ModuleDeps` gains `pdf_unlocker: PdfUnlocker | None = None`; the default keeps `app.py` and `cli.py` unchanged.
2. `bank.api`: `NAME`, `OPEN_BUTTON_ID`, `open_statements(areas) -> Button | None` (title "Estados de cuenta", only for
   a holder of `admin`), `build(erp, roles, deps) -> Module`: name `bank`, area `admin`, title `Admin`, no commands
   (R-G29), prefix `ban_`, catalog `BANK`, daily `(reminder_task(settings, deps.folders),)`, handler
   `BankHandler(settings, deps)`, and the step `esperando_estados` declared as a file step the way E4a part 2 declares
   them. `deps` None, or without `folders` or `pdf_unlocker` → a `ValueError` saying the bank needs Drive folders
   and the PDF unlocker.
3. `handler.py`, `BankHandler`: `ban_open` and typed text in the step → `status_message` of `missing(...)` with "Ver
   carpeta" (and, when something is missing, the focus at `esperando_estados`, D8); `ban_send` → the focus at
   `esperando_estados` and the status; `ban_later` → closes the focus only when it is the bank's, sends nothing (D7);
   `ban_folder` → BA-010 with the link; a file in the step → `intake.take_statement` (Step 15; until then a stub that
   answers BA-006). Every reply under the record of Step 10.
4. Cases, on Telegram and WhatsApp payloads (R-K16, R-G28): the owner presses `ban_open` with November missing →
   BA-001 with "Ver carpeta", focus `esperando_estados`; everything filed → BA-004
   `Están todos los estados de cuenta hasta noviembre.`, no focus; `ban_send` while a `catalog` focus is open → the focus moves to the bank step;
   `ban_later` with the bank focus → closed, nothing queued; `ban_later` with a `catalog` focus → unchanged;
   `ban_folder` → BA-010 with the folder link; a person without `admin` pressing `ban_open` → K-002; every title at
   most 20 characters; `build` with `deps=None` → ValueError.

Test: `uv run pytest -q tests/integration/test_bank_screens_channels.py`

## Step 14: Admin → "Estados de cuenta" `[worker]`

Files: `src/invoicebot/modules/admin/handler.py`, `src/invoicebot/modules/admin/api.py`,
`src/invoicebot/modules/__init__.py`, `tests/integration/test_erp_admin_channels.py`.

1. `AdminHandler` takes `bank_enabled: bool = False`; its menu (AD-001) gains `bank_api.open_statements(ctx.areas)`
   right after "Catálogo" (or after the people screens when the catalog is off) and before "Salir" (R-G29).
2. `admin/api.py` passes `bank_enabled="bank" in erp.enabled`.
3. `modules/__init__.py`: `AVAILABLE` gains `bank.NAME: bank.build`.
4. Cases, on both channels: with `enabled: [admin, catalog, bank]` the menu lists … "Catálogo", "Estados de cuenta",
   "Salir" in that order and pressing "Estados de cuenta" opens BA-001/BA-003/BA-004 (Step 13); with
   `[admin, bank]` the row sits before "Salir"; without `bank` the menu is unchanged (the existing tests pass); the
   menu stays at most 10 rows.

Test: `uv run pytest -q tests/integration/test_erp_admin_channels.py && uv run lint-imports`

## Step 15: Statement intake `[worker:high: reasoning: on every branch the encrypted original and the passwords must stay out of Drive, the database, the outbox and the logs, and BA-008 must hold when Drive and the database disagree]`

Files: `src/invoicebot/modules/bank/intake.py`, `src/invoicebot/modules/bank/handler.py`,
`tests/integration/test_bank_intake.py`.

1. `take_statement(ctx, msg, settings, deps)` (R-G33), in order:
   - an attachment that is not a PDF → BA-006 with the kernel's "Es una factura" button (D13; R-G26's button, so the
     file reaches capture);
   - its bytes through the media seam, in memory; if the seam writes a file, delete it in a `finally`. The input is
     never written to Drive, `data_dir`, the database or a log;
   - `deps.pdf_unlocker.unlock(data)`: `PdfLocked` → BA-005; `PdfUnreadable` → BA-006 with "Es una factura".
     `unlock` takes the heavy slot itself and is never called while `HEAVY` is held: it is not reentrant;
   - `statement.match(text, settings.active_accounts)`, in `asyncio.to_thread` since it scans untrusted text: `NotStatement` → BA-006 with "Es una factura";
     `WrongCurrency` → BA-009 (`currency` as the word, `account` as `account_label`); `NotOneMonth` → BA-007;
   - `Matched`: a `bank_statements` row for the month → BA-008 with its `file_name`; else `year_folder(create=True)`;
     a file there that `parse_file_name` reads as this account and month → record the row from this PDF with that
     file's id and name, BA-008 (D11); else `put_file(statement_file_name(...), unlocked.data, "application/pdf")`,
     then `record_statement` with the totals and closing balance (null when unreadable) and `filed_by=ctx.person`;
   - answer BA-002 (`account_label`, month name, year, `{action}` by `was_locked`, the file name, `n` = statements
     still missing over every active account) and keep the focus; when `n` is 0, BA-011 and close the focus (D9);
   - audit `statement_filed`, subject `statement:<code>:<YYYY-MM>`, detail `{file_name, was_locked}` (R-K13), never
     the text, a password or the bytes;
   - `StorageUnavailable` propagates: K-001 and nothing recorded (D10).
2. `handler.py` sends a file in `esperando_estados` to `take_statement` instead of Step 13's stub.
3. Cases (`FakeFolders`, Step 6's `HelperUnlocker` with passwords `["clave-a"]` over Step 1's PDFs):
   - a plain range PDF of BA-PEN 2026-11 → `2026-11_BA-PEN_PEN_1234.pdf` in `EECC/Banco A/Soles/2026` (the year
     folder created), a row with 1,200.00 / 800.00 / 5,000.00, BA-002 with "Lo guardé como";
   - an encrypted month PDF of BB-USD 2026-11 with `clave-a` → the stored bytes open with no password and differ from
     the input, BA-002 with "Quité la clave y lo guardé como";
   - the slot the unlocker waits for has no deadline: with the real `HEAVY` passed as `slot`, a statement is filed
     (the handler never holds it when it calls `unlock`);
   - after every case: neither an encrypted input's bytes nor `clave-a` appear in `FakeFolders`, `bank_statements`,
     `k_audit`, `outbox` or the captured logs;
   - a PDF locked with another password → BA-005, nothing stored; a text PDF of an invoice → BA-006 with "Es una
     factura"; a photo → BA-006; BA-PEN's digits with `DOLARES` → BA-009; a 15-day range → BA-007:
     `Es de Banco A · soles, pero su periodo (01/11/2026 al 15/11/2026) no es un mes completo. Envíame el del mes.`;
   - the same month sent twice → BA-008 with its name, one file, one row;
   - a legacy-named file for the month and no row → BA-008 with the legacy name, a row with the totals, no new file;
   - a standard-named file and no row → the same;
   - no totals lines → filed, the row's totals null;
   - the last missing statement → BA-011, focus closed;
   - `FakeFolders.fail("put_file")` → K-001, no row; sending again → filed.

Test: `uv run pytest -q tests/integration/test_bank_intake.py`

## Step 16: Channel parity of the statement flow `[worker]`

Files: `tests/integration/test_bank_channels.py`.

1. On Telegram and WhatsApp payloads (R-K16, R-G28), with the chat harness of E4a part 2 sending files and the module
   built with `FakeFolders` and Step 6's unlocker:
   - the reminder runs (Step 10) → BA-001; the owner sends the encrypted BB-USD PDF → BA-002, `Faltan 1.`; then the
     BA-PEN PDF → BA-011 and the focus closed; the next day's run sends nothing;
   - the reminder with a `catalog` focus open → "Enviar estados" → focus `esperando_estados`; the PDF then files;
   - "Recordarme mañana" → focus closed; a PDF sent after it goes to capture (R-K8), not to `bank`;
   - BA-006 → "Es una factura" → the file reaches capture as an unclaimed message (R-G26);
   - a PDF sent while the owner has no bank focus goes to capture;
   - every title at most 20 characters, every list at most 10 rows.

Test: `uv run pytest -q tests/integration/test_bank_channels.py`

## Step 17: The `bank` section in the example and the check `[worker]`

Files: `config/erp.example.yaml`, `scripts/check_erp_config.py`, `tests/unit/test_kernel_config.py`.

1. `config/erp.example.yaml`: a commented `bank:` block under `modules` with every R-G30 key and invented values
   (`statements_folder_id: "<id of the EECC folder>"`, `reminder_day: 1`, accounts `BA-PEN` and `BB-USD` as in Step
   2, `password_secret: bank_ba_pen`), a comment that E4a reads `code`, `name`, `currency`, `sheet_code` and `active`
   from the same list, and `# - bank` in `enabled`.
2. `scripts/check_erp_config.py`: when `bank` is enabled, `BankSettings.from_erp(erp)` on one line naming
   `modules.bank` (as the catalog check does); the docstring says so.
3. Cases: the example with its `bank` block uncommented and `bank` enabled → `ok`; `bank` enabled without the section
   → exit 1 and `modules.bank: modules.bank is missing`; a bad `last4` → exit 1 naming `modules.bank`; `bank` not
   enabled → the section is not checked.

Test: `uv run pytest -q tests/unit/test_kernel_config.py`

## Step 18: Runbook: Estados de cuenta `[worker]`

Files: `docs/runbook.md`.

1. Under §19, a subsection `### Estados de cuenta (R-G29–R-G35)` after "Catálogo":
   - what it does: Admin → "Estados de cuenta", the daily reminder at 09:00 from `reminder_day`, the PDF intake, the
     name `YYYY-MM_<CODE>_<CUR>_<last4>.pdf` and the folders `EECC/<bank>/<currency>/<YYYY>/`;
   - config: every key of `modules.bank` (shared account list with Gastos, E-D047), `legacy_pattern` written from a
     listing of the existing `EECC` folders (named groups `year` and `month`), checked with
     `scripts/check_erp_config.py`;
   - passwords: add each `password_secret` with `scripts/secrets_edit.py` (scope `bank`); a missing one is logged by
     name at startup and that account's locked PDFs answer BA-005;
   - open from the bank-fixes review, to settle with the owner before turning it on: every configured password is
     tried on every chat PDF, so a sender can test a guess; with `HELPER_SANDBOX` off the helper has no sandbox, and
     in the image `/tmp` and the home folder stay writable under it; the copy without security can be larger than
     the client's output cap, as can accented text once JSON-escaped, and keeps an inert `/Encrypt` entry for an
     xref-stream PDF; the client does not check the types of the helper's answer;
   - turning it on, only after all three: E4a part 3's Drive adapter with the full Drive scope (E-D049); the
     composition-root change, written out for the coordinator: in `app.py` and `cli.py`,
     `ModuleDeps(…, pdf_unlocker=build_unlocker(store, bank_section, helper_prefix=prefixes.image, slot=HEAVY))`,
     where `bank_section` is `modules.bank` of `erp.yaml`; `bank` added to `enabled` and a restart;
   - the first run sends the backlog (BA-003); the owner's first real statement is checked in a Claude session on the
     server, never the `mk-exec` worker, and a header it does not read becomes a fixes plan (D14);
   - what BA-005 to BA-009 mean for the owner and what to do; the bank line of the monthly check (R-G34).

2. Found in Steps 13–15: `bank.build` needs `ModuleDeps.media` too, and `app.py` and `cli.py` pass only the SUNAT port
   and the RUC today. The composition-root text names `folders`, `media` and `pdf_unlocker`.

Test: `uv run pytest -q tests/unit/test_docs.py && npx prettier --check docs/runbook.md`

## Finish review (2026-12-07)

Fixed: a lock per account and month; a month that is not over answers BA-007; the focus stays while a file waits for
"Es una factura" (narrows D7 and D9); a front-door test for the Step 13 change in `kernel/front_door.py` (a button
never moves another module's focus).

Deferred, to settle before `bank` is enabled: the intake runs inside the webhook transaction (runbook §19). Later: a
PDF that was never encrypted is filed as sent; D11 records the totals of a PDF that is not the one kept;
`password_secret` may name any secret but a `sol_` one.

## Finish

The usual finish: the sigil reviewers on part 2's diff (`py-code-reviewer`, `py-security-auditor`, required here:
passwords, decrypted files, the helper process), the full suite, the `Plan-Done` commit, push, the pull request "ERP
E4b part 2: Estados de cuenta in Admin and the statement intake", merge when `pr-ready` exits 0 (no `--delete-branch`
while the lane's worktree has the branch). In `docs/plan-erp.md` mark row E4b done (with the date and both pull
requests); no other roadmap edit. Tell the coordinator the composition-root change of Step 18 is waiting. Stop after
the merge.
