# Lane A: the gaps end by themselves and are not silent

Lane A of `docs/plan-stores-one-place.md`. It builds rules 1, 3 and 4 of D257 (`specs/05-open-questions.md`):

1. A receipt fetched by its issuer's approved learned link closes that issuer's `PORTAL_MISSING` gap.
2. The daily digest names again each open gap of a non-digest kind, every `gaps.realert_days`.
3. A receipt read whole closes its issuer's `PARSER_MISS` gap.

The spec and doc lines are already merged (R-11.8, R-11.9, spec 06 section 3, the platform map, the manual). This
lane changes code and tests only.

## Files of this lane

Only these. Another lane owns every other file.

- `src/invoicebot/store/gaps.py`, `tests/integration/test_store_gaps.py`
- `src/invoicebot/pipeline/gaps.py`, `tests/integration/test_pipeline_gaps.py`
- `src/invoicebot/pipeline/fetch.py`, `tests/integration/test_pipeline_fetch.py`
- `src/invoicebot/pipeline/extract.py`, `tests/integration/test_pipeline_extract.py`

Not touched, on purpose: `pipeline/reevaluate.py` (it imports `pipeline/resume.py`, which imports
`pipeline/fetch.py`, so the fetch step cannot import it), `pipeline/link_learning.py`, `app.py` and
`fetchers/qr_link.py` (lane B), `rules/messages_es.py` (the digest's text does not change).

## Design

- **One statement closes a gap that is open.** `store/gaps.py` gets `close_open_gap(conn, fingerprint)`: one
  `UPDATE` that moves the gap to `closed` only from `open` or `reported` and returns the row, or `None` when
  nothing moved (an unknown fingerprint, or a gap that is `fixed`, `closed` or `ignored`). `pipeline/gaps.py` gets
  `close_open(conn, gap_fingerprint, repo)`: it calls that function and, when a row came back with an issue,
  queues the `close_issue` outbox row. There is no read before the write, so a `/gap ignorar` or a second receipt
  at the same moment cannot be overwritten or queue a second close. Both new rules use it.
- **The learned link's rule** is `close_served(conn, ruc_emisor, repo)` in `pipeline/gaps.py`: when
  `store.learned_links.get` gives a row in state `APPROVED`, it calls `close_open` with
  `portal_gap_fingerprint(ruc_emisor)`. The fetch step calls it in `_record_found` whenever the fetcher that got
  the files is `qr_link` (`fetcher == QR_LINK_FETCHER`), after the `_prove_followed_link` block, so the receipt
  that approves a link at its first proof (D256) also closes the gap. It does not ask for `result.link`: that is
  `None` when the approved link served a receipt with no QR link of its own (`fetchers/qr_link.py`, `_followed`),
  and those are the receipts that wait under a `PORTAL_MISSING` gap. It runs in the fetch step's transaction.
- **No invoice is sent back.** Invoices waiting in `MANUAL_REQUIRED` under the closed gap keep their state and
  their [Reintentar] (roadmap question 1).
- **The reminder is in the digest.** `alert_due` and `unreported_overdue` in `store/gaps.py` return only `open`
  and `reported` gaps (today they also return `fixed` and `closed` ones, which did not matter while few gaps
  closed). `_queue_digest` then lists the due gaps of the digest kinds and, after them, the due gaps of every
  other kind in `GAP_KINDS` whose `last_alert_at` is set. A gap never alerted is not a reminder: its first alert
  comes from its issue (`issue_opened`) or from the overdue alert (R-11.11). All listed gaps are stamped with
  `mark_alerted`. The line and the message are the existing `GAP_DIGEST_LINE` and `GAP_DIGEST_admin`.
- **A gap that closed before its issue existed stays closed.** A new `PORTAL_MISSING` issue can wait 12 hours for
  its probe (D193), and any issue can wait for the day's budget, so the new rules will often close a gap whose
  `create_issue` row is still queued. Today `mark_reported` would then move the closed gap back to `reported` and
  `issue_opened` would alert the owner. `mark_reported` now keeps `closed` as it keeps `ignored`, and
  `issue_opened` closes the new issue at once (a `close_issue` row) and sends no alert.
- **`PARSER_MISS`** closes in the extract handler's own success transaction (`make_extract_handler`, where the
  reading is saved and the invoice goes to `ROUTING`): when the reading has `ruc_emisor`, `close_open` is called
  with `fingerprint(PARSER_MISS, ruc_emisor)` and `gaps.gaps_cfg.github.repo`. A reading that fails, and a receipt
  whose data a person typed, close nothing.

## Known limits

- A gap opened again keeps the link of its closed issue; the issue on GitHub is not opened again (D157's
  behaviour for any closed gap). Each later close of that gap writes one more close and comment on the same
  issue.
- A `PARSER_MISS` gap of an issuer whose photos are sometimes unreadable closes and opens in turn. A close does
  not reset the gap's count, so after the first close one unreadable receipt is enough to open it again. Each
  close of a gap with an issue costs two GitHub writes of the day's 20 (R-11.10).
- The learned link's rule needs a receipt: an approval that no receipt follows closes nothing.
- The rule reads the issuer's row, not the link of this receipt: a receipt `qr_link` fetched by its own QR link on
  another host also closes the gap of an issuer whose learned link is approved.
- An issuer served by a taught portal (D219) keeps its `PORTAL_MISSING` gap: nothing here closes it, the digest
  names it every 7 days, and the owner ends it with `/gap ignorar`.
- Once a learned link closed a gap, a store card with an `active` portal deployed later no longer resumes the
  invoices that still wait under it: the re-check at a start reads only open gaps (D157). They keep [Reintentar].
- The success path of every extraction now writes to one `gaps` row by its key.

## Step 1: the due queries return only open gaps `[worker]`

Files: `src/invoicebot/store/gaps.py`, `tests/integration/test_store_gaps.py`.

Change: in `alert_due` and in `unreported_overdue`, replace the condition `state <> 'ignored'` with
`state IN ('open', 'reported')`. Update the two docstrings: "Return raised, open or reported gaps ..." and cite
D257 beside the requirement each already names. Change nothing else in the file.

Tests (docstrings start with `R-11.8, D257` for `alert_due` and `R-11.11, D257` for `unreported_overdue`), each
with `realert_days` 7:

| Case                                                                               | Expected     |
| ---------------------------------------------------------------------------------- | ------------ |
| `alert_due`: a raised `open` gap, never alerted                                    | returned     |
| `alert_due`: a raised `reported` gap, last alert 8 days ago                        | returned     |
| `alert_due`: a raised `reported` gap, last alert 1 day ago                         | not returned |
| `alert_due`: a raised gap moved to `closed` (`mark_closed`), last alert 8 days ago | not returned |
| `alert_due`: a raised gap moved to `fixed` (`mark_fixed`), last alert 8 days ago   | not returned |
| `alert_due`: a raised gap that was ignored (`ignore_gap`), last alert 8 days ago   | not returned |
| `alert_due`: a gap not yet raised (count under its kind's threshold)               | not returned |
| `unreported_overdue`: an `open` gap raised 25 hours ago, no issue, never alerted   | returned     |
| `unreported_overdue`: the same gap moved to `closed` (`mark_closed`)               | not returned |
| `unreported_overdue`: the same gap moved to `fixed` (`mark_fixed`)                 | not returned |
| `unreported_overdue`: the same gap ignored (`ignore_gap`)                          | not returned |

Keep the existing tests of both functions; a case above that one of them already proves needs no second test.

Test: `uv run pytest -q tests/integration/test_store_gaps.py`

## Step 2: the digest names an open gap again `[worker]`

Files: `src/invoicebot/pipeline/gaps.py`, `tests/integration/test_pipeline_gaps.py`.

Change, in `_queue_digest` only (plus the module docstring and `daily_digest`'s docstring, which gain one sentence
on the reminder and cite D257):

- `due` stays the `alert_due` of `gaps_cfg.digest_kinds`.
- `reminders` is the `alert_due` of every kind in `GAP_KINDS` that is not in `gaps_cfg.digest_kinds`, keeping only
  the gaps whose `last_alert_at` is not `None`.
- When both are empty, return 0 as today. Else one message per admin as today, its lines being `due` then
  `reminders`, each in the order `alert_due` returns; `mark_alerted` gets the fingerprints of both.

Tests (docstrings start with `R-11.8, D257`):

| Case                                                                        | Expected                                                                                                              |
| --------------------------------------------------------------------------- | --------------------------------------------------------------------------------------------------------------------- |
| a `reported` `PORTAL_MISSING` gap with an issue, last alert 8 days ago      | one `GAP_DIGEST_admin` per admin with the line `• portal de descarga desconocido — RUC <ruc>`; `last_alert_at` is now |
| the same gap, last alert 2 days ago                                         | no digest                                                                                                             |
| a raised `PORTAL_MISSING` gap, never alerted, raised 1 hour ago             | no digest and no overdue alert; `last_alert_at` stays null                                                            |
| a `PORTAL_MISSING` gap closed with `close_gap`, last alert 8 days ago       | no digest                                                                                                             |
| a closed `PORTAL_MISSING` gap with no issue, never alerted, raised 25 h ago | no digest and no overdue alert                                                                                        |
| an ignored `PORTAL_BROKEN` gap, last alert 8 days ago                       | no digest                                                                                                             |
| a due `PARSER_MISS` gap and a `PORTAL_MISSING` gap last alerted 8 days ago  | one message; the `PARSER_MISS` line comes first, the `PORTAL_MISSING` line second; both stamped                       |
| `daily_digest` run twice in a row over the first case                       | the second run queues nothing                                                                                         |

Test: `uv run pytest -q tests/integration/test_pipeline_gaps.py`

## Step 3: `close_open` and `close_served` `[worker]`

Files: `src/invoicebot/store/gaps.py`, `tests/integration/test_store_gaps.py`, `src/invoicebot/pipeline/gaps.py`,
`tests/integration/test_pipeline_gaps.py`.

Change in `store/gaps.py`: add, after `mark_closed`,

```python
async def close_open_gap(conn: AsyncConnection[Any], fingerprint: str) -> GapRow | None:
    """Move an open or reported gap to closed and return it, None when nothing moved (D257); does not commit."""
```

One statement: `UPDATE gaps SET state = 'closed' WHERE fingerprint = %s AND state IN ('open', 'reported')
RETURNING` the ten columns `get_gap` selects, in that order, read with `_gap_row`.

Change in `pipeline/gaps.py`: add a private `_queue_close(conn, issue_url, repo)` that holds the `outbox.add` of
the `close_issue` row, and make `close_gap` call it (its behaviour does not change). Then add two public functions
after `close_if_fixed`. Neither commits; the caller owns the transaction.

```python
async def close_open(conn: AsyncConnection[Any], gap_fingerprint: str, repo: str) -> None:
    """Close the gap when it is open or reported, and its issue with it (D257)."""


async def close_served(conn: AsyncConnection[Any], ruc_emisor: int, repo: str) -> None:
    """Close the issuer's PORTAL_MISSING gap when its learned link is approved (D257)."""
```

- `close_open`: `close_open_gap`; when it returns a row whose `issue_url` is not `None`, `_queue_close`. It does
  not call `get_gap`.
- `close_served`: `learned_links.get(conn, ruc_emisor)` (import `learned_links` from `invoicebot.store`); return
  unless the row exists and its state is `learned_links.APPROVED`; else `close_open` with
  `portal_gap_fingerprint(ruc_emisor)` from `invoicebot.gaps.kinds`.

Tests (docstrings start with `D257`). In `test_store_gaps.py`:

| Case                                 | Expected                                                |
| ------------------------------------ | ------------------------------------------------------- |
| `close_open_gap` on a `reported` gap | returns the row with state `closed` and its issue URL   |
| `close_open_gap` on an `open` gap    | returns the row with state `closed`, `issue_url` `None` |
| `close_open_gap` on an ignored gap   | returns `None`; the state stays `ignored`               |
| `close_open_gap` on a `fixed` gap    | returns `None`; the state stays `fixed`                 |
| `close_open_gap` on a `closed` gap   | returns `None`                                          |
| `close_open_gap` on an unknown key   | returns `None`                                          |

In `test_pipeline_gaps.py`:

| Case                                                                          | Expected                                                            |
| ----------------------------------------------------------------------------- | ------------------------------------------------------------------- |
| `close_open` on a `reported` gap with an issue URL                            | state `closed`; one `github` outbox row `close_issue` with that URL |
| `close_open` on an `open` gap with no issue                                   | state `closed`; no `github` outbox row                              |
| `close_open` on a fingerprint with no row                                     | nothing changes, no error                                           |
| `close_open` on an ignored gap                                                | state stays `ignored`; no outbox row                                |
| `close_open` on a `fixed` gap                                                 | state stays `fixed`; no outbox row                                  |
| `close_open` twice on a `reported` gap with an issue                          | one `close_issue` row in all                                        |
| `close_served`, the issuer's link `approved`, its `PORTAL_MISSING` `reported` | the gap is `closed`, one `close_issue` row                          |
| `close_served`, the issuer's link in state `worked`                           | the gap stays `reported`                                            |
| `close_served`, the issuer's links rejected                                   | the gap stays `reported`                                            |
| `close_served`, no learned link row                                           | the gap stays `reported`                                            |
| `close_served`, the link `approved`, the issuer has no gap                    | nothing changes, no error                                           |

Test: `uv run pytest -q tests/integration/test_store_gaps.py tests/integration/test_pipeline_gaps.py`

## Step 4: an issue that opens for a closed gap is closed at once `[worker]`

Files: `src/invoicebot/store/gaps.py`, `tests/integration/test_store_gaps.py`, `src/invoicebot/pipeline/gaps.py`,
`tests/integration/test_pipeline_gaps.py`.

Change in `store/gaps.py`, `mark_reported` only: the `CASE` keeps the state when it is `ignored` or `closed`
(`CASE WHEN state IN ('ignored', 'closed') THEN state ELSE 'reported' END`); the URL is stored as today. The
statement gains `RETURNING state` and the function returns that state (`str | None`, `None` for an unknown
fingerprint). Its docstring says so and cites D257.

Change in `pipeline/gaps.py`, `issue_opened` only: keep the state `mark_reported` returns. Before the existing
condition, when that returned state is `closed` and the `issue_url` read by `get_gap` is not the new one, call
`_queue_close(conn, issue_url, gaps_cfg.github.repo)` and return. No alert is queued and `mark_alerted` is not
called. The state is the one after the update, not the one `get_gap` read: a fetch or an extraction can close the
gap between the two statements, and the update waits for it. This holds for every kind, a digest kind included.
The docstring gains one sentence and cites D257. A repeated call with the same URL queues nothing, as today.

Tests (docstrings start with `R-11.5, D257`). In `test_store_gaps.py`, where each row also checks that
`mark_reported` returns the state the row expects, and one more row checks `None` for an unknown fingerprint:

| Case                              | Expected                                    |
| --------------------------------- | ------------------------------------------- |
| `mark_reported` on a `closed` gap | the state stays `closed`; the URL is stored |
| `mark_reported` on an `open` gap  | the state is `reported`; the URL is stored  |
| `mark_reported` on a `fixed` gap  | the state is `reported`, as today           |
| `mark_reported` on an ignored gap | the state stays `ignored`, as today         |

In `test_pipeline_gaps.py`:

| Case                                                                              | Expected                                                                                                                     |
| --------------------------------------------------------------------------------- | ---------------------------------------------------------------------------------------------------------------------------- |
| `issue_opened` for a `closed` `PORTAL_MISSING` gap that had no issue              | the URL is stored; the state stays `closed`; one `close_issue` row with that URL; no admin alert; `last_alert_at` stays null |
| the same call a second time (the outbox row retried)                              | still one `close_issue` row; no alert                                                                                        |
| `issue_opened` for a `closed` `PARSER_MISS` gap that had no issue (a digest kind) | the state stays `closed`; one `close_issue` row                                                                              |
| `issue_opened` for an `open` `PORTAL_MISSING` gap                                 | `reported`, one admin alert, no `close_issue` row (unchanged)                                                                |

Test: `uv run pytest -q tests/integration/test_store_gaps.py tests/integration/test_pipeline_gaps.py`

## Step 5: a receipt fetched by an approved link closes the portal gap `[worker]`

Files: `src/invoicebot/pipeline/fetch.py`, `tests/integration/test_pipeline_fetch.py`.

Change, in `_record_found` only: import `close_served` beside `close_if_fixed`; after the existing
`if result.link is not None:` block (not inside it), add

```python
if fetcher == QR_LINK_FETCHER:
    await close_served(conn, int(inputs.invoice.ruc_emisor), inputs.cfg.gaps.github.repo)
```

`QR_LINK_FETCHER` is already imported. Add "(D257)" and one sentence to the function's docstring. The two
`close_if_fixed` calls stay as they are.

Tests (docstrings start with `D257`). Build on the file's existing learned-link tests (the ones that end with a
row `approved` with 1 proof and with a row `worked`). Their fixture `_no_learned_links` does not clear `gaps`:
clear the table in these tests as the file's gap tests do.

| Case                                                                                                                                                                          | Expected                                                                   |
| ----------------------------------------------------------------------------------------------------------------------------------------------------------------------------- | -------------------------------------------------------------------------- |
| the issuer has a `reported` `PORTAL_MISSING` gap with an issue; a receipt gets its files by a link the bot wrote whole (approved at this first proof)                         | the gap is `closed`; one `close_issue` outbox row with the issue's URL     |
| the same, but the link only reaches `worked`                                                                                                                                  | the gap stays `reported`; no `close_issue` row                             |
| the issuer's link is already `approved` and its gap `reported`; a receipt with no QR link (`document_url` `None`) gets its files from `qr_link`, whose result has `link=None` | the gap is `closed`; one `close_issue` row                                 |
| the same as the first, and another invoice of the issuer waits in `MANUAL_REQUIRED` under the gap                                                                             | that invoice is still `MANUAL_REQUIRED` with its rule; no BR-F12 is queued |
| the issuer's link is `approved` and its gap `reported`; a receipt gets its files from the portal fetcher, not from `qr_link`                                                  | the gap stays `reported`                                                   |

Test: `uv run pytest -q tests/integration/test_pipeline_fetch.py -k "gap or learned or link"`, then the whole file
once.

## Step 6: a receipt read whole closes the parser gap `[worker]`

Files: `src/invoicebot/pipeline/extract.py`, `tests/integration/test_pipeline_extract.py`.

Change, in `make_extract_handler`'s success transaction only (the one that calls `save_reading`, `set_state` to
`ROUTING` and `enqueue`): after `save_reading`, when `reading.value("ruc_emisor")` is not `None`, call
`close_open(conn, fingerprint(PARSER_MISS, ruc_emisor), gaps.gaps_cfg.github.repo)`. Import `close_open` beside
`raise_gap`; `fingerprint` and `PARSER_MISS` are already in the module. Add one sentence citing D257 to the
handler's docstring.

Tests (docstrings start with `BR-E06, D257`):

| Case                                                                                                | Expected                                                                |
| --------------------------------------------------------------------------------------------------- | ----------------------------------------------------------------------- |
| the issuer has a `reported` `PARSER_MISS` gap with an issue; a receipt of that issuer is read whole | the invoice is in `ROUTING`; the gap is `closed`; one `close_issue` row |
| the same gap; a receipt of another issuer is read whole                                             | the gap stays `reported`                                                |
| the same gap; a receipt of the issuer fails with BR-E01 and still carries the RUC                   | the gap stays `reported` and its count grows by one                     |
| after the first case, a receipt of the issuer fails with BR-E01 and carries the RUC                 | the gap is `reported` again (it has an issue)                           |
| no gap at all; a receipt is read whole                                                              | the invoice is in `ROUTING`; no `gaps` row; no outbox row               |

Test: `uv run pytest -q tests/integration/test_pipeline_extract.py -k "gap or parser"`, then the whole file once.

## Finish

As `skills/next/SKILL.md` says: the review at the tier its diff gives (full: `py-code-reviewer`, Opus, high), the
lint, type and import commands, the pull request, `pr-ready`, the merge. The finish does not edit the roadmap. The
full suite runs in CI, not here.

## After merge (host steps, each with the owner's GO)

1. Deploy main to live. No config change and no migration.
2. At the next 08:00 digest, expect one "Pendientes de configuración" message that names the open
   `PORTAL_MISSING` gaps (ops issues #2, #3, #6 and #7 on 2026-12-27) and, when due, the `PARSER_MISS` one (#5).
   The owner can end any of them with `/gap ignorar <fingerprint>`.
3. At the next receipt of an issuer with an approved learned link and an open portal gap, expect the gap closed
   and its ops issue closed with the bot's comment.
