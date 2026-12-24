# QR link follow-ups (D254)

The finish review of `docs/plan-qr-link-autolearn.md` (PR #730, live since 2026-12-24) left six Lows open. This plan
closes all six. None changes a text the sender or an admin reads, and none needs a migration or a config key.

| Low                                                                             | Step |
| ------------------------------------------------------------------------------- | ---- |
| A token link is learned again when a parameter also switches format and literal | 1    |
| No test with two connections for `record_proof` and `reject`                    | 2    |
| A QR link that is itself an unreadable PDF may end `technical`                  | 3    |
| The followed link's XML is parsed on the event loop                             | 4    |
| The link helper's browser accepts downloads                                     | 5, 6 |
| The link helper gets a writable fetch folder                                    | 7, 8 |
| A flow that lists `qr_link` before `qr_url` can lose BR-F31                     | 9    |

The worker is off (owner, 2026-12-22): every step runs in the main session, `Route: inline:worker unavailable` for
the `[worker]` ones.

Reviewed once at Opus high (`py-code-reviewer`, 2026-12-24): 0 Critical, 2 High, both fixed here (step 3 skips the
open for a PDF only; step 2's check of the lock is its seventh case).

## Step 1: a token link stays unsaved when a parameter also switches `[inline: changes a rule of D254 and its spec text]`

Files: `src/invoicebot/store/learned_links.py`, `tests/integration/test_store_learned_links.py`,
`specs/05-open-questions.md`.

Today `_difference` compares which parameters are kept as read before it compares their values. A link with a
per-receipt token, where another parameter is a format in one receipt and kept as read in the next, is `QUERY`: the
row is replaced and the admins read "saved" again, on every such receipt.

Change `_difference` to this order, after the `NOTHING` and `BASE` checks:

1. the parameter names, in order, differ: `QUERY`;
2. a parameter kept as read in both templates has another value: `LITERALS`;
3. which parameters are kept as read differs: `QUERY`;
4. else `FORMATS`.

`_change` is not touched. Update the comments of `_Differs.LITERALS` and `_Differs.QUERY`, and the docstring of
`record_proof`, to say the same. In D254's row of `specs/05-open-questions.md` reword the two sentences that give
the comparison ("other parameters on the same address (a name, the order, or which are kept as read) …" and "A
template with the saved one's parameters and another value kept as read …") so the token rule comes first: another
value in a parameter both keep as read changes nothing, whatever the formats and whichever other parameter is kept
as read.

Cases, each with the row's template, state, proofs and last receipt checked after the call. `LearnedLinkRow` and the
test helper `_facts` do not carry `last_receipt`: the test reads it with its own `SELECT last_receipt`.

- `worked` row, token `abc`, total as a format; another receipt, token `def`, total kept as read: `Proof.OTHER`, row
  untouched.
- the same on an `approved` row: `Proof.OTHER`, still `approved`, proofs untouched.
- `worked` row; another receipt, the same token, total kept as read: `Proof.LEARNED`, `worked`, 1 proof (as today).
- `approved` row, the same: `Proof.LEARNED`, back to `worked`, 1 proof (as today).
- `worked` row; another receipt with another parameter name and another token: `Proof.LEARNED`, 1 proof (as today).

The first two fail before the change and pass after; the last three pass before and after. Every existing test of
the file stays as it is and stays green.

Test: `uv run pytest -q tests/integration/test_store_learned_links.py && npx prettier --check specs/05-open-questions.md`

## Step 2: two connections on one issuer's row `[worker]`

Files: `tests/integration/test_store_learned_links.py`.

Tests only. Two connections from `db_pool`, each in its own transaction. The second call runs as a task; that it
waits is asserted the way `tests/integration/test_expenses_api.py` does near line 338 (`pg_blocking_pids` of the
second connection's backend, polled until it is not empty, 5 s at most), plus `assert not task.done()`, never by a
sleep alone. Then the first commits or rolls back and the task is awaited with a 5 s limit. The last receipt is read
with the test's own `SELECT last_receipt`.

Cases 1 to 4 and 6 pin the wait in `INSERT … ON CONFLICT DO NOTHING`, case 5 the wait in the veto's upsert, case 7
the `FOR UPDATE` of `LOCK_SQL`. Each is checked on the row read after both ended:

1. no row; A and B each bring a first proof, the same template, receipts R1 and R2. A is `LEARNED`; B waits; A
   commits; B is `APPROVED`. Row: `approved`, 2 proofs.
2. the same, and A rolls back: B is `LEARNED`. Row: `worked`, 1 proof, last receipt R2.
3. `worked` row from R1; A proves with R2 (`APPROVED`, not committed); B proves with R3 and waits; A commits; B is
   `NONE`. Row: `approved`, 3 proofs.
4. `worked` row; A rejects (True, not committed); B proves with R2 and waits; A commits; B is `NONE`. Row:
   `rejected`.
5. `worked` row from R1; A proves with R2 (`APPROVED`, not committed); B rejects and waits; A commits; B is True.
   Row: `rejected`.
6. no row; A rejects (not committed); B brings a first proof and waits; A commits; B is `NONE`. Row: `rejected`, no
   template.
7. `worked` row from R1, committed. A locks the row itself, with the test's own
   `SELECT 1 FROM learned_links WHERE ruc_emisor = %s FOR UPDATE` (not the store's constant), and does not commit. B
   starts `record_proof` with R3 and waits. A then calls `record_proof` with R2 (`APPROVED`) and commits. B is
   `NONE`. Row: `approved`, 3 proofs, last receipt R3.

All seven pass on today's code. To see that case 7 can fail, remove `FOR UPDATE` from `LOCK_SQL` in the working tree
only and run it: B still waits, now at its `UPDATE`, but returns `APPROVED` and the row has 2 proofs, so the case
fails on its values. Put the line back before the commit. Cases 1 to 6 stay green under that removal; that is
expected.

Test: `uv run pytest -q tests/integration/test_store_learned_links.py`

## Step 3: a link that answers with a PDF is not opened as a page `[worker]`

Files: `src/invoicebot/fetchers/qr_link.py`, `tests/unit/test_fetchers_qr_link.py`.

Today a link whose body is a PDF the reader gets no matching text from is then opened in the link helper. Chromium
starts a download, the helper reports `technical`, and two such tries end the fetch `TECHNICAL`, with a retry, when
nothing is wrong on our side.

`_take` returns whether the body it got is a PDF by `classify`, kept or not (False for a failed download, for a
status that is not 200 and for every other kind). `classify` is called once per body: `_take` classifies and passes
the kind to `_keep`, or `_keep` returns the kind. In `_try`, when the link itself answered with a PDF and no file
was kept, return `None` without an open: the next way of writing the link is tried. `_take_links` ignores the new
return value.

Only a PDF skips the open. `classify` says `xml` for every body that starts with `<` and is not plain `<html` or
`<!doctype html`, so an XHTML page with an XML prolog is `xml`, and it must still be opened as today.

Accepted, and written into D254's known limits in step 10: the reader returns no text both for an unreadable PDF
and when its own helper timed out, so a slow read of the right PDF now ends `NOT_FOUND` with no retry, as a PDF
found through a page's links already does.

Cases:

- every way of writing the link answers with a PDF whose text does not name the receipt: `NOT_FOUND`, the opener was
  never called, no file left in the folder.
- the first way answers with such a PDF, the second with a page whose links give both files: `OK`, the opener was
  called once, for the second.
- the link answers `<?xml version="1.0"?><!DOCTYPE html …>` (an XHTML page): the opener is called for it, and its
  page's links give the files, `OK`.
- the link answers with the XML of another invoice: the opener is still called for that link (as today).

Test: `uv run pytest -q tests/unit/test_fetchers_qr_link.py`

## Step 4: the followed link's XML is checked off the event loop `[worker]`

Files: `src/invoicebot/fetchers/portal.py`, `src/invoicebot/fetchers/qr_link.py`,
`tests/unit/test_fetchers_qr_link.py`.

The XML comes from a host the bot does not know, and its parse runs on the event loop. A first fix was taken back in
the build: a thread that wrote the file could write it after a timeout had already removed the fetch's files. So the
thread only computes.

- `portal.py`: add `xml_data_reason(data: bytes, invoice: FetchInvoice) -> FetchReason | None`, the parse and the
  match of today's `xml_reason`. `xml_reason` keeps its signature and its `OSError` handling, reads the file and
  returns `xml_data_reason(data, invoice)`.
- `qr_link.py`: `_keep` awaits `asyncio.to_thread(xml_data_reason, data, run.invoice)`. When the answer is `None`
  it writes `xml.xml` and sets `run.xml`, with no `await` between the check's return and the write. `_matching_xml`
  goes; the XML is written by the same helper as the PDF, which takes the kind (`_written` today hard-codes
  `"pdf"`).

Cases:

- the check runs in another thread than the loop's (replace `qr_link.xml_data_reason` with a function that records
  `threading.get_ident()` and then calls the real one).
- a check still running when the fetch's time is up leaves no file. The test gives the loop its own
  `ThreadPoolExecutor` (`loop.set_default_executor`). The stand-in sets a `started` event, waits on a `release`
  event (5 s at most, so a failing test cannot hang the run) and then calls the real check, on an XML that matches
  the invoice. After the `TIMEOUT` result: `started` is set; set `release`; `executor.shutdown(wait=True)`; only
  then assert the folder is empty.
- an XML of another invoice beside a good PDF, and both files of the right invoice: the existing tests, unchanged
  and green.

Test: `uv run pytest -q tests/unit/test_fetchers_qr_link.py tests/integration/test_fetchers_portal.py`

## Step 5: the link helper's browser accepts no downloads `[worker]`

Files: `src/invoicebot/fetchers/browser/session.py`, `src/invoicebot/fetchers/browser/link.py`,
`src/invoicebot/fetchers/browser/probe.py`, `tests/unit/test_browser_session.py`.

`browse` creates every context with `accept_downloads=True`. The link helper only reads a page's links.

- `BrowseOptions` gets `accept_downloads: bool`, no default. `portal_options` sets True (the portal and SOL helpers
  save downloads). `probe.py`'s `_OPTIONS` sets True (the probe waits for a download); `link.py`'s sets False.
- `session.py` gets `context_options(options: BrowseOptions) -> dict[str, Any]`, beside `launch_options`, returning
  `accept_downloads` from the options and `service_workers="block"`; `browse` creates its context from it.

Cases, in `tests/unit/test_browser_session.py`:

- `portal_options(...)` accepts downloads.
- `context_options` passes `accept_downloads` through, True and False (parametrized), and always blocks service
  workers.
- the link helper's options refuse downloads and the probe's accept them (`link._OPTIONS`, `probe._OPTIONS`).

Test: `uv run pytest -q tests/unit/test_browser_session.py tests/unit/test_browser_link.py`

## Step 6: the real-browser link tests run under the helper's own context `[worker]`

Files: `tests/integration/test_browser_link_page.py`.

Tests only. The file's `page` fixture makes its page with `browser.new_page()`, so it never sees the helper's
options. Build the page from `browser.new_context(**context_options(link._OPTIONS))` and close that context with the
page. Every existing test of the file stays as it is and stays green.

One new case: a link whose answer is a download (`Content-Disposition: attachment`, a PDF content type) ends
`technical`: the navigation fails and leaves no page. It ends the same on a context that accepts downloads, so this
pins the end, and the fixture pins that every page read runs under the helper's options.

Test: `uv run pytest -q tests/integration/test_browser_link_page.py`

## Step 7: a browser job may have no fetch folder `[worker]`

Files: `src/invoicebot/fetchers/portal.py`, `tests/integration/test_fetchers_portal.py`.

`BrowserJob.out_dir` becomes `Path | None`. In `run_browser_job`, `None` means no `check_no_parent_dir` call and no
`HELPER_OUT_DIR` in the helper's environment; a folder behaves as today. The sandbox wrapper already handles an
empty `HELPER_OUT_DIR`: it masks the whole data root read-only and binds nothing back (`BROWSER_SCRIPT` in
`sandbox.py`, not touched). Update the docstrings of both.

Cases. The stand-in helper's `out_env` mode (near line 123) writes `os.environ.get("HELPER_OUT_DIR", "")`, which
cannot tell a missing variable from an empty one: the new case needs a mode that reports
`"HELPER_OUT_DIR" in os.environ`. It calls `run_browser_job` directly, since the portal fetcher always passes a
folder.

- a job with no folder: `HELPER_OUT_DIR` is not in the helper's environment.
- a job with a folder: `HELPER_OUT_DIR` is that folder (the existing test near line 660, unchanged).

Test: `uv run pytest -q tests/integration/test_fetchers_portal.py`

## Step 8: the link opener passes no folder `[worker]`

Files: `src/invoicebot/fetchers/link_opener.py`, `src/invoicebot/fetchers/qr_link.py`,
`tests/unit/test_fetchers_qr_link.py`, `tests/integration/test_fetchers_link_opener.py`.

`LinkOpener.open` takes the link only: `async def open(self, url: str) -> LinkReport`. `BrowserLinkOpener.open`
builds its `BrowserJob` with `out_dir=None`; `QrLinkFetcher._try` calls `open(candidate.url)`. The port's docstring
loses its sentence about the folder, and `link_opener.py` loses its `Path` import. `FakeOpener.open` and the
integration test's call take the one argument: a signature change, no assertion is dropped.

Cases:

- `BrowserLinkOpener.open` starts the helper with no `HELPER_OUT_DIR` in its environment: a new mode of that file's
  `HELPER_SCRIPT` that reports `"HELPER_OUT_DIR" in os.environ`.
- the six existing tests of `tests/integration/test_fetchers_link_opener.py`, green with the new call.

Test: `uv run pytest -q tests/unit/test_fetchers_qr_link.py tests/integration/test_fetchers_link_opener.py tests/integration/test_pipeline_link_learning.py`

## Step 9: BR-F31 is sent when `qr_link` ran before `qr_url` `[worker]`

Files: `src/invoicebot/pipeline/fetch.py`, `tests/integration/test_pipeline_fetch.py`.

Today a blocked `qr_url` says nothing whenever `qr_link` is registered, and `qr_link` reports the link only when a
blocked `qr_url` attempt is already in the round. In a flow that lists `qr_link` first, neither speaks.

`decide` (`fetchers/chain.py`) walks the flow's order and lets a later fetcher run only when every earlier one is
used up, and an `ok` ends the chain. `inputs.attempts` holds the current round only (`store/fetch_attempts.py`). So
when `qr_url` runs and the round already has a `qr_link` attempt, `qr_link` came first, is over and found nothing.

In `_link_not_followed`, the `qr_url` branch returns True when the result is `GUARD_BLOCKED` and either
`inputs.link_follows` is false or `inputs.attempts` holds an attempt of `QR_LINK_FETCHER`. Update the docstring. The
`qr_link` branch is not touched.

Cases, beside the tests near line 3091 (`test_blocked_qr_link_waits_for_qr_link` and the three after it), which stay
as they are and green:

- a flow that lists `qr_link` before `qr_url`; `qr_link` ends `not_found`, then `qr_url` is `guard_blocked`: BR-F31
  reaches the admins once.
- the same order, `qr_url` not blocked: no BR-F31.
- the same order, `qr_link` finds the files: no BR-F31 (`qr_url` never runs).

Test: `uv run pytest -q tests/integration/test_pipeline_fetch.py -k "link"`

## Step 10: the documents say what changed `[inline: docs]`

Files: `specs/05-open-questions.md`, `docs/platform-map.md`, `docs/architecture.md`.

- D254's row: say that the link helper runs with no fetch folder and accepts no downloads, and that a link that
  answers with a PDF is not opened as a page. Under its known limits add step 3's: a PDF whose text could not be
  read in time is not asked for again.
- `docs/platform-map.md` and `docs/architecture.md`: change only a sentence one of the steps made untrue; if none,
  leave both files alone and say so in the commit message.

Test: `npx prettier --check specs/05-open-questions.md docs/platform-map.md docs/architecture.md`

## Finish

- Checks: each step's test command, `uv run ruff check src tests scripts migrations`,
  `uv run ruff format --check src tests scripts migrations`, `uv run mypy src`, `uv run lint-imports`. The full
  suite runs in CI only (owner, 2026-12-14).
- Review: full tier (the browser helper's sandbox, untrusted input, outbound requests): `py-code-reviewer` and
  `py-security-auditor`, Opus, high, on the whole diff. Points for the auditor: does a link helper with no fetch
  folder still start under the sandbox wrapper; can a body that is a PDF now skip a check it passed through before;
  can the thread of step 4 leave a file behind; can step 9 send BR-F31 twice in one round.
- Memory: update `qr-link-autolearn-analysis` (the Lows closed).

## After merge (host steps)

1. `git log <live tag>..origin/main`: a deploy must add only this plan's PR. Otherwise tell the owner the list
   first.
2. Deploy, then run the deploy sandbox checks (`tests/deploy/sandbox_checks.py`, as the deploy guide says) and read
   the journal for a clean start.
3. The live proof is the one D254 still waits for: the owner's resend of the Choza Nautica receipt. A `qr_link`
   attempt `ok` there also proves the helper starts with no fetch folder. A `technical` one names this plan first.

## Changed by the finish review

Full tier (`py-code-reviewer` and `py-security-auditor`, Opus, high): no Critical, High or Medium. Its Lows, fixed in
`7887aeb2` and re-reviewed once at medium:

- The token rule holds on the saved template's address: `record_proof`'s docstring, the `LITERALS` comment and D254's
  row now say so. The code already compared the address first.
- A PDF link is not "never" opened: a download that failed or passed the size cap gives no body to judge, so that
  link is still opened. D254's row and `qr_link.py`'s docstrings say so, and it is a known limit.
- New test: `browse` takes a download only when its options accept them (real Chromium,
  `tests/integration/test_browser_helper.py`).
- New deploy check `browser-data-masked-no-out-dir`: with no `HELPER_OUT_DIR` nothing of the data root is readable
  or writable.

Left as it is: BR-F31 can still go twice in a round when SUNAT's answer arrives during it (also on main, a known
limit of D254).
