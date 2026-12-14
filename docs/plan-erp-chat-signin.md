# Google sign-in link in the chat

Owner GO 2026-12-09. Mock-ups: `docs/mockups-chat-signin.md`. The server path (`auth-google`, Desktop client, loopback)
stays as the fallback and is not touched.

## What the research found (2026-12-09)

- **Fixed web address, zero cost.** Tailscale Funnel gives the host a stable name
  (`<host>.<tailnet>.ts.net`), free, no card. The tunnel in use now is a Cloudflare quick tunnel, whose address changes
  at each start, so it cannot be a Google redirect URI. The Funnel serves only the paths `deploy/tunnel.sh` lists
  (`FUNNEL_PATHS`); `/google/callback` is added there. Switching the live tunnel to Funnel is an owner/host action
  (`deploy/tunnel.sh up funnel`), listed in the runbook, not done by a step.
- **Google client type.** A Desktop client accepts only loopback redirects. An `https` redirect needs a **Web
  application** client with the redirect URI registered in Cloud Console, and its client secret. Device flow is no
  option: Google does not allow the Gmail and full Drive scopes there. The Web client id is config
  (`google.web_client_id`, like the Desktop `client_id`); its secret is `google_web_client_secret` in the age store.
- **Consent screen in "Testing"** expires refresh tokens after 7 days. For this to fix "expired token" it must be "In
  production". Both items are owner-only and go in the PR as one line each.
- **Funnel path check:** only `GET /google/callback` is public. It answers with a plain page and a status code, never
  with Google's text.

## Design

- Table `google_signin` (state hash, account, scopes, PKCE verifier, asker, `expires_at`, `used_at`), expiry from the
  database clock (10 minutes). A state works once; a used or expired row is refused. Rows older than a day are deleted
  by the existing housekeeping.
- Pure functions build the consent URL (reuse `auth/google_consent.py`) with `redirect_uri` from config and check the
  callback; the code exchange and the account check move from `cli.py` into `auth/google_oauth.py` so the CLI and the
  route share them (one home, no copy). The account is pinned: the signed-in address must equal
  `google.accounts[<account>]`.
- Route `GET /google/callback` in `api/google_callback.py`, mounted like the other routers. It only delegates.
- Admin screen "Ajustes → Google" lists the accounts and their state and sends the link. The existing token-check
  alert gets the same button.
- Tokens, codes and states never appear in chat text, logs or exceptions: logs hold the account name and an outcome
  word only.

## Amendment 2026-12-14 (found while starting the build)

- A refresh token works only with the client that issued it, so the bot must know which client a stored token is for.
  A chat (Web client) token is stored as `web:<token>` inside the same encrypted file; a plain token is the Desktop
  client's, so `auth-google`, older files and a rollback keep working. `GoogleTokens` picks the client from that prefix,
  and a `web:` token with no Web client configured is `AuthRequired` (the admins are told), not a quiet refusal.
- "Missing permission" comes from the `scope` of a refresh answer; nothing new is stored for it.
- The code exchange, the account check, the ERP's scope needs and the resume of parked invoices move out of `cli.py`
  so the route and the screen share them. The screen reaches them through `ModuleControl`, like the SUNAT screen.
- uvicorn's access line carries the callback's query string, so the log redaction drops it.
- `docs/runbook.md` is now `docs/manual/`; the capture alert text (BR-D28) stays, the button title is `AD-808`.

## Handoff 2026-12-14 (steps 1 to 4 done, steps 5 to 7 left)

- Branch `erp/chat-signin-build-1214`, main merged in, all pushed. Coordinator: pinned top priority, inline, no
  mk-exec; own tests only plus ruff, mypy, lint-imports; PR, review (Opus) and py-security-auditor, merge on
  pr-ready 0; no deploy, no live config; tell the owner when merged.
- Ids: R-K42, R-K44, E-D695, E-D696 (main took E-D694). Already in `specs/erp/mvp0/spec.md`, with the texts
  AD-800 to AD-814, which are all in the admin catalog. Migration 0056.
- Built in step 4: `ops/google_signin.py` (`finish`, `ChatSignIn`, `Say`, `CONNECT_PREFIX`, `connect_button`),
  `kernel/google_say.py` (`sign_in_say`), `api/google_callback.py`, `app._google_callbacks`, log redaction.
- Step 5: AD-800 list (`{accounts}` lines of AD-810/811/812), AD-801 with the AD-809 URL link, AD-813 the Ajustes
  row, AD-814 feature off. The button id is `ad_g_connect_<account>`. Add `login_hint` to `consent_url`. Reach
  Google through `ModuleControl`, as `admin/sunat_screen.py` does.
- Step 6: the test file is `tests/integration/test_ops_google_watch.py`; check the alert's button press reaches
  the admin handler and its permission check.
- Step 7: left are `deploy/tunnel.sh` (`FUNNEL_PATHS`) and `docs/manual/accounts.md`; the spec is written.

### Other open items of this session (not part of this plan)

- PR #304 (spec check of /admin, branch `erp/spec-check-admin-1214`): reviewed (Opus, final commit), labelled, CI
  green, but main moved and it conflicts. Merge origin/main into it (no force push), wait for CI, `pr-ready 304`.
- Brief `backlog/claimed/1214-1154-...-spec-check-mvp0.md`, after this plan, on `erp/spec-check-mvp0-1214`. Checked
  already by agents, to verify and write up: R-K36 to R-K40 (E-D680 to E-D687) are not built; their proposed ids
  AD-700 to AD-713 are already taken by Historial; R-K32's daily cap counts only rows still waiting, so each
  approval frees a slot (`kernel/join_requests.py`); E-D011 does not say a malformed code becomes a join request.

## Step 1: table and store functions `[inline: schema and one-time-use logic, security relevant]`

Files: `migrations/versions/<next>_google_signin.py`, `src/invoicebot/store/google_signin.py`,
`tests/integration/test_google_signin_store.py`.

Change: expand-only migration for `google_signin`; functions `create(conn, account, scopes, verifier, asker)` returning
the raw state, `redeem(conn, state)` returning the row once, and `purge(conn)`. The state is stored as a SHA-256 hash;
the callers pass the caller's connection and never commit.

Cases (R-6.5):

- `redeem` of a fresh state returns account, scopes, verifier and asker, and a second `redeem` returns nothing.
- `redeem` after 10 minutes (database clock) returns nothing.
- `redeem` of an unknown state returns nothing.
- The raw state is not in the table (only its hash).
- `purge` deletes rows older than a day and keeps newer ones.

Test: `uv run pytest -q tests/integration/test_google_signin_store.py`

## Step 2: share the code exchange and the account check `[inline: moves security code between modules]`

Files: `src/invoicebot/auth/google_oauth.py`, `src/invoicebot/cli.py`, `src/invoicebot/erp_google/scopes.py`,
`src/invoicebot/pipeline/resume.py`, `tests/unit/test_auth_google_oauth.py`, and the `GoogleTokens` callers
(`app.py`, `expenses_load.py`, `catalog_load/command.py`) with their tests.

Change: move the authorization-code exchange and the address check that `cli.py` holds into `auth/google_oauth.py`
as functions taking the client, the client id and secret, the redirect URI and the verifier; `cli.py` calls them
unchanged in behavior.

Cases (R-6.5):

- A good exchange returns the refresh token and the signed-in address (`httpx.MockTransport`).
- A response without a refresh token raises the same error `auth-google` raises today.
- An address that differs from the pinned one is refused and no token is returned.
- A transport error and a non-200 answer raise, and the message holds no code, token or response body.
- A `web:` token refreshes with the Web client id and secret; a plain token with the Desktop pair.
- A `web:` token with no Web client raises `AuthRequired`.
- After a refresh the granted scopes are readable.

Test: `uv run pytest -q tests/unit/test_auth_google_oauth.py tests/unit/test_cli_auth_google.py`

## Step 3: config and secret for the Web client `[worker]`

Files: `src/invoicebot/config/models.py`, `config/example.yaml`, `tests/unit/test_config_google_web.py`.

Change: optional `google.web_client_id` and `google.signin_redirect_url` (must be `https`, path `/google/callback`);
both or neither. The secret name `google_web_client_secret` is read through the `Secrets` view, never the environment
(R-9.9). With neither set, the chat sign-in is off and nothing else changes.

Cases:

- Neither key set: config loads and the feature is off.
- Only one key set: config is refused with a message naming both.
- A redirect URL with `http` or another path is refused.
- A valid pair loads.

Test: `uv run pytest -q tests/unit/test_config_google_web.py`

## Step 4: the callback route `[inline: public endpoint on untrusted input]`

Files: `src/invoicebot/api/google_callback.py`, `src/invoicebot/app.py`, `src/invoicebot/logging.py`, `tests/integration/test_google_callback.py`. The router is
mounted in the lifespan, after the fail-closed checks. No database transaction is held across the Google call.

Change: `GET /google/callback` reads `code`, `state` and `error` (each capped at 2 KB), redeems the state, exchanges the
code, saves the refresh token with `save_refresh_token`, resumes the parked invoices, queues the chat message through
the outbox to the asker, and answers a fixed plain page. Failures map to the pages and messages of mock-up 4. Mounted
only when step 3's keys are set.

Cases (R-6.5, mock-up 3 and 4), with a fake Google and the fake channel:

- A good callback saves the token, resumes the waiting invoices, queues `AD-802` and answers the success page.
- The same callback twice: the second gets "ya no sirve" and queues nothing.
- An expired state answers the expiry page and queues `AD-803`.
- `error=access_denied` answers its page and queues `AD-804`; the code is never exchanged.
- A different Google account answers its page, queues `AD-805` and saves no token.
- No refresh token and an exchange failure each queue their message and save nothing.
- A `code` or `state` over 2 KB is refused with 400 before the database is touched.
- No page, log line or queued message contains the code, the state or a token (the test greps all three).

Test: `uv run pytest -q tests/integration/test_google_callback.py`

## Step 5: the admin screen and the button `[inline: user-facing flow, owner-only copy]`

Files: `src/invoicebot/modules/admin/google_screen.py`, `src/invoicebot/modules/admin/texts_es.py`,
`src/invoicebot/modules/admin/handler.py`, `src/invoicebot/modules/admin/settings_screens.py`,
`src/invoicebot/kernel/module_control.py`, `src/invoicebot/app.py`, `tests/integration/test_admin_google.py`.

Change: "Ajustes → Google" lists each account and its state (connected, missing permission, expired) from the token
store and the config; "Conectar <cuenta>" creates a request (step 1) and sends `AD-801` with the URL button. Texts
`AD-800` to `AD-808` are editable in "Mensajes" like the others; ids are checked against the sibling branches first.

Cases (R-K areas, mock-up 1 and 2):

- A connected account shows no button; an account missing a scope shows "falta el permiso" and a button.
- The button creates one row and sends a URL with the account's `login_hint`, `state`, PKCE challenge and the
  configured redirect; the URL has no verifier and no secret.
- A person without access to Ajustes cannot open the screen or press the button.
- With the feature off (no Web client) the screen says so and shows no button.

Test: `uv run pytest -q tests/integration/test_admin_google.py`

## Step 6: the expiry alert gets the button `[worker]`

Files: `src/invoicebot/ops/google_watch.py`, `src/invoicebot/app.py`,
`tests/unit/test_ops_google_watch.py`.

Change: the alert for a refused token carries "Conectar <cuenta>" when the feature is on; the text is `AD-808`.

Cases:

- A refused token alerts the admins once per the existing window, with the button; the text holds no token.
- The feature off: the alert is as before, without the button.

Test: `uv run pytest -q tests/unit/test_ops_google_watch.py`

## Step 7: Funnel path, runbook and spec `[worker]`

Files: `deploy/tunnel.sh`, `docs/manual/accounts.md`, `specs/erp/mvp0/spec.md`.

Change: add `/google/callback` to `FUNNEL_PATHS`; a runbook section "Conectar Google desde el chat" with the two owner
items (Web client and its secret, consent screen in production), the Funnel switch, and the server fallback; spec
requirements and decisions with ids taken after checking the sibling branches.

Cases: none by hand; `bash -n deploy/tunnel.sh` and `plan-next`/prettier checks pass.

Test: `bash -n deploy/tunnel.sh`
