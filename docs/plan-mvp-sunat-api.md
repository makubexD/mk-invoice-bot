# Plan: MVP phase 9t5 · sunat-api (spike)

Roadmap: `docs/plan-mvp.md`, row 9t5. Branch `feat/sunat-api`, from `feat/portal-guide` (9t4 is still open, paused at
its step 19; this PR goes into `feat/portal-guide`, as 9t6, 9t7 and 9t9 did).

Why now: 9t4 step 19 and the PEBSA case wait for a fallback when a portal lacks the ticket (live #57: PEBSA F001,
2026-02-22, `No hay registros` even when searched by hand; see the `pebsa-not-in-portal-sunat-case` note). The owner
asked for the official SUNAT API as that fallback, with no page scraping, starting with a spike on what the owner's
tokens return.

What we know already:

- **D153 (2026-11-18)** says SUNAT's APIs give neither the PDF nor the XML: validez returns status only, and SIRE
  Compras returns register rows. That was read from the manuals, never tried with the owner's credentials. This spike
  tests it.
- SUNAT's own manuals (GRE, Confirmación RHE/FE) describe a second token path next to validez's `clientesextranet`:
  `POST https://api-seguridad.sunat.gob.pe/v1/clientessol/{client_id}/oauth2/token/` with `grant_type=password`,
  `scope=https://api-cpe.sunat.gob.pe`, `username=<RUC><SOL user>`, `password=<SOL password>`, `client_id` and
  `client_secret`. The token is a Bearer token with `expires_in` in seconds.
- A candidate endpoint that returns a received comprobante's XML is
  `GET https://api-cpe.sunat.gob.pe/v1/contribuyente/consultacpe/comprobantes/{ruc_emisor}-{tipo}-{serie}-{numero}-2/02`.
  The manuals I found do not confirm it. They do confirm `controlcpe/comprobantesext`, a listing whose shape is
  unknown.
- The `clientessol` path signs in as a SOL user, so it reaches only the RUC of that SOL account. That means flow A
  (`personal_google`). Flow B's RUC has no SOL access (the flows table in `specs/02-requirements.md`, D153), so this fallback can never serve flow B.

Scope of this plan: the spike, its record, the decision and the build plan. No fetcher is built here. If the spike
finds an endpoint that returns the XML or PDF, step 4 writes `docs/plan-mvp-sunat-api-build.md`. If it finds none,
step 3 records that D153 stands and 9t5 closes.

Owner input needed: step 2 needs the owner's SOL API credentials (`client_id`/`client_secret` generated in SOL under
"Credenciales de API SUNAT" for the flow A RUC, if they differ from validez's), added to the live age store, and the
owner runs the probe. Step 3 needs the owner's decisions.

## Step 1: SUNAT API probe script `[worker]`

Files: `scripts/sunat_api_probe.py` (new), `tests/unit/test_sunat_api_probe.py` (new).

A dev-only script in the style of `scripts/e2e_telegram.py`: never imported by `src/`, with a module docstring saying
what it is for and that it prints no secret.

- **Input:** `--secrets PATH --identity PATH` (the age store and its identity, read with
  `invoicebot.secrets.SecretStore.load`), `--ruc-emisor` (11 digits), `--tipo` (`01` or `03`), `--serie` (4 chars
  `[A-Z0-9]`), `--numero` (1 to 8 digits), `--fecha` (`dd/mm/yyyy`), `--total` (decimal with at most 2 places).
  `--save DIR` is optional. Invalid input prints one error line and exits 2 before any request.
- **Secrets:** `sol_ruc`, `sol_user`, `sol_password`, and the client pair `sunat_api_client_id` /
  `sunat_api_client_secret` when the store has both, else `sunat_client_id` / `sunat_client_secret` (validez's).
  Print which pair was used by its name, never its value.
- **Requests:** one shared `httpx.Client(timeout=10, follow_redirects=False)`, passed in so tests can inject a
  `MockTransport`. Before any request, check that the URL is `https` on one of three hosts hard-coded in the module:
  `api-seguridad.sunat.gob.pe`, `api.sunat.gob.pe`, `api-cpe.sunat.gob.pe`. Read at most 2 MiB of each body.
  Each probe runs on its own, and a failure skips only the probes that need its token:
  1. `token_extranet`: validez's client-credentials token (the URL and scope in `config/example.yaml` and
     `sunat/token.py`).
  2. `validez`: `POST .../contribuyentes/{sol_ruc}/validarcomprobante` with token 1 and the comprobante (the positive
     control that SUNAT knows the ticket).
  3. `token_sol`: the `clientessol` password grant above, `username = sol_ruc + sol_user`.
  4. `consultacpe`: the candidate GET above with token 3. The number goes into the path as given (no padding).
  5. `controlcpe`: `GET https://api-cpe.sunat.gob.pe/v1/contribuyente/controlcpe/comprobantesext` with token 3 and
     the comprobante's code and a date range of `--fecha` to `--fecha`.
- **Output:** one line per probe: name, HTTP status, content type, body length, the JSON key names (top level and one
  level down, sorted), and for each string field longer than 64 chars that decodes as base64 its kind from the
  decoded bytes (`xml` for `<?xml` or `<`, `pdf` for `%PDF-`, `zip` for `PK\x03\x04`, else `bytes`). A body over the
  cap prints `truncated`. No value is ever printed: no secret, no token, no field value, no response text.
- **`--save DIR`:** each decoded `xml`/`pdf`/`zip` field is written as `<probe>-<n>.<ext>` with mode 0600; a zip is
  saved as it is, never extracted.

Tests (`httpx.MockTransport`, fake secrets in a fake store object, captured stdout). Each docstring starts with
`D153`:

| case                                                         | expected                                                                                                                                    |
| ------------------------------------------------------------ | ------------------------------------------------------------------------------------------------------------------------------------------- |
| `token_sol` request form                                     | `grant_type=password`, `scope=https://api-cpe.sunat.gob.pe`, `username` = fake RUC + fake user, posted to the `clientessol/{client_id}` URL |
| the store has `sunat_api_client_*`                           | that pair is used and its name printed; without it the `sunat_client_*` pair is used                                                        |
| full run with fake secrets and a fake token in the responses | stdout contains none of the secret values, the token, or any response value                                                                 |
| `consultacpe` answers JSON with a base64 XML field           | its line shows the key names and `xml`                                                                                                      |
| `consultacpe` answers a base64 `%PDF-` field with `--save`   | a `.pdf` file written in the directory with mode 0600                                                                                       |
| `token_sol` answers 401                                      | its line shows 401; `consultacpe` and `controlcpe` print `skipped: no token`; `token_extranet` and `validez` still run                      |
| a probe answers 302                                          | 302 printed, the redirect not followed (one request to that URL)                                                                            |
| a body over 2 MiB                                            | `truncated` printed, no crash                                                                                                               |
| `--numero 123456789` or `--ruc-emisor 123`                   | exit 2, no request made                                                                                                                     |
| a built URL off the three hosts (monkeypatched base)         | refused before the request                                                                                                                  |

Test: `uv run pytest -q tests/unit/test_sunat_api_probe.py`, then
`uv run ruff check scripts tests && uv run ruff format --check scripts tests`.

## Step 2: live probe and spike record `[inline: owner-run probe against SUNAT with the owner's credentials]`

Files: `specs/spikes/sunat-api.md` (new).

1. The owner generates the SOL API credentials for the flow A RUC (or confirms that validez's pair is that client)
   and adds `sunat_api_client_id` / `sunat_api_client_secret` to the live age store (`scripts/secrets_edit.py`).
   `sol_*` is already there (`sunat_sol`).
2. Copy the script into the live container, or run it on the host against the store's path, and have the owner run it
   with `! …` (the classifier denied my outbound POSTs to a portal in 9t4) for three comprobantes:
   (a) a flow A invoice already filed with its XML (positive control),
   (b) the PEBSA 2026-02-22 ticket (live #57),
   (c) case (a) with a número that does not exist (negative control).
   Use `--save` in the scratchpad only, and compare a saved XML with the filed one by hash, never by printing it.
3. Record per case and probe: status, content type, key names, kinds. Then answer: does any endpoint return the XML or
   the PDF? For which `tipo` (factura `01`, boleta `03`)? Does it need the buyer to be the SOL RUC? Does PEBSA's
   ticket show up in validez, and in `consultacpe`? What does the token's `expires_in` say? Use no real RUC, número
   or name. Write the cases as (a), (b), (c), and the issuer as "PEBSA" as the existing spikes do.
4. Delete the scratchpad saves.

Done when the spike file answers those questions and is committed.

## Step 3: decision D218 and spec rows `[inline: owner decisions on the spike result]`

Files: `specs/05-open-questions.md`, `specs/02-requirements.md`, `docs/plan-mvp.md`.

Bring the spike to the owner and record the answer as D218:

- **If an endpoint returns the XML or PDF:** D218 names it, the token path, which flows can use it (flow A only, by
  construction), where it sits in flow A's chain (proposed: after `portal_registry`, before `email_inbox`; a
  `not_found_yet` from a portal passes to it), and its secrets (`sunat_api_client_*` plus `sol_*`, declared by the new
  adapter only, R-9.10). D153 is marked amended by D218. Add a requirement row under R-5 for a `sunat_api` fetcher,
  `(S)`, citing D218. The 9t5 row in the roadmap names the build plan.
- **If none does:** D218 records that D153 holds with the owner's credentials, and what validez says about the PEBSA
  ticket. The roadmap row 9t5 is marked done (spike only). 9t4 step 19 rows (b) to (f) then wait for a PEBSA ticket
  the portal knows, and the PEBSA case ends at BR-F07 / manual upload.

Test: `uv run pytest -q tests/unit/test_rules_parity.py` (spec text and rule ids stay in step).

## Step 4: the build plan, or close 9t5 `[inline: plan writing]`

Files: `docs/plan-mvp-sunat-api-build.md` (new, only on the "returns a document" branch of D218), `docs/plan-mvp.md`.

On the "returns a document" branch: write the build plan as `CLAUDE.md` flow step 2 says. Expected shape: config
model and example entry, then a token module (cached in `kv` like `sunat/token.py`, dropped on a 401), then the
fetcher implementing the existing fetcher `Protocol` and registered in the fetcher mapping only, then the flow A chain
and BR-F07 bullet, then a live check row "PEBSA 2026-02-22 ticket falls through to SUNAT". Run the formatter and
`plan-next --check` on it. That plan is the next `/next`.

On the "none" branch: no new file; step 3's roadmap edit already closes 9t5, and this step only confirms that
`plan-next` reports the plan finished.

Test: `plan-next --check docs/plan-mvp-sunat-api-build.md` (on the first branch).
