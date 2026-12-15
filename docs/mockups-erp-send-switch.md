# Mock-up: the ERP mail with the send switch off

Question 38 in [owner-questions.md](owner-questions.md). Nothing here is built. Names and amounts are invented.

## Today

`mail.send_enabled: false` in the config stops the invoice mail only. The ERP never reads it: with `mail:` in
`erp.yaml`, every send below is a real email from the signed-in account, whatever the switch says.

| Module    | What leaves                                                    | On                          |
| --------- | -------------------------------------------------------------- | --------------------------- |
| Ventas    | The quotation and each new version, with its PDF               | "Enviar", "Enviar así"      |
| Compras   | The price request, the order, the payment proof, follow-ups    | "Enviar" or the confirm tap |
| Embarques | Replies and documents in a container's thread; the load notice | "Enviar"                    |

All of them leave through one place (`kernel/mail_send.py`), so one check covers them. The drafts Ventas saves in
Gmail never leave by themselves and stay as they are.

## Proposed: the switch off

The tap does everything up to the send. The mail stays in Gmail as a draft, nothing is marked as sent, and you read one
message:

```
Bot:  Ventas · COT-2026-014 v1
      Borrador listo para enviar:
      USD 1,250.00.
      [Enviar] [Ver PDF] [Ficha]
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
Bot:  Embarques · EMB-2026-003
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
  the live bot you need `send_enabled: true` with `env: production`, which also turns on the invoice mail modes.
- **B.** A second switch, `mail.send_enabled` in `erp.yaml`, off unless you set it. ERP mail and invoice mail are
  turned on apart.
- **C.** Keep it as it is: the trial leaves `mail:` out, and a rehearsal of mail uses a test Google account.

**Recommended:** A. If you want ERP mail on while the invoice mail stays off, take B.
