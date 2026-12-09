# Message copy: questions for the owner

From the copy review of 2026-12-09. Covered: all 1,627 texts of the ten ERP catalogs (admin, bank, catalog, expenses,
exports, inbox, purchases, receipts, results, sales) plus the kernel texts, checked for the tú/usted voice, missing
accents, internal ids, label and description limits; and every Spanish string literal in `modules/` and `kernel/`
outside the catalogs. Fixed: GA-532 said "revise" (usted) in a tú chat; `tests/unit/test_texts_tone.py` now keeps the
chat in one voice. Spelling and accents are clean, and no label is over the WhatsApp limits (`kernel/context.py` cuts
every button title to 20 characters, including names put into a label such as "Anular {supplier}").

## Questions

1. **Fixed Spanish in the Embarques screens.** The check reports and the invoice preview build their field labels in
   code, so they cannot be changed in /admin (R-A3): `exports/screens_bl.py` ("Consignatario", "Puerto de embarque",
   "(el BL dice …)", "✓ Líneas"), `exports/screens_invoice.py` ("Cliente:", "Identificación:", "Dirección:", "Moneda:",
   "Observación:", "Forma de pago:", "Línea N", "Número de líneas") and `exports/screens_guide.py` ("Motivo:
   Exportación · DAM", "· línea"). Should they move into the `EM-` catalog (each needs a spec row and a sample), or
   stay fixed because they mirror the document's own field names?
2. **Formal mail.** Mail to a customer or the agency uses "Estimados" and "adjuntamos" (EM-202, VE-203), while the chat
   speaks tú. Is that the intended split?
3. **Message codes in chat.** AD-039 tells the admin to type a message's code ("AD-012"). Keep showing codes in the
   admin's own screen only?
4. **Long names in buttons.** A label with a supplier or area name is cut at 20 characters, so "Anular Frutos del
   Valle SAC" reads "Anular Frutos del V". Cut at a word instead?
