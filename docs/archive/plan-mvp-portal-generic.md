# Plan: MVP phase 9t8 · portal-generic

Roadmap: `docs/plan-mvp.md`, row 9t8. Branch `feat/portal-generic`, from `main` after #66.

Goal (D214, owner 2026-11-28): when a store has no portal entry but a URL is known (printed, typed or taught), the
sandboxed browser tries it at once. It finds the consult form, fills the reading's fields, shows a captcha to the
sender as in 9t4 and downloads what it finds. What worked is saved as the store's portal entry for the owner to
approve (BR-S06). A failure falls back to the open-portal link with the values to copy.

What exists (mapped 2026-11-28):

- Every URL source (a printed URL the sender confirms, a typed one, `/portal`) ends in `pipeline/teach.py` `teach`.
  It stores a `proposed` `taught_links` row and asks the admins [Aprobar]/[Rechazar].
- The probe (9t3, D193; `fetchers/browser/probe*.py`, `pipeline/portal_probe.py`) already finds a form, maps its
  fields, submits once and files matching files. It starts only on the owner's [Aprobar] (`teach.py`
  `_apply_decision`), and it stops at any captcha (`probe_fill.py`). Its result reaches the owner only as a draft YAML
  comment on the GitHub issue (`github/probe_text.py`).
- The fetch (`fetchers/portal.py` `PortalFetcher._portal_for`) reads portals only from the static YAML directory. A
  store without an entry gives `NO_PORTAL`. The 9t4 captcha ask and resume path (D209) needs a `Portal` with a
  `PortalCaptcha{image, input, solver}` that `_portal_for` can find again on resume.
- Probe gaps seen on real sites (`specs/spikes/portal-activate.md`, `portal-probe.md`): there are no custom dropdowns
  (rc-select, MUI) and no buyer document fields. The not-found phrases miss `No hay registros` and `No encontramos`.
  A captcha is reported only as its kind, with no selectors. The draft's date format is fixed to `%d/%m/%Y`.

Design (D219, written in step 1):

- **Learned portal entries.** A new table `learned_portals` (one row per `ruc_emisor`) holds a portal entry the probe
  built, as validated `Portal` JSON, with the taught link's version and a state: `trial` (built from a captcha probe,
  not yet proven), `worked` (its files matched an invoice), `approved` or `rejected`. `PortalFetcher` uses the
  directory first. Only for a store with no directory entry does it use the learned entry, in any state but
  `rejected`. Every file is still checked against the invoice, so an unproven entry can only fail to find. The
  directory YAML stays the durable source: approval posts the entry's YAML on the issue for the owner to commit.
- **At once.** `teach` starts the probe on the proposed link for the issuer's newest waiting invoice. The owner's
  [Aprobar] no longer starts one when a probe already ran or is queued for that link version.
- **Captcha.** A probe that finds an image captcha with every field mapped saves its entry as `trial` and sends the
  invoice back through the fetch (the `/reprocesar` path). The fetch then uses the learned entry, so the 9t4 ask,
  reply and resume work unchanged.
- **Approval.** BR-S06's existing [Aprobar]/[Rechazar] on the link also decides the learned entry: approve turns
  `worked` (or a later `worked`) into `approved`, and reject turns any state into `rejected`. There are no new buttons.
- **Fallback.** Every message that offers [🔗 Abrir el portal] also lists the values to copy (RUC, tipo, serie-número,
  fecha, total), in one line. A failed probe sends the sender that link and line.

## Step 1: D219 and the rule texts `[inline: decision and spec text]`

Files: `specs/05-open-questions.md`, `specs/06-business-rules.md`, `specs/02-requirements.md`, `docs/plan-mvp.md`.

- Add D219 after D218, from the Design section above (owner goal D214; amends D193 on when the probe starts and on
  captcha handling, and D208 on the link's content).
- BR-S06 gains the learned-entry part of the decision. Add BR-F21, the copy-values line
  `Copia estos datos: RUC {ruc_emisor} · {tipo_label} {serie}-{numero} · {fecha} · S/ {total}`. BR-F07 and BR-F13
  name it where they offer the link. Add BR-F22, the failed probe sent to the sender:
  `No pude consultar el portal de {razon_social} automáticamente. Ábrelo y búscalo:` + BR-F21 + [🔗 Abrir el portal].
- R-11.x: the probe's at-once start and the learned entry. Use the next free ID in the R-11 block.
- Roadmap row 9t8: the plan path and D219.

Test: `npx prettier --check specs/05-open-questions.md specs/06-business-rules.md specs/02-requirements.md docs/plan-mvp.md`.

## Step 2: the learned portals table `[worker]`

Files: `migrations/versions/0021_learned_portals.py` (new), `src/invoicebot/store/learned_portals.py` (new),
`tests/integration/test_store_learned_portals.py` (new).

- Migration (plain SQL through `op.execute`, expand only, as `0020_portal_captchas.py` does): table `learned_portals`
  with `ruc_emisor bigint primary key`, `link_version int not null`, `entry jsonb not null`,
  `state text not null check (state in ('trial','worked','approved','rejected'))`, `created_at` and `updated_at`
  `timestamptz not null default now()`. Downgrade drops the table.
- Store module (functions take the caller's connection and never commit; time from `now()`; a frozen dataclass
  `LearnedPortal(ruc_emisor, link_version, entry: Portal, state)`):
  - `save(conn, ruc_emisor, link_version, entry, state)` upserts the row. The entry is stored as
    `entry.model_dump(mode="json")`.
  - `get(conn, ruc_emisor) -> LearnedPortal | None` validates `entry` back through `Portal.model_validate`.
  - `set_state(conn, ruc_emisor, link_version, from_states, to_state) -> bool` changes the row only when its version
    and current state match, and returns whether it changed.
- The state names are module constants (`TRIAL`, `WORKED`, `APPROVED`, `REJECTED`), the one home for them.

Tests (real Postgres, docstrings start with `D219`):

| case                                                       | expected                              |
| ---------------------------------------------------------- | ------------------------------------- |
| `save` then `get` of an entry with a `PortalCaptcha`       | an equal `Portal`, the state as saved |
| `save` twice for one RUC with a new version                | one row, the newer version and entry  |
| `get` of an unknown RUC                                    | `None`                                |
| `set_state` `trial`→`worked` at the row's version          | `True`, the state is `worked`         |
| `set_state` at an older version or from a state not listed | `False`, the row is unchanged         |
| a state outside the four                                   | the check constraint rejects it       |
| `save` without a commit, then rollback                     | no row (the store does not commit)    |

Test: `uv run pytest -q tests/integration/test_store_learned_portals.py`.

## Step 3: the probe's not-found phrases `[worker:low]`

Files: `src/invoicebot/fetchers/browser/probe_fill.py`, `tests/integration/test_browser_probe_fill.py`.

- `_NOT_FOUND_PHRASES` adds `no hay registros` and `no encontramos` (lower case, matched as today), with a comment
  naming D219 and the sites (`specs/spikes/portal-activate.md`).

Tests (add to the existing fixture-page tests; docstrings start with `D219`):

| case                                                               | expected                |
| ------------------------------------------------------------------ | ----------------------- |
| result page text `No hay registros`                                | outcome `not_found`     |
| result page text `No encontramos ningún documento con estos datos` | outcome `not_found`     |
| a page with neither phrase and no download link                    | `no_download`, as today |

Test: `uv run pytest -q tests/integration/test_browser_probe_fill.py`.

## Step 4: custom dropdowns in the probe `[worker]`

Files: `src/invoicebot/fetchers/browser/probe_protocol.py`, `src/invoicebot/fetchers/browser/probe_form.py`,
`src/invoicebot/fetchers/browser/probe_values.py`, `tests/integration/test_browser_probe_values.py`.

- `FieldKind` adds `pick`: a control that is not a `<select>` but has `role="combobox"` or
  `aria-haspopup="listbox"`. `read_form` reports it with its label and selector, as for a select.
- `ProbedField` gains `option: Selector | None = None`. For a pick, this is the option selector template that was
  clicked, with the visible option text replaced by `{tipo_label}` (or `{doc_adq_label}` after step 5). It also
  gains `labels: dict[str, SafeText] = {}`, which maps the SUNAT code that was filled to the visible text chosen.
- `plan_fills`/`apply_fills`: a pick clicks the control, waits for `[role=option]` (or the listbox's children),
  and clicks the option chosen by the same matcher a `<select>` uses (`field_match.tipo_option`). It fills
  `option`/`labels`. No matching option → `unmatched_field` with `stopped_at`, as a select does today.
- A `<select>` also fills `labels` with the option text it chose, so step 7 can write `tipo_labels`.

Tests (fixture pages served as the existing probe tests serve them; docstrings start with `D219`):

| case                                                                                   | expected                                                                                                         |
| -------------------------------------------------------------------------------------- | ---------------------------------------------------------------------------------------------------------------- |
| an rc-select-like tipo control with options `Factura`, `Boleta de Venta` and tipo `01` | the `Factura` option clicked; field kind `pick`; `labels == {"01": "Factura"}`; `option` contains `{tipo_label}` |
| a MUI-like `role=combobox` control with the same options and tipo `03`                 | `Boleta de Venta` clicked                                                                                        |
| a pick whose options match no tipo                                                     | `unmatched_field`, `stopped_at` names it                                                                         |
| a plain `<select>` tipo                                                                | kind `select`, `labels` filled, otherwise unchanged                                                              |

Test: `uv run pytest -q tests/integration/test_browser_probe_values.py`.

## Step 5: buyer document fields in the probe `[worker]`

Files: `src/invoicebot/fetchers/browser/probe_protocol.py`, `src/invoicebot/fetchers/browser/field_match.py`,
`src/invoicebot/fetchers/browser/probe_values.py`, `tests/unit/test_browser_field_match.py`.

- `ValueName` adds `num_doc_adq` and `doc_adq_label` (the names `form.py` already accepts, D218).
- `field_match`: labels or names that hold `adquirente`, `cliente` or `receptor` together with `documento`, `doc`,
  `ruc` or `dni` map to `num_doc_adq` for a text field and to `doc_adq_label` for a select or pick. They must not
  steal the issuer's RUC field: a label with `emisor` stays `ruc_emisor`, and a bare `RUC` with no buyer word stays
  `ruc_emisor`, as today.
- A buyer-type select or pick chooses its option by the SUNAT document code (`6` → text with `RUC`, `1` → text with
  `DNI`), and `labels` records `{code: text}`.
- An invoice without a buyer and a form that asks for one → `unmatched_field` naming the field.

Tests (unit for the matcher, docstrings start with `D219`):

| case                                                 | expected                 |
| ---------------------------------------------------- | ------------------------ |
| label `N° documento del adquirente`                  | `num_doc_adq`            |
| label `Tipo de documento del cliente`, kind `select` | `doc_adq_label`          |
| label `RUC emisor`                                   | `ruc_emisor`             |
| label `RUC` alone                                    | `ruc_emisor` (unchanged) |
| options `RUC`, `DNI` and code `6`                    | `RUC` chosen             |
| options `RUC`, `DNI` and code `1`                    | `DNI` chosen             |

Test: `uv run pytest -q tests/unit/test_browser_field_match.py`.

## Step 6: captcha selectors and the date format in the report `[worker]`

Files: `src/invoicebot/fetchers/browser/probe_protocol.py`, `src/invoicebot/fetchers/browser/probe_form.py`,
`src/invoicebot/fetchers/browser/probe_values.py`, `tests/integration/test_browser_probe_form.py`.

- `ProbeReport` gains `captcha_image: Selector | None = None` and `captcha_input: Selector | None = None`. When the
  probe ends `captcha` with kind `image`, `read_form` sets them: the `<img>` whose `src` or `id` holds `captcha`
  (case-insensitive), and the text input next to it whose name, id or label holds `captcha`, `código` or
  `codigo`. When it cannot name both, they stay `None`. The probe still stops before typing anything into the captcha.
- Before stopping at the captcha, the probe now maps every other field (`plan_fills` without `apply_fills`), so the
  report says whether the form is complete. Read the current order in `probe_fill.py` first. If mapping needs the
  page filled, fill it and stop before submit.
- `ProbedField` gains `date_format: str | None = None`: the `strftime` format `date_text` chose for a date field.

Tests (fixture pages, docstrings start with `D219`):

| case                                                                                             | expected                                                       |
| ------------------------------------------------------------------------------------------------ | -------------------------------------------------------------- |
| a PEBSA-like form (`CaptchaImage.axd` img, an input labelled `Código`) with every field mappable | outcome `captcha`, both selectors set, every field in `fields` |
| an image captcha with no recognisable input                                                      | outcome `captcha`, `captcha_input` `None`                      |
| a reCAPTCHA iframe                                                                               | outcome `captcha`, kind as today, both selectors `None`        |
| a date field filled as `yyyy-mm-dd`                                                              | `date_format == "%Y-%m-%d"`                                    |

Test: `uv run pytest -q tests/integration/test_browser_probe_form.py`.

## Step 7: a portal entry from a probe report `[worker]`

Files: `src/invoicebot/fetchers/portal_draft.py` (new), `src/invoicebot/github/probe_text.py`,
`tests/unit/test_portal_draft.py` (new), `tests/unit/test_github_probe_text.py`.

- `draft_portal(report: ProbeReport, url: str, ruc_emisor: str) -> Portal | None` builds a `generic_form` entry:
  - key `learned-<ruc_emisor>` (a module constant prefix `LEARNED_KEY_PREFIX`);
  - `fields` in the report's order, where a text field becomes its template (`{fecha:<date_format>}` for a date), a
    select becomes `{select: ...}` and a pick becomes `{pick: option}`;
  - `tipo_labels` and `doc_adq_labels` from the fields' `labels`;
  - `submit` and `downloads` from the report;
  - `captcha` `none`, or `PortalCaptcha(image, input, solver=("user",))` when both selectors are set;
  - `status: active` and a `notes` naming D219 and the date.
    It returns `None` when the entry cannot run: no submit, a field left unmatched, a captcha other than an image
    captcha with both selectors, or `Portal` validation failing (`config/checks.py`'s rule that an active
    `generic_form` carries every field it reads). The draft must pass that same check: call it, don't copy it.
- `probe_text.py` renders its YAML draft from `draft_portal`'s `Portal` (`model_dump`, then `yaml.safe_dump`), and
  drops its own field-by-field rendering and the fixed `%d/%m/%Y`. When `draft_portal` gives `None`, it keeps today's
  partial `status: todo` text for what was found. Update its tests for the new shape and keep every case they cover.
- Check `.importlinter`: `fetchers` may import `config` and `fetchers.browser.probe_protocol`, and `github` may import
  `fetchers`. If a contract forbids it, stop and report.

Tests (docstrings start with `D219`):

| case                                                          | expected                                                       |
| ------------------------------------------------------------- | -------------------------------------------------------------- |
| an `ok` report with text, select and date (`%Y-%m-%d`) fields | a valid `Portal`, `{fecha:%Y-%m-%d}`, `tipo_labels` filled     |
| a `captcha` report with both selectors                        | `captcha` is a `PortalCaptcha` with `solver == ("user",)`      |
| a `captcha` report missing `captcha_input`                    | `None`                                                         |
| a report with a pick and a buyer pick                         | `{pick: ...}` entries, `doc_adq_labels` filled                 |
| an `unmatched_field` report                                   | `None`                                                         |
| `probe_text` on an `ok` report                                | YAML that `Portal.model_validate(yaml.safe_load(...))` accepts |

Test: `uv run pytest -q tests/unit/test_portal_draft.py tests/unit/test_github_probe_text.py`.

## Step 8: the fetcher falls back to a learned entry `[worker]`

Files: `src/invoicebot/fetchers/portal.py`, `src/invoicebot/app.py`, `src/invoicebot/cli.py`,
`tests/integration/test_fetchers_portal.py`.

- `fetchers/portal.py` defines a port `LearnedPortals(Protocol)` with one method,
  `async def portal_for(self, ruc_emisor: str) -> Portal | None`. It returns the learned entry unless that entry is
  `rejected`.
- `PortalFetcher.__init__` takes `learned: LearnedPortals` (keyword, required). `_portal_for` becomes async: when the
  directory gives `NO_PORTAL` (no store, `portal: null` or a missing key), it asks `learned`. A learned entry then
  goes through the same captcha and status checks. `MANUAL_PORTAL` stays `NO_WEBSITE` and never uses a learned entry.
  `resume` uses the same lookup, so the host check runs against the learned entry's `url`.
- The pool-backed implementation is a small class in the composition root (`app.py`, beside `PortalFetcher(`): it
  opens a connection and calls `learned_portals.get` (step 2). `fetchers` must not import `store` (`.importlinter`).
  `cli.py`'s `PortalFetcher(` passes the same class, or an empty one if the CLI has no pool there. Read it first.

Tests (docstrings start with `D219`; a fake `LearnedPortals` at the port):

| case                                                      | expected                                                                             |
| --------------------------------------------------------- | ------------------------------------------------------------------------------------ |
| no directory entry, a learned active entry                | the helper runs with the learned `Portal`                                            |
| no directory entry, the fake returns `None`               | `NO_PORTAL`, as today                                                                |
| a directory entry and a learned one                       | the directory entry is used                                                          |
| store `portal: manual`, a learned entry                   | `NO_WEBSITE`                                                                         |
| `resume` with a learned entry, action URL on another host | `TECHNICAL`                                                                          |
| a learned entry whose captcha is a `PortalCaptcha`        | the ask path runs (`CAPTCHA_ASKED` with a valid PNG fixture), as for a directory one |

Test: `uv run pytest -q tests/integration/test_fetchers_portal.py`.

## Step 9: the probe starts at once `[worker]`

Files: `src/invoicebot/pipeline/teach.py`, `src/invoicebot/pipeline/portal_probe.py`,
`tests/integration/test_pipeline_teach.py`, `tests/integration/test_pipeline_portal_probe.py`.

- `teach`: after it stores the `proposed` link, when the issuer has a waiting invoice (`newest_waiting_invoice`), it
  calls `portal_probes.start` for the link's version and enqueues `PORTAL_PROBE_STEP`, in the caller's transaction.
- `_apply_decision` on approve starts a probe only when no probe row exists for that RUC at that link version. Read
  `store/portal_probes.py` for the row's fields. Its answer is `BR-S06_approved_probe` when it started one, and
  `BR-S06_approved` otherwise.
- `portal_probe._read_target` accepts a link in state `proposed` or `approved` at the probe's version (today:
  `approved` only). A `rejected` link ends the probe as `technical`, as a moved link does today.

Tests (docstrings start with `D219`):

| case                                      | expected                                                  |
| ----------------------------------------- | --------------------------------------------------------- |
| `teach` with a waiting invoice            | a probe row at the new version and one `portal_probe` job |
| `teach` with no waiting invoice           | no probe, no job                                          |
| approve after the at-once probe           | no second job; answer `BR-S06_approved`                   |
| approve with no probe row at that version | a probe starts, as today (`BR-S06_approved_probe`)        |
| probe handler with the link `proposed`    | the probe runs                                            |
| probe handler with the link `rejected`    | ends `technical`, nothing filed                           |

Test: `uv run pytest -q tests/integration/test_pipeline_teach.py tests/integration/test_pipeline_portal_probe.py`.

## Step 10: a probe that worked saves its entry `[worker]`

Files: `src/invoicebot/pipeline/portal_probe.py`, `src/invoicebot/rules/messages_es.py`,
`tests/integration/test_pipeline_portal_probe.py`.

- In `_conclude`, when the outcome is `ok` and the files are filed (`_file`), build `draft_portal` (step 7). When it
  is not `None`, call `learned_portals.save` in the same transaction. Its state is `approved` if the link is already
  `approved`, else `worked`.
- `BR-S06_probe_filed` (in `messages_es.py`, one home for the text) gains a second line when an entry was saved:
  `Guardé cómo consultarlo; con [Aprobar] queda como el portal de la tienda.` If the link is already approved, it reads
  `Guardé cómo consultarlo: ya es el portal de la tienda.` instead. Match BR-S06's text in `specs/06` (step 1).

Tests (docstrings start with `D219`; the fake prober returns an `ok` report with matching files):

| case                                             | expected                                                      |
| ------------------------------------------------ | ------------------------------------------------------------- |
| `ok`, filed, link `proposed`                     | `learned_portals` row `worked`; text has the `[Aprobar]` line |
| `ok`, filed, link `approved`                     | row `approved`; the "ya es el portal" line                    |
| `ok` but the files do not cover the flow         | no row; message as today                                      |
| `ok` but `draft_portal` gives `None` (no submit) | no row; filed as today                                        |

Test: `uv run pytest -q tests/integration/test_pipeline_portal_probe.py`.

## Step 11: a captcha probe hands the invoice to the fetch `[worker]`

Files: `src/invoicebot/pipeline/portal_probe.py`, `src/invoicebot/pipeline/commands.py`,
`tests/integration/test_pipeline_portal_probe.py`.

- In `_conclude`, when the outcome is `captcha` and `draft_portal` gives an entry with a `PortalCaptcha`, save it as
  `trial` (or `approved` when the link is approved). Then send the invoice back through the fetch, the same way
  `/reprocesar` does: find what `commands.py` `_reprocesar` calls to move a waiting invoice to `FETCHING_DOCS` and
  enqueue its fetch, and call that. If the logic sits inline in `_reprocesar`, extract it there into one function
  both call. Do not copy it. Everything happens in the probe's transaction, with the invoice locked as `_conclude`
  locks it today.
- That fetch reaches `PortalFetcher` with the learned entry (step 8), so the 9t4 ask (BR-F18), reply and resume run
  unchanged. No admin probe message goes out in this case. The issue's draft report is queued as today.
- A `captcha` probe whose entry is `None` (reCAPTCHA, missing selectors) goes on as today (`BR-S06_probe_form`) and
  then BR-F22 (step 13).

Tests (docstrings start with `D219`):

| case                                                            | expected                                                              |
| --------------------------------------------------------------- | --------------------------------------------------------------------- |
| `captcha` report with both selectors, invoice `MANUAL_REQUIRED` | row `trial`; invoice `FETCHING_DOCS`; one fetch job; no admin message |
| the same with the invoice already `FETCHING_DOCS`               | row `trial`; one fetch job                                            |
| `captcha` report with a reCAPTCHA                               | no row; `BR-S06_probe_form` as today                                  |
| `/reprocesar` itself (existing tests)                           | still pass unchanged                                                  |

Test: `uv run pytest -q tests/integration/test_pipeline_portal_probe.py tests/integration/test_pipeline_commands.py`
(use the existing commands test file's real name).

## Step 12: a learned entry is proven and decided `[worker]`

Files: `src/invoicebot/pipeline/fetch.py`, `src/invoicebot/pipeline/teach.py`, `tests/integration/test_pipeline_fetch.py`
(use the existing fetch test file's real name), `tests/integration/test_pipeline_teach.py`.

- `fetch.py` `_record_found`: when the result's `portal_key` starts with `LEARNED_KEY_PREFIX` (step 7), call
  `learned_portals.set_state(conn, ruc, <row's version>, (TRIAL,), WORKED)` in the same transaction. Read the row
  first for its version. An `approved` row stays `approved`.
- `teach.py` `_apply_decision`: approve calls `set_state(..., link.version, (TRIAL, WORKED), APPROVED)`. A `trial`
  row is approved too, because the owner vouches for it. Reject calls
  `set_state(..., link.version, (TRIAL, WORKED, APPROVED), REJECTED)`. When the approval changed a row, its YAML
  (`probe_text`'s rendering from step 7) is added to the issue the same way `_record_hint` adds the hint. Read
  `_record_hint` first and reuse its path for putting text on the issue.

Tests (docstrings start with `D219`):

| case                                              | expected                                         |
| ------------------------------------------------- | ------------------------------------------------ |
| a found fetch through a `trial` learned entry     | row `worked`                                     |
| a found fetch through a directory entry           | no learned row touched                           |
| approve with a `worked` row at the link's version | row `approved`; the YAML is on the issue         |
| approve with a row at an older version            | row unchanged                                    |
| reject with a `worked` row                        | row `rejected`; the next fetch gives `NO_PORTAL` |

Test: `uv run pytest -q tests/integration/test_pipeline_teach.py` and the fetch test file.

## Step 13: the values to copy `[worker]`

Files: `src/invoicebot/rules/messages_es.py`, `src/invoicebot/pipeline/portal_link.py`,
`src/invoicebot/pipeline/portal_probe.py`, `tests/unit/test_portal_link.py`.

- `messages_es.py`: BR-F21 and BR-F22 texts from `specs/06` (step 1).
- `portal_link.py`: `copy_values_line(reading) -> str` renders BR-F21 from the reading. `tipo_label` is the SUNAT
  tipo's name (search `rules/` for the existing tipo names; don't add a second map). A missing value is left out
  with its separator, and with no values at all it returns `""`. Every place that adds [🔗 Abrir el portal] to a
  message (`open_portal_link`'s callers in `fetch.py`, for BR-F07 and BR-F13) appends the line. Do this with one
  helper in `portal_link.py` that returns the link and the line together, so the callers change only their call.
- `portal_probe.py`: a probe that ends without filing and without a `trial` handoff (`not_found`, `no_form`,
  `no_download`, `unmatched_field`, `login_only`, `other_host`, a reCAPTCHA `captcha`) also sends the invoice's
  sender BR-F22 with the link and the line, through the outbox as the other probe messages go. `busy` and
  `technical` do not send it. The sender's address comes from the invoice, as `_notify` in `fetch.py` gets it: search
  for the shared function.

Tests (unit for the line, docstrings start with `D219`; add the probe cases to `test_pipeline_portal_probe.py`):

| case                                                   | expected                                                              |
| ------------------------------------------------------ | --------------------------------------------------------------------- |
| a full reading (factura `F001-123`, 2026-11-20, 45.50) | `Copia estos datos: RUC … · Factura F001-123 · 20/11/2026 · S/ 45.50` |
| a reading without `total`                              | the line without `· S/ …`                                             |
| a reading with no values                               | `""`                                                                  |
| probe `not_found`                                      | the sender gets BR-F22 with the link and the line                     |
| probe `busy`                                           | no BR-F22                                                             |

Test: `uv run pytest -q tests/unit/test_portal_link.py tests/integration/test_pipeline_portal_probe.py`.

## Step 14: live check `[inline: live run against real sites]`

Files: `specs/spikes/portal-generic.md` (new).

- Run the probe helper against the real sites with no portal file in the bot's view, using the private samples
  (never committed): La Leña (`facturactiva-la-lena`, it ended `unmatched_field` at «Tipo comprobante» in 9t3),
  apisunat (rc-select, buyer fields, zipped XML) and lalucha (image captcha). Invoke it the way the integration probe
  tests do, with a `ProbeRequest` on stdin. For each site, record the outcome, the `draft_portal` entry and how it
  differs from the site's hand-written file in `config/portals/`.
- For lalucha, check that the draft's captcha selectors match the hand-written `PortalCaptcha`.
- The end-to-end chat run (teach a URL in Telegram, answer the captcha) needs the owner's Telegram. Record it as
  deferred in the spike file and mention it in the finish message. It is not a blocker.

Test: the spike file exists and names each site's outcome.

## Step 15: picks read the ARIA combobox, as the live sites need `[inline: debugging against the live DOM]`

Files: `src/invoicebot/fetchers/browser/probe_values.py`, `src/invoicebot/fetchers/browser/probe_protocol.py`,
`src/invoicebot/fetchers/browser/probe_controls.py`, `src/invoicebot/fetchers/browser/field_match.py`,
`src/invoicebot/fetchers/browser/probe_fill.py`, their tests, `specs/spikes/portal-generic.md`. (The last three were
added at run time: the live reruns found three more causes, recorded in the spike file.)

Step 14 found that La Leña and apisunat (both rc-select) stop at `unmatched_field`. Their `[role=option]` elements
are an accessibility list that holds the option values (`01`, `03`), not the labels, and only a few at a time; the
label is the option's `aria-label`. The page-wide `role=option` read also mixed two dropdowns on apisunat.

- A pick's options are read from the control itself. When the opened control has `aria-activedescendant`, step
  through it with ArrowDown and read each active option's `aria-label` (its text when there is none), until an id
  repeats or `MAX_OPTIONS`. Otherwise read the visible `role=option` texts inside the listbox the control's
  `aria-controls` names, or page-wide when it names none.
- The option template is the first candidate that matches exactly one visible element once the dropdown is open:
  `[role='option']:text-is('{label}')`, then rc-select's `[class*='-item-option'][title='{label}']`. The probe clicks
  that rendered selector, as the fetch does. `OPTION_TEMPLATE_PATTERN` accepts both.
- Rerun the step-14 script; record the new outcomes in the spike file.

Tests (docstrings start with `D219`):

| case                                                                           | expected                                                            |
| ------------------------------------------------------------------------------ | ------------------------------------------------------------------- |
| an rc-select page (codes in `role=option`, labels in `aria-label` and `title`) | Factura picked; `labels == {"01": "Factura"}`; the `title` template |
| two rc-select picks on one page (tipo, buyer type)                             | each reads only its own options                                     |
| the existing role=option and MUI pick tests                                    | pass unchanged                                                      |

Test: `uv run pytest -q tests/integration/test_browser_probe_values.py tests/unit/test_portal_draft.py`.

## Step 16: the probe learns a read-only date picker `[inline: debugging against the live DOM]`

Files: `src/invoicebot/fetchers/browser/probe_values.py`, `src/invoicebot/fetchers/browser/probe_protocol.py`,
`src/invoicebot/fetchers/portal_draft.py`, `tests/integration/test_browser_probe_values.py`,
`tests/unit/test_portal_draft.py`, `specs/spikes/portal-generic.md`.

La Leña's `#fecha` is a `readonly` Ant date picker (step 15's spike notes); typing into it times out and the probe ends
`no_download`. Its hand-written file uses `calendar: {cell: ".ant-picker-dropdown td[title='{fecha:%Y-%m-%d}']", prev:
".ant-picker-dropdown .ant-picker-header-prev-btn"}`, which `form.py` `_calendar` already performs.

- A `fecha` text field that is `readonly`: click it; when a visible calendar shows day cells whose `title` is an ISO
  date, plan a calendar fill: step back with the visible prev-month button until the invoice's cell shows, then click
  it. Reuse `form.py`'s `_calendar` logic (extract a shared function if it is private). Learn the two selectors as
  templates that `ProbedField` carries, validated by a strict pattern (R-11.12), and `draft_portal` writes a
  `CalendarField`. A read-only date with no such calendar stays `unmatched_field` as today.
- Rerun the step-14 script (`live_probe.py` in the scratchpad pattern: probe, `draft_portal`, then `PortalFetcher`
  with the learned entry) on La Leña; record the result in the spike file.

Tests (docstrings start with `D219`):

| case                                                            | expected                                                   |
| --------------------------------------------------------------- | ---------------------------------------------------------- |
| a read-only date with an Ant-like calendar (`td[title]` + prev) | the invoice's day clicked; field carries the two templates |
| the same, invoice a month back                                  | prev clicked once, then the day                            |
| a read-only date with no calendar                               | `unmatched_field` naming it                                |
| `draft_portal` with a calendar field                            | a `CalendarField` with the two templates                   |

Test: `uv run pytest -q tests/integration/test_browser_probe_values.py tests/unit/test_portal_draft.py`.
