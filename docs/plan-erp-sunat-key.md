# Plan: ERP phase E2b · erp-sunat-key

Roadmap: `docs/plan-erp.md` (row E2b). Spec: `specs/erp/mvp1/spec.md` (R-S8–R-S15, texts BR-K01–BR-K05 and
BR-F24–BR-F27, decisions E-D015, E-D019, E-D020, E-D055). Finished E2a plans this builds on:
`docs/plan-erp-sunat-port.md`, `docs/plan-erp-sunat-adapter.md`, `docs/plan-erp-sunat-adapter-fixes.md` and
`docs/plan-erp-sunat-adapter-fixes-2.md` (the port, `RecordingPort`, `build_port`, the `perunio` fetcher and its kept
paid files). Contract: `mk-sunat-api` `docs/contract-erp.md` §2–§5.

MVP 1, part 2: the owner sends an invoice's key as a text, the bot fetches its PDF through the port and the invoice
then runs through capture exactly like a PDF the owner sent. Plus the `fetch_key` retry schedule, its texts, the admin
notices about Perunio (low credits, quota, rejected key, changed response) and the runbook.

Lane setup:

- The `sunat` lane: worktree `~/WorkspaceMaku/Development/invoice-bot-wt/sunat`, branch `erp/sunat-key` (made from
  `origin/main` at `492896a` in the `mvp0` worktree, which holds only this plan; switch that worktree off the branch
  before checking it out in `sunat`). Run it with the path: `/next docs/plan-erp-sunat-key.md`.
- In that shell: `export TEST_DATABASE_URL=postgresql://invoicebot:invoicebot@localhost:5432/erp_sunat_test`.
- Do every `[worker]` step inline (the owner does not use the DeepSeek worker).
- Never touch the live bot, its database, its secrets or a deploy script. No test reaches the network: the port is
  `FakeSunat` (or a stub inner port) in every test.
- Synthetic RUCs only, from `tests/synthetic_rucs.txt`: `20000000001` valid, `20000000002` wrong check digit.
- The lane stops before Step 19 and tells the coordinator; the coordinator runs Step 19 on this branch (core files),
  then the lane runs the finish.

Rules from E2a that every step keeps (the merged lessons):

- A paid download is never retried (R-S5): only a `SunatUnavailable` with `may_have_billed` False is retried. Every
  paid file is kept in `<data_dir>/tmp/<invoice_id>/perunio-paid/<key>/` the moment the port returns or fails, before
  any database work, and a later run reads the kept kinds before it asks the port. When an error is final, paid files
  that arrived with it are kept and delivered.
- Every library error is already mapped by the adapter to an R-S1 error; code here catches `SunatPortError` and maps
  each subclass explicitly, never a bare `Exception` around a paid call.
- Credit records (and, from Step 5, block records) run in `RecordingPort`'s background tasks, after the caller got the
  result and kept its files; nothing on the fetch path waits for a pool connection after the port returned.
- Lookups never hold the padrón lock long: `lookup_ruc` keeps passing straight through; nothing here wraps it.

Shared capture files this plan edits (the spec's E2b row names the first three; each other one is named with why):

- `pipeline/intake.py`: the key text after the other text handlers (R-S8), the key invoice's buttons, the Perunio
  admin buttons, a PDF sent for a waiting key invoice.
- `rules/messages_es.py`: BR-K and BR-F24–F28 texts, `FETCHER_DESC["perunio"]` (promised by the E2a port plan).
- `pipeline/steps.py`: the `fetch_key` step name (spec §3).
- `rules/catalog.py` and `specs/06-business-rules.md`: the new rule rows, which `tests/unit/test_rules_parity.py`
  requires for every catalog text.
- `extract/fields.py`: the reading source `clave` (R-S10).
- `store/kv.py`: an insert-if-absent, so a block notice goes out once per event (R-S13).
- `fetchers/perunio.py` (E2a's): its paid-file helpers become public, so `fetch_key` keeps files in the same folder.
- New capture modules owned by this phase: `pipeline/fetch_key.py` (the `fetch_key` step and the key invoice) and
  `pipeline/perunio_admin.py` (the admin notices and their buttons). No other lane edits them.
- `pipeline/fetch.py` is not edited: the Perunio skip lives in the port (Step 5), so the fetcher and `fetch_key` get
  it alike.

Core files only the coordinator edits, all in Step 19: `app.py`, `config/models.py`, `config/example.yaml`, and the
capture hooks in `pipeline/handlers.py`, `pipeline/resume.py`, `pipeline/edits.py`, `pipeline/route.py`,
`pipeline/summary.py`, `pipeline/summary_post.py` and `pipeline/manual_message.py`. Until Step 19 the lane's code takes
its settings as parameters with the spec's defaults, and nothing registers the `fetch_key` handler.

Deferred items closed here: the stored credit count going stale under concurrent downloads (Step 6, the first reader);
`RecordingPort.settle()` at shutdown (Step 19, `app.py`); the low-credit notice (Step 6).

Before this plan runs (open items for the coordinator, owner if needed; Step 1 writes the answers into the spec):

1. Two texts the spec lacks, proposed: BR-K06 `✏️ Envíame la clave corregida de #{id}: RUC, serie y número.` (the
   answer to BR-K03's "✏️ Corregir") and BR-F28 `🔄 Vuelvo a usar Perunio. Lo pruebo con #{id}.` with
   BR-F28_none `🔄 Vuelvo a usar Perunio; la próxima búsqueda lo prueba.` (the answer to "Probar" and "Ya recargué").
   The BR-K05 `{tried}` bullets (Step 3) are outside spec 06, like the BR-F07 bullets, copy pending review.
2. R-S13 skips Perunio after `quota` or `auth` only, but E-D020 and BR-F27's text ("Paré esas consultas") stop it for
   `changed` too. Proposed: all three skip; BR-F27 gets the "🔁 Probar" button, since nothing else would end it.
3. "Probar" and "Ya recargué" run "one test call". A Perunio call costs a credit, so the proposed test call is the
   newest key invoice a block stopped (re-queued, it is useful work); with none waiting, the skip is cleared and the
   next real call is the test.

Not in this plan: SOL by key (E-D015); Perunio in the Trabajo flow (E-D018); the `mk-sunat-api` change that keeps
`paid_files` on any exception after a download (S1's repo); `exchange_rate` and `list_register`; a Menú command for
the key (E-D019).

Finish: the usual finish after the coordinator's Step 19 (review with `py-code-reviewer` and `py-security-auditor`,
the full suite, `Plan-Done` commit, push, pull request "ERP E2b: fetch by key", merge on `pr-ready` 0). Then mark E2b
done in the roadmap row of `docs/plan-erp.md` (one commit, `Route: unplanned`). Stop after the merge.

## Step 1: The MVP 1 spec records E2b's decisions `[inline: contract wording]`

Files: `specs/erp/mvp1/spec.md`.

1. R-S12: a key invoice waits in `MANUAL_REQUIRED` (rule BR-K03 or BR-K05) and waits for a retry in `RECEIVED`;
   "✏️ Corregir" answers BR-K06 and the person's next key text replaces the key; "📎 Te envío el PDF" makes the next
   PDF the invoice's file; a PDF sent while a key invoice waits is taken the same way.
2. R-S13 as settled in "Before this plan runs" item 2 (which kinds skip, BR-F27's button) and item 3 (the test call).
   The low-credit notice is decided on the fresh reading of the download that returned it, never on the stored count,
   and it is sent again only after a reading above the threshold that is higher than the one that sent it (a
   recharge), so an out-of-order reading cannot repeat it. A stored reading never replaces a newer one (by the
   library's `fetched_at`).
3. §5 gets BR-K06, BR-F28 and BR-F28_none; a new decision E-D061 records items 1–3 above with today's date.

Test: `uv run pytest -q tests/unit/test_docs.py`

## Step 2: The key text parser `[worker]`

R-S8, R-S9, spec §4. A pure function; the RUC check digit uses the existing `invoicebot.extract.validate.is_valid_ruc`.

Files: `src/invoicebot/sunat/key_text.py`, `tests/unit/test_sunat_key_text.py`.

1. `KeyText(ruc: str, tipo: str, serie: str, numero: str)` (frozen; `numero` without leading zeros, `serie`
   upper-cased) with `doc_key() -> DocKey` (`modo="recibido"`), and `BadRuc(digits: int, check_digit: bool)`.
2. `parse_key_text(text: str) -> KeyText | BadRuc | None`: the whole stripped text must match: a run of 8 to 12 digits,
   an optional tipo (`01`, `03`, `07`, `08`), a series (4 characters, first a letter), a number (1 to 8 digits, not all
   zeros), an optional suffix `NC` or `ND` (any case), parts separated by spaces or dashes. Anything else is `None`.
   A matching text whose digits are not 11 is `BadRuc(n, False)`; 11 digits failing the check digit is
   `BadRuc(11, True)`.
3. Tipo (R-S9): explicit tipo wins; else `NC` → `07`, `ND` → `08`; else a series starting with `B` → `03`; else `01`.
4. Cases: every row of spec §4 with its result (`20000000001 E001-40`, `20000000001-01-E001-00000040` and
   `20000000001 e001 40` give the same `KeyText`; `B001-7` → `03`; `E001-12 NC` → `07`; `07 F001-3` → `07`;
   `2000000002 E001-40` → `BadRuc(10, False)`; `20000000002 E001-40` → `BadRuc(11, True)`; `E001-40` → `None`;
   `20000000001 E001-40 gracias` → `None`); plus `20000000001 07 F001-3 ND` → `07` (explicit wins);
   `20000000001 E001-0` → `None`; `20000000001 1001-4` → `None` (series must start with a letter); a 9-digit number
   → `None`; the `KeyText` of the first case builds a `DocKey` with `numero=40`.

Test: `uv run pytest -q tests/unit/test_sunat_key_text.py`

## Step 3: Texts and rule rows `[worker]`

Spec §5 and the Step 1 additions. The parity test reads spec 06, so the rows go there in the same step.

Files: `src/invoicebot/rules/messages_es.py`, `src/invoicebot/rules/catalog.py`, `specs/06-business-rules.md`,
`tests/unit/test_rules_parity.py`.

1. `MESSAGES`: BR-K01–BR-K06, BR-F24–BR-F28 and BR-F28_none, word for word from the spec. Catalog rows: BR-K03 and
   BR-K05 → `MANUAL_REQUIRED`, BR-K01 → `RECEIVED`, the others `None`. Spec 06 rows with the same texts, states and
   button labels (BR-K03: [✏️ Corregir] [📎 Te envío el PDF] [✖️ Anular]; BR-K05: [🔄 Reintentar] [📎 Te envío el
   PDF] [✖️ Anular]; BR-F25: [✅ Ya recargué]; BR-F26 and BR-F27: [🔁 Probar]).
2. Outside `MESSAGES` (like the BR-F07 bullets, copy pending review): `TIPO_NAME` (`01` "la factura", `03` "la
   boleta", `07` "la nota de crédito", `08` "la nota de débito"); `KEY_RUC_LENGTH` "tiene {n} dígitos; debe tener 11"
   and `KEY_RUC_CHECK` "el dígito verificador no cuadra"; `UNTIL_TODAY` "hoy a las {hhmm}" and `UNTIL_TOMORROW`
   "mañana a las {hhmm}"; the BR-K05 bullets `KEY_NOT_DOWNLOADABLE_LINE` "• Perunio: SUNAT no deja descargar este
   comprobante", `KEY_GAVE_UP_LINE` "• Perunio: no respondió hasta {until}", `KEY_MAY_HAVE_BILLED_LINE` "• Perunio:
   falló a medio camino; no lo reintento solo para no pagar dos veces", `KEY_BLOCKED_LINE` "• Perunio: parado; ya avisé
   al administrador", `KEY_BAD_PDF_LINE` "• Perunio: el PDF que devolvió no sirve"; `FETCH_BLOCKED_LINE` "•
   {fetcher}: parado; ya avisé al administrador" (for Step 19's BR-F07 bullet); `BUTTON_RECHARGED` "✅ Ya recargué",
   `BUTTON_PROBE` "🔁 Probar"; `FETCHER_DESC["perunio"] = "Perunio"`; `SOURCE_DESC["clave"] = "la clave"`;
   `OFFICIAL_PDF_DESC = "PDF oficial (Perunio)"` (R-S14, used in Step 19).
3. Cases: the parity tests pass with the new rows; a new test checks every `TIPO_NAME` key is a tipo the parser
   gives and that `SOURCE_DESC` has an entry for every value of `extract.fields.Source` (Step 9 adds `clave` there).

Test: `uv run pytest -q tests/unit/test_rules_parity.py`

## Step 4: Perunio state in `kv` `[worker]`

R-S13: the skip flag and the low-credit marker, each set once per event.

Files: `src/invoicebot/store/kv.py`, `src/invoicebot/sunat/perunio_state.py`, `tests/integration/test_store_kv.py`,
`tests/integration/test_sunat_perunio_state.py`.

1. `kv.put_new(conn, key, value, ttl) -> bool`: insert only when the key is absent (or expired), in one statement;
   True when it inserted.
2. `sunat/perunio_state.py` (imports `store.kv` and `sunat.port` only): `SKIP_KEY = "perunio.skipped"`,
   `LOW_KEY = "perunio.low_notice"`; `skipped(conn) -> BlockKind | None`; `skip(conn, kind) -> bool` (`put_new` of
   `{"kind", "at"}` by the database clock: True only for the call that set it); `unskip(conn) -> bool`;
   `low_notice(conn) -> int | None` and `set_low_notice(conn, credits)`, `clear_low_notice(conn)`.
   `PerunioEvent(kind: Literal["low_credits", "quota", "auth", "changed"], credits: int | None = None,
threshold: int | None = None)`, `type Notify = Callable[[AsyncConnection[Any], PerunioEvent], Awaitable[None]]` and
   `PerunioNotices(notify: Notify, low_credits: int = 20)`, all frozen.
3. Cases: `put_new` twice → True then False and the first value stays; `put_new` over an expired row → True;
   `skip("quota")` then `skip("auth")` → True, False, and `skipped` is `quota`; `unskip` → True, then `skipped` is
   None and `unskip` is False; a malformed stored value → `skipped` raises `ValueError` (the caller maps it, Step 5).

Test: `uv run pytest -q tests/integration/test_store_kv.py tests/integration/test_sunat_perunio_state.py`

## Step 5: The port skips Perunio after a block and records the block `[worker]`

R-S13, E-D020. One place for both callers: the `perunio` fetcher and `fetch_key` both call `RecordingPort`.

Files: `src/invoicebot/sunat/credits.py`, `tests/unit/test_sunat_recording_port.py`,
`tests/integration/test_sunat_credits.py`.

1. `RecordingPort(inner, pool, notices: PerunioNotices | None = None)`.
2. `fetch_document`, before the inner call: read `skipped` on a pool connection (`RECORD_TIMEOUT_SECONDS`). A set
   flag raises `SunatBlocked(kind)` with no inner call and no notice. A failed read (pool timeout, `psycopg.Error`,
   `ValueError`) raises `SunatUnavailable(None)` with `may_have_billed` False: nothing was asked, so a retry is safe.
   Log the error type only.
3. An inner `SunatBlocked` is re-raised at once, the same object with its `paid_files`; a background task (the same
   pending set and write lock as `_record`) runs `skip(kind)` and, only when that set the flag and `notices` is given,
   `notices.notify(conn, PerunioEvent(kind))` in the same transaction. Any failure there is logged by type, never
   raised.
4. After an inner success the background record also runs `unskip` (a later call succeeded), also when
   `credits_left` is None. `lookup_ruc` is unchanged.
5. Cases: skipped `auth` → `SunatBlocked("auth")`, the inner port not called, no notice; inner `quota` twice → two
   raises, one `skip`, one notify; the raised error is the inner object (its `paid_files` intact) and it is raised
   before the background task touched the pool (a pool that blocks does not delay it); a failing notify is logged and
   `settle()` returns; a success after a block clears the flag; the skip read failing → `SunatUnavailable` with
   `may_have_billed` False and the inner port not called.

Test: `uv run pytest -q tests/unit/test_sunat_recording_port.py tests/integration/test_sunat_credits.py`

## Step 6: Credit records never go back in time, and the low-credit notice `[worker]`

Deferred from PR #103 and PR #114: two records can still land out of order across processes or a lost lease, and the
stored count can be stale. The notice decides on the fresh reading instead (R-S7, R-S13, BR-F24).

Files: `src/invoicebot/sunat/credits.py`, `tests/unit/test_sunat_recording_port.py`,
`tests/integration/test_sunat_credits.py`.

1. `record_credits(conn, remaining, fetched_at) -> bool`: under `pg_advisory_xact_lock(hashtext('perunio.credits'))`
   it stores `{"credits", "fetched_at", "at"}` only when the stored `fetched_at` is older or missing (a stored value
   from E2a, without `fetched_at`, counts as older); True when it wrote. `credits_left` keeps its return shape.
2. In `_record`, in the same transaction and only when the reading was written and `notices` is given: at or below
   `notices.low_credits` with no marker → `set_low_notice(credits)` and notify `PerunioEvent("low_credits", credits,
threshold)`; a marker and a reading above the threshold and above the marker's credits → `clear_low_notice`.
3. Cases: readings 30, 21, 20 (threshold 20) → one notice at 20; then 19, 18 → no new notice; then 21 recorded after
   20 out of order (older `fetched_at`) → not stored, marker kept; then 150 (a recharge) → marker cleared; then 20
   → a second notice; a reading with an older `fetched_at` than the stored one leaves the stored count as it was; a
   stored E2a value without `fetched_at` is replaced; without `notices` nothing is sent and the count is still kept.

Test: `uv run pytest -q tests/unit/test_sunat_recording_port.py tests/integration/test_sunat_credits.py`

## Step 7: `build_port` takes the notices `[worker]`

Files: `src/invoicebot/sunat/factory.py`, `tests/unit/test_sunat_factory.py`.

1. `build_port(cfg, store, pool, notices: PerunioNotices | None = None)` passes `notices` to the `RecordingPort` it
   returns for both `fake` and `mk_sunat`, and is annotated to return `RecordingPort` (Step 19 calls `settle()` on
   it). `cli.py` keeps calling it without notices (its ERP tasks only look up RUCs).
2. Cases: with notices, both `fake` and `mk_sunat` return a `RecordingPort` that carries them (Step 5's tests cover
   what it does with them); without notices it carries None and the existing factory tests pass unchanged.

Test: `uv run pytest -q tests/unit/test_sunat_factory.py`

## Step 8: The kept paid files are shared with `fetch_key` `[worker]`

R-S11: `fetch_key` "keeps and reuses paid files as R-S5 does, in the same folder".

Files: `src/invoicebot/fetchers/perunio.py`, `tests/unit/test_fetchers_perunio.py`.

1. Public names, same behaviour: `paid_dir(invoice_dir: Path, key: DocKey) -> Path` (`invoice_dir / "perunio-paid" /
doc_key_text(key)`), `load_paid` and `keep_paid` (today's `_load_paid` and `_keep_paid`; their last argument becomes
   `where: Mapping[str, str]`, the log fields, so a caller without an `out_dir` passes its own). `PerunioFetcher.fetch`
   uses them.
2. Cases: the fetcher's paid folder equals `paid_dir(out_dir.parent, key)`; a pdf kept with `keep_paid` is read back
   by `load_paid` and the fetcher then asks the port only for the xml; the existing fetcher tests pass unchanged.

Test: `uv run pytest -q tests/unit/test_fetchers_perunio.py`

## Step 9: A key creates its invoice `[worker]`

R-S10. The new module `pipeline/fetch_key.py` starts here; the step name joins `pipeline/steps.py`, and the reading
source `clave` joins `extract/fields.py`.

Files: `src/invoicebot/pipeline/steps.py`, `src/invoicebot/pipeline/fetch_key.py`, `src/invoicebot/extract/fields.py`,
`tests/integration/test_pipeline_fetch_key.py`.

1. Add `"clave"` to `extract.fields.Source`. It is not in `pipeline/questions.PRINTED_SOURCES` (the owner typed it;
   nothing was read from print), and every `source ==` check in `route.py` and `extract/` stays as it is (the reading
   is replaced by the extracted one once the PDF arrives). `FETCH_KEY_STEP = "fetch_key"`. In `fetch_key.py`:
   `KEY_DATA = "clave"`, the flow-data entry `{"ruc", "tipo", "serie", "numero", "retry_until": None, "fixing": False,
"blocked": None}`; `key_of(conn, invoice_id) -> KeyText | None` (the entry of an invoice that has no file yet, else
   None).
2. `start_key_fetch(conn, msg, key, max_queued) -> KeyStart` (`status`: `queued`, `duplicate` or `back_pressure`,
   and the invoice id), in the caller's transaction: BR-S01 when the sender has `max_queued` active jobs (as
   `_queue_or_back_pressure`); else, inside a savepoint, `create_invoice` and `claim_natural_key` with the key built by
   `route.natural_key` from the reading. A live holder rolls the savepoint back (nothing created) and answers BR-E04
   with the holder's date, id, issuer and total, as `route._cancel_duplicate` formats it. Otherwise: save the reading
   (`ruc_emisor`, `tipo`, `serie`, `numero`, source `clave`, values canonical as `edits.parse_field` gives them), the
   flow-data entry, link the message, enqueue `fetch_key` and answer BR-K01 (`{tipo_name}` from `TIPO_NAME`).
3. Cases: a new key → one invoice in `RECEIVED`, a reading with four `clave` fields, one `fetch_key` job, BR-K01
   naming "la factura E001-40 de RUC 20000000001 (#id)"; the same key again from the same profile → BR-E04 naming the
   first invoice, no second invoice, no job; the key held by a `CANCELLED` invoice → a new invoice takes it; a full
   queue → BR-S01, nothing created; the natural key equals the one an extracted reading of the same document gives
   (`numero` `00000040` and `40` match); the saved reading loads back with its `clave` sources (an unknown source is
   still refused by the reading's JSON reader).

Test: `uv run pytest -q tests/integration/test_pipeline_fetch_key.py`

## Step 10: A key text starts a fetch by key `[worker]`

R-S8, R-S9, E-D019: tried after the commands, captcha, pinned field and teach answers, before edits.

Files: `src/invoicebot/pipeline/intake.py`, `tests/integration/test_intake.py`.

1. `_store_with_overrides` gets `max_queued_per_sender`. After the teach answer, for a text with no attachment, no
   edit fields, no edit errors and no overrides: `parse_key_text`; `BadRuc` → BR-K02 with `{reason}`
   (`KEY_RUC_LENGTH` or `KEY_RUC_CHECK`), nothing created, status `stored`; a `KeyText` → `start_key_fetch`, status
   `queued`, `duplicate` (the BR-E04 answer) or `back_pressure`; `None` → today's handling.
2. Cases: `20000000001 E001-40` → `queued` with a `fetch_key` job; `2000000002 E001-40` → BR-K02 "tiene 10 dígitos;
   debe tener 11", no invoice; `20000000001 E001-40 gracias` → stored, no invoice, no BR-K02; a key text while a
   captcha ask is open → the captcha answer takes it; a key text while a field is pinned → the pinned answer takes it;
   `/estado` is still a command; `serie=E001` is still an edit.

Test: `uv run pytest -q tests/integration/test_intake.py`

## Step 11: `fetch_key` gets the PDF without ever paying twice `[worker:high: reasoning: every interleaving of a paid download with the keep, the file write, the commit, a lost lease and a superseded job must end without a second charge; the spec can't list them all]`

R-S11, R-S5, E-D055. The success path; Steps 12 and 13 add the failures.

Files: `src/invoicebot/pipeline/fetch_key.py`, `tests/integration/test_pipeline_fetch_key.py`.

1. `KeyFetchSetup(port, data_dir, max_bytes: MediaMaxBytes, retry: KeyRetry, timezone: str)`, `KeyRetry(minutes: int
= 30, until: time = time(18, 0))`; `make_fetch_key_handler(pool, setup) -> Handler`.
2. The handler, first in a short transaction: does nothing when the job is superseded (`queue.jobs.is_superseded`), the
   invoice is not `RECEIVED` or `key_of` is None (it has a file: a retried job does nothing twice). Then, with no
   connection held: `load_paid(paid_dir(<data_dir>/tmp/<invoice_id>, key), {"pdf"})`; only without a kept pdf it calls
   `port.fetch_document(key.doc_key(), {"pdf"})` and `keep_paid` the files at once.
3. A paid pdf that is not a PDF (`fetchers.base.is_pdf`) or is over `max_bytes.pdf` → BR-K05 with `KEY_BAD_PDF_LINE`
   (Step 12's final path), never a raise. Otherwise write it to `<data_dir>/tmp/<invoice_id>/clave/<key>.pdf` (mode
   `0o600`, the folder `DIRECTORY_MODE`, through a `.part` and a rename), then in one transaction, still guarded by
   `RECEIVED` and no file: `add_file` (kind `pdf`, `remote_ref` `perunio:<key>`, size and SHA-256 computed here) and
   enqueue `extract`.
4. A write or commit failure after the port returned raises only when the pdf was kept (the queue's retry reads it
   back, no second charge); when the keep had failed too, it logs one error naming the invoice and the job and ends
   with BR-K05 (`KEY_BAD_PDF_LINE`), never paying again. A cancelled call is not caught (accepted, R-S5).
5. Cases (fake port): found → one file row, one `extract` job, the pdf kept under `perunio-paid/<key>/pdf`, the port
   called once; the same job run twice → one file, the port called once; a kept pdf from an earlier run → no port
   call; a superseded job → nothing; a cancelled invoice → nothing; the commit fails once after a kept download → the
   rerun stores it with no second port call; a pdf over the cap → BR-K05, no file row, no raise; an error that carries
   a paid pdf (`SunatNotFound` with `paid_files`) → the pdf is used as found and one warning names the error type.

Test: `uv run pytest -q tests/integration/test_pipeline_fetch_key.py`

## Step 12: `fetch_key` outcomes that wait for the person `[worker]`

R-S12: not found, not downloadable, blocked, may have billed.

Files: `src/invoicebot/pipeline/fetch_key.py`, `tests/integration/test_pipeline_fetch_key.py`.

1. `SunatNotFound` and `SunatInvalid` (a key the library refuses) → `MANUAL_REQUIRED` with BR-K03 and its buttons:
   "✏️ Corregir" `k<id>:fix`, "📎 Te envío el PDF" `k<id>:pdf`, "✖️ Anular" `command_button_id("cancelar", id)`.
2. `final_failure(conn, invoice_id, line)`: `MANUAL_REQUIRED` with BR-K05, `{tried}` the one bullet, and buttons
   "🔄 Reintentar" `k<id>:retry`, "📎 Te envío el PDF" `k<id>:pdf`, "✖️ Anular". Used for `SunatNotDownloadable`
   (`KEY_NOT_DOWNLOADABLE_LINE`), `SunatBlocked` (`KEY_BLOCKED_LINE`, and `blocked` set to the kind in the flow data;
   the admin notice comes from the port, Step 5), `SunatUnavailable` with `may_have_billed` True
   (`KEY_MAY_HAVE_BILLED_LINE`) and Step 11's bad pdf. Nothing is queued after any of them.
3. Each transaction is guarded by the `RECEIVED` state (`StateMoved` completes the job, D95). The `k<id>:…` ids use a
   prefix no other button uses (`/`, `t`, `u`, `p` and the ERP's `k_` are taken; check `k<digits>:` cannot be read as
   `k_`).
4. Cases: not found → BR-K03 with its three buttons, state `MANUAL_REQUIRED`; not downloadable → BR-K05 without
   "Corregir"; blocked `quota` → BR-K05 with `KEY_BLOCKED_LINE` and `blocked` `quota`; unavailable that may have billed
   → BR-K05 at once and no new job; a blocked error carrying a paid pdf → the pdf is used (Step 11 rule), no BR-K05.

Test: `uv run pytest -q tests/integration/test_pipeline_fetch_key.py`

## Step 13: `fetch_key` retries while Perunio does not answer `[worker]`

R-S12: BR-K04 the first time, then every `key_retry_minutes` until `key_retry_until` the next day, then BR-K05.

Files: `src/invoicebot/pipeline/fetch_key.py`, `tests/integration/test_pipeline_fetch_key.py`.

1. A `SunatUnavailable` with `may_have_billed` False: the first time (`retry_until` None) store `retry_until` = the
   next day at `retry.until` in `setup.timezone` and answer BR-K04 with `{minutes}` and `{until}` (`UNTIL_TOMORROW`, or
   `UNTIL_TODAY` when the deadline's local date is today). Every time: when the database clock is at or past
   `retry_until` → `final_failure` with `KEY_GAVE_UP_LINE`; else enqueue `fetch_key` at the database clock plus the
   larger of `retry.minutes` and the error's `retry_after`, capped at `retry_until`. The job completes normally (no
   queue retry).
2. Cases: first unavailable → BR-K04 "cada 30 min hasta mañana a las 18:00", one delayed job about 30 min ahead,
   `retry_until` stored; second unavailable → no second BR-K04, one more delayed job; `retry_after` 3600 → the job is
   60 min ahead; unavailable with `retry_until` in the past → BR-K05 with `KEY_GAVE_UP_LINE`, no job; unavailable then
   found → the file is stored and no BR-K05; the delayed job of an invoice cancelled meanwhile → nothing.

Test: `uv run pytest -q tests/integration/test_pipeline_fetch_key.py`

## Step 14: The key invoice's buttons `[worker]`

R-S12: "🔄 Reintentar", "✏️ Corregir", "📎 Te envío el PDF" ("✖️ Anular" is the existing `/cancelar`).

Files: `src/invoicebot/pipeline/fetch_key.py`, `src/invoicebot/pipeline/intake.py`,
`tests/integration/test_pipeline_fetch_key.py`.

1. `retry_key_fetch(conn, invoice_id, state) -> bool`: a key invoice in `MANUAL_REQUIRED` (or `FAILED` with no file)
   goes back to `RECEIVED`, `retry_until` and `blocked` cleared, `fetch_key` enqueued; else False. Step 19's
   `/reprocesar` hook calls it too.
2. `correct_key(conn, msg, invoice_id, key)`: the reading's four fields replaced, the natural key claimed again (a live
   holder → BR-E04 and this invoice `CANCELLED` with rule BR-E04), `fixing` cleared, then as `retry_key_fetch`.
3. `handle_key_press(conn, msg, button_id) -> bool` for `k<id>:<action>` from the invoice's own sender, only in
   `MANUAL_REQUIRED` (else BR-S02 via `queue_stale`): `retry` → `retry_key_fetch` and the existing `REPROCESS_STARTED`
   answer; `fix` → `fixing` True and BR-K06; `pdf` → the `BR-F13_upload` text. In `intake._handle_press` the prefix
   goes to it before `handle_press`. In `_store_with_overrides`, a `KeyText` from a sender with a key invoice whose
   `fixing` is True goes to `correct_key` instead of `start_key_fetch`.
4. Cases: BR-K03 → `fix` → BR-K06 → `20000000001 E001-41` → the same invoice id now holds E001-41, `RECEIVED`, one new
   `fetch_key` job, no new invoice; the corrected key held by another live invoice → BR-E04 and this one `CANCELLED`;
   BR-K05 → `retry` → `RECEIVED` and a job; `retry` pressed on a `RECEIVED` invoice → BR-S02, no job; a press from
   another profile → ignored and logged; `pdf` → the upload text, state unchanged.

Test: `uv run pytest -q tests/integration/test_pipeline_fetch_key.py tests/integration/test_intake.py`

## Step 15: A PDF sent for a waiting key invoice becomes its file `[worker]`

R-S12 "Te envío el PDF": the invoice continues as a PDF the owner sent (download, then extract).

Files: `src/invoicebot/pipeline/fetch_key.py`, `src/invoicebot/pipeline/intake.py`, `tests/integration/test_intake.py`.

1. `take_key_pdf(conn, msg, invoice_id) -> bool`: when `key_of(invoice_id)` is a key and the message carries a pdf:
   link the message, `RECEIVED` (expected `MANUAL_REQUIRED`), `fixing` cleared, enqueue `download_media` instead of
   `attach_upload`, answer BR-S09. In `intake._link_upload`, after the invoice is resolved, it is tried first.
2. Download picks the oldest linked message, which for a key invoice is the key text; Step 19 makes it pick the oldest
   linked message with an attachment. This step's tests stop at the queued job.
3. Cases: BR-K03 then a PDF → linked to the key invoice, `RECEIVED`, one `download_media` job, no `attach_upload`; an
   XML for a waiting key invoice → today's `attach_upload` path (refused there, the flow is unknown) — assert it does
   not start a download; a PDF for an ordinary `MANUAL_REQUIRED` invoice → `attach_upload` as today; two open
   invoices and no quote → BR-D14 as today.

Test: `uv run pytest -q tests/integration/test_intake.py`

## Step 16: Perunio admin notices and their buttons `[worker]`

R-S13, BR-F24–BR-F28: sent once per event to the admins (`queue_admin_alert`), never to the sender.

Files: `src/invoicebot/pipeline/perunio_admin.py`, `src/invoicebot/pipeline/intake.py`,
`tests/integration/test_pipeline_perunio_admin.py`.

1. `queue_perunio_notice(conn, event, *, profiles)`: `low_credits` → BR-F24 (`{credits}`, `{threshold}`); `quota` →
   BR-F25 with "✅ Ya recargué" `s:recharged`; `auth` → BR-F26 with "🔁 Probar" `s:probe`; `changed` → BR-F27
   (`{source}` "Perunio") with "🔁 Probar". Step 19 passes it to `build_port` as `PerunioNotices.notify`.
2. `handle_perunio_press(conn, msg, button_id, admins) -> bool` for `s:<action>`: a non-admin press is ignored and
   logged; an admin press runs `unskip`, then `retry_key_fetch` for the newest `MANUAL_REQUIRED` key invoice whose
   `blocked` is set (the test call) and answers BR-F28 with its id, or BR-F28_none when none waits. `intake._handle_press`
   routes the `s:` prefix to it (with `roles.admins`) before `handle_press`.
3. Cases: each event kind → its text and buttons to every admin with a preferred channel, none to a non-admin; an admin
   `s:probe` with a blocked key invoice waiting → the flag cleared, that invoice `RECEIVED` with a job, BR-F28 naming
   it; with none waiting → flag cleared, BR-F28_none; a non-admin press → flag kept, no answer; end to end with
   `RecordingPort` over a fake raising `SunatBlocked("quota")` twice → one BR-F25.

Test: `uv run pytest -q tests/integration/test_pipeline_perunio_admin.py`

## Step 17: Fetch by key end to end on both channels `[worker]`

R-S15: found, not found, unavailable then found, unavailable past the deadline, duplicate.

Files: `tests/integration/test_flow_key.py`.

1. A Telegram text update and a WhatsApp text webhook (the payload helpers `tests/integration/test_intake_route.py`
   uses) go through intake; the jobs run with `make_fetch_key_handler` over a `RecordingPort(FakeSunat)` from a YAML
   fixture with synthetic RUCs and a minimal PDF with a text layer; the clock moves by setting the job's `run_after`
   and `retry_until`.
2. Cases, each on both channels: found → BR-K01, a stored pdf file, an `extract` job; not found → BR-K01 then BR-K03;
   unavailable then found → BR-K04 once, the file after the retry; unavailable past the deadline → BR-K04 then BR-K05
   with `KEY_GAVE_UP_LINE`; duplicate → BR-E04 and no second invoice. Credits are recorded once per download.

Test: `uv run pytest -q tests/integration/test_flow_key.py`

## Step 18: The runbook `[worker]`

The spec's E2b scope: "the runbook".

Files: `docs/runbook.md`, `tests/unit/test_docs.py`.

1. §20 "Perunio" gains "Fetch by key": what the owner types (the spec §4 forms), what each answer means (BR-K01–K06),
   the retry schedule and its config keys (`sunat.key_retry_minutes`, `sunat.key_retry_until`), the admin notices
   (BR-F24–F28), what "Probar" and "Ya recargué" do (the test call, Step 16), how to read the skip flag and the low
   marker (`perunio.skipped`, `perunio.low_notice` in `kv`), `sunat.perunio_low_credits`, and that SOL by key waits
   for the first month (E-D015). The E2a note that a block shows as "no encontré el comprobante" is replaced.
2. Cases: `test_docs` passes (links and section numbers).

Test: `uv run pytest -q tests/unit/test_docs.py`

## Step 19: Coordinator: config, wiring and the capture hooks `[inline: coordinator only, core files]`

The lane stops before this step. The coordinator runs it on `erp/sunat-key` in the `sunat` worktree, then hands the
branch back for the finish. Every change is small; each names the requirement it serves.

Files: `src/invoicebot/config/models.py`, `config/example.yaml`, `src/invoicebot/app.py`,
`src/invoicebot/pipeline/handlers.py`, `src/invoicebot/pipeline/resume.py`, `src/invoicebot/pipeline/edits.py`,
`src/invoicebot/pipeline/route.py`, `src/invoicebot/pipeline/summary.py`, `src/invoicebot/pipeline/summary_post.py`,
`src/invoicebot/pipeline/manual_message.py`, `tests/unit/test_config_models.py`,
`tests/integration/test_flow_key_hooks.py`.

1. Config (R-S12, R-S13): `Sunat.key_retry_minutes: int = Field(30, gt=0, le=720)`, `key_retry_until: time =
time(18, 0)`, `perunio_low_credits: int = Field(20, ge=0)`; the three keys with their defaults and a comment in
   `config/example.yaml`.
2. `app.py`: `build_port(cfg, store, pool, PerunioNotices(partial(queue_perunio_notice, profiles=cfg.profiles),
cfg.sunat.perunio_low_credits))`; register `FETCH_KEY_STEP` with `make_fetch_key_handler(pool,
KeyFetchSetup(sunat_port, settings.data_dir, cfg.limits.media.max_bytes, KeyRetry(cfg.sunat.key_retry_minutes,
cfg.sunat.key_retry_until), cfg.owner.timezone))`; after the background tasks stop at shutdown,
   `await sunat_port.settle()` (deferred from PR #114).
3. `handlers._load_message` (download): the oldest linked message that has an attachment, so a key invoice downloads
   the PDF sent for it (Step 15). Photos and PDFs that start an invoice are unchanged (their first message has one).
4. `resume.retry_documents` and `resume.retry_reading`: a key invoice without a file goes to `retry_key_fetch`, so a
   typed `/reprocesar` and a dead `fetch_key` job's retry never run the fetch chain or a download without media.
5. `edits.apply_fields`: on a key invoice without a file, the edited `ruc_emisor`, `tipo`, `serie` or `numero` go to
   `correct_key` instead of `ROUTING`; any other field is refused with `EDIT_LATE` (there is nothing to route yet).
6. `route._claim`: a holder that is a key invoice without a file gives the key up (it is `CANCELLED` with rule BR-E04,
   no message), so a PDF the owner sent while Perunio was down is not answered as a duplicate of its own key.
7. R-S14: the summary's source line names `OFFICIAL_PDF_DESC` in place of `SOURCE_DESC["pdf"]` for an invoice whose
   file's `remote_ref` starts with `perunio:` (`summary_text` gets the flag from `route.py` and `summary_post.py`).
   Field sources stay `pdf`, so review and the buyer inference are unchanged.
8. `manual_message._fetcher_line`: `PROVIDER_BLOCKED` → `FETCH_BLOCKED_LINE` (BR-F07 no longer says "no encontré"
   for a Perunio block).
9. Cases: the config defaults and a bad `key_retry_until` refused; the app builds with `port: fake` and registers
   `fetch_key`; shutdown awaits `settle()` with a record in flight; BR-K03 then a PDF → downloaded, extracted, summary
   says "PDF oficial" only for a key invoice; `/reprocesar <id>` on a BR-K05 invoice → `fetch_key` queued, no `fetch`
   job; `serie=E002` on a BR-K03 invoice → its key replaced and `fetch_key` queued; a PDF of the same document while
   the key invoice waits in `RECEIVED` → the key invoice cancelled, the PDF invoice goes on; a Perunio block in the
   chain → BR-F07 bullet "• Perunio: parado; ya avisé al administrador".

Test: `uv run pytest -q tests/unit/test_config_models.py tests/integration/test_flow_key_hooks.py tests/integration/test_flow_key.py tests/integration/test_pipeline_handlers.py`
