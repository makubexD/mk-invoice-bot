"""The partner module's Spanish texts: its ``PD-`` catalog (specs/erp/partner)."""

from invoicebot.kernel.text_check import LABEL, MENU_DESCRIPTION, SUMMARY_LINE, VALUE_WORD
from invoicebot.kernel.texts import Catalog

#: Each constant below holds the id of its text, read from the effective texts (R-A3).
TITLE = "PD-001"
MENU = "PD-002"
HELLO = "PD-010"
OPERATIONS = "PD-011"
CATALOG = "PD-012"
NO_OPERATIONS = "PD-013"
NO_PRODUCTS = "PD-014"
HOW_TO_START = "PD-020"
PICK_PAST = "PD-021"
PICK_SUPPLIER_QUOTE = "PD-022"
ASK_LINE = "PD-023"
LINE_ADDED = "PD-024"
BAD_LINE = "PD-025"
KEPT_COSTS = "PD-026"
NOTHING_TO_COPY = "PD-027"
NOTHING_TO_SUBMIT = "PD-028"
PICK_OPERATION = "PD-029"
ASK_METHOD = "PD-030"
ASK_TOTAL_MARKUP = "PD-031"
ASK_LINE_MARKUP = "PD-032"
PREVIEW = "PD-033"
BAD_MARKUP = "PD-034"
ASK_TYPED_RATE = "PD-035"
BAD_RATE = "PD-036"
MINE = "PD-037"
NO_QUOTES = "PD-038"
QUOTE_CARD = "PD-039"
SUBMITTED = "PD-040"
ASK_APPROVAL = "PD-041"
APPROVED_OWNER = "PD-042"
APPROVED_PARTNER = "PD-043"
ASK_NOTE = "PD-044"
RETURNED = "PD-045"
RATE_MISSING = "PD-046"
REJECTED = "PD-047"
ALREADY_DECIDED = "PD-049"
THREAD_FOUND = "PD-050"
NO_THREAD = "PD-051"
INCOMING_QUOTE = "PD-060"
INCOMING_QUOTE_UNKNOWN_OPERATION = "PD-061"
FILES_FILED = "PD-062"
FILES_LEFT_OUT = "PD-063"
MAIL_UNREAD = "PD-069"
PICK_MAIL_THREAD = "PD-064"
NO_CUSTOMER_THREADS = "PD-065"
THREAD_LINE = "PD-066"
THREAD_SET = "PD-067"
THREAD_REFUSED = "PD-068"
OWNER_ONLY = "PD-070"
COMPANIES = "PD-090"
COMPANY_CARD = "PD-091"
EMAIL_TAKEN = "PD-092"
OPERATION_CREATED = "PD-093"
ASK_NAME = "PD-094"
ASK_EMAIL = "PD-095"
ASK_CUSTOMER = "PD-096"
BAD_NAME = "PD-097"
BAD_EMAIL = "PD-098"
BAD_SEARCH = "PD-099"

OPERATIONS_BUTTON = "PD-101"
CATALOG_BUTTON = "PD-102"
BACK = "PD-103"
MORE = "PD-104"
NEW_COMPANY_BUTTON = "PD-105"
ADD_EMAIL_BUTTON = "PD-106"
REMOVE_EMAIL_BUTTON = "PD-107"
RENAME_BUTTON = "PD-108"
DEACTIVATE_BUTTON = "PD-109"
ASSIGN_BUTTON = "PD-110"
NO_COMPANIES = "PD-111"
NO_CUSTOMERS = "PD-112"
CHOOSE_CUSTOMER = "PD-113"
CHOOSE_EMAIL = "PD-114"
NEW_QUOTE_BUTTON = "PD-115"
MINE_BUTTON = "PD-116"
COPY_BUTTON = "PD-117"
BLANK_BUTTON = "PD-118"
SUPPLIER_BUTTON = "PD-119"
PER_LINE_BUTTON = "PD-120"
ON_TOTAL_BUTTON = "PD-121"
CHANGE_MARKUP_BUTTON = "PD-122"
SUBMIT_BUTTON = "PD-123"
DONE_BUTTON = "PD-124"
DETAIL_BUTTON = "PD-125"
APPROVE_BUTTON = "PD-126"
RETURN_BUTTON = "PD-127"
REJECT_BUTTON = "PD-128"
RETRY_BUTTON = "PD-129"
TYPE_RATE_BUTTON = "PD-130"
NOT_THIS_THREAD = "PD-053"
PICK_THREAD = "PD-054"
NEW_MAIL = "PD-055"
PICK_OPERATION_MAIL = "PD-056"
IGNORE = "PD-057"
NOT_THIS_OPERATION = "PD-058"
MAIL_DECIDED = "PD-059"
OPEN_BUTTON = "PD-131"
STATE_DRAFT = "PD-132"
STATE_PENDING = "PD-133"
STATE_APPROVED = "PD-134"
STATE_REJECTED = "PD-135"

PARTNER = Catalog(
    "PD-",
    {
        "PD-001": "Colaborador",
        "PD-002": "Operaciones y catálogo de tu empresa",
        "PD-010": "Hola {name}. Tu escritorio de {company}:",
        "PD-011": "Operaciones de {company}:\n{lines}",
        "PD-012": "Catálogo (solo lectura):\n{lines}",
        "PD-013": "Aún no tienes operaciones asignadas.",
        "PD-014": "No hay productos.",
        "PD-020": "¿Cómo empiezas la cotización?",
        "PD-021": "Elige la cotización a copiar:\n{lines}",
        "PD-022": "Cotizaciones de proveedor recibidas para {operation}:\n{lines}",
        "PD-023": "Escribe una línea: descripción; cantidad; costo en S/. Ejemplo: Mantel ejemplo; 3; 3100",
        "PD-024": "Línea {n} guardada: {text}. Escribe otra línea o toca Listo.",
        "PD-025": (
            "No entendí esa línea. Escríbela así: descripción; cantidad; costo en S/. "
            "Ejemplo: Mantel ejemplo; 3; 3100"
        ),
        "PD-026": "Estas líneas conservan el costo anterior porque no encontré uno nuevo:\n{lines}",
        "PD-027": "No hay nada que copiar todavía.",
        "PD-028": "Aún no se puede enviar: añade al menos una línea y elige el margen.",
        "PD-029": "¿Para qué operación es la cotización?\n{lines}",
        "PD-030": "Cotización {number}. Costo del proveedor: {cost}.\n¿Cómo aplicas el margen?",
        "PD-031": "Escribe el margen sobre el total, en %. Ejemplo: 12",
        "PD-032": (
            "Línea {n} de {count}: {text}. Costo {cost}.\nEscribe el margen de esta línea en %. Ejemplo: 15"
        ),
        "PD-033": (
            "Cotización {number} (borrador)\n"
            "Costo {cost} · margen {margin}\n"
            "Tipo de cambio venta SUNAT: se fija al aprobar\n"
            "Total estimado hoy (T.C. {rate}): {total}"
        ),
        "PD-034": "El margen debe ser un número entre 0 y 99,9. Escribe otra vez.",
        "PD-035": "Escribe el T.C. de venta, un número mayor que 0 y menor que 1000. Ejemplo: 3.75",
        "PD-036": "Ese T.C. no sirve. Escribe un número mayor que 0 y menor que 1000.",
        "PD-037": "Tus cotizaciones:\n{lines}",
        "PD-038": "Aún no tienes cotizaciones.",
        "PD-039": "{number} · {customer}\nEstado: {state}{note}",
        "PD-040": "Listo. {number} espera la aprobación del dueño. No sale nada hasta entonces.",
        "PD-041": (
            "{person} ({company}) pide aprobar {number}.\n"
            "Costo {cost} · margen {margin} · total estimado {total}"
        ),
        "PD-042": "Aprobada. T.C. {source} del {date}: {rate}. Total fijo: {total}.",
        "PD-043": "{number} fue aprobada. El dueño enviará la respuesta.",
        "PD-044": "Escribe la nota para {person}.",
        "PD-045": "El dueño devolvió {number}: «{note}». Corrígela y envíala otra vez.",
        "PD-046": "No pude leer el T.C. de SUNAT. Todavía no se aprobó nada.",
        "PD-047": "El dueño rechazó {number}. No sale nada.",
        "PD-049": "Esa cotización ya fue decidida o no está esperando aprobación.",
        "PD-050": (
            "Encontré el hilo de correo de {operation}: «{subject}» ({customer}, {count} correos).\n"
            "Dejé un borrador de respuesta con {file} adjunto "
            "(si lo envías, reemplaza lo que hayas editado en Gmail).\n"
            "Borrador: {link}"
        ),
        "PD-051": "No encontré un hilo formal para {operation}. Dejé el borrador sin hilo.\nBorrador: {link}",
        "PD-053": "No es este hilo",
        "PD-054": "Elegir hilo",
        "PD-055": "Correo nuevo",
        "PD-056": "Elegir operación",
        "PD-057": "Ignorar",
        "PD-058": "No es esta operación",
        "PD-059": "Listo: guardé tu decisión.",
        "PD-060": (
            "Llegó una cotización de {company} para {operation}.\nDejé un borrador de respuesta: {link}"
        ),
        "PD-061": "Llegó una cotización de {company} que no sé a qué operación pertenece.",
        "PD-062": "Guardé en la carpeta de la operación: {files}.",
        "PD-063": "No guardé (solo PDF e imágenes de hasta {mb} MB): {files}.",
        "PD-064": "Elige el hilo de correo para {operation}:\n{threads}",
        "PD-065": "No hay hilos de este cliente para elegir. Puedes enviarlo como correo nuevo.",
        "PD-066": "{n}. {contact} · {date}",
        "PD-067": "Listo, {operation} quedó con ese hilo y el borrador está en él.",
        "PD-068": "Ese hilo no es de este cliente o ya no está.",
        "PD-069": "El correo es demasiado grande y no pude leer sus adjuntos; no guardé ninguno.",
        "PD-070": "Eso lo hace el dueño: {action}.",
        "PD-090": "Empresas colaboradoras:\n{lines}",
        "PD-091": "{name}\nCorreos: {list}",
        "PD-092": "Ese correo ya está en uso.",
        "PD-093": "Operación {number} creada para {customer}.",
        "PD-094": "Escribe el nombre de la empresa.",
        "PD-095": "Escribe el correo que quieres añadir.",
        "PD-096": "Escribe parte del nombre del cliente.",
        "PD-097": "El nombre debe tener entre 1 y 80 caracteres.",
        "PD-098": "Ese correo no es válido.",
        "PD-099": "La búsqueda debe tener entre 1 y 60 caracteres.",
        "PD-101": "Operaciones",
        "PD-102": "Catálogo",
        "PD-103": "Volver",
        "PD-104": "Más",
        "PD-105": "Nueva empresa",
        "PD-106": "Añadir correo",
        "PD-107": "Quitar correo",
        "PD-108": "Cambiar nombre",
        "PD-109": "Desactivar",
        "PD-110": "Asignar operación",
        "PD-111": "Aún no hay empresas colaboradoras.",
        "PD-112": "No se encontró ningún cliente.",
        "PD-113": "Elige un cliente:",
        "PD-114": "Elige el correo a quitar:",
        "PD-115": "Nueva cotización",
        "PD-116": "Mis cotizaciones",
        "PD-117": "Copiar una anterior",
        "PD-118": "En blanco",
        "PD-119": "Desde el proveedor",
        "PD-120": "Por producto",
        "PD-121": "Sobre el total",
        "PD-122": "Cambiar margen",
        "PD-123": "Enviar al dueño",
        "PD-124": "Listo",
        "PD-125": "Ver detalle",
        "PD-126": "Aprobar",
        "PD-127": "Devolver con nota",
        "PD-128": "Rechazar",
        "PD-129": "Reintentar",
        "PD-130": "Escribir T.C.",
        "PD-131": "Abrir {number}",
        "PD-132": "borrador",
        "PD-133": "espera la aprobación",
        "PD-134": "aprobada",
        "PD-135": "rechazada",
        "PD-136": "Colaborador",
        "PD-141": "Colaborador, armando una cotización",
        "PD-142": "Colaborador, esperando el ajuste de una línea",
        "PD-143": "Colaborador, esperando el ajuste del total",
        "PD-144": "Colaborador, esperando el nombre del socio nuevo",
        "PD-145": "Colaborador, esperando el nombre nuevo del socio",
        "PD-146": "Colaborador, esperando la nota de la cotización",
        "PD-147": "Colaborador, esperando el porcentaje",
        "PD-148": "{step}, en la cotización {number}",
    },
    title="Colaborador",
    kinds={
        "PD-001": VALUE_WORD,
        "PD-002": MENU_DESCRIPTION,
        "PD-101": LABEL,
        "PD-102": LABEL,
        "PD-103": LABEL,
        "PD-104": LABEL,
        "PD-105": LABEL,
        "PD-106": LABEL,
        "PD-107": LABEL,
        "PD-108": LABEL,
        "PD-109": LABEL,
        "PD-110": LABEL,
        **{f"PD-{n}": LABEL for n in range(115, 132)},
        **{f"PD-{n:03d}": LABEL for n in range(53, 59)},
        **{f"PD-{n}": VALUE_WORD for n in range(132, 136)},
        "PD-136": SUMMARY_LINE,
        "PD-141": SUMMARY_LINE,
        "PD-142": SUMMARY_LINE,
        "PD-143": SUMMARY_LINE,
        "PD-144": SUMMARY_LINE,
        "PD-145": SUMMARY_LINE,
        "PD-146": SUMMARY_LINE,
        "PD-147": SUMMARY_LINE,
        "PD-148": SUMMARY_LINE,
    },
    samples={
        "step": ("dónde estaba la conversación", "Colaborador, armando una cotización"),
        "name": ("el nombre de la persona", "Pablo Ejemplo"),
        "company": ("el nombre de la empresa", "Hosteleria Ejemplo SL"),
        "action": ("lo que solo hace el dueño", "aprobar"),
        "number": ("el número de la operación", "OP-2026-007"),
        "customer": ("el nombre del cliente", "Cliente Ejemplo S.A.C."),
        "operation": ("la operación", "OP-2026-007"),
        "n": ("el número de la línea", "1"),
        "count": ("cuántas líneas hay", "3"),
        "text": ("la descripción de la línea", "Mantel ejemplo"),
        "cost": ("el costo en soles", "S/ 9 400,00"),
        "margin": ("el margen aplicado", "12 % sobre el total"),
        "rate": ("el tipo de cambio", "3,75"),
        "total": ("el total en dólares", "USD 2 807,47"),
        "person": ("la persona", "Pablo Ejemplo"),
        "source": ("de dónde viene el T.C.", "venta SUNAT"),
        "date": ("la fecha del T.C.", "21/12/2026"),
        "note": ("la nota del dueño", "Falta el flete"),
        "state": ("el estado", "borrador"),
        "PD-039.note": ("la nota devuelta, si hay", "\nNota: Falta el flete"),
        "subject": ("el asunto del hilo", "Cotización OP-2026-007"),
        "link": ("el enlace al borrador", "https://mail.google.com/mail/#drafts/1"),
        "PD-050.count": ("cuántos correos hay en el hilo", "3"),
        "PD-064.threads": ("los hilos de correo del cliente", "1. pablo@ejemplo.test · 12/12/2026"),
        "PD-066.n": ("el número del hilo", "1"),
        "PD-066.date": ("la fecha del correo", "12/12/2026"),
        "contact": ("el contacto del hilo", "pablo@ejemplo.test"),
        "file": ("el nombre del PDF adjunto", "proforma.pdf"),
        "files": ("los nombres de los archivos", "cotizacion.pdf"),
        "mb": ("el tamaño máximo en MB", "20"),
        "PD-021.lines": ("las cotizaciones pasadas", "COT-2026-011 · USD 4 820,00"),
        "PD-022.lines": ("las cotizaciones del proveedor", "Proveedor Ejemplo SAC · 12/12 · S/ 9 400,00"),
        "PD-026.lines": ("las líneas con costo anterior", "Mantel ejemplo"),
        "PD-029.lines": ("las operaciones", "OP-2026-007 · Cliente Ejemplo S.A.C."),
        "PD-037.lines": ("las cotizaciones", "COT-2026-014 · borrador · USD 2 807,47"),
        "PD-011.lines": ("las operaciones de la empresa", "OP-2026-007 · Cliente 501"),
        "PD-012.lines": ("los productos con su costo", "Producto Ejemplo · S/ 10.00"),
        "PD-090.lines": (
            "las empresas con sus personas y correos",
            "Hosteleria Ejemplo SL · 2 personas · 2 correos",
        ),
        "PD-091.name": ("el nombre de la empresa", "Hosteleria Ejemplo SL"),
        "PD-091.list": (
            "los correos de la empresa",
            "pablo@ejemplo.test, marta@ejemplo.test",
        ),
    },
)
