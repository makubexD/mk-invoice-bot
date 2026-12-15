# A receipt user writes plain text: chat mock-ups

Draft of 2026-12-09. The owner chose **C** on 2026-12-14; it is built (receipts spec E-D504). Every name is invented.

It answers one question: what does the bot say when a person with `recibos` writes "hola" and no question is waiting?
Today, with Recibos on, it says nothing. R-U3 hands the text to capture, which stores it and stays quiet, as it does
with your own messages. It looks like the bot is down. The spec does not say whether there should be a reply.

## When it applies

Only to a text that reaches capture and that nothing there takes. A reason after "¿Para qué fue?", an answer to a
capture question, a correction (`campo=valor`), a command such as `/estado`, a photo or a PDF works as it does today,
with every option.

A document key, a command such as `/ayuda` and a message with no text (a sticker, a voice note) never reach capture.
The bot already answers them with K-018, or with K-005 and the list of commands for a person who also has another
area with commands. That does not change. Only plain text gets silence.

It is the same on Telegram and WhatsApp. Your own chat does not change.

## A. Stay silent (today)

```
Ana:  hola
      (nothing)
```

No change. The person learns what to do from the welcome (K-018), `/ayuda` and, on Telegram only, the Menú.

## B. Answer like /ayuda, every time

```
Ana:  hola
Bot:  Envíame la foto o el PDF de tu comprobante a nombre de la empresa.
Ana:  gracias
Bot:  Envíame la foto o el PDF de tu comprobante a nombre de la empresa.
```

No new text: it is K-018, the line of the welcome and of `/ayuda`. A person who also has another area gets K-005 with
their commands, as for `/ayuda`. Simple, but "gracias" or "ok" after a receipt gets the line again.

## C. The same answer, once a day

```
Ana:  hola
Bot:  Envíame la foto o el PDF de tu comprobante a nombre de la empresa.
Ana:  gracias
      (nothing)
```

The next day, the first such text is answered again, even when it is the "gracias" right after a receipt. The same
texts as B, and the bot must also know whether it already answered that person today (Lima time).

## Question

A, B or C? Recommended: **C**. The first text of the day gets an answer, and later ones do not fill the chat with the
same line. A "gracias" after a receipt can still get it once.

If you also want the answer to name `/reembolsos`, say so: it would be added to K-018, so the welcome and `/ayuda`
would name it too.
