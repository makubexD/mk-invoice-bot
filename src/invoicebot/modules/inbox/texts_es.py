"""The inbox module's Spanish texts: its ``BZ-`` catalog (specs/erp/inbox)."""

from invoicebot.kernel.text_check import LABEL, MENU_DESCRIPTION, SUMMARY_LINE, VALUE_WORD
from invoicebot.kernel.texts import Catalog

#: Each constant below holds the id of its text, read from the effective texts (R-A3).
SEE = "BZ-102"
MORE = "BZ-103"
BACK = "BZ-104"
LINK = "BZ-105"
SEEN = "BZ-106"
IGNORE = "BZ-107"
CONFIRM = "BZ-108"
CANCEL = "BZ-109"
IGNORED = "BZ-110"
IS_INVOICE = "BZ-111"
IS_OTHER = "BZ-112"
LINK_TO = "BZ-113"
TAX_MONTH = "BZ-114"
LOOK_BACK = "BZ-115"
ABROAD = "BZ-118"
MAIL_INVOICE = "BZ-050"
REGISTERED = "BZ-051"
UNCONFIRMED = "BZ-052"
SUNAT_DOWN = "BZ-053"
TAX_KIND = "BZ-047"
NO_MONTHS = "BZ-048"
UNVERIFIED = "BZ-022"
NO_SUBJECT = "BZ-501"
NO_TEXT = "BZ-502"
NO_FILES = "BZ-503"
NO_SENDER = "BZ-504"
MAIL_LINE = "BZ-505"
SENDER_LINE = "BZ-506"
EXPENSE_LINE = "BZ-507"
SKIPPED = "BZ-508"
TITLE = "BZ-509"
VOUCH_ASK = "BZ-060"
VOUCH_YES_DONE = "BZ-061"
VOUCH_NO_DONE = "BZ-062"
VOUCH_STALE = "BZ-063"
VOUCH_YES = "BZ-116"
VOUCH_NO = "BZ-117"

INBOX = Catalog(
    "BZ-",
    {
        "BZ-001": "Correo sin atender: {count}",
        "BZ-010": "Correo sin atender ({count}):\n{lines}",
        "BZ-011": "No hay correo sin atender.",
        "BZ-020": 'De: {sender}\n"{subject}" · {when}\n"{text}"\nAdjuntos: {files}{warning}',
        "BZ-021": (
            'De: {sender}\n"{subject}" · {when}\n'
            "El correo es muy grande y no lo pude leer. Ábrelo en Gmail.{warning}"
        ),
        "BZ-022": (
            "⚠ No pude verificar que venga de esa dirección. Revísalo en Gmail antes de pagar o guardar."
        ),
        "BZ-030": "¿A qué gasto lo vinculo?\n{lines}",
        "BZ-031": "No hay gastos sin factura. Regístralo en /gastos y vuelve aquí.",
        "BZ-032": "¿{file} es la factura de {number}?{warning}",
        "BZ-033": "Guardé {files} en {number} · factura archivada.{skipped}",
        "BZ-034": (
            "Guardé {files} en {number}. La factura sigue pendiente: adjúntala desde el gasto.{skipped}"
        ),
        "BZ-035": "No pude guardarlo ahora. El correo sigue en la lista: inténtalo en un rato.",
        "BZ-036": "Ese correo no tiene archivos que pueda guardar.",
        "BZ-037": "Guardé {files} en {number}.{skipped}",
        "BZ-038": "No pude guardarlo ahora. Ese remitente está ignorado: el correo ya no está en la lista.",
        "BZ-040": "¿Dejo de mostrar los correos de {sender}?",
        "BZ-041": "Remitentes ignorados:\n{lines}\nToca un número para quitarlo.",
        "BZ-042": "Ese correo ya no está en la lista.",
        "BZ-043": "No hay remitentes ignorados.",
        "BZ-044": "Volveré a mostrar los correos nuevos de {sender}.",
        "BZ-045": "Guardando los archivos…",
        "BZ-046": "Ese gasto ya no admite archivos.",
        "BZ-047": "¿Qué son estos archivos?",
        "BZ-048": "Todavía no hay ningún mes de impuestos cerrado. El correo sigue en la lista.",
        "BZ-050": '📥 Llegó una factura por correo de {sender}: "{subject}". La estoy leyendo (#{id}).',
        "BZ-051": "✅ Registrada como #{id}.",
        "BZ-052": "⚠ SUNAT no la confirma.",
        "BZ-053": "ℹ No pude consultar a SUNAT; no la registré.",
        "BZ-054": "Buscando facturas en el correo de los últimos {days} días…",
        "BZ-055": (
            "Revisé el correo de los últimos {days} días. "
            "Facturas registradas: {registered}. PDF revisados: {read}."
        ),
        "BZ-056": "La búsqueda de facturas en el correo está apagada.",
        "BZ-057": "No pude leer el correo ahora. Inténtalo en un rato.",
        "BZ-058": "Llegué al límite de hoy; sigo cuando se libere.",
        "BZ-059": (
            "No leí {count} correos con PDF porque su remitente no está anotado en ningún proveedor. "
            "Si alguno es de un proveedor de gastos, anota su correo en Catálogo → Correos de facturas."
        ),
        "BZ-060": (
            "No pude verificar de quién es un correo de {sender} del {date}: "
            '"{subject}" con {file}. '
            "Ábrelo en Gmail antes de responder. ¿Es suyo? "
            "Si dices que sí, leo ese PDF; solo vale para este correo."
        ),
        "BZ-061": "Listo, voy a leer ese PDF.",
        "BZ-062": "Listo, no lo leo.",
        "BZ-063": "Esa pregunta ya no está abierta.",
        "BZ-101": "Correo sin atender",
        "BZ-102": "Ver correo",
        "BZ-103": "Más",
        "BZ-104": "Volver",
        "BZ-105": "Vincular a un gasto",
        "BZ-106": "Ya está visto",
        "BZ-107": "Ignorar remitente",
        "BZ-108": "Confirmar",
        "BZ-109": "Cancelar",
        "BZ-110": "Ignorados",
        "BZ-111": "Es la factura",
        "BZ-112": "Es otro documento",
        "BZ-113": "A {number}",
        "BZ-114": "Un mes de impuestos",
        "BZ-115": "Buscar facturas",
        "BZ-116": "Sí, es suyo",
        "BZ-117": "No es suyo",
        "BZ-118": "Registrar como gasto",
        "BZ-501": "(sin asunto)",
        "BZ-502": "(sin texto)",
        "BZ-503": "ninguno",
        "BZ-504": "remitente desconocido",
        "BZ-505": '{n}. {sender} · "{subject}" · {when}',
        "BZ-506": "{n}. {sender}",
        "BZ-507": "{n}. {number} · {name}",
        "BZ-508": "No guardé: {files}.",
        "BZ-509": "Correo",
        "BZ-510": "Correo",
    },
    title="Correo",
    kinds={
        "BZ-001": SUMMARY_LINE,
        "BZ-022": SUMMARY_LINE,
        "BZ-054": SUMMARY_LINE,
        "BZ-055": SUMMARY_LINE,
        "BZ-056": SUMMARY_LINE,
        "BZ-057": SUMMARY_LINE,
        "BZ-058": SUMMARY_LINE,
        "BZ-059": SUMMARY_LINE,
        "BZ-061": SUMMARY_LINE,
        "BZ-062": SUMMARY_LINE,
        "BZ-063": SUMMARY_LINE,
        "BZ-051": SUMMARY_LINE,
        "BZ-052": SUMMARY_LINE,
        "BZ-053": SUMMARY_LINE,
        "BZ-101": MENU_DESCRIPTION,
        **{f"BZ-{n}": LABEL for n in range(102, 118)},
        "BZ-501": VALUE_WORD,
        "BZ-502": VALUE_WORD,
        "BZ-503": VALUE_WORD,
        "BZ-504": VALUE_WORD,
        "BZ-505": SUMMARY_LINE,
        "BZ-506": SUMMARY_LINE,
        "BZ-507": SUMMARY_LINE,
        "BZ-508": SUMMARY_LINE,
        "BZ-509": VALUE_WORD,
        "BZ-510": SUMMARY_LINE,
    },
    samples={
        "count": ("cuántos correos", "3"),
        "lines": ("la lista", '1. avisos@banco.example · "Constancia" · 08/12'),
        "sender": ("quién lo envió", "facturas@servicios-ejemplo.example"),
        "subject": ("el asunto", "Factura F002-318"),
        "when": ("cuándo llegó", "08/12 07:42"),
        "text": ("el comienzo del texto", "Estimados, adjuntamos la factura"),
        "files": ("los archivos", "F002-318.pdf, F002-318.xml"),
        "warning": ("el aviso de remitente sin verificar", "⚠ No pude verificar quién lo envió."),
        "file": ("el archivo", "F002-318.pdf"),
        "number": ("el gasto", "G-2026-12-08"),
        "skipped": ("lo que no se guardó", "No guardé: nota.docx."),
        "n": ("el número en la lista", "1"),
        "date": ("la fecha del correo", "08/12/2026"),
        "days": ("los días que se revisan", "30"),
        "registered": ("las facturas registradas", "2"),
        "read": ("los PDF revisados", "5"),
        "id": ("el número de la factura en el registro", "112"),
        "name": ("el proveedor del gasto", "Servicios Ejemplo"),
    },
)
