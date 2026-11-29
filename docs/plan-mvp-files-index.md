# Plan: 9t17 `files-index`

Roadmap: `docs/plan-mvp.md`, row 9t17. Branch: `feat/files-index`.

The `files` table has no index: BR-E04's `store/invoices.file_holder` (D222) joins `files` on `sha256` and on
`invoice_id`, and every invoice's file list reads by `invoice_id`, so both scan the table as it grows (9t13 review
leftover).

Checked and left out (2026-11-29): a streamed download size cap (the browser helper already sets `RLIMIT_FSIZE` to
the larger media limit before Chromium starts, so one file cannot grow past it); `corroborate` idempotency (every
caller runs it once on a fresh merge of raw readings; the shortcut is documented in `extract/corroborate.py`).

## Step 1: index files by invoice and by hash `[inline: one expand-only migration and its test]`

Files: `migrations/versions/0022_files_indexes.py`, `tests/integration/test_invoices_store.py`.

- Migration 0022 (revises 0021), expand-only like 0015: `CREATE INDEX IF NOT EXISTS ix_files_invoice_id ON files
(invoice_id)` and `CREATE INDEX IF NOT EXISTS ix_files_sha256 ON files (sha256)`; the downgrade drops both with
  `IF EXISTS`.
- New `test_files_has_the_invoice_and_hash_indexes`: `pg_indexes` holds `ix_files_invoice_id` on `(invoice_id)` and
  `ix_files_sha256` on `(sha256)`.

Test: `uv run pytest -q tests/integration/test_invoices_store.py -k indexes`
