# "Nueva cuenta" asks four things (E-D748)

Owner, 2026-12-20: ask bank, currency, last four and first month; derive the rest; show name, folder and an
example file name with Guardar / Cancelar. Existing accounts keep working unchanged. No migration, no deploy.

## Step 1: the bank finds the format and the folders itself `[worker]`

Files: `src/invoicebot/modules/bank/settings.py`, `statement.py`, `coverage.py`,
`tests/unit/test_bank_statement.py`, `tests/unit/test_bank_coverage.py` (or the existing coverage test file).

- `BankAccount.format: Literal["range", "month"] | None = None`.
- `statement.match`: `"range"` and `"month"` behave as today. `None` uses `_range_period(header)`, and only
  when that returns `None`, `_month_period(header)`.
- `coverage.year_folder`: for each level the exact name first (`folders.child`); else the first folder of
  `folders.children(parent)` whose name equals it with `casefold()`. Same match with `create` true and false;
  only when neither matches does `create=True` call `ensure_folder`.

Tests: no format + two-date header → matched; no format + month-name header → matched; no format + a range
that is not one month, with a month line too → `NotOneMonth`; a `"month"` account ignores a two-date header as
today. Folders: `Banco A/Soles` existing, account says `BANCO A/SOLES`: `create=False` returns the existing
year folder, `create=True` creates no second bank or currency folder.

Test: `uv run pytest -q -n0 tests/unit/test_bank_statement.py <coverage test file>`

## Step 2: derive the account from the four answers `[worker]`

Files: new `src/invoicebot/modules/bank/new_account.py`, `src/invoicebot/modules/bank/api.py` (re-export),
new `tests/unit/test_bank_new_account.py`.

`bank_name_fits(text) -> bool`: after collapsing spaces, 1 to 30 characters, no `/`, at least one ASCII letter
or digit once accents are folded (`names.fold`).

`new_account(*, bank, currency, last4, first_month, others, taken_codes, passwords) -> dict[str, str]`
(`others`: account mappings of the server and the added ones; `taken_codes`: more codes in use):

- `bank`: spaces collapsed. `slug`: `fold(bank)`, only `a-z0-9`.
- `code`: `slug[:3].upper() + "-S"` (PEN) or `"-D"` (USD); if in `others` codes or `taken_codes`, append
  `2`, `3`, … until free.
- `name`: `bank`; `bank + " " + last4` when an account of the same currency has that name (casefold).
- `sheet_code`: `bank.upper()`; `+ " " + last4` when an account of the same currency has it (casefold).
- `bank_folder`: `bank`, or the spelling of an existing account's `bank_folder` equal by casefold.
- `currency_folder`: `"SOLES"` / `"DOLARES"`, or the spelling an account of that bank folder already uses,
  equal by casefold.
- `password_secret`: `"bank_" + re.sub(r"[^a-z0-9]+", "_", fold(bank)).strip("_")`, present only when that
  exact name is in `passwords`.
- also `currency`, `last4`, `first_month`. No `format` key.

`example_file_name(account, erp) -> str`: `names.statement_file_name` for the account's `first_month`, with
`erp.modules["bank"]["file_name"]` or `DEFAULT_FILE_NAME`.

Tests: "BCP"/PEN → `BCP-S`, name `BCP`, sheet `BCP`, folders `BCP`/`SOLES`, no password; USD → `-D`,
`DOLARES`; code taken → `BCP-S2`, twice → `BCP-S3`; same bank and currency → name and sheet end in last4;
same bank other currency → plain name; existing `Bcp`/`Soles` folders reused; `bank_bcp` in passwords → set;
"Banco de Crédito" → code `BAN-S`, secret `bank_banco_de_credito`; every result validates with `BankAccount`,
a 30-character bank with a clash included; `bank_name_fits` rejects "", "a/b", 31 characters, "###";
the example name for `2026-01` is `statement_file_name`'s, and follows a configured `file_name`.

Test: `uv run pytest -q -n0 tests/unit/test_bank_new_account.py`

## Step 3: the four questions in /admin `[worker]`

Files: `src/invoicebot/modules/admin/module_accounts.py`, `texts_es.py`, `specs/erp/admin/spec.md`,
`tests/integration/test_admin_modules.py`, `test_live_run_bank.py`, `turn_on_chat.py`.

Questions, in order, stored in the focus as `bank`, `currency`, `last4`, `first_month`: AD-631, AD-633,
AD-634, AD-638. A bank answer that fails `bank_api.bank_name_fits` gets AD-641. Currency buttons are AD-514
(PEN) and AD-515 (USD); typed text matches a title ignoring case and accents. The preview (AD-643) and the save
both build the account with `bank_api.new_account` from the answers and the accounts and passwords of that
moment (`taken_codes`: the codes of the stored added rows). The audit row, the AD-629/630 `setting` (the code)
and `_refused` stay. `_taken` and AD-642 go.

Texts (exact, in `texts_es.py` and the spec rows):

- AD-631 `Cuenta nueva. ¿De qué banco es? Escribe su nombre, como BCP.`
- AD-643 `Cuenta {name}\nCarpeta: {folders}\nArchivo: {file}`
- AD-514 `Soles`, AD-515 `Dólares` (constants renamed `CURRENCY_PEN`, `CURRENCY_USD`)
- removed with their spec rows: AD-513, AD-632, AD-635, AD-636, AD-637, AD-639, AD-640, AD-642
- R-A34 becomes: `The bank's "Datos" has "Nueva cuenta" (amends R-A27; E-D748): it asks the bank, the
  currency, the last four digits and the first month, derives the code, name, book code, folders and password,
  shows the name, the folder and an example file name, and saves it (E-D523) and audits it. The statement's
  format is read from the statement. One that clashes with the others, or would stop a module that reads the
  accounts, is refused.`
- a new row E-D748 in the decisions table: the derivation rules of step 2, owner 2026-12-20.

Tests: keep every behaviour covered (preview, saved row, cancel, AD-644 clash by last four and currency, an old
save button stores nothing, non-owner AD-156, restart). The taken-code test becomes: a second account of the
same bank and currency is saved as `...-S2` and leaves the first as it was.

Test: `uv run pytest -q -n0 tests/integration/test_admin_modules.py tests/integration/test_live_run_bank.py
tests/unit/test_kernel_texts.py tests/unit/test_text_style.py`

## Step 4: the manuals `[worker]`

Files: `docs/manual/live-run.md`, `turn-on.md`, `erp-modules.md`, `config/erp.example.yaml`.

Describe the four questions and the summary where "Nueva cuenta" is walked; `format` in the example is
optional and read from the statement when absent; matching folders ignores case.

Test: `uv run pytest -q -n0 tests/unit/test_kernel_texts.py`

Finished 2026-12-20. Review changed: the bank question is AD-518 and the currency titles AD-516/517.
