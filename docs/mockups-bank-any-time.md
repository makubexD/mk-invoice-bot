# Mock-ups: a statement sent with no step open (question 83, R-G54)

Synthetic values. Nothing here is built.

The person holds `admin` and sends a PDF without opening "Estados de cuenta". The bot reads it as a whole month of a
configured account and asks before doing anything:

```
🏦 Estados de cuenta
Parece el estado de cuenta BCP soles ··0000 de noviembre 2026. ¿Qué es?
[Estado de cuenta]  [Es una factura]
```

- **Estado de cuenta:** filed as today, with today's confirmation.
- **Es una factura:** goes to invoice capture as today.
- **No answer in 15 minutes:** goes to invoice capture, and the bot says so:

```
🏦 Estados de cuenta
No respondiste: traté el archivo como factura. Si era el estado de cuenta, envíalo otra vez desde
Admin → Estados de cuenta.
```

A PDF that is not such a match, and any PDF from someone without `admin`, is captured as today with no extra message.
