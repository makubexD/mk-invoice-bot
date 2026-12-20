# People on both channels: chat mock-ups

Draft for the owner, 2026-12-09. Spec additions are in `specs/erp/mvp0/spec.md` (R-K36 to R-K40, AD-750 to AD-763 (AD-756: the WhatsApp notice of E-D747),
E-D680 to E-D687). Approved and built on 2026-12-14, with E-D700 changing answer 2. Every name and number here is invented. `[ ]` is a button.

**Cast.** Tú (admin, on either channel). Rosa Ejemplo (a person who arrived through WhatsApp). Luis Ejemplo (a person
the admin invites). The bot is `@ejemplo_bot`.

**What is broken today (your live test, 2026-12-09).** At the number question you forwarded a contact card on WhatsApp
and got "Ese número no sirve." A card is a message of type `contacts`, which the WhatsApp reader turns into an empty
text, so the number step takes it for a badly typed number. Telegram's contact message is read the same way (as
nothing). Nothing in the bot adds Telegram to a person who came in through WhatsApp (E-D443: remove and invite again).

## 1. The number question, today and after

Today:

```text
Tú (WhatsApp):  [contacto: Luis Ejemplo +51 987 654 321]
Bot:            AD-014  Ese número no sirve. Escribe solo dígitos, con código de país.
```

After (the question says a card works, AD-013 is reworded):

```text
Bot:            AD-013  ¿Cuál es el WhatsApp de Luis Ejemplo? Comparte su contacto o escribe el
                        número con código de país, por ejemplo 51987654321.
Tú:             [contacto: Luis Ejemplo, 1 número: +51 987 654 321]
Bot:            AD-016  Listo: Luis Ejemplo ya puede escribir al bot desde 51987654321.
                        [Vincular Telegram]
```

The same on Telegram: attach, Contact, pick Luis. The card's name is ignored (you already gave one); only the number is
read and the rest of the card is dropped at once and never stored (R-K38).

### Cards the bot cannot use

```text
Tú:   [contacto: Luis Ejemplo, 1 número: 987 654 321]      (saved with no country code)
Bot:  AD-757  Esa tarjeta no trae un número con código de país. Escribe el número, por ejemplo 51987654321.

Tú:   [contacto: Luis, contacto: Rosa]                       (two cards)
Bot:  AD-763  Esa tarjeta no sirve. Comparte un solo contacto o escribe el número.

Tú:   [contacto: Luis Ejemplo, 2 números: +51 987 654 321 / +51 912 345 678]
Bot:  AD-758  Esa tarjeta tiene varios números. ¿Cuál es el WhatsApp de Luis Ejemplo?
      [+51987654321] [+51912345678]
Tú:   (tap) [+51987654321]
Bot:  AD-016  Listo: Luis Ejemplo ya puede escribir al bot desde 51987654321.
```

A card with more than 3 numbers is answered with AD-757's typed fallback. A number already in the bot gets AD-015 as
when typed; a typed number keeps working as the fallback everywhere.

## 2. "Vincular Telegram" for a person who arrived through WhatsApp

Tú open `/admin`, Personas, Permisos, pick Rosa. The card now says which channels she has (R-K39):

```text
Tú (Telegram):  /admin → Permisos → Rosa Ejemplo
Bot:            AD-004  Rosa Ejemplo tiene: Ventas y Compras.
                        Canales: solo WhatsApp.
                        [Dar Embarques] [Quitar Ventas] [Quitar Compras]
                        [Cambiar e-mail] [Vincular Telegram] [Dar de baja] [Volver]
Tú:             (tap) [Vincular Telegram]
Bot:            AD-752  Pide a Rosa Ejemplo que abra este enlace en su Telegram y toque Iniciar.
                        Sirve una vez y vence en 24 h:
                        https://t.me/ejemplo_bot?start=inv-K7M3QX2P
```

You forward the link to Rosa. She opens it in Telegram and presses Iniciar (Telegram sends `/start inv-K7M3QX2P`):

```text
Rosa (Telegram):  /start inv-K7M3QX2P
Bot → Rosa:       K-007  Hola, Rosa Ejemplo. Ya puedes usar el bot: /ventas, /compras.
Bot → Tú:         AD-753  Rosa Ejemplo ya puede escribir al bot desde su Telegram.
```

Her Telegram Menú is published after the link is saved (R-K24). From now on her card reads
`Canales: Telegram y WhatsApp.`

The same request from a WhatsApp admin is identical (one flow for both channels, R-K16); the link is plain text you
forward from WhatsApp.

### Failures

```text
Rosa (a Telegram that already belongs to another person):  /start inv-K7M3QX2P
Bot → Rosa:   AD-755  Ese Telegram ya está en el bot.         (the code stays valid; fix it and use it again)

Anyone, a used, expired or wrong code:  /start inv-ZZZZZZZZ
Bot:          K-003   Este enlace ya no sirve. Pide uno nuevo al administrador.   (once; 5 wrong in 24 h are ignored, R-K28)
```

A new link ends Rosa's earlier unused Telegram links. A code works only while its maker holds `admin` (R-K26).

## 3. "Desvincular Telegram"

Offered only for a Telegram added this way, and only while the person keeps a WhatsApp, so nobody is left with no
channel (R-K37).

```text
Bot:   AD-004  Rosa Ejemplo tiene: Ventas y Compras.
               Canales: Telegram y WhatsApp.
               [Dar Embarques] [Quitar Ventas] [Quitar Compras]
               [Cambiar e-mail] [Desvincular Telegram] [Dar de baja] [Volver]
Tú:    (tap) [Desvincular Telegram]
Bot:   AD-754  Listo: Rosa Ejemplo ya no puede escribir desde ese Telegram.
```

If that Telegram writes afterwards it is an unknown sender: it may ask to join (R-K30), as an unlinked WhatsApp does today.

## 4. The Personas card in each case

| Person                                     | Canales line                    | Channel buttons                               |
| ------------------------------------------ | ------------------------------- | --------------------------------------------- |
| Invited by Telegram link                   | `Canales: solo Telegram.`       | Vincular WhatsApp                             |
| Telegram plus a WhatsApp linked by code    | `Canales: Telegram y WhatsApp.` | Desvincular WhatsApp                          |
| Added by typed number or card, never wrote | `Canales: solo WhatsApp.`       | Vincular WhatsApp (E-D443), Vincular Telegram |
| Arrived through WhatsApp (has written)     | `Canales: solo WhatsApp.`       | Vincular Telegram                             |
| Same, Telegram linked by code              | `Canales: Telegram y WhatsApp.` | Desvincular Telegram                          |
| Owner or config profile                    | not shown                       | as today (E-D215)                             |

A list holds 10 rows at most: the worst case is 3 areas, e-mail, two link buttons, end cover, dar de baja and Volver,
which is 9, so no new "Más" turn is needed.

## 5. Admin parity, Telegram against WhatsApp

Read from the code: the admin module has no per-channel branch; every screen goes through the canonical reply, and the
WhatsApp transport turns more than 3 buttons into a list (R-K16). So a flow looks the same on both channels. The real
differences are only these, and this change closes the first two:

| Gap                                                                                                                    | After                                                |
| ---------------------------------------------------------------------------------------------------------------------- | ---------------------------------------------------- |
| A card at the number question works on neither channel                                                                 | works on both (§1)                                   |
| Telegram cannot be added to a WhatsApp person                                                                          | "Vincular Telegram" (§2)                             |
| After adding someone by number the admin must go back through Personas, Permisos, the person to give the other channel | AD-016 carries [Vincular Telegram]: one tap (E-D685) |
| WhatsApp invite is a typed code or `wa.me` link, Telegram a `t.me` link                                                | stays: each is what its channel offers               |

Taps to add a WhatsApp person with a card, then give Telegram: Invitar, name, areas and Listo, WhatsApp, share the card,
[Vincular Telegram], forward the link. Before: the same, but typing the number, and then Personas, Permisos, the person
(three more taps) before there was anything to tap, and for a WhatsApp person there was nothing to tap at all.

## 6. What each channel delivers (from the public API docs, to prove with fake payloads in step 2)

|         | WhatsApp Cloud API                                                                                     | Telegram Bot API                                      |
| ------- | ------------------------------------------------------------------------------------------------------ | ----------------------------------------------------- |
| Message | `messages[].type = "contacts"`, `contacts[]`                                                           | `message.contact`                                     |
| Number  | `phones[].phone` as the sharer's phone wrote it, `phones[].wa_id` only when that number is on WhatsApp | `phone_number`, as saved, with or without `+`         |
| Name    | `name.formatted_name`                                                                                  | `first_name`, `last_name`                             |
| Extra   | addresses, e-mails, birthday, org                                                                      | `user_id` only when the contact has Telegram, `vcard` |
| Several | an array: one message can hold many cards                                                              | one contact per message                               |

No live send is needed: the plan writes the payloads from the docs. The first real card is the owner's test at turn-on.
A number is trusted only from `wa_id`, or from a phone written with `+` and a country code. A local number is never
guessed to be Peruvian (R-K22 refuses the same typed). Telegram's `user_id` is ignored: a card never binds a Telegram
account, only the person's own redeemed link does.

## 7. Questions for the owner

1. A card with 2 or 3 numbers: show the choice (§1, proposed), or ask to type the number? The choice is one more screen
   and its code.
2. A card whose number has no country code: refuse and ask to type (proposed, safe), or read it as Peruvian `51`?
3. After adding someone by number or card, the [Vincular Telegram] button on AD-016 (proposed), or only in Permisos?
4. "Desvincular Telegram" only while the person keeps a WhatsApp (proposed), so a person never ends with none.
