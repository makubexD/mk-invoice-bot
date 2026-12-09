# ERP code health, third pass

The leftovers of `docs/plan-erp-code-health-2.md` and two flaky tests. Behaviour and user texts do not change. No
migration, no deploy. Purchases files stay untouched (#201 is open).

## Step 1: The CLI reads token answers with `json_or_none` `[inline: owner rule, no DeepSeek worker]`

Files: `src/invoicebot/cli.py`.
Change: the three `response.json()` reads of the Google sign-in use `net.http.json_or_none`; the `isinstance` checks
stay.
Test: `uv run pytest -q tests/integration/test_cli_auth_google.py tests/unit/test_cli_google_setup.py`

## Step 2: `_Started` holds `_ViewSteps` `[inline: owner rule, no DeepSeek worker]`

Files: `src/invoicebot/app.py`.
Change: `_Started` drops the seven fields `_ViewSteps` has and holds one `_ViewSteps` as `steps`.
Test: `uv run pytest -q tests/integration/test_erp_receipt_users.py && uv run mypy src`

## Step 3: Results uses `ScreenTable` `[inline: owner rule, no DeepSeek worker]`

Files: `src/invoicebot/modules/results/` (`screens*.py`, `module.py`).
Change: one `ScreenTable[None]` replaces `SCREENS`, `STEPS`, `button` and the dispatch in `module.handle`; the owner
check stays in `handle`. Button ids do not change.
Test: `uv run pytest -q tests/integration/test_results*.py && uv run mypy src`

## Step 4: The BL reminder tests run at the owner's midday `[inline: owner rule, no DeepSeek worker]`

Files: `tests/integration/exports_chat.py`, `tests/integration/test_exports_bl_chat.py`.
Cause: `00:00` to `23:59` leaves out the last minute of the day, and the next window then starts under a minute later.
Change: the reminder sweep of these tests runs in a fixed-offset zone where it is midday now; the window override goes,
and the next reminder is checked to be hours away.
Test: `uv run pytest -q tests/integration/test_exports_bl_chat.py`

## Step 5: The invite start tests drop leftover `p-<n>` rows `[inline: owner rule, no DeepSeek worker]`

Files: `tests/integration/conftest.py`, `tests/integration/test_telegram_webhook.py`,
`tests/integration/test_whatsapp_invites.py`.
Cause: the test database lives for the whole worker; other files restart `k_person_seq` and leave outbox rows, so a new
person can be handed an id that already has a `K-007`.
Change: one fixture removes the `p-%` outbox and message rows first; both tests use it. The assertions stay.
Test: `uv run pytest -q tests/integration/test_telegram_webhook.py tests/integration/test_whatsapp_invites.py`
