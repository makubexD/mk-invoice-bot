# Mock-up: step times in `/estado` (R-9.5)

Nothing here is built. It waits for [copy question 29](copy-questions.md). The values are synthetic.

Today:

```
El comprobante #12 está terminado.
```

Proposed, for an admin:

```
El comprobante #12 está terminado.

Tiempos:
• Descarga de la foto: 1 s
• Lectura: 8 s
• Destino: 1 s
• Validación: 1 s
• Consulta del documento: 42 s
• Entrega: 3 s
```

A step that failed and was retried would read `• Consulta del documento: 42 s (2 intentos)`.

## Open points

- A finished job is deleted, so durations exist only in the logs. Showing them needs a new table of step times.
- Who sees it: proposed admins only, since a sender cannot act on the times.
