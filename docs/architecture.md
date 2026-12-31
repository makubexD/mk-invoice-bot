# Architecture

This page shows how the bot fits together, drawn from the code. It is a view of
[the design spec](../specs/03-design.md), not a second source of truth: when the
two disagree, the spec decides and the drawing is fixed (D161).
`tests/unit/test_docs.py` fails when a package or an invoice state is missing
from the diagrams.

Business rules and the user messages are in
[spec 06](../specs/06-business-rules.md), and how to run the live host is in
[the deploy guide](../deploy/README.md).

## Components

One Python process (FastAPI + asyncio) and Postgres. Arrows point from the
caller to what it uses. Solid arrows are imports, which the contracts in
`.importlinter` keep pointing inward; dotted arrows are runtime calls through a
port (`Handler`, `Transport`) that `app.py` wires at startup.

```mermaid
flowchart LR
    meta(["WhatsApp Cloud API"])
    telegram(["Telegram Bot API"])

    subgraph edge["Edge"]
        api["api: WhatsApp webhook"]
        telegram_api["api: Telegram webhook"]
        channels["channels: Channel port, WhatsApp adapter"]
        telegram_channel["channels: Telegram adapter"]
    end

    subgraph core["Core"]
        queue["queue: jobs, Worker, OutboxSender"]
        pipeline["pipeline: job steps, replies, commands"]
        routing["routing: buyer → flow"]
        rules["rules: BR-* catalog, es-PE texts"]
        extract["extract: QR, OCR, PDF, XML"]
        pdfunlock["pdfunlock: remove a statement's password"]
        store[("store: Postgres SQL functions")]
    end

    subgraph adapters["Adapters"]
        fetchers["fetchers: qr_url, portal, qr_link, sunat_sol, mail inbox"]
        sinks["sinks: OneDrive, Excel, mail, Drive, Sheets, laptop job"]
        sunat["sunat: validez API, apiperu"]
        github["github: App token, issues"]
        auth["auth: Microsoft and Google tokens"]
        net["net: outbound URL guard"]
    end

    subgraph runtime["Runtime"]
        config["config: typed YAML config"]
        ops["ops: daily jobs, backups, padrón"]
        gaps["gaps: capability gaps"]
        wiring["wiring: builds each chat channel for app.py"]
    end

    subgraph erp["ERP"]
        kernel["kernel: registry, texts, people, grants, audit, chat focus"]
        modules["modules: ERP areas, one api.py each"]
        catalog_load["catalog_load: first-load readers (Drive, mail, files)"]
        erp_google["erp_google: Drive, Sheets and Gmail for the ERP"]
        filetext["filetext: the ERP's file reader"]
    end

    app["app.py: startup wiring"]
    cli["cli.py: operator commands"]
    helpers[["helper subprocesses: extract, pdfunlock, browser (sandbox.py)"]]
    events["events (v1.1)"]

    meta -- webhook --> api
    telegram -- webhook --> telegram_api
    api --> pipeline
    telegram_api --> pipeline
    api --> channels
    telegram_api --> telegram_channel
    api --> store
    telegram_api --> store
    queue -. runs jobs .-> pipeline
    pipeline --> routing
    pipeline --> rules
    pipeline --> extract
    pipeline --> fetchers
    pipeline --> sinks
    pipeline --> sunat
    pipeline --> gaps
    pipeline --> github
    pipeline --> store
    pipeline --> queue
    queue -. outbox .-> channels
    queue -. outbox .-> telegram_channel
    queue -. outbox .-> github
    channels --> meta
    telegram_channel --> telegram
    extract -. heavy work .-> helpers
    pdfunlock -. heavy work .-> helpers
    fetchers -. browser .-> helpers
    fetchers --> net
    fetchers --> auth
    sinks --> auth
    ops --> pipeline
    wiring --> channels
    wiring --> telegram_channel
    wiring --> api
    wiring --> telegram_api
    ops --> sinks
    ops --> store
    routing --> config
    config --> rules
    api --> kernel
    modules --> kernel
    app --> modules
    app --> erp_google
    app --> filetext
    erp_google --> sinks
    erp_google --> kernel
    filetext --> extract
    filetext --> kernel
    cli --> catalog_load
    catalog_load --> modules
    catalog_load --> sinks
```

| Package        | Job                                                                                            |
| -------------- | ---------------------------------------------------------------------------------------------- |
| `api`          | WhatsApp webhook routes: handshake, signature check, intake (R-1.2); REST/MCP in v1.1.         |
| `channels`     | Channel adapters and the canonical channel port (PT-1).                                        |
| `queue`        | Durable jobs with leases and backoff, the `Worker`, the `OutboxSender` (S1.4).                 |
| `pipeline`     | The job steps, chat replies and commands that move an invoice through its states.              |
| `routing`      | Picks the flow for an invoice from its buyer and the configured rules (R-3.1).                 |
| `rules`        | Business-rule catalog and es-PE user messages (spec 06).                                       |
| `extract`      | Pure reading and checking of invoice data: QR payloads, images, PDF and XML.                   |
| `pdfunlock`    | Helper process that removes a bank statement's password (E-D037).                              |
| `store`        | Postgres: the connection pool and one module of SQL functions per table group.                 |
| `fetchers`     | Get an invoice's official PDF and XML (R-5.1).                                                 |
| `sinks`        | Where a filed invoice goes: OneDrive folder, Excel, mail, Drive, Sheets.                       |
| `sunat`        | The SUNAT validez API client and the apiperu check.                                            |
| `github`       | GitHub writes for capability gaps: the App token, the issue text, the transport.               |
| `auth`         | Sign-in and token caches for the accounts the sinks use (R-7.9).                               |
| `net`          | Outbound request guard: pure URL and address checks (R-5.10).                                  |
| `config`       | Typed runtime configuration (R-9.6).                                                           |
| `ops`          | Scheduled operations: the daily task loop, backups, housekeeping, padrón (R-9.11).             |
| `gaps`         | Deduplicated missing capabilities that need a repository change (spec 06 §3).                  |
| `kernel`       | Shared services ERP modules build on: registry, texts, people, grants, audit (E1a).            |
| `modules`      | ERP areas; each is a package with one public `api.py` (R-K2).                                  |
| `catalog_load` | Reads the Drive and mailbox for the catalog's first load; hands rows to `catalog.api` (R-C23). |
| `erp_google`   | The Google side of the kernel's storage and mail ports (R-G2).                                 |
| `filetext`     | Reads a photo, PDF or XML for the ERP, in the sandboxed helper (E-D045).                       |
| `events`       | Signed event webhooks to subscribers; a placeholder until v1.1.                                |

**Receipt users (E-D240).** A person added in the bot is not in `config.yaml`. For their messages and jobs,
`wiring/receipts.py` gives capture a copy of the config that holds them and one filing-only flow, so `pipeline/` and
`rules/` do not know about them. At capture's filing step
the wiring keeps the file and the reading as a claim; `modules/receipts/` asks the sender, and an approved claim becomes
an ordinary expense (E-D490, E-D492).

Two rules shape the arrows:

- **The outbox.** Nothing sends to a channel or to GitHub directly. A state
  change, its next job and its outgoing message are written in one transaction;
  the `OutboxSender` sends later and retries.
- **Helpers.** OCR, PDF rendering and the Playwright browser run as short-lived
  subprocesses (`helper.py`, `sandbox.py`), one at a time (the `HEAVY`
  semaphore), so the main process stays small. Portal traffic from the browser
  goes through `GuardProxy`, which applies the `net` checks.

## Chat intake

`pipeline/intake.py` handles one inbound message inside the caller's
transaction: a redelivery is a duplicate (R-1.8), the channel window is
refreshed, and the message is stored. A text beginning with `/` runs a command
(R-10.1); a button press changes no invoice when its prefix already answers it.
Before that, the ERP front door (`api/intake_route.py`) sees every message: a
person the admin added in the bot (a database person) is answered there, and
their messages never reach capture (R-K21).

Presses are dispatched by the id's prefix, in this order: `/` is a command
button, parsed and run through `handle_command` like a typed command; `p` is a
payment proposal (R-7.12); `t` is a BR-S06 decision; `u` is a BR-F14 portal
offer press (`pipeline/portal_offer.py`); `g:<ruc>` is the portal gap alert's teach button
(`pipeline/gap_teach.py`, D276: it asks the admin for the link, keeps the store in `portal_teach_asks` for
an hour, and the next typed link is taught before any open invoice question is looked at); anything else goes to
`actions.handle_press`. Bare `/cancelar` and `/reprocesar` answer with one
button per open invoice, each carrying the command and the invoice id it runs
(D189).

## ERP notices outside WhatsApp's window

The daily summary (`kernel/summary.py`) and module notices are ordinary outbox
rows. WhatsApp takes free text only for 24 hours after the person's last
message, so the transport decides at send time what to keep (`kernel/held.py`,
R-Q8). Capture's own messages keep their templates and are never held.

```mermaid
sequenceDiagram
    participant M as Module or summary
    participant O as Outbox sender
    participant H as Held messages
    participant W as WhatsApp
    participant P as Person
    M->>O: queue the message
    O->>H: window closed: keep it
    O->>W: one "you have notices" template
    W->>P: template with "Ver avisos"
    P->>W: presses it, or writes anything
    W->>H: front door releases, oldest first
    H->>O: queue them again
    O->>W: free text with their buttons
```

## ERP purchases (mvp2b R-Q51 to R-Q78)

A request's states today; sending by mail, later versions and cancelling are not built.

```mermaid
flowchart LR
    asked[asked] --> draft[draft]
    draft -- "typed prices (a version)" --> draft
    draft -- "Solo pagar" --> accepted[accepted]
    draft -- "another offer chosen" --> rejected[rejected]
```

A payment or an invoice writes the expense through `expenses.api`, with `expenses`' own settings and locks.

```mermaid
sequenceDiagram
    participant B as Buyer
    participant P as purchases
    participant E as expenses
    B->>P: amount, account, proof
    P->>E: create_expense (first) or add_payment
    P->>P: purchases_payments row, expense_id
    P->>E: settle: stage the proof
    Note over P,E: commit
    E->>E: file the proof, write the book row
    B->>P: invoice (file or SUNAT)
    P->>E: file_document (invoice)
    P->>P: compare with the final version, assembly check
    E->>E: the book row and folder drop FACTURA PENDIENTE
```

## ERP exports (mvp3 R-E1 to R-E48)

One operation per container, from the accepted quotation to the DAM that closes it.

```mermaid
flowchart LR
    accepted[accepted quotation] -- "Confirmar (holds it)" --> place[loading place]
    place --> load[loading data]
    load --> unit[unit data]
    unit --> guide[guide filed]
    guide --> ticket[weighbridge ticket]
    ticket --> list[packing list]
    list --> invoice[export invoice checked]
    invoice -- "Enviar or Ya los envié (closes versions)" --> sent[documents sent]
    sent --> bl[BL approved]
    bl --> sail[sailing]
    sail --> dam[DAM filed: closed]
```

While it is held, a newer proforma version is a Ventas draft; "Usar" makes it the agreed one, "Descartar" drops it.
No version is closed while one is being mailed.

The forwarder's mail (E6c) comes through the kernel's mail watch and goes out through its send. A thread is the
booking's once linked; a reply goes to everyone in it, only to the addresses the screen showed. The load notice
starts a thread of its own, which is never read as the booking's.

```mermaid
flowchart LR
    watch[mail watch] --> in[mail_in: link by thread or booking number]
    in -- "offers, changes nothing until tapped" --> person[person]
    person -- "Enviar" --> letters[letters: text and files]
    letters --> send[kernel mail send]
    send -- "sent, failed, bounced" --> out[mail_out: notes it]
```

Exports reaches sales only through `sales.api` and the catalog through `catalog.api`.

### Issuing through SUNAT (E6d, R-E36, R-E40 to R-E48)

The guide, the invoice and the credit note can be issued from the bot once the host file lists the kind under
`modules.exports.issuing`. The host builds the `Issuer` (the port in `sunat/issue_port.py`) when that key is present,
even with no kind listed, and hands it to the module through `ModuleDeps`. Today the only issuer is the fake, refused
with `env: production`; a missing secret, or `production` without `env: production`, leaves issuing off and the
admins are told once. A host without the key builds none: attempts already sent can then only be answered by hand.

A tap stores one `waiting` attempt with its number; a 30-second task prepares and signs it, commits it as `sent`
with its XML, and only then calls `send`, outside any transaction, so a document never leaves twice. What cannot be
known is `unclear` and is asked about, never sent again unless a person taps "Reintentar".

```mermaid
flowchart LR
    tap[Emitir ahora] --> waiting
    waiting -- "task: prepare, sign, commit" --> sent
    sent -- "accepted" --> filed[filed like an upload]
    sent -- "rejected" --> rejected
    sent -- "may have left" --> unclear
    sent -- "nothing left" --> not_sent
    unclear -- "asked every 5 minutes" --> filed
    unclear -- "silence, or no such document" --> warned[EM-096: Reintentar or La haré en SOL]
    warned --> unclear
    warned --> abandoned
```

## ERP inbox (specs/erp/inbox, R-I1 to R-I21)

The mail watcher offers a mail to the modules that claim it first, and only then to the inbox, which keeps what it
shows of it. Nothing is downloaded until the admin links it; `expenses.api` files the attachments after the commit.

With `modules.inbox.mail_invoices` on (off by default), a kept mail the mailbox vouches for that has a PDF (or a listed sender's unproven one the admin said yes to, R-I23) is also marked
for a one-minute scan. The scan downloads the PDF, reads it with capture's own reader, drops a number capture already
holds, asks SUNAT, and only on a confirmation registers it through `CaptureRegistrar` as the admin's document, with one
message naming the sender and subject (R-I14 to R-I21). A button "Buscar facturas" looks back 30 days.

```mermaid
flowchart LR
    W["mail watcher"] -->|"no module claims it"| K["inbox keeps it, marks scan=todo"]
    K --> S["scan_mail (1 min): download, capture's reader"]
    S -->|"not an invoice to the company"| L["stays listed, silent"]
    S -->|"number held by capture"| C["mail closed, no message"]
    S -->|"SUNAT: not confirmed"| N["stays listed: SUNAT no la confirma"]
    S -->|"SUNAT confirms"| R["CaptureRegistrar.register ack=False + BZ-050"]
    R --> X["capture extract, its usual flow"]
```

## Deploy topology (local MVP host)

The MVP runs on the owner's Ubuntu machine (D141) as the rootless Podman
Compose project `invoicebot-live` (D148). Meta reaches it through Tailscale
Funnel (D146); the helpers run in `unshare` namespaces inside the app
container (D147).

```mermaid
flowchart LR
    meta(["Meta WhatsApp Cloud API"])
    uptime(["uptime monitor"])

    subgraph host["Ubuntu host"]
        funnel["Tailscale Funnel"]
        subgraph live["Compose project invoicebot-live"]
            app["app container: FastAPI + Worker + OutboxSender"]
            helpers[["helpers in unshare namespaces"]]
            pg[("postgres container")]
        end
        files[("~/.local/share/invoicebot: config, secrets.age, db password")]
    end

    subgraph cloud["Outbound services"]
        metagraph["Meta Graph API"]
        ms["Microsoft Graph: OneDrive, Excel, Outlook mail"]
        google["Google: Drive, Sheets, Gmail"]
        portals["store portals"]
        sunatapi["SUNAT: validez API or apiperu, padrón"]
        gh["GitHub App: ops repo issues"]
    end

    laptop["owner's laptop: laptop agent + Outlook classic"]

    meta -- webhook --> funnel --> app
    uptime -- /health --> funnel
    app --> pg
    app --> helpers
    app --- files
    app --> metagraph
    app --> ms
    app --> google
    helpers -- via GuardProxy --> portals
    app --> sunatapi
    app --> gh
    app -- nightly age backup --> ms
    ms -- _outbox jobs and receipts --> laptop
```

- The laptop agent never talks to the bot directly. The bot drops signed
  `laptop_outlook` jobs in the personal OneDrive `_outbox/`; the agent sends
  them through Outlook classic and writes signed receipts back (R-7.14).
- Backups are `age`-encrypted before they leave the host (D119).
- `/health` answers 200 or, with Postgres down, 503 (R-9.14, R-9.15).

## Invoice state machine

Every transition is one Postgres transaction: the state, the rule ID that caused
it, the next job and the outgoing message (spec 03 §4). The states are in
`src/invoicebot/states.py`; the moves below are the ones the code makes, and
the two the spec describes but the code doesn't make yet are marked.

```mermaid
stateDiagram-v2
    [*] --> RECEIVED: photo or PDF arrives
    RECEIVED --> EXTRACT_FAILED: no photo or PDF to read (BR-E01)
    RECEIVED --> EXTRACTING: extract job
    RECEIVED --> CANCELLED: unsupported media (BR-E07)
    EXTRACTING --> ROUTING: fields read
    EXTRACTING --> EXTRACT_FAILED: unreadable or bad RUC (BR-E01)
    EXTRACTING --> CANCELLED: unsupported type or too many pages (BR-E07)
    EXTRACT_FAILED --> EXTRACTING: better photo (spec only, not built yet)
    EXTRACT_FAILED --> ROUTING: campo=valor edit
    ROUTING --> VALIDATING: flow decided
    ROUTING --> CONFIRMING: needs a question (BR-R03, BR-R04, BR-R11, BR-R12, BR-E03, BR-D06, confirm_mode)
    ROUTING --> CANCELLED: rejected, duplicate or our own (BR-R07, BR-E04, BR-E12)
    CONFIRMING --> ROUTING: answer or edit
    DELIVERING --> CONFIRMING: XML names another buyer or total over the cap (BR-F30, BR-D06)
    CONFIRMING --> DELIVERING: [Sí] or [Continuar] on a question asked at delivery
    CONFIRMING --> MANUAL_REQUIRED: BR-F30 [Sí] with a document still missing
    VALIDATING --> FETCHING_DOCS: valid, outage or validation off
    VALIDATING --> CONFIRM_INVALID: estadoCp 2 or 4 (BR-V02, BR-V06)
    CONFIRM_INVALID --> FETCHING_DOCS: user continues
    FETCHING_DOCS --> DELIVERING: documents fetched
    FETCHING_DOCS --> WAITING_CAPTCHA: captcha (not built yet, D99)
    WAITING_CAPTCHA --> FETCHING_DOCS: answered or timed out
    FETCHING_DOCS --> MANUAL_REQUIRED: fetcher chain exhausted (BR-F07)
    FETCHING_DOCS --> MANUAL_REQUIRED: BR-F13 [📎]
    FETCHING_DOCS --> DELIVERING: the sender's digital PDF was the last document (D269)
    WAITING_CAPTCHA --> DELIVERING: the same, the captcha ask is dropped (D269)
    MANUAL_REQUIRED --> DELIVERING: user uploads the files, or template fixed
    MANUAL_REQUIRED --> FETCHING_DOCS: gap fixed or /reprocesar
    DELIVERING --> PENDING_AUTH: token expired (BR-D01)
    PENDING_AUTH --> DELIVERING: account signed in again
    DELIVERING --> MANUAL_REQUIRED: Excel template invalid (BR-D02)
    DELIVERING --> DONE: flow A and personal_dni
    DELIVERING --> BATCHED: flow B, added to its batch
    BATCHED --> DONE: batch sent (R-7.8)
    BATCHED --> DELIVERING: /reprocesar after a failed batch, or an edit
    BATCHED --> DELIVERING: [Enviar] on a review batch, or /revisar (D194)
    FAILED --> FETCHING_DOCS: /reprocesar
    EXTRACT_FAILED --> PENDING_USER: no answer (BR-S08)
    CONFIRMING --> PENDING_USER: no answer (BR-S08)
    CONFIRM_INVALID --> PENDING_USER: no answer (BR-S08)
    PENDING_USER --> CONFIRMING: user answers
    PENDING_USER --> EXTRACT_FAILED: user answers
    PENDING_USER --> CONFIRM_INVALID: user answers
    DONE --> [*]
    CANCELLED --> [*]
    FAILED --> [*]
```

Not drawn, to keep the picture readable:

- **Cancel:** `/cancelar`, or the [Cancelar] button on a question, moves any state in `CANCELLABLE` (every state before
  `DELIVERING`, plus `PENDING_AUTH`) to `CANCELLED`.
- **Edit:** a `campo=valor` edit in any `EDITABLE` state goes back to
  `ROUTING`; a `PENDING_USER` invoice is resumed first (D94, D97). A changed
  key or buyer also drops the fetched documents (D246).
- **Dead job:** a job that fails 5 times or kills the worker twice moves its
  invoice to `FAILED` (BR-S03).
- **Waiting:** `WAITING_FOR_USER` is `CONFIRMING`, `EXTRACT_FAILED` and
  `CONFIRM_INVALID`; `PENDING_USER` stores which one it left in
  `waiting_state` and returns to it.
- **XML:** an XML only attaches to an open invoice (R-1.5); alone it is
  refused with BR-E07 and creates nothing.
- **Today** a new photo after `EXTRACT_FAILED` starts a new invoice; S4.5
  owns the move back to `EXTRACTING`.
- **Terminal:** `DONE`, `CANCELLED` and `FAILED`; only `FAILED` can be
  reprocessed. Payment is not a state: `/pagado` links a payment to a `DONE`
  flow B invoice (R-7.12).

## Sales quotation states (mvp2b R-Q36 to R-Q47, mvp3 R-E20)

```mermaid
stateDiagram-v2
    [*] --> draft : quotation made
    draft --> sent : mail sent
    sent --> draft : bounced, or new version
    sent --> accepted : customer accepts
    sent --> lapsed : validity passed, nothing paid
    lapsed --> sent : money received
    lapsed --> draft : new version
    accepted --> draft : new version, not held, or released with an unsent one
    accepted --> sent : released with a sent pending version
    draft --> cancelled : Anular
    sent --> cancelled : Anular
    accepted --> cancelled : Anular
    lapsed --> cancelled : Anular
    cancelled --> [*]
```

While an operation in Embarques holds an accepted quotation, it stays `accepted` as new versions are drafted and sent
(R-E20). Payment is tracked apart, in `pay_state`: `pending`, `partial`, `paid`, `closed`.

## Fetching documents

The fetcher chain is spec 03 §6's. The email inbox fetcher's first wait sends
BR-F13 (`docs_needed_text`), or, when `perunio` is in the flow's chain and has not run yet, only after Perunio's
miss (D260), with [📎 send_pdf] and [⏳ wait_mail], plus
[🔗 teach_portal] only when chat teaching is on (`gaps.teach_via_chat`) and the
issuer has no portal entry and no taught link; any other fetcher's wait keeps
`FETCH_WAITING`. Either way the same fetcher runs again at `run_after`.

A taught link whose probe says only a person can use the page (reCAPTCHA, hCaptcha or a refused `http` hop, D270) puts
BR-F04's bullet in BR-F07 and BR-F13; BR-F13 adds the request for the PDF when it carries [🔗 Abrir el portal]. The
store raises no `PORTAL_MISSING` gap.

When the issuer has no waiting receipt, the probe of a taught link looks at its newest `DONE` or `BATCHED` one instead
(D273): nothing is filed, moved or sent, so the verdict above is reached for a store whose receipts are already saved.

The buttons are `pipeline/docs_help.py`'s. [📎] moves `FETCHING_DOCS` →
`MANUAL_REQUIRED` under BR-F13 and asks for the PDF; [⏳] only answers and
changes no state; [🔗] offers the printed URL as BR-F14, or asks BR-F02 when
there is nothing to offer.

### Decision flow of a company receipt

Every yes and no of a flow A receipt, from the photo to the expense, as the code and the live configuration do it
(checked on 2026-12-28 with live capture #114). The goal is always the digital PDF: Gastos takes a receipt only when
capture has delivered it (`DONE`, R-G57); the one exception is a receipt SUNAT confirmed that no source gave a PDF for: its photo stands in (D260). Keep this picture and the table below in step with the code: any change to
the validation answers, the fetcher order or what follows a missing PDF updates them in the same change.

```mermaid
flowchart TD
    A[Photo or PDF arrives] --> B{"Read whole?<br/>QR, then OCR"}
    B -- no --> B1["Asks for a closer photo or typed fields<br/>(EXTRACT_FAILED)"]
    B -- yes --> C{Issued to the company?}
    C -- no --> C1[Another flow, or refused]
    C -- yes --> D{"SUNAT's answer<br/>(apiperu, R-4.4)"}
    D -- "0: not registered yet" --> D0["BR-V01: tells the sender,<br/>no download, re-checks 3 times,<br/>24 h apart (D260)"]
    D -- "2 annulled, 4 not authorized" --> D2["BR-V02, BR-V06: asks<br/>whether to continue"]
    D -- "3 authorized, or no answer" --> D3["Continues with a note (BR-V05) or,<br/>with no answer, BR-V04 and a re-check<br/>(growing back-off)"]
    D -- "1: accepted" --> E["Early filing: photos in Drive,<br/>row says PDF pendiente (R-5.9)"]
    D0 -- "a re-check answers 1 or 3" --> E
    D0 -- "a re-check answers 2 or 4" --> D2
    D0 -- "3 re-checks still 0" --> D0M["BR-V07: MANUAL_REQUIRED,<br/>Reintentar asks SUNAT again"]
    D3 -- "free fetchers only" --> F1
    E --> F1{"qr_url: link printed in the QR"}
    F1 -- no PDF --> F2{"portal_registry: the store's portal,<br/>or Bizlinks' page when the receipt's link is it (D267)"}
    F2 -- "no PDF, no portal,<br/>no QR link (D259)" --> F5
    F2 -- no PDF --> F3{"qr_link: QR link on an unknown host<br/>(code 1 only)"}
    F3 -- no PDF --> F4{"email_inbox: one look at once,<br/>then Perunio, then 5 min, 1 h, 6 h, 24 h (D260)"}
    F4 -. "first miss, unknown store" .-> T["BR-F13: says what was tried and offers<br/>[🔗] to teach the store's link<br/>(after Perunio's miss when it is in the chain)"]
    F5 -. "unknown store: at once" .-> T2["BR-F02: asks to teach, and the<br/>store's gap opens (D259)"]
    F4 -- no PDF --> F5{"perunio: paid, code 1 only<br/>(in the live flow A chain)"}
    F5 -- no PDF --> M["BR-F07: MANUAL_REQUIRED,<br/>says the receipt has its photo registered<br/>when SUNAT said 1; the PDF can still be sent"]
    M -- "code 1, photo kept (D260)" --> Z["Gastos: expense with the photo,<br/>invoice marked missing (R-G57, GA-713)"]
    Z -- "the PDF arrives later" --> Q
    F1 -- PDF --> P["PDF checked against<br/>the receipt (R-5.6)"]
    F2 -- PDF --> P
    F3 -- PDF --> P
    F4 -- PDF --> P
    F5 -- PDF --> P
    M -- sender uploads --> P
    P --> Q["Drive folder and Sheet row (DONE)"]
    Q --> R["Gastos: expense and bank line (R-G57)"]
```

The owner's expected order (2026-12-28): read (QR, OCR), then the SUNAT check. On yes: the store link the bot already
knows or the link in the invoice, the question to teach the store, and Perunio as the last layer. On no: say the
receipt is not valid and try again later. Where the code differs today:

| The owner expects                                         | Today                                                                                                                                                                                                                                      | State                                                                                                                                                                                                              |
| --------------------------------------------------------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------ | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------ |
| Read, then validate with apiperu                          | as expected                                                                                                                                                                                                                                | built, live                                                                                                                                                                                                        |
| Store link the bot knows, or the invoice's own link       | `qr_url`, then `portal_registry`, then `qr_link` (which learns the store's link)                                                                                                                                                           | built, live                                                                                                                                                                                                        |
| The question to teach the store                           | BR-F13 with a [🔗] button to teach, at the mailbox fetcher's first miss, when the store is unknown and chat teaching is on (held until Perunio's miss when `perunio` is in the chain, D260); BR-F02 asks it outright for D259's early case | built, live                                                                                                                                                                                                        |
| Perunio as the last layer, not held by the teach question | built (R-S5, D250), in the live flow A chain since 2026-12-28. Where it runs: after the mailbox's first look, before its long wait (D260), or for an unknown store (no taught link, no QR link) right after `portal_registry` (D259)       | built, live After a `missing_docs` try, BR-F13 and BR-F07 add the retry line and [🔎 Probar con Perunio]; the press works while the receipt is still `FETCHING_DOCS`, and a retry round leaves Perunio out (R-S5). |
| The store's issue stays open until its link is known      | unknown store, with `perunio` in the flow's chain: gap and BR-F02 question at once, open after Perunio brings the file (D259), as live flow A does; otherwise at BR-F07                                                                    | built, live                                                                                                                                                                                                        |
| On no: say so and try again later                         | BR-V01 says so, nothing downloads and a re-check later starts the chain; after the third BR-V07 offers [Reintentar]                                                                                                                        | built (D260)                                                                                                                                                                                                       |
| Always end with the digital PDF                           | with no PDF anywhere the receipt waits in `MANUAL_REQUIRED`; with SUNAT code 1 and a photo, Gastos makes its expense with the photo and the invoice marked missing, and a later PDF attaches to it (D260)                                  | built (D260)                                                                                                                                                                                                       |

### A sent PDF

When the sender sends a PDF, not a photo (read from the code on 2026-12-28). The owner's expected order: a digital
PDF is already what the bot looks for, so nothing should search for it again; flow B then needs only the XML, from
the store's site when the bot knows it, else the sender chooses between Perunio and sending it.

```mermaid
flowchart TD
    A[PDF arrives] --> B{"Page 1 has a text layer?<br/>(40 characters or more, R-2.15)"}
    B -- yes --> C[Fields parsed from the text, no OCR]
    B -- "no, a scan" --> D[Page rendered, then OCR]
    C --> E["QR on the page is read too;<br/>route, then the SUNAT check as for a photo"]
    D --> E
    E --> F{Flow}
    F -- "A: PDF only" --> G["Digital PDF: it is the document, no fetch (D261).<br/>A scan: the chain still looks for the digital one"]
    F -- "B: XML and PDF" --> H["Digital PDF in hand: the chain looks only for the XML (D261);<br/>BR-F07 names only what is missing;<br/>with SUNAT code 1 it also offers Perunio (BR-F32)"]
```

| The owner expects                                                  | Today                                                                                                                                                                                                                          | State |
| ------------------------------------------------------------------ | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------ | ----- |
| A digital PDF needs no OCR                                         | read from its text layer; a scan is OCR'd                                                                                                                                                                                      | built |
| The SUNAT check stays for a PDF (owner, 2026-12-28)                | checked like a photo (D243)                                                                                                                                                                                                    | built |
| Flow A: the sent PDF is the document, nothing searches for it      | a digital PDF skips the chain (D261); a scan still runs it                                                                                                                                                                     | built |
| Flow B: only the XML is looked for, from the store's site if known | a digital PDF in hand leaves the chain looking for the XML alone (D261)                                                                                                                                                        | built |
| Flow B, no XML found: the sender chooses Perunio or sends it       | BR-F07 offers [🔎 Probar con Perunio] after SUNAT code 1 (BR-F32); a sent XML alone completes it; after a Perunio try that failed, maybe charged (`missing_docs`), BR-F07 offers the button again with a charge warning (R-S5) | built |

## Flow A (RK EXPORT, Google)

The owner's company invoices. Only the PDF is required (D142); the result goes
to Google Drive and a Sheets row.

```mermaid
sequenceDiagram
    actor User
    participant WA as WhatsApp
    participant Bot as app (Worker)
    participant SUNAT
    participant Src as qr_url, portal, qr_link, Gmail inbox or Perunio
    participant Google as Drive and Sheets

    User->>WA: photo of the invoice
    WA->>Bot: webhook
    Bot-->>User: acknowledgement
    Bot->>Bot: extract (QR, OCR or PDF), route by buyer RUC
    opt validation on
        Bot->>SUNAT: existence check (validez API or apiperu)
    end
    Bot-->>User: summary with the flow
    Bot->>Src: fetch the official PDF
    Src-->>Bot: PDF
    Bot->>Google: upload to the flow's folder, upsert the Sheets row
    Bot-->>User: done, with the links (BR-D16)
```

With the sink of `config/example.yaml`, the flow's folder is the company's tray of the month,
`Facturas/<YYYY>/<MM>/Compras - Pagos/00_Por registrar`. Gastos then moves each file from there into its expense's
folder, or to `00_No es gasto` (D265, E-D882; see "Captured company receipts" in [platform-map.md](platform-map.md)).

## Flow B (CIGNIUM, Microsoft)

The owner's employer reimbursements. The PDF and the XML are required; the
result is a OneDrive folder, a row in the Excel template and a mail to HR.

```mermaid
sequenceDiagram
    actor User
    participant WA as WhatsApp
    participant Bot as app (Worker)
    participant Src as qr_url, portal, qr_link, Outlook inbox or Perunio
    participant MS as OneDrive and Excel
    participant Mail as Graph mail or laptop agent

    User->>WA: photo of the invoice
    WA->>Bot: webhook
    Bot-->>User: acknowledgement
    Bot->>Bot: extract, route by buyer RUC, check the reimbursement cap
    Bot-->>User: summary with the flow
    Bot->>Src: fetch the PDF and XML
    alt documents found
        Src-->>Bot: PDF and XML
    else chain exhausted (BR-F07)
        Bot-->>User: asks for the files
        User->>Bot: sends them
    end
    Bot->>MS: create the invoice folder, fill the Excel template
    opt mailer send: review (D194)
        Bot-->>User: the attachments as documents, then BR-D19 with the mail
        alt [Enviar]
            User->>Bot: Enviar (back to DELIVERING)
        else [Cancelar]
            User->>Bot: Cancelar holds the mail, invoice stays BATCHED
        end
    end
    Bot->>Mail: send the batch to HR (Graph, or a signed laptop job)
    Mail-->>Bot: sent, or laptop receipt
    Bot-->>User: done (BATCHED to DONE)
    User->>Bot: /pagado later links the payment (R-7.12)
```

See [platform-map.md](platform-map.md) for all flows, modules, sinks and the known gaps.

A third flow, `personal_dni`, takes boletas issued to the owner's DNI: it
fetches nothing and writes only a Sheets row (D143, D144).
