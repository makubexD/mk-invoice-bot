# Early row follow-ups, then turn early filing on

Owner's answers, 2026-12-23, to the four open points of `docs/plan-receipt-download-2.md`:

1. An edit that keeps the `Clave` and is not answered with code 1: **tell the admins, leave the row** (step 1, 2).
2. The BR-D30 alert keeps the full `Clave`: **no change**.
3. `invoice forget --purge` **names the early row** (step 3).
4. **Fix first, then turn on**: that answer is the owner's GO for "After merge" below. It does not cover the
   `perunio` host steps of phase 1.

The worker is off: every step is inline.

**Before step 1:** this plan has not had its Opus review at high effort yet. Run it (`py-code-reviewer`, with
`file_pending.py`, `validate.py`, `edits.py` and both `forget.py`), and commit any fixes as
`docs: plan early row follow-ups edits`.

## Step 1: the BR-D31 notice text `[inline: user-facing copy and spec]`

Files: `specs/06-business-rules.md`, `src/invoicebot/rules/catalog.py`, `src/invoicebot/rules/messages_es.py`.

BR-D31, shaped like BR-D30 (an admin notice, no state change, nothing to the sender): the row filed before the PDF
still matches its invoice by `Clave` and sheet, but SUNAT's answer for it is no longer code 1.

Text: `⚠️ La fila con Clave {clave} en «{flow_label}» puede estar desactualizada: el comprobante #{id} cambió y
SUNAT no lo ha confirmado. Revísala en la hoja.`

Test: `uv run pytest -q tests/unit/test_catalog_texts.py tests/unit/test_catalog_format.py tests/unit/test_rules_parity.py tests/unit/test_text_samples.py tests/unit/test_text_style.py`

## Step 2: send BR-D31 `[inline: judgment about where it runs, worker off]`

Files: `src/invoicebot/pipeline/file_pending.py`, `specs/05-open-questions.md`, `docs/platform-map.md`,
`tests/integration/test_pipeline_file_pending.py`.

In the handler's first transaction only (the release one; `_claim_row` also releases and must not notify twice):
after the stale release, when the state is one of `_EARLY_STATES`, a pending row is still there and `sunat_answer` is
missing or not `accepted`, queue BR-D31 to the admins with `queue_admin_alert` and `invoice_id`. The row and its
record stay. A failure here is retried with the release. Update D251: replace "owner decision pending" with this.

Check first that every edit path of a filed receipt (`apply_fields`, field answers, `correct_key`) goes back through
validate, which queues `file_pending`; one that does not would never send BR-D31. BR-D31 keeps the row, so a second
run would send it again: decide between once per edit and once per run, and record it in D251.

Cases:

- the real edit, then validate, then `file_pending`: one BR-D31 (not only `save_reading` plus `world.run`);
- the same run twice after one edit: the result decided above;
- filed, total edited, no SUNAT answer: one BR-D31, no new append or update, the pending row kept;
- the same with an answer of code 0: one BR-D31;
- filed, run again with code 1: none;
- filed, key changed: BR-D30 only;
- never filed, not code 1: none;
- filed, then delivered: none.

Test: `uv run pytest -q tests/integration/test_pipeline_file_pending.py tests/integration/test_orphan_row.py`

## Step 3: the purge report names the early row `[inline: personal data, worker off]`

Files: `src/invoicebot/store/forget.py`, `src/invoicebot/ops/forget.py`, `tests/integration/test_ops_forget.py`,
`tests/integration/test_store_forget.py`.

`ForgetTarget` gets `pending_row: tuple[str, str] | None`, read under the same lock. When `--purge` and it is set, both
the dry run and the apply report add `sheet: the early row with Clave <key> in flow <flow> stays; remove it and its
Drive files by hand`. The apply reads it before the purge deletes it. Nothing new is logged. Remove that known limit
from D251 (`specs/05-open-questions.md`).

Cases: purge dry run with a pending row prints the line; purge apply prints it; no pending row: no line; a key
release without `--purge`: no line, and the columns stay.

Test: `uv run pytest -q tests/integration/test_ops_forget.py tests/integration/test_store_forget.py`

## After merge (host steps, the owner's GO of 2026-12-23)

1. Find the version the host runs and list what a deploy of `main` adds. Tell the owner that list before deploying:
   the GO was for early filing and two new columns. If `main` brings other migrations or other undeployed behavior,
   stop and get an OK for that list.
2. Check that the live flow A `path` and `filename` use no `razon_social`. If they do, stop and ask.
3. Deploy (migration 0088 included).
4. Set `deliver_without_docs: true` in the live flow A and reload the config.
5. Ask the owner to send one new receipt that SUNAT accepts. Check the row shows `PDF pendiente`, and that after the
   PDF arrives the same row has its link.

To roll back: set the flag to `false` and let the queue drain before installing an older image (it fails unknown steps).
