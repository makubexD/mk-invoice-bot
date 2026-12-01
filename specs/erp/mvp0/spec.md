# Spec: ERP MVP 0 · Foundation

Roadmap: `docs/plan-erp.md` (phases E1a and E1b). Platform plan: `plan-platform.md` in the planning folder (§3 shape,
§4c–4e plug points, §4e rounds on people, grants and chat focus). Mock-ups: platform chat page, sections "Menú",
"People and permissions" and "What can be changed without touching code".

MVP 0 delivers no business feature. It lets the bot host ERP areas beside invoice capture without changing how
capture behaves. It also gives the admin one working area: `/admin`, with people and permissions.

## 1. Scope

| Phase | In scope |
| --- | --- |
| E1a `erp-mvp0-seam` | `kernel` and `modules` packages with import contracts; module registry; per-module texts; kernel tables (people, grants, audit, chat focus); the front door in `persist`; `app.py` building the enabled modules; module entries in the Telegram Menú; module config file; the `admin` module with "Personas" and "Permisos" (grant and remove areas) |
| E1b `erp-mvp0-people` | People who are not in the bot's config: a one-time Telegram invite link, and WhatsApp by number; a temporary "a cargo" grant with an end date; the person's Telegram Menú refreshed when their grants change |

Out of scope. Each item moves to the first MVP that calls it, because the repo forbids a hook without a caller:

- Module job handlers, daily tasks, background tasks and routes, with generic jobs and their polling loop: E2
  (fetch by key).
- Approvals: E5 or E6, whichever issues first.
- Admin notifications and the 08:00 summary: E5.
- The "attach here or is it an invoice?" question: the first module whose step asks for a file.
- The `Registry` fields for module-to-module `api` imports: the second business module.
- The settings screens "Avisos" and "Ajustes": E3 onward, as each setting appears.

## 2. Requirements

| ID | Requirement |
| --- | --- |
| R-K1 | Capture is unchanged. With no module enabled, every existing test and the capture regression suite pass. The only edits allowed are to the listed checks: the schema list, the architecture nodes and the import contracts. |
| R-K2 | A module is a package `invoicebot.modules.<name>` with one public file, `api.py`. It registers itself with a `Module` value: name, area, title, Menú commands, button prefix, message handler and text catalog. `app.py` builds the enabled modules and is not edited for each new module. |
| R-K3 | Import contracts: `kernel` imports no module, and nothing outside `app`, `cli` and `modules` imports a module. The rule that a module imports only `kernel` and other modules' `api` gets its contract when the second business module arrives. |
| R-K4 | A module's tables start with its prefix: `k_` for the kernel, `<name>_` for a module. Migrations stay one linear chain, and a unit test fails when Alembic has more than one head. |
| R-K5 | Each module ships its own Spanish text catalog with its own id prefix: `K-` for the kernel, `AD-` for admin. Ids are unique across catalogs, no module uses `BR-`, and catalogs are merged and checked at startup. Every text a person sees comes from a catalog. |
| R-K6 | The front door claims an inbound message in exactly these cases: (a) its first word is a command registered by an enabled module and it carries no file (a captioned photo stays capture's); (b) it is a button press whose id starts with an enabled module's prefix; (c) it is text or an attachment (not a button press) from a sender whose chat focus is open and unexpired. Anything else goes to capture exactly as today, including every capture button press while a focus is open. |
| R-K7 | A claimed message gets the same per-message guarantees as capture, in one transaction with the module's work: the per-sender advisory lock `intake:<profile>`, deduplication by external id (a redelivery is acknowledged and does nothing), and the WhatsApp 24-hour window update. |
| R-K8 | Chat focus is one row per person: module, step, state and last activity. It ends when the person taps "Salir" or finishes, when they start another module's command (focus moves to that module), after the focus timeout (`focus_timeout_minutes`, default 120), or when they send a bot command (the command then goes to capture as today). In E1a, an attachment during focus also ends focus and goes to capture, because no E1a step asks for a file. |
| R-K10 | Every module message starts with its area heading, for example `Admin` (`Admin · Personas` once a record is shown). The kernel adds it, so a module cannot forget it. |
| R-K11 | Areas: `admin`, `ventas`, `compras`, `embarques`. Invoice capture ("Facturas") can never be granted. The owner, and any config profile with `admin: true`, always has every area and cannot lose `admin`, so the owner can never be locked out. |
| R-K12 | A person who lacks the area of a module command gets `K-002` ("No tienes acceso a <área>.") and nothing else happens. |
| R-K13 | Every change a person makes through a module writes one audit row in the same transaction: when, who, module, action, subject and detail. |
| R-K14 | If module work raises, it rolls back to a savepoint. The inbound message stays recorded, the sender gets `K-001`, and the error is logged with module and step. The webhook still answers 200, so there is no redelivery loop. |
| R-K15 | Telegram Menú: the CLI menu publisher adds each enabled module's commands to the menu of every person who holds its area, after capture's commands. |
| R-K16 | Channel parity: modules use only the canonical outbound types. A screen has at most 3 buttons, or a list of at most 10 rows (the WhatsApp transport already sends more than 3 buttons as a list). Titles are up to 20 characters, and text with buttons up to 1024. Each module flow has a test that runs it on Telegram and WhatsApp payloads. |
| R-K17 | Module config lives in `config/erp.yaml` beside `config.yaml`: enabled modules, `focus_timeout_minutes` and per-module sections. It is read at startup. A missing file means no module is enabled. A file that fails validation, or names an unknown module, is logged as an error and the bot starts with every module off: ERP config never stops capture. `scripts/check_erp_config.py` validates the file before a deploy. |
| R-K18 | `/admin` opens the screen "Admin" with "Personas", "Permisos" and "Salir". "Personas" lists the active people with their areas. "Permisos" lists people (at most 9 rows plus "Más"). Picking a person shows "Dar <área>" for each area they lack and "Quitar <área>" for each one they hold, as a list. Each change is audited and confirmed with an `AD-` text. |
| R-K19 | (E1b) Invite: the admin gives a name and areas. On Telegram the bot answers with a one-time link, `t.me/<bot>?start=inv-<code>`, valid for 24 hours. On WhatsApp the admin types the number. The sender check accepts a database person exactly like a config profile. An unused invite expires. A used or expired code is answered once with `K-003` and otherwise ignored. |
| R-K20 | (E1b) "Dejar a alguien a cargo": whose work, to whom, and until which date. Until then the covering person gets the other person's areas and records, but never `admin` and never Facturas. Both are told, and the grant ends by itself the day after the date. |

R-K9 (the question for a file during focus) is reserved for the first module that accepts files.

## 3. Data (migration 0023, expand-only)

| Table | Columns |
| --- | --- |
| `k_people` | `profile_id` text primary key (config profile id, or `p-<n>` for a database person in E1b), `display_name`, `source` (`config` or `db`), `active`, `created_at` |
| `k_grants` | `profile_id`, `area` (CHECK: the four areas), `granted_by`, `granted_at`, `ends_at` nullable (E1b cover), `covers_profile_id` text NOT NULL DEFAULT `''` (`''` means the person's own grant); primary key (`profile_id`, `area`, `covers_profile_id`) |
| `k_audit` | `id` identity, `at`, `actor_profile_id`, `module`, `action`, `subject`, `detail` jsonb |
| `k_focus` | `profile_id` primary key, `module`, `step`, `state` jsonb, `last_activity_at` |

- E1b adds `k_invites` (code hash, name, areas, channel, expires_at, used_at) in its own migration.
- When at least one module is enabled, config profiles are mirrored into `k_people` at startup: missing ones are
  inserted, removed ones are marked inactive, and nothing is deleted.
- No foreign key points to bot tables.

## 4. Texts

| Id | Text |
| --- | --- |
| K-001 | No pude completar eso. Ya quedó registrado el error; intenta de nuevo en un momento. |
| K-002 | No tienes acceso a {area}. |
| K-003 | Este enlace ya no sirve. Pide uno nuevo al administrador. |
| K-004 | Saliste de {area}. |
| AD-001 | ¿Qué quieres ver? |
| AD-002 | Personas: {lines} |
| AD-003 | ¿De quién son los permisos? |
| AD-004 | {name} tiene: {areas}. |
| AD-005 | Listo: {name} ahora tiene {area}. |
| AD-006 | Listo: {name} ya no tiene {area}. |
| AD-007 | El administrador siempre tiene todas las áreas. |

Button and row titles: "Personas", "Permisos", "Salir", "Más", "Dar {área}", "Quitar {área}", and the person's
name cut to 20 characters.

## 5. Decisions

| Id | Decision |
| --- | --- |
| E-D001 | The front door sits inside `persist`, through a new optional `IntakeDeps.front_door` (default `None`), so the seven places that build `IntakeDeps` keep working. The claim check reads only the registry and `k_focus`, inside its own short transaction, so the connection is idle again before `handle_inbound`. The lock, deduplication and window update run only after a claim, so an unclaimed message reaches `handle_inbound` untouched. |
| E-D002 | Replies go through the existing outbox, with the existing channel names and `rule_id` set to the text id. No change to the outbox, its CHECK constraint or the tunnel (supersedes plan §4d rows). |
| E-D003 | Module decisions and requirement ids live under `specs/erp/`, not in `specs/05-open-questions.md` or `specs/06-business-rules.md`, which the capture work edits. |
| E-D004 | Constitution amendment. The scope becomes "invoice capture plus ERP areas hosted beside it", and P9 says "one text catalog per module, each with its own prefix". P6 is amended in E1b to accept database people added by the admin, with config profiles as the floor. |
| E-D005 | Module jobs, daily and background tasks, routes and approvals wait for their first caller (see §1). |
| E-D006 | Console and rehearse call `handle_inbound` directly, so they bypass the front door. Module rehearsal gets its own entry when the first business module needs one. |
| E-D007 | A module's time is `msg.received_at` (Telegram sets it from `message.date`), so tests control time through the payload and no clock is frozen. |
| E-D008 | Button prefixes fully match `[a-z]{2,10}_`, `k_` is reserved for the kernel, and no prefix starts another. This keeps them clear of capture's ids (`/`, digits, `t`, `u`, `p`). Module command names have no slash, like capture's `COMMANDS`, and are matched against the first word, lower-cased, without its `/`. |
