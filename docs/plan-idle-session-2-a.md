# Plan: idle session phase 2, part A (the kernel)

Roadmap `docs/plan-idle-session-2.md`. Spec: R-K47 and E-D873 amended (`specs/erp/mvp0/spec.md`, `specs/erp/mvp4a/spec.md`).
Decisions: the buttons are `k_idle_here` and `k_idle_more` (not `k_fq_`, which a module without file steps swallows);
a file question's warning carries only these two (WhatsApp allows 3 buttons; the question's own buttons stay on the
question); the hold is `k_hold` minutes in the focus state, added to the activity stamp by the due queries, so
`last_activity_at` is never in the future; a press takes the person's lock and is stale when the focus is gone or older
than `focus_timeout_minutes`.

## Step 1: spec and texts `[inline: worker unavailable]`

Files: `specs/erp/mvp0/spec.md`, `specs/erp/mvp4a/spec.md`, `src/invoicebot/kernel/texts_es.py`, `tests/unit/test_kernel_texts.py`.
Rewrite the "Not built yet" sentence of R-K47 and E-D873; add K-042 to K-046 and buttons K-117, K-118.
Test: `uv run pytest -q tests/unit/test_kernel_texts.py`.

## Step 2: the setting and the hold `[inline: worker unavailable]`

Files: `kernel/config.py`, `kernel/registry.py`, `kernel/store.py`, `kernel/context.py`, `config/erp.example.yaml`, `tests/unit/test_kernel_config.py`.
`idle_more_minutes` (default 2, 1 to 120; `3 * idle + more` within the focus timeout); `K_HOLD`; the due queries add it;
`hold_focus` and the restamp.
Test: `uv run pytest -q tests/unit/test_kernel_config.py`.

## Step 3: the port `[inline: worker unavailable]`

Files: `kernel/registry.py`, `kernel/way_back.py`, `tests/unit/test_way_back.py`.
`WayBack`, `Module.way_back`, the fallback (title and first command) and the safe call (R-K14).
Test: `uv run pytest -q tests/unit/test_way_back.py`.

## Step 4: the presses `[inline: worker unavailable]`

Files: `kernel/front_door.py`, `kernel/idle_press.py`, `kernel/wiring.py`, `tests/integration/test_idle_press.py`.
Test: `uv run pytest -q tests/integration/test_idle_press.py` (here restarts the clock; more holds, then both warnings
come again; stale after the close; stale past the timeout; a press twice acts once; a database person).

## Step 5: the sweep uses buttons, the place and the way back `[inline: worker unavailable]`

Files: `kernel/question_sweep.py`, `tests/integration/test_question_sweep.py`.
Test: `uv run pytest -q tests/integration/test_question_sweep.py`.

## Step 6: docs `[inline: worker unavailable]`

Files: `docs/platform-map.md`, `docs/manual/turn-on.md`.
