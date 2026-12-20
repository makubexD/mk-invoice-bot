# Plan: a statement sent with no step open (R-G54, question 83 A, E-D750)

Screens: [mockups-bank-any-time.md](mockups-bank-any-time.md). Not deployed by this plan.

## Design

- **Held in the database, never in memory alone.** The front door stores the message and one `held_files` row in one
  transaction, then checks the file after the commit. The row leaves in the same transaction that hands the file to
  capture or to the bank, so the file has exactly one of those outcomes, once.
- **Release.** A kernel loop, run every minute with every module set (bank off included), hands each row past
  `release_at` to capture. Before the question the release is silent; asking moves `release_at` and stores the note
  to send with it. A restart at any point ends in that release. The loop is part of the ERP wiring: with no module
  enabled at all, rows wait until one is (the migration says so).
- **Who is asked.** A PDF that capture would take today (`Pass` or `PassAndCloseFocus`), from a sender who is not a
  database person (those never reach capture, R-K21) and holds the area of a module with an `offer`.
- **Windows** are config: `held_file_minutes` (15, the mock-up's number) and `held_file_check_minutes` (5).

## Step 1: table, hook and config keys `[worker]`

Files: `migrations/versions/0075_held_files.py`, `src/invoicebot/kernel/registry.py`,
`src/invoicebot/kernel/config.py`.

- Migration `0075`, `down_revision = "0074"`, plain SQL through `op.execute`, expand only. Table `held_files`:
  `id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY`, `channel text NOT NULL`, `external_id text NOT NULL`,
  `profile_id text NOT NULL`, `module text NOT NULL`, `release_at timestamptz NOT NULL`, `note_id text`, `note text`,
  `UNIQUE (channel, external_id)`. The docstring says a rollback, or a config with no module enabled, leaves held
  files out of capture until the loop runs again.
- `registry.py`: frozen dataclass `FileOffer` with `recognise: Callable[[TaskContext, InboundMessage],
Awaitable[Mapping[str, object] | None]]` (the values of the question, or None when the file is not the module's),
  `take: Handler` (file it, as at the module's own step), `question: str`, `yes: str`, `released: str` (text ids) and
  `record: str` (the heading's record). `Module.offer: FileOffer | None = None`.
- `config.py` `ErpConfig`: `held_file_minutes: int = Field(default=15, ge=1, le=1440)`,
  `held_file_check_minutes: int = Field(default=5, ge=2, le=60)`, one comment each.

Test: `uv run ruff check src migrations && uv run mypy src && uv run lint-imports`

## Step 2: hold, ask, press and release `[worker:high: reasoning: the row and person lock ordering across ask, press and release decides whether an invoice can be lost]`

Files: `src/invoicebot/kernel/held_files.py`, `src/invoicebot/kernel/front_door.py`.

- Every transaction that inserts, asks or deletes a row takes the person's intake lock first
  (`store.LOCK_SQL`, `LOCK_PREFIX + profile_id`), then touches the row. Times come from `now()`.
- Hold, in `FrontDoor`: for a `Pass` or `PassAndCloseFocus` decision on a message with no `button_id` whose first
  attachment is a `pdf`, when `after` is set, the sender is not a database person (the test
  `_capture_or_db_person` uses), and a registry module has an `offer` and its `area` is in the sender's areas. In one
  transaction: lock, `store_inbound` (False: return True), `touch_window`, close the focus on `PassAndCloseFocus`,
  insert the row with `release_at = now() + check window`, `after.mark`. After the commit, `after.start` the check.
  Otherwise today's path, unchanged.
- Check (after-commit job): `recognise` under a 60 s `asyncio.timeout`. It returns None, raises or times out: release
  that row at once, silently, and log the error type only. Else, in one transaction,
  `ctx = await task.message_context(conn, msg)`, render the released note, `UPDATE ... SET release_at = now() +
answer window, note_id, note WHERE id = ... RETURNING`; only when a row came back, `ctx.reply` the question with
  `record=offer.record` and the buttons `k_of_yes:<id>` (title: the text `offer.yes`) and `k_of_cap:<id>` (title:
  `BUTTON_IS_INVOICE`). A row already released is never asked about.
- Release: in one transaction, lock, `DELETE ... WHERE id = ... RETURNING`; no row: nothing. Else queue the note (if
  any) to the person, then hand the stored message to `services.capture` as a copy with `external_id + "#k"` (the D4
  way). A failed capture rolls the delete back, so the loop tries again. `release_due(pool, services)` releases every
  row with `release_at <= now()`, one transaction each; one row's failure never stops the others.
- Press: route `k_of_` button ids in `_button_decision` before the `PRESS_PREFIX` check. Parse the id strictly
  (`k_of_(yes|cap):[0-9]{1,18}`); anything else is swallowed. Under the person lock, `store_inbound`, then delete the
  row only when `id` and `profile_id` both match. No row: nothing is sent. `cap`, or `yes` with the module gone, off
  or its area no longer held: capture the copy. Else run `offer.take(ctx, held message)` as a handler runs, its
  after-commit jobs started.

Test: `uv run ruff check src && uv run mypy src && uv run lint-imports && uv run pytest -q tests/unit/test_kernel_front_door.py`

## Step 3: wiring and the bank's offer `[worker]`

Files: `src/invoicebot/kernel/wiring.py`, `src/invoicebot/modules/bank/intake.py`,
`src/invoicebot/modules/bank/api.py`, `src/invoicebot/modules/bank/texts_es.py`.

- `wiring.py`: pass both windows to the front door and add a periodic `release_due` loop, every minute, always,
  whatever modules are on.
- `intake.py` `recognise(task, msg, settings, seams, reading)`: None with no active account. Under `reading`: read the
  media, unlock with the active accounts' password secrets, `statement.match` in a thread. `MediaRefused`,
  `PdfLocked` and `PdfUnreadable` give None. A `statement.Matched` of a month that is closed
  (`coverage.last_closed(msg.received_at, task.timezone)`, as `_file` checks) gives
  `{"account": account_label(...), "month": month_name(month), "year": year}`; anything else None.
- `api.py`: `offer=FileOffer(...)`; `take` calls `take_statement` with the current settings.
- `texts_es.py`: `BA-060` "Parece el estado de cuenta {account} de {month} {year}. ¿Qué es?"; `BA-061` "No
  respondiste: traté el archivo como factura. Si era el estado de cuenta, envíalo otra vez desde Admin → Estados de
  cuenta."; the button text "Estado de cuenta" in the module's usual way.

Test: `uv run ruff check src && uv run mypy src && uv run lint-imports && uv run pytest -q tests/unit/test_bank_texts.py`

## Step 4: tests `[worker]`

Files: `tests/integration/test_bank_any_time.py`. Cases, each asserting what reached capture (the copy `<id>#k`) and
what reached Drive:

1. Admin sends a statement with no step open: asked with both buttons; nothing in capture, nothing in Drive.
2. "Estado de cuenta": filed once, nothing in capture, the row is gone.
3. "Es una factura": in capture once, nothing in Drive. The same press delivered twice adds nothing.
4. No answer, `release_at` moved to the past, loop run: in capture once, the note sent; a later press does nothing.
5. An invoice PDF from an admin: in capture at once, no question.
6. A locked or unreadable PDF, and a check that raises: in capture at once, no question, no note.
7. Restart before the check (no after-commit run): the row remains; past `release_at` it is in capture once, silent.
8. A sender without `admin`: captured directly, no row.
9. Bank module off: captured directly, no row; a row left from before is still released by the loop.
10. A redelivery of the held message: one row, one question.
11. Another person's press of the row: nothing changes.
12. A photo from an admin: captured directly, no row.
13. A statement of a month not yet closed: captured directly, no question.
14. The check finishes after the row was released: no question.
15. "Estado de cuenta" for a month already filed: the already-filed answer, nothing in capture.

Test: `uv run pytest -q tests/integration/test_bank_any_time.py`

## Step 5: docs `[inline: user-facing text and the owner's question]`

Files: `specs/erp/mvp4a/spec.md` (R-G54 built: 15 minutes, database persons never asked, R-G26 amended, E-D750),
`specs/erp/mvp0/spec.md` (R-K6 amended), `docs/owner-questions.md` (question 83 only),
`docs/mockups-bank-any-time.md` (built).

Test: `npx prettier --check docs specs/erp`
