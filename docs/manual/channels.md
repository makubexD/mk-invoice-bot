# Channels: Telegram and WhatsApp

The Telegram bot, the WhatsApp webhook and a new Business Account.

Shared shell variables (`LIVE_ROOT`, `APP`) and what **reload** means are defined in [the manual index](README.md#conventions).

## 11. Telegram bot (D179, D186)

The bot belongs to the owner's personal Telegram account. Senders see only the bot, never the owner's number. The
roadmap's "T2 owner setup" (`docs/plan-telegram.md`) has the reasons for each step.

1. **Protect the owning account (recommended).** In Telegram: Settings → Privacy and Security → Two-Step Verification,
   with a password and a recovery email.
2. **Create the bot.** In `@BotFather` send `/newbot`, a display name and a username ending in `bot`. The username is
   public and cannot be changed.
3. **Store the secrets ([§5](accounts.md#5-rotate-secrets-and-the-github-app-key)).** Put BotFather's token in the age store as `telegram_bot_token`, then delete
   BotFather's message. Make `telegram_webhook_secret` with
   `uv run python -c "import secrets; print(secrets.token_urlsafe(32))"`. The app refuses a secret shorter than 32
   characters or outside `A-Z a-z 0-9 _ -` (D184). Never paste either value into a chat, the repo or a shell variable.
4. **Close the bot to groups.** In BotFather: `/setjoingroups` → Disable. Optional: `/setdescription` and
   `/setcommands`.
5. **Every sender presses Start.** Each sender opens `t.me/<username>` and presses **Start**. A bot cannot write
   first: until a sender has pressed Start, a send to them fails for good (403).
6. **Collect the sender ids** before any webhook is set (Telegram keeps the messages until then). The command reads
   the live config, so first set the `telegram` channel to `enabled: true` there and **reload**; no profile needs a
   `telegram_user_id` yet. Then:

   ```sh
   podman exec "$APP" invoicebot telegram ids
   ```

   It prints `<id> @<username>` per sender. Put each id in its profile as `telegram_user_id` in the live config,
   then **reload**. `a webhook is set` means step 7 already ran: run
   `telegram webhook --delete`, send a message to the bot, and try again.

7. **Register the webhook.** The Funnel must serve `/webhook/telegram` (`deploy/README.md` § 5). Then:

   ```sh
   podman exec "$APP" invoicebot telegram webhook --url https://<machine>.<tailnet>.ts.net/webhook/telegram
   podman exec "$APP" invoicebot telegram webhook --info
   ```

   `--info` should show the URL, `pending: 0` and `last_error_message: -`. Send `/ayuda` to the bot to confirm.

8. **Rotate the token.** In BotFather: `/revoke`. Store the new token ([§5](accounts.md#5-rotate-secrets-and-the-github-app-key)), **reload**, and run step 7 again.
9. **Lost owning account.** Create a new bot (steps 2–7) and tell every sender the new username. The old bot is no
   longer reachable.

**Photos that read well (BR-E01, D198).** A receipt photographed on a plain, dark background reads best; wood grain,
patterned cloth or other papers around it make OCR harder. In Telegram a photo sent as a file (📎 → File) keeps its
full size, while a normal photo is resized to about 1080 px, which can leave the QR too small to read.


## 23. WhatsApp: the webhook and a new Business Account (D237)

The webhook watch (`deploy/README.md` § 5) keeps the Meta app's callback on the current tunnel, so there is nothing to
set in Meta's dashboard after a tunnel restart. By hand:

```sh
podman exec "$APP" invoicebot whatsapp webhook --info
podman exec "$APP" invoicebot whatsapp webhook --url https://<host>/webhook/whatsapp
```

`--url` keeps the subscribed fields, adds `messages`, and retries for about a minute while Meta cannot reach a new
tunnel. A refused token, permission or request fails at once (a wrong verify token takes the minute). One callback
serves every number and account of the app.
Exit 4 means the config has no WhatsApp channel.

**Every new WhatsApp Business Account must be subscribed to the app, once.** Without it, real messages never arrive,
although the **Test** button in Meta's dashboard works. Use the account's id (not the phone number id) and a token
that manages it. The token goes through stdin, so it is not in the process list or the shell history:

```sh
read -rs WA_TOKEN
printf 'Authorization: Bearer %s\n' "$WA_TOKEN" |
  curl -sS -H @- -X POST "https://graph.facebook.com/<graph_api_version>/<waba id>/subscribed_apps"
```

It answers `{"success": true}`. The same command without `-X POST` lists the subscribed apps. Then `unset WA_TOKEN`.

### Compras (`purchases`)

Off until the owner turns it on: [turn-on.md](turn-on.md), step 9. The code requires `operations_folder_id`, `mail` and the Drive account; the turn-on order also
expects `expenses` and `bank` working first (turn-on.md, step 9) (P1 to P8 of `specs/erp/mvp2b/spec.md`).

### Embarques (`exports`)

E6 covers the container from the confirmation to the DAM that closes it. For a booking with a mail thread the bot
offers "Enviar"; without one it gives the text to copy and "Ya los envié" records it.

**The forwarder's mail** needs the company mailbox (the same one Ventas sends from) and, in /admin, "Ajustes",
"Embarques", "Correos de agencia". A mail from one of those addresses is linked by its thread or its booking number;
otherwise the bot asks which operation it is. What a mail says (date, unit, files) changes nothing until someone taps.
Before the first "Enviar", read the recipients on the screen: ⚠ marks an address the thread did not have before.
The load notice has "Enviar" only when the supplier's contact has an email on its card.

- **Enable** it by adding `exports` under `enabled`, with `sales` also on and `operations_folder_id` set. Without
  either, `exports` stays off and the other modules start. Check the file, restart and publish the Menú (steps 1
  and 2 above). Its settings are changed in /admin.
- **Area `contenedor`** is for a customer's representative: they may only confirm that customer's container. Add the
  person in /admin with that area, then link them with "Quién confirma" on the question about the container. Staff
  who run the operation hold `embarques`.
- **Anexo codes:** a loading branch needs one of the company's `company_anexos` (see Catalog) to be the origin of a
  guide. Without it the guide step stays blocked until the code is saved on the branch.

Rollback: before going back to an image without this module, remove the area `contenedor` from whoever has it
("Permisos"); the older image has no title for it and fails on that person's screens.

The guide check never marks a digits-only seal as different: read it yourself on the PDF.

Before the first packing list (P4), once:

1. In /admin, "Mensajes", fill EM-301 (letterhead, at most 4 lines) and EM-304 (seller, at most 6). Until
   EM-304 is filled the bot makes the Sheet and answers EM-083 for the seller's cell, with no PDF.
2. In /admin, "Ajustes", "Embarques", send the logo, header art and signature: PNG or JPEG, at most 3 MB and
   4000 pixels a side. Send one with a transparent background as a file, not as a photo.
3. The Carlito and Liberation fonts must be installed where the bot runs; the container image has them.

The list's Sheet and PDF are in the quotation's `4_Documentos`. A change typed in the Sheet is printed by
"Nuevo PDF". "Corregir" and a new ticket rewrite only the lines and the gross total.

After "Ya los envié" the proforma takes no new version. A closed operation only takes files.
