# Mock-up: the ERP mail with the send switch off

Question 38 in [owner-questions.md](owner-questions.md). **Decided 2026-12-15: B, with a recipient list; built.** Names and amounts are invented.

## Today

`mail.send_enabled: false` in the config stops the invoice mail only. The ERP never reads it: with `mail:` in
`erp.yaml`, every send below is a real email from the signed-in account, whatever the switch says.

| Module    | What leaves                                                    | On                          |
| --------- | -------------------------------------------------------------- | --------------------------- |
| Ventas    | The quotation and each new version, with its PDF               | "Enviar", "Enviar así"      |
| Compras   | The price request, the order, payment proof, changes, invoice  | "Enviar" or the confirm tap |
| Embarques | Replies and documents in a container's thread; the load notice | "Enviar"                    |

All of them leave through one place (`kernel/mail_send.py`), so one check covers them. The drafts Ventas saves in
Gmail never leave by themselves and stay as they are.

## Proposed: the switch off

The tap does everything up to the send. The mail stays in Gmail as a draft, nothing is marked as sent, and you read one
message. The send ends there: it is not retried, no failure message follows, and you can tap again once mail is on.

```
Bot:  Ventas · COT-2026-014 v1
      Borrador listo para enviar:
      USD 1,250.00.
      (the card follows)
      [Enviar] [Editar] [Ver PDF]
You:  Enviar
Bot:  Ventas · COT-2026-014
      Los envíos de correo están
      apagados: no salió nada.
      Quedó como borrador en Gmail.
```

```
Bot:  Compras · COT-2026-021
      Los envíos de correo están
      apagados: no salió nada.
      Quedó como borrador en Gmail.
```

```
Bot:  Embarques · COT-2026-014
      Los envíos de correo están
      apagados: no salió nada.
      Quedó como borrador en Gmail.
```

What stays as it was:

- A quotation stays "Borrador"; a price request is not "Enviada".
- An order stays confirmed and a payment stays recorded; only their mail did not leave.
- A load notice stays pending.

The message is editable in `/admin`, like the other bot texts.

## Which switch

- **A.** The ERP follows `mail.send_enabled`. One switch, and the trial config already has it off. To send ERP mail on
  the live bot you need `send_enabled: true` with `env: production`, which also turns on the invoice mail modes. A trial
  keeps `env: development`, so it could never send ERP mail, not even from a test Google account.
- **B.** A second switch, `mail.send_enabled` in `erp.yaml`, off unless you set it. ERP mail and invoice mail are
  turned on apart.
- **C.** Keep it as it is: the trial leaves `mail:` out, and a rehearsal of mail uses a test Google account.

With A or B, ERP mail on the live bot stops at the update until the switch is on (only once a mail module is on).

**Recommended:** A. If you want ERP mail on while the invoice mail stays off, or to rehearse real sends from a test
account, take B.

## Decided (2026-12-15)

B, and a list. In `erp.yaml`, `mail.send_enabled` is off unless set and `mail.send_only_to` (optional) lists the only
addresses a mail may go to. With the switch on and a list, one address outside it in To or CC holds the whole mail as a
Gmail draft; with no list the switch is plain on. The invoice mail keeps `mail.send_enabled` of `config.yaml`. Two
texts, both editable in `/admin`: K-519 ("Los envíos de correo están apagados: no salió nada. Quedó como borrador en
Gmail.") and K-520 for an address off the list. The trial turns it on with its three test addresses; the live config
keeps it off. See [turn-on.md](manual/turn-on.md), trial section.
