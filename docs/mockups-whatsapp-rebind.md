# Mock-up: a second WhatsApp id for a profile that already has one

Question 61 in [owner-questions.md](owner-questions.md). **Not decided; nothing is built.** Names and numbers are invented.

## Today

`channels/whatsapp/parse.py` `_identify` and `store/whatsapp_ids.py` `bind`: when a message's phone number matches a
profile, a different WhatsApp user id is learned, and every other id of that profile, a code-linked one included, is
deleted. Nobody is told. A staff number the carrier gave to someone else would take over the profile.

## Proposed: hold, tell the owner once, approve with a button

The profile already has an id, so the new one is not learned. The message is held and the sender gets one reply. The
owner gets one notice per profile and new id, not per message; more messages from that id are held without another
notice.

The sender, on the new id:

```
Bot:  Hola. Este número ya está
      vinculado a otra cuenta de
      WhatsApp. Avisé al
      administrador; en cuanto
      lo apruebe, podrás escribir
      aquí.
```

The owner, once:

```
Bot:  Acceso · Lucía Pérez
      Escribió desde un WhatsApp
      nuevo con su número
      (+51 9•• ••• 123). Ya tiene
      otro WhatsApp vinculado.
      ¿Lo cambio por el nuevo?
      [Aprobar] [Rechazar]
You:  Aprobar
Bot:  Listo: el WhatsApp nuevo
      reemplazó al anterior.
```

```
You:  Rechazar
Bot:  Listo: el WhatsApp nuevo
      no tiene acceso.
```

After "Aprobar" the old ids are replaced and the held message is not replayed: the sender writes again. After
"Rechazar" the new id stays held, with no further notice.

| Case                     | What happens                                           |
| ------------------------ | ------------------------------------------------------ |
| Same id again            | Works, no notice                                       |
| New id, profile has none | Bound as today                                         |
| New id, profile has one  | Held, one reply to the sender, one notice to the owner |
| Owner approves           | Old ids replaced; the sender writes again              |
| Owner rejects            | New id stays held, no more notices                     |
