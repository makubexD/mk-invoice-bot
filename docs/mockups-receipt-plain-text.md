# A receipt user writes plain text: chat mock-ups

Draft for the owner, 2026-12-09. Nothing here is built. Every name is invented.

It answers one question: what does the bot say when a person with `recibos` writes "hola" and no question is waiting?
Today it says nothing. R-U3 hands the text to capture, which stores it and stays quiet, as it does with your own
messages. It looks like the bot is down. The spec does not say whether there should be a reply.

## When it applies

Only when nothing has taken the text. A command, a reason after "¿Para qué fue?", an answer to a capture question, a
correction (`campo=valor`) or a document key works as it does today, with every option. So do photos and PDFs.

It is the same on Telegram and WhatsApp, and for a person who has `recibos` and another area, when no question of that
area is waiting. Your own chat does not change.

## A. Stay silent (today)

```
Ana:  hola
      (nothing)
```

No change. The person learns what to do from the welcome (K-018) and the Menú.

## B. A short hint every time

```
Ana:  hola
Bot:  Envíame la foto o el PDF de tu comprobante o escribe /reembolsos.
Ana:  gracias
Bot:  Envíame la foto o el PDF de tu comprobante o escribe /reembolsos.
```

One new text, editable in "Mensajes". Simple, but "gracias" or "ok" after a receipt gets the same line again.

## C. The hint once a day

```
Ana:  hola
Bot:  Envíame la foto o el PDF de tu comprobante o escribe /reembolsos.
Ana:  gracias
      (nothing)
```

The next day, the first such text gets the hint again. The same new text as B, and the bot must also know whether it
already sent it to that person today (Lima time).

## Question

A, B or C? Recommended: **C**. The first "hola" gets an answer and a chat of thanks does not fill up with the same line.
