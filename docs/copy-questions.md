# Message copy: questions for the owner

A review of every text the ERP modules send (chat replies, buttons, mails and the `/admin` screens) found the points
below. Each one changes what a message says or is a choice of tone, so it waits for you. Nothing here is built. To
apply one, change the text in `/admin` › "Mensajes" (search its code), or tell us and we change the default.

What was already fixed, because it was clearly wrong and did not change the meaning:

- GA-532 said "revise quién lo envió" (usted); it now says "revisa", like every other text.
- Compras and Ventas wrote the end of a long list (" y 3 más") in code. It is now CP-540 and VE-537, so you can change
  it in "Mensajes", like the same text in Gastos and Estados de cuenta.
- BZ-035 now ends with "inténtalo en un rato", so the person knows what to do.
- "Historial" showed the bot's own words ("invite_used", "whatsapp_linked") when someone joined with an invitation
  or linked a WhatsApp with a code. It now says "usó una invitación" (AD-722) and "vinculó su WhatsApp" (AD-723).
- EM-099, the notice that issuing from the bot is off, named the missing secrets by the server's names
  (`sunat_sol_user`). It now uses the names "Ajustes" › "Embarques" shows: "Certificado SUNAT", "Clave certificado",
  "Usuario SOL", "Clave SOL", "Emisor real".
- EM-092 ("SUNAT aceptó …") copied SUNAT's observations as they came, however long. It now lists at most ten lines,
  of up to 200 characters each, like a rejection (EM-093); the receipt filed in Drive keeps them all.

The checks that were run (common missing accents and ñ, ¿? and ¡! pairs, spacing) found nothing else to fix; there
was no full spell check, since no Spanish dictionary was at hand. Every button title whose text the code names directly
fits WhatsApp's 20 characters; a few titles are chosen while the bot runs and were not all checked, but the bot cuts
any title to 20 when it sends, so the worst case is a title ending in "…". A test now checks the button titles, the tú
and the ¿? pairs.

## General

1. **Greeting in mails to suppliers and customers.** Mails to suppliers start "Hola {contact}," (CP-202, CP-204,
   CP-209). The payment reminder to a customer starts "Estimado(a) {contact}: le recordamos…" (VE-205). Both use
   usted, which is right for an outside company, but the greeting differs.
   - Proposed: use the same greeting in both, e.g. VE-205 "Hola {contact}, le recordamos el saldo de {owed} de la
     cotización {number}. Saludos cordiales."
2. **Area and channel names.** It was already decided (E-D201) that area and channel names are not texts and are
   never edited: "Admin", "Ventas", "Compras", "Embarques", "Catálogo", "Gastos", "Recibos", "Contenedor", "Estados
   de cuenta", "WhatsApp", "Telegram", and the area names "Mensajes" › "Por área" lists. They show as the first line
   of every screen, in the Menú, inside messages such as K-002 and K-004, and on the `/admin` permission buttons (the
   words around them on those buttons are editable).
   - Question: only whether you want to reopen that decision. If not, nothing changes.
3. **"Resumen".** The heading of the daily summary is written in the code, so "Mensajes" cannot change it. It is not
   an area or channel name, so E-D201 does not cover it.
   - Question: should it be editable?

## Admin

4. **AD-088** "No puedo agregarlo: ya está en la lista o no es válido."
   - Problem: it does not say which of the two it is, or what to do next. The "Cancelar" button is the only way out.
   - Proposed: "No puedo agregarlo: ya está en la lista o no es válido. Escribe otro o toca «Cancelar»."
5. **AD-613, AD-614, AD-615** "{module}: con error. Faltan datos en la configuración del servidor: {keys}" (and the
   two like it).
   - Problem: `{keys}` are the server's own names, such as `modules.sales.account`. They mean nothing to you, and the
     text does not say who fixes it.
   - Proposed: keep the names, since whoever runs the server needs them, and add one line: "Pásale este mensaje a
     quien administra el servidor."
6. **AD-648** "No puedo volver al original de {setting}. Lo usan: {needed}."
   - Problem: it says why, but not what to do.
   - Proposed: "No puedo volver al original de {setting}. Lo usan: {needed}. Apágalos primero en «Módulos»."

## Estados de cuenta

7. **BA-006** "Este PDF no parece un estado de cuenta de tus cuentas."
   - Problem: there is no next step. The "Es una factura" button, when it is shown, only helps when it is an
     invoice.
   - Proposed: "Este PDF no parece un estado de cuenta de tus cuentas. Envíame el PDF que te da el banco, o toca «Es
     una factura» si es una factura."
8. **BA-009** "La moneda del PDF ({currency}) no es la de {account}."
   - Problem: there is no next step.
   - Proposed: "La moneda del PDF ({currency}) no es la de {account}. Envíame el estado de cuenta de esa cuenta."

## Catálogo

9. **The doubts of a catalog load from a file.** After a load from a file, the owner gets a second message, "Dudas de
   la carga:" with numbered doubts and "y N más en el archivo". This message is written in the code, so "Mensajes"
   cannot change it. The admin spec (R-A3) says every ERP message, the catalog load report included, uses the
   editable texts.
   - Question: should it become editable (two new CA- texts), or is it fine as it is, since the load is a one-time
     command?

## Embarques

10. **The check reports of the BL, the invoice, the guide and the ticket.** Their field names are written in the code:
    "Consignatario", "Puerto de embarque", "Puerto de destino", "Peso de carga (kg)", "Tara", "(el BL dice …)",
    "✓ Líneas:", "Identificación", "Número de líneas", "Origen:", "Destino:", "Precintos:", "Placa:", "Carreta:",
    "Conductor:". They read like the documents they are checked against.

- Question: should they be editable in "Mensajes"? The invoice draft lines ("Observación: … CAJAS -- …", "Forma
  de pago: …") are what is typed on the SUNAT invoice. They should stay as they are.

11. **EM-526** "Solo el admin" (a button). Every other text says "administrador". The button allows 20 characters,
    and "Solo el administrador" has 21.
    - Proposed: "Solo administrador".
12. **EM-081** "⚠ No pude verificar el remitente."
    - Problem: it comes before a mail is sent or used, but does not say what to check. The same warning in the inbox
      (BZ-022) says "Revísalo en Gmail antes de pagar o guardar."
    - Proposed: "⚠ No pude verificar el remitente. Revisa en Gmail quién lo envió antes de seguir."

## Compras

13. **CP-200** "Ya no puedo leer la constancia: no envié nada. El pago está guardado."
    - Problem: the person does not know how to send the proof to the supplier now.
    - Proposed: "Ya no puedo leer la constancia: no envié nada. El pago está guardado; envíame la constancia otra vez
      para mandarla." (unsure: the step is closed before this message, so it is not certain that a proof sent again
      goes to the supplier; the proposal may need another next step.)

## Resultados

14. **RS-008** "No puedo calcularlo: hay montos en {currency} y el tipo de cambio es de otra moneda."
    - Problem: there is no next step.
    - Proposed: "No puedo calcularlo: hay montos en {currency} y el tipo de cambio es de otra moneda. Revisa el tipo
      de cambio en «Ver costos»." Please confirm that the rate is fixed there.

## Correo

15. **BZ-035** "No pude guardarlo ahora. El correo sigue en la lista: inténtalo en un rato." (changed in this review)
    - Problem: the bot sends it after any failure while filing the mail, including ones that will fail again
      (for example a missing folder or a broken setting), where trying later does not help.
    - Proposed: keep it as it is, or say "inténtalo en un rato; si vuelve a pasar, avisa al administrador."

## Recibos

16. **Document names.** The words "Factura", "Boleta" and "Comprobante" that name a receipt in the chat are written
    in the code. The expense history lines "Por reembolsar a {persona}" and "Comprobante enviado por {persona}" stay
    as written by design (R-U13).
    - Question: should the three document names be editable in "Mensajes"?

## Historial

17. **What a line of "Historial" names.** A line shows what changed by the bot's own name for it: a setting as
    `exports.load_hour`, the SUNAT switch as `sunat/lookups`, a module as `switch/bank` or `setup/…`, an area as
    `compras`, the channel as `whatsapp` or `telegram` (in small letters, unlike "WhatsApp" everywhere else), and a
    yes/no value as "sí"/"no", which are written in the code. A message is named by its code (AD-012), which is how
    "Mensajes" finds it.
    - Problem: the setting and module names are not the words of "Ajustes" and "Módulos".
    - Question: should "Historial" show each setting and module by the name its screen uses (for example "Hora de
      carga" instead of `exports.load_hour`)? It is a bigger change than a text: each module's settings must lend their
      names to the history.

## Embarques (emitir en SUNAT)

18. **EM-099 when the server is not in production.** When the ERP file asks for `production` but the server is not
    set to production, EM-099 lists "env: production". The other missing items now use the "Ajustes" names (see
    above), but this one has no name in the chat.
    - Proposed: a new text, "Servidor en modo producción", or "Pásale este mensaje a quien administra el servidor", as
      in question 5.
19. **The values sent to SUNAT and the missing values.** EM-090 ("Vas a emitir en SUNAT:") lists the values with
    names written in the code: "Cliente:", "Identificación:", "Moneda:", "Total:", "Factura · serie", "Guía de
    remisión · serie", "Nota de crédito · serie", "Anula:", "Motivo: Exportación · DAM", "Motivo: Anulación de la
    operación". EM-099 names what is missing the same way: "Precio de la línea 2", "Unidad de la línea 2", "Origen:
    dirección", "Origen: anexo", "Peso bruto", "Cajas", and the unit data names ("Placa", "Precinto aduana"…), which
    stay fixed because the bot reads them back when they are pasted.
    - Question: like question 10, should these be editable in "Mensajes", or stay as they are because they read like
      the SUNAT document?

## Alertas

20. **BR-O05, BR-O06, BR-O08, BR-O09 and BR-O10.** "La tarea diaria «{task}» falló…" and "La tarea periódica «{task}» falló {n} veces
    seguidas. Mira el registro del bot." go to the administrators. `{task}` is the bot's own name for the task, such as
    `exports_issue_off`, and "the bot's log" is only on the server. These texts belong to capture, so
    "Mensajes" cannot change them. BR-O09 ("La tarea diaria «{task}» no ha corrido…") shows the same name, and BR-O05
    ("La nueva configuración no es válida; sigo con la anterior ({reason}).") puts a code of the server's in the
    parentheses, such as `yaml`, `validation` or `routing`. BR-O10 ("El padrón de RUC no se actualiza hace {days}
    días…") also ends by sending the reader to the log.
    - Proposed: keep the name and the code, since whoever runs the server needs them, and end all five with "Pásale
      este mensaje a quien administra el servidor.", as in question 5.

BR-O11 (new, question 63) reads "🔗 Vigilante del webhook: {reason_desc}. Mira el registro del equipo.", with the
reasons "Telegram sigue sin entregar los mensajes y no pude repararlo", "falló antes de terminar" and "no pude
actualizar la dirección de WhatsApp". Nothing to decide unless you want other words.

## Más textos (revisión 2026-12-14)

21. **"a nombre de ningún cliente" (BR-R03, BR-R07).** A boleta with no customer data builds a sentence that is not
    good Spanish; spec 06 defines the words.
    - Proposed: its own sentence, "Esta boleta no tiene datos del cliente. ¿En qué flujo lo registro?"
22. **BR-E03.** "¿La corrijo? fecha=dd/mm/aaaa" asks to correct, but the person types the date.
    - Proposed: "La fecha {fecha} parece incorrecta. Si está mal, escríbeme fecha=dd/mm/aaaa."
23. **Singular counts in capture's texts** (BR-P01, BR-P04, BR-S01, BR-O01, BR-O07, `/reiniciar`): "1 facturas".
    - Proposed: reword as "Facturas: {n}" and the like, changing spec 06 with them.
24. **EM-207** is the only agency mail with no greeting.
    - Proposed: start it with "Estimados,", as EM-202 to EM-208 do.
25. **CP-205** says "Buenos días" at any hour.
    - Proposed: "Hola, adjunto el pago de {amount}."
26. **English quotation, Spanish mail.** The quotation PDF can be English (VE-141); the mail body cannot.
    - Question: should an English quotation go with an English mail?
27. **Texts in "Mensajes" that change nothing:** VE-107, VE-118, VE-119, VE-176, VE-525, CP-142, CP-157, CP-517,
    as far as a search finds.
    - Question: use them or remove them?
28. **Fixed pages and books.** The Google sign-in pages (`api/google_callback.py`) and the accountants' book headers
    (`modules/expenses/generated.py`) are written in the code.
    - Proposed: keep them fixed.
29. **Step times in `/estado`.** R-9.5 asks `/estado` to show where time went; today it shows the state only.
    - Proposed: the block in [the mock-up](mockups-estado-step-timings.md), for admins only.

## Revisión 2026-12-15

Fixed in code (wording only): VE-534, AD-022, AD-058, AD-081, AD-604, AD-834, BR-F19, BR-F27 (no longer names the
library), BR-S06_decided, GA-047, RC-031. Left for the owner:

30. **"Pásale este mensaje a quien administra el servidor."** K-033 and AD-617 say "mira el registro del bot", which
    only the server person can read (same point as question 20 for BR-O*).
    - Proposed: add the line to both.
31. **Quote style.** AD-040, AD-042 and AD-062 use «…»; AD-009, AD-036 and AD-037 use straight quotes.
    - Proposed: «…» everywhere.
32. **"Añadir" or "Agregar".** RS-103, RS-104 and RS-005 say "añadir/quitar gasto"; GA-008 and GA-015 say "agregada".
    - Proposed: "agregar" in both modules.
33. **Notes written into an expense's history** (`receipts/approval.py`: "Por reembolsar a {persona}", "Comprobante
    enviado por {persona}") are fixed in the code (R-U13), not in "Mensajes".
    - Proposed: keep them fixed.
34. **EM-553** "SUNAT sí tiene {doc}, que dejaste."
    - Proposed: "…, la que el bot dejó sin confirmar."
35. **GA-541** "La primera fila es un número desde 7."
    - Proposed: "Escribe un número desde 7: es la primera fila del libro."
36. **Send-time refusals of a SUNAT issue (R-E43, `issue_task.py`).** Today every refusal when the task runs (switch
    off, other environment, operation closed, sale cancelled, the 15-minute wait, a "Va al puerto" guide) tells EM-094
    with EM-550 "SUNAT no aceptaría esos datos", although nothing reached SUNAT. No text of EM-540..565 fits, so each
    cause needs its own reason (the existing EM-548..552 all describe an answer or a failure of SUNAT). Mock-ups, each
    after "No se pudo emitir: " and followed by "Emítela en SOL.":
    - Switch off or other environment: "la emisión está apagada o en otro ambiente. No salió nada a SUNAT."
    - Operation closed or sale cancelled: "la operación se cerró o la venta se anuló. No salió nada a SUNAT."
    - Waited too long: "pasaron más de 15 minutos desde tu confirmación. No salió nada a SUNAT; vuelve a tocar Emitir."
    - Guide to port: "una guía no va para una carga «Va al puerto». No salió nada a SUNAT."
    - Proposed: add four texts (one per line above), keep EM-550 only for a real refusal of the data by the issuer.
      Nothing is built until you choose the wording.
37. **A refused typed amount or date (Gastos, `screens_proof._typed`).** A typed `15,50`, `S/ 15,5`, a future date or
    `29/02/2026` brings back GA-004 "No pude leer {field} en la constancia", which blames the proof. Mock-up in
    `docs/mockups-typed-hint.md`: a new text after a refused value, "No entendí «{texto}». Escríbelo como 15.50" for the
    amount and "No entendí «{texto}». Escríbela como dd/mm/aaaa, una fecha que exista y que no sea futura." for the date.
    - Proposed: both texts as above; the focus stays on the same field. Nothing is built until you choose the wording.
38. **Ventas answers a refused typed value with the same question again, and a dead button with nothing.** Found in
    the Ventas walk (`tests/integration/test_sales_walk_2.py`). (a) A typed `abc`, `-3` or `0` at VE-028 (price), VE-022
    (margin), VE-054 (amount received) or VE-060 (date) brings back the same question with no hint of what was wrong
    (VE-008 does say "No entendí"). Same case as question 37 for Gastos. (b) A "Confirmar" of a payment card left
    behind by "Anular" and "Volver" opens the Ventas home (VE-001) with no word that the payment was not saved.
    (c) A button of a cancelled or sent quotation ("Enviar", "Nueva versión", "Usar sugerido") is answered with
    nothing at all. (d) VE-082 (money received, "Devolución", "Queda a favor", "Otro") has no "Volver", unlike VE-080 and
    VE-081 (R-Q47). Each needs a text; none is built.
    - Proposed: (a) reuse the question 37 line, "No entendí «{texto}». Escríbelo como …"; (b) "Ese pago ya no está
      pendiente. No guardé nada."; (c) leave silent, a second tap is meant to do nothing (R-Q9); (d) add "Volver".

39. **A supplier's PDF that Drive refuses is given up without a word (Compras, `quote_files.save`).** When the request's
    folder was deleted or closed on Drive (a 403 or 404), the PDF is no longer retried and nothing is said: CP-196 ("Lo
    intento de nuevo") would be false and CP-197 ("no es un PDF") is the wrong reason. The prices stay.
    - Proposed: a text such as "No pude guardar {file} en Drive: la carpeta ya no está. Los precios quedan."

40. **Impuestos, un importe sin guía (IM-519).** An amount typed with no guide file read "(guía recibida)", which was
    false. It now reads "Noviembre · por pagar S/ 1,240.00 (falta la guía)", the words IM-504 already uses. This one is
    built; change IM-519 in "Mensajes" if you want other words.

41. **The month check's photo-backed line (Gastos, GA-714).** The check named an expense whose receipt's photo stands in
    for its PDF with a note written in the code ("con foto, sin PDF"), glued to the vendor, so /admin could not change
    it and the count line's vendor list carried it. It is now its own text, GA-714: "factura pendiente, con su foto y
    sin PDF: {number} · {vendor}". Built; change GA-714 in "Mensajes" if you want other words.

42. **Portal and Perunio lines written in the code (D270, D273, R-S5).** Seven texts from the last days are constants in
    `rules/messages_es.py`, so /admin cannot change them: the person-only request ("Ábrelo, descarga el PDF y
    envíamelo aquí."), the person-only sentence with its two reasons (captcha, no secure connection), the probe's
    "ya archivado: sirvió" line, the Perunio "falló por un error técnico y puede que lo hayan cobrado" bullet, the
    Perunio retry warning and "Dejo de revisar tu correo por este recibo." They read in tú like the rest and fit the
    button limits (they are not buttons).
    - Question: should they become editable in "Mensajes" (new BR- texts), or stay as they are, like the other probe
      lines (PROBE_LEARNED_WORKED) that read as fixed sentences?
