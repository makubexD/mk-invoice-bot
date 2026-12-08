# E7 `erp-inbox`: chat mock-ups

Draft for the owner, 2026-12-08. No spec, plan or code yet. Every name, number and address here is invented.

It answers one question: did something arrive in the company mail that nobody is looking after? It shows only what no
other part of the system has taken.

**Cast.** Tú (admin). Bebidas Ejemplo (supplier). Servicios Ejemplo (a service vendor). Agencia Ejemplo (forwarder).

**Rules for every screen.** Only the admin. The bot never sends, moves, labels or deletes mail. Nothing is linked by
guess: you tap. A mail from an unknown person is untrusted: no links are shown, and a file is saved only when you tap.
`[ ]` is a button.

## 0. What never reaches this list

| Mail                                                    | Who takes it                   |
| ------------------------------------------------------- | ------------------------------ |
| Replies in a quotation or supplier request the bot sent | Ventas, Compras                |
| A delivery failure of the bot's own mail                | Ventas, Compras                |
| A new request from a customer on file                   | Ventas ("Revisar borrador")    |
| The forwarder's mail about a container                  | Embarques (E6c, not built yet) |
| Drafts, spam, trash, and what the company sends         | Nobody                         |
| Senders you told the bot to ignore                      | Nobody                         |

What is left is typically: tax authority notices, the accountant, bank receipts, invoices from service vendors, mail a
colleague starts from a personal address, and noise.

## 1. In the morning summary

One line in the 08:00 summary, only when there is something new. No instant messages.

```text
BZ-001
Correo sin atender: 3 nuevos
[Ver correo]
```

## 2. /correo

```text
BZ-010
Correo sin atender (3)
1. Servicios Ejemplo · "Factura F002-318" · hoy · PDF
2. Contabilidad Ejemplo · "Pago del mes" · ayer · PDF
3. avisos@banco.example · "Constancia de transferencia" · lun · PDF
[1] [2] [3] [Más]
```

## 3. One mail

```text
BZ-020
Correo · Servicios Ejemplo <facturas@servicios-ejemplo.example>
"Factura F002-318" · hoy 07:42
"Estimados, adjuntamos la factura del servicio de noviembre…"
Adjuntos: F002-318.pdf, F002-318.xml
[Vincular] [Registrar gasto] [Ya está visto] [Ignorar remitente]
```

When the bot can say where it probably goes (same thread or same sender as a mail you linked before), that button
comes first:

```text
BZ-021
Correo · Bebidas Ejemplo <ventas@bebidas-ejemplo.example>
"Re: guía de entrega" · hoy 09:10 · mismo hilo que RK-2026-013
Adjuntos: guia.pdf
[Vincular a RK-2026-013] [Otro] [Ya está visto]
```

The sender could not be verified:

```text
BZ-022
Correo · Agencia Ejemplo <agencia@ejemplo.example>
⚠ No pude verificar que venga de esa dirección. Revísalo en Gmail antes de pagar o guardar nada.
"Nueva cuenta para pagos" · hoy 10:05
[Vincular] [Ya está visto] [Ignorar remitente]
```

## 4. Vincular

```text
BZ-030
Correo · ¿A qué lo vinculo?
[Un embarque] [Una compra] [Un gasto] [Volver]
```

```text
BZ-031
Correo · Gastos sin factura:
1. G-2026-12-05 · Pallets · S/ 590.00
2. G-2026-12-08 · Servicios Ejemplo · S/ 118.00
[1] [2] [Otro gasto] [Volver]
```

```text
BZ-032
Correo · G-2026-12-08
¿F002-318.pdf es la factura?
[Es la factura] [Es otro documento] [Cancelar]
```

```text
BZ-033
Correo · listo
Guardé F002-318.pdf y F002-318.xml en G-2026-12-08 · factura archivada.
[Ver correo]
```

"Registrar gasto" opens the usual new-gasto steps of `/gastos` with the sender and the files already there.

## 5. Ignorar remitente

```text
BZ-040
Correo
No volveré a mostrar correos de boletines@tienda.example.
[Confirmar] [Cancelar]
```

The ignored senders are a list in `/admin`, where one can be removed.

## 6. What the screens use

| On screen                          | Source                                                                               | Missing today                                                                                                                                |
| ---------------------------------- | ------------------------------------------------------------------------------------ | -------------------------------------------------------------------------------------------------------------------------------------------- |
| Which mails are unattended         | The mail watcher already notes each message and which module took it (`k_mail_seen`) | For an untaken mail it keeps only the ids: no state (pending, linked, seen) and nothing about the sender. E7 reads the mail again from Gmail |
| Sender, subject, text, attachments | The company mailbox port                                                             | Nothing                                                                                                                                      |
| "No pude verificar"                | The check planned for the forwarder's mail (R-E31)                                   | Built with E6c                                                                                                                               |
| Embarques, compras, gastos to pick | The open records of each module                                                      | Linking a mail's files to a record from outside that module                                                                                  |
| Mismo hilo, mismo remitente        | What you linked before                                                               | The record of it                                                                                                                             |
| Ignored senders                    | A new list                                                                           | All of it                                                                                                                                    |
| Morning line                       | The 08:00 summary (E5a)                                                              | The line itself                                                                                                                              |

Also missing: the mail watcher runs only with the company mail configured and Ventas or Compras on, and both are
off. Mail older than the day it is turned on is never listed.

The daily invoice search (R-G20) reads the mailbox set for Gastos, which may or may not be the company mailbox. If it
is the same one, a mail whose invoice that search already filed must leave this list too; today nothing records which
mail it was in a way this list can read. The other way round is covered: once a gasto has its invoice, the search stops.

## 7. Not in E7

Reading mail with AI to classify it, replying or writing mail from this list, marking or filing anything inside Gmail
(the bot may only read and write drafts and send), personal mailboxes, tax deadlines.

## Open points

| #   | Question                                                 | Recommended answer                                                                                        |
| --- | -------------------------------------------------------- | --------------------------------------------------------------------------------------------------------- |
| 1   | Tell you at once, or in the morning?                     | In the morning summary only. Urgent business mail already comes through Ventas, Compras and Embarques.    |
| 2   | Should the bot guess the kind of mail?                   | No. It remembers what you did with that sender or thread and offers it first.                             |
| 3   | Should tax authority and bank mail be shown?             | Yes at first; ignore the senders that turn out to be noise.                                               |
| 4   | May a colleague see this list?                           | No, only the admin: it contains bank and tax mail.                                                        |
| 5   | How long does a mail stay listed?                        | 30 days, then it leaves the list. It is always still in Gmail.                                            |
| 6   | Link a new reply in an already linked thread on its own? | No. It shows up with that record as the first button: one tap.                                            |
| 7   | When to build it?                                        | Last, after a few weeks of Ventas and Compras running, so we can count how much mail is really left over. |
