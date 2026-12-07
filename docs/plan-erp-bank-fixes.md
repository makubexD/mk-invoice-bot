# Plan: bank part 1 fixes (post-merge review of PR #120)

The findings of the code review and the security audit run after PR #120 merged. Branch `erp/bank-fixes`.
Approved in advance by the coordinator (2026-12-07). Steps 13-18 of `plan-erp-bank-statements.md` stay waiting.

Every step is inline by the coordinator's rule (no `mk-exec`). No core file changes: `app.py`, `cli.py`,
`pipeline/`, `config/models.py`, `api/intake_route.py` and `modules/expenses` are not touched.

Integration tests use `TEST_DATABASE_URL=postgresql://invoicebot:invoicebot@localhost:5432/erp_bank_test`.

## Step 1: An encrypted PDF is never kept as it came `[inline: coordinator rule, no mk-exec]`

Files: `src/invoicebot/pdfunlock/__main__.py`, `src/invoicebot/pdfunlock/unlock.py`,
`src/invoicebot/kernel/pdf_unlock.py`, `tests/unit/test_pdfunlock_helper.py`,
`tests/unit/test_pdfunlock_client.py`.

A PDF with an empty user password (owner password only) opens with no password, so it is `plain` today and the
encrypted original is handed back to be filed (R-G33).

1. Helper: when `FPDF_GetSecurityHandlerRevision(document.raw) != -1`, the answer carries `pdf`, the copy saved
   with `FPDF_REMOVE_SECURITY`, also in the `plain` state. `state` and `was_locked` still say only whether a
   password was needed (BA-002's wording).
2. Client: `data` is the decoded `pdf` when the answer has one, else the input.
3. Update the module docstring and `UnlockedPdf`'s.
4. Cases: `statement_pdf(lines, password="")` → `plain`, `was_locked` False, `data` has no `/Encrypt`, opens with
   no password and holds the same text; a never-encrypted PDF → no `pdf` key and the input bytes; a client
   `plain` answer with `pdf` → the decoded copy.

Test: `uv run pytest -q tests/unit/test_pdfunlock_helper.py tests/unit/test_pdfunlock_client.py`

## Step 2: Tighter limits for the unlock helper `[inline: coordinator rule, no mk-exec]`

Files: `src/invoicebot/pdfunlock/__main__.py`, `tests/unit/test_pdfunlock_helper.py`.

A 16 KB PDF drove the helper to 663 MB and 27 s of CPU, and it sets no core limit while holding the passwords.

1. `MAX_ADDRESS_SPACE_BYTES` 512 MiB, `MAX_CPU_SECONDS` 10, `RLIMIT_CORE` `(0, 0)` (R-9.1, R-9.2).
2. Cases, all against the real helper process: the core limit is among the limits set; a 50-page statement and a
   PDF near `max_bytes` still open; a small PDF whose Flate content stream repeats `Tj` millions of times ends
   in `RuntimeError` or `PdfUnreadable`, not in `TimeoutError`.

Test: `uv run pytest -q tests/unit/test_pdfunlock_helper.py`

## Step 3: The unlock helper runs sandboxed and one at a time `[inline: coordinator rule, no mk-exec]`

Files: `src/invoicebot/pdfunlock/unlock.py`, `tests/unit/test_pdfunlock_client.py`,
`docs/plan-erp-bank-statements.md`.

The extract helper gets the sandbox prefix (D147) and the heavy slot; the unlock helper, which parses a chat
file and holds every bank password, gets neither.

1. `HelperUnlocker` gains `helper_prefix: tuple[str, ...] = ()`, prepended to argv, and `slot: asyncio.Semaphore`
   (default: one of its own), held while the helper runs. `timeout_s` still times only the run.
2. `build_unlocker(store, bank_section, *, helper_prefix, slot)`: both required, so the wiring cannot forget them.
3. In `plan-erp-bank-statements.md`, Step 15 says `unlock` is never called while `HEAVY` is held (it is not
   reentrant), and Step 18's composition-root text passes `helper_prefix=prefixes.image, slot=HEAVY`.
4. Cases: the prefix comes first in argv; two concurrent `unlock` calls run the helper one after the other; a
   slot held elsewhere keeps the helper from starting.

Test: `uv run pytest -q tests/unit/test_pdfunlock_client.py tests/unit/test_docs.py`

## Step 4: A number after the account does not hide it `[inline: coordinator rule, no mk-exec]`

Files: `src/invoicebot/modules/bank/statement.py`, `tests/unit/test_bank_statement.py`.

`Cuenta: 191-****1234 - 01/12/2026` is joined into `191****123401` and answered "not a statement" (D14).

1. Besides each joined run, a whitespace-separated part of it that is an account on its own (it has a `*`, or at
   least 8 characters without its dashes) is a token too.
2. Cases: `Cuenta: 191-****1234 - 01/12/2026` and `Cuenta: 191-****1234 1 de 2` match; the same with an unmasked
   `191-1234561234`; a spaced `**** **** 1234` still matches; a line of another account (`191-****5678`) does not.

Test: `uv run pytest -q tests/unit/test_bank_statement.py`

## Step 5: Optional legacy groups and long names in lists `[inline: coordinator rule, no mk-exec]`

Files: `src/invoicebot/modules/bank/names.py`, `src/invoicebot/modules/bank/reminder.py`,
`tests/unit/test_bank_names.py`.

1. `_legacy_match`: a `month` or `year` group that did not take part is no match, not a crash of the daily
   reminder.
2. `account_list_label(account)`: `account_label` with the name cut to 20 characters (spec §4), used by the
   reminder's list lines. `account_label` stays whole for the single-account texts.
3. Cases: `EECC (?P<month>\w+)?-?(?P<year>\d{4})\.pdf` against `EECC -2026.pdf` → `None`; a 25-character name →
   its first 20 and the currency word.

Test: `uv run pytest -q tests/unit/test_bank_names.py && TEST_DATABASE_URL=postgresql://invoicebot:invoicebot@localhost:5432/erp_bank_test uv run pytest -q tests/integration/test_bank_reminder.py`
