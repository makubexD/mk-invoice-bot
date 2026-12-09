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

- Module daily tasks: E3a (the supplier recheck, MVP 2a R-C21). Module job handlers, background tasks and routes,
  with generic jobs and their polling loop: their first caller (MVP 1 E-D016; fetch by key uses invoice jobs).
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
| R-K11 | Areas: `admin`, `ventas`, `compras`, `embarques`. Invoice capture ("Facturas") can never be granted; `recibos` is a separate area (`specs/erp/receipts`). The owner, and any config profile with `admin: true`, always has every area and cannot lose `admin`, so the owner can never be locked out. |
| R-K12 | A person who lacks the area of a module command gets `K-002` ("No tienes acceso a <área>.") and nothing else happens. |
| R-K13 | Every change a person makes through a module writes one audit row in the same transaction: when, who, module, action, subject and detail. |
| R-K14 | If module work raises, it rolls back to a savepoint. The inbound message stays recorded, the sender gets `K-001`, and the error is logged with module and step. The webhook still answers 200, so there is no redelivery loop. |
| R-K15 | Telegram Menú: the CLI menu publisher, and the refresh after a person or permission change, add each enabled module's commands to the menu of every person who holds its area, after capture's commands. A database person has no capture commands, except a receipt user (R-U8); one with no module commands gets exactly one entry, `ayuda`, described `Ver qué puedes hacer`, never an empty Menú. |
| R-K16 | Channel parity: modules use only the canonical outbound types. A screen has at most 3 buttons, or a list of at most 10 rows (the WhatsApp transport already sends more than 3 buttons as a list). Titles are up to 20 characters, and text with buttons up to 1024. Each module flow has a test that runs it on Telegram and WhatsApp payloads. |
| R-K17 | Module config lives in `config/erp.yaml` beside `config.yaml`: enabled modules, `focus_timeout_minutes` and per-module sections. It is read at startup. A missing file means no module is enabled. A module that cannot start is logged and left off alone, as is a bad shared key (admin R-A29); only a file wrong as a whole leaves every module off. ERP config never stops capture. `scripts/check_erp_config.py` validates the file before a deploy. |
| R-K18 | `/admin` opens the screen "Admin" with "Personas", "Permisos" and "Salir". "Personas" lists the active people with their areas. "Permisos" lists people (at most 9 rows plus "Más"). Picking a person shows "Dar <área>" for each area they lack and "Quitar <área>" for each one they hold, as a list. Each change is audited and confirmed with an `AD-` text. |
| R-K19 | (E1b) Invite: the admin gives a name and areas. On Telegram the bot answers with a one-time link, `t.me/<bot>?start=inv-<code>`, valid for 24 hours. On WhatsApp the admin types the number. The sender check accepts a database person exactly like a config profile. An unused invite expires. A used or expired code is answered once with `K-003` and otherwise ignored. A code works only while its maker holds `admin`. |
| R-K20 | (E1b) "Dejar a alguien a cargo": whose work, to whom, and until which date. Until then the covering person gets the other person's areas and records, but never `admin` and never Facturas. Both are told, and the grant ends by itself the day after the date. |
| R-K21 | (E1b) A database person never reaches capture, except a receipt user (R-U3). The front door claims every message from one: a module command, button or open focus runs as usual; anything else gets `K-005` with their commands, `K-009` naming their areas when those areas have no commands yet, or `K-006` when they have no business areas. Their Menú is never empty (R-K15), and `/ayuda` is answered like any other message. An invited person's welcome is `K-007` with their commands, or `K-008` naming their areas when those have no commands yet. |
| R-K22 | (E1b) An invite grants business areas only (`ventas`, `compras`, `embarques`), at least one. `admin` is given only from "Permisos", so a forwarded link can never make an admin. A WhatsApp number must be digits with country code (8 to 15 digits) and must not belong to anyone already in the bot. A 9-digit number that starts with 9 is a Peruvian mobile without `51` and is refused with AD-014. |
| R-K23 | (E1b) The admin can end a cover early from the covering person's "Permisos" screen. A cover never changes the covering person's own grants, and "Quitar <área>" removes only their own grant. |
| R-K24 | (E1b) After a grant, a removal, a cover or a used invite, the affected person's Telegram Menú is published again once the change is committed. A failed publish is logged and never undoes the change. A cover reaching its date does not republish (no background job before E2); a stale Menú entry answers `K-002`. |
| R-K25 | (E1b) Telling another person (cover started or ended, invite used) goes through the outbox to that person: a database person's only channel; else the config profile's preferred channel; else its only channel with an id; else Telegram. On WhatsApp outside the 24-hour window such a notice follows R-1.10: Telegram, else it waits until the person writes (E-D220); the change it reports stands either way. |
| R-K26 | (E1b) A WhatsApp user with a username may reach the bot without a phone number. The admin can invite them without a number ("No tengo el número"), or link their WhatsApp to a person already in the bot ("Vincular WhatsApp"). Both answer a one-time code, `inv-<code>`, valid for 24 hours, that the person sends to the bot from WhatsApp. A code works only while its maker holds `admin`. "Vincular WhatsApp" is not offered for a person added in chat who arrived through WhatsApp (R-K29). |
| R-K27 | WhatsApp invite by link: when `erp.yaml` has `whatsapp_bot_number`, the code answers of R-K26 are the link `https://wa.me/<number>?text=inv-<code>` (AD-012). Opening it writes the code; the person only presses send. Without the key the bot answers the code (AD-095). One use, 24 hours, only the keyed hash stored. |
| R-K28 | A sender with 5 failed codes in 24 hours has further codes ignored, on both channels. |
| R-K29 | A person with a WhatsApp linked by code shows "Desvincular WhatsApp" in place of "Vincular WhatsApp"; pressing it removes the link and ends their open link codes. A new link code ends the person's earlier unused ones. Who may unlink is who may link (E-D215). A person added in chat, with no Telegram, who has written on WhatsApp is offered neither button, and an old press of either changes nothing (E-D443). |
| R-K30 | Request to join (admin module on): a private message from an unknown sender that is not a code gets one short answer (K-017), and the owner gets AD-140 with "Aprobar" and "Rechazar". Further messages from that sender get nothing, and a sender with no usable address is ignored. |
| R-K31 | A request keeps the channel, a keyed digest of the sender, the address needed to answer, the channel profile name (at most 40 characters), the contact the owner can check (WhatsApp number or Telegram @username) and its times. Never the message, a file or its caption. |
| R-K32 | Requests are bounded (`join_requests` in `erp.yaml`): at most 10 waiting, at most 20 new in 24 hours, a waiting one expires after 7 days. Over a limit the sender is ignored. A held owner notice is dropped with its request, decided or expired. |
| R-K33 | "Aprobar" asks the areas (business only, as R-K22; the name only when the channel gave none), adds the person and welcomes them (K-007 or K-008). "Rechazar" erases name and address, keeps the digest and never asks about that sender again; the sender is told nothing. The buttons need no open conversation; a press on a request already answered or expired says so (AD-142). While one waits, "Personas" shows "Solicitudes", which lists them oldest first for any admin to open and decide. |
| R-K34 | "Dar de baja" (AD-170) on a person's "Permisos" screen asks to confirm (AD-171). It deactivates a person added in chat (join or invite): their grants, the covers they hold and those of their work, their channel addresses and their open link codes go, and it is audited. Their records stay under their name, and they may ask to join again or be invited. It is never offered for the owner, a config profile or the person pressing. Over 10 rows it turns as R-A15.        |
| R-K35 | (Admin module on) A button press from a sender the bot does not know answers K-020 and nothing else: it files no request to join. Telegram shows it as an alert on the press; WhatsApp gets one text. |
| R-K36 | "Vincular Telegram" on a database person's "Permisos" screen when they have no Telegram, for whoever may link (E-D215), and when `erp.yaml` knows the bot's username. It answers a one-time link, `https://t.me/<bot>?start=inv-<code>` (AD-702): 24 hours, one use, only the keyed hash stored, valid only while its maker holds `admin` (R-K26). An unknown Telegram sender whose message is exactly `/start inv-<code>` redeems it: the sender's Telegram is bound to the person, the person gets K-007 or K-008, the maker gets AD-703 (R-K25) and the Menú is published after commit (R-K24). A new code ends the person's earlier unused Telegram codes; failed codes count as R-K28. A Telegram already held by someone answers AD-705 and the code stays valid. It is offered also to a person who arrived through WhatsApp (E-D684). |
| R-K37 | "Desvincular Telegram" (AD-701) replaces "Vincular Telegram" for a Telegram bound by code, and only while the person has a WhatsApp. It removes the binding and ends their open Telegram codes (AD-704). Who may unlink is who may link (E-D215). That Telegram then reads as an unknown sender (R-K30). |
| R-K38 | Contact card: at the invite's number question (R-K19, R-K22) a shared contact is read on both channels: a WhatsApp `contacts` message and a Telegram contact message. The channel adapter hands the module only the list of phone numbers (digits, at most 4) of exactly one card; name, address, e-mail and the rest are dropped there, never stored or logged. A number is its WhatsApp id when the channel gives one, else a phone written with `+` and a country code; any other is not used (AD-707). One number is used at once; 2 or 3 are offered as buttons (AD-708); more, or more than one card, asks for the number typed (AD-707, AD-713). The chosen number then passes the R-K22 checks. A typed number stays the fallback. Anywhere else a card is read as before. |
| R-K39 | The person's card (AD-004) shows their channels on a line (AD-709): Telegram and WhatsApp, only WhatsApp, only Telegram. Its buttons offer, per channel, the action that adds the missing one or removes the code-linked one (R-K29, R-K36, R-K37). The row count stays within 10 (R-K16). |
| R-K40 | The reply that adds a person by WhatsApp number (AD-016) carries "Vincular Telegram" when R-K36 applies, so the second channel is one tap away. |

R-K9 (the question for a file during focus) is reserved for the first module that accepts files.

## 3. Data (migration 0023, expand-only)

| Table | Columns |
| --- | --- |
| `k_people` | `profile_id` text primary key (config profile id, or `p-<n>` for a database person in E1b), `display_name`, `source` (`config` or `db`), `active`, `created_at` |
| `k_grants` | `profile_id`, `area` (CHECK: the four areas), `granted_by`, `granted_at`, `ends_at` nullable (E1b cover), `covers_profile_id` text NOT NULL DEFAULT `''` (`''` means the person's own grant); primary key (`profile_id`, `area`, `covers_profile_id`) |
| `k_audit` | `id` identity, `at`, `actor_profile_id`, `module`, `action`, `subject`, `detail` jsonb |
| `k_focus` | `profile_id` primary key, `module`, `step`, `state` jsonb, `last_activity_at` |

- E1b adds migration 0024 (expand-only):
  - `k_people` gains `telegram_user_id` bigint and `whatsapp` text, both nullable and unique, set only for
    database people (config people keep their ids in `config.yaml`).
  - Sequence `k_person_seq` numbers database people: `p-1`, `p-2`, ….
  - `k_invites`: `code_hash` text primary key (SHA-256 hex of the code; `k_invites`, logs and audit never hold the
    code; the `AD-012` outbox row holds the link until outbox retention removes it),
    `display_name`, `areas` text[] (CHECK: non-empty, business areas only), `created_by`, `created_at`, `expires_at`,
    `used_at` nullable, `used_by` nullable, `refused_at` nullable (when `K-003` was sent, so it is sent once).
    Telegram only: a WhatsApp invite creates the person at once (E-D010).
  - Config profile ids matching `p-<n>` are refused by config validation, so they never collide with database people.
- When at least one module is enabled, config profiles are mirrored into `k_people` at startup: missing ones are
  inserted, removed ones are marked inactive, and nothing is deleted.
- No foreign key points to bot tables.

## 4. Texts

Every catalog (R-K5) says tú to the person in the chat; mails to suppliers and customers say usted.

| Id | Text |
| --- | --- |
| K-001 | No pude completar eso. Ya quedó registrado el error; intenta de nuevo en un momento. |
| K-002 | No tienes acceso a {area}. |
| K-003 | Este enlace ya no sirve. Pide uno nuevo al administrador. |
| K-004 | Saliste de {area}. |
| AD-001 | ¿Qué quieres ver? |
| AD-002 | Personas: {lines} |
| AD-003 | ¿De quién son los permisos? |
| AD-004 | {name} tiene: {areas}.{covers} |
| AD-005 | Listo: {name} ahora tiene {area}. |
| AD-006 | Listo: {name} ya no tiene {area}. |
| AD-007 | El administrador siempre tiene todas las áreas. |

E1b texts. AD-004 becomes `{name} tiene: {areas}.{covers}`, where `{covers}` is empty or one line per active cover:
`\nA cargo de {name} hasta el {date}.` Dates are shown `dd/mm`; area lists are joined "Ventas, Compras y Embarques".

| Id | Text |
| --- | --- |
| K-005 | Aquí puedes usar: {commands}. |
| K-006 | Aún no tienes áreas. Pide acceso al administrador. |
| K-007 | Hola, {name}. Ya puedes usar el bot: {commands}. |
| K-008 | Hola, {name}. Ya estás en el bot, con {areas}. Aún no hay comandos para esas áreas. |
| K-009 | Aún no hay comandos para {areas}. |
| K-010 | Estás en {area}. ¿Qué hago con {file}? |
| K-011 | ¿Adjunto {file} a {record}? |
| K-017 | Gracias. Pedí permiso al administrador; si lo aprueba, te escribiré. |
| K-112 | Adjuntar aquí |
| K-113 | Es una factura |
| K-114 | Adjuntar |
| K-115 | Descartar |
| K-511 | sin áreas |
| K-512 | y |
| K-513 | la foto |
| K-514 | el archivo |
| K-515 | Ver qué puedes hacer |
| K-020 | Ya no tienes acceso. Escríbeme si quieres pedirlo de nuevo. |
| AD-008 | ¿Cómo se llama la persona? |
| AD-009 | ¿Qué áreas tendrá {name}? Toca cada una y luego "Listo". |
| AD-010 | Elige al menos un área. |
| AD-011 | ¿Por dónde usará el bot {name}? |
| AD-012 | Envía este enlace a {name}. Sirve una vez y vence en 24 h:\n{link} |
| AD-013 | ¿Cuál es el WhatsApp de {name}? Escríbelo con código de país, por ejemplo 51987654321. |
| AD-014 | Ese número no sirve. Escribe solo dígitos, con código de país. |
| AD-015 | Ese número ya está en el bot. |
| AD-016 | Listo: {name} ya puede escribir al bot desde {number}. |
| AD-017 | {name} ya está en el bot. |
| AD-095 | Pide a {name} que envíe este texto al bot desde su WhatsApp. Sirve una vez y vence en 24 h:\n{invite} |
| AD-096 | {name} ya puede escribir al bot desde su WhatsApp. |
| AD-136 | No tengo el número |
| AD-137 | Vincular WhatsApp |
| AD-138 | Desvincular WhatsApp |
| AD-139 | Listo: {name} ya no puede escribir desde ese WhatsApp. |
| AD-140 | {name} quiere usar el bot por {channel} ({contact}). Aprueba solo si sabes quién es. |
| AD-141 | Listo: no se te preguntará de nuevo por esa persona. |
| AD-142 | Esa solicitud ya fue respondida o venció. |
| AD-143 | Aprobar |
| AD-144 | Rechazar |
| AD-145 | sin número ni usuario |
| AD-168 | Solicitudes ({n}) |
| AD-169 | Solicitudes para entrar. Toca una para decidir:{more} |
| AD-170 | Dar de baja |
| AD-171 | ¿Dar de baja a {name}? Pierde sus permisos y ya no podrá usar el bot. Lo que registró se conserva. |
| AD-172 | Sí, dar de baja |
| AD-173 | Listo: {name} ya no tiene acceso. |

Proposed texts for people on both channels (R-K36 to R-K40). They are a list, not table rows, because the spec
parity test ties every `AD-` row to the code; the build step moves them into the table above. Two existing texts
change then: AD-004 becomes `{name} tiene: {areas}.{channels}{covers}` (`{channels}` is empty or `\nCanales: ...`),
and AD-013 becomes `¿Cuál es el WhatsApp de {name}? Comparte su contacto o escribe el número con código de país, por ejemplo 51987654321.`

- AD-700: Vincular Telegram
- AD-701: Desvincular Telegram
- AD-702: Pide a {name} que abra este enlace en su Telegram y toque Iniciar. Sirve una vez y vence en 24 h:\n{link}
- AD-703: {name} ya puede escribir al bot desde su Telegram.
- AD-704: Listo: {name} ya no puede escribir desde ese Telegram.
- AD-705: Ese Telegram ya está en el bot.
- AD-707: Esa tarjeta no trae un número con código de país. Escribe el número, por ejemplo 51987654321.
- AD-708: Esa tarjeta tiene varios números. ¿Cuál es el WhatsApp de {name}?
- AD-709: Canales: {channels}.
- AD-710: Telegram y WhatsApp
- AD-711: solo WhatsApp
- AD-712: solo Telegram
- AD-713: Esa tarjeta no sirve. Comparte un solo contacto o escribe el número.

| AD-018 | ¿Qué quieres hacer con los permisos? |
| AD-019 | ¿El trabajo de quién? |
| AD-020 | ¿Quién queda a cargo del trabajo de {name}? |
| AD-021 | ¿Hasta qué fecha? Escríbela así: 15/12. |
| AD-022 | Esa fecha no sirve. Escribe una desde hoy y dentro de 6 meses, así: 15/12. |
| AD-023 | {holder} verá y llevará {areas} de {name} hasta el {date}. No podrá cambiar permisos ni verá Facturas. |
| AD-024 | {name} no tiene áreas que dejar a cargo. |
| AD-025 | Listo: {holder} queda a cargo hasta el {date}. |
| AD-026 | El administrador te dejó a cargo de {areas} de {name} hasta el {date}. |
| AD-027 | {holder} queda a cargo de tu trabajo hasta el {date}. |
| AD-028 | Listo: terminó el encargo de {holder}. |
| AD-029 | Terminó tu encargo del trabajo de {name}. |

E1b button and row titles: "Invitar", "Telegram", "WhatsApp", "{área}" or "✓ {área}" (toggles), "Listo", "Ver permisos",
"Dejar a cargo", "Confirmar", "Cambiar", "Terminar encargo".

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
| E-D009 | (E1b) Database senders are resolved from an in-memory snapshot of `k_people` (`DbSenders`), loaded at startup and updated in the same process right after a commit that adds a person. The parsers stay synchronous and DB-free: `ProfileIndex` takes an optional fallback lookup, and a config profile always wins. This holds because the bot runs one worker (`deploy/Dockerfile`, `--workers 1`); a unit test pins that flag so a second worker cannot silently miss new people. |
| E-D010 | (E1b) Only Telegram uses invite codes. On WhatsApp the number is the identity, so the person is created as soon as the admin types it. The bot does not write to them first: outside the 24-hour window what it has for them waits (E-D220). The admin tells them. E-D215 adds codes for a person whose number the admin cannot use. |
| E-D011 | (E1b) An unknown Telegram sender is still ignored (P6), except for exactly `/start inv-<code>` with a code of 8 characters from the invite alphabet. The parser turns that into an `InviteStart` (sender id, code, external id, time) and stores nothing else. An unknown or malformed code gets no answer, so codes cannot be probed. A used or expired one gets `K-003` once, sent straight through the Telegram client because the sender has no profile for an outbox row (an exception to E-D002). |
| E-D012 | (E1b) Codes: 8 characters from `ABCDEFGHJKMNPQRSTUVWXYZ23456789` (`secrets.choice`, about 40 bits), stored as SHA-256 hex, 24-hour expiry, one use. The link's bot name is `telegram_bot_username` in `config/erp.yaml`; without it, "Telegram" is not offered in the invite. |
| E-D013 | (E1b) A cover is one `k_grants` row per area with `covers_profile_id` set and `ends_at` at 00:00 local time (`cfg.owner.timezone`) the day after the chosen date, so `granted_areas` already ends it. Ending early sets `ends_at` to now; rows are never deleted, so the audit trail keeps them. Seeing the covered person's records arrives with the first module that has records, through `covers_of`. |
| E-D014 | (E1b) Menú republishing happens after commit, through a `MenuRefresher` the Telegram wiring builds with its client. A handler only asks for it (`ctx.refresh_menu(profile_id)`); it never holds the client. |
| E-D214 | WhatsApp identity: a phone number that names a profile wins, and the message then binds its `from_user_id` to that profile (one id per profile). Without a phone, a binding counts only while the number it was learned with still belongs to the profile, or, for a code-linked binding (no number), while the profile exists. Sends use the phone (`to`) when the profile has one, else the id (`recipient`). A changed user id is not followed: the admin links again. |
| E-D215 | WhatsApp codes reuse E-D012. An unknown WhatsApp sender whose whole text is `inv-<code>` redeems an invite (`k_invites`) or a link code (`k_link_codes`). A used, expired or unknown code gets no answer: the bot has no profile to address. A new person keeps the phone number only when the webhook carried a free one. A code needs the sender's `from_user_id`. A link code lets its sender act as the person, so for the owner or a config admin only that person or the owner may make one. |
| E-D221 | An invite code needs no WhatsApp user id when the sender's number is free: tapping a `wa.me` link from an ordinary account may carry only the number. A link code still needs the id, because the id is what it binds. |
| E-D222 | Codes are stored as HMAC-SHA256 of `code:<code>` with `sender_hash_key`, replacing E-D012's plain SHA-256, which is cheap to reverse for 40 bits. No new secret. Codes open at the deploy stop working. |
| E-D223 | Failed codes are counted per keyed sender digest (R-K28). No limit across senders: a stranger could use it to block real invites. A failed code is never a join request. |
| E-D224 | The answer K-017 goes straight through the channel client after the commit, as K-003 does (E-D011): the sender has no profile for an outbox row. It is free, since their message just opened the window. The owner's notice and the welcome go through the outbox, so outside the window they follow R-1.10 and cost nothing unless paying is on: Telegram, else held until the person writes (E-D220, R-Q8). |
| E-D225 | The channel profile name is untrusted and anyone can choose it, so the notice also shows the number or @username. The name: unsafe characters are replaced, it is cut to 40, never logged, and erased from the request when it is decided, or by the next request or the daily task once it expires. The owner's notice already queued keeps name and contact as long as any sent message. The owner needs it to know who asks. |
| E-D440 | Removal clears the addresses on the person's row and deletes their WhatsApp bindings, because an address held by someone who left counts as taken. Coming back makes a new person; old records stay on the old id. A receipt of theirs still in the queue fails, and their typed commands count as a stranger's message (R-K30). |
| E-D441 | Covers end both ways: those they hold and those of their work, whose holders get AD-029. The admin still sees and changes every record. Their e-mail stays on the row, so their mail still reads as ours, but gets no more copies. |
| E-D442 | A press only exists on a message the bot sent, so an unknown presser is someone who lost access, and answering them tells a stranger nothing. The answer goes straight through the channel client, as K-017 does (E-D224). |
| E-D443 | "Arrived through WhatsApp" is a database person with no Telegram who has written on WhatsApp. One added by a typed number who never wrote keeps "Vincular WhatsApp": their WhatsApp may hide the number. To change the WhatsApp of someone who has written, remove them and let them in again. |
| E-D680 | Evidence, 2026-12-09: on WhatsApp the owner shared a contact card at the number question and got AD-014. The WhatsApp reader gives a `contacts` message an empty text, and the Telegram reader ignores `message.contact`. Payload shapes are from the public API docs; step 2 writes them as fake payloads, with no live send. |
| E-D681 | A number is never guessed: only a WhatsApp id or a `+` phone is used, because R-K22 refuses a local 9-digit number typed and a card is no more certain. |
| E-D682 | Only phone numbers leave the adapter, at most 4 of one card, so a large or hostile card costs nothing and no personal data beyond the number reaches the module, the log or the database. A Telegram card's `user_id` is ignored: only a redeemed link binds a Telegram. |
| E-D683 | Telegram links reuse E-D215: `k_link_codes` gains `channel` text NOT NULL DEFAULT `'whatsapp'` (expand-only), and an unknown Telegram sender whose text is exactly `/start inv-<code>` redeems an invite or a link code of channel `telegram` (E-D011). The bound id goes to `k_people.telegram_user_id`. |
| E-D684 | E-D443 only blocks changing the WhatsApp of someone who has written. A person with no Telegram, however they arrived, may be given one: that is the point of R-K36. |
| E-D685 | The AD-016 button is a shortcut to the same code as the person's "Permisos" button; it needs no new rule beyond R-K36. |
| E-D686 | Admin parity audit: the admin module has no per-channel branch, so the only gaps were the card and the missing Telegram link. Each new flow has a test on Telegram and WhatsApp payloads (R-K16), card payloads included. |
| E-D687 | A Telegram already held answers AD-705 and keeps the code: it is not a wrong guess, so it does not count toward R-K28. |
