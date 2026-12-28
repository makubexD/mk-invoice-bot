# Runbook: pasar el libro antiguo a archivo

Guía para el dueño. Valores sintéticos.

## 1. Qué es

Hasta activar el interruptor, el libro antiguo (tu hoja de Gastos) y el "Libro de bancos" del bot (`generated_book`,
armado desde la base de datos) se escriben en paralelo.

## 2. Leer la comparación de fin de mes (GA-030)

1. La revisión mensual (GA-023) termina con la línea "Libro antiguo y libro nuevo: ...".
2. Puede decir "coinciden en todos los bancos y monedas", o "difieren en Banco A · PEN (S/ 12.50), ...".
3. La diferencia es por banco y moneda: el valor absoluto de lo que entra más lo que sale. Muestra primero algunas
   entradas y luego "y N más".
4. La línea solo se envía si `generated_book` está configurado. Es de solo lectura, no guarda nada y llega a quien
   recibe la revisión mensual.
5. Si hay diferencia, busca una fila que hayas escrito en el libro antiguo y que el bot no haya leído, o una fila
   borrada o editada a mano. Corrígela. La revisión del mes siguiente compara solo ese mes: el mes corregido no se vuelve a comparar.

## 3. Cuándo se puede activar

1. Solo cuando la última revisión mensual que comparó los libros coincidió. Una revisión más nueva que se saltó la
   comparación no cuenta.
2. `generated_book` debe estar configurado en los ajustes de gastos. La configuración rechaza `old_book_archived` sin
   `generated_book`; el arranque rechaza que `generated_book` sea el mismo archivo que el libro antiguo o que la copia
   de los contadores.
3. Si la última revisión no coincidió, cada sincronización se rechaza con un error en el log ("old_book_archived is
   on but the last monthly check ... did not match") y la tarea queda marcada como degradada: no se sincroniza nada
   hasta que pongas el interruptor en `false` y reinicies. Una revisión nunca lo desbloquea: con el interruptor
   activo las revisiones ya no comparan los libros. Poner `false` es seguro mientras no haya corrido ninguna
   sincronización permitida (no existe la fila de auditoría `old_book_archive_started`); después ya no.
4. Antes de activar, deja de escribir en el libro antiguo y espera una sincronización diaria (o confirma que corrió
   después de tu última edición): lo que escribas después no llega a la base de datos, al libro nuevo ni a la copia.
5. Termina o deshaz cualquier lote de `mailbox-file` o `mailbox-unfile`: con el interruptor activo, `--apply` se
   rechaza.
6. Revisa que el bot ya tenga una vía para tus otras filas (ITF, comisiones, transferencias, cobros): `itf_start`
   configurado y estados de cuenta leídos (E4d activo). Si no, esas filas no tendrán por dónde entrar y el cambio no
   se deshace.

## 4. Cómo activar

1. En `erp.yaml` (la copia viva está en `$LIVE_ROOT/config/erp.yaml`, nunca en el repositorio), dentro de
   `modules.expenses.book`, agrega `old_book_archived: true`.
2. Comprueba la configuración (el check solo revisa el archivo: no confirma que los libros coincidieron; si no
   dice `ok`, no reinicies):

   ```sh
   uv run python scripts/check_erp_config.py "$LIVE_ROOT/config/erp.yaml"
   ```

3. Reinicia la aplicación:

   ```sh
   podman restart -t 100 "$APP"
   ```

   Los cambios a mano se leen solo al arrancar. `LIVE_ROOT` y `APP` se explican en
   [docs/manual/README.md](manual/README.md#conventions).

4. Es en un solo sentido: no lo vuelvas a `false` (las filas guardadas mientras tanto necesitarían una
   reproducción; E-D801, E-D803).
5. La primera sincronización permitida escribe una fila de auditoría `old_book_archive_started`.

## 5. Qué sigue funcionando después

1. La base de datos sigue funcionando.
2. El "Libro de bancos" generado se sigue actualizando.
3. La copia de los contadores se vuelve a armar desde la base de datos, en el mismo archivo, pestaña y columnas A a
   M (conservando las filas de encabezado del libro antiguo). Solo se escriben las columnas A a G y K; H, I, J, L y M
   quedan vacías.
4. El bot ya no escribe nada más en el libro antiguo.
5. Una fila del bot se marca como presente en la base de datos sin una fila en la hoja. Si ya tenía elegida una fila
   de la hoja, queda pendiente y aparece como retenida para que la resuelvas.
6. GA-030 ya no se envía.
7. El libro antiguo no se renombra (" (archivo)" llega después, con el interruptor final del menú, E-D802).
8. Todavía no existe el interruptor en el menú.

## 6. Filas del dueño

1. Después del cambio, deja de escribir en el libro antiguo.
2. Tus filas entran por el flujo de Gastos del bot: envía la foto o el PDF de la constancia de pago, o escribe el
   nombre del proveedor.
3. El bot las guarda en la base de datos. El mensaje inicial es GA-002: "Envíame la constancia de pago (foto o PDF).
   Si aún no pagas, escribe el nombre del proveedor."

## 7. Si algo sale mal (no hay vuelta atrás)

1. No hay forma de deshacer el interruptor.
2. No lo pongas de nuevo en `false` una vez que corrió una sincronización permitida y se escribieron filas solo en
   la base de datos (la excepción segura está en la sección 3).
3. En su lugar: deja el libro antiguo como archivo de solo lectura, corrige los datos en la base de datos o en el
   "Libro de bancos" generado a través del bot, y pide ayuda al desarrollador antes de tocar el ajuste.

## 8. Revisar que un mes esté terminado

1. Un mes (`YYYY-MM`) está terminado cuando las cuatro líneas de abajo pasan. El comando es de solo lectura y
   necesita `DATABASE_URL`: `invoicebot reconcile-month-done --month 2026-10`.
2. Imprime `nombre: pass (0)` o `nombre: fail (N)`, solo conteos (ni nombres, ni montos, ni ids). Código de salida 0
   si las cuatro pasan, 1 si alguna falla, 2 si el mes está mal escrito, falta `DATABASE_URL`, no se puede leer `erp.yaml` (o falta `modules.bank`) o la base de datos no responde.
3. `open_lines`: líneas del estado de cuenta sin fila del libro y sin respuesta, o con respuesta `later`, `gone`,
   `expense` o `sale` sin fila, aunque el estado aún no esté conciliado; cuentan como abiertas. Una línea aparcada (`skip`) no falla.
4. `without_document`: líneas enlazadas a un gasto cuyo documento sigue en `missing`, o a una fila escrita a mano, sin gasto, que aún lleva la marca PENDIENTE.
5. `totals`: estados de cuenta del mes sin totales, cuyas líneas nunca se leyeron o fallaron al leerse, o cuyos totales
   no coinciden con la suma de sus líneas; suma además una falla por cada cuenta activa sin estado de cuenta archivado
   para el mes. Compara los totales del estado de cuenta con sus líneas leídas; la comparación con el libro de la hoja
   sigue siendo GA-030.
6. `compare_findings`: falla mientras haya filas guardadas por `reconcile-compare` para ese mes; si nunca se corrió
   `reconcile-compare` para el mes, pasa sin avisar: córrelo antes.
