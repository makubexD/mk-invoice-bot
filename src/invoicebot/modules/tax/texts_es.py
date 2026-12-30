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
MAIL_MONTH = "IM-120"
MAIL_SAVED = "IM-121"
MAIL_NO_AMOUNT = "IM-122"
MAIL_GAVE_UP = "IM-134"
PROPOSAL = "IM-123"
SEARCH_NOTHING = "IM-124"
SEARCHING = "IM-139"
FIND_MAIL = "IM-140"
MAIL_UNPROVEN = "IM-141"
SENDER_YES = "IM-142"
SENDER_NO = "IM-143"
SENDER_DROPPED = "IM-144"
PROPOSAL_YES = "IM-137"
PROPOSAL_NO = "IM-138"
MAIL_PROOF = "IM-135"
MAIL_PROOF_GAVE_UP = "IM-136"
MAIL_REPLACE = "IM-125"
MAIL_AMOUNT = "IM-126"
MAIL_ANSWERED = "IM-127"
MAIL_KEPT_AMOUNT = "IM-128"
FIX_AMOUNT = "IM-129"
REPLACE = "IM-130"
KEEP_CURRENT = "IM-131"
USE_GUIDE_AMOUNT = "IM-132"
KEEP_TYPED_AMOUNT = "IM-133"
REFUND_PROPOSAL = "IM-145"
REFUND_YES_THAT = "IM-146"
REFUND_OTHER = "IM-147"
REFUND_SINGLE = "IM-148"
APPROVE_ASK = "IM-149"
TODAY = "IM-150"
APPROVE_BAD = "IM-151"
RESOLUTION_ASK = "IM-152"
RESOLUTION_UNREAD = "IM-153"
RESOLUTION_PROPOSAL = "IM-154"
RESOLUTION_WAITING = "IM-155"
REFUND_NOT_YET = "IM-156"
REFUND_OTHER_INFLOWS = "IM-157"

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
        "IM-023": "¿De qué mes es la solicitud? También puedes enviar la resolución (foto o PDF) y la leo.",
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
        "IM-063": "Remitentes del correo de impuestos",
        "IM-064": (
            "Direcciones o @dominios del contador, separados por comas. "
            "Vacío: el bot no busca correos de impuestos."
        ),
        "IM-065": "Palabras del asunto de impuestos",
        "IM-066": (
            "Palabras separadas por comas; el correo debe llevar una en el asunto. Por defecto: Impuesto."
        ),
        "IM-067": "Nombre del pago de impuestos en el libro",
        "IM-068": "El nombre con que se escribe el pago en el libro. Por defecto: Pago impuestos SUNAT.",
        "IM-100": "Impuestos",
        "IM-120": "Llegó por correo una guía de impuestos y no pude confirmar de qué mes es. ¿De qué mes es?",
        "IM-121": "Guía de impuestos de {month} guardada ({file}). Importe leído: S/ {amount}.",
        "IM-122": "Guía de impuestos de {month} guardada ({file}). No pude leer el importe.",
        "IM-123": "Es el pago del impuesto de {month} (guía S/ {amount}). ¿Lo registro?",
        "IM-124": "No encontré en el correo una guía de impuestos de los últimos 90 días.",
        "IM-141": (
            "Llegó un correo que dice venir de la dirección de tu contador, "
            "pero no pude comprobar quién lo envió.\n"
            "De: {sender}\nFecha: {date}\nAsunto: {subject}\nArchivo: {file}\n"
            "¿Es de tu contador? Si dudas, pregúntale antes de responder."
        ),
        "IM-142": "Sí, es suyo",
        "IM-143": "No es suyo",
        "IM-144": "Listo, dejo ese correo de lado.",
        "IM-145": "Es el abono de la devolución de {month} (S/ {amount}). ¿Lo registro?",
        "IM-146": "Sí, es ese",
        "IM-147": "Otro",
        "IM-148": "Devoluciones · ¿Es este el abono?\n{lines}",
        "IM-149": "¿Qué día salió la resolución? Escribe la fecha, por ejemplo 05/11, o toca Hoy.",
        "IM-150": "Hoy",
        "IM-151": "No entendí la fecha, o es anterior a la presentación. Escribe por ejemplo 05/11.",
        "IM-152": "Elige el mes, o envía la resolución como foto o PDF.",
        "IM-153": "No pude leer la resolución con seguridad. Elige el mes y escribe el importe como siempre.",
        "IM-155": (
            "Ya tengo una resolución esperando tu respuesta: elige uno de los dos botones de abajo. "
            "Si enviaste otro archivo, no lo guardé; envíalo de nuevo después."
        ),
        "IM-156": (
            "No veo en el libro un ingreso de S/ {amount} desde el {filed}, "
            "el día en que se presentó la solicitud. "
            "Si el abono todavía no está, te lo propongo cuando cargues su estado de cuenta. "
            "Si ya está con otro importe o fecha, búscalo en Ver otros ingresos."
        ),
        "IM-157": "Ver otros ingresos",
        "IM-154": (
            "Leí la resolución: devolución de {month} {year} por S/ {amount}, presentada el {filed} "
            "y resuelta el {resolved}. ¿La registro como aprobada?"
        ),
        "IM-139": "Busco la guía en el correo. Si la encuentro, te aviso.",
        "IM-140": "Buscar en el correo",
        "IM-137": "Sí, registrar",
        "IM-138": "No es eso",
        "IM-134": "No pude guardar una guía de impuestos que llegó por correo. Revísala en el correo.",
        "IM-136": "No pude guardar una constancia de pago que enviaste por correo. Revísala en el correo.",
        "IM-135": "Constancia de pago de {month} guardada ({file}).",
        "IM-125": "Ya hay una guía de impuestos de {month}. ¿La reemplazo con la que llegó por correo?",
        "IM-126": "La guía de {month} dice S/ {read} y el importe escrito es S/ {typed}. ¿Cuál queda?",
        "IM-127": "Listo, sigo con la guía.",
        "IM-128": "Guía de impuestos de {month} guardada ({file}). El importe escrito se queda.",
        "IM-129": "Corregir importe",
        "IM-130": "Reemplazar",
        "IM-131": "Dejar la actual",
        "IM-132": "Usar el de la guía",
        "IM-133": "Dejar el escrito",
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
        "IM-520": "Impuestos",
        "IM-521": "Impuestos, esperando un archivo del mes",
        "IM-522": "Impuestos, esperando el monto pagado",
        "IM-523": "Impuestos, esperando el monto de la devolución",
        "IM-524": "{step}: {month} {year}",
        "IM-525": "Retomar {month}",
    },
    title="Impuestos",
    kinds={
        "IM-040": SUMMARY_LINE,
        "IM-101": MENU_DESCRIPTION,
        **{
            f"IM-{n}": LABEL
            for n in (*range(102, 116), 129, 130, 131, 132, 133, 137, 138, 140, 142, 143, 146, 147, 150, 157)
        },
        "IM-100": VALUE_WORD,
        **{f"IM-{n}": SUMMARY_LINE for n in (501, 502, 503, 504, 505, 506, 507, 509, 510, 511, 512, 518)},
        **{f"IM-{n}": VALUE_WORD for n in (508, 513, 514, 515, 516, 517)},
        "IM-520": SUMMARY_LINE,
        "IM-521": SUMMARY_LINE,
        "IM-522": SUMMARY_LINE,
        "IM-523": SUMMARY_LINE,
        "IM-524": SUMMARY_LINE,
        "IM-525": LABEL,
    },
    samples={
        "step": ("dónde estaba la conversación", "Impuestos, esperando un archivo del mes"),
        "year": ("el año", "2026"),
        "month": ("el mes", "noviembre"),
        "lines": ("la lista", "Noviembre · completo"),
        "amount": ("el importe", "1,240.00"),
        "read": ("el importe que dice la guía", "1,240.00"),
        "typed": ("el importe escrito antes", "1,200.00"),
        "guide": ("la guía", "Guia_11-2026.pdf · S/ 1,240.00"),
        "payment": ("el pago", "15/12 · S/ 1,240.00"),
        "proof": ("la constancia", "Constancia_11-2026.pdf"),
        "sender": ("la dirección del remitente", "contador@ejemplo.pe"),
        "subject": ("el asunto del correo", "Impuesto Octubre 2026"),
        "file": ("el archivo", "Guia_11-2026.pdf"),
        "files": ("los archivos", "Guia_11-2026.pdf"),
        "filed": ("el día de la presentación", "21/10/2026"),
        "resolved": ("el día de la resolución", "05/11/2026"),
        "state": ("el estado", "presentada 10/11"),
        "date": ("la fecha", "15/12"),
        "account": ("la cuenta", "Banco Ejemplo"),
        "concept": ("lo que dice el libro", "Pago impuestos"),
        "n": ("el número en la lista", "1"),
        "period": ("el mes de la solicitud", "ago-2026"),
        "count": ("cuántas solicitudes", "1"),
    },
)
