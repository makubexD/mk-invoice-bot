# Spec: ERP MVP 1 · SUNAT port and fetch by key

Roadmap: `docs/plan-erp.md`, phase E2. Contract with the library: `mk-sunat-api` `docs/contract-erp.md` (2026-11-30).
Mock-ups: "Catalog and SUNAT lookups, screen by screen", part B (reviewed by the owner, round 16, 2026-11-30).

MVP 1 gives the bot one doorway to SUNAT data through the `mk_sunat` library, and a second way into invoice capture:
the owner sends an invoice's key instead of a photo. Everything after the files arrive is capture as it is today.

## 1. Scope

| Phase | In scope | Waits for |
| --- | --- | --- |
| E2a `erp-sunat-port` | The `SunatPort` protocol and its fake (first step, merged on its own so E3a can start), its its `mk_sunat` adapter, the `perunio` fetcher in capture's fetcher registry, Perunio credit tracking, config and secrets | E1a merged; the adapter step also waits for a pinned `mk-sunat-api` tag (S1) |
| E2b `erp-sunat-key` | Fetch by key: the key in a text, the `fetch_key` step, its retry schedule, its texts, the admin notices about Perunio, the runbook | E2a and `feat/t3-fixes` merged (both edit `pipeline/intake.py`, `pipeline/fetch.py` and `rules/messages_es.py`) |

E2a edits no file the capture session is changing. E2b starts only after that session's branch is merged.

Out of scope, each moved to its first caller (the repo forbids a hook without a caller):

- `exchange_rate`: E5 (quotations).
- `list_register` (SIRE): a later "in SUNAT but not in Drive" check, not planned yet.
- Generic jobs (`jobs.invoice_id` nullable). Every E2 job belongs to an invoice. E3's recheck of unverified suppliers
  runs as a daily task instead (E-D016), so no phase needs generic jobs yet.
- SOL through `mk_sunat`. The bot keeps its own `sunat_sol` fetcher; the adapter runs with `sol_enabled=False` and
  receives no SOL secret (E-D017).

## 2. Requirements

| ID | Requirement |
| --- | --- |
| R-S1 | `invoicebot/sunat/port.py` defines `SunatPort`, a Protocol with `fetch_document(key: DocKey, kinds: frozenset[str]) -> Fetched` and `lookup_ruc(ruc: str) -> Taxpayer`, both async. Its frozen dataclasses mirror the contract's §2 types by name and field. Errors are the bot's own: `SunatInvalid`, `SunatNotFound`, `SunatUnavailable(retry_after: int \| None)`, `SunatBlocked(kind)` with kind `quota`, `auth` or `changed`. |
| R-S2 | Only `invoicebot/sunat/mk_adapter.py` imports `mk_sunat` (an import contract). It maps every contract error to an R-S1 error and builds `SunatConfig(providers=("perunio",), sol_enabled=False, perunio_api_key=…, timeout_seconds=…)`. |
| R-S3 | `invoicebot/sunat/fake.py` is a `SunatPort` over a fixed table of taxpayers and documents, loaded from a YAML file. It can be told to raise any R-S1 error for a given RUC or key. Tests use it; E3a uses it until config picks `mk_sunat`. |
| R-S4 | Config `sunat.port: fake \| mk_sunat` (default `fake`) picks the implementation; `sunat.fake_data` names the fake's file; `sunat.timeout_seconds` (default 20). The secret `perunio_api_key` is declared by the adapter scope `perunio` only. With `mk_sunat` chosen and the secret missing, startup fails with a clear error. With `env: production`, a flow that lists `perunio` while the port is `fake` fails at startup, naming the flow. |
| R-S5 | A fetcher named `perunio` joins `_fetcher_builders`. It builds a `DocKey` (`modo="recibido"`) from `FetchInvoice`, asks for the kinds the flow needs, and writes them to `out_dir`. Mapping: `SunatNotFound` → `NOT_FOUND`; `SunatUnavailable` → `TIMEOUT`; `SunatInvalid` → `NOT_FOUND` (the contract refuses it before any network call, so a retry cannot help); `SunatBlocked` → new reason `PROVIDER_BLOCKED`, final for this fetcher, so the chain moves on. It never raises for these. Once the download is paid, a storing failure or an oversized PDF ends this fetcher (`MISSING_DOCS`), so no retry pays again. |
| R-S6 | `config/example.yaml` puts `perunio` after `email_inbox` and before `sunat_sol` in the Mi empresa flow. The Trabajo flow gets it only after a test shows Perunio returns invoices addressed to another RUC (E-D018). The live config is the owner's; the runbook names the line to add. |
| R-S7 | After every Perunio download the adapter's `credits_left` is stored in `kv` (`perunio.credits_left`, with the time). Nothing user-facing in E2a; E2b reads it (R-S13). |
| R-S8 | A text from a capture person whose whole content is a key starts a fetch by key. Pattern: an 11-digit RUC, optional `tipo` (`01`, `03`, `07`, `08`), a series (4 characters, first a letter, upper-cased), a number (1 to 8 digits), separated by spaces or dashes, optional suffix `NC` or `ND`. It is tried after the existing text handlers (commands, edits, captcha, pinned field, teach answers) and only when none of them took the text. A database person's text never reaches capture (R-K21), so only the owner can use it. |
| R-S9 | Tipo: an explicit `tipo` wins; else `NC` → `07`, `ND` → `08`; else a series starting with `B` → `03`; else `01`. A RUC with a wrong length or check digit is refused with BR-K02 before anything is created. |
| R-S10 | A valid key creates the invoice as `importer.py` does: `create_invoice`, then `claim_natural_key`. A key already claimed answers with the existing duplicate text and creates nothing. Otherwise it saves a reading with `ruc_emisor`, `tipo`, `serie`, `numero` (source `clave`), enqueues `fetch_key` and acknowledges with BR-K01, in one transaction. |
| R-S11 | The `fetch_key` step calls `fetch_document(key, {"pdf"})`, stores the PDF as the invoice's file (as `download_media` does) and enqueues `extract`, so the invoice continues exactly like a PDF the owner sent. An invoice that already has a file is left alone (a retried job does nothing twice). |
| R-S12 | `fetch_key` outcomes: `SunatNotFound` → BR-K03 with "✏️ Corregir", "📎 Te envío el PDF", "✖️ Anular", invoice waits; `SunatUnavailable` → BR-K04 the first time, then retry every `sunat.key_retry_minutes` (default 30) until `sunat.key_retry_until` (default 18:00 the next day); past that, BR-K05 with "🔄 Reintentar", "📎 Te envío el PDF", "✖️ Anular"; `SunatBlocked` → BR-K05 at once, plus the admin notice; the invoice waits for the person's "Reintentar", nothing is queued. "Te envío el PDF" and "Anular" reuse the existing upload and cancel handlers. |
| R-S13 | Admin notices, sent once per event to the admin, never to the sender: credits fall to `sunat.perunio_low_credits` (default 20) or below → BR-F24 (once until credits rise above it); `SunatBlocked(quota)` → BR-F25; `(auth)` → BR-F26; `(changed)` → BR-F27. After `quota` or `auth`, Perunio is skipped (fetcher and `fetch_key`) until a later call succeeds or the admin taps "Probar" or "Ya recargué", which runs one test call. |
| R-S14 | The summary's source line names the official PDF and the provider: `🔎 Leído de: PDF oficial (Perunio)`. The values come from the PDF's text layer, so no ⚠️ Revisa appears for fields the text gives. |
| R-S15 | Tests: the fake for every outcome; the adapter against `mk_sunat` with its HTTP mocked (no network in tests); the key parser with the cases in §4; fetch by key end to end on Telegram and WhatsApp payloads, for found, not found, unavailable then found, unavailable past the deadline, and duplicate. |

## 3. Data

No migration. Credits and the "Perunio skipped" flag live in `kv`. Fetch by key uses the existing `invoices`, `files`,
`jobs` and `messages` tables; `fetch_key` is a new step name in `pipeline/steps.py`.

## 4. Key parser cases

| Text | Result |
| --- | --- |
| `20000000001 E001-40` | RUC 20000000001, tipo 01, E001, 40 |
| `20000000001-01-E001-00000040` | same |
| `20000000001 e001 40` | same |
| `20000000001 B001-7` | tipo 03 |
| `20000000001 E001-12 NC` | tipo 07 |
| `20000000001 07 F001-3` | tipo 07 |
| `2000000002 E001-40` | BR-K02 (10 digits) |
| `20000000002 E001-40` (check digit should be 1) | BR-K02 |
| `E001-40` | not a key (no RUC): existing handling |
| `20000000001 E001-40 gracias` | not a key: existing handling |

## 5. Texts

New ids follow the capture catalog (`rules/messages_es.py`, `specs/06-business-rules.md`).

| Id | Text |
| --- | --- |
| BR-K01 | 📥 Recibido. Busco {tipo_name} {serie}-{numero} de RUC {ruc} (#{id}). |
| BR-K02 | Ese RUC no es válido ({reason}). Envíame la clave de nuevo. |
| BR-K03 | ❗ SUNAT no tiene {tipo_name} {serie}-{numero} de RUC {ruc}. ¿La clave está bien? |
| BR-K04 | ⏳ Perunio no responde ahora. Lo intento de nuevo cada {minutes} min hasta {until} y te aviso. Puedes seguir enviando otros. |
| BR-K05 | ❗ #{id} · No pude obtener {serie}-{numero} de RUC {ruc}. Intenté:\n{tried} |
| BR-F24 | ⚠ Perunio: quedan {credits} créditos (aviso bajo {threshold}). |
| BR-F25 | ❗ Perunio sin créditos. Paré las búsquedas por clave hasta que recargues; toca "Ya recargué" cuando lo hagas. |
| BR-F26 | ❗ Perunio rechazó la clave de acceso. Paré las búsquedas. Revisa la clave en el servidor y toca "Probar". |
| BR-F27 | ❗ La respuesta de {source} cambió de forma y ya no la entiendo. Paré esas consultas hasta que se corrija mk-sunat-api. |

`{reason}` is "tiene {n} dígitos; debe tener 11" or "el dígito verificador no cuadra". `{tipo_name}` is "la factura",
"la boleta", "la nota de crédito" or "la nota de débito". `{until}` is "mañana a las 18:00" or "hoy a las HH:MM".

## 6. Decisions

| Id | Decision |
| --- | --- |
| E-D015 | Fetch by key goes straight to the port (one Perunio credit per PDF). The mailbox search needs the invoice's date and total, which a key does not carry; photos keep the free order (QR, portal, Gmail, then Perunio, then SOL). Against traceability row 89 (Drive cache → Perunio → SOL): the cache step is `claim_natural_key`, since an invoice already captured is already in Drive and answers as a duplicate; SOL is not tried by key in MVP 1, because the bot's SOL flow is the photo chain's browser fetcher and BR-K05 already offers "Te envío el PDF". SOL by key is added if the E2b runbook's first month shows Perunio missing invoices. |
| E-D016 | No generic jobs in MVP 1. Every E2 job has an invoice; E3's supplier recheck is a daily task. Generic jobs arrive with their first caller. |
| E-D017 | The bot keeps its `sunat_sol` fetcher and its secret rules; `mk_sunat` runs with Perunio only. One SOL implementation, and SOL secrets stay inside the one adapter that may hold them. |
| E-D018 | Perunio joins the Trabajo flow only after a test with one real employer invoice shows it can return it. Until then only Mi empresa. |
| E-D019 | The key is read from plain text (owner, round 16); there is no Menú command. A text that is not wholly a key is never treated as one, so ordinary replies are safe. |
| E-D020 | Perunio problems that need the admin (quota, rejected key, changed response) stop further Perunio calls until a call succeeds or the admin asks for a test, so credits and errors are not burned in a loop. |
