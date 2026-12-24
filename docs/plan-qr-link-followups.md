# QR link follow-ups (D254)

The finish review of `docs/plan-qr-link-autolearn.md` (PR #730, live since 2026-12-24) left six Lows open. This plan
closes five. None changes a text the sender or an admin reads, and none needs a migration or a config key.

| Low                                                                             | Step |
| ------------------------------------------------------------------------------- | ---- |
| A token link is learned again when a parameter also switches format and literal | 1    |
| No test with two connections for `record_proof` and `reject`                    | 2    |
| A QR link that is itself an unreadable PDF may end `technical`                  | 3    |
| The followed link's XML is parsed on the event loop                             | 4    |
| The link helper's browser accepts downloads                                     | 5    |
| The link helper gets a writable fetch folder                                    | 6, 7 |

**Left open, on purpose:** a flow that lists `qr_link` before `qr_url` can lose BR-F31. Both fixes cost more than the
limit. A config check needs both fetcher names inside `invoicebot.config`, a leaf package, so the names would move
and every importer with them. A fix in `_link_not_followed` needs to know whether `qr_link` still has a retry
coming, which `Attempt` does not say. Both live flows and `config/example.yaml` list `qr_link` after `qr_url`.
Step 8 writes the limit into D254's row.

The worker is off (owner, 2026-12-22): every step runs in the main session, `Route: inline:worker unavailable` for
the `[worker]` ones.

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

Cases, each with the row's template, state, proofs and last receipt checked after the call:

- `worked` row, token `abc`, total as a format; another receipt, token `def`, total kept as read: `Proof.OTHER`, row
  untouched.
- the same on an `approved` row: `Proof.OTHER`, still `approved`, proofs untouched.
- `worked` row; another receipt, the same token, total kept as read: `Proof.LEARNED`, `worked`, 1 proof (as today).
- `approved` row, the same: `Proof.LEARNED`, back to `worked`, 1 proof (as today).
- `worked` row; another receipt with another parameter name and another token: `Proof.LEARNED`, 1 proof (as today).

The first two fail before the change and pass after; the last three pass before and after. Every existing test of
the file stays as it is and stays green.

Test: `uv run pytest -q tests/integration/test_store_learned_links.py`

## Step 2: two connections on one issuer's row `[worker]`

Files: `tests/integration/test_store_learned_links.py`.

Tests only: they pin what `INSERT … ON CONFLICT DO NOTHING` followed by `SELECT … FOR UPDATE` already does. Two
connections from `db_pool`, each in its own transaction. The second call runs as a task; that it waits is asserted
the way `tests/integration/test_expenses_api.py` does near line 338 (`pg_blocking_pids` of the second connection's
backend, polled until it is not empty, 5 s at most), never by a sleep alone. Then the first commits or rolls back
and the task is awaited with a 5 s limit.

Cases, with the row read after both ended:

- no row; A and B each bring a first proof, the same template, receipts R1 and R2. A is `LEARNED`; B waits; A
  commits; B is `APPROVED`. Row: `approved`, 2 proofs.
- the same, and A rolls back: B is `LEARNED`. Row: `worked`, 1 proof, last receipt R2.
- `worked` row from R1; A proves with R2 (`APPROVED`, not committed); B proves with R3 and waits; A commits; B is
  `NONE`. Row: `approved`, 3 proofs.
- `worked` row; A rejects (True, not committed); B proves with R2 and waits; A commits; B is `NONE`. Row:
  `rejected`.
- `worked` row from R1; A proves with R2 (`APPROVED`, not committed); B rejects and waits; A commits; B is True. Row:
  `rejected`.
- no row; A rejects (not committed); B brings a first proof and waits; A commits; B is `NONE`. Row: `rejected`, no
  template.

These pass on today's code. To see that the third can fail, remove `FOR UPDATE` from `LOCK_SQL` in the working tree
only, run it (it must fail: B no longer waits), and put the line back before the commit.

Test: `uv run pytest -q tests/integration/test_store_learned_links.py`

## Step 3: a link that answers with a file is not opened as a page `[worker]`

Files: `src/invoicebot/fetchers/qr_link.py`, `tests/unit/test_fetchers_qr_link.py`.

Today a link whose body is a PDF the reader gets no matching text from is then opened in the link helper. Chromium
starts a download, the helper reports `technical`, and two such tries end the fetch `TECHNICAL`, with a retry, when
nothing is wrong on our side.

`_take` returns whether the body it got is a PDF or an XML by `classify`, kept or not (False for a failed download
and for a status that is not 200). `_keep` returns nothing new; `_take` classifies once and passes the kind on, or
`_keep` returns the kind: whichever keeps `classify` called once per body. In `_try`, when the link itself answered
with a file and none was kept, return `None` without an open: the next way of writing the link is tried.
`_take_links` ignores the new return value.

Cases:

- every way of writing the link answers with a PDF whose text does not name the receipt: `NOT_FOUND`, the opener was
  never called, no file left in the folder.
- the link answers with the XML of another invoice: the opener is not called for that link.
- the first way answers with such a PDF, the second with a page whose links give both files: `OK`, the opener was
  called once, for the second.
- the link answers with HTML: the opener is called (the existing tests already hold this; add none).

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
  and `run.xml` is still `None`, it writes `xml.xml` and sets `run.xml`, with no `await` between the check and the
  write. `_matching_xml` goes; the XML is written by the same helper as the PDF, which takes the kind (`_written`
  today hard-codes `"pdf"`).

Cases:

- the check runs in another thread than the loop's (replace `qr_link.xml_data_reason` with a function that records
  `threading.get_ident()` and then calls the real one).
- a check still running when the fetch's time is up: `TIMEOUT`; once the check is let go and its thread has ended,
  the folder holds no file. The stand-in waits on a `threading.Event` with its own 5 s limit, so a failing test
  cannot hang the run.
- an XML of another invoice beside a good PDF, and both files of the right invoice: the existing tests, unchanged
  and green.

Test: `uv run pytest -q tests/unit/test_fetchers_qr_link.py tests/integration/test_fetchers_portal.py`

## Step 5: the link helper's browser accepts no downloads `[worker]`

Files: `src/invoicebot/fetchers/browser/session.py`, `src/invoicebot/fetchers/browser/link.py`,
`src/invoicebot/fetchers/browser/probe.py`, `tests/unit/test_browser_session.py`.

`browse` creates every context with `accept_downloads=True`. The link helper only reads a page's links.

- `BrowseOptions` gets `accept_downloads: bool`, no default. `portal_options` sets True (the portal helper saves
  downloads). `probe.py`'s `_OPTIONS` sets True, so the probe behaves as today; `link.py`'s sets False.
- `session.py` gets `context_options(options: BrowseOptions) -> dict[str, Any]`, beside `launch_options`, returning
  `accept_downloads` from the options and `service_workers="block"`; `browse` creates its context from it.

Cases, in `tests/unit/test_browser_session.py`:

- `portal_options(...)` accepts downloads.
- `context_options` passes `accept_downloads` through, True and False (parametrized), and always blocks service
  workers.
- the link helper's options refuse downloads and the probe's accept them (`link._OPTIONS`, `probe._OPTIONS`).

Then run the real-browser link tests: a page read must end as before.

Test: `uv run pytest -q tests/unit/test_browser_session.py tests/unit/test_browser_link.py tests/integration/test_browser_link_page.py`

## Step 6: a browser job may have no fetch folder `[worker]`

Files: `src/invoicebot/fetchers/portal.py`, `tests/integration/test_fetchers_portal.py`.

`BrowserJob.out_dir` becomes `Path | None`. In `run_browser_job`, `None` means no `check_no_parent_dir` call and no
`HELPER_OUT_DIR` in the helper's environment; a folder behaves as today. The sandbox wrapper already handles an
empty `HELPER_OUT_DIR`: it masks the whole data root read-only and binds nothing back (`BROWSER_SCRIPT` in
`sandbox.py`, not touched). Update the docstrings of both.

Cases, beside the test near line 660 that reads the helper's environment, with the same kind of stand-in helper:

- a job with no folder: the helper's environment has no `HELPER_OUT_DIR`.
- a job with a folder: `HELPER_OUT_DIR` is that folder (the existing test, unchanged).

Test: `uv run pytest -q tests/integration/test_fetchers_portal.py`

## Step 7: the link opener passes no folder `[worker]`

Files: `src/invoicebot/fetchers/link_opener.py`, `src/invoicebot/fetchers/qr_link.py`,
`tests/unit/test_fetchers_qr_link.py`, `tests/integration/test_fetchers_link_opener.py`.

`LinkOpener.open` takes the link only: `async def open(self, url: str) -> LinkReport`. `BrowserLinkOpener.open`
builds its `BrowserJob` with `out_dir=None`; `QrLinkFetcher._try` calls `open(candidate.url)`. The port's docstring
loses its sentence about the folder. `FakeOpener.open` and the integration test's calls take the one argument: a
signature change, no assertion is dropped.

Cases:

- `BrowserLinkOpener.open` starts the helper with no `HELPER_OUT_DIR` in its environment (a stand-in helper command
  that reports it, as the file's other tests stand in for the helper).
- the six existing tests of `tests/integration/test_fetchers_link_opener.py`, green with the new call.

Test: `uv run pytest -q tests/unit/test_fetchers_qr_link.py tests/integration/test_fetchers_link_opener.py tests/integration/test_pipeline_link_learning.py`

## Step 8: the documents say what changed `[inline: docs]`

Files: `specs/05-open-questions.md`, `docs/platform-map.md`, `docs/architecture.md`.

- D254's row: under its known limits add "a flow must list `qr_link` after `qr_url`, or BR-F31 can be lost". Say
  that the link helper runs with no fetch folder and accepts no downloads, and that a link that answers with a file
  is not opened as a page.
- `docs/platform-map.md` and `docs/architecture.md`: change only a sentence one of the steps made untrue; if none,
  leave both files alone and say so in the commit message.

Test: `npx prettier --check specs/05-open-questions.md docs/platform-map.md docs/architecture.md`

## Finish

- Checks: each step's test command, `uv run ruff check src tests scripts migrations`,
  `uv run ruff format --check src tests scripts migrations`, `uv run mypy src`, `uv run lint-imports`. The full
  suite runs in CI only (owner, 2026-12-14).
- Review: full tier (the browser helper's sandbox, untrusted input, outbound requests): `py-code-reviewer` and
  `py-security-auditor`, Opus, high, on the whole diff. Points for the auditor: does a link helper with no fetch
  folder still start under the sandbox wrapper; can a body that is a file now skip a check it passed through before;
  can the thread of step 4 leave a file behind.
- Memory: update `qr-link-autolearn-analysis` (the Lows closed, the one left).

## After merge (host steps)

1. `git log <live tag>..origin/main`: a deploy must add only this plan's PR. Otherwise tell the owner the list
   first.
2. Deploy, then run the deploy sandbox checks (`tests/deploy/sandbox_checks.py`, as the deploy guide says) and read
   the journal for a clean start.
3. The live proof is the one D254 still waits for: the owner's resend of the Choza Nautica receipt. A `qr_link`
   attempt `ok` there also proves the helper starts with no fetch folder. A `technical` one names this plan first.
