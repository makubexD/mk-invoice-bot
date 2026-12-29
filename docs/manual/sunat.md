# SUNAT, the padrón and Perunio

Padrón refresh, Perunio, the SUNAT port.

Shared shell variables (`LIVE_ROOT`, `APP`) and what **reload** means are defined in [the manual index](README.md#conventions).

## 9. Refresh the padrón by hand

The app refreshes it weekly, at `sunat.padron.refresh_cron`. A missed or failed week is caught up once a day after
that time of day until it succeeds, including right after a start (D239). A failed refresh shows up as a
`padron refresh failed` warning in the logs, with its reason. A padrón never loaded waits for the weekday.

To see when it was last loaded, for example before a deploy:

```sh
podman exec "$PG" psql -U invoicebot invoicebot -Atc "SELECT value FROM kv WHERE key = 'padron.ruc_loaded_at'"
```

The import keeps the RUC file's address columns and records its load time; `--download` and
`import_padron.py <zip>` both do. Only the RUC file is downloaded: the anexo file is not needed (E-D059). After the
first deploy with the SUNAT adapter, run `--download` once: until a RUC file is loaded with its load time, every RUC
lookup answers "SUNAT no responde" and new suppliers are saved unverified.

Do not deploy during a padrón refresh: an old image's swap after the migration leaves `padron` without its address
columns until the next refresh.

**Before the first refresh with address columns, check the host's free disk** (`df -h` on the Postgres volume). The
RUC file is 1.6 GB unzipped, the table grows by its address columns, and the refresh builds a full staging copy
before the swap, so leave at least twice the current `padron` table size free:

```sh
podman exec "$PG" psql -U invoicebot invoicebot \
    -c "SELECT pg_size_pretty(pg_total_relation_size('padron'))"
```

(`$PG` is the Postgres container, as in [§20](#20-perunio-r-s6-r-s7-e-d018).)

1. `podman exec "$APP" python scripts/import_padron.py --download`
2. It prints `rows: <n> skipped: <m>`. `error: padron refresh failed: size` means the ZIP is bigger than
   `sunat.padron.max_mb`. `status` means SUNAT did not answer 200.
3. For a ZIP you downloaded yourself, copy it in with `podman cp`, then run
   `podman exec "$APP" python scripts/import_padron.py /data/<file>.zip`.

## 20. Perunio (R-S6, R-S7, E-D018)

The `perunio` fetcher downloads an invoice's PDF and XML from SUNAT through the Perunio provider. Each download uses
Perunio credits.

1. **Store the API key ([§5](accounts.md#5-rotate-secrets-and-the-github-app-key)).** Put the key in the age store as `perunio_api_key`. Only the Perunio adapter can read
   it (scope `perunio`). Never paste it into a chat, the repo or a shell variable.
2. **Turn on the real port.** In the live config, under `sunat:`, set `port: mk_sunat`. With `port: fake`, the
   fetcher never calls Perunio, and in production the app refuses to start while a flow lists it. A choice made in `/admin` → "SUNAT" overrides `port`
   for downloads: with it set, on or off, nothing is downloaded and the app starts without the key. Press **Original**
   there to follow the file.
3. **Add the fetcher to Mi empresa.** In the live `personal_google` flow, put `perunio` before `manual`:

   ```yaml
   fetchers: [qr_url, portal_registry, qr_link, email_inbox, perunio, manual]
   ```

   In the chain, `perunio` runs only after SUNAT answers code 1 for the receipt (D250). With the SUNAT check off it
   never runs from the chain. For a store with no portal and no taught link it runs right after `portal_registry`
   (D259); any other receipt asks it after the mailbox's first look, before the mailbox's long wait (D260).

   Then **reload**. Store the key first: with `port: mk_sunat`, a flow that lists `perunio` and no `perunio_api_key`,
   the app does not start (`SecretMissing`).

4. **Read the credits left.** `/admin` → "SUNAT" shows them, with a warning at `sunat.perunio_low_credits` or
   fewer. The app stores what Perunio reports after each download; to read it from the server:

   ```sh
   PG=$(podman ps -q --filter label=com.docker.compose.project=invoicebot-live \
       --filter label=com.docker.compose.service=postgres)
   podman exec "$PG" psql -U invoicebot invoicebot \
       -c "SELECT value FROM kv WHERE key = 'perunio.credits_left'"
   ```

   The value holds `credits` and `at`, the time of the last download. No row means no download yet.

5. **When Perunio blocks.** If the credits run out, the key is refused or Perunio's answer changes shape, the app
   stops calling Perunio and tells the admins (see the notices below). BR-F07 then lists the fetcher as
   "parado; ya avisé al administrador".
6. **Trabajo stays as it is.** Leave `perunio` out of the `work_microsoft` flow until a one-invoice test with the work
   RUC passes (E-D018).
   Without it, the sender can still choose Perunio for one invoice: when the XML is not found, BR-F07 shows
   [🔎 Probar con Perunio] after SUNAT code 1 (D261, BR-F32). That press is the one-invoice test; it asks for the XML only
   and may spend a credit for nothing if Perunio cannot return an invoice addressed to the work RUC.

### Fetch by key (R-S10 to R-S13)

The owner can type a document's key instead of sending a photo, and the bot asks Perunio for the official PDF. The
message holds the issuer's RUC, the series and the number, and nothing else:

| Typed                          | Read as                   |
| ------------------------------ | ------------------------- |
| `20000000001 E001-40`          | factura (tipo 01) E001-40 |
| `20000000001-01-E001-00000040` | the same                  |
| `20000000001 e001 40`          | the same                  |
| `20000000001 B001-7`           | boleta (tipo 03)          |
| `20000000001 E001-12 NC`       | nota de crédito (tipo 07) |
| `20000000001 07 F001-3`        | nota de crédito (tipo 07) |

A RUC with the wrong length or check digit gets BR-K02. Text with no RUC, or with extra words, is not a key.

**Answers to the sender:**

- **BR-K01:** the key was taken and the document is being looked up.
- **BR-K02:** the RUC is not valid; send the key again.
- **BR-K03:** SUNAT has no such document. Buttons: correct the key, send the PDF, or cancel.
- **BR-K04:** Perunio does not answer; the bot keeps trying and the sender can send other invoices.
- **BR-K05:** the document could not be had, with the reason. Buttons: retry, send the PDF, or cancel.
- **BR-K06:** asks for the corrected key.
- **BR-K07:** no Perunio key is stored (or the owner set "SUNAT" in `/admin`, on or off), so nothing is downloaded by key; send the photo or the PDF.

**Retries.** While Perunio does not answer, the fetch is tried again every `sunat.key_retry_minutes` (default 30)
until `sunat.key_retry_until` (default 18:00, owner's timezone) of the next day, and then ends with BR-K05.

**A PDF while it waits.** During those retries a PDF with no quoted message goes to the waiting key invoice, not to a
new one. With another invoice also waiting for a file, the bot asks which one (BR-D14).

**Admin notices.** Each is sent once per event to the admins, never to the sender:

- **BR-F24:** the credits fell to `sunat.perunio_low_credits` (default 20) or below. Sent again only after the credits
  rise above that level and fall once more.
- **BR-F25:** no credits left. Button "✅ Ya recargué".
- **BR-F26:** Perunio refused the API key. Fix the key ([§5](accounts.md#5-rotate-secrets-and-the-github-app-key)), then "🔁 Probar".
- **BR-F27:** Perunio's answer changed shape. Wait for the `mk-sunat-api` fix, then "🔁 Probar".

After BR-F25, BR-F26 and BR-F27 the app calls Perunio no more. Either button, pressed by an admin, allows the calls
again and tests them by retrying the newest key invoice that stopped on the block (BR-F28 names it). When none is
waiting, the next search is the test. A block that comes back sends its notice again.

**Reading the state.** The skip flag and the low-credit marker are rows in `kv` (with `PG` from step 4):

```sh
podman exec "$PG" psql -U invoicebot invoicebot \
    -c "SELECT key, value FROM kv WHERE key IN ('perunio.skipped', 'perunio.low_notice')"
```

`perunio.skipped` holds the block's kind and time; no row means Perunio is in use. `perunio.low_notice` holds the
credit reading that sent BR-F24.

Fetch by key through SOL is not offered yet: it waits for the first month of Perunio use (E-D015).

## 22. SUNAT port (R-S1, R-S4, R-S5)

- `sunat.port: mk_sunat` looks taxpayers up with no key. `perunio_api_key` is needed only for downloads ([§20](#20-perunio-r-s6-r-s7-e-d018)).
- `sunat.timeout_seconds` is the limit for downloads; `sunat.lookup_timeout_seconds` is the limit for lookups
  (default 5).
- When SUNAT answers code 0 (receipt not registered), the invoice waits in `VALIDATING` and no download runs, Perunio
  included. The daily re-check asks again: code 1 or 3 starts the fetch chain; if the last re-check still finds nothing,
  the admins are told and the invoice goes to `MANUAL_REQUIRED` (BR-V01, BR-V07, D260).
- A sender can also run Perunio alone for the XML of one waiting invoice with `/perunio <id>` (BR-F32, BR-F33, D261). It
  needs a real port, the key and the SUNAT switch not set to off; it may spend a credit.
- `<data_dir>/tmp/<invoice_id>/perunio-paid/` holds downloads already paid for. A retry reuses them, and they are
  removed with the invoice's folder: never delete it by hand while the invoice is open.
- Housekeeping removes `tmp/<invoice_id>/` once the invoice is terminal, with three exceptions. A `DONE`
  invoice whose flow has a OneDrive folder keeps its PDF and XML, which a resend attaches (R-7.8). A `FAILED` invoice started
  from a typed key keeps all its folders, so a retry does not pay again (E-D075). A `CANCELLED` or other `FAILED`
  invoice whose folder holds `perunio-paid/` keeps only that folder, for 30 days after its last update (E-D077).
