# Partner desk: chat mock-ups

Draft for the owner, 2026-12-21. No plan or code yet; the spec is `specs/erp/partner/spec.md`. Every name, number,
amount and address here is invented. Texts use the `PD-` prefix and are editable in /admin. The owner reviews these
screens before any build brief.

Purpose: two people of the partner company in Spain (the "partners") prepare quotations for the owner's
operations. They build and draft; the owner approves and sends.

**Cast.** Owner: Ana Ejemplo. Partners: Pablo Ejemplo, Marta Ejemplo (company "Hosteleria Ejemplo SL"). Customer:
"Cliente Ejemplo SAC". Quotation numbers look like `COT-2026-014`.

**Rules for every screen.**
- A partner sees only the operations and quotations of the partner company. Never bank data, settings, the
  owner's other customers or the mailbox.
- A partner never approves, never sends from the owner's mailbox, never changes settings.
- Every quotation and every thread reply waits for the owner's tap (`Aprobar`) before anything leaves.
- Supplier costs are shown to partners (decision 1). Supplier quotes in soles (PEN), customer prices in USD.

## 1. What exists and what is missing (for the owner)

| Need | Today | Gap |
| --- | --- | --- |
| Limit a person | Permisos grants whole areas only | No "partner" limit by company: new area `socio` (PD-001) |
| Hand work over | "Dejar a cargo" (R-K20) | Not enough: it gives another person's areas, not a company scope |
| Start from a past quotation | "Copiar para otro" only from a card, other customer only | Choice blank / past / supplier quote at "Nueva cotización" |
| See only own company | Quotations scoped by creator (R-Q49) | Scope by company needed |
| Catalog list, read only | Button only for `catalogo` | Read-only list for partners |
| Markup and USD | `margin_pct` and rate frozen per version, never printed | Per quotation: method per product or total; printed with % and rate date |
| Approve before send | None: creator or admin presses `Enviar` | New `Aprobar` step, owner only |
| Reply in the formal thread | Only a thread the bot registered | Find the operation's thread and draft the reply |
| Incoming quotation from Spain | Waits in the inbox, admin-only, files only into an expense | File in the operation folder, draft a reply |

## 2. The partner's menu

```text
PD-010
Hola Pablo. Tu escritorio de Hosteleria Ejemplo SL:
[Nueva cotización] [Mis cotizaciones] [Operaciones] [Catálogo]
```

`Operaciones` lists the company's operations (invented below), five to a page, with `Volver`.

```text
PD-011
Operaciones de Hosteleria Ejemplo SL:
OP-2026-007 · Cliente Ejemplo SAC · 2 cotizaciones
OP-2026-009 · Cliente Ejemplo SAC · sin cotización
[OP-2026-007] [OP-2026-009] [Volver]
```

## 3. New quotation: how to start

```text
PD-020
¿Cómo empiezas la cotización?
[En blanco] [Copiar una anterior] [Desde la cotización del proveedor]
```

Default highlight: `Copiar una anterior`.

```text
PD-021   (copy: pick one of the company's past quotations, newest first)
Elige la cotización a copiar:
COT-2026-011 · Cliente Ejemplo SAC · USD 4 820,00
COT-2026-008 · Cliente Ejemplo SAC · USD 2 310,50
[COT-2026-011] [COT-2026-008] [Volver]
```

```text
PD-022   (from the supplier quote just received)
Cotizaciones de proveedor recibidas para OP-2026-007:
Proveedor Ejemplo SAC · 12/12 · S/ 9 400,00
[Proveedor Ejemplo SAC · 12/12] [Volver]
```

After the pick, the bot copies the lines (description, quantity, supplier cost in PEN) and goes to markup.

## 4. Markup

```text
PD-030
Cotización COT-2026-014. Costo del proveedor: S/ 9 400,00.
¿Cómo aplicas el margen?
[Por producto] [Sobre el total]
```

```text
PD-031   (on the total)
Escribe el margen sobre el total, en %. Ejemplo: 12
```

```text
PD-032   (per product, one line at a time)
Línea 1 de 3: Mantel ejemplo. Costo S/ 3 100,00.
Escribe el margen de esta línea en %. Ejemplo: 15
```

```text
PD-033   (preview before the owner)
Cotización COT-2026-014 (borrador)
Costo S/ 9 400,00 · margen 12 % sobre el total
Tipo de cambio venta SUNAT: se fija al aprobar
Total estimado hoy (T.C. 3,75): USD 2 807,47
[Cambiar margen] [Ver PDF de prueba] [Enviar al dueño]
```

An invalid margin (text, negative, 100 or more): `PD-034 El margen debe ser un número entre 0 y 99,9. Escribe otra vez.`

## 5. The partner submits; the owner approves

```text
PD-040   (to the partner)
Listo. COT-2026-014 espera la aprobación de Ana. No sale nada hasta entonces.
```

```text
PD-041   (to the owner)
Pablo Ejemplo (Hosteleria Ejemplo SL) pide aprobar COT-2026-014.
Costo S/ 9 400,00 · margen 12 % sobre el total · total estimado USD 2 807,47
[Ver detalle] [Aprobar] [Devolver con nota] [Rechazar]
```

```text
PD-042   (owner taps Aprobar)
Aprobada. T.C. venta SUNAT del 21/12/2026: 3,7500. Total fijo: USD 2 800,00.
Preparo el PDF y el borrador de respuesta.
```

```text
PD-043   (to the partner, after approval)
COT-2026-014 fue aprobada. El dueño enviará la respuesta.
```

```text
PD-044   (owner taps Devolver con nota)
Escribe la nota para Pablo.
```

```text
PD-045   (to the partner)
Ana devolvió COT-2026-014: «{note}». Corrígela y envíala otra vez.
[Abrir COT-2026-014]
```

Rate missing at approval (`SunatUnavailable`):

```text
PD-046
No pude leer el T.C. de SUNAT. No se aprobó nada. [Reintentar] [Escribir T.C.]
```

After approval the quotation cannot be edited; a change makes a new version (needs a new approval).

## 6. The printed PDF

```text
Cotización COT-2026-014 · 21/12/2026
Cliente Ejemplo SAC
(lines in USD)
Margen aplicado: 12 % sobre el total
T.C. venta SUNAT 3,7500 del 21/12/2026 (S/ por USD)
Total: USD 2 800,00
```

The rate and its date are frozen on the record when the owner approves. The supplier cost in PEN is never on the
printed PDF (the customer must not see the supplier cost; the partner sees it on screen).

## 7. Reply in the operation's thread

```text
PD-050   (to the owner, after approval)
Encontré el hilo de correo de OP-2026-007: «Solicitud cotización mantelería» (Cliente Ejemplo SAC, 3 correos).
Dejé un borrador de respuesta con COT-2026-014.pdf adjunto.
[Ver borrador] [Enviar] [No es este hilo]
```

```text
PD-051   (no thread found)
No encontré un hilo formal para OP-2026-007. Dejé el borrador sin hilo.
[Elegir hilo] [Enviar como correo nuevo]
```

```text
PD-052   (after the owner's Enviar)
Enviado. El hilo, COT-2026-014 y los pagos de Hosteleria Ejemplo SL de esta operación quedan enlazados.
```

The send switch (`mail.send_enabled`) still applies: with it off the mail stays a Gmail draft and the reply says so
(existing SEND_OFF text).

## 8. Quotation received by mail from Spain

```text
PD-060   (to the owner)
Llegó una cotización de Hosteleria Ejemplo SL para OP-2026-007: «cotizacion_mayo.pdf».
La guardé en la carpeta de la operación. Dejé un borrador de respuesta.
[Ver borrador] [Enviar] [No es de esta operación]
```

```text
PD-061   (the mail matches no operation)
Llegó una cotización de Hosteleria Ejemplo SL que no sé a qué operación pertenece.
[Elegir operación] [Ignorar]
```

## 9. What a partner cannot do

```text
PD-070
Eso lo hace el dueño: {action}.
```

(`{action}` = aprobar, enviar, cambiar ajustes, ver el banco.) Buttons for these never appear; the text answers a
typed command or an old button.

## 10. Permisos (owner)

```text
PD-080
Permisos de Pablo Ejemplo: socio de Hosteleria Ejemplo SL.
[Quitar socio] [Volver]
```

`Dar socio` asks for the company (a short list of the partner companies the owner created) and then the person is
limited to it.

## Open questions for the owner

1. Name of the area in menus: "Socio" or "Socios"?
2. May a partner see the amounts received (the partner company's payment) on the linked quotation, or only that it is linked?
3. After `Devolver con nota`, does the partner get a WhatsApp/Telegram notice, or only the next time they open the bot?
