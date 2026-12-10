# Mock-ups: how-to cards for Recibos, Gastos and Ventas (R-K41)

The card each person gets from `/guia_recibos`, `/guia_gastos` and `/guia_ventas`. They are the texts K-027 to K-029 (menu lines K-030 to K-032), editable from /admin like K-021 to K-026. Tú form, one command each, what to send, what comes back, what to do when stuck. Every quoted name is a real button or text (a test checks it).

## Recibos (K-027)

```text
Guía de Recibos

1. Envíame la foto o el PDF de tu comprobante a nombre de la empresa. Yo lo leo y te pregunto lo que falte.
2. Responde "Sí, la pagué" o "No la pagué yo" y escribe en una línea para qué fue.
3. Te aviso cuando lo aprueben, lo rechacen o te reembolsen.
4. Para ver lo que sigue pendiente, escribe /reembolsos.

Si falla: si lo rechazan y escribieron el motivo, el mensaje lo trae.
```

## Gastos (K-028)

```text
Guía de Gastos

1. Escribe /gastos. Verás "Nuevo gasto", "Pendientes" y "Buscar gasto".
2. Para registrar uno toca "Nuevo gasto" y envíame la constancia de pago (foto o PDF). Si aún no pagas, escribe el nombre del proveedor.
3. Responde lo que te pregunte, como la cuenta de la que salió el pago y la categoría. El gasto queda guardado y su fila en el libro de bancos.
4. Para completarlo, abre el gasto y toca "Adjuntar" (la factura, la guía) o "Registrar pago".
5. Para terminar, toca "Salir".

Si falla: si no pude leer un dato de la constancia, escríbelo. Si falta la factura, el gasto queda en "Pendientes" hasta que la adjuntes.
```

## Ventas (K-029)

```text
Guía de Ventas

1. Escribe /ventas. Verás "Nueva cotización", "Mis cotizaciones" (o "Cotizaciones" si eres administrador) y "Por cobrar".
2. Para cotizar toca "Nueva cotización", escribe parte del nombre del cliente y elígelo. Luego escribe los productos y las cantidades, uno por línea (por ejemplo, 100 gaseosa 500 ml).
3. Escribe los precios cuando te los pida. Revisa el borrador y toca "Enviar": el cliente la recibe por correo.
4. Cuando el cliente responda por correo, te llega un aviso: toca ahí "Aceptó y pagó" o "Aceptó, sin pago". Si llega un pago, abre la cotización y toca "Registrar pago".

Si falla: si falta el precio de un producto, escríbelo antes de enviar. Si el cliente no tiene correo, agrégalo en Catálogo y vuelve a enviar.
```

## Questions for the owner

1. **Banco, Correo, Resultados:** no card. Bank has no command; Correo and Resultados are answered only to the owner and the admins, who have `/guia_admin`. Do you want a card for any of them (for example, for an assistant you make admin)?
2. **Cards only in the Menú of their module:** like the other three, each card shows in the Menú only while its module is on. Is that what you want for Recibos, which staff reach from a photo and not from a command?
