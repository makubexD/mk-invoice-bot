"""The expenses module's Spanish texts: its ``GA-`` catalog and its titles and pieces (R-K5, spec §4)."""

from invoicebot.kernel.registry import AREA_TITLES
from invoicebot.kernel.texts import Catalog

EXPENSES = Catalog(
    "GA-",
    {
        "GA-001": "¿Qué hacemos?",
        "GA-002": (
            "Envíame la constancia de pago (foto o PDF). Si aún no pagas, escribe el nombre del proveedor."
        ),
        "GA-003": "Transferencia de {amount} a {payee}. ¿Qué es?",
        "GA-004": "No pude leer {field} en la constancia. Escríbelo.",
        "GA-005": "¿De qué cuenta salió el pago?",
        "GA-006": 'No tengo a "{text}". Envíame su RUC para registrarlo, o toca "Sin RUC".',
        "GA-007": "¿En qué categoría?",
        "GA-008": "Guardado en {path}. Falta su factura. Fila agregada al libro de bancos:\n{concept}",
        "GA-009": "{vendor} · {category}\nPagos: {payments}\nFactura: {invoice}{missing}",
        "GA-010": "¿Qué adjuntas?",
        "GA-011": "Envíame el archivo.",
        "GA-012": "¿Serie y número de la factura? (por ejemplo F001-123)",
        "GA-013": "¿Total de la factura?",
        "GA-014": "Factura {doc} guardada. La fila del libro de bancos ahora dice:\n{concept}",
        "GA-015": "Pago de {amount} registrado ({account}, {date}). Fila agregada al libro de bancos.",
        "GA-016": (
            "{number} queda anulado: conserva su número y su carpeta, y no pediré más documentos. ¿Anulo?"
        ),
        "GA-017": 'No encontré gastos con "{text}".',
        "GA-018": "Faltan documentos en {n} gastos:\n{lines}",
        "GA-019": (
            "Llegó la factura {doc} de {vendor} por {total}. La guardé en {number} y la fila del libro "
            "de bancos ahora dice:\n{concept}"
        ),
        "GA-020": "Encontré facturas de {vendor} que pueden ser de {number} (pagado {paid}). ¿Cuál es?{mail}",
        "GA-021": (
            "Ya no encuentro en el libro de bancos la fila {date} · {concept} · {amount}. "
            "No escribí nada. Si la borraste a mano, no hace falta hacer más."
        ),
        "GA-022": "Hay {n} filas iguales a {date} · {concept}. ¿Cuál cambio?",
        "GA-023": "Carpeta y libro de bancos:\n✓ {ok}{count_lines}{other_lines}{bank_lines}",
        "GA-024": "Marcado sin factura. La fila del libro de bancos dice:\n{concept}",
        "GA-025": "Guardado en {path}, sin pago; no se agregó fila al libro de bancos. Falta su factura.",
        "GA-028": "¿Con qué nombre corto lo guardo?",
        "GA-029": 'Encontré estos con "{text}". ¿Cuál es? Si ninguno, escribe otro nombre.',
        "GA-033": "Escribe el número del gasto o el nombre del proveedor.",
        "GA-034": "¿Cuál gasto?",
        "GA-035": "No hay gastos pendientes.",
        "GA-036": "No hay una cuenta activa en {currency}. Revisa el monto o sal con /gastos.",
        "GA-037": "{lines}",
        "GA-038": "No pude guardar la factura {doc} ahora. Vuelve a tocarla en un rato.",
    },
    title=AREA_TITLES["gastos"],
    samples={
        "account": ("la cuenta del pago", "Cuenta soles"),
        "amount": ("el monto", "S/ 250.00"),
        "bank_lines": ("lo que falta en el banco", "\n✗ Cuenta soles: falta el estado de noviembre"),
        "category": ("la categoría del gasto", "Transporte"),
        "concept": ("lo que dice la fila del libro", "12 Taller Ejemplo F001-45"),
        "count_lines": ("los totales por revisar", "\n✗ 1 pago sin carpeta"),
        "currency": ("la moneda", "USD"),
        "date": ("la fecha", "05/12"),
        "doc": ("el número de la factura", "F001-45"),
        "field": ("el dato que falta", "el monto"),
        "invoice": ("la factura, o que falta", "F001-45"),
        "lines": ("la lista de gastos", "· 12_Taller: falta factura"),
        "missing": ("los documentos que faltan", "\nFalta: constancia"),
        "n": ("cuántos son", "3"),
        "number": ("el número del gasto", "12"),
        "ok": ("los gastos que cuadran", "8 gastos con su fila"),
        "other_lines": ("otras observaciones", "\n✗ Pendiente con PDF: 14_Grifo"),
        "paid": ("lo que se pagó", "S/ 250.00"),
        "mail": (
            "quién envió por correo cada factura, y su asunto",
            "\n\nDel correo (revise quién lo envió):\nF001-5: someone@example.com «Su factura»",
        ),
        "path": ("la carpeta donde quedó", "Noviembre/12_Taller"),
        "payee": ("a quién se pagó", "Taller Ejemplo"),
        "payments": ("los pagos registrados", "S/ 250.00 el 05/12 (pagado)"),
        "text": ("lo que escribiste", "taller"),
        "total": ("el total de la factura", "S/ 250.00"),
        "vendor": ("el proveedor", "Taller Ejemplo"),
    },
)

#: Button and row titles, at most 20 characters once filled in.
TITLES = {
    "new_expense": "Nuevo gasto",
    "pending": "Pendientes ({n})",
    "search": "Buscar gasto",
    "exit": "Salir",
    "other_category": "Otra categoría",
    "no_ruc": "Sin RUC",
    "add_payment": "Registrar pago",
    "attach": "Adjuntar",
    "change_category": "Cambiar categoría",
    "no_invoice": "Marcar sin factura",
    "cancel": "Anular",
    "back": "Volver",
    "invoice": "Factura",
    "guia": "Guía",
    "quote": "Cotización",
    "payment_proof": "Constancia de pago",
    "other_document": "Otro documento",
    "more": "Más",
    "sheet_row": "Fila {n}",
    "see_pending": "Ver pendientes",
    "none_of_these": "Ninguno",
    "see_all": "Ver los {n}",
}

#: The parts the texts above are filled with, and the headings (R-K10).
PIECES = {
    "mail_heading": "Del correo (revise quién lo envió):",
    "mail_line": "{doc}: {sender} «{subject}»",
    "unknown_sender": "remitente desconocido",
    "no_subject": "sin asunto",
    **TITLES,
    "missing_line": "{number} · {vendor} · falta {documents}",
    "and_more": "y {n} más",
    # GA-023's lines (spec §4); each pair is singular and plural.
    "ok_one": "1 gasto con su fila",
    "ok_many": "{n} gastos con su fila",
    "unpaid_one": "\n✗ 1 gasto sin pago registrado",
    "unpaid_many": "\n✗ {n} gastos sin pago registrado",
    "no_folder_one": "\n✗ 1 pago sin carpeta",
    "no_folder_many": "\n✗ {n} pagos sin carpeta",
    "invoices_one": "\n✗ 1 factura pendiente ({vendors})",
    "invoices_many": "\n✗ {n} facturas pendientes ({vendors})",
    "shared_number": "{nn}: dos nombres ({names})",
    "pending_with_pdf": "{folder}: dice PENDIENTE y tiene PDF",
    "overpaid": "{number}: pagado más que la factura",
    # The lines of "Ver los {n}" and its heading.
    "closing": "cierre de {month}",
    "item_unpaid": "sin pago: {name}",
    "item_no_folder": "pago sin carpeta: {concept}",
    "item_invoice": "factura pendiente: {number} · {vendor}",
    "field_amount": "el monto",
    "field_date": "la fecha",
    "field_payee": "a quién se pagó",
    # What the Menú says beside the command.
    "menu_title": "Gastos y libro de bancos",
    "heading": "Gastos",
    "heading_expense": "Gastos · {number}",
    "record": "el gasto {number}",
    "no_payments": "ninguno",
    "payments_state": "{payments} ({state})",
    "invoice_missing": "falta",
    "invoice_not_applicable": "sin factura",
    "missing": "\nFalta: {documents}",
    "cancelled": "\nAnulado",
}
