# Capture: portals, stores, template, mail flows

Portals and stores, the Excel template, gap issues, mail modes, forgetting an invoice, bounces.

Shared shell variables (`LIVE_ROOT`, `APP`) and what **reload** means are defined in [the manual index](README.md#conventions).

## 2. Add a portal and a store

Use this for a gap issue of kind `PORTAL_MISSING`, or for a new issuer.

1. In the ops repo, add `stores/<ruc>.yaml` and, for a new portal, `portals/<key>.yaml` with
   `status: active`. Start from an existing file.
2. Open a pull request there. Its `Stores check` runs `check_config.py --pr` over the whole directory with a pinned
   bot commit and blocks a portal that is not `active`. To run it yourself: `uv run python scripts/check_config.py
--directory <ops repo clone> <config.yaml>`. It must exit 0.
3. After the merge, run `deploy-live.sh --config "$LIVE_ROOT/config/config.yaml"`: it fetches the ops repo into
   `$LIVE_ROOT/ops-repo`, checks the new cards (the files stay mode `0644`) and **reloads**.
4. What happens next: on the restart, each `PORTAL_MISSING` gap whose RUC now has an `active` portal is fixed. Its
   invoices go back to `FETCHING_DOCS`, and each sender gets BR-F12. Once an invoice gets past the fetch, the gap
   closes and its GitHub issue is commented and closed. If the fetch fails again, the gap goes back to `reported`,
   without a second issue.

### A portal with an image captcha (D209)

The sender reads the captcha; the bot never guesses it. In the portal file:

```yaml
captcha:
  image: "img[src*='CaptchaImage.axd']" # the captcha picture
  input: "#ctl00_bodyContentPlace_txtCaptcha" # the box its text is typed into
  solver: [user]
```

1. Find the two selectors in the browser's inspector on the consult form: `image` is the `<img>` (or element) that
   shows the captcha, `input` the text box beside it. Prefer a stable id or a `src` fragment over a position.
2. Measure how long the site keeps a captcha valid: open the form, wait, then submit a right answer (the PEBSA spike
   in `specs/spikes/portal-guide.md` found 180 to 240 s). `retrieval.captcha.ask_user_timeout_s` in `config.yaml` must
   stay below that, with margin for the replay (150 s for PEBSA). It is one setting for every portal, so the shortest
   captcha life wins. Write the measured value in the portal file as `captcha.life_s` (at least 30; PEBSA has 180):
   `check_config.py` fails when an active portal's `life_s` is not longer than `ask_user_timeout_s`.
3. What the sender sees: the captcha picture with BR-F18, and a reply with the text resumes the search. A malformed answer
   gets `BR-F20_shape` and may answer again; a rejected one gets BR-F20 and a new picture, up to `ask_user_tries` asks
   in the round, after which the chain moves to the next fetcher. No answer within
   `ask_user_timeout_s` gives BR-F05 and the next fetcher. An answer after that gets BR-F19.

### A portal that asks for the buyer, or serves a zipped XML (D218)

A form that requires the buyer's document takes `{num_doc_adq}` in a field, and `{doc_adq_label}` for its type: map
each SUNAT document type to the site's option text in `doc_adq_labels: { "6": "RUC", "1": "DNI" }`, as `tipo_labels`
does for the tipo (`portals/apisunat.yaml` in the ops repo). An invoice without a buyer, or with a type the map lacks, fails
that portal's fetch as a technical failure. An XML download that comes as a zip needs no setting: the helper opens
it, takes its one `.xml` entry within the XML size limit and the zip limits, and rejects anything else.

## 3. Install or replace the Excel template (D86, R-7.10)

Use this for a gap issue of kind `TEMPLATE_INVALID`, or when the reimbursement form changes. The template is the
owner's own file: it never goes in git (D86).

1. Build a blank template from a filled form: clear the values of the cells the `excel_template` sink writes
   (`cells:` in `config.yaml`) and the cached values of the formulas that read them. Keep the formulas, styles and
   labels. The sheet name must match the sink's `sheet`, and the file must have no macros.
2. Copy it into the live `appdata` volume:

   ```sh
   VOL=$(podman volume inspect invoicebot-live_appdata --format '{{.Mountpoint}}')
   podman unshare sh -c "mkdir -p '$VOL/templates' && cp reembolsos.xlsx '$VOL/templates/' \
       && chown -R 10001:10001 '$VOL/templates' && chmod 0640 '$VOL/templates/reembolsos.xlsx'"
   podman exec "$APP" test -r /data/templates/reembolsos.xlsx && echo readable
   ```

3. Put the output of `sha256sum reembolsos.xlsx` in the sink's `template_sha256` in
   `$LIVE_ROOT/config/config.yaml`, then **reload**.
4. What happens next: on the restart, the `TEMPLATE_INVALID` gap for that sink is fixed because its entry changed, and
   each invoice it parked goes back to delivery (D157). A template whose hash does not match parks them again with
   BR-D02.

## 4. Set a portal to `broken`

Use this when a portal's site changed and every fetch fails.

1. Set `status: broken` in `portals/<key>.yaml` of the ops repo by a pull request, then deploy it as in section 2.
   The `Stores check` fails that pull request on purpose (R-11.6), so the owner merges it with that one red check
   (the bot's alert is the reason). The bot stops calling that portal (`PORTAL_INACTIVE`), and its invoices go to
   the next fetcher or to `MANUAL_REQUIRED`.
2. To fix it, update the portal's file in a pull request, set it back to `active`, deploy as in section 2. A `PORTAL_BROKEN` gap is fixed only when the portal is `active` and its entry changed (D157).

## 6. Handle a gap issue

The bot opens one issue per gap in the ops repo and sends a daily digest. `/gaps` in chat lists the open ones.
The digest names an open gap again every 7 days (`gaps.realert_days`) until it is fixed, closed or ignored (D257).

1. Read the issue's kind and subject.
2. Fix it by kind:
   - `PORTAL_MISSING`: [section 2](#2-add-a-portal-and-a-store). No fix is needed when the bot learned the store's
     own link: the gap and its issue close by themselves at the next receipt that link fetches (D257).
   - `PORTAL_BROKEN`: [section 4](#4-set-a-portal-to-broken).
   - `TEMPLATE_INVALID`: [section 3](#3-install-or-replace-the-excel-template-d86-r-710).
   - `PARSER_MISS` and `UNROUTED_BUYER`: these never resume on their own. Fix the parsing rules or the routing
     rules, then handle the parked invoices by hand. A `PARSER_MISS` gap and its issue close by themselves when a
     later receipt of that issuer is read whole (D257).
3. A fix you don't want to make: send `/gap ignorar <fingerprint>` in chat (the fingerprint is the code `/gaps` shows on each line). The bot stops reporting that gap.

## 12. Switch a flow's mail between review, if_doubtful and auto (D194, D203)

A flow's mailer sink has `send: review`, `send: if_doubtful` or `send: auto` (the default). With `if_doubtful` (the
live flow B after 9z8), a mail is held for review exactly as with `review`, but only when a field still needs review
(the summary's "⚠️ Revisa" set, or a missing required field); BR-D19 then names those fields. A fetched SUNAT XML that
matches the invoice confirms the fields it agrees with first (D202), so most mail goes out at once. With `review`, `deliver` files the folder and
the Excel as usual, then posts the attachments as documents and BR-D19 with the mail's To, Cc, subject and body.
Nothing is sent until the owner taps **[Enviar]**; **[Cancelar]** only holds the mail, and the invoice stays filed. A
held mail has no reminder and no timeout; `/estado` shows it. With `auto`, the mail goes out at once, as before.

1. **Switch.** Set `send: review`, `send: if_doubtful` or `send: auto` under the flow's `kind: mailer` sink in the live config, then
   **reload**. The change applies to the next delivery; a mail already waiting for review keeps waiting.
2. **Review a batch prepared earlier.** A flow B invoice that is `BATCHED` with a `prepared` batch, no laptop job and
   a flow now on `review` or `if_doubtful` (for example a dry_run draft written before the switch) goes through review with
   `/revisar <n>`, sent by an admin. The bot answers at once, then posts the review as in step 1. Anything else
   answers BR-D22. The new image publishes `/revisar` in the admin's Telegram menu by itself when it starts
   (R-A31); run `invoicebot telegram commands` ([§11](channels.md#11-telegram-bot-d179-d186)) only for a menu that still looks wrong.
3. **Going back to `auto`** does not send a mail that is waiting: tap [Enviar] on it first, or it keeps waiting.

## 13. Forget an invoice (D196)

For an emergency, or to send the same invoice again from a clean slate. It runs on the host, never from the chat.
Only a `DONE`, `CANCELLED` or `FAILED` invoice can be forgotten; cancel a running one with `/cancelar` first. A held
mail (`BATCHED`, waiting for [Enviar], D194) can be forgotten too: with `--yes` it is set `CANCELLED` first (BR-D23),
so a later [Enviar] sends nothing (D204). The dry run says it is held. Don't tap [Enviar] or `/revisar` while it
runs: with `--drive` the folder would already be gone when the re-check refuses.

```sh
podman exec "$APP" invoicebot invoice forget <id>                       # dry run: prints the plan, changes nothing
podman exec "$APP" invoicebot invoice forget <id> --yes                 # release its key only
podman exec "$APP" invoicebot invoice forget <id> --drive --purge --yes # delete its folder, files and rows
```

- **No flag** releases the invoice's natural key (BR-E04), so the same invoice is accepted again. The row, its
  history and its drive folder stay. It can no longer be resent, so the next daily housekeeping removes its host PDF
  and XML.
- **`--drive`** deletes the invoice's OneDrive folder (`flow_data.folder_path`, `_Sent` included) through the bot's
  own Graph access. Flow A (Sheets) is not covered: delete its row and folder by hand.
- **`--purge`** removes its host files (`tmp/<id>/`, `mail/<id>/`, `mail/<id>.eml`, `docs/<id>/`, `captchas/<id>/`, its photos) and
  deletes its database rows. `--purge` is refused (exit 2) for an invoice that is part of a payment; release its key
  without `--purge`.
- **An early Sheet row** (flow A, filed before the PDF arrived, D251) is not removed by `--purge`. The report ends
  with a `sheet:` line naming its Clave and flow: delete the row and its Drive files by hand. If a resend now holds
  that Clave, the line says so instead; check before removing anything.
- The drive goes first, then the files, then the database. A drive failure stops before anything else changes, and
  a rerun is safe.
- With `--drive --purge`, the month's next filing reuses the freed sequence number (D88); with `--drive` alone it
  does not, since the invoice still holds its number.
- A mail that was sent stays sent: nothing recalls it.

## 14. Choose the documents a flow keeps for the chat (D206)

The final message of a flow carries **[📎 Ver documentos]** when the flow lists `chat_documents` and at least one of
those files was kept at completion. The press posts each kept file as a document, in name order (BR-D24).

1. **Set them.** Under the flow in the live config, list any of `photo`, `pdf`, `xml` and `excel`, e.g.
   `chat_documents: [pdf, xml, excel]`; `excel` needs the flow to have a `kind: excel_template` sink. An empty list
   (the default) means no button. **Reload**; the change applies to invoices completed afterwards.
2. **Where they are.** `/data/docs/<invoice_id>/` inside the app container (`podman exec "$APP" ls /data/docs/<id>`), written when
   the invoice completes.
3. **How long they stay.** Housekeeping removes a finished invoice's folder once its last update (`updated_at`) is
   `ops.retention_days.chat_documents` days old (default 30). A press after that answers BR-D25 with the folder link.
   `invoice forget --purge` ([§13](#13-forget-an-invoice-d196)) removes the folder at once.

### What a flow downloads (Q48)

A flow's `required_docs` in `config.yaml` says which documents capture fetches of each invoice. The owner can override
it from the chat, with no restart: `/admin` → "Ajustes" → "Captura", pick a flow, then "Solo el PDF", "Solo el XML" or
"El PDF y el XML". Only flows that have fetchers are listed. The choice is stored per flow and applies at the next
fetch; "Original" drops it and goes back to the file's `required_docs`. The card warns when a sink of the flow (the
OneDrive folder, or a mailer's `attach`) expects a kind the choice would not download.

## 15. When a mail bounces (D207)

An `smtp` send (flow B live) can be accepted and then bounce. The bot watches the sending account's inbox for the
delivery report and tells the sender in the chat.

1. **What the sender sees.** BR-D26: the mail to `{to}` bounced with `{status}` (the report's code, `sin código` when
   it has none), and a draft of the same mail is waiting in Outlook: **[✉️ Abrir borrador]** opens it, the owner fixes
   the address with ✏️ and sends it. BR-D27 says the same without a draft (no Sent copy, too big, or Graph refused):
   resend it from Enviados. The batch is `bounced`, the invoice stays `DONE` and the folder loses `_Sent`.
2. **After the resend.** **[Ya lo envié]** sets the batch `sent` again, answers BR-D08 and puts `_Sent` back. A
   second press answers BR-S02. Each bounce is reported once.
3. **The limits** (`limits` in the live config, seconds): `bounce_check_after_s` (120) until the first check,
   `bounce_check_every_s` (300) between checks, `bounce_watch_s` (1800) after the send, when the watch ends with
   `bounce watch clear` in the journal.
4. **`bounce watch blocked`.** A WARNING with `invoice_id` and `status`: `auth_required` (the account lacks
   `Mail.ReadWrite`, see below), `no_reader` (the flow has no `smtp` mailer), or Graph's HTTP status. That invoice's
   watch ends there; the mail was already sent, so nothing else changes.
5. **The sign-in.** The watch reads the inbox and writes the draft with `Mail.ReadWrite`, new with D207. Run [§1](accounts.md#1-re-authorize-google-and-microsoft)'s
   `auth-microsoft --account personal` once after the deploy that brings it.
