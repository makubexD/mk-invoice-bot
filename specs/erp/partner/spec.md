# Partner desk: limited collaborators prepare quotations, the owner approves

Source: `docs/mockups-partner-desk.md` and the owner's six decisions of 2026-12-21. Draft: the owner reviews the
mock-ups before any build brief. No plan or code yet. Every name, number and address here and in the tests is
invented. New requirement IDs `R-PD1..`, decisions `E-D790..`, texts `PD-`.

The area is called `colaborador` (not `socio`: bank copy already uses "socio" for a shareholder loan, E-D739).

## The owner's decisions and where they land

1. The bot builds the quotation (PEN supplier cost, markup, USD, PDF); the collaborator sees supplier costs: R-PD3,
   R-PD5, R-PD6, R-PD7.
2. Limited member of the partner company: sees only its operations and quotations; builds and drafts; never
   approves, sends, changes settings or sees bank data; the owner approves every quotation and thread reply:
   R-PD1..R-PD4, R-PD12.
3. Start from blank, a past quotation (the first button) or the supplier quote just received: R-PD5.
4. Markup per product or on the total, method and % recorded and printed: R-PD6, R-PD9.
5. PEN to USD at the SUNAT selling rate of the approval day, frozen and printed with its date: R-PD7, R-PD8, R-PD9.
6. After approval, find the formal thread, draft the reply with the PDF, the owner taps Send; thread, quotation and
   payment stay linked: R-PD10. A quotation received by mail from the partner side is filed and gets a drafted
   reply: R-PD11.

## What exists, what is missing

Exists: area grants (R-K18), guest area `contenedor` (R-E5), "Dejar a cargo" (R-K20), "Copiar para otro" (R-Q36),
quotations scoped by creator (R-Q49), margin and rate frozen per version (R-Q26, R-Q27), USD rate (R-Q15), PDF
export and thread reply (R-Q30..R-Q33), send switch and retry safety (R-Q9), payments per quotation (R-Q40..R-Q44).

Missing: company scope, an operation entity, a start choice, a markup method per quotation, a printed markup and
rate, an approval state, thread choice, filing of partner mail, a read-only catalog list.

## Amends (the same PR that builds this amends these texts)

- R-Q26 and R-Q27 (and decisions #47, #108, E-D135): for a collaborator's quotation the markup method, the % and
  the rate with its date are printed. Supplier cost and PEN amounts are still never printed. The owner's own
  quotations keep today's rule.
- R-Q32 (no approval step, #28, #29): a collaborator's quotation needs `Aprobar`; the owner's own do not.
- R-Q32 and R-Q33 (creator or admin may send): ``Enviar` on a collaborator's quotation, for the owner and the admin alike, works only
  in state `approved`, for every caller, the admin included.
- R-Q49 and decision #26 (scope by creator; supplier costs only inside own quotations): a collaborator is scoped by
  company and may read supplier costs in the catalog list.
- R-Q24 and the creator-routed notices (VE-014, `reply`, `quote_sent`, `payment`): never go to a collaborator; they
  go to the owner.
- R-K11 and R-E5: `colaborador` is a guest area (see R-PD1). `kernel/registry.py` `GUEST_AREAS` is amended: the
  `partner` module opens its own desk through `GuestAccess`, and `areas_for` leaves `colaborador` out for the owner
  and config admins (unlike `contenedor`).
- R-Q31 ("Enviar así"): never offered after approval of a collaborator's quotation (R-PD10).

## Requirements

- **R-PD1** Area `colaborador`, modelled on the guest area `contenedor` (R-E5): it is in `GUEST_AREAS`; never in
  `COVER_AREAS` or `INVITE_AREAS`; never given to the owner or a config admin (`areas_for` does not add it); Permisos
  refuses to combine it with any other area; "Dejar a cargo" cannot hand it over or hand a collaborator's work over.
  Tables `partner_companies(id, name, active)` and `partner_emails(company_id, address)`; a person has at most one
  company (`people.partner_company_id`). Only the owner and config admins give or remove it (R-K18, audited R-K13).
  An address already on a customer card, in `exports.forwarder_emails` or on another company is refused.
- **R-PD2** An operation is a new row `partner_operations(id, number OP-YYYY-NNN, company_id, customer_id,
  thread_id nullable, folder_id, closed)`, created by the owner (`Asignar operación`: pick company and customer) and numbered by
  the database. Quotations of an operation carry `operation_id`; a collaborator's quotation has no existence outside
  one. A collaborator sees and touches only operations, quotations and files of their company; every screen, button,
  notice and download checks it; a stale button on a foreign record answers PD-070.
- **R-PD3** A collaborator never sees bank data, settings, the inbox, or any area they do not hold. The customers
  they may pick are those of their company's operations; "Copiar para otro" lists only those. They may open a
  read-only list of products and suppliers with cost prices; no create or edit. Whether they see amounts received on
  a linked quotation is an owner question (Q2); until answered they see only that it is linked.
- **R-PD4** A collaborator creates, edits and deletes drafts and submits one with `Enviar al dueño`. A submitted
  quotation (`pending_approval`) is locked: the collaborator cannot edit it. The collaborator never approves, sends or
  changes an approved version.
- **R-PD5** A quotation starts from blank, from a past quotation of the same company (button one) or from a supplier
  quote received for the operation (`purchases.api.costs`, E5c; USD supplier prices are converted by R-Q26's rule).
  Copying keeps description and quantity and re-reads the cost under R-Q26 (confirmed price, else latest catalog
  price); where none is found the copied cost is kept and the line is marked "costo anterior". The old markup and
  rate are dropped.
- **R-PD6** Markup is chosen per quotation: `per_line` (a % on each line row, column `markup_pct`) or `on_total`
  (one % on the version). Valid: 0 to 99.9, one decimal, `,` or `.` as separator; anything else answers PD-034.
- **R-PD7** `unit_price_usd = round(unit_cost_pen × (1 + markup) ÷ rate, 2)`; the line total is `quantity ×
  unit_price_usd`; the quotation total is the sum of line totals. The preview before approval uses
  `exchange_rate(today)` and is marked not final. With `SunatUnavailable` at preview, PD-046 as at approval.
- **R-PD8** State machine on the version: `draft` → `pending_approval` → `approved` (or back to `draft` by `Devolver
  con nota`, or `rejected`). `Aprobar`, `Devolver` and `Rechazar` are owner-only and carry the version id; they act
  only when that version is `pending_approval`, so a stale or double tap changes nothing. `Aprobar` reads
  `exchange_rate(approval day)` once, stores `rate`, `rate_date`, `rate_source='sunat'`, `approved_by`,
  `approved_at`, recomputes the figures and makes the version read-only; a change makes a new version needing a new
  approval (and a new rate, E-D792). State model: `sales_versions.state` (`draft`, `pending_approval`, `approved`,
  `rejected`) is the approval state; `sales_quotes.state` keeps its meaning (draft, sent, accepted, lapsed,
  cancelled). `Enviar` reads the version state; a send moves the quote to `sent`; `rejected` closes the quotation
  as `cancelled`; the quote stays `draft` until sent. With `SunatUnavailable`, nothing is approved and PD-046 offers `Reintentar` or `Escribir T.C.`; a typed
  rate must satisfy `0 < rate < 1000` (as the code of `Escribir T.C.`) and is stored with `rate_source='typed'`.
- **R-PD9** The PDF prints the method and the %, the USD prices, the rate and its date. The method and rate are a
  final two-line block in the proforma sheet's `TERMS` range (the sheet template has no range for them; `shortcut:`):
  `Margen aplicado: {method}` then `T.C. venta SUNAT {rate} del {date}` for a `sunat` rate or
  `T.C. aplicado {rate} del {date}` for a typed rate. The method is `{pct} % sobre el total`, `{pct} % por línea`,
  or `por línea: {pct1} %, {pct2} %` (one % per line). Reading back a hand-edited sheet strips that trailing block,
  so the next write appends it once. It never prints supplier cost or PEN amounts. Owner question Q4: the printed
  markup lets the customer work back to the supplier cost; the owner may choose to print the method only.
- **R-PD10** `Enviar` on any quotation of a collaborator, by any caller, requires state `approved` and sends the
  approved version only. A hand edit of the Google proforma after approval (R-Q31) is taken by `drive` in the same
  transaction as the new version in `pending_approval`, from any of `Enviar`, `Ver PDF`, the card and keep (the
  file's edits are read into it, with no rate and no approver); the approved version stays `approved` and is never
  rewritten, nothing is sent, PD-041 goes to the owner again, and VE-040 shows the edited lines with `Ver PDF` and
  the card, never "Enviar así". A locked guarded version (`pending_approval` or `rejected`) takes no edit. An
  unguarded quotation keeps VE-040 with "Enviar así". After approval the
  bot writes a Gmail draft reply with the PDF attached, in the operation's thread: `partner_operations.thread_id`
  if set, else the thread registered for the customer's request (R-Q24), else none (PD-051 offers `Elegir hilo`,
  listing the customer's registered threads, or a new mail). The draft is saved with the send id first (R-Q9) and
  is replaced at `Enviar`, discarding Gmail edits (PD-050 says so); only the owner's `Enviar` sends it, through the
  send policy. A send from Gmail itself is not tracked. The thread, the quotation and payments that arrive on the
  thread (R-Q38) stay linked; the payer is the customer.
- **R-PD11** Mail from a registered partner address is acted on only when the sender is verified (the same rule as
  R-Q24 and R-E31); unverified mail goes to the inbox (R-I2). The claim order is fixed: mail in a module's registered thread first
  (R-I2; sales skips mail whose sender is in `partner_emails`, which goes to the partner path), then exports (R-E31),
  then customer cards (R-Q24), then partner mail. It is matched to an operation by a registered thread id or by the
  operation number in the subject (never by guess), else held for the owner (PD-061). Attachments are PDFs and images
  within `sale_folder.MAX_BYTES`, saved to `5_Correos` of the operation's own folder (`folder_id`, named `<OP number>_<customer>`, created with the operation; each quotation's folder stays separate, R-Q30); other files are left out and the
  reply says so. A draft reply is made for the owner (PD-060); the bot sends nothing itself.
- **R-PD12** Partner screens and notices go through the outbox and the kernel menus; sender, subject and file names
  are untrusted (R-I5). A deactivated person or company is answered as any person with no area (K-006). `Quitar
  colaborador` leaves the person's drafts and pending approvals in place for the owner.
- **R-PD13** The module `partner` ships off. It owns the `partner_*` tables, the area, the screens and the
  collaborator side of mail. The columns and gates on `sales_quotes` and `sales_versions` (`operation_id`, state,
  markup, rate source) belong to `sales`. The gate is by data, not by a `Protocol`: a quotation with
  `sales_quotes.operation_id` set is guarded, which `sales` reads itself in `sales/approval.py`, so the gate stays
  in force for existing collaborator quotations when the module is off with no registration. `partner` calls
  `sales.api`; `sales` never imports `partner`.
- **R-PD14** The owner manages partner companies from Permisos: create, rename, add or remove an address,
  deactivate (PD-090). Deactivating a company ends its collaborators' access at once.

## Texts

PD-010..PD-092 as in `docs/mockups-partner-desk.md`; PD-001 is the area label. Final Spanish copy is settled at the
mock-up review; they are editable in /admin.

## Data (expand-only)

- `partner_companies(id, name, active)`, `partner_emails(company_id, address)`,
  `partner_operations(id, number, company_id, customer_id, thread_id, closed)`, with `folder_id` also on the
  operation (set at the first filed mail, see Deviations).
- `partner_mail(message_id, thread_id, company_id, operation_id, state, done_at, created_at)`: `state` is `held`,
  `filed` or `ignored`; one row per message, idempotent by `message_id`.
- `people.partner_company_id`; `sales_quotes.operation_id`.
- `sales_versions`: `state`, `markup_method`, `markup_pct` (on_total), `rate_date`, `rate_source`, `approved_by`,
  `approved_at`, `returned_note`; `sales_lines.markup_pct` (per_line). `margin_pct` and `rate` keep their meaning.
- `kernel/wiring.py` `ModuleDeps` slots: `partner_draft` (sales fills it with the approved-draft writer, R-PD10) and
  `partner_mail` (partner fills it with the incoming-mail handler, R-PD11).

## Decisions

- **E-D790** Markup and rate print on a collaborator's PDF; supplier cost and PEN never do.
- **E-D791** Approval applies only to a collaborator's quotation; the owner's own keep R-Q32.
- **E-D792** The rate is the approval day's, frozen; a new version takes a new rate.
- **E-D793** One company per collaborator, one guest area; no per-customer grant.
- **E-D794** No automatic bank match to a quotation in this phase.
- **E-D795** Area name `colaborador`, not `socio` (E-D739).
- **E-D796** A collaborator gets a chat notice (PD-045) on `Devolver con nota` (answer to open question 3; pending
  the owner).

## Test cases (each docstring starts with its ID)

| ID | Case | Expected |
| --- | --- | --- |
| R-PD1 | Owner gives `colaborador` with a company | person holds only it, company set, audit row |
| R-PD1 | Give it to the owner or a config admin; combine with `ventas`; invite; cover | refused / not offered |
| R-PD1 | Address already on a customer card, forwarder list or another company | refused |
| R-PD1 | A collaborator tries `Dar colaborador` | refused |
| R-PD2 | Owner assigns an operation; number from the database | OP-YYYY-NNN, company and customer set |
| R-PD2 | Stale button on another company's quotation or file | PD-070, nothing shown |
| R-PD3 | Bank, settings, inbox, typed commands | not offered; PD-070 |
| R-PD3 | Customer list and "Copiar para otro" | only the company's customers |
| R-PD3 | Catalog | read-only with costs; no add or edit |
| R-PD4 | Collaborator presses `Enviar` or `Aprobar` | PD-070, nothing sent |
| R-PD4 | Edit while `pending_approval` | refused |
| R-PD5 | Blank / past / supplier quote (PEN and USD) | lines copied; old markup and rate dropped; cost re-read, fallback marked |
| R-PD6 | `12`, `12,5`, `12.5`, `0`, `99.9`; `-1`, `100`, `abc` | valid x5; PD-034 x3 |
| R-PD7 | cost 3 100 PEN, 15 %, rate 3.75, quantity 3 | unit 950.67, line 2 852.01, total is sum of lines |
| R-PD7 | Case where sum of rounded lines differs from rounding the sum | the sum of lines wins |
| R-PD7 | `SunatUnavailable` at preview | PD-046 |
| R-PD8 | Approve with rate | rate, date, source `sunat` frozen; read-only |
| R-PD8 | `SunatUnavailable`; typed rate in and out of bounds | not approved; typed accepted / refused |
| R-PD8 | Double `Aprobar`, `Aprobar` after `Devolver`, `Rechazar` | second tap and stale tap change nothing |
| R-PD8 | `Devolver con nota` | draft with note, collaborator notified |
| R-PD9 | PDF of sunat and typed rate versions | the right wording; no PEN, no supplier cost |
| R-PD10 | Admin presses `Enviar` on unapproved or returned quotation / on an approved one | refused / sent |
| R-PD11 | Verified partner mail in the operation's registered thread | partner path, not a customer reply (R-Q38) |
| R-PD11 | PD-061 `Elegir operación`, PD-060 `No es de esta operación` | files to the chosen operation / filed nowhere |
| R-PD10 | Hand edit of the proforma after approval | approval dropped, owner asked again |
| R-PD10 | Thread set / registered / none; `Elegir hilo`; `No es este hilo` | draft in that thread / PD-051 |
| R-PD10 | Owner `Enviar` twice; switch off | one mail; draft with SEND_OFF text |
| R-PD10 | Payment on the thread | linked to the quotation |
| R-PD11 | Verified partner mail with a PDF | saved in `5_Correos`, draft reply, PD-060 |
| R-PD11 | Spoofed sender, oversized file, wrong type | inbox / left out and said |
| R-PD11 | Subject with operation number; no match | filed; held PD-061 |
| R-PD11 | Same address on a customer card | refused at registration |
| R-PD12 | Person or company deactivated | K-006 on the next tap |
| R-PD12 | `Quitar colaborador` with drafts | drafts and pending approvals stay |
| R-PD12 | Collaborator created the last quotation of a customer | VE-014 and creator notices go to the owner |
| R-PD13 | Module off, existing collaborator quotation | `Enviar` gate still holds |
| R-PD14 | Create, rename, add address, deactivate a company | works; deactivation ends access |

Test files: `tests/integration/test_sales_partner_draft.py`, `test_partner_draft_slot.py` (R-PD10, R-PD13),
`test_partner_thread_reply.py`, `test_partner_thread_pick.py`, `test_partner_send_flow.py` (R-PD10, R-Q38),
`test_partner_mail.py`, `test_partner_mail_files.py`, `test_partner_mail_reply.py`, `test_partner_mail_pick.py`,
`test_sales_partner_mail.py` (R-PD11).

## Open questions for the owner

1. Menu name: "Colaborador" or another word?
2. May a collaborator see the amounts received on a linked quotation, or only that it is linked?
3. A collaborator gets a chat notice on `Devolver con nota`, or only on the next open?
4. Print the markup %: it lets the customer compute the supplier cost. Print the method only?
5. A price typed by hand into the sheet is replaced at re-approval by cost / rate x (1 + markup); only text,
   quantity and terms survive. Is that acceptable?

## Deviations to settle with the owner

- The operation folder is created at the first filed mail, not with the operation (R-PD11 and R-PD2 said it is
  created with the operation). No decision ID is taken here.
- PD-060 has no send button: the owner sends the reply draft from Gmail through the link, as with the sales
  approved draft, because the kernel send is built for quotations only. No decision ID is taken here.
