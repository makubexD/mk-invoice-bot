# Idle clock covers a screen the person opened and left (R-K47)

Brief `1229-0815`. The owner's condition: one kernel place, no per-module code, a new module gets it free.
The worker is off: every step is inline.

Design: a new table `k_screen` (one row per person: module, state with `k_warned`/`k_hold`, last activity),
never `k_focus`, so no reader of `k_focus` (claim rules, file questions, held files) changes. `FrontDoor._run`
is the one stamp: after a module handled the person's own message, the row is written when the module left no
focus and `KernelContext.reply` sent buttons, else deleted. A message that goes to capture deletes it. The sweep,
the two buttons and the numbers are reused: a screen is read as a `Focus` with a reserved step, so `way_back`
gives the module's default place or the fallback. Open point (not built): the tax month card names no record in
its heading, so its warning says the module's place, not the month; a module that wants it passes `record=`.

## Step 1: spec and texts `[inline: user-facing copy and spec]`

Files: `specs/erp/mvp0/spec.md`, `specs/erp/mvp4a/spec.md`, `src/invoicebot/kernel/texts_es.py`.

R-K47 and E-D873 say the clock is the last activity of a focus or of a screen the person opened. New text for the
close of a screen: no "not saved" sentence. Test: `uv run pytest -q tests/unit/test_text_style.py`

## Step 2: table and store `[inline: kernel schema]`

Files: `migrations/versions/0100_k_screen.py`, `src/invoicebot/kernel/store.py`.

Expand only. Store: stamp, clear, get, screens due, restart clock, mark warned. Test:
`uv run pytest -q tests/integration/test_idle_screens.py`

## Step 3: stamp in the front door `[inline: kernel routing]`

Files: `src/invoicebot/kernel/context.py`, `src/invoicebot/kernel/front_door.py`.

## Step 4: sweep and the two buttons `[inline: kernel routing]`

Files: `src/invoicebot/kernel/question_sweep.py`, `src/invoicebot/kernel/idle_press.py`.

## Step 5: tests and docs `[inline: tests list every case]`

Files: `tests/integration/test_idle_screens.py`, `docs/platform-map.md`, `docs/architecture.md`.

Cases: home left open warns at 1 and 2 gaps and closes at 3; a module with no `way_back` gets all three; a photo
while a screen is open goes to capture and the clock ends; a bot-started message starts no clock; "Sigo aquí" and
"Necesito más tiempo" work; a press after the close answers as today; a focus replaces the screen row.
