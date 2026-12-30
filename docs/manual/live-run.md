# Live run: the WhatsApp script for every interface

The closing run (E9): the owner walks each script below on WhatsApp, with the module on and set up as in
[turn-on.md](turn-on.md) (server commands in [the manual](README.md)). Each step says who does it, what to type or
press, what the bot answers (text ID in brackets) and what to check. Phone numbers, RUCs and addresses are
placeholders: use your own test ones. Not yet walked on a real phone: a step marked "(unchecked)" or "or" was read from the specs and the texts, not from the
screen code, so correct it on the first pass and fix the script.

Order: admin first, then the modules in the order of turn-on.md.

## Manual steps

Do these by hand. Every other step is run by `tests/integration/test_live_run_*.py` on each CI run, except AD-647 ("Original" with a restart), which no walk test plays. These need a real phone,
sign-in, Drive, bank file or third party:

- `/admin` personas, #5 and #7: open the invite link (`t.me` or `wa.me`) on the second phone.
- `/admin` personas, #9: see the second phone's Telegram Menú change.
- `/admin` Módulos, #6: see `/reembolsos` in a Recibos user's Telegram Menú.
- `/admin` Módulos, #10: "Original" on a field that a restart applies (AD-647).
- `/admin` Ajustes, #17: a notice outside the 24-hour window needs a template Meta approved.
- Recibos, #2: send a real photo or PDF of a receipt.
- Recibos, #8 and #10: check the real Drive and Sheets after filing and after paying, and send a real transfer proof (#10).
- Catálogo, #19: the first load reads a real Drive folder (server command).
- Correo sin atender, #1: send the real mail to the company mailbox.
- Gastos, precondition: sign in both Google accounts; run on copies of the real book and folders, with a test bot.
- Gastos, #3: read a real bank's payment proof.
- Estados de cuenta, #2: the folder link opens `EECC` in Drive.
- Estados de cuenta, #3 and #4: send a real statement PDF and check the saved file.
- Estados de cuenta, #9: check the account is back after the edit.
- Ventas, #6 and #9: look at the real PDF, and edit the real Google file.
- Ventas, #11 and #23: see the sent mail and the reminder draft in Gmail.
- Ventas, #13: a real customer mailbox replies (the address must be verified by Gmail).
- Compras, #6 and #10: looking at the real inbox, "Enviados" and Drive (the folders and files are asserted on fakes).
- Embarques, #1: accept the quotation by replying to its real mail.
- Embarques, precondition (forwarder in #2 to #5): use your own second account as the forwarder.
- Embarques, #8: "Enviar" mails the real loading contact.
- Embarques, #10: issue the guide in SOL.
- Embarques, #13: look at the real Drive, packing list Sheet and mail thread.
- Captura, #1: send a real invoice photo on the real channel.
- Captura, #11: check the real Drive and Sheets after delivery.

## /admin: personas, permisos, invitaciones, solicitudes

Roles: owner (el dueño; config profile, always holds every area), admin (a person with the `admin` area), user (a person with only a business area), guest (unknown sender). Precondition: `admin` is on (it is always on, no switch, R-A32). Second Telegram or WhatsApp account needed for the user and guest steps. Texts: `src/invoicebot/modules/admin/texts_es.py`.

1. Owner: type `/admin`. Expect the list AD-001 "¿Qué quieres ver?" with rows "Personas", "Permisos", "Mensajes", "Ajustes", "Módulos", "SUNAT", "Salir"; "Catálogo", "Estados de cuenta" and "Avisos" appear only when that module is on or sends notices, and "Ajustes" only when some setting exists.
2. Owner: "Personas". Expect AD-002 "Personas: ..." and the buttons "Invitar", "Salir" (and "Solicitudes (n)" when requests wait, AD-168).
3. Owner: "Invitar". Expect AD-008 "¿Cómo se llama la persona?". Type a placeholder name (Ana).
4. Owner: expect AD-009 "¿Qué áreas tendrá Ana? Toca cada una y luego "Listo"." Tap "Recibos" (shows "✓ Recibos") and "Listo". Pressing "Listo" with none gives AD-010 "Elige al menos un área."
5. Owner: expect AD-011 "¿Por dónde usará el bot Ana?" Pick Telegram: AD-012 "Envía este enlace a Ana. Sirve una vez y vence en 24 h:" with `t.me/<bot>?start=inv-...`. For WhatsApp: AD-013 asks the number (placeholder 51XXXXXXXXX); "No tengo el número" gives a code, AD-095 (or the `wa.me` link, AD-012, when `whatsapp_bot_number` is set). **[manual]** that the link opens.
6. Edge, owner: type a 9-digit number starting with 9 (no 51). Expect AD-764 "¿El WhatsApp de {name} es +51…? Confírmalo antes de darle acceso." Nothing saved until "Sí, es ese".
7. User (Ana, second account): open the link and press Start (or send the `inv-...` text on WhatsApp). Expect K-018 "Envíame la foto o el PDF de tu comprobante a nombre de la empresa." (K-019 if `receipts` is off); the owner is told AD-017 "Ana ya está en el bot." (AD-096 only for a WhatsApp code.) **[manual]** opening it on the phone. Another account (not Ana) opening the same link: K-003 "Este enlace ya no sirve." (once); Ana gets no refusal.
8. Owner: "Permisos". Expect AD-018 "¿Qué quieres hacer con los permisos?" with "Ver permisos", "Dejar a cargo", "Salir". Press "Ver permisos": AD-003 "¿De quién son los permisos?"; pick Ana. Expect AD-004 "Ana tiene: Recibos." with "Dar <área>" / "Quitar <área>".
9. Owner: "Dar Catálogo". Expect AD-005 "Listo: Ana ahora tiene Catálogo." Then "Quitar Catálogo": AD-006 "Listo: Ana ya no tiene Catálogo." Ana's Telegram Menú refreshes (R-K24). **[manual]** that it does on the phone.
10. Edge, owner: open the owner's own card. Expect AD-004 with "Quitar <área>" rows; pressing any "Quitar" answers AD-007 "El administrador siempre tiene todas las áreas."
11. Edge, user: Ana types `/admin`. Expect K-002 "No tienes acceso a Admin." and nothing else (R-A1). An old admin button pressed by Ana: K-002, nothing changes.
12. Optional, owner: first invite a second person (Luis) as in steps 2 to 7. Ana needs an area other than Recibos and Contenedor (for example "Dar Catálogo"): otherwise picking her answers AD-024 "Ana no tiene áreas que dejar a cargo." "Permisos" → "Dejar a cargo" (AD-019 "¿El trabajo de quién?"), pick Ana, then the one who covers (AD-020), type a date a few days ahead as dd/mm (AD-021; a bad date gives AD-022), "Confirmar" (AD-125): AD-025 "Listo: Luis queda a cargo hasta el <fecha>." Both are told (AD-026, AD-027). To end it early: "Permisos" → "Ver permisos" → Luis → "Terminar encargo": AD-028, and Luis is told AD-029. A cover never gives `admin` (AD-023 says so).
13. Guest (a third account, unknown to the bot): write any text. Expect K-017 "Gracias. Pedí permiso al administrador; si lo aprueba, te escribiré." A further message gets nothing.
14. Owner: expect AD-140 "<nombre> quiere usar el bot por Telegram (<contacto>). Aprueba solo si sabes quién es." with "Aprobar" and "Rechazar". "Personas" now shows "Solicitudes (1)" (AD-168), listing them (AD-169).
15. Owner: "Aprobar". Expect the areas question (as step 4); pick "Recibos", "Listo". Guest gets K-018 (or K-019), owner gets AD-017 "<nombre> ya está en el bot."
16. Edge, owner: press "Aprobar" or "Rechazar" again on the old card. Expect AD-142 "Esa solicitud ya fue respondida o venció."
17. Owner: for a second guest press "Rechazar". Expect AD-141 "Listo: no se te preguntará de nuevo por esa persona." The guest is told nothing.
18. Edge, guest: press an old button as an unknown sender. Expect K-020 "Ya no tienes acceso. Escríbeme si quieres pedirlo de nuevo.", no request filed (R-K35).
19. Owner: on a person added in chat, "Permisos" → "Ver permisos" → person → "Dar de baja". Expect AD-171 "¿Dar de baja a Ana? ...", then "Sí, dar de baja": AD-173 "Listo: Ana ya no tiene acceso." Not offered for the owner or yourself.
20. Check afterwards in `/admin` → "Permisos": the person is gone from the list; their records stay under their name. Audit rows are in the database (R-K13), not in chat.

## /admin: Módulos y Datos, SUNAT

Roles: owner changes; other admin only looks (R-A35). Precondition: module's secrets and `google.accounts` set on the server (turn-on.md, "Every time a module is turned on"); for Recibos, `expenses` must be on first.

1. Owner: `/admin` → "Módulos". Expect AD-610 "¿Qué módulo quieres ver?" with one row per module and its state: "encendido", "apagado" or "con error" (AD-175 to AD-177), e.g. "Recibos", "Catálogo", "Estados de cuenta", "Gastos", "Ventas".
2. Owner: open "Recibos". Expect AD-612 "Recibos: apagado." with "Encender" and "Volver" ("Datos" shows only for modules that need data; Recibos has none of its own).
3. Edge, owner: with "Gastos" still off press "Encender" on "Recibos". Expect both messages: AD-618 "Todavía no se puede encender Recibos." then AD-616 "… Antes tiene que funcionar: Gastos." Nothing stored.
4. Owner: turn "Gastos" on first (its "Datos" per step 7), then "Recibos" → "Encender". Expect AD-620 "¿Encender Recibos? El bot se reinicia y no contesta por un momento." with "Confirmar" and "Cancelar".
5. Owner: "Confirmar". Expect AD-622 "Recibos: guardado. El bot se está reiniciando." Wait about a minute, send `/admin` again.
6. **[manual, in part]** Check: "Módulos" → "Recibos" now says AD-611 "Recibos: encendido." The Telegram Menú of a Recibos user lists `/reembolsos`.
7. Owner, a module with Datos (e.g. "Gastos", turn-on [§4](turn-on.md#4-expenses-gastos)): "Datos". Expect AD-623 "Gastos: ¿qué dato quieres poner?" and rows, in order, "Cuenta Google", "Correo de facturas", "Carpeta de facturas", "Libro de gastos", "Copia contable" each marked "falta" or "puesto". Set "Cuenta Google" first (a folder picked before it gives AD-627 "Primero elige la cuenta Google de este módulo." with only "Cancelar", plus "Original" if a folder is already stored). Then pick "Carpeta de facturas": AD-624 "Pega el enlace de la carpeta de Drive para «...»". Paste a placeholder Drive folder link.
8. Owner: expect the preview AD-076 "Carpeta de facturas quedará así: …" then "Guardar"; AD-629 "Listo: guardé Carpeta de facturas." (AD-630 when a restart follows). A foreign or locked folder gives AD-093/AD-094; a non-link gives AD-070.
9. Owner: on a Google account row, check the token line: "Google bien el dd-mm" or "Google: reautorizar" (AD-680, AD-681).
10. Owner: open an already-set field and press "Original". Expect AD-078 "¿Vuelvo al original de …?"; press "Sí, volver": AD-646 "Listo: ... vuelve al original." (AD-647 when the bot restarts). When a running module uses the field, "Original" answers AD-648 at once, with no question.
11. Edge, other admin (not owner): `/admin` → "Módulos" → "Recibos". Expect the plain AD-612/AD-611 card with only "Volver", no "Encender"/"Apagar"; an old switch press answers AD-156 "Solo el dueño puede cambiar «...»." and stores nothing.
12. Edge, owner: "Apagar" "Gastos" while "Recibos" is on. Expect AD-619 "No se puede apagar Gastos: lo necesita Recibos. Apaga eso primero."
13. Owner: `/admin` → "SUNAT". Expect AD-660 "Búsquedas en SUNAT: ... Buscar un RUC es gratis. Bajar una factura se paga ... Encender y apagar nunca activan nada de pago." With the fake port it says "de prueba, sin consultar a SUNAT" (AD-665). "Encender" asks AD-666 (press "Cancelar"; "Confirmar" restarts the bot); do not confirm it unless turn-on [§1](turn-on.md#1-real-sunat-lookups-a-setting-not-a-module) is done.
14. Check: other admin sees the SUNAT card but no change buttons.

## /admin: Ajustes, Mensajes, Avisos, WhatsApp

Roles: any person with `admin` (owner and other admins) edit Ajustes and Mensajes; only the owner changes "Pagar plantillas" (AD-154, AD-156). A cover never gets `admin`. Precondition: none (admin always on); modules whose texts you want must be on.

1. Admin: `/admin` → "Ajustes". Expect AD-064 "¿Qué ajustes quieres ver?" with groups "Horarios" and "Empresa", plus "Archivos" (bank or expenses on), "Cuentas" (bank on) and "Ventas", "Compras", "Gastos", "Embarques" (and "Diseño del packing") for modules that are on, then "WhatsApp", "Google", "Captura", "Historial" (owner only) and "Volver". When that is over ten rows, the first list shows eight and then "Más"; the rest, ending with "Google", "Captura" and "Historial", are on the second list.
2. Admin: "Horarios". Expect AD-065 "Horarios. Toca uno para verlo o cambiarlo." with each row's current value. Pick "Hora revisión SUNAT" (turn-on [§2](turn-on.md#2-catalog-catálogo)).
3. Admin: expect AD-066 "<ajuste> (original):\n<valor>" with "Cambiar" and "Volver". Press "Cambiar": AD-082 "Escribe la hora, de 00:00 a 23:50. Ejemplo: 08:00."
4. Edge, admin: type `25:00`. Expect a refusal saying what is expected (R-A17), nothing saved.
5. Admin: type `07:30`. Expect the preview AD-076 "... quedará así:" with "Guardar" and "Cancelar"; "Guardar": AD-084 "Listo: cambié ... Si hoy ya se cumplió, vale desde mañana."
6. Admin: reopen the card, press "Original". Expect AD-078 "¿Vuelvo al original de ...?", "Sí, volver": AD-085 "... vuelve al original. ..."
7. Admin: "Ajustes" → "Archivos" → a folder setting (needs `expenses`/`bank` Datos). Paste a Drive link: AD-067 asks it; AD-072 "No puedo abrirlo..." if the bot account has no access; a folder it can open shows the preview AD-076, "Guardar" saves it.
8. Edge, other admin (not owner): "Ajustes" → ("Más" if shown) → "WhatsApp" → "Pago de WhatsApp" → "Pagar plantillas". Expect AD-154 "Solo el dueño puede activar «Pago de WhatsApp»." Leave it at "No pagar" (turn-on: paid templates stay off).
9. Admin: `/admin` → "Avisos". Expect AD-030 "¿Qué aviso cambio?" with one row per notice type, route as description; pick one: AD-031 "<tipo>: <ruta>. ¿Cómo lo quieres?" with "Al momento", "En el resumen", "Silencio", "Volver". Pick one: AD-032 "Listo: <tipo>, <ruta>."
10. Admin: `/admin` → "Mensajes". Expect AD-039 "Escribe una palabra del mensaje o su código. Ejemplo: enlace, o AD-012." with "Cambiados", "Por área", "Correos" and "Hojas" (these two only when an enabled module has mail or sheet texts), "Volver".
11. Admin: type `AD-012`. Expect "Así se ve:" (AD-041) then the card AD-047 "AD-012 · Admin / Texto (original): ..." with "Cambiar" and "Volver". A search word with no hit: AD-042 "No encontré nada con «...». Prueba otra palabra."
12. Admin: "Cambiar". Expect AD-048 "Escribe el texto nuevo. Deja {name} y {link} tal cual." Type the text without `{link}`: AD-056 "Falta {link}. Escríbelo otra vez con {name} y {link}." Nothing saved.
13. Admin: type a valid text keeping both `{name}` and `{link}`. Expect AD-050 "Así quedará:" with "Guardar", "Cambiar", "Cancelar". "Guardar": AD-051 "Listo: AD-012 cambiado. Se usa desde ahora."
14. Check: "Mensajes" → "Cambiados" lists AD-012 (AD-044 "Mensajes cambiados: 1."); the card says "cambiado el dd/mm por <nombre>" (AD-502). Making a new Telegram invite uses the new text, with no restart (a WhatsApp invite by number sends AD-016, not AD-012).
15. Admin: open AD-012 → "Original". Expect AD-052 "¿Vuelvo al texto original?" → "Sí, volver": AD-053 "Listo: AD-012 vuelve al original." "Cambiados" now empty: AD-043 "No hay mensajes cambiados."
16. Admin: "Mensajes" → "Por área" (AD-045 "¿De qué área?"): pick "Recibos" or "Catálogo" to see their `RC-`/`CA-` texts (AD-046).
17. WhatsApp notices, optional: owner `/admin` → "Ajustes" → ("Más" if shown) → "WhatsApp"; leave "No pagar" unless Meta approved a template (turn-on "Optional: WhatsApp notices outside the 24-hour window"). **[manual]** Outside 24 h a notice waits until the person writes next.

## Recibos (receipts)

Roles: sender = a person with only the `recibos` area (use a second account; your own photos follow your capture flows); owner or config admin approves (E-D491; a database admin does not hold `recibos`). Precondition: `expenses` on, `receipts` on (Módulos), company RUC in `config.yaml` correct, sender given "Recibos" (Permisos, invite or join). Texts: `src/invoicebot/modules/receipts/texts_es.py`, specs/erp/receipts/spec.md.

1. Sender: `/ayuda`. Expect K-018 "Envíame la foto o el PDF de tu comprobante a nombre de la empresa." Menú lists `/reembolsos`, `/guia_recibos`, `/estado`, `/cancelar`, `/reprocesar`, `/pendientes` (R-U8, R-K41).
2. Sender: send a photo or PDF of a factura or boleta in the company's name (placeholder RUC, not a real one). Expect RC-003 "<doc> de <proveedor> por <total>. ¿La pagaste tú?" with "Sí, la pagué" and "No la pagué yo". **[manual]** a real photo or PDF.
3. Sender: "Sí, la pagué". Expect RC-006 "¿Para qué fue? Escríbelo en una línea." Type a reason (max 200 characters).
4. Sender: expect RC-007 "Enviado para aprobación. Te aviso cuando lo revisen."
5. Owner: expect the file, then a card RC-009 "<persona> pide reembolso / <doc> de <proveedor> / Total / Para: <motivo>" with "Aprobar" and "Rechazar". Warnings may follow: RC-040 "Ojo: quien lo envió escribió datos a mano...", RC-041 "Ojo: SUNAT no confirmó este documento." (only when SUNAT answered and did not confirm; with the check off no SUNAT warning appears, turn-on [§5](turn-on.md#5-receipts-recibos)).
6. Owner: "Aprobar". Expect RC-015 "¿En qué categoría va el gasto?" (buttons, "Más categorías"). Pick one.
7. Owner: expect RC-017 "Aprobado: G-... . Por reembolsar a Ana." Sender gets RC-019 "Aprobaron <doc>. Queda pendiente tu reembolso de <total>."
8. Check in Drive/Sheets: the expense exists in Gastos with the file as its invoice, folder of the approval month (E-D499); the Gastos book has no row yet (R-U12, R-G15). **[manual]** real Drive and Sheets.
9. Owner: `/reembolsos`. Expect RC-028 "Comprobantes por aprobar y por reembolsar:" with rows "Por reembolsar" (RC-035) and the claim; open it: RC-032 "... Paga desde el gasto, con el comprobante de la transferencia." with "Registrar pago".
10. Owner: "Registrar pago" opens the expense (GA-009); press "Registrar pago" there, send the transfer proof, answer the amount or date if the bot cannot read them, and pick the account (GA-005, then GA-015). Check: the proof is in `Comprobantes/` and the book now has its row. **[manual]** a real proof, Drive and Sheets.
11. Sender: within a minute expect RC-025 "Te reembolsaron <total> por <doc>." Then `/reembolsos` for sender: RC-026 "No hay comprobantes pendientes."
12. Edge, owner: second test document; "Rechazar". Expect RC-021 "¿Por qué lo rechazas? Escríbelo en una línea." with "Sin motivo"; type a reason. Owner gets RC-024 "Rechazado."; sender RC-023 "Rechazaron <doc>. <motivo>" and can send it again (E-D495). Nothing filed.
13. Edge, sender: press "No la pagué yo" on a document. After the reason, the owner's card is RC-010 "<persona> envía un comprobante que no pagó"; on approval RC-018 "Aprobado: G-...", sender RC-020; no repayment mark.
14. Edge: send the same document twice from the same sender. Capture's duplicate answer (BR-E04) stops it. When a second person with `recibos` sends it, their claim's card warns RC-011 "Ojo: ya lo envió <persona>."; when only capture holds it, RC-012 "Ojo: este documento ya está registrado.". Once it is an expense, "Aprobar" is refused with RC-016 "No se puede aprobar: ese documento ya está registrado."
15. Edge, sender: send a document made to another buyer's RUC. Expect capture's refusal, no RC-003 question (R-U4).
16. Edge, sender: type `/ventas` (no area). While Ventas is not on yet, expect K-018, as for any other text (R-U3). Once it is on, expect K-002 "No tienes acceso a Ventas."
17. Edge, sender: press an old "Sí, la pagué" after submitting. Expect RC-008 "Eso ya está resuelto."
18. Edge: with `receipts` turned off in Módulos, sender writes. Expect K-019 "Los recibos todavía no están listos. Avísale a quien te invitó."
19. Owner: remove "Recibos" from the sender in "Permisos" (AD-006); claims already sent stay with the admin (R-U7).

## Catálogo (catalog)

Roles: user with `catalogo` (and `admin`) holds every action; only `admin` edits a supplier's bank account (R-C18); Compras may add suppliers/products/prices through its own flows, not `/catalogo` (step 15); Ventas adds customers and products. Precondition: `catalog` on (Módulos; every setting has a default), person given "Catálogo" (Permisos), real SUNAT lookups optional (turn-on [§1](turn-on.md#1-real-sunat-lookups-a-setting-not-a-module); with the fake port a supplier saves as "sin verificar"). Texts: `src/invoicebot/modules/catalog/texts_es.py`, specs/erp/mvp2a R-C1 to R-C27.

1. Catalog user: `/catalogo`. Expect CA-001 "Proveedores: N · Clientes: N · Productos: N · Dudas por revisar: N" with "Proveedores", "Clientes", "Productos", "Categorías", "Revisar dudas (n)", "Historial", then "Volver" (an `admin` holder) or "Salir".
2. Edge, user: "Proveedores" → "Nuevo proveedor" with no category yet. Type a RUC and a short name; at the category step expect CA-115 "Aún no hay categorías. Créalas en Catálogo → Categorías." and the supplier is not saved.
3. Catalog user: "Categorías" → "Nueva categoría". Expect CA-191 "¿En qué grupo?"; pick a group, type a name (placeholder "Embalaje demo"). Expect CA-192 "<nombre> creada en <grupo>."
4. Catalog user: "Proveedores" → "Nuevo proveedor". Expect CA-002 "Envíame su RUC, o reenvíame un correo suyo ..." Type a placeholder valid RUC (11 digits).
5. Edge, user: type `123`. Expect CA-003 "Ese RUC no es válido (...). Envíamelo de nuevo."
6. Catalog user: with a good RUC expect CA-010 "<razón social> SUNAT: ACTIVO, HABIDO · <dirección> ¿Con qué nombre corto lo llamamos?" (or CA-007 "SUNAT no responde ahora..." saved "sin verificar"). Type a short name.
7. Catalog user: expect CA-113 "Categorías:"; mark one, "Listo". Expect CA-011 "Guardado en <categorías>. Falta: <lo que falta>." (CA-114 if none marked).
8. Edge, user: use a RUC that SUNAT lists as not ACTIVO/HABIDO. Expect CA-008 "⚠ <nombre> SUNAT: ..., ..." with "Guardar igual" and "No guardar"; saved ones carry "⚠" in lists (CA-116).
9. Edge, user: repeat the same RUC. Expect CA-006 "Ese RUC ya es <nombre corto> (desde ...). Te muestro su ficha."
10. Catalog user: open the supplier card: "Contactos" → "Agregar contacto": CA-131 "Nombre:", CA-132/133 "Cargo", CA-134 'Correo y celular (uno por línea, o "no"):' (placeholder ana@example.com); expect CA-136 "Contacto ... guardado." Also "Correo cotizaciones" (CA-122, CA-123 on a bad address).
11. Catalog user: "Productos" → "Nuevo producto": type a name. Expect CA-163 "¿En qué categoría?", CA-164 "¿Cómo lo compras?", CA-165 "¿Cómo lo exportas?", then CA-014 "Creado en <cat>. Compra: ... · Exporta: ...". A name close to another is still created, followed by CA-169 (a doubt for step 13). To see lookalikes before creating: "Productos" → type a name with no hit → CA-013 with "Crear producto" or "Buscar parecido" → CA-102 'Parecidos a "..."'.
12. Catalog user: product card → "Precios" → "Agregar precio". Expect CA-182 "¿Proveedor?" (for a product with no price yet only "Otro proveedor": CA-183, type part of the name, then pick it), CA-184 "Precio por <unidad>, sin IGV, en <moneda>:" (placeholder 119.90; CA-185 if text), then CA-016 "Guardado: <proveedor> · <monto> · <mes> · <origen>." Wrong one: "Precios" → "Corregir" → CA-186 "¿Qué precio corriges?" (pick the price) → CA-187, type the right price → CA-188 "Corregido: ... El anterior queda tachado."
13. Catalog user: "Revisar dudas" when two products look alike. Expect CA-020 '¿Son el mismo producto? A · "..." B · "..."' with "Sí, unir", "Son distintos", "Saltar", "Más tarde"; "Sí, unir": CA-021 'Unidos como "...". ...'. No doubts: CA-197 "No quedan dudas por revisar."
14. Catalog user: supplier card → "Ocultar proveedor". Expect CA-012 "Deja de salir en las listas. Su historial (...) se queda. ¿Lo oculto?" → "Ocultar": CA-195 "Oculto. Lo puedes mostrar de nuevo desde <lista> → Ocultos." "Ocultos" → the supplier → its card → "Mostrar": CA-196 "Visible de nuevo en ...".
15. Edge, Compras-only user: type `/catalogo`. Expect K-002 "No tienes acceso a Catálogo." (the area is checked at the front door, so hide, merge and "Categorías" are out of reach). Only `admin` sees the bank-account edit ("Cuenta bancaria").
16. Edge, no area: a person without "Catálogo" types `/catalogo`. Expect K-002 "No tienes acceso a Catálogo."
17. Catalog user: supplier card → "Historial" (CA-553). Expect CA-556 "Historial de <nombre>. Toca un cambio para verlo; el de arriba es el último." Open the hide version: "Restaurar versión" → asks "¿Restauro «<nombre>» como estaba el <fecha>? ..." → "Sí, restaurar": CA-559 "Restauré «<nombre>» como estaba el <fecha>." The restore is a new version, marked "restaurado" (CA-570). Restoring the hide version hides the supplier again (show it from "Ocultos"). The chat shows time, person, action and field count, never values.
18. Check in the chat and /admin (the catalog writes nothing to Drive or Sheets): the Catálogo counts (CA-001) include the new suppliers and products that are not hidden; `/admin` → "Ajustes" → "Empresa" → anexos (company's own anexos) and "Horarios" → "Hora revisión SUNAT" exist; "Mensajes" → "Por área" → "Catálogo" lists `CA-` texts. Hide the test supplier, customer and category afterwards (turn-on [§6](turn-on.md#6-sales-ventas), "Ocultar cliente").
19. **[manual]** Optional, owner: the first load (`invoicebot catalog-load --drive <folder id> --dry-run`) is a [server] step, not chat, and the dry run sends nothing; after the run without `--dry-run` the admin gets CA-030 "Terminé de leer tu Drive (...)" with "Revisar dudas", "Ver resumen", "Más tarde" (R-C24).

## Gastos (`/gastos`, area `gastos`; R-G1..R-G23, spec mvp4a; texts `GA-`)

Precondition: `bank` on first with last month's statements filed, then `expenses` on (turn-on.md [§3](turn-on.md#3-bank-estados-de-cuenta)-4); both Google accounts signed in **[manual]**, book/copy/invoices folder set in /admin "Módulos" > "Gastos" > "Datos". Run on copies with a test bot; a real payment writes real book rows and cannot be cancelled. The user holds `gastos` (admin "Permisos" > "Ver permisos" > person > "Dar Gastos"); the owner and config admins always hold it (a person given `admin` in the chat does not).

1. [user with gastos] Type `/gastos`: menu GA-001 "¿Qué hacemos?" with "Nuevo gasto", "Pendientes ({n})", "Buscar gasto", "Salir" (R-G3).
2. [user] Tap "Nuevo gasto": GA-002 "Envíame la constancia de pago (foto o PDF)..." (R-G4).
3. [user] Send a photo/PDF of a real payment proof (**[manual]**: reading a real bank's proof): the screens come in this order: GA-004 "No pude leer {field} en la constancia. Escribe el dato." for each field it cannot read; GA-006 or GA-029 when the payee is new or only loosely matched; GA-005 when the currency has two accounts; then GA-003 "Transferencia de {amount} a {payee}. ¿Qué es?" with category buttons.
4. [user] If asked GA-005 "¿De qué cuenta salió el pago?" (step 3), pick the account; on GA-003 pick the category (or "Otra categoría" > GA-007 "¿En qué categoría?"; a supplier with no earlier expense offers only "Otra categoría"). The press saves the expense: GA-008 "Guardado en {path}. Falta su factura. Fila agregada al libro de bancos:" (R-G8/R-G9/R-G15).
5. [user] Edge: type an unknown supplier name instead of a proof: GA-006 "No tengo a "{text}". Envíame su RUC para registrarlo, o toca "Sin RUC"." (R-G5; needs a catalog category first).
6. [user] Edge, after step 5: tap "Sin RUC", answer GA-028 "¿Con qué nombre corto lo guardo?", pick the category (GA-007): GA-025 "Guardado en {path}, sin pago; no se agregó fila al libro de bancos. Falta su factura." GA-028 also follows a typed RUC when the name typed or read from the proof cannot be a folder name (parentheses, or nothing left after cleaning).
7. [check Drive] Folder `Facturas/<YYYY>/<MM>/Compras - Pagos/<NN>_<short name> -- FACTURA PENDIENTE/Comprobantes/Pago_01.<ext>` exists (R-G9, R-G10); the suffix stays while the invoice is missing.
8. [check Sheets] Book tab: new row after last row of A-K: A account code, B `dd/mm/yyyy`, C `(<NN>_<name>) -- FACTURA PENDIENTE`, amounts in D-G as numbers (R-G15). Accountants' copy matches after about 5 minutes (R-G18).
9. [user] `/gastos` > "Pendientes ({n})": the expense `G-YYYY-MM-NN` listed; open it: card GA-009 "{vendor} · {category} / Pagos / Factura: falta" (a "Falta:" line appears only for other documents) with "Registrar pago", "Adjuntar", "Cambiar categoría", "Marcar sin factura", "Anular", "Volver" (R-G12; "Anular" only while no payment).
10. [user] "Adjuntar" > "Factura" (GA-010 list: Factura, Guía, Cotización, Constancia de pago, Otro documento) > send the supplier invoice PDF/XML (GA-011); if unreadable GA-012 "¿Serie y número...?" / GA-013 "¿Total de la factura?" (R-G13). Any other kind of document answers GA-057 "Archivo guardado: {path}" (for a guía `Guias/Guia_01.pdf`) in one message with a button back to the card, and the GA-711 line when nothing is left.
11. [expect] GA-014 "Factura {doc} guardada. La fila del libro de bancos ahora dice:" and the row's concept becomes `(<NN>_<name>) -- <serie-número>` (R-G16); the folder loses the ` -- FACTURA PENDIENTE` suffix and holds `Factura_<serie-numero>.pdf`.
12. [user] "Buscar gasto": type `14` or `G-2026-12-08`: opens that expense; a text with no match: GA-017 "No encontré gastos con "{text}"." (R-G22).
13. [admin] Invoice matching (R-G20): the vendor has a RUC and its invoice is in the mailbox or in delivered capture invoices; at the daily run it is filed at once (GA-019) only if it is the one candidate, comes from delivered capture invoices (one found only in the mail is always asked), its total and currency equal what was paid, and this is the only open expense of that supplier missing an invoice; otherwise expect GA-020 "Encontré facturas de {vendor} que pueden ser de {number} (pagado {paid}). ¿Cuál es?" with "Del correo (revisa quién lo envió):" lines (GA-532/533); picking one files it and sends GA-019 "Llegó la factura {doc} de {vendor} por {total}...". An invoice from the mail is never filed without a pick. After GA-019 the folder loses ` -- FACTURA PENDIENTE` at the next sync (a few minutes).
14. [admin/user] Daily reminder (R-G21): expense with a missing document: GA-018 "Gastos con documentos pendientes: {n}" with button "Ver pendientes" (sent by itself only when /admin "Avisos" sets "Gastos pendientes" to "Al momento"; by default it goes in the daily summary); no message when nothing is missing. Time set in /admin "Ajustes" > "Horarios" ("Hora revisión gastos").
15. [admin] Edge, book row edited by hand: delete one bot row, wait for the daily read: owner gets GA-021 "Ya no encuentro en el libro de bancos la fila ... No escribí nada." (R-G17).
16. [admin] Month check (R-G19, day set by "Día revisión mensual", default 3): all `gastos` holders get GA-023 "Carpeta y libro de bancos: ✓ {n} gastos con su fila ..." plus ✗ lines (GA-506..GA-518, GA-714), bank lines (BA-503..506) and the old/new book line GA-030; button "Ver los {n}" lists details (GA-037).
17. [check /admin] "Módulos" > "Gastos" shows module on; "Ajustes" > "Gastos" shows cash name and days to search an invoice (GA-547; GA-548 refuses a number outside 0 to 90).
18. **[manual]** The proof of a captured receipt (R-G69): a real receipt made out to the company, sent to capture and paid from a bank account whose statement is filed. After the closing message (GA-617, GA-618 or GA-652) expect GA-664 "Si tienes la constancia de pago del gasto {number} (el voucher o la captura), toca el botón y envíamela. No es obligatoria..." with "Enviar constancia"; the expense's folder holds `Comprobantes/`. Tap the button: GA-011 "Envíame el archivo."; send the voucher's photo: GA-057 "Archivo guardado: Comprobantes/Pago_01.<ext>", then the card GA-009, and the folder holds that file. A second tap answers as an old button (the menu GA-001). Without the tap the card says "Falta: constancia de pago" and the expense is reminded as in step 14; the proof then goes in with "Adjuntar" > "Constancia de pago" (not "Registrar pago", which adds a second payment), and "Ya no falta" > "Constancia de pago" ends the reminder without it. A receipt paid in cash gets no GA-664. Then send the voucher as a photo right after GA-664, without tapping the button: expect GA-726 "¿Este archivo es la constancia de pago del gasto {number}?" with "Es la constancia" and "Es otro comprobante"; the first files it as above (GA-057), the second reads it as a receipt (BR-S09). Unanswered for the held-file minutes, the photo is read as a receipt and GA-729 says so.

19. **[manual]** A captured receipt paid by the bank, registered now (R-G76): a real receipt made out to the company, in a month whose statement of the paying account is not filed yet, sent to capture; the person who sent it holds `gastos`. The minute task answers GA-623 with three buttons in this order: "Pagada por el banco" (GA-721), "Fue en efectivo", "No es un gasto". Tap the first: with more than one active account of the receipt's currency GA-722 asks which one, one button per account; with one, nothing is asked. Then the category and a new vendor's short name are asked as for any new expense, and the expense opens in the month of the receipt's date with one payment of the receipt's total, on its date, from that account and with no bank line; the closing message (GA-617) carries the expense's own folder link ("Abrir carpeta"), and GA-664 offers "Enviar constancia" (never required). The receipt's files have left `00_Por registrar` for the expense folder. A second tap on the button answers as an old button (the menu GA-001); a person who does not hold `gastos` and is not an admin gets the same. When the account's statement is filed later, the line of that amount within 3 days links to that row by itself: one book row, no question (a line of another amount on the day gets the bank's own difference question). When the statements of the payment's months are all in and no line holds the row, the person who tapped gets GA-723 once: "El gasto {number} (la {kind} {doc} de {issuer}) está registrado como pagado por el banco, pero el estado de cuenta ya llegó y no muestra ese pago..."; they change the payment from the expense's card. A receipt told GA-623, GA-615, GA-647 or GA-627 before the deploy of migration 0103 is told again once, so it carries the new button.

## Estados de cuenta (bank; no command, via /admin; R-G29..R-G34; texts `BA-`)

Precondition: `bank` on (turn-on [§3](turn-on.md#3-bank-estados-de-cuenta)): Google account, statements folder and one "Nueva cuenta" per account set in /admin "Módulos" > "Estados de cuenta" > "Datos"; PDF password stored on the server as a `bank_...` secret. Roles: owner/admin only (area `admin`; buttons `ban_`).

1. [admin] `/admin` > "Estados de cuenta" (button `STATEMENTS`): reply BA-001 "Faltan por enviar ({n}):" with per-account lines, or BA-003 "Faltan estados de cuenta de meses anteriores ({n}):" (with "además de {month}" when the last month is missing too), or BA-018 when only the last month's totals are missing, or BA-004 "Están todos los estados de cuenta hasta {month}." Buttons: "Ver carpeta". While a month is missing or the last month has no totals, the bot waits for PDFs. Other text while it waits shows the status again.
2. [admin] Tap "Ver carpeta": BA-010 "Carpeta de los estados de cuenta: {link}"; **[manual]** check the link opens `EECC` in Drive.
3. [admin] **[manual]** Send one real statement PDF (encrypted if the account has a password): expect BA-002 "{account} · {month} {year}. Quité la clave y lo guardé como {name}. Por enviar: {n}." (BA-501) or "Lo guardé como" (BA-502); last missing one gives BA-011 "...Ya están todos los estados de cuenta hasta {last}."
4. [check Drive] **[manual]** `EECC/<bank>/<currency>/<YYYY>/YYYY-MM_<BANCO>_<SOL|DOL>_<last4>.pdf` exists, unencrypted; no encrypted original (R-G33).
5. [admin] Edge, resend the same PDF: BA-008 "Ya tenía {name}. No cambié nada." (or, when the file is only in Drive, BA-002/BA-011 saying "Ya estaba en Drive como": totals recorded, no second copy; BA-018 lists the accounts whose last month still lacks totals).
6. [admin] Edge refusals worth seeing: another account's PDF BA-006 "Este PDF no parece un estado de cuenta de tus cuentas." (a config-profile person, not one added in the chat, also gets "Es una factura", which hands the file to capture); part-month PDF BA-007 "...su periodo ({period}) no es un mes completo."; wrong password BA-005 "No pude abrirlo con las claves guardadas. Envíamelo sin clave."; wrong currency BA-009.
7. [admin] Missing months: with a month missing, wait for the reminder (day "Aviso estados: día", time "Aviso estados: hora", defaults day 1, 09:00; set in "Ajustes" > "Horarios"): owner receives BA-001/BA-003 with buttons "Más tarde", "Ver carpeta", and the bot waits for PDFs; with another conversation open it keeps that conversation and adds "Enviar estados".
8. [admin] Tap "Más tarde": no reply, the waiting step closes; the next run asks again (twice a day, the second at "Segundo aviso: hora", default 18:00; R-G46). Nothing is sent if all accounts are in sync. To close a month with no statement: "Confirmar", pick the account, "Sí, cerrar" (answers BA-022; its ITF rows then read "ITF -- sin verificar").
9. [admin] "Nueva cuenta" (/admin "Módulos" > "Estados de cuenta" > "Datos" > "Nueva cuenta", owner only to change): asks in order AD-518 "Cuenta nueva. ¿De qué banco es? Escribe su nombre, como BCP.", AD-633 "¿En qué moneda es la cuenta?" with "Soles" (AD-516) and "Dólares" (AD-517) buttons, AD-634 "Escribe los 4 últimos dígitos de la cuenta.", AD-638 "Escribe el primer mes que se archiva, como 2026-01."; the bot derives the code, name, book code, folders and password secret, then shows summary AD-643 "Cuenta {name} / Carpeta: {folders} / Archivo: {file}" (name, folder and an example file name) with "Guardar" (save) or "Cancelar"; "Guardar" answers AD-630 and the bot restarts (**[manual]** check it is back). Edge: an answer it cannot use gives AD-641 "No lo puedo usar así. Escríbelo de otra forma o elige una opción."; two active accounts of one currency sharing the last 4 digits or the book code, a book code equal to the cash one, or a change that would switch off Gastos or Estados: AD-644.
10. [check /admin] "Ajustes" > "Cuentas" (AD-161) lists the new account (name, "Código del libro", on/off); old-file-name patterns (legacy_pattern) cannot be set here, only in erp.yaml.
11. [check Sheets/chat] Next month check (Gastos step 16) shows per-account BA-503 "{title}: entradas {x} y salidas {y}, igual que el estado de cuenta." or BA-504/505/506 failures.

## Correo sin atender (`/correo`, inbox; R-I1..R-I13; texts `BZ-`)

Precondition: company mailbox configured, `inbox` on ("Módulos" > "Correo sin atender" > "Encender"; turn-on [§10](turn-on.md#10-inbox-correo)); `expenses` on for linking. Only admin-area people (owner, admins) see it. Mail from before the module was on is not listed.

1. **[manual]** [outside] Send the company mailbox a mail from an outside address with a PDF attached (with its XML too, if step 6 should file the invoice); wait for the watcher (not an instant message: R-I4).
2. [admin] Type `/correo`: BZ-010 "Correo sin atender ({count}):" numbered lines `n. sender · "subject" · dd/mm hh:mm` (BZ-505), five per page, one button per line (`1` to `5`) that opens that mail, "Más" when there are more, and "Ignorados". Empty: BZ-011 "No hay correo sin atender." with "Ignorados".
3. [admin] Tap a number: card BZ-020 "De: ... / "asunto" · dd/mm hh:mm / "texto" / Adjuntos: ..."; if the sender is unverified the card adds BZ-022 "⚠ No pude verificar que venga de esa dirección. Revísalo en Gmail antes de pagar o guardar." Buttons: "Vincular a un gasto" (only with a file attached and `expenses` on), "Ya está visto", "Ignorar remitente", "Volver". A verified mail with a file, from a thread or address linked before, shows "A {number}" first when `expenses` is on and that expense is not cancelled (R-I11).
4. [admin] Tap "Vincular a un gasto": BZ-030 "¿A qué gasto lo vinculo?" lists the expenses still without invoice (BZ-507), with a number button each, "Más" and "Volver". None: BZ-031 "No hay gastos sin factura. Regístralo en /gastos y vuelve aquí."
5. [admin] Pick the expense: with a PDF in the mail, BZ-032 "¿{file} es la factura de {number}?" with "Es la factura" / "Es otro documento" / "Cancelar" (R-I12). Answering gives BZ-045 "Guardando los archivos…". With no PDF, or from "A {number}" on an expense that has its invoice, there is no question.
6. [expect] "Es la factura" with number, total and currency read from the XML beside the PDF, issued by the expense's supplier, a number not used before: BZ-033 "Guardé {files} en {number} · factura archivada."; otherwise, and for "Es otro documento", while the expense still waits for its invoice: BZ-034 "...La factura sigue pendiente: adjúntala desde el gasto."; on an expense that has it: BZ-037 "Guardé {files} en {number}.". Files of a type or size that cannot be saved are named after it (BZ-508 "No guardé: {files}."); when none can be saved: BZ-036.
7. [check Drive/Sheets] The expense folder holds the file(s) (invoice as `Factura_...pdf` only on the invoice path); on that path the folder loses "-- FACTURA PENDIENTE" and the book row concept changes to `-- <serie-número>`; the mail leaves the list (/correo again).
8. [admin] Edge, "Ya está visto" on another mail: it leaves the list (R-I8); reopening a gone mail gives BZ-042 "Ese correo ya no está en la lista."
9. [admin] Edge, "Ignorar remitente": BZ-040 "¿Dejo de mostrar los correos de {sender}?" > "Confirmar" (or "Cancelar"); all pending mail of that address leaves the list (R-I9). `/correo` > "Ignorados": BZ-041 "Remitentes ignorados: ... Toca un número para quitarlo."; removing it: BZ-044 "Volveré a mostrar los correos nuevos de {sender}."; none: BZ-043.
10. [check /admin] "Módulos" shows "Correo sin atender" on; next 08:00 summary has one line "Correo sin atender: {count}." (BZ-001, R-I13) when mails from the last day are pending. A non-admin typing `/correo` gets no list (R-I1).

## Ventas (`/ventas`)

**Precondition:** `sales` on and set up (turn-on.md section 6: proforma sheet, company mailbox signed in, operations folder, "Ventas" given in "Permisos" and the person's e-mail (AD-103 "Correo") on their card); `expenses` on (else no "Registrar pago"). Use a throwaway customer in Catálogo with your own test e-mail (placeholder `prueba@example.com`). Role: a user with Ventas unless stated; the admin sees all quotations (R-Q49).

1. User (Ventas): type `/ventas`. Expect VE-001 "Hola {name}. ¿Qué hacemos?" with "Nueva cotización", "Mis cotizaciones" (admin: "Cotizaciones"), "Por cobrar (n)", then "Catálogo" (with that area) and "Salir".
2. Press "Nueva cotización". Expect VE-002 "¿Para qué cliente? Escribe parte del nombre." Type part of the test customer's name.
3. Expect VE-003 (customer, currency, terms) with "Es este" / "Otro cliente". Press "Es este". Expect VE-006 "Productos y cantidades, uno por línea." (R-Q23). Check Drive: folder `<number>_<customer>/1_Cotizacion/` with `<number>_proforma_v1` (R-Q30).
4. Type `100 inca kola 500 ml` (a product in the catalog; a name made only of filler words such as "gaseosa 500 ml" is never matched by itself and asks VE-013 "Parecidos a ..."). Expect VE-007 "Aún sin precio. Borrador guardado." with "Poner precios ya", "Salir (borrador)", and "Pedir a proveedor" only with `purchases` on and the "Compras" area. Press "Poner precios ya".
5. With a supplier price on the product expect VE-018/VE-019 suggested prices with "Usar sugerido", "Cambiar % o T.C." (in soles: "Cambiar %"), "Escribir precios" (or VE-020 with "Escribir T.C." if SUNAT rate is missing); with none, VE-028 asks each price. Press "Escribir precios", type `inca kola a 1.50`. Expect VE-024/025/026 (internal margin), then VE-029 terms with "Usar estas" / "Cambiar texto"; press "Usar estas".
6. **[manual, in part]** Expect VE-031 "Borrador listo para enviar" and VE-032 card (customer, total, terms, "válida hasta") with "Enviar", "Editar", "Ver PDF". Press "Ver PDF": VE-043 gives the PDF link; open it and check it has no cost or margin (R-Q26).
7. Press "Editar": VE-033 "¿Qué cambio?" with "Precios", "Cantidades", "Condiciones de pago", "Validez" (VE-034), "Idioma del PDF" (only if 2+ templates), "Volver". Change "Validez" once and see VE-032 date move (R-Q34).
8. Edge (refusal): add a line with no price, press "Enviar". Expect VE-027 "Falta el precio de {product}. No envío con líneas sin precio." with "Escribir precio" / "Quitar línea" (R-Q29). Fix it.
9. **[manual, in part]** Edge: edit the proforma Google file by hand (change a quantity), then press "Enviar". Expect VE-040 "El archivo cambió en Drive. Ahora dice:" with "Enviar así", "Ver PDF", "Cancelar" (R-Q31). Press "Cancelar": nothing changes.
10. Edge: a customer with no e-mail on the card: "Enviar" answers VE-039 "no tiene correo en su ficha"; nothing is sent (R-Q33).
11. **[manual, in part]** Press "Enviar". Expect VE-037 "Enviada a {to}, en su hilo..." or VE-038 "...en un hilo nuevo ..." ("Ya no se puede editar"); a short VE-015 "se está enviando" may show first. Check mail: Sent has subject VE-201 `[<number>] Cotización · <customer>`, body VE-202, PDF attached, signature VE-204. In /admin the quotation is "Enviada" with a validity date.
12. Admin/owner (other chat): receives VE-088 "{who} envió {number} a {customer}: {total}." (notice, R-Q33).
13. **[manual, in part]** As the customer (the test address), reply in the thread with a PDF/image attached. Expect (when the mailbox verifies the sender and the address is on the customer card, E-D693; otherwise VE-527 with only "Otra cosa") to the creator VE-044 `{customer} respondió: "{snippet}"` with "Aceptó y pagó", "Aceptó, sin pago", "Otra cosa" (R-Q38). Check Drive `2_Pagos/` holds the attachment (trusted reply only; VE-098 if Drive is down).
14. Press "Aceptó, sin pago". Expect VE-047 "Aceptada. No respondo nada..." with "Ver hilo" / "Listo". Card state "Aceptada". No mail is sent to the customer. Edge: the other person (admin) pressing a button on the same reply gets VE-048 "{who} ya lo registró a las {time}: {what}." with "Ver comprobante"/"Corregir" when the first answer recorded a payment, without buttons otherwise (R-Q39).
15. Payment: `/ventas` -> "Mis cotizaciones" -> the quotation -> "Registrar pago" (or press "Aceptó y pagó" at step 14). Expect VE-054 "¿Cuánto llegó (USD)?", type `100`; VE-055 account list with "Efectivo" and "la habitual"; VE-057 asks evidence (photo/PDF; a Word/Excel gets VE-078; not asked after "Aceptó y pagó" when the reply carried a file, which is the evidence); VE-059 summary with "Confirmar" / "Cambiar fecha" / "Cambiar". Press "Confirmar".
16. Expect VE-061 "Pagado {paid} de {total} · faltan {owed}. Guardado {file}. Fila en Gastos › {tab}" with "Sigue debiendo", "Cerrar con nota", "Corregir monto". Check Drive `2_Pagos/<number>_pago_01.<ext>` and the Gastos sheet row: concept VE-301 `Transferencia de <customer> · <number>`, amount in D (soles) or F (dollars) (R-Q41). Admin gets VE-089.
17. Favour: register a second payment larger than owed. Expect VE-063 "Es más de lo que debe {number}" with "Queda a favor", "Corregir monto" ("Repartir" only if the customer owes on another quotation). Press "Queda a favor": VE-067 "quedan {extra} a favor del cliente" (R-Q42).
18. Favour applied: on the card press "Nueva versión" (VE-049 "Copié la v{prev} como borrador. ¿Qué cambio?"), raise a price, press "Usar estas", send it. Expect VE-042 "Enviada en el mismo hilo como {file}. La v{prev} queda como historial."; the card's payment state now counts the favour (E-D355; R-Q33). Mail body is VE-203 (version 2).
19. Correction: press "Corregir monto" under a payment answer. Expect VE-075 "Corrijo el pago de {amount} del {date}.", re-enter, "Confirmar". Expect VE-076 "Pago corregido. La fila de Gastos ahora dice:". Check the same Gastos row changed, no new row. It asks the account and the evidence again before VE-059. Only the registrar or admin may do this (R-Q44).
20. Bounce: send a second test quotation to a non-existent address `noexiste@example.invalid`. Expect VE-086 "No se pudo entregar a {to}: {reason}. La cotización sigue en Borrador." with "Corregir correo", "Ver tarjeta", "Más tarde". Press "Corregir correo": VE-087 "Escribe el correo correcto de {customer}." type `prueba@example.com`; send card returns (R-Q46).
21. Anular (on a card opened from "Mis cotizaciones"): on a draft press "Anular": VE-080 "¿Anulo el borrador? El número {number} queda cerrado." with "Anular"/"Volver"; confirm: VE-084 "Anulada." On a sent one: VE-081 "¿Anulo {number} ({customer}, enviada)? No escribo al cliente." with "Solo anular". Check no mail went out and the number stays taken.
22. Anular with money: on the paid quotation press "Anular": VE-082 "{customer} ya pagó {paid}. ¿Qué se hace con ese dinero?" with "Devolución", "Queda a favor", "Otro" (VE-069 asks a note). Expect VE-083 "Anulada. Pagado {paid} · nota: {note}." No Gastos row is written (R-Q47). If open purchases exist: VE-085 with "Anular {supplier}" / "Dejarlas".
23. **[manual, in part]** Por cobrar: `/ventas` -> "Por cobrar (n)" lists VE-071 rows (VE-522 `{customer} · faltan {owed}`); open one: VE-073 with "Registrar pago", "Recordar cliente". "Recordar cliente": VE-074 "Dejé un borrador de recordatorio en su hilo de Gmail" - check Gmail Drafts (VE-205), nothing sent. Empty: VE-072.
24. Cleanup: "Anular" test quotations; in Catálogo "Ocultar cliente" the test customer (turn-on.md section 6).

## Resultados (`/resultados`)

**Precondition:** `results` on ("Módulos" -> "Resultados" -> "Encender"; needs `sales`); at least one accepted quotation (a container) ideally with an embarque, a purchase and Gastos rows in a container category ("Ajustes" -> "Gastos" -> "Categorías embarque", owner only; defaults Transporte, Pallets, Fumigación, Agencia de carga, R-W5). Role: owner only (R-W2). Results are computed on request, nothing is stored or sent (R-W3).

1. Admin who is not the owner: type `/resultados`. Expect RS-009 "Solo el dueño ve los resultados." (R-W2).
2. Owner, before any quotation is accepted: `/resultados` answers RS-011 "Todavía no hay cotizaciones aceptadas."
3. Owner: type `/resultados`. Expect the newest container's RS-001 card titled `Resultados · <number> · <customer>`: "Venta ... / − Mercadería sin IGV ... / − Gastos del embarque (n) ... / = Resultado: ... margen". Buttons "Ver costos", "Otros embarques", "Mes".
4. Check "(proforma)" (RS-502) beside the sale while export invoices are not yet read, and "(pedido)" (RS-503) beside goods without a supplier invoice; the title ends "provisional" (RS-514) with "Falta: ..." naming what is missing, for example "factura de exportación, compra, gastos" or, with a purchase, "factura de exportación, factura del proveedor, gastos" (RS-509/510-513; R-W14). Nothing is guessed.
5. Edge: a container whose quotation has no rate: the card is replaced by RS-003 "La cotización no tiene tipo de cambio. Escríbelo (soles por 1 USD):". Type `abc` or `0`: RS-012 "Escribe un número mayor que 0 y menor que 100, con punto decimal y hasta 4 decimales, por ejemplo 3.75 (soles por 1 USD)". Type `3.50`: the RS-001 card returns with "(T.C. 3.50)" (RS-504), and the rate is kept for that container (R-W13).
6. Press "Ver costos": RS-004 "Mercadería / Gastos" with lines `<supplier> · factura <doc> · <net> + IGV <igv>` (RS-515), `· pedido ·` (RS-516) or `sin pedido confirmado` (RS-517); gastos marked "sin factura" (RS-518). Buttons "Añadir gasto", "Quitar gasto", "Volver".
7. Press "Añadir gasto": RS-005 "¿Qué gasto añado a este embarque?" - pick one (not a Compras supplier payment, R-W8). The RS-001 numbers change by that amount. Check the same gasto in /admin or the Gastos sheet is unchanged (only its container link).
8. Press "Quitar gasto": RS-013 "¿Qué gasto quito de este embarque?"; pick it. With none: RS-015 "Este embarque no tiene gastos."; with none to add: RS-014 "No hay gastos sin embarque." Edge: pressing an old button for a gasto that moved: RS-018 "Ese gasto ya cambió. No hice nada."
9. Press "Volver", then "Otros embarques": RS-010 list, newest first, each with result, margin and "cobrado n %" (RS-521) (R-W16); "Más" pages (RS-106).
10. Press "Mes": RS-020 "Embarques cargados: ... Ventas: ... Resultado de embarques: ... − Gastos sin embarque: ... = Queda en el mes: ... IGV por recuperar de estos embarques: ..." then "Hoy, de todos los meses: Por cobrar / Por pagar / Gastos sin factura" (R-W17, R-W18). Compare "Por cobrar" with the Ventas "Por cobrar" list. A container with no rate or a dollar gasto with no container is named and left out (RS-527/RS-528).
11. Press "Gastos sin embarque" on the month card: RS-021 list with "Total"; "Volver" returns to the month. On the month card, "Mes anterior" moves a month back and "Embarques" returns to the list.
12. Cross-check in Gastos: register a gasto in a container category as a person with Gastos only: it asks which container by number only, with "De ninguno", and shows no amounts (R-W6; texts `GA-` in expenses).

## Compras (purchases): supplier quotation, mail, order

Precondition: `catalog`, `bank`, `expenses`, `sales` on and set up (turn-on steps 2-6); "Módulos" → "Compras" → "Datos", "Encender", "Confirmar" (owner, /admin); server signed the mailbox in again. Test supplier in Catálogo with a quotation e-mail that is a throwaway address of yours, and one supplier with no quotation e-mail. Roles: the buyer is a user with the area `compras` (given in "Permisos" → "Ver permisos" → person → "Dar Compras"); paying needs `gastos` as well; the owner/admin sees everything. Leave payment out of the live run (it writes a real Gastos row).

1. Buyer: type `/compras`. Expect CP-001 "Hola {name}. ¿Qué hacemos?" with "Mis compras ({n})" (admin: "Compras ({n})"), "Por producto", "Por categoría", "Cotización anterior", "Por pagar ({n})", "Salir" (R-Q51); "Catálogo" shows before "Salir" only for someone with the catalog (the owner/admin).
2. Buyer: press "Por producto"; expect CP-094 "¿Qué producto? Escribe parte del nombre."; type part of a product name, pick it; CP-095 "Productos y cantidades, uno por línea."; type `100` (that many of the picked product) or a full line such as `100 gaseosa 500 ml` (CP-021 "No entendí…" if the line is not read). A line with only general words, like this one, gets CP-100 `¿Cuál es "{text}"?` with product buttons: press the product.
3. Expect CP-002 "Proveedor habitual: {supplier} (última compra {month})" or CP-003 "No tengo proveedor habitual…"; press the test supplier (or "Otro proveedor" and type part of its name, CP-005).
4. Expect CP-006 "¿Dónde se carga? Sugerida…"; press the suggested place (or "Otra sede", shown when there are more than two places: the supplier's branches plus the storage and loading ones); CP-007 "¿Fecha de entrega? (dd/mm)"; type `15/01` (type `mañana` to see CP-008 refusal first).
5. Expect CP-009 "Listo para pedir a {supplier}…"; press "Ver correo" (CP-010: subject CP-201, body CP-202, signed CP-213), then "Enviar" on the CP-009 message above it.
6. Expect CP-011 "Enviado a {supplier} en un hilo nuevo, firmado por ti." The owner/admin gets CP-086 "{who} pidió cotización a {supplier}…" (R-Q56). Check **[manual]** the mail is in the throwaway inbox and in the company mailbox Enviados; Drive: sale folder or `<number>_<supplier short>/` in the operations folder.
7. Supplier (you, from the throwaway address): reply in the same thread attaching a PDF quotation.
8. Buyer: expect CP-019 "{supplier} respondió con un archivo." with "Escribir precios", "No es cotización" (R-Q57). Press "Escribir precios".
9. Press "Sin IGV" or "Con IGV" (CP-015), type the unit price (CP-016; typing `otro` is the replacement path, CP-022); if CP-024 asks validity press "No dice".
10. Expect CP-026 "{reference} · {net} sin IGV ({gross} con IGV). Precios al historial." Check (the real Drive: **[manual]**) PDF saved as `1_Cotizacion/Proveedores/<number>_compra_<Supplier-short>_<reference>.pdf` in Drive (R-Q58); the price shows in Catálogo history.
11. Expect CP-033 "…¿Confirmo el pedido a {supplier} en su hilo?"; press "Confirmar pedido".
12. Expect CP-034/CP-035 "Pedido confirmado. …Por pagar {gross} con IGV…" (CP-034 names the sale cost when it came from a sale); the second mail "Hola {contact}, está todo conforme…" (CP-204) is in the thread. The admin gets CP-037 with "Pagar" / "Más tarde": press "Más tarde".
13. Buyer: `/compras` → "Mis compras ({n})" → the request; expect the card CP-093 with state "Aceptada" (CP-506); press "Ver hilo" (needs the mailbox read sign-in).
14. Owner in /admin: "Módulos" → "Compras" shows "Compras: encendido."; "Ajustes" → "Compras" shows "Cuenta habitual" and "Horas sin respuesta" (CP-530, CP-531), plus the assembly and IGV rows.
15. Refusal A (CP-012): request from the supplier with no quotation e-mail; expect "{supplier} no tiene correo de cotizaciones." with "Escribir correo" and "Precio a mano"; type `no-es-correo` and expect CP-014 `"no-es-correo" no parece un correo. Escríbelo de nuevo.`
16. Refusal B: a person with another business area but not `compras` types `/compras`; expect K-002 "No tienes acceso a Compras." (K-006 is only for someone whose areas are all guest areas, such as Contenedor).
17. Clean up: card → "Anular" → CP-080 "¿Anulo la solicitud a {supplier}? No le escribo." → "Solo anular" (a sent request; CP-084 "Anulada."); then "Ocultar proveedor" in Catálogo and "Ocultar".

## Embarques (exports): shipment, container data, forwarder, proforma amounts

Precondition: `sales` on with a quotation that can be accepted (Ventas flow, ends "Aceptada"); `expenses` on; loading place and anexo code in Catálogo (no anexo: EM-009 warning, no guide); "Módulos" → "Embarques" → "Datos", "Encender" (owner); "Mensajes" EM-301 and EM-304 filled (else no packing PDF). Roles: owner/admin (confirms container, approves BL, "Anular embarque"); user with `embarques` (does every other step); the forwarder is a person added in the bot with only the guest area `Contenedor` ("Dar Contenedor", linked to one customer with "Quién confirma"): receives EM-003/004/005/007 and presses only their buttons, has no command (R-E5). Use your own second account as the forwarder. **[manual]**

1. Admin: in Ventas accept a test quotation (`/ventas` → quotation → reply to its mail → "Aceptó, sin pago"; **[manual]** the real mail). Within about 5 minutes the admin gets EM-002 "Cotización aceptada: {cases} cajas, {total}. ¿Confirmas el contenedor?" (R-E4).
2. Admin: press "Quién confirma" (EM-103); expect EM-006 "¿Quién confirma por {customer}?"; pick the forwarder account (only people with area Contenedor appear).
3. Forwarder: expect EM-003 "Proforma v{version} aceptada: {cases} cajas, {total}. ¿Confirmas el contenedor?" with "Confirmar" / "Aún no". Press "Aún no": EM-005 "De acuerdo. Queda sin confirmar."; ask the admin to re-send via "Quién confirma", then press "Confirmar".
4. Forwarder: expect EM-007 "Contenedor confirmado. Gracias." Admin: EM-008 "{person} confirmó el contenedor. Proforma v{version} congelada. ¿Dónde se carga?" with branch buttons and "Va al puerto"; press the branch (EM-009 warns if it has no anexo).
5. Edge (R-E5): the forwarder types `/embarques`; expect K-006 "Aún no tienes áreas. Pide acceso al administrador." (a guest area opens no command and no list); a typed answer or a file from the forwarder is refused too.
6. Embarques user: `/embarques`; expect EM-001 "Embarques abiertos:" with rows `<number> · <customer>` described by the next step (EM-501..509); open the row; card EM-011 `{customer} · booking {booking}` with steps (✓ → ·) and the line "Cobrado: {paid} de {total}" (EM-520), shown only to the admin unless Ajustes "Quién ve lo cobrado" (EM-525) is "Todo Embarques" (E-D419).
7. Press "Datos de carga" (EM-119): EM-013 booking number (type `BKG123`), EM-035 (press "40' HC"), EM-014 `20/01`, EM-015 hour button or "Otra hora", EM-016 port (R-E11).
8. Expect EM-018 "Aviso de carga para {contact} ({supplier})" with the EM-201 text, "Ya avisé", "No avisar", and "Enviar" (mail as a new thread, R-E33; the loading contact's address must be on the card; "Enviar" is **[manual]**).
9. Press "Datos de unidad" (EM-120): EM-020; paste `Contenedor: ABCU1234567` / `Placa: ABC-123` lines; expect EM-019 "Unidad asignada", press "Correcto".
10. Press "Hacer guía" (EM-125): the bot asks each missing fact one at a time (EM-021 "Falta: {field}. Escribe el dato:", "DAM" first), with the seals (EM-022) and the pallets (EM-023) among them; expect EM-024 "Datos de la guía… Emítela en SOL y envíame el PDF."; "Cambiar peso" tests EM-036 (1 to 100000 kg); issue it in SOL by hand **[manual]** and press "Subir guía" and send the PDF (or "Ya la hice en SOL", which closes the step with no file); expect EM-025 "Guía {doc} guardada." or EM-026 "⚠ La guía dice {field} {found}; anotado: {expected}." with "Haré otra" / "Vale la guía" (the operation takes the guide's value; R-E17).
11. Optional rest (ticket, packing list, invoice, BL, "Zarpó", DAM): "Subir ticket" → EM-041, "Ver packing list"; EM-043 the net weight per unit, EM-045 packing list, "Correcto"; "Subir factura" → EM-047 (the invoice data), "Subir factura" again, send the PDF or XML → EM-048/049 (invoice equals proforma v{n}); "Enviar" (EM-145) on the card: EM-053 reply for the agency with "Ya los envié"; "Subir BL" → EM-055 "Borrador del BL" with the button "Conforme" (EM-139; admin approves, EM-058); "Zarpó" EM-060; "Subir DAM" EM-069; admin/embarques "Cerrar operación" → EM-061 "Llegó la DAM regularizada. Operación cerrada." (cannot reopen).
12. Proforma change (amounts): in the card press "Más" → "Cambiar proforma": EM-030 "La agencia ya tiene la proforma v{version}. Un cambio crea la v{next}." (or only after documents are sent) → "Crear v2" (EM-175); after the Ventas edit (with its new PDF) press "Usar v2" (EM-129) on the card: EM-031 "v2: {cases} cajas, {total} (antes {old_total})", then "Usar" → EM-032. Someone without Ventas rights sees neither "Cambiar proforma" nor "Usar v2"; an old button answers EM-034 "Eso se hace en Ventas…".
13. Check Drive: folder `<number>_<customer>` has `3_Carga`, `4_Documentos`, `5_Correos`; files named `<number>_<kind>[_<doc>].<ext>` (R-E9); the packing list Sheet and PDF; mail in the booking thread via "Más" → "Correos" (EM-542; shown only once the booking has a mail, and not after closing, when the card has only "Archivos"; Drive, Sheet and mail are **[manual]**). Check /admin: "Permisos" → "Ver permisos" shows the forwarder with only "Contenedor".
14. Clean up, on a shipment that is not closed: in Ventas "Anular" the quotation ("Solo anular"); the shipment card then shows EM-033 "Venta anulada en Ventas." and "Anular embarque" (admin; EM-012 "¿Anular este embarque? Los archivos se conservan.").

## Impuestos (`/impuestos`, module `tax`): pending walk

**Pending:** the module is off; walk this only after the owner turns it on ([turn-on.md, "11. `tax`"](turn-on.md#11-tax-impuestos)). Record the result here once done. Only the admin sees these screens; the bot never pays, declares or works out a tax.

1. **[manual]** Drive. Make the folder, share it with the bot's Google account, send its link in /admin "Módulos" > "Impuestos" > "Datos"; expect the bot to check the folder before saving. "Encender" > "Confirmar"; the bot restarts and the card says "encendido".
2. [admin] `/impuestos`; pick last month (months before "Primer mes de impuestos" are not offered). Attach the accountants' guide and type its amount; the month shows that amount.
3. [admin] "Marcar pago": tap the bank-book row that paid it. A month with an amount and no payment is named in the 08:00 summary (check the next morning).
4. [admin] "Devoluciones" lists the export IGV refund requests until a bank inflow is marked.
5. [admin] Edge: from `/correo`, a mail with those files > "Un mes de impuestos" files them to a month.
6. [check /admin] A non-admin typing `/impuestos` gets no screen.

## Captura (invoice photo on WhatsApp)

Precondition: capture is always on; the sender has a profile allowed to use a flow (R-3.8, else BR-R05 "No tienes permiso para registrar comprobantes de {flow}…"). Role: any registered sender (owner or user). Use a synthetic or your own real invoice photo, never a shared one.

1. **[manual]** a real photo on the real channel. Send a clear photo of a factura made to the company. Expect BR-S09 "📥 Recibido. Estoy leyendo tu comprobante #{id}." (several in a row: BR-S01 "Estoy procesando {n} comprobantes tuyos…").
2. Expect the summary (R-3.4, sent after the first file search settles, D206) with the detected flow (BR-R01/R02 "➡️ {flow}"). The buttons "✏️ Corregir" and "✖️ Anular" come only when a field was read from the printed text (D189) and delivery has not started (the files are still waited for, or none was found, BR-F07).
3. If the buyer is unclear: BR-R04 "No pude leer bien el {doc} del cliente… ¿Correcto?" with "Sí" and "Cambiar"; unknown buyer with `routing.unmatched: ask`: BR-R03 "¿En qué flujo lo registro?" with the flow buttons plus "Cancelar". The BR-R04 question has "Cancelar" too.
4. When the summary has the button, press "✏️ Corregir": field buttons appear (D215); press one and type the value (or type `total=45.50`; aliases `ruc`, `fecha`, `cliente`); the summary is shown again.
5. Type `/estado`; expect the five newest with "Para ver uno: /estado {id}" (ESTADO_HINT), or "Aún no tengo comprobantes tuyos." if none; `/estado 12` gives "El comprobante #12 está {state}." plus "Último aviso: …".
6. Type `/pendientes`; expect "Esto espera algo de ti:" with lines `#{id} · {issuer} · {total} · {state}` (a bounced flow B mail: "el correo rebotó; reenvíalo y toca [Ya lo envié]"), or "No tienes comprobantes pendientes." Pressing a pending question answers it (R-3.7).
7. Edge: send the same invoice again; expect BR-E04 "Este comprobante ya lo registré el {dd/mm} (#{id}): {issuer}, S/ {total}." (R-3.6).
8. Edge: send a blurry photo; expect BR-E01 "No pude leer este comprobante. Envíame una foto más cerca y con buena luz, o escríbeme los datos, uno por línea: ruc=… serie=F001 numero=123 fecha=dd/mm/aaaa total=…"; type those lines.
9. `/cancelar` with no id: "¿Cuál quieres cancelar?" with one button per cancellable invoice (`#{id} · {serie}-{numero}`), or "No tienes comprobantes que pueda cancelar."; press one: "🚫 Cancelado: no registraré el comprobante #{id}." A second press of the same button: "El comprobante #{id} ya está {state}; ya no se puede cancelar."
10. `/reprocesar 12` (or bare `/reprocesar` and press a button): "Vuelvo a intentar el comprobante #{id}." (only one that failed or waits for its files; one waiting for a better photo is told so; one whose files were searched a moment ago answers "Hace poco busqué los archivos…"; a typo id answers BR-S07 "No encontré el comprobante #{id}.").
11. **[manual]** Drive and Sheets. Check afterwards: the delivery message (BR-D16 or BR-D17, BR-D18 for a Sheets-only flow; "📎 Ver documentos" button, which answers with BR-D24; "📂 Abrir carpeta"/"📄 Abrir fila" links) and the Drive folder and Sheets row of the flow; /admin shows nothing to do for capture. An old button gives BR-S02 "Ese botón ya no aplica: el comprobante #{id} ya está {state}."

## Differences found while writing this script

Spec and code disagree here; the script follows the code. Fix the spec (or the code) when the run settles it.

- R-Q39 gives whoever answers second "Ver comprobante" and "Corregir"; the code adds them only when the first answer
  recorded a payment.
- R-Q25 and R-Q29 offer "Pedir a proveedor" with no condition; the code shows it only with `purchases` on and the
  "Compras" area.
- R-K22 (mvp0) lists only ventas, compras and embarques for invites; E-D241 adds recibos, gastos and contenedor, and the
  code allows them (`catalogo` is left out on purpose, R-C1).
- R-A2 and R-K18 omit the /admin rows "Módulos", "SUNAT" and "Solicitudes (n)"; the code has them.
- The receipts spec says the RC texts are edited in "Textos"; the screen is "Mensajes" (AD-105).
- R-C3 omits the catalog's "Historial" (CA-553, R-C27); "Revisar dudas" is CA-368 on the home and CA-363 on the first-load summary.
- R-G3 says E4c adds "Libro de bancos" to /gastos; the menu has four entries (GA-101 to GA-104).
- R-G4 says nothing is saved before a confirmation; the Gastos flow has no "Confirmar": the category press saves (GA-008, or GA-025 with no payment).
- R-E2 gives container confirmation to the admin; R-E5 lets the forwarder (area Contenedor) confirm (EM-003).
- R-E6 shows only branches with a loading service plus "Va al puerto"; turn-on.md only says "pick the loading place".
- The capture spec (R-10) writes "[Corregir] [Anular]"; the labels are "✏️ Corregir" and "✖️ Anular".
- R-A32 says a module switch is "asked again" without naming the button; the code uses "Confirmar" (AD-125).
- R-W19 (a register-invoice button after a mail invoice is filed) has no RS- text.
- R-C14 makes an exact name the product with no question; a name with only general words ("gaseosa 500 ml") has no
  brand word, so the matcher never calls it exact and Compras asks CP-100 (owner: spec or code?).
- R-Q51 lists "Catálogo" in the Compras home for everyone; the code shows it only to someone with the catalog.
- The inbox spec shows each /correo line with the day only (BZ-010); the screen shows the day and the time.
