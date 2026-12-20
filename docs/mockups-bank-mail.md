# Estados de cuenta by mail: chat mock-ups (E4e)

For the owner to review. Nothing here is built. Every name, number and amount is invented. Spec:
[specs/erp/mvp4a/spec.md](../specs/erp/mvp4a/spec.md), "Statements from the mailbox". Plan:
[plan-erp-bank-mail.md](plan-erp-bank-mail.md). Open choices: owner questions 79 to 81.

**What you do:** ask for the statement in the BCP app. **What the bot does:** takes it from the company mail a few
minutes later, files it and tells you. Interbank sends no mail, so you keep sending its PDF. Sending a PDF to the
bot works for every bank, as today.

## 1. Turning it on, in /admin

Two settings. The first is under "Archivos", the second on each account.

```
Estados de cuenta por correo
Remitente de los estados: (vacío = apagado)
Escribe la dirección que los envía.
[Cambiar] [Volver]
```

```
BCP soles · •••• 1234
¿Llega por correo?  Sí
[Cambiar] [Volver]
```

## 2. The month-end reminder says what to do per account

```
Estados de cuenta · octubre
Faltan por enviar (3):
• BCP soles: pídelo en la app del banco
• BCP dólares: pídelo en la app del banco
• Interbank soles: descárgalo y envíamelo
Los que pides en la app los tomo del correo. También puedes enviarme el PDF.
[Confirmar] [Más tarde] [Carpeta]
```

With the mail off, the reminder reads as today.

## 3. A statement arrived and was filed

```
Estados de cuenta
Llegó por correo: BCP soles · octubre 2026. Quité la clave y lo guardé como BCP soles 2026-10.pdf.
Por enviar: 2.
```

The questions about its movements follow as today ("Está bien" / "Corregir", unknown lines).

## 4. When it cannot be filed

Already filed (question 80):

```
Estados de cuenta
Llegó por correo BCP soles · octubre 2026, que ya tenía (BCP soles 2026-10.pdf). No cambié nada.
```

The password did not open it:

```
Estados de cuenta
Llegó por correo un estado de cuenta y no pude abrirlo con las claves guardadas. Envíamelo sin clave.
```

It is not a statement of one of your accounts:

```
Estados de cuenta
Llegó del banco un PDF por correo que no es un estado de cuenta de tus cuentas. Revísalo en el correo.
```

The month is still open:

```
Estados de cuenta
Llegó por correo el estado de BCP soles, pero su periodo (noviembre 2026) no es un mes completo. Pídelo cuando cierre el mes.
```

Drive or the mail failed five times:

```
Estados de cuenta
No pude archivar el estado de cuenta que llegó por correo. Descárgalo y envíamelo como PDF.
```

A statement whose lines do not add up to its totals is filed and reported to the admin as today.
