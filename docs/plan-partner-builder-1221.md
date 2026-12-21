# Plan: partner desk build 2 of 3, quotation builder and owner approval

Brief `1221-1046-bank-1221-1610-partner-2-builder-approval`. Spec `specs/erp/partner/spec.md` (R-PD4 to R-PD10, R-PD13),
texts `docs/mockups-partner-desk.md` (PD-020 to PD-048). Build 1 (colaborador area, #664) is on main. Out of scope
(build 3): the Gmail thread draft, the hand-edit drop of R-PD10, incoming partner mail.

Own tests plus ruff, mypy, lint-imports only. Every step: failing tests first, then the change.

Design decisions (settled here, noted in the PR):

- **Gate by data, not by Protocol.** Spec R-PD13 says the partner module registers the gate through a `Protocol`. The
  only thing the gate needs is `sales_quotes.operation_id IS NOT NULL`, which sales can read itself; it then holds with
  the module off with no registration. So `sales` owns the gate (`sales/approval.py`), and `partner` calls
  `sales.api`. `sales` never imports `partner`.
- **Existing quotations are untouched (E-D791).** The gate and the edit lock apply only to a quotation with an
  `operation_id`; the owner's own quotations keep R-Q32.
- **Printed method and rate** go into the `TERMS` range of the proforma sheet, as a last line, because the sheet
  template (outside the repo) has no range for them. Mark it `shortcut:` in the code; it is a PR note for the owner.
- A collaborator's quotation is in USD (`currency='USD'`); the supplier cost is `sales_lines.cost_pen`; the unit price
  is `sales_lines.price` (USD).
- Owner approval screens follow the owner-screen pattern of build 1 (`screens_owner.py`, `owner_table`, the admin
  prefix), because the owner does not hold `colaborador`.

## Step 1: Migration 0085, approval columns `[worker]`

Files: `migrations/versions/0085_partner_approval.py` (new), the existing schema test that lists the partner tables
(`grep -l partner_operations tests/integration`).

Expand only, `op.execute`, revision `0085`, down `0084`. `sales_versions`: `state text NOT NULL DEFAULT 'draft' CHECK
(state IN ('draft','pending_approval','approved','rejected'))`, `markup_method text CHECK (markup_method IN
('per_line','on_total'))`, `markup_pct numeric(5,1) CHECK (markup_pct >= 0 AND markup_pct <= 99.9)`, `rate_date date`,
`rate_source text CHECK (rate_source IN ('sunat','typed'))`, `approved_by text`, `approved_at timestamptz`,
`returned_note text`. `sales_lines`: `markup_pct numeric(5,1)` with the same range check, `cost_old boolean NOT NULL
DEFAULT false` (the line keeps a copied cost, "costo anterior", R-PD5).
Test (extend the schema test): the columns exist with those names and checks; inserting `state='bogus'`,
`markup_pct=100` and `rate_source='x'` each fails.
Test: `uv run pytest -q tests/integration/test_partner_schema.py` (the file found above).

## Step 2: Margin figures `[worker]`

Files: `src/invoicebot/modules/partner/margin.py` (new), `tests/unit/test_partner_margin.py` (new).

Pure functions on `Decimal`, no I/O. `parse_markup(text: str) -> Decimal | None`: strip, accept `,` or `.` as the
separator, at most one decimal, value 0 to 99.9 inclusive; anything else (`-1`, `100`, `abc`, `12,55`, empty) is
`None`. `unit_price_usd(cost_pen, markup_pct, rate) -> Decimal` = `round(cost_pen * (1 + markup_pct/100) / rate, 2)`,
`ROUND_HALF_UP`. `line_total(quantity, unit_price) -> Decimal` (2 decimals, half-up). `quote_total(line_totals) ->
Decimal` is the plain sum of the line totals.
Tests (docstring starts `R-PD6` / `R-PD7`): parse `12`, `12,5`, `12.5`, `0`, `99.9` valid with values 12, 12.5, 12.5,
0, 99.9; `-1`, `100`, `abc` give None. cost 3100, 15, rate 3.75, quantity 3: unit 950.67, line 2852.01. A case where
the sum of two rounded lines differs from rounding the sum of the unrounded amounts: pick cost 10.00 PEN, markup 0,
rate 3.00 (unit 3.33), quantity 1, twice: total 6.66, not round(6.666..) = 6.67; the sum of lines wins.
Test: `uv run pytest -q tests/unit/test_partner_margin.py`.

## Step 3: Approval state in sales `[worker]`

Files: `src/invoicebot/modules/sales/approval.py` (new), `src/invoicebot/modules/sales/api.py`,
`tests/integration/test_sales_approval.py` (new).

Add to `approval.py` (SQL on the caller's connection, never commit, time from `now()`):
`set_operation(conn, quote_id, operation_id)`; `guarded(conn, quote_id) -> bool` (quote has an `operation_id`);
`move(conn, version_id, from_state, to_state) -> bool` (one `UPDATE ... WHERE id=%s AND state=%s`, True only when a
row changed: this is what makes a stale or double tap do nothing); `approve(conn, version_id, *, by, rate,
rate_date, rate_source, prices: Sequence[tuple[int, Decimal]], total) -> bool` (moves `pending_approval` to
`approved`, writes `rate`, `rate_date`, `rate_source`, `approved_by`, `approved_at=now()`, line prices and `total`,
in that one statement group; False when the version was not pending); `return_to_draft(conn, version_id, note) ->
bool`; `reject(conn, version_id, quote_id) -> bool` (version to `rejected`, quote to `cancelled`, only from
`pending_approval`); `rate_line(rate_source, markup_text, rate, rate_date) -> str` building the printed wording from
sales texts: "Margen aplicado: {method}", "T.C. venta SUNAT {rate} del {date}" for `sunat`, "T.C. aplicado {rate} del
{date}" for `typed` (register the two wordings as new `VE-` texts in `texts_es.py`, next free ids; rate `3,7500`
Spanish format, date `21/12/2026`). Export these in `api.py`. Do not call `partner` from sales.
Tests (`R-PD8`): move from pending to approved changes a row once, a second call returns False; `approve` on a draft
or approved version returns False and changes nothing; approve stores rate, date, source `sunat`, approved_by,
prices and total; `reject` cancels the quote; `return_to_draft` stores the note and sets `draft`; `rate_line` for a
`sunat` and a `typed` rate gives the two wordings and never contains `PEN`, `S/` or the word `costo`.
Test: `uv run pytest -q tests/integration/test_sales_approval.py`.

## Step 4: `Enviar` gate and card `[worker]`

Files: `src/invoicebot/modules/sales/send.py`, `src/invoicebot/modules/sales/screens_send.py`,
`src/invoicebot/modules/sales/texts_es.py`, `tests/integration/test_sales_send_gate.py` (new).

In `send.py` `_send`, right after `screens_send.blocked(...)`: if `approval.guarded(conn, quote.id)` and the current
version's state is not `approved`, answer a new text `VE-` (next free id, "Esta cotización necesita la aprobación del
dueño antes de enviarse.") and return; nothing is claimed, no mail record is stamped. The gate holds for every caller
(owner, admin, any person) and for the "Enviar así" re-press (same screen). In `screens_send._card`, do not add the
`send` button for a guarded quotation whose version is not `approved`. Never offer "Enviar así" (R-Q31) for a guarded
quotation: leave the hand-edit path alone for now (build 3 drops approval).
Tests (`R-PD10`): a guarded draft, pending and rejected quotation: pressing `send` sends nothing and replies the new
text; an approved guarded one passes the gate (use the existing send test's fakes); an unguarded quotation (no
`operation_id`) sends exactly as before; the card of an unapproved guarded quotation has no `send` button.
Test: `uv run pytest -q tests/integration/test_sales_send_gate.py tests/integration/test_sales_send.py` (second file:
whatever the existing send test is called, `ls tests/integration | grep sales_send`).

## Step 5: Edit lock while pending, approved or rejected `[worker]`

Files: `src/invoicebot/modules/sales/drafts.py`, `src/invoicebot/modules/sales/records.py` (the version copy SQL only),
`src/invoicebot/modules/sales/texts_es.py` and `specs/erp/mvp2b/spec.md` (one new VE text and its row),
`tests/integration/test_sales_edit_lock.py` (new).

Do NOT change `records.EDITABLE` or `records.editable`: `drive._bring_up_to_date` needs them true for an approved
version at send time. Instead `drafts.draft` (the entry every sales edit screen uses) refuses, after its existing
checks, a guarded quotation whose current version state is `pending_approval`, `approved` or `rejected`
(`approval.guarded`, `approval.current_state`): reply the new text and return None. `_NEW_VERSION_SQL` also copies
`markup_method` and `markup_pct`, `_COPY_LINES_SQL` copies `markup_pct` and `cost_old`; the new version's `state`
is the default `draft` (the approval fields stay NULL, and its `rate` is overwritten by the next approval, E-D792).
Known gap (PR note): a change to an approved, unsent quotation has no screen yet (`newver` is for sent quotations).
Tests (`R-PD4`, `R-PD8`): editing a pending, an approved and a rejected guarded quotation is refused with the text and
nothing changes; a draft guarded one and an unguarded one in every state are editable as before; `new_version` of a
guarded version copies the markup fields and leaves `state='draft'`, `approved_by` NULL.
Test: `uv run pytest -q tests/integration/test_sales_edit_lock.py tests/integration/test_sales_versions.py tests/unit/test_sales_texts.py`.

## Step 6: Partner texts PD-020 to PD-048 `[inline: user-facing copy]`

Files: `src/invoicebot/modules/partner/texts_es.py`.

I write the texts from `docs/mockups-partner-desk.md` (PD-020 to PD-048, ids as constants, `{placeholders}` as in the
mock-ups) plus the ones the mock-ups lack: PD-023 (blank: "Escribe una línea: descripción; cantidad; costo en S/.
Ejemplo: Mantel ejemplo; 3; 3100"), PD-024 (line added, "Otra línea o [Listo]"), PD-025 (bad line, write again),
PD-026 ("costo anterior" marker in the copy summary), PD-027 (no past quotations / no supplier quotes yet), PD-049
(the quotation is already decided, stale tap), PD-028 (nothing to submit: no lines or no margin chosen). Register all in `PARTNER` so they are editable in /admin. Button
labels live with their text as in build 1. Kernel texts cannot hold literal braces other than placeholders.
Test: `uv run pytest -q tests/unit/test_partner_texts.py tests/unit/test_texts_catalog.py` (whichever catalog tests
exist, `ls tests/unit | grep -i text`).

## Step 7: Partner seams and the `sales` api surface `[worker]`

Files: `src/invoicebot/modules/partner/module.py`, `src/invoicebot/modules/partner/screens.py`,
`src/invoicebot/modules/sales/api.py`, `tests/integration/test_partner_seams.py` (new).

`partner.build` currently ignores `deps`. Add `Seams` (frozen dataclass: `sunat: SunatPort`, the series for quotation
numbers used by `sales`, as `sales.module` builds it) to `partner`, pass it as the `ScreenTable` seams (change
`ScreenTable[None]` to `ScreenTable[Seams]` and the dispatch), and keep the module off by default. Add to
`sales/api.py`: `start_quote(conn, by_person, now, seams_series, *, customer_id, operation_id, lines) -> Quote` that
creates a USD quotation with `records.create_quote`, stamps `operation_id` through `approval.set_operation`, stores
the lines with `records.replace_lines` (text, quantity, `cost_pen`, `cost_old`, no price) and returns the quote;
`quote_lines(conn, quote_id)`; `set_markup(conn, version_id, method, pct, line_pcts)`. First check that `records.line_amount` and `total_of` accept `price=None` (a line with no price yet); if not,
stop and report. Find how `screens_new.py`
obtains the series for `create_quote` and reuse the same object; do not duplicate the numbering. No import of
`partner` from `sales`.
Tests: building the module with a fake `deps` gives `Seams` with the fake sunat; `start_quote` makes a USD quote with
`operation_id` set, version 1 in `draft`, lines with cost and no price, number from the shared series.
Test: `uv run pytest -q tests/integration/test_partner_seams.py tests/integration/test_partner_owner.py`.

## Step 8: Start screen, blank source `[worker]`

Files: `src/invoicebot/modules/partner/screens_build.py` (new, registered like `screens.py`),
`src/invoicebot/modules/partner/screens.py` (import and the `Nueva cotización` button), `src/invoicebot/modules/partner/store.py`
(only a read: the company's customers and operations), `tests/integration/test_partner_build.py` (new).

`Nueva cotización` (button on PD-010) asks which operation (the company's operations, PD-011 style, paged like build
1; with one operation it is chosen for them), then PD-020 with `Copiar una anterior` first, `En blanco`, `Desde la
cotización del proveedor`. `En blanco` sets a focus step: each typed message `descripción; cantidad; costo` becomes a
line (quantity > 0, cost >= 0, `,` or `.` decimals; else PD-025), PD-024 after each, button `Listo` goes to markup
(step 9). Every press and step checks `company_of` and `operation_in_company` (stale tap on a foreign operation:
PD-070, nothing created). The quotation is created at the first valid line with `sales.api.start_quote`, not before.
Tests (`R-PD2`, `R-PD5`): blank start creates a quotation with `operation_id`, `created_by` the collaborator, lines with
costs; a bad line answers PD-025 and creates nothing; a foreign operation id answers PD-070; nothing is created when
the collaborator stops after PD-020.
Test: `uv run pytest -q tests/integration/test_partner_build.py`.

## Step 9: Copy a past quotation `[worker]`

Files: `src/invoicebot/modules/partner/screens_build.py`, `src/invoicebot/modules/sales/api.py`,
`tests/integration/test_partner_build_copy.py` (new).

`Copiar una anterior` lists the company's past quotations (those of its operations, newest first, five to a page,
PD-021; none: PD-027). Picking one copies each line's description and quantity, re-reads the cost by R-Q26 (confirmed
price, else latest catalog price: reuse the function `sales.pricing.line_cost` through a new `sales.api.reread_cost`)
and where none is found keeps the copied cost and sets `cost_old=true`. The old markup and rate are never copied.
Then goes to markup (step 10). Stale pick of another company's quotation: PD-070.
Tests (`R-PD5`): copy keeps text and quantity; a product with a newer catalog cost takes the new cost; a line with no
cost source keeps the old cost and is marked; old `markup_pct` and `rate` are not on the new quotation; another
company's quotation is not listed and its id answers PD-070.
Test: `uv run pytest -q tests/integration/test_partner_build_copy.py`.

## Step 10: Supplier quote source `[inline: no data model to read]`

`purchases.api.costs(conn, number, igv_pct)` is keyed by a sale quotation number (purchase requests made for a sale),
not by an operation, and there is no list of supplier quotes received per operation. Building PD-022 would mean
inventing a purchases listing, which the plan forbids. The `Desde el proveedor` button stays on its PD-027 reply and the
gap goes in the PR as an owner and spec question (what is "the supplier quote received for the operation"?). No code.

## Step 11: Markup screens and preview `[worker]`

Files: `src/invoicebot/modules/partner/screens_markup.py` (new), `src/invoicebot/modules/partner/screens_build.py` (the
hand-off to it), `tests/integration/test_partner_markup.py` (new).

PD-030 asks `Por producto` or `Sobre el total`. On the total: PD-031 asks one %, parsed by `margin.parse_markup`;
bad input answers PD-034 and keeps the step. Per product: PD-032 one line at a time. Then PD-033, the preview:
`exchange_rate(today)` through `Seams.sunat` marks the total "estimado hoy"; `SunatUnavailable` answers PD-046 without
the buttons that need the rate (`Reintentar`, `Escribir T.C.` as at approval). Buttons `Cambiar margen`, `Ver PDF de
prueba` (renders nothing new: leave the button to open the existing preview if `sales` has one, else omit it and say
so in the PR), `Enviar al dueño`. Store the markup with `sales.api.set_markup`; prices are computed only at approval,
the preview total is computed in memory with `margin.py`. No price is stored in the preview.
Tests (`R-PD6`, `R-PD7`): valid and invalid inputs on both methods (PD-034 keeps the step); per-line walk of 3 lines;
the preview total equals the sum of the rounded line totals at the fake rate; `SunatUnavailable` gives PD-046.
Test: `uv run pytest -q tests/integration/test_partner_markup.py`.

## Step 12: Owner routing: readers and the shared prefix `[worker]`

Files: `src/invoicebot/modules/partner/ids.py`, `src/invoicebot/modules/admin/handler.py`, `src/invoicebot/kernel/readers.py`,
`tests/unit/test_kernel_readers_partner.py`.

The owner does not hold `colaborador`, so a notice from the partner module with `pd_` buttons would not be pressable
by them. Owner presses go through the admin-hosted owner table (`partner_api.owner_table(prefix)`, handler.py
`PARTNER_OWNER_PREFIX`). Put the prefix in `partner/ids.py` as `OWNER_PREFIX = "ad_pco_"` (same value as today) and
make `admin/handler.py` use it instead of its own literal; the module that sends the owner's notice then builds its
buttons with `ids.OWNER_PREFIX` (no import of admin from partner). In `readers.py`: owner-bound texts PD-035, PD-036,
PD-041, PD-042, PD-044 join `PARTNER_OWNER_TEXTS` (readable with `admin`); PD-046 and PD-049 go to both the
collaborator and the owner: add `PARTNER_SHARED_TEXTS = {"PD-046","PD-049"}`, readable by `admin` or by the prefix area
like `PARTNER_REFUSAL`.
Tests (real `Reader`, no outbox fake): the owner (`admin`) may read PD-035, PD-036, PD-041, PD-042, PD-044, PD-046, PD-049;
a reader holding only `colaborador` may not read PD-041, PD-042, PD-044, PD-035 but reads PD-046, PD-049, PD-040, PD-043,
PD-045, PD-047; `ids.OWNER_PREFIX == admin.handler.PARTNER_OWNER_PREFIX`.
Test: `uv run pytest -q tests/unit/test_kernel_readers_partner.py tests/integration/test_admin_partner.py`.

## Step 13: Submit to the owner `[worker]`

Files: `src/invoicebot/modules/partner/screens_markup.py`, `src/invoicebot/modules/partner/screens_owner.py` (the
`detail` owner screen only), `src/invoicebot/modules/partner/store.py`, `tests/integration/test_partner_submit.py` (new).

The preview gets the button `Enviar al dueño` (screen `submit`, carries the quotation id). It checks company and
`quote_in_company`, refuses with PD-028 when there are no lines or no markup method, then `approval.move(version,
'draft', 'pending_approval')` (False: PD-049, nothing sent), replies PD-040 and notifies the owner with
`ctx.notify(owner_profile, PD-041, buttons=...)`: `Ver detalle`, `Aprobar`, `Devolver con nota`, `Rechazar`, built with
`ids.OWNER_PREFIX` and the version id. Who is the owner: the person with the `owner` role (find the lookup the admin
module or sales notices use; if none exists in partner/store.py add one over `k_people`). `Ver detalle` (owner table)
lists the lines (text, quantity, PEN cost, markup %). A double tap of `Enviar al dueño` submits once and notifies once.
Tests (`R-PD4`): submit locks the version (a later edit answers VE-545); the owner gets exactly one PD-041 whose buttons
start with `ad_pco_`; a second tap sends nothing and replies PD-049; no lines: PD-028; a collaborator pressing an owner
button gets PD-070 and nothing changes.
Test: `uv run pytest -q tests/integration/test_partner_submit.py`.

## Step 14: Owner Aprobar, Devolver, Rechazar `[worker:high: reasoning: stale and double taps, SunatUnavailable path and the typed-rate bounds interact]`

Files: `src/invoicebot/modules/partner/screens_owner.py`, `src/invoicebot/modules/partner/approve.py` (new),
`src/invoicebot/modules/admin/handler.py` (only to pass the extra seam into `OwnerSeams`),
`tests/integration/test_partner_approve.py` (new).

The approval screens are registered on the owner table (`approve`, `return`, `reject`, and the steps for the note and the
typed rate), so they run under the admin dispatch for the owner, never the collaborator's `pd_` table. `OwnerSeams` gets
the SUNAT rate reader and the clock needed (`exchange_rate`). Owner-only as R-PD8 says (the admin host already limits the
screens to the owner or a config admin; add an explicit owner-role check: config admins get PD-070, and whether admins
should approve is a PR question, not built here). `Aprobar <version id>`: read `exchange_rate(today)` once in the
after-commit path (no network call inside a transaction that holds the version row), then in a short transaction compute
every unit price with `margin.py` (cost, the line's or the version's markup), then `sales.api.approve(...)` with
`rate_source='sunat'`; True: PD-042 to the owner, PD-043 to the collaborator who created it (`created_by`); False (not
pending): PD-049, nothing changes. `SunatUnavailable`: nothing is approved, PD-046 with `Reintentar` and `Escribir T.C.`
(PD-035 asks; `0 < rate < 1000` else PD-036; stored `rate_source='typed'`, date today). `Devolver con nota`: PD-044 asks the
note (1 to 300 characters), `return_to_draft`, PD-045 to the collaborator with `Abrir {number}`. `Rechazar`: `reject`,
PD-047 to the collaborator. The version id on every button makes a stale or repeated tap a no-op.
Tests (`R-PD8`, `R-PD4`): approve freezes rate, date, source `sunat`, approver and prices; double `Aprobar` approves once
and the second answers PD-049; `Aprobar` after `Devolver` and after `Rechazar` changes nothing; `Devolver con nota` gives
a draft with the note and notifies the collaborator once; `SunatUnavailable` approves nothing and offers both buttons; a
typed rate 3.8 is accepted and stored `typed`; 0, 1000 and `abc` are refused; a collaborator pressing each owner button
(through the `pd_` table or the admin prefix) gets PD-070.
Test: `uv run pytest -q tests/integration/test_partner_approve.py tests/integration/test_admin_partner.py`.

## Step 15: Mis cotizaciones and opening a returned draft `[worker]`

Files: `src/invoicebot/modules/partner/screens_build.py` (the list), `src/invoicebot/modules/partner/screens_markup.py`
(re-entry), `tests/integration/test_partner_mine.py` (new).

`Mis cotizaciones` lists the company's quotations (number, customer, state in words, total), five to a page, `Volver`;
opening one shows a card: a `draft` (also returned, with the note) goes back to the markup step, `pending_approval`
and `approved` show only "espera la aprobación" / "aprobada" with no edit button; `rejected` shows it was rejected.
Only the company's quotations are listed or openable (stale tap on another company's: PD-070).
Tests (`R-PD2`, `R-PD4`): list scope by company; open a returned draft reaches the markup step with the note; open a
pending one offers no edit; a foreign id answers PD-070.
Test: `uv run pytest -q tests/integration/test_partner_mine.py`.

## Step 16: The proforma prints method and rate `[worker]`

Files: `src/invoicebot/modules/sales/proforma.py`, `src/invoicebot/modules/sales/drive.py` (only if it builds the
`TERMS` text), `tests/unit/test_sales_proforma_partner.py` (new).

When the version is guarded (quotation has `operation_id`) and `approved`, the `TERMS` range text gets a final line
from `approval.rate_line(...)`: the method and the %, the rate, its date (`sunat` or `typed` wording). Never any PEN
amount or supplier cost; the lines carry the USD prices. The digest of the written terms includes that line so the
R-Q31 check still compares what was written. Mark the choice `shortcut: the sheet template has no range for it`.
The read-back of a hand-edited sheet (`proforma.hand_edit` / `_take`) strips that trailing line before it stores the
terms, so the next write does not append a second one.
Tests (`R-PD9`): a write, read-back and write again leaves exactly one rate line; the terms text of a `sunat` version ends with "T.C. venta SUNAT 3,7500 del 21/12/2026"; of a `typed`
one with "T.C. aplicado ..."; neither contains `S/`, `PEN` or the cost digits; an unguarded quotation's terms are
unchanged byte for byte.
Test: `uv run pytest -q tests/unit/test_sales_proforma_partner.py tests/unit/test_sales_proforma.py`.

## Step 17: Module off keeps the gate, end to end `[worker]`

Files: `tests/integration/test_partner_flow.py` (new).

One scenario test with fakes (fake sunat, fake send): the owner assigns an operation, the collaborator starts blank,
adds two lines, picks `Sobre el total` 12, submits, the owner approves; the figures follow R-PD7; the owner actually receives PD-041 and PD-042 through the real `Reader`; `Enviar` by the
owner works; the same quotation, when the `partner` module is disabled, still refuses `Enviar` before approval
(`R-PD13`) and a collaborator pressing `Enviar` gets nothing sent (`R-PD4`).
Test: `uv run pytest -q tests/integration/test_partner_flow.py`.

## Step 18: A hand edit drops the approval (R-PD10) `[worker]`

Files: `src/invoicebot/modules/sales/send.py`, `src/invoicebot/modules/sales/approval.py`,
`src/invoicebot/modules/partner/screens_owner.py`, `tests/integration/test_partner_hand_edit.py` (new).

Brief 3 does not cover this, so it is built here. In `send._show_edit` / the `_take` path, for a guarded quotation:
the approved version is not sent. The file's edits go into a new version (as `new_version` does) set to
`pending_approval` with no rate and no approver, the owner gets PD-041 again, and the VE-040 "Enviar así" button is
not offered (R-Q31 / R-PD10). The claim is released and nothing leaves. Unguarded quotations keep VE-040 as before.
Tests (`R-PD10`): hand edit of the sheet after approval: no mail, a new version in `pending_approval` holding the
edited lines, the old one stays `approved`, one PD-041 to the owner, no "Enviar así"; an unguarded quotation still
shows VE-040.
Test: `uv run pytest -q tests/integration/test_partner_hand_edit.py tests/integration/test_sales_send.py`.

## Step 19: Spec and mock-up notes `[worker]`

Files: `specs/erp/partner/spec.md`, `docs/mockups-partner-desk.md`.

Amend R-PD13 (gate by data in `sales`, no Protocol), R-PD9 (method and rate line in the terms range of the
proforma), amend R-PD10 (the hand-edit drop is built in this PR), add decision `E-D796` "the collaborator's chat notice on `Devolver con nota`" (answer 3, pending the
owner) and list the added texts PD-023 to PD-027, PD-049 in the mock-ups. Take the next free decision id by
`grep -rn "E-D79" specs docs` first (sibling worktrees may hold it).
Test: `uv run pytest -q tests/unit/test_spec_ids.py` (if no such test exists, the repo's docs check in CI is enough).
