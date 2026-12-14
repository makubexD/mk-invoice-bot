# Google sign-in from the chat: mock-ups

Draft for the owner, 2026-12-09. No code until the plan (`docs/plan-erp-chat-signin.md`) is approved. Every name and
number here is invented. `[ ]` is a button. Texts are `AD-` placeholders; real ids are taken in step 1 of the plan.

**Why.** Today a new Google permission or an expired token needs the server (`auth-google`, a loopback redirect on
`127.0.0.1`). The owner should be able to do it from a phone, in the chat, with the server untouched.

**Idea in one line.** The bot sends a one-way link to Google's consent page. Google sends the browser back to a fixed
public address of the bot with a one-time code. The bot exchanges the code, stores the refresh token in the encrypted
store (as `auth-google` does) and says "Listo" in the chat. Chat text and logs never hold a token or a code.

## 1. The screen: Ajustes → Google

```text
Tú:   /admin → Ajustes → Google
Bot:  AD-800  Cuentas de Google
              • invoices_a (invoices@example.com): conectada, permisos al día
              • owner (owner@example.com): falta el permiso de Gmail
              [Conectar owner]  [Volver]
```

A connected account with every needed permission shows no button. A refused or expired token shows
"vencida" and the same button (the existing token check already notices it, and its alert gets the button, see 5).

## 2. The link

```text
Tú:   [Conectar owner]
Bot:  AD-801  Abre este enlace con la cuenta owner@example.com y acepta los permisos. Vale 10 minutos y sirve una sola vez.
              [Abrir Google]            (a URL button, https://accounts.google.com/o/oauth2/v2/auth?...)
```

- The link carries Google's public client id, the scopes, a random `state` and a PKCE challenge. It holds no secret and
  no token. Anyone who opens it can only sign in as the account the request names (see 4, wrong account).
- The `state` is kept as a hash with the account, the scopes, the PKCE verifier and the expiry (database clock) and
  works once.
- Only the owner and admins who may see Ajustes get the button (R-K-areas as today; "Módulos" stays owner-only).

## 3. The happy path

```text
(browser)  Google: "mk-invoice-erp quiere acceso a ..."  [Permitir]
(browser)  https://<fixed address>/google/callback?code=...&state=...
(browser)  Page: "Listo. Ya puedes cerrar esta ventana y volver al chat."
Bot:       AD-802  Listo: owner (owner@example.com) quedó conectada. Retomo 3 facturas que esperaban el permiso.
```

The page says nothing but that sentence. The bot then resumes the invoices parked in `PENDING_AUTH` (BR-D01) as
`auth-google` does.

## 4. Failure states (each is a chat message to who asked, plus a plain page in the browser)

```text
Link older than 10 min        Page: "Este enlace venció. Pide otro en el chat."    Bot: AD-803 El enlace venció. [Conectar owner]
Link used twice / unknown     Page: "Este enlace ya no sirve."                      (no chat message: nothing to say)
Google says access_denied     Page: "No se dio el permiso. Vuelve al chat para intentarlo otra vez."                         Bot: AD-804 No diste el permiso. [Conectar owner]
Wrong Google account          Page: "Esa cuenta no es la esperada. Vuelve al chat para intentarlo otra vez."                 Bot: AD-805 Entraste con otra cuenta; owner es owner@example.com. [Conectar owner]
Google sends no refresh token Page: "Google no entregó el permiso. Vuelve al chat para intentarlo otra vez."                 Bot: AD-806 Google no entregó el permiso. [Conectar owner]
Code exchange fails/timeouts  Page: "No pude completar esto. Vuelve al chat para intentarlo otra vez."                       Bot: AD-807 No pude terminar la conexión. Intenta otra vez. [Conectar owner]
Address not reachable         (nothing arrives)  After 10 min the next "Ajustes → Google" still shows the account as pending.
```

A page never shows Google's error text, the code, the state or an exception.

## 5. The expiry alert

```text
Bot (to admins):  AD-808  Google: owner (owner@example.com) perdió el permiso (vencida). [Conectar owner]
```

This is the existing token-check alert with one added button. The alert text carries no token.

## 6. What the owner does once (not repeatable by the bot)

1. In Google Cloud Console: create an OAuth client of type **Web application**, add the redirect URI
   `https://<fixed address>/google/callback`, and put its client secret in the age store (`google_web_client_secret`).
2. Set the consent screen to **In production** (for one user the "unverified app" warning is accepted). In **Testing**
   Google expires every refresh token after 7 days, which is the "expired token" problem itself.

`auth-google` on the server stays as the fallback and keeps using the Desktop client.
