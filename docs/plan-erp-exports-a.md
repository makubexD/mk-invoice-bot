# Plan: ERP exports, part 1: from the confirmed container to the guide (E6a `erp-exports-a`)

Spec: `specs/erp/mvp3/spec.md`, R-E1 to R-E20, §3 to §5 and E-D400 to E-D418. Lane `exports`.

## Preconditions

E5b and E5c merged to `main` (`modules/sales` and `modules/purchases` present). If not, stop and say so. `sales` stays
as other lanes leave it: rebase before Steps 3 to 5 and 18.

Rules for every step: the module's texts come only from its catalog and match §5 (R-E1); every screen respects P1 and
is tested on Telegram and WhatsApp payloads (R-Q19); store functions take the caller's connection and never commit;
every change writes an audit row. A new text takes the next free `EM-` id of its range and is added to §5; a new
decision takes the next free `E-D` id after checking `origin/main` and the open branches. Nothing here imports Gmail,
Drive or capture: only kernel ports.

Before `exports` is turned on: P1 to P3 and P5 of the spec.

## Step 1: the migration `[inline: owner rule, no worker]`

Files: `migrations/versions/<next>_exports.py`, `tests/integration/test_schema.py`.

- Plain SQL, after the head when this step runs (`uv run alembic heads`): the E6a tables of §4, `sales_quotes.held_at`,
  `agreed_version` and `versions_closed_at`, `sales_versions.frozen_at` and `discarded_at`, and the area `contenedor` added to every database CHECK that lists the areas (see how
  `recibos` was added).
- Cases: upgrade from the previous head; a second not-cancelled operation of one quotation is refused; a cancelled one
  allows another; `contenedor` is accepted as an area.
- Test: `uv run pytest -q tests/integration/test_schema.py`.

## Step 2: the area `contenedor` `[inline: access rules, judgment]`

Files: `src/invoicebot/kernel/registry.py`, `kernel/readers.py`, `kernel/texts_es.py`, `kernel/live_settings.py`, `kernel/front_door.py`, `kernel/access.py`,
`tests/integration/test_kernel_contenedor.py`,
`tests/integration/test_kernel_readers.py`, `tests/unit/test_kernel_registry.py`.

- `contenedor` ("Contenedor") is a business area: given at invite, approval and "Permisos", never in a cover, not in
  `NOTICE_AREAS`, no Menú command (R-E5). Add the settings group "Embarques".
- Find how a message or a button press is refused to a person without a module's area, and add the one seam R-E5
  needs: a module may name button ids and text ids that a holder of another area may use. Its answer is decided by the
  module for that person and record; the default is refusal.
- The refusal is in the front door; the outbox's reader rule must also let the representative receive the named `EM-`
  texts. A `contenedor`-only person is answered K-006, and K-009 never names the area.
- Cases: a named text reaches the representative and an unnamed `EM-` one does not; a `contenedor` holder gets no command and no list; an unlisted `emb_` press is refused; a cover does not pass
  the area.
- Test: `uv run pytest -q tests/integration/test_kernel_readers.py tests/unit/test_kernel_registry.py tests/integration/test_kernel_contenedor.py`.

## Step 3: `sales.api` `[inline: cross-module port]`

Files: `src/invoicebot/modules/sales/api.py`, `modules/sales/records.py`, `tests/integration/test_sales_api.py`.

- The functions of the "sales" row of the spec's changes table, as frozen dataclasses: no cost, margin or rate in any
  of them. The three buttons are built here, so `exports` never writes a `ven_` id.
- `hold`, `adopt`, `discard`, `release`, `close_versions` as in R-E20, each audited. `hold` locks the quotation and
  refuses unless it is accepted and not cancelled. `may_change` is the one answer to R-E2's Ventas actions.
- Cases: lines of a version carry no `cost_pen`; the collected amount equals the shares; `release` also clears
  `versions_closed_at`; only accepted, not cancelled quotations are listed; `hold` after "Anular" is refused; a non-creator without
  admin may not change.
- Test: `uv run pytest -q tests/integration/test_sales_api.py`.

## Step 4: money and lapse of a held quotation `[inline: money state, judgment]`

Files: `src/invoicebot/modules/sales/records.py`, `payments.py`, `summary.py`, `lapse.py`, `screens_cancel.py`,
`specs/erp/mvp2b/spec.md`, `tests/integration/test_sales_held.py`.

- While `held_at` is set, "Nueva versión" makes the draft version (numbered after the highest ever made) and the
  quotation stays `accepted`; no lapse. Totals, amount owed and payment state use `agreed_version`, never
  `current_version`. Discarding and releasing as in R-E20.
- Add one sentence to R-Q36 pointing to R-E20.
- Cases: a held quotation with a new version is still listed in Por cobrar; a draft with a higher total leaves the
  payment state unchanged; a discarded number is not reused; releasing a cancelled sale with a pending draft leaves it cancelled and the draft
  discarded; an unheld quotation behaves as before.
- Test: `uv run pytest -q tests/integration/test_sales_held.py tests/integration/test_sales_cancel.py`.

## Step 5: editing the draft of a held quotation `[inline: state rules, judgment]`

Files: `src/invoicebot/modules/sales/drafts.py`, `drive.py`, `versions.py`, `screens_card.py`, `screens_lines.py`,
`screens_send.py`, `texts_es.py`, `tests/integration/test_sales_held.py`.

- Read every place that tests `state == 'draft'` before changing one: the edit screens, the file and the PDF follow the
  draft version, not the quotation's state, only when held.
- A frozen version is never edited and its PDF never replaced. With `versions_closed_at`: VE-098. Any send path to the
  customer built by then keeps the state `accepted`.
- Cases: the draft's lines edit and its PDF is made; closed versions answer VE-098 from the card and from a stale
  press; a frozen version refuses edits; a discarded version is not listed, copied or offered.
- Test: `uv run pytest -q tests/integration/test_sales_held.py tests/integration/test_sales_card.py`.

## Step 6: the empty module `[inline: wiring]`

Files: `src/invoicebot/modules/exports/__init__.py`, `module.py`, `settings.py`, `texts_es.py`, `ids.py`,
`modules/__init__.py`, `erp_seams.py`, `kernel/readers.py`, `.importlinter`, `config/erp.example.yaml`,
`tests/unit/test_text_samples.py`, `tests/unit/test_admin_setting_ids.py`, `tests/unit/test_app_erp.py`.

- Manifest with area `embarques`, command `/embarques`, prefix `emb_`, the settings of §3 (all but
  `forwarder_emails`) and the whole E6a part of §5. `ModuleOff` without Drive or `sales`.
- `.importlinter`: the "import rules" row of the changes table.
- Cases: the app starts with the module off and on; every text id of §5 for E6a is in the catalog; labels are at most
  20 characters.
- Test: `uv run pytest -q tests/unit/test_text_samples.py tests/unit/test_admin_setting_ids.py tests/unit/test_app_erp.py && uv run lint-imports`.

## Step 7: what `embarques` may see in the catalog `[inline: access rules]`

Files: `modules/catalog/rights.py`, `modules/catalog/api.py`, `tests/integration/test_catalog_api_exports.py`.

- `embarques` views customers, suppliers, contacts, branches and products; not prices, bank accounts or payees. Add
  to `catalog.api` only the reads R-E6 and R-E24 need and it lacks (a customer's tax id and address, a branch's
  services and anexo code).
- Cases: each read allowed; a price read and a bank read denied.
- Test: `uv run pytest -q tests/integration/test_catalog_api_exports.py`.

## Step 8: the records `[inline: schema owner, judgment]`

Files: `modules/exports/records.py`, `rights.py`, `audit.py`, `tests/integration/test_exports_records.py`.

- The operation, its unit, files and remembered values; rights of R-E2.
- Cases: R-E3 (one live operation per quotation); a non-admin cannot confirm or cancel.
- Test: `uv run pytest -q tests/integration/test_exports_records.py`.

## Step 9: the gate `[inline: state and notices]`

Files: `modules/exports/gate.py`, `screens_gate.py`, `handler.py`, `module.py`,
`tests/integration/exports_chat.py`, `tests/integration/test_exports_gate.py`.

- The periodic task of R-E4 (every 5 minutes, quotations of the last 7 days), EM-002, the admin's confirmation, "Aún no", `hold`, first wins
  (`sales.api.hold` locks the quotation).
- Cases: asked once across two runs; two confirmations make one operation and the second gets EM-004; a cancelled
  quotation is never asked, nor one accepted 8 days ago; "Anular" in Ventas racing a confirmation leaves no operation.
- Test: `uv run pytest -q tests/integration/test_exports_gate.py`.

## Step 10: the customer's representative `[inline: access rules, outside user]`

Files: `modules/exports/gate.py`, `screens_gate.py`, `module.py`, `tests/integration/test_exports_representative.py`.

- "Quién confirma" (EM-006) and EM-003 to EM-005, EM-007 through Step 2's seam.
- Cases: EM-006 never offers the owner or a config admin; the representative of Cliente Uno cannot confirm another customer's quotation with a forged button id;
  EM-003 holds no cost or margin; removing the area stops the press; a WhatsApp representative outside the window is
  held as any message (R-Q8).
- Test: `uv run pytest -q tests/integration/test_exports_representative.py`.

## Step 11: where it loads `[inline: screens]`

Files: `modules/exports/screens_place.py`, `handler.py`, `tests/integration/test_exports_place.py`.

- R-E6: EM-008 (branches as a list, last used first, "Va al puerto"), EM-009, EM-010.
- Cases: a branch with no anexo code, and one whose code is not in `company_anexos`, get EM-009; "Va al puerto" asks
  no contact; more than 9 branches fit P1.
- Test: `uv run pytest -q tests/integration/test_exports_place.py`.

## Step 12: the list and the card `[inline: screens, judgment]`

Files: `modules/exports/screens_home.py`, `screens_card.py`, `steps.py`, `handler.py`,
`tests/unit/test_exports_steps.py`, `tests/integration/test_exports_card.py`.

- `steps.py` is the one pure function that, from an operation, says each step's mark and the next step; the list, the
  card and the reminders use it.
  With "Va al puerto" there is no guide step.
- R-E7 and R-E8, with "Anular embarque" (`release`).
- Cases: unit tests for each next step in order; the collected line only for the admin; a cancelled sale shows EM-033
  and offers only "Anular embarque"; rows fit P1; 20 operations page with "Ver más"; "Usar v{n}"
  never takes the next step from a person who may not change the quotation; "Cambiar
  proforma" is absent for a person who may not change the quotation.
- Test: `uv run pytest -q tests/unit/test_exports_steps.py tests/integration/test_exports_card.py`.

## Step 13: booking, loading data and the notice `[inline: screens, dates]`

Files: `modules/exports/screens_load.py`, `handler.py`, `tests/integration/test_exports_load.py`.

- R-E11 and R-E12; "Cambiar carga".
- Cases: `31/02` is refused (EM-066); a date earlier in the year than today by over 6 months means next year; a changed
  hour offers the notice again; the contact and container type can be changed; no notice for "Va al puerto".
- Test: `uv run pytest -q tests/integration/test_exports_load.py`.

## Step 14: files by hand `[inline: untrusted files]`

Files: `modules/exports/drive.py`, `screens_files.py`, `handler.py`, `module.py`,
`tests/integration/test_exports_files.py`.

- R-E9 and R-E10 with `FileSteps` and `Media.read`; type and size are checked before reading; names are built by the
  bot, never taken from the sender.
- Cases: the three folders are created once; a second booking is `_2`; a Drive failure answers EM-064 and records
  nothing; a file with no step open is handled as before for the owner and for a team member.
- Test: `uv run pytest -q tests/integration/test_exports_files.py`.

## Step 15: unit data `[inline: untrusted text, parser]`

Files: `modules/exports/unit.py`, `screens_unit.py`, `handler.py`, `tests/unit/test_exports_unit.py`,
`tests/integration/test_exports_unit_chat.py`.

- A pure parser of `Label: value` lines with the synonyms of R-E13's fields, capped in length; R-E13 and R-E14.
- Cases: a full block; unknown lines ignored; a bad container, RUC or plate is missing; a repeated label keeps the
  last; a remembered MTC, TUC and DNI fill themselves.
- Test: `uv run pytest -q tests/unit/test_exports_unit.py tests/integration/test_exports_unit_chat.py`.

## Step 16: the guide `[inline: document checks, judgment]`

Files: `modules/exports/checks.py`, `screens_guide.py`, `handler.py`, `tests/unit/test_exports_checks.py`,
`tests/integration/test_exports_guide.py`.

- `checks.py` is the pure `✓ ✗ ?` comparison of R-E16, used by every later document. R-E15 and R-E17.
- Cases: spaces and hyphens ignored; a different container is `✗` with what was found; no container-shaped text is
  `?`; two containers in the text where one is expected is `✓`; "Vale la guía" changes the value and audits; an empty
  read of a photo is all `?` and still files.
- Test: `uv run pytest -q tests/unit/test_exports_checks.py tests/integration/test_exports_guide.py`.

## Step 17: loading reminders `[inline: time rules, judgment]`

Files: `modules/exports/reminders.py`, `screens_card.py`, `module.py`, `tests/unit/test_exports_reminder_times.py`,
`tests/integration/test_exports_reminders.py`.

- R-E18 and R-E19, §4's sweep. The next time is a pure function of now, the window and the interval; the sweep is
  shared by the reminder kinds of E6b.
- Cases: 19:00 then 20:00; 22:30 then 07:00; the days after loading only 07:00; "Posponer 2 h"; five hours down sends one; two sweeps at once send one;
  the guide filed, "Ya la hice en SOL" or a cancelled sale stops them; the new load owner gets the next one.
- Test: `uv run pytest -q tests/unit/test_exports_reminder_times.py tests/integration/test_exports_reminders.py`.

## Step 18: a new proforma version `[inline: cross-module state]`

Files: `modules/exports/screens_version.py`, `screens_card.py`, `handler.py`,
`tests/integration/test_exports_version.py`.

- R-E20's operation side: EM-030 to EM-032, "Usar" in place of the next step, "Descartar versión"; the packing list and invoice effects come with E6b.
- Cases: a newer version without a PDF is not offered; EM-031 lists added, removed and changed lines; adopting twice is
  harmless; discarding leaves the agreed version and the next draft takes a new number; cancelling with a pending draft leaves the
  quotation a "Borrador"; an adopted version cannot be edited in Ventas; on and after loading day it is still allowed.
- Found in Step 5: a held draft can be edited after its PDF was made. Offer and adopt only a version whose PDF is not
  older than its last change; this adds the sales files it needs to this step.
- Test: `uv run pytest -q tests/integration/test_exports_version.py`.

## Step 19: both channels, docs and finish `[inline: finish]`

Files: `tests/integration/test_exports_flow.py`, `docs/architecture.md`, `docs/runbook.md`, `docs/plan-erp.md`.

- One flow on both channels: accepted quotation, confirm, place, booking, unit, guide filed.
- Runbook: enabling `exports`, the area `contenedor`, anexo codes.
- Full gate of `CLAUDE.md`, then `py-code-reviewer` and `py-security-auditor` on the whole diff (R-E5, uploaded files,
  pasted text).
- Test: `uv run pytest -q tests/integration/test_exports_flow.py`.

## Step 20: who sees the amount collected `[inline: owner decision added at the finish]`

Files: `modules/exports/settings.py`, `module.py`, `rights.py`, `screens_card.py`, `texts_es.py`,
`tests/integration/test_exports_card.py`.

- E-D419 (owner, 2026-12-08): the setting `exports.collected_visible_to`, `admin` (default) or `embarques`, edited in
  /admin "Ajustes" (label EM-525, choices EM-526 and EM-527). Nothing about who sees it stays fixed in code.
- Cases: by default a person with only `embarques` sees no amount and the admin does; set to `embarques`, both see it;
  the choice made in Ajustes applies without a restart.
- Test: `uv run pytest -q tests/integration/test_exports_card.py`.
