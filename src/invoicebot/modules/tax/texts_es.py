"""The tax module's Spanish texts: its ``IM-`` catalog (specs/erp/tax)."""

from invoicebot.kernel.text_check import LABEL, MENU_DESCRIPTION, SUMMARY_LINE, VALUE_WORD
from invoicebot.kernel.texts import Catalog

#: Each constant below holds the id of its text, read from the effective texts (R-A3).
TITLE = "IM-100"
MARK = "IM-102"
ATTACH = "IM-103"
BACK = "IM-104"
MORE = "IM-105"
OTHER_MONTH = "IM-106"
REFUNDS = "IM-107"
NEW_REFUND = "IM-108"
APPROVED = "IM-109"
MARK_CREDIT = "IM-110"
REJECTED = "IM-111"
NOT_THERE = "IM-112"
GUIDE = "IM-113"
PROOF = "IM-114"
TYPE_AMOUNT = "IM-115"

DUE_LINE = "IM-501"
NO_PROOF_LINE = "IM-502"
COMPLETE_LINE = "IM-503"
NO_GUIDE_LINE = "IM-504"
NO_AMOUNT_LINE = "IM-505"
FILES_ONLY_LINE = "IM-506"
REFUNDS_OPEN_LINE = "IM-507"
NOTHING = "IM-508"
GUIDE_VALUE = "IM-509"
PAYMENT_VALUE = "IM-510"
ROW_LINE = "IM-511"
REFUND_LINE = "IM-512"
FILED = "IM-513"
WAS_APPROVED = "IM-514"
WAS_REJECTED = "IM-515"
PAID = "IM-516"
AMOUNT_MISSING = "IM-517"
NO_PROOF_NO_AMOUNT_LINE = "IM-518"
DUE_NO_GUIDE_LINE = "IM-519"

TAX = Catalog(
    "IM-",
    {
        "IM-001": "Impuestos {year}\n{lines}",
        "IM-002": "Impuestos {year}\nTodavía no hay ningún mes con datos.",
        "IM-010": "Impuestos · {month} {year}\nGuía: {guide}\nPago: {payment}\nConstancia: {proof}",
        "IM-011": "Impuestos · ¿Cuál es el pago?\n{lines}",
        "IM-012": "¿Qué vas a adjuntar?",
        "IM-013": "Envía el PDF o la foto.",
        "IM-014": "Escribe el importe de la guía en soles, por ejemplo 1240.00.",
        "IM-015": "No entendí ese importe. Escribe solo el número, por ejemplo 1240.00.",
        "IM-016": "Guardando el archivo…",
        "IM-017": "Guardé {file}.",
        "IM-018": "No pude guardar el archivo. Inténtalo otra vez.",
        "IM-019": "Solo puedo guardar PDF, JPG o PNG.",
        "IM-020": "Devoluciones de IGV\n{lines}",
        "IM-021": "Devolución · {month} {year} · S/ {amount}\nEstado: {state}\nArchivos: {files}",
        "IM-022": "Devoluciones de IGV\nTodavía no hay solicitudes.",
        "IM-023": "¿De qué mes es la solicitud?",
        "IM-024": (
            "Escribe el importe solicitado en soles, por ejemplo 8500.00. "
            "Si la presentaron otro día, añade la fecha: 8500.00 10/11."
        ),
        "IM-025": (
            "No hay movimientos del libro que puedan ser este pago. Cuando esté en el libro, márcalo aquí."
        ),
        "IM-026": "Ese movimiento ya está marcado.",
        "IM-027": "Elige el mes.",
        "IM-028": "Ya hay una solicitud de ese mes.",
        "IM-029": "Devoluciones · ¿Cuál es el abono?\n{lines}",
        "IM-030": "Ese dato ya cambió. Abre /impuestos otra vez.",
        "IM-031": "No entendí la solicitud. Escribe por ejemplo 8500.00 o 8500.00 10/11.",
        "IM-032": "Guardé los archivos del correo en {month} {year}: {files}.",
        "IM-033": "No guardé ningún archivo del correo en {month} {year}.",
        "IM-040": "Impuestos de {month}: por pagar S/ {amount}",
        "IM-060": "Carpeta de Drive de impuestos",
        "IM-061": "Primer mes de impuestos",
        "IM-062": "El primer mes que se lleva, como año-mes: 2026-01.",
        "IM-100": "Impuestos",
        "IM-101": "Impuestos del mes",
        "IM-102": "Marcar pago",
        "IM-103": "Adjuntar archivo",
        "IM-104": "Volver",
        "IM-105": "Más",
        "IM-106": "Otro mes",
        "IM-107": "Devoluciones",
        "IM-108": "Nueva solicitud",
        "IM-109": "Aprobada",
        "IM-110": "Marcar abono",
        "IM-111": "Rechazada",
        "IM-112": "No está",
        "IM-113": "Guía",
        "IM-114": "Constancia",
        "IM-115": "Escribir importe",
        "IM-501": "{month} · por pagar S/ {amount} (guía recibida)",
        "IM-502": "{month} · pagado S/ {amount} · falta la constancia",
        "IM-503": "{month} · completo",
        "IM-504": "{month} · pagado · falta la guía",
        "IM-505": "{month} · guía sin importe",
        "IM-506": "{month} · falta la guía",
        "IM-507": "Devoluciones en trámite: {count} · S/ {amount}",
        "IM-508": "—",
        "IM-509": "{file} · S/ {amount}",
        "IM-510": "{date} · S/ {amount}",
        "IM-511": '{n}. {date} · {account} · S/ {amount} · "{concept}"',
        "IM-512": "{n}. Solicitud {period} · S/ {amount} · {state}",
        "IM-513": "presentada {date}",
        "IM-514": "aprobada {date}",
        "IM-515": "rechazada {date}",
        "IM-516": "abonada {date}",
        "IM-517": "sin importe",
        "IM-518": "{month} · pagado · falta la constancia",
        "IM-519": "{month} · por pagar S/ {amount} (falta la guía)",
    },
    title="Impuestos",
    kinds={
        "IM-040": SUMMARY_LINE,
        "IM-101": MENU_DESCRIPTION,
        **{f"IM-{n}": LABEL for n in range(102, 116)},
        "IM-100": VALUE_WORD,
        **{f"IM-{n}": SUMMARY_LINE for n in (501, 502, 503, 504, 505, 506, 507, 509, 510, 511, 512, 518)},
        **{f"IM-{n}": VALUE_WORD for n in (508, 513, 514, 515, 516, 517)},
    },
    samples={
        "year": ("el año", "2026"),
        "month": ("el mes", "noviembre"),
        "lines": ("la lista", "Noviembre · completo"),
        "amount": ("el importe", "1,240.00"),
        "guide": ("la guía", "Guia_11-2026.pdf · S/ 1,240.00"),
        "payment": ("el pago", "15/12 · S/ 1,240.00"),
        "proof": ("la constancia", "Constancia_11-2026.pdf"),
        "file": ("el archivo", "Guia_11-2026.pdf"),
        "files": ("los archivos", "Guia_11-2026.pdf"),
        "state": ("el estado", "presentada 10/11"),
        "date": ("la fecha", "15/12"),
        "account": ("la cuenta", "Banco Ejemplo"),
        "concept": ("lo que dice el libro", "Pago impuestos"),
        "n": ("el número en la lista", "1"),
        "period": ("el mes de la solicitud", "ago-2026"),
        "count": ("cuántas solicitudes", "1"),
    },
)
