# Plan: ERP phase E4a · erp-expenses (part 2 of 3): screens and file seams

Roadmap: `docs/plan-erp.md` (row E4a). Spec: `specs/erp/mvp4a/spec.md` (requirements R-G3–R-G14, R-G22, R-G23, R-G26,
R-G28; texts K-008, K-009, GA-001–GA-017, GA-021, GA-022, GA-024, GA-025; decisions E-D027–E-D050). Kernel spec:
`specs/erp/mvp0/spec.md` (R-K6, R-K8, R-K10, R-K14, R-K16, R-K20, R-K21). Part 1: `docs/plan-erp-expenses.md`
(merged, PR #116; its header lines 8-26 define this part, its section "Part 2 follow-ups" lists the review findings
Steps 8–10 close). Mock-ups: operations page, section 8 "Expenses and the bank sheet"; platform chat page, sections 4b
"Categories" and 6 "A photo arrives in the middle of a quotation". Format examples: `docs/plan-erp-catalog-4.md`,
`docs/plan-erp-sunat-adapter-fixes-2.md`.

What this part adds: the kernel's list-row description (R-G3), the file seams (`kernel/files.py`, `ModuleDeps`'
`folders`, `sheets`, `reader`, `media`, `data_dir`), work after a message commits, file steps and the file question
(R-G26) with "Es una factura", file sending in the chat harness, part 1's review follow-ups, the `GA-` texts, the module
with its Menú command `gastos`, every screen of R-G3–R-G14 and R-G22 with the rights of R-G23, channel parity (R-G28),
and, right after a person's own message commits, the file sync, the book append and the rewrite with GA-021 and GA-022.
Part 3 (`docs/plan-erp-expenses-3.md`, written when this part merges) keeps what part 1 gave it, plus the real
`FileReader` (D14).

## Seams the bank plan uses

`docs/plan-erp-bank-statements.md` (branch `erp/bank-statements`, part 1 merged as PR #120) waits at its Step 12 for
these, and its Steps 13–16 use them under exactly these names:

- File steps (R-G26): `Module.files: FileSteps | None` in `kernel/registry.py`, with `FileSteps(steps: frozenset[str],
record: Callable[[Focus], str | None], attach_step: str)` (Steps 4 and 5). The bank declares
  `FileSteps(frozenset({"esperando_estados"}), lambda focus: None, "esperando_estados")`; a file at that step reaches
  `BankHandler` as an ordinary message with `msg.attachments`. A module without `files` keeps E1a's rule (a file ends
  the focus and goes to capture), so admin and catalog are unchanged.
- The kernel's "Es una factura" button: `ModuleContext.capture_button(msg) -> Button | None` (Step 6). The bank adds it
  to BA-006; a press hands the file to capture as an unclaimed message (R-G26, R-G33, D13 of the bank plan).
- `ModuleDeps.folders: Folders | None` (Step 2), with `sheets`, `reader`, `media` and `data_dir`, all defaulting to
  None so `app.py` and `cli.py` build `ModuleDeps(sunat, company_ruc)` unchanged.
- The media seam: `ModuleDeps.media: Media | None`, `await media.read(channel, attachment) -> MediaFile(data: bytes,
mime: str, name: str)`, raising `MediaUnavailable` (a retry may fix it) or `MediaRefused` (never usable). The bytes
  are in memory; the seam leaves no file behind, on success or failure (Step 2). The live slot is filled by the
  coordinator's Step 20.
- `ModuleContext.after_commit(job)` and `FrontDoor.settle()` (Step 3), for work that must not hold the person's lock.
- File sending in the chat harness: `CatalogChat.send_file(name, mime, data, *, caption="") -> Replies` on both
  channels' real payloads, `CatalogChat.erp_modules` for the `modules:` section of the test `erp.yaml`, `FakeMedia` and
  `FakeReader` in `tests/integration/expenses_fakes.py`; the harness awaits the front door's `settle()` before it reads
  the outbox (Step 7).

## Decided while planning

Spec gaps and readings; the lane does not re-ask them, the coordinator may amend them. Step 6 and Step 11 write them
into the spec as E-D051–E-D056 (check the next free id with `grep -rn "E-D05" specs docs` first).

- D1, text ids: the spec's K-008 and K-009 are already MVP 0's (the welcome with no commands and the no-commands answer,
  R-K21, in `kernel/texts_es.py`). The file question uses K-010 (the spec's K-008 text) and K-011 (its K-009 text).
  Step 6 renames them in `specs/erp/mvp4a/spec.md`.
- D2, a database person at a step with no record (GA-001, search, a new expense before it exists) gets K-010 with only
  "Descartar": there is nothing to attach to and capture is not theirs (R-K21).
- D3, "Descartar", and a press of the file question when nothing is pending (focus ended, file already handled), send
  nothing: the spec gives no text and the module's last question is still on screen.
- D4, "Es una factura": the front door already stored the original message (dedup, R-K7), so capture gets a copy whose
  `external_id` is the original's plus `#k`; a second press is then a duplicate and does nothing. Capture runs with
  `intake_settings(cfg)` built in `erp_wiring` (no `/reiniciar` resetter: a file is never that command).
- D5, after the commit: every person-facing confirmation (GA-008, GA-014, GA-015, GA-024, GA-025) is queued in the
  message's transaction, from the values the database holds. Drive folders and files, the book append, the owner-row
  read and the rewrite run after the commit, in the background; a Google failure there is logged and left for part 3's
  sync job (R-G9). GA-021 (to the owner) and GA-022 (to the person) come from that background work.
- D6, "Nuevo gasto" order: proof, then each unread field (GA-004), then the payee (search or GA-006), then the account
  only when R-G7 cannot pick it (GA-005), then the category (GA-003 with a payment, GA-007 without). The category press
  is the confirmation and creates the expense: the spec has no separate confirm text.
- D7, a currency the proof does not show: GA-005 lists every active account (rows `Banco A · PEN`), and the payment
  takes the chosen account's currency; GA-004 has no currency value.
- D8, "Registrar pago" asks for the proof with GA-011; a registered payment always has its proof (R-G14 lists it).
- D9, payment state (R-G14) in the card: `{payments}` of GA-009 ends with ` ({state})` when there is a payment, for
  example `S/ 1,200.00 · 14/11/2026 (pagado S/ 1,200.00)`.
- D10, "Otro documento": its label is the sent file's name without extension, cleaned and cut to 20 characters (Step
  9). Marking a guía or a named document as expected before it arrives (R-G11) has no screen or text in the spec: not
  in this part; the coordinator decides.
- D11, an invoice XML sent at the invoice step is read by `FileReader.read` (document, total, currency) and kept in the
  focus; the step asks GA-011 again for the PDF, and the invoice is filed only with its PDF (R-G11).
- D12, GA-022 lists the candidate rows as buttons titled `Fila {n}` (the sheet row), ids `gas_row_<book row id>_<sheet
row>`; the press runs `book.rewrite_at`, which re-checks the row; a row gone by then gets GA-021.
- D13, WhatsApp sends a message whose buttons carry a description as a list, even with 3 or fewer buttons (reply
  buttons have no description).
- D14, the real `FileReader` (a text-only mode of capture's extract helper, under the sandbox prefixes `app.py`
  builds) moves to part 3 with the Google adapters and the app wiring. Part 2 runs on `FakeReader`; without a reader
  every field is asked (E-D045). `expenses` stays out of `enabled` until part 3: its `build` refuses missing
  `folders`, `sheets`, `media` or `data_dir`, and a refused module turns every module off (R-K17).

Rules from part 1's review that every screen test below keeps:

- A holder of only `gastos` never sees a supplier's bank account, e-mails, quote e-mail, terms, address or tax id (E-D048):
  no reply text, button title or audit row carries them.
- A cover grants only the areas it names (R-K20, R-G23): a cover for `compras` shows none of the covered person's
  expenses; a cover for `gastos` shows them and allows "Registrar pago" and "Adjuntar", never "Anular" or "Cambiar
  categoría".
- The book never gets a duplicate row: a redelivered message, a second press of an old button and a second run of the
  after-commit work each leave exactly one book row and one sheet write per payment.

Lane setup:

- Worktree `~/WorkspaceMaku/Development/invoice-bot-wt/expenses`, branch `erp/expenses-2` (from `origin/main` at
  `82ef169`). Before Step 1, `git merge origin/main`: it brings bank part 1 (PR #120), whose `TaskContext.notify(...,
buttons=...)` and `open_focus` Step 4 uses. Run it with `/next docs/plan-erp-expenses-2.md`. Do every `[worker]` step
  inline (the owner does not use the DeepSeek worker).
- In that shell: `export TEST_DATABASE_URL=postgresql://invoicebot:invoicebot@localhost:5432/erp_expenses_test`. Under
  pytest-xdist (`-n`) `tests/integration/conftest.py` gives each worker its own database; the targeted test commands
  below run without `-n`.
- Never touch the live bot, its database, its secrets, a deploy script, the owner's Drive or the owner's sheets. No
  test reaches the network: Drive and Sheets are `FakeFolders` and `FakeSheet`, media is `FakeMedia`, reading is
  `FakeReader`, RUC lookups run on `catalog_fake_sunat()`.
- Synthetic data only: RUCs from `tests/synthetic_rucs.txt`, the spec's placeholder names ("Grifo Sur", "Banco A"),
  invented amounts and folder ids.
- Core files (`app.py`, `api/intake_route.py`, `config/models.py`, `pipeline/`, `rules/messages_es.py`) are not edited;
  Step 20 is the coordinator's. The capture session may be changing `pipeline/*`, `rules/*` and `queue/outbox.py`: read
  them, never edit. Step 1 edits capture's shared channel code (`channels/`), so it keeps every existing payload as
  it is.
- Every expense screen's choice button carries its question's token, as catalog's R-C22 (`modules/catalog/choices.py`):
  a press of an older one shows the current question again. Expenses writes its own small helper (it may import only
  `catalog.api`). Button ids stay within Telegram's 64 bytes.

Finish: the usual finish (review with `py-code-reviewer` and `py-security-auditor`: file bytes and supplier data in
logs and audit, button ids from a channel, the capture hand-off; `uv run bandit -r src -q`; the full suite; the
`Plan-Done` commit), push, pull request "ERP E4a part 2: screens and file seams", merge when `pr-ready` exits 0, without
`--delete-branch` (the worktree has the branch checked out). Then mark part 2 done in the roadmap row E4a (the plan
name, the PR number, the date), and tell the coordinator the merge sha and that the bank lane can leave its Step 12.

## Step 1: List rows carry a description `[inline: shared channel code capture also sends through]`

Files: `src/invoicebot/channels/base.py`, `src/invoicebot/channels/whatsapp/payloads.py`,
`src/invoicebot/channels/whatsapp/transport.py`, `src/invoicebot/channels/telegram/transport.py`,
`tests/unit/test_channels_base.py`, `tests/unit/test_whatsapp_payloads.py`, `tests/unit/test_telegram_transport.py`.

R-G3, R-K16: a list row may have an optional description.

1. `Button` gains `description: str | None = None`, at most 72 characters (a longer one is a validation error). It is
   serialized only when set (a wrap `model_serializer` drops a `None` description), so every existing outbox payload
   and golden file stays byte-identical; a stored payload without the key still validates.
2. WhatsApp: `list_payload` adds `"description"` to a row that has one. `_free_form_payload` sends the list form when
   any button has a description, whatever the count (D13).
3. Telegram: `_payload` (and the document caption path, if it carries buttons) appends one line `{title} · {description}`
   per described button to the text, after a blank line, in button order; buttons without a description add nothing.
4. Cases:
   - `Button(id="x", title="G-2026-11-14", description="Grifo Sur").model_dump(mode="json")` holds the description; a
     `Button` without one dumps exactly `{"id", "title"}`; 73 characters → `ValidationError`;
   - WhatsApp: 2 described buttons → a list payload whose rows hold `description`; 2 plain buttons → reply buttons as
     today; 11 rows still refused;
   - Telegram: 2 described rows → the text ends `\n\nG-2026-11-14 · Grifo Sur\nG-2026-11-15 · Peaje`; plain buttons →
     the text unchanged;
   - the existing tests of the three test files pass unchanged.

Test: `uv run pytest -q tests/unit/test_channels_base.py tests/unit/test_whatsapp_payloads.py
tests/unit/test_telegram_transport.py tests/integration/test_whatsapp_transport.py tests/integration/test_outbox.py
tests/unit/test_golden_set.py`

## Step 2: The file seams `[worker]`

Files: `src/invoicebot/kernel/files.py` (new), `src/invoicebot/kernel/wiring.py`,
`tests/integration/expenses_fakes.py`, `tests/unit/test_kernel_files.py` (new).

R-G2, R-G4: a module reads a person's file and its text through protocols; it never imports a channel or the helper.

1. `kernel/files.py`:
   - `MediaFile(data: bytes, mime: str, name: str)` (frozen; `name` is the sent file name, or `foto.jpg` for a photo
     with none); `FileText(text: str, doc: str | None = None, total: Decimal | None = None, currency: str | None =
None)` (the last three only from an invoice XML, D11);
   - `MediaUnavailable(Exception)` (a retry may fix it) and `MediaRefused(Exception)` (too big, wrong type: never);
   - protocol `Media`: `async read(channel: ChannelName, attachment: Attachment) -> MediaFile`;
   - protocol `FileReader`: `async read(file: MediaFile) -> FileText` (a photo's OCR text, a PDF's text layer, an
     XML's invoice fields);
   - `MediaSlot`, a `Media` filled once after the channels exist (the composition root builds `ModuleDeps` before
     them): `fill(media: Media)`; `read` before `fill` raises `MediaUnavailable`; a second `fill` raises
     `RuntimeError`;
   - `ChannelMedia(sources: Mapping[str, MediaSource], work_dir: Path, limits: MediaLimits)`, the real `Media`: downloads
     with the channel's `MediaSource.download` into a fresh `0o700` temporary directory under `work_dir`, reads the
     bytes with `asyncio.to_thread`, and removes the file and the directory in a `finally`; `MediaTransient` →
     `MediaUnavailable`; `MediaUnusable` and `MediaRejected` → `MediaRefused`; an unknown channel → `MediaRefused`.
     Logs name the error type only, never the file name or bytes.
2. `ModuleDeps` gains, after `company_ruc` and all defaulting to `None`: `folders: Folders | None`, `sheets:
SheetValues | None`, `reader: FileReader | None`, `media: Media | None`, `data_dir: Path | None`.
3. `expenses_fakes.py`: `FakeMedia` (`put(media_ref, data, mime, name) `, `read` returns it, `fail(times=1,
refused=False)`, `reads: list[str]`); `FakeReader(texts: dict[bytes, FileText])` (`read` returns the entry for the
   file's bytes, else `FileText("")`; `calls` counts).
4. Cases (no database; `ChannelMedia` over a stub `MediaSource` that writes a file):
   - `ChannelMedia.read` → the bytes, the mime, the name; afterwards `work_dir` holds nothing; the stub raising
     `MediaTransient` → `MediaUnavailable` and `work_dir` empty; `MediaUnusable` → `MediaRefused`; channel `console`
     with no source → `MediaRefused`;
   - `MediaSlot` unfilled → `MediaUnavailable`; filled → delegates; filled twice → `RuntimeError`;
   - `ModuleDeps(sunat, "20000000001")` still builds; `FakeMedia.fail()` then `read` → `MediaUnavailable`, the next read
     succeeds; `FakeReader` returns the mapped text.

Test: `uv run pytest -q tests/unit/test_kernel_files.py tests/integration/test_expenses_fakes.py
tests/integration/test_kernel_wiring.py && uv run lint-imports`

## Step 3: Work after the message commits `[inline: kernel transaction boundary, one concern over five small edits]`

Files: `src/invoicebot/kernel/after.py` (new), `src/invoicebot/kernel/context.py`, `src/invoicebot/kernel/registry.py`,
`src/invoicebot/kernel/front_door.py`, `src/invoicebot/kernel/wiring.py`,
`tests/integration/test_kernel_front_door_run.py`.

D5: a module asks for work that runs after its message commits (Drive and Sheets never hold the person's lock or roll
back the message).

1. `ModuleContext.after_commit(job: Callable[[TaskContext], Awaitable[None]]) -> None`; `KernelContext` keeps the jobs
   in a list (dropped with the other after-commit work when the handler fails, `_undo_after_commit_work`).
2. `kernel/after.py`, `AfterCommit(pool, services, texts, settings: DailySettings)`: `start(module, jobs)` runs the
   jobs one after the other in one `asyncio` task (kept in a set until done), each with a `KernelTaskContext` for
   `module` (the same context daily tasks get: own transactions, `notify` with buttons); a job that raises is logged
   with the module and the error type only and does not stop the next; `async settle()` waits for every running task.
3. `FrontDoor` gains `after: AfterCommit | None = None` and `async settle()`; after the commit (next to
   `_refresh_menus`) it starts the context's jobs; with `after` None and jobs queued it logs an error and drops them.
   `erp_wiring` builds the `AfterCommit` from the pool and the same `DailySettings` as the daily tasks.
4. Cases (a toy module whose handler queues jobs):
   - a job that writes a row and notifies → after `settle()` the row exists and the outbox holds the text with its
     heading and buttons;
   - two jobs, the first raising → the second still runs; one error log naming the module and the error type;
   - a handler that queues a job and then raises → K-001, the job never runs;
   - a redelivered message (dedup) → its jobs do not run again;
   - the job sees the message's committed rows (it opens its own connection after the commit).

Test: `uv run pytest -q tests/integration/test_kernel_front_door_run.py tests/integration/test_kernel_daily.py
tests/integration/test_kernel_wiring.py`

## Step 4: A file at a file step reaches its module `[worker]`

Files: `src/invoicebot/kernel/registry.py`, `src/invoicebot/kernel/front_door.py`,
`tests/unit/test_kernel_front_door.py`, `tests/unit/test_kernel_registry.py`.

R-G26, replacing R-K8's E1a rule for modules that declare file steps.

1. `registry.py`: `FileSteps(steps: frozenset[str], record: Callable[[Focus], str | None], attach_step: str)` (frozen;
   `record` names the record a file at another step would join, as "el gasto G-2026-11-14", or None when the step has
   none); `Module.files: FileSteps | None = None`. `Registry.build` refuses `attach_step` outside `steps`. Focus state
   keys starting with `k_` are the kernel's.
2. `decide` with a file, a live focus on module `m`:
   - `m.files` is None → `PassAndCloseFocus` (as today);
   - the focus step is in `m.files.steps` → `Claim(m, "focus")`;
   - else → `Claim(m, "file_question")` (Step 5 answers it).
     A file with no focus, or an expired one, stays `Pass`; a module command in a file caption is still capture's.
3. `_run`: a `"focus"` claim with a file calls the handler as usual (the module reads `msg.attachments`).
4. Cases (`decide`, pure): no focus → `Pass`; a fresh focus on a module without files → `PassAndCloseFocus`; at a file
   step → `Claim(.., "focus")`; at another step → `Claim(.., "file_question")`; an expired focus → `Pass`; a caption
   `/gastos` with a file and no focus → `Pass`; `Registry.build` with `attach_step` not in `steps` → `ValueError`.

Test: `uv run pytest -q tests/unit/test_kernel_front_door.py tests/unit/test_kernel_registry.py`

## Step 5: The file question `[worker]`

Files: `src/invoicebot/kernel/front_door.py`, `src/invoicebot/kernel/texts_es.py`, `src/invoicebot/kernel/context.py`,
`tests/integration/test_kernel_front_door_run.py`.

R-G26, D1–D3.

1. `texts_es.py`: K-010 `Estás en {area}. ¿Qué hago con {file}?`, K-011 `¿Adjunto {file} a {record}?`; pieces
   `la foto`, `el archivo`, and the titles "Adjuntar aquí", "Es una factura", "Adjuntar", "Descartar".
2. A `"file_question"` claim (under the lock, dedup, area check as any claim): the kernel stores the pending file in the
   focus state as `k_file = {"channel", "external_id"}` and replies under the module's heading:
   - with a record: a capture person gets K-010 with "Adjuntar aquí" (`k_fq_att`) and "Es una factura" (`k_fq_cap`); a
     database person K-011 with "Adjuntar" (`k_fq_att`) and "Descartar" (`k_fq_drop`);
   - with no record: a capture person gets K-010 with "Es una factura" and "Descartar"; a database person K-010 with
     "Descartar" only (D2);
   - `{file}` is "la foto" for a photo, else "el archivo"; `{record}` is `files.record(focus)`.
3. `KernelContext.set_focus` keeps the current `k_file` in the state it writes, so a module cannot drop it by accident;
   the kernel removes it when the question is answered.
4. Presses (`decide`: a `k_fq_` press with a live focus → `Claim(focus module, "file_press")`; with no focus it is
   stored and answered with nothing, D3):
   - `k_fq_att`: the kernel removes `k_file`, moves the focus to `files.attach_step` (state kept) and calls the handler
     with the original message read back from `messages.payload_json`; the module takes it as a file at a file step;
   - `k_fq_drop`: removes `k_file`, sends nothing (D3);
   - nothing pending → sends nothing.
5. Cases (a toy module with `FileSteps({"archivo"}, record, "archivo")`, its record "el gasto G-2026-11-14" at step
   `ficha` and None at `inicio`):
   - capture person at `ficha` sends a PDF → K-010 `Estás en Gastos. ¿Qué hago con el archivo?` with "Adjuntar aquí"
     and "Es una factura"; the focus stays at `ficha` with `k_file`; a photo → "la foto";
   - `k_fq_att` → the handler gets the PDF message at step `archivo`; `k_file` gone;
   - database person at `ficha` → K-011 `¿Adjunto el archivo a el gasto G-2026-11-14?` with "Adjuntar" and
     "Descartar"; at `inicio` → K-010 with "Descartar" only; "Descartar" → nothing queued, `k_file` gone;
   - a `k_fq_att` press after the focus timed out → nothing queued, the handler not called;
   - the handler at `ficha` calling `set_focus("ficha", {})` keeps `k_file`.

Test: `uv run pytest -q tests/integration/test_kernel_front_door_run.py tests/unit/test_kernel_texts.py`

## Step 6: "Es una factura" hands the file to capture `[worker:high: reasoning: a file the front door already stored must reach capture exactly once, under the same per-person lock and transaction, without changing capture's behaviour for any message the kernel does not hand over; the regression surface is capture's whole intake]`

Files: `src/invoicebot/kernel/front_door.py`, `src/invoicebot/kernel/wiring.py`, `src/invoicebot/kernel/context.py`,
`tests/integration/test_erp_front_door_webhook.py`.

R-G26, D4. Also the spec rename of D1.

1. `KernelServices` gains `capture: Callable[[AsyncConnection, InboundMessage], Awaitable[object]] | None = None`;
   `erp_wiring` sets it to `handle_inbound` with `intake_settings(cfg)`'s arguments (D4).
2. `k_fq_cap` with `k_file` pending: the kernel removes `k_file`, reads the original message from `messages`, and in the
   press's transaction calls `services.capture(conn, copy)` where `copy` is the original with `external_id + "#k"`;
   the focus stays open (R-G26). A database person's `k_fq_cap` (never offered) does nothing.
3. `ModuleContext.capture_button(msg) -> Button | None`: for a capture person and a message with a file, stores
   `k_file` for `msg` in the focus (Step 5's key) and returns `Button(id="k_fq_cap", title="Es una factura")`; a
   database person, or no file → None. The bank's BA-006 uses it.
4. `specs/erp/mvp4a/spec.md`: K-008 → K-010 and K-009 → K-011 in R-G26 and §4, and one decision row for D1–D4.
5. Cases (`test_erp_front_door_webhook.py`, the real `persist`, a toy module with a file step):
   - capture person at a non-file step sends a photo, presses "Es una factura" → capture's `invoices` holds one new
     invoice for that person with a `download_media` job, `messages` holds `<id>#k`; the focus is still open at the
     same step;
   - the same press again → nothing new (duplicate);
   - a module reply with `capture_button(msg)` at the file step, then the press → the same capture result;
   - a database person → `capture_button` is None;
   - a photo with no focus → capture as today (the existing cases pass unchanged); a photo while a module without
     `files` has the focus → the focus closes and capture takes it (E1a).

Test: `uv run pytest -q tests/integration/test_erp_front_door_webhook.py tests/integration/test_erp_db_people_capture.py
tests/integration/test_kernel_front_door_run.py && uv run lint-imports`

## Step 7: The chat harness sends files `[worker]`

Files: `tests/integration/catalog_chat.py`, `tests/integration/test_erp_file_question_channels.py` (new).

R-K16, R-G28: the bank plan (Steps 13–16) and Steps 14–19 here drive files through real channel payloads.

1. `CatalogChat`:
   - `send_file(name, mime, data, *, caption="") -> Replies`: a Telegram `document` (or `photo` for `image/jpeg` and
     `image/png`) update and a WhatsApp `document` (or `image`) message, with a fresh media id that it `put`s into the
     `FakeMedia` of `deps.media` (the call fails the test when `deps.media` is not a `FakeMedia`);
   - `erp_modules: dict[str, Any]`, merged into the test `erp.yaml`'s `modules:` (catalog's `company_anexos` stay as
     they are);
   - after `persist`, `await front_door.settle()` (Step 3) before reading the outbox.
2. `test_erp_file_question_channels.py`, on both channels, with Step 5's toy module: a file at the file step reaches the
   handler with the bytes from `FakeMedia`; the K-010 and K-011 cases of Step 5 through real payloads; "Es una factura"
   reaches capture (one invoice for the sender); every title at most 20 characters.

Test: `uv run pytest -q tests/integration/test_erp_file_question_channels.py tests/integration/test_catalog_home_channels.py`

## Step 8: Staged files are written safely `[worker]`

Files: `src/invoicebot/modules/expenses/drive.py`, `src/invoicebot/modules/expenses/api.py`,
`tests/integration/test_expenses_drive.py`, `tests/integration/test_expenses_api.py`.

Part 1 follow-ups: blocking file I/O, staging permissions and symlinks, files of rolled-back transactions.

1. `drive.stage` and the staged read in `sync_files` run in `asyncio.to_thread`.
2. `expenses/staging` is created with mode `0o700`; a staged file is opened with `O_WRONLY | O_CREAT | O_EXCL |
O_NOFOLLOW` and mode `0o600`, read with `O_NOFOLLOW`; a symlink in its place → `OSError`, nothing written.
3. Staging happens after the commit: `create_expense` and `add_payment` return the bytes to stage, and the caller's
   after-commit job (Step 13) stages them before `sync_files`; `sync_files` also removes a staged file whose document
   row does not exist (a rolled-back transaction).
4. Cases: a staged file has mode `0o600` in a `0o700` directory; a symlink planted at the staged path → `OSError` and
   the target untouched; `create_expense` rolled back → no staged file left after the next `sync_files`; the existing
   staging and sync cases pass.

Test: `uv run pytest -q tests/integration/test_expenses_drive.py tests/integration/test_expenses_api.py`

## Step 9: Names, numbers and extensions `[worker]`

Files: `src/invoicebot/modules/expenses/names.py`, `src/invoicebot/modules/expenses/drive.py`,
`tests/unit/test_expenses_names.py`, `tests/integration/test_expenses_drive.py`.

Part 1 follow-ups: name lengths, the `999_x` folder, extension allow-list.

1. `names.clean_short_name(text) -> str | None`: control characters removed, spaces collapsed, at most 40 characters,
   None when empty or when it holds `(` or `)` (so `parse_concept` round-trips); `names.clean_label(text) -> str`: the
   same without the parentheses rule, at most 20 characters (D10).
2. `drive.month_nns` ignores `NN_` prefixes above 999, with one warning naming the month only.
3. `EXTENSIONS = {"pdf": "application/pdf", "jpg": "image/jpeg", "png": "image/png", "xml": "application/xml"}`;
   `mime_of(ext)` derives the mime; `stage_path` and `save_file` refuse any other extension (`ValueError`).
4. Cases: `clean_short_name("Grifo\x00 Sur ")` → `Grifo Sur`; 50 characters → 40; `"(x)"` → None; `""` → None;
   `clean_label("guía de remisión larga 2026")` → 20 characters; folders `01_A`, `1000_B` → `{1}`; `exe` → `ValueError`;
   `mime_of("jpg")` → `image/jpeg`.

Test: `uv run pytest -q tests/unit/test_expenses_names.py tests/integration/test_expenses_drive.py`

## Step 10: Ids, covers and the reduced supplier view leak nothing `[inline: three small review follow-ups across catalog and expenses]`

Files: `src/invoicebot/modules/catalog/api.py`, `src/invoicebot/modules/expenses/api.py`,
`src/invoicebot/modules/expenses/queries.py`, `tests/integration/test_catalog_api.py`,
`tests/integration/test_expenses_api.py`, `tests/integration/test_expenses_queries.py`.

Part 1 follow-ups; E-D048; R-G23, R-K20.

1. `catalog.api.get_supplier`'s reduced view is built from an allow-list (`id`, `kind`, `short_name`, `legal_name`,
   `ruc`, the status fields): a field added to `Party` later is hidden by default.
2. `api._require_change` raises `ExpensesDenied("change")` for a missing expense, as for one not visible.
3. `queries.scope` judges covers by `now()` of the database, not the caller's `now`.
4. Cases: a gastos-only reader's `get_supplier` of a supplier with a bank account, e-mails, terms and address → none of
   them, and a field that is not on the allow-list is `None`/empty; `add_payment` on id 999999 → `ExpensesDenied`;
   a cover ending yesterday in the database clock but "today" in the caller's → not in scope; a cover for `compras` →
   no expenses of the covered person; a cover for `gastos` → hers.

Test: `uv run pytest -q tests/integration/test_catalog_api.py tests/integration/test_expenses_api.py
tests/integration/test_expenses_queries.py`

## Step 11: The GA texts `[inline: user-facing copy]`

Files: `src/invoicebot/modules/expenses/texts_es.py` (new), `src/invoicebot/modules/expenses/format.py` (new),
`specs/erp/mvp4a/spec.md`, `tests/unit/test_expenses_texts.py` (new).

R-K5, spec §4, D9.

1. `texts_es.py`: `EXPENSES = Catalog("GA-", ...)` with GA-001–GA-017, GA-021, GA-022, GA-024, GA-025 exactly as the
   spec (`spec_rows`); `PIECES` with every title of spec §4 this part uses ("Nuevo gasto", "Pendientes ({n})", "Buscar
   gasto", "Salir", "Otra categoría", "Sin RUC", "Registrar pago", "Adjuntar", "Cambiar categoría", "Marcar sin
   factura", "Anular", "Volver", "Factura", "Guía", "Cotización", "Constancia de pago", "Otro documento", "Más"), the
   field values ("el monto", "la fecha", "a quién se pagó"), `Fila {n}` (D12), the Menú description "Gastos y libro de
   bancos", and the heading pieces.
2. `format.py`: `payments_text(payments, state)` (`S/ 1,200.00 · 14/11/2026` joined by `, `, then ` ({state})`, or
   `ninguno`, D9); `invoice_text(expense)` (`F001-123 · S/ 1,200.00`, `falta`, `sin factura`); `missing_text(missing)`
   (`\nFalta: guía, …` without the invoice, or empty); `account_title(account)` (name cut to 14, `·`, code of
   currency, at most 20); `cut(text, 20)`; `record_name(number)` → `el gasto G-2026-11-14`.
3. `spec.md`: D9 in §4's GA-009 values, and one decision row for D5–D12 (next free E-D id).
4. Cases: each GA text equals its spec row; each title at most 20 characters; `merge` of kernel, admin, catalog, bank
   and expenses catalogs raises nothing; `payments_text` with none → `ninguno`, with two → joined plus the state;
   `invoice_text` for the three states; `missing_text(("factura", "guía"))` → `\nFalta: guía`; `account_title` of
   "Banco de Ejemplo Largo" in USD → `Banco de Ejemp · USD` (the name cut to 14, 20 in all).

Test: `uv run pytest -q tests/unit/test_expenses_texts.py tests/unit/test_kernel_texts.py`

## Step 12: The module, its Menú command and GA-001 `[worker]`

Files: `src/invoicebot/modules/expenses/api.py`, `src/invoicebot/modules/expenses/handler.py` (new),
`src/invoicebot/modules/__init__.py`, `tests/integration/test_expenses_home_channels.py` (new).

R-G1, R-G3 (the home list), R-K10.

1. `api.py`: `NAME = "expenses"`; `build(erp, roles, deps) -> Module`: area `gastos`, title "Gastos", command
   `gastos` ("Gastos y libro de bancos"), prefix `gas_`, catalog `EXPENSES`, handler `ExpensesHandler(env, deps)`;
   `deps` None or without `folders`, `sheets`, `media` or `data_dir` → `ValueError("expenses needs Drive folders, the
book sheet, the media seam and a data folder")` (D14); `ExpensesEnv` from `ExpenseSettings.from_erp(erp)` and the
   owner's time zone. `files` is added in Step 18.
2. `handler.py`: `ExpensesHandler` dispatches `/gastos`, `gas_` presses and focus steps to screen functions (one
   `@screen`/`@step` table, as catalog's handler); the token helper for choice buttons (Lane setup); `gas_home` and
   `/gastos` → GA-001 with "Nuevo gasto", "Pendientes ({n})" (`queries.count_pending` in the person's scope), "Buscar
   gasto", "Salir"; "Salir" → K-004 and the focus closed.
3. `modules/__init__.py`: `AVAILABLE` gains `expenses.NAME: expenses.build`.
4. Cases, on both channels, with `FakeFolders`, `FakeSheet`, `FakeMedia`, `FakeReader`: the owner's `/gastos` → heading
   `Gastos`, GA-001 with the four rows and `Pendientes (0)`; with two pending expenses of the owner → `Pendientes (2)`;
   `daniel` with only `compras` → K-002; `daniel` with a `gastos` grant → GA-001 counting only his own; "Salir" → K-004;
   `build` with `deps=None` or `folders=None` → `ValueError`; with `enabled: [admin, catalog, expenses]` the Menú of a
   `gastos` holder lists `/gastos`; every title at most 20 characters.

Test: `uv run pytest -q tests/integration/test_expenses_home_channels.py tests/integration/test_kernel_menu.py && uv run
lint-imports`

## Step 13: After a person's message: files, book and rewrite `[worker]`

Files: `src/invoicebot/modules/expenses/after.py` (new), `src/invoicebot/modules/expenses/handler.py`,
`tests/integration/test_expenses_after.py` (new).

R-G9, R-G15–R-G17 (the part right after a person's write), D5, D12.

1. `after.py`, `after_message(env, expense_id, staged: Sequence[Staged], *, rewrite: bool) -> job` for
   `ctx.after_commit`: stages the files (Step 8), `drive.sync_files`, `book.append_pending`, `book_owner.sync_owner_rows`,
   and when `rewrite` `book.rewrite_expense`; each over `task.transaction` as the `Tx`; `StorageUnavailable` ends the job
   with a warning (part 3 retries). For each row the results report `gone`: GA-021 to `task.owner` once (the row's
   date, concept, amount); for each ambiguous row: GA-022 to the person, with up to 9 buttons `Fila {n}` (D12).
2. `handler.py`: `gas_row_<book row id>_<sheet row>` (no focus needed, R-G20's rule) → `book.rewrite_at`; rewritten →
   GA-014 when the row's expense has its invoice, GA-024 when it is `not_applicable`; gone → GA-021. Only the person the GA-022 was sent to, or the admin, may press it (else
   K-002).
3. Cases (`FakeFolders`, `FakeSheet`, the job run through `settle()`):
   - an expense with a payment → its folder and `Comprobantes/Pago_01.jpg` exist, one sheet row with the bot's values,
     the book row `present`;
   - the job run twice → still one sheet write (the idempotency key);
   - `FakeSheet.fail("write")` → no sheet row, the book row `pending`, a warning, no message;
   - a rewrite whose row the owner deleted → GA-021 to the owner, once, the row `gone`;
   - two identical rows → GA-022 to the person with `Fila 12`, `Fila 13`; pressing `Fila 13` → row 13's concept
     rewritten, GA-014; pressing it again → nothing written twice;
   - a `gas_row_` press by another `gastos` person → K-002.

Test: `uv run pytest -q tests/integration/test_expenses_after.py tests/integration/test_expenses_book_append.py
tests/integration/test_expenses_book_clear.py`

## Step 14: "Nuevo gasto": the proof and its fields `[worker]`

Files: `src/invoicebot/modules/expenses/screens_new.py` (new), `src/invoicebot/modules/expenses/handler.py`,
`tests/integration/test_expenses_new_channels.py` (new).

R-G4, E-D045, D6.

1. "Nuevo gasto" → GA-002, focus `nuevo_comprobante` (a file step, Step 18 declares it); the draft lives in the focus
   state with its token.
2. A photo or PDF there: `deps.media.read` → `deps.reader.read` (skipped when `reader` is None) → `read_proof(text,
today)`; the proof's bytes are not kept in the focus: the message's `channel` and `external_id` are, and the bytes
   are read again when the expense is created. `MediaRefused` → GA-002 again; `MediaUnavailable` → raises (K-001).
3. For each field not read, in order amount, date, payee: GA-004 with "el monto", "la fecha", "a quién se pagó"; a typed
   amount (`1200`, `1,200.50`, `S/ 1200`) and date (`14/11/2026`, `14/11`) are parsed with part 1's helpers; an
   unparseable answer asks again.
4. Text typed at `nuevo_comprobante` → no payment: the text is the payee (Step 15).
5. Cases, both channels (`FakeReader` maps the proof's bytes to a text with `S/ 1,200.00`, `14/11/2026`, `GRIFO SUR`):
   - all fields read → the payee step with "Grifo Sur" (Step 15), nothing saved yet (no `expenses_` row);
   - a text with no date → GA-004 `No pude leer la fecha en la constancia. Escríbelo.`; `14/11/2026` → next step;
   - `reader` None → GA-004 for the amount, the date, then the payee;
   - a typed name at GA-002 → the payee step with no payment;
   - `FakeMedia.fail(refused=True)` → GA-002 again; `FakeMedia.fail()` → K-001;
   - a database person with `gastos` → the same flow;
   - a photo at the GA-004 step (not a file step) → the file question (Step 5) with no record.

Test: `uv run pytest -q tests/integration/test_expenses_new_channels.py`

## Step 15: "Nuevo gasto": payee, account, category and the number `[worker]`

Files: `src/invoicebot/modules/expenses/screens_new.py`, `src/invoicebot/modules/expenses/settings.py`,
`tests/integration/test_expenses_new_channels.py`, `tests/unit/test_expenses_settings.py`.

R-G5–R-G9, D5–D7.

1. Payee (R-G5): `catalog.api.search` over suppliers and vendors; one exact hit → taken; several → a list (short names cut
   to 20, 9 rows plus "Más"); none → GA-006 with "Sin RUC": a RUC → `catalog.api.create_vendor` (checked and looked up,
   R-C5, R-C6), "Sin RUC" → asks the short name (GA-006's flow), cleaned by `clean_short_name`.
2. Account (R-G7): `settings.account_for(accounts, currency) -> Account | None` (exactly one active account in that
   currency, else None); None → GA-005 with `account_title` rows; currency unread → GA-005 with every active account,
   the payment takes its currency (D7); no payment → no account question.
3. Category (R-G6): GA-003 (`Transferencia de {amount} a {payee}. ¿Qué es?`) with a payment, GA-007 without; first row
   the payee's last category (`queries.last_category`), then "Otra categoría" → the groups and categories of purposes
   `catalog` and `expenses` (`catalog.api.categories`), 9 rows plus "Más", names cut to 20.
4. The category press creates (D6): `api.create_expense` with `opened_at = ctx.now`, the payment and the proof bytes
   (read again through `deps.media`), then `ctx.after_commit(after_message(...))`, then GA-008 (`path`
   `Facturas/2026/11/Compras - Pagos/03_Grifo Sur`, the concept) or GA-025; the focus closes. `ExpensesDenied` → K-002.
5. Cases, both channels:
   - `account_for` (unit): one active PEN account → it; two → None; one inactive → None; none in USD → None;
   - Grifo Sur known with last category "Combustible" → GA-003 with "Combustible" first; pressing it → `G-2026-11-01`,
     GA-008 with the path and `(01_Grifo Sur) -- FACTURA PENDIENTE`; after `settle()` the folder, `Pago_01.jpg` and one
     sheet row exist;
   - an unknown payee → GA-006; a synthetic RUC → the vendor created through `create_vendor`, the flow goes on;
     "Sin RUC" then `Taxi Lima` → a vendor without RUC;
   - two PEN accounts → GA-005 lists `Banco A · PEN` and `Banco B · PEN`; one → no question;
   - no payment (typed name) → GA-007, GA-025, no payment, no book row, no `Pago_` file;
   - a folder `03_Otro` made by hand in the month → the new number is `04` (R-G8);
   - the category button pressed twice → one expense, one book row, one sheet write;
   - a `gastos`-only person searching a payee that is a supplier with a bank account → no reply or audit row holds
     the account number, its e-mails or its address.

Test: `uv run pytest -q tests/integration/test_expenses_new_channels.py tests/unit/test_expenses_settings.py`

## Step 16: Pendientes, search and the expense card `[worker]`

Files: `src/invoicebot/modules/expenses/screens_card.py` (new), `src/invoicebot/modules/expenses/handler.py`,
`tests/integration/test_expenses_card_channels.py` (new).

R-G3, R-G12 (the card), R-G22, R-G23.

1. "Pendientes ({n})" → the person's pending expenses, oldest first, 9 rows plus "Más": title the number, description
   the vendor's short name (Step 1).
2. "Buscar gasto" → asks for the text (focus `buscar`); a number form of R-G22 (`names.number_query`) opens that
   expense; other text → expenses of matching vendors (`queries.of_parties` over `catalog.api.search`), 9 rows plus
   "Más"; none → GA-017; an expense the person may not see is "not found" (no leak).
3. The card (heading `Gastos · G-2026-11-14`): GA-009 with "Registrar pago", "Adjuntar", "Cambiar categoría" and "Anular"
   only for the creator and the admin, "Marcar sin factura" only while the invoice is missing, "Anular" only while the
   expense has no payment, and "Volver". Focus `ficha` with the expense id.
4. Cases, both channels:
   - three pending expenses → three rows with descriptions (WhatsApp list rows with `description`; Telegram lines
     `G-2026-11-14 · Grifo Sur`); eleven → 9 rows plus "Más", "Más" shows the rest;
   - `G-2026-11-14`, `2026-11-14`, `11-14` and `14` (with the message dated in November 2026) open it; `grifo` lists it;
     `xyz` → `No encontré gastos con "xyz".`;
   - the card of an expense with one payment and no invoice →
     `Grifo Sur · Combustible\nPagos: S/ 1,200.00 · 14/11/2026 (pagado S/ 1,200.00)\nFactura: falta`;
   - `luis` (`gastos`) does not see `ana`'s expense in Pendientes or search, and `gas_` card ids of hers → not found;
     a cover of `ana` for `compras` → still not; a cover for `gastos` → he sees it, the card has "Registrar pago" and
     "Adjuntar" but not "Anular" or "Cambiar categoría"; the owner sees every expense;
   - every title at most 20 characters, every list at most 10 rows.

Test: `uv run pytest -q tests/integration/test_expenses_card_channels.py`

## Step 17: Registrar pago, Cambiar categoría, Anular `[worker]`

Files: `src/invoicebot/modules/expenses/screens_actions.py` (new), `src/invoicebot/modules/expenses/handler.py`,
`tests/integration/test_expenses_actions_channels.py` (new).

R-G12, R-G14, D8.

1. "Registrar pago" → GA-011, focus `pago_comprobante` (a file step); the proof is read as in Step 14 (fields asked with
   GA-004), the account as in Step 15; then `api.add_payment`, `ctx.after_commit(after_message(...))` and GA-015
   (`Pago de S/ 300.00 registrado (Banco A · PEN, 20/11/2026). Fila agregada al libro de bancos.`); back to the card.
2. "Cambiar categoría" (creator, admin) → the category list of Step 15 → `changes.change_category`, the card again.
3. "Anular" (creator, admin; no payment) → GA-016 with "Anular" and "Volver"; confirmed → `changes.cancel`, the card shows
   it cancelled, it leaves Pendientes and the daily reminder (R-G12).
4. Cases, both channels:
   - a second payment of S/ 300.00 → `Pago_02.jpg`, a second book row and sheet row; the card shows both and
     `pagado S/ 1,500.00`; with the invoice total S/ 1,200.00 → `pagado de más`;
   - typed text at `pago_comprobante` → GA-011 again;
   - "Cambiar categoría" to "Peajes y estacionamiento" → the card shows it; an audit row with old and new;
   - "Anular" with no payment → GA-016, then "Anular" → cancelled, number and folder kept; an expense with a payment
     has no "Anular" and a stale `Anular` press → the card again, nothing cancelled;
   - a covering person (`gastos` cover) registers a payment → ok; a stale "Cambiar categoría" press by him → K-002.

Test: `uv run pytest -q tests/integration/test_expenses_actions_channels.py`

## Step 18: Adjuntar, sin factura and the expense's file steps `[worker]`

Files: `src/invoicebot/modules/expenses/screens_attach.py` (new), `src/invoicebot/modules/expenses/api.py`,
`tests/integration/test_expenses_attach_channels.py` (new).

R-G10, R-G11, R-G13, R-G26, D10, D11.

1. `build` sets `files=FileSteps({"nuevo_comprobante", "pago_comprobante", "adj_archivo"}, record, "adj_archivo")`;
   `record(focus)` is `el gasto <number>` when the state holds an expense, else None.
2. "Adjuntar" → GA-010 with "Factura", "Guía", "Cotización", "Constancia de pago", "Otro documento" → GA-011, focus
   `adj_archivo`. A file reaching `adj_archivo` before a kind is chosen (the "Adjuntar aquí" path) is kept by reference
   and GA-010 is asked; the chosen kind then files it without GA-011.
3. Invoice: the document from an XML (D11), the file name (`doc_from_name`) or the PDF's text layer (`FileReader`),
   else GA-012; the total from the XML, else GA-013; a photo for "Factura" → GA-011 again (the invoice is a PDF). Then
   `api.file_document` (saved by R-G10 before anything is recorded), `ctx.after_commit(after_message(..., rewrite=True))`,
   GA-014 with the new concept.
4. Other kinds → saved under their subfolder (R-G10) with the bot's own name; "Otro documento" labelled by D10.
5. "Marcar sin factura" → `changes.mark_no_invoice`, the after-commit rewrite, GA-024 with `-- SIN FACTURA`.
6. Cases, both channels:
   - "Factura" with `F001-123.pdf` and GA-013 `1200` → `Factura_F001-123.pdf` at the expense's level, GA-014
     `(01_Grifo Sur) -- F001-123`; after `settle()` the sheet row's concept rewritten once; the card says
     `Factura: F001-123 · S/ 1,200.00`;
   - a PDF named `scan.pdf` whose text layer holds `F001-77` → that number; neither → GA-012;
   - an XML first → GA-011 again; the PDF then → filed with the XML's number and total, no GA-012 or GA-013;
   - `FakeFolders.fail("put_file")` → K-001, the invoice still missing, the book unchanged;
   - "Guía" → `Guias/Guia_01.pdf`; "Otro documento" `contrato marco.pdf` → its label `contrato marco`;
   - at the card (`ficha`), a capture person sends a PDF → K-010 with "Adjuntar aquí"; pressing it → GA-010, "Factura"
     → filed without GA-011; a database person → K-011 `¿Adjunto el archivo a el gasto G-2026-11-01?`;
   - at GA-001 a photo → K-010 with "Es una factura" and "Descartar"; "Es una factura" → capture gets it;
   - "Marcar sin factura" → GA-024, the row's concept `(01_Grifo Sur) -- SIN FACTURA`, the expense leaves Pendientes
     when nothing else is missing.

Test: `uv run pytest -q tests/integration/test_expenses_attach_channels.py`

## Step 19: Channel parity of every expense flow `[worker]`

Files: `tests/integration/test_expenses_channels.py` (new).

R-G28, R-K16, and part 1's review rules (header).

1. On Telegram and WhatsApp payloads, one test per flow, end to end through `persist`: new expense with proof (OCR read,
   one GA-004), new expense without payment, Pendientes → card → Registrar pago → Adjuntar factura, search by `11-14`,
   Cambiar categoría, Anular, Marcar sin factura, the file question at the card and at GA-001.
2. In every flow: every title at most 20 characters, every list at most 10 rows, every text with buttons at most 1024
   characters, every message headed `Gastos` or `Gastos · G-…`.
3. Review rules: a `gastos`-only person's whole run (payee search on a supplier with bank data included) → no outbox
   payload, `k_audit` detail or log line holds the bank account, an e-mail, the terms or the address; a cover for
   `compras` shows nothing of the covered person, one for `gastos` shows her expenses without "Anular" or "Cambiar
   categoría"; each flow redelivered once (same external id) and each confirming button pressed twice → one expense,
   one payment, one book row and one sheet write per payment.
4. A daily-style send to a WhatsApp person outside the 24-hour window fails like any message without a template and the
   expense is unchanged (R-G28's last sentence, through Step 13's GA-022).

Test: `uv run pytest -q tests/integration/test_expenses_channels.py`

## Step 20: Coordinator: the media seam in the composition root `[inline: core file, the coordinator's change]`

Files: `src/invoicebot/app.py` (core: the lane does not edit it; this step is the coordinator's, in its own pull
request after this plan merges).

What to change, so a module can read a person's file on the live bot:

1. Before `erp_wiring`: `media = MediaSlot()`, and `ModuleDeps(sunat_port, cfg.owner.ruc, media=media,
data_dir=settings.data_dir)`.
2. After `sources = _media_sources(wirings)`: `media.fill(ChannelMedia(sources, settings.data_dir / "erp" / "media",
<the MediaLimits _media_handlers gives the sources>))`.
3. On shutdown, before the pool closes: `await erp.front_door.settle()` when `erp` is not None.
4. `folders`, `sheets` and `reader` stay None until part 3's adapters, so `expenses` stays out of `enabled` (D14).
   `cli.py` builds no channels and passes no `media`.

The lane's part: write this text into the pull request description under "Coordinator follow-up" and stop; do not edit
`app.py`.

Test: `uv run pytest -q tests/unit/test_kernel_files.py` (the seam the coordinator wires; the app change gets its own
tests in the coordinator's pull request)
