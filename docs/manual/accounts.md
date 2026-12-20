# Accounts and secrets

Re-authorize Google and Microsoft, rotate secrets and the GitHub App key.

Shared shell variables (`LIVE_ROOT`, `APP`) and what **reload** means are defined in [the manual index](README.md#conventions).

## 1. Re-authorize Google and Microsoft

The bot asks for this with BR-D01: a revoked or expired token parks the invoice in `PENDING_AUTH`.

**Microsoft** (device code, runs inside the live app):

1. `podman exec -it "$APP" invoicebot auth-microsoft --account personal`
2. Open the URL it prints, enter the code and sign in with the owner's account.
3. An account an `smtp` mailer uses (D205, the live flow B) then prints "a second code adds sending through SMTP"
   and a second URL and code: sign in again with the same account. Both codes are needed once; a failed second one
   exits 1 and resumes nothing.
4. The command moves every `PENDING_AUTH` invoice back to `DELIVERING` and prints how many.

**Google** (loopback sign-in, which the container cannot receive; recipe from `specs/spikes/host.md`):

1. Make a staging dir: `mkdir -m 700 /tmp/gauth`.
2. On the host, point the CLI at the live config (its defaults are the container's paths, except the secrets and identity paths, which have none) and the dev database (the
   live one has no published port; it is used only for the resume query):

   ```sh
   export CONFIG_PATH="$LIVE_ROOT/config/config.yaml" SECRETS_PATH="$LIVE_ROOT/config/secrets.age" \
       AGE_IDENTITY_PATH="$LIVE_ROOT/config/age-identity.txt" DATA_DIR=/tmp/gauth \
       DATABASE_URL=postgresql://invoicebot:invoicebot@127.0.0.1:5432/invoicebot
   # the identity file belongs to the container's user, hence `podman unshare` (as in section 5)
   podman unshare "$(command -v uv)" run invoicebot auth-google --account owner   # then --account invoices_a
   ```

   Approve every scope checkbox: an unticked scope is refused. The sign-in asks for the permissions of the modules
   that are on and the "Datos" it can see; it reads them from that `DATABASE_URL` (the dev database), so a choice made
   in live `/admin` is not seen. For the company mail, put `mail.account` in the live `erp.yaml` before signing in.

3. Copy the tokens into the live app, then restart it:

   ```sh
   podman cp /tmp/gauth/tokens/. "$APP":/data/tokens/
   podman exec -u 0 "$APP" sh -c 'chown bot /data/tokens/*.google.age && chmod 600 /data/tokens/*.google.age'
   podman restart -t 100 "$APP"
   rm -rf /tmp/gauth
   ```

4. Shortcut: this recipe does not resume live invoices parked in `PENDING_AUTH`, because the host cannot reach the
   live database. Check with `/estado`, and resend any that are still waiting.

### Connect Google from the chat (R-K42)

`/admin` → Ajustes → Google lists each account as connected, missing a permission, or expired. "Conectar <cuenta>"
sends a link that works once, for 10 minutes; open it, sign in with the account's own mailbox and accept every
permission. The daily check's alert has the same button. The bot then resumes the parked invoices.

Set it up once:

1. In Google Cloud Console, create a second OAuth client of type **Web application** with the redirect address
   `https://<host>.<tailnet>.ts.net/google/callback`.
2. Publish the consent screen ("In production"). In "Testing", Google ends every refresh token after 7 days.
3. Put the client's secret in the age store as `google_web_client_secret` (section 5).
4. In the live `config.yaml`, set `google.web_client_id` and `google.signin_redirect_url`, both or neither.
5. The redirect needs a fixed address, so the bot must be on Tailscale Funnel: `deploy/tunnel.sh up funnel`. A
   Cloudflare quick tunnel changes its address at each start and cannot be used. Switching changes the bot's public
   address, so check the webhooks afterwards ([channels](channels.md)).
6. Restart the bot. Without step 4 the screen says the sign-in is not set up.

The chat link does not ask for the catalog first load's read permissions: for an account that needs them, use the
server recipe with `--catalog-load`.

Before a rollback to a release without the chat sign-in, remove `google.web_client_id` and
`google.signin_redirect_url` from the live `config.yaml`: that release rejects unknown keys and does not start.

A token made this way works only with the Web client. After a rollback to a release without the chat sign-in, run
`auth-google` for each account connected from the chat. The server recipe above still works and uses the Desktop client.

### The daily token check (R-6.7, BR-D28)

Once a day, at the digest time, the bot refreshes the token of every Google account in the config. It calls only
Google's token endpoint: no Drive or Gmail request, nothing billed.
It does the same for every Microsoft account a flow uses.

- **Microsoft** differs only in that its alert has no button: follow the **Microsoft** recipe above. The log line
  is `Microsoft token check of <account> was inconclusive`, with the error code.
- **A refusal** (`invalid_grant`, revoked or expired) sends the admins one chat message with
  the account, and a "Conectar" button when the chat sign-in is set up; press it, or follow the **Google** recipe above (an account consented with `--catalog-load` must be re-authorized with it, or its read scopes are dropped; steps for the catalog and bank accounts are in their own sections). It does not repeat while the account stays broken;
  after you re-authorize, the next daily check that succeeds clears the mark (up to a day later) and arms the message
  again. There is no command to run the check sooner.
- **An account with no token file** was never signed in: it is not checked and nothing is said.
- **A check the provider did not answer** (5xx, no network) or refused for another reason (a wrong client secret)
  asks for no new sign-in and sends no "Conectar" button; the log line `Google token check of <account> was
inconclusive` names the account. After the third daily check in a row with no answer, the admins get BR-O08 once;
  an accepted check re-arms it.
- **On the card:** `/admin` → Módulos → a module → Datos shows the module's Google account as "puesto · Google bien el
  dd-mm" (last good check) or "puesto · Google: reautorizar".

## 5. Rotate secrets and the GitHub App key

1. Edit the age store. It decrypts to a private temp file and re-encrypts on save. The identity file belongs to the
   container's user, so the edit runs inside `podman unshare`, and the store goes back to mode 644 afterwards (the
   container reads it through that bit):

   ```sh
   podman unshare "$(command -v uv)" run python scripts/secrets_edit.py "$LIVE_ROOT/config/secrets.age" \
       --identity "$LIVE_ROOT/config/age-identity.txt"
   chmod 644 "$LIVE_ROOT/config/secrets.age"
   ```

   A Telegram token copied from BotFather can pick up a space where its message wraps: the token never has one.

2. Type each new value yourself. Never paste one into a chat.
3. **Reload.** Secrets are read again on the restart.
4. **GitHub App key:** in the App's settings, generate a new private key and put the whole PEM in
   `github_app_private_key` (steps 1–3). Delete the old key in GitHub only after the next daily GitHub App check
   passes (it runs at `gaps.digest_at`).
5. For a channel token (WhatsApp or Telegram), first rotate it with the provider, then update the store and reload.
   Telegram also needs [§11](channels.md#11-telegram-bot-d179-d186) step 7, and so does a new `telegram_webhook_secret`: until `setWebhook` runs again,
   every update is refused with 401 and lost.
