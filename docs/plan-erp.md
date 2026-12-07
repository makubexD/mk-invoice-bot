# Roadmap: mk-invoice-erp

The invoice bot grows into the export company's ERP in this repo; it is renamed `mk-invoice-erp` at the end. The full
platform plan (decisions, owner rounds, MVP contents) is `plan-platform.md` in the planning folder
`~/WorkspaceMaku/GhProjectsPublished/mk-invoice-erp/docs/`; chat mock-ups of every flow are linked from there. This
file is the execution roadmap: phases, lanes, order and the rules that let lanes run at the same time.

## How the work runs (2026-11-30)

- **One coordinator session** (planning folder) writes the specs, contracts and phase plans, opens lanes, reviews
  every lane pull request (after the lane merged it) and sends the findings back to that lane as a fix plan,
  `docs/plan-erp-<phase>-fixes.md`. It does not write lane code.
- **One lane = one worktree + one branch + one session.** Worktrees live in `~/WorkspaceMaku/Development/invoice-bot-wt/<lane>`.
  A lane runs `/next docs/plan-erp-<phase>.md`; mechanical steps go to the `mk-exec` worker, reviews to the sigil
  reviewer agents (`py-code-reviewer`, `py-security-auditor`, `py-architecture-reviewer`, `/review-changes`).
- **The capture bot's own work continues** in `~/WorkspaceMaku/Development/invoice-bot` with its own session. No
  lane uses that folder.
- **`mk-sunat-api`** is its own repo with its own session (`~/WorkspaceMaku/GhProjectsPublished/SUNAT_SAMPLE/mk-sunat-api`).
  This repo consumes it through a port; the coordinator sends it contracts, never edits its code.
- **At most 3 ERP code lanes at once.** The owner's review and the single live deploy are the limit.

Rules every lane follows:

| Shared thing | Rule |
| --- | --- |
| Live bot (port 8080, live database, Telegram webhook, live token) | Never touched. Lanes run tests only; a hands-on run uses a separate test bot. No lane runs `deploy/*.sh` or `compose.live.yml`; deploys are the owner's step after a merge. |
| Dev Postgres on 5432 | Each lane sets `TEST_DATABASE_URL` to its own database, `erp_<lane>_test`. |
| Migrations | One linear chain. The later lane re-points its migration to the current head before merge; CI fails on two heads. |
| Core files (`app.py`, `api/intake_route.py`, `config/models.py`, `pipeline/`, `rules/messages_es.py`) | Changed only by the MVP 0 seam: E1a, and E1b's two named edits (`app.py` hands `ErpWiring` to the channel builders, `config/models.py` reserves `p-<n>` ids). After it, a lane adds its own package under `kernel/` or `modules/<name>/` and does not edit core. New dependencies go in a separate small PR from the coordinator. |
| Plans and specs | The coordinator owns this roadmap, the platform plan and the contracts. A lane edits only its own `docs/plan-erp-<phase>.md` and `specs/erp/<mvp>/`, and runs the coordinator's `-fixes` plan for its phase. |
| Real data (Drive, Gmail, SUNAT) | Never sent to the `mk-exec` worker (DeepSeek keeps data). The worker gets specs and synthetic data only; the initial bulk load runs inline in a Claude session. |
| Merges | Small pull requests to `main`, one at a time, each behind a config switch that keeps the module off until its MVP goes live. A lane merges its own pull request at its plan's finish, after its reviewer agents, when `pr-ready` exits 0; the "Waits for" column below sets the order. |

## Phases

Each MVP starts with its spec (requirement and rule IDs, data model, public contract), reviewed by the owner, then its
plan of at most 20 steps. Each ends live with the capture regression suite green.

| Phase | Lane | What | Waits for |
| --- | --- | --- | --- |
| E0 `erp-sigil` | coordinator | A lean sigil set chosen by cost (PRs #84, #85): 10 path-scoped Python rules, `py-code-reviewer`, `py-security-auditor`, `py-generate-tests`, `py-add-package`, two hooks; the same set, settings and a CLAUDE.md in `mk-sunat-api` | — |
| E1a `erp-mvp0-seam` (done 2026-11-30) | `mvp0` | MVP 0, part 1 (`docs/plan-erp-mvp0-seam.md`, spec `specs/erp/mvp0/spec.md`): kernel registry, texts, people, grants, audit and chat focus; the front door in `persist`; module config; Menú entries; `/admin` with Personas and Permisos | E0 |
| E1b `erp-mvp0-people` (done 2026-11-30, PR #93) | `mvp0` | MVP 0, part 2: invites (people outside config), "a cargo" grants with an end date, Menú refreshed on grant changes. Plan: `docs/plan-erp-mvp0-people.md`; review fixes: `docs/plan-erp-mvp0-people-fixes.md` (lane branch `erp/mvp0-people-fixes`); Menú and AD-015 follow-ups: `docs/plan-erp-mvp0-menu-fixes.md` (done 2026-12-01); `/ayuda` Menú label: `docs/plan-erp-mvp0-ayuda-label.md` (done 2026-12-01) | E1a |
| S1 (other repo) | `mk-sunat-api` session | Downloads by key, SIRE registers, RUC and anexo lookup, exchange rate | Runs now |
| E2a `erp-sunat-port` | `sunat` | MVP 1 (spec `specs/erp/mvp1/spec.md`): the `SunatPort` with its fake (first step, merged alone so E3a can start) and `mk_sunat` adapter, the `perunio` fetcher in capture's chain, credit tracking. Parts 1–2 (`docs/plan-erp-sunat-port.md`) merged 2026-12-01; the retry fixes (`docs/plan-erp-sunat-port-fixes.md`) done 2026-12-01; the adapter (`docs/plan-erp-sunat-adapter.md`: `mk-sunat-api` `v0.2.0`, the padrón address columns its lookup reads (the anexo file is not loaded, E-D059), paid downloads reused by a retry; owns migration `0027`, whose Step 1 merges alone) done 2026-12-01, on its PR; its review fixes (`docs/plan-erp-sunat-adapter-fixes.md`: credits recorded after the port returns, no second pool connection for a chat lookup, kept paid files read safely, padrón refresh repair, library pinned by commit) done 2026-12-01 on `erp/sunat-hardening`; the second round (`docs/plan-erp-sunat-adapter-fixes-2.md`: paid files delivered on a final error, kept folders opened without following links, a padrón swap that gives up on a locked table, credit records in order) done 2026-12-01 on `erp/sunat-hardening-2` | E1a; the adapter: tag `v0.2.0` and catalog part 3, both there on 2026-12-01 |
| E2b `erp-sunat-key` (done 2026-12-07) | `sunat` | MVP 1: fetch by key in capture, its retries, Perunio admin notices | E2a and the capture branch `feat/t3-fixes` merged (shared capture files) |
| E3a `erp-catalog` | `catalog` | MVP 2a (spec `specs/erp/mvp2a/spec.md`): suppliers with branches and contacts, customers, categories, products and units, matcher and doubts, append-only prices, Admin → Catálogo, `catalog.api`, daily recheck. Part 1 (`docs/plan-erp-catalog.md`: data, rules, `catalog.api`) is PR #105, 2026-12-01; part 2 (`docs/plan-erp-catalog-2.md`, the chat screens) is PR #106; part 3 (`docs/plan-erp-catalog-3.md`, cleanup tools and the area `catalogo`) is PR #108, 2026-12-01; `docs/plan-erp-catalog-oneword.md` (R-C14, E-D058: `word_threshold`, two keys that each have their own word are never an alias) finished 2026-12-01 on `erp/catalog-oneword`. Part 4 (`docs/plan-erp-catalog-4.md`, done 2026-12-01 on `erp/catalog-4`; its review follow-up `docs/plan-erp-catalog-4-followup.md` done 2026-12-01 on `erp/catalog-4-followup`; before real data): part 3's deferred review findings and the branch anexo picker from the live-config list `modules.catalog.company_anexos` (R-C9, E-D059 as replaced 2026-12-01: it supersedes the typed-code picker the E2a adapter plan had) | E1b and E2a's first step (port and fake) merged |
| E3b `erp-catalog-load` | `catalog` | MVP 2a: first load from the company Drive (CLI, dry-run, repeatable), doubts to the chat | E3a with `docs/plan-erp-catalog-oneword.md` (R-C14: one word apart is never an alias, E-D058) and catalog part 4 (the anexo picker from the config, R-C9) merged; a Drive-sources spike; the E2a adapter, since every supplier goes through `lookup_ruc` (R-C6): it needs `sunat.port: mk_sunat`, the `perunio_api_key` secret (the adapter asks for it at startup, even for lookups) and one padrón refresh with addresses on the server (until then every lookup is unavailable and suppliers are saved unverified) |
| E4a `erp-expenses` | `finance` | MVP 4a (spec `specs/erp/mvp4a/spec.md`). Parts 1–2 (`docs/plan-erp-expenses.md`, the core) merged 2026-12-01 (PR #116); the Sheets/Drive/mailbox adapters are part 3. Area `gastos`, expenses `G-YYYY-MM-NN` and Facturas folders, Gastos sheet rows, accountants' copy, monthly check, mailbox invoices, the file question | E1b, E3a; its migration `0028` waits for the E2a adapter's `0027`, merged alone as that plan's Step 1 |
| E4b `erp-bank-statements` | `finance` | MVP 4a: Admin → Estados de cuenta, monthly request and backlog, unlock, checks, filing under `EECC`, the bank line of the monthly check | E4a's migration step merged |
| E4c `erp-bank-sheet` | `finance` | MVP 4a: bank sheet migration, first load, generated per-year and all-years tabs, parallel month, the switch | E4a; the switch step also waits for the owner's answer (spec E-D041) |
| E5 `erp-quotations` | `quotations` | MVP 2b: sale and purchase quotations, request emails, payments both ways, merma check | E3 |
| E6 `erp-exports` | `exports` | MVP 3: operation per container, booking thread, load-day notice, guía, packing list, export invoice and credit notes through `mk-sunat-api` | E5, S1 issuing |
| E7 `erp-inbox` | `inbox` | MVP 5: mail that belongs to no tracked thread | E5, E4a |
| E8 `erp-results` | `finance` | MVP 4b: supplier payment creates its expense, result per operation, summaries | E6, E4a |
| E9 `erp-closing` | coordinator | MVP 6: WhatsApp live run of every interface, repo private and renamed | all |
| E10 `erp-tax-trail` | `finance` | Row 7, lowest priority: Impuestos / Bancos split, refunds, detracciones, FX as transfers | E8 |

MVP 4 is split in two so its independent half (expenses, Gastos, bank statements) runs in the first wave; only the
result per operation and the purchase links wait for quotations and exports.

Waves (lanes side by side within a wave):

1. Now: E0, S1, the E1 spec and plan, spikes in scratch folders (packing-list renderer, padrón anexo code).
2. E1a, then E1b: the only gate.
3. E2a, E3a (after E2a's port-and-fake step) together (S1 continues), then E4a once E3a merges (catalog categories and parties, spec E-D044), E4b after E4a's migration step and E4c after E4a; E2b once `feat/t3-fixes` merges; the E2a adapter (its migration step merged first) and the one-word plan now; E4a's migration after the adapter's; E3b after both and catalog part 4. Generic jobs moved to their first caller (spec E-D016).
4. E5.
5. E6 and E7 together.
6. E8, then E9; E10 last.
