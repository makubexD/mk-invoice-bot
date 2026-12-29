"""The kernel's Spanish text catalog (R-K5), and the ids of its buttons, words and Menú description."""

from invoicebot.kernel.text_check import GUIDE, LABEL, MENU_DESCRIPTION, VALUE_WORD
from invoicebot.kernel.texts import Catalog

#: R-U2, R-U8: a receipt user's help, and the answer while receipts are off.
RECEIPTS_HELP = "K-018"
RECEIPTS_OFF = "K-019"
#: R-G26: what the file question calls the file, and its answer buttons.
BUTTON_ATTACH_HERE = "K-112"
BUTTON_IS_INVOICE = "K-113"
BUTTON_ATTACH = "K-114"
BUTTON_DISCARD = "K-115"
#: R-K47: the reminder of an unanswered file question and the close that follows it.
QUESTION_REMINDER = "K-034"
QUESTION_CLOSED = "K-035"
QUESTION_SENT_ON = "K-036"
QUESTION_DROPPED = "K-037"
STEP_REMINDER = "K-038"
STEP_DROPPED = "K-039"
QUESTION_LAST = "K-040"
STEP_LAST = "K-041"
CLOSE_BACK = "K-042"
IDLE_HERE_ACK = "K-043"
IDLE_MORE_ACK = "K-044"
IDLE_STALE = "K-045"
BACK_COMMAND = "K-046"
BACK_MENU = "K-047"
#: R-K47: the two buttons of every warning.
BUTTON_IDLE_HERE = "K-117"
BUTTON_IDLE_MORE = "K-118"
FILE_PHOTO = "K-513"
FILE_OTHER = "K-514"
#: The words of an area list.
NO_AREAS = "K-511"
AND = "K-512"
#: Describes ``ayuda`` in the Menú of a database person with no module commands (R-K15).
AYUDA_MENU_DESCRIPTION = "K-515"
#: R-Q6: the three route buttons and the name of the summary's hour in Ajustes.
ROUTE_NOW = "K-109"
ROUTE_SUMMARY = "K-110"
ROUTE_OFF = "K-111"
SUMMARY_AT_LABEL = "K-516"
REPLY_GAP_LABEL = "K-521"
#: R-K47: the idle numbers in Ajustes.
IDLE_MINUTES_LABEL = "K-525"
IDLE_MORE_LABEL = "K-526"
IDLE_REFUSED = "K-527"
IGV_LABEL = "K-517"
IGV_REFUSED = "K-518"
DATE_FORMAT_LABEL = "K-522"
DATE_FORMAT_REFUSED = "K-523"
#: Question 38: an ERP mail held as a Gmail draft, because sends are off or the address is not listed.
SEND_OFF = "K-519"
SEND_NOT_LISTED = "K-520"
#: R-A20: a tab the bot would overwrite holds data. Here because Datos refuses it while Gastos is off.
COPY_TAB_HELD = "K-524"
#: R-Q3: the notice types' names.
_NOTICE_LABELS = {
    "K-102": "Cotización enviada",
    "K-103": "Respuesta recibida",
    "K-104": "Pedido por pagar",
    "K-105": "Pago registrado",
    "K-106": "Merma",
    "K-107": "Venció sin respuesta",
    "K-108": "Gastos pendientes",
}
_ROUTE_WORDS = {"K-508": "al momento", "K-509": "en el resumen", "K-510": "silencio"}
#: R-Q5: the daily summary, its button and the weekdays from Monday.
SUMMARY_TEXT = "K-012"
SUMMARY_AREA_LINE = "K-013"
SUMMARY_INVOICES = "K-014"
PENDING_LIST = "K-015"
NOTHING_PENDING = "K-016"
BUTTON_PENDING = "K-101"
# Same words as rules/messages_es.BUTTON_BACK.
BUTTON_BACK = "K-116"
WEEKDAYS = {
    "K-501": "lunes",
    "K-502": "martes",
    "K-503": "miércoles",
    "K-504": "jueves",
    "K-505": "viernes",
    "K-506": "sábado",
    "K-507": "domingo",
}

KERNEL = Catalog(
    "K-",
    {
        COPY_TAB_HELD: "La pestaña «{tab}» ya tiene datos y la copia los borraría. Crea una pestaña vacía "
        "y pega el enlace otra vez.",
        "K-001": "No pude completar eso. Ya quedó registrado el error; intenta de nuevo en un momento.",
        "K-002": "No tienes acceso a {area}.",
        "K-003": "Este enlace ya no sirve. Pide uno nuevo al administrador.",
        "K-004": "Saliste de {area}.",
        "K-005": "Aquí puedes usar: {commands}.",
        "K-006": "Aún no tienes áreas. Pide acceso al administrador.",
        "K-007": "Hola, {name}. Ya puedes usar el bot: {commands}.",
        "K-008": "Hola, {name}. Ya estás en el bot, con {areas}. Aún no hay comandos para esas áreas.",
        "K-009": "Aún no hay comandos para {areas}.",
        "K-010": "Estás en {area}. ¿Qué hago con {file}?",
        "K-011": "¿Adjunto {file} a {record}?",
        QUESTION_REMINDER: "⏰ Sigo esperando tu respuesta sobre {file}. "
        "Si no me dices nada, cierro esta conversación en {wait}.",
        QUESTION_LAST: "⏰ Último aviso: sigo esperando tu respuesta sobre {file}. "
        "Si no me dices nada, cierro esta conversación en {wait}.",
        QUESTION_CLOSED: "Cerré esta conversación por inactividad. {outcome} "
        "Escribe o manda lo que necesites y empezamos de nuevo.",
        QUESTION_SENT_ON: "Mandé {file} a revisión como una factura nueva.",
        QUESTION_DROPPED: "No guardé {file}.",
        STEP_REMINDER: "⏰ ¿Sigues ahí? Sigo en {place}. "
        "Si no me dices nada, cierro esta conversación en {wait}.",
        STEP_LAST: "⏰ Último aviso: sigo en {place}. Si no me escribes, cierro esta conversación en {wait}.",
        STEP_DROPPED: "Lo que ya guardaste sigue guardado; lo que escribiste sin confirmar no se guardó.",
        CLOSE_BACK: "Estabas en {place}: para seguir, {back}.",
        IDLE_HERE_ACK: "Perfecto, sigo aquí contigo.",
        IDLE_MORE_ACK: "Listo, te espero {more} más. Si sigo sin noticias, te aviso de nuevo.",
        BACK_COMMAND: "escribe /{command}",
        BACK_MENU: "abre el Menú",
        IDLE_STALE: "Esa conversación ya terminó. Escribe o manda lo que necesites y empezamos de nuevo.",
        "K-017": "Gracias. Pedí permiso al administrador; si lo aprueba, te escribiré.",
        "K-020": "Ya no tienes acceso. Escríbeme si quieres pedirlo de nuevo.",
        "K-021": (
            "Guía del administrador\n"
            "\n"
            '1. Escribe /admin. Elige "Módulos" para ver qué está encendido y qué falta: cada módulo '
            'apagado muestra sus datos como "listo" o "falta".\n'
            '2. Solo el dueño enciende módulos: "Módulos", el módulo, "Datos" (cuenta de Google, '
            'carpeta, libro) y luego "Encender" y "Confirmar". El bot se reinicia solo y tarda un '
            "momento.\n"
            '3. Para dar acceso, elige "Permisos", la persona y el área. Por ejemplo, a Ana Pérez le '
            "das Compras y Catálogo.\n"
            '4. Para cambiar un mensaje: "Mensajes", busca el código (por ejemplo AD-001) y usa '
            '"Cambiar". "Original" lo devuelve como estaba.\n'
            "\n"
            'Si falla: si "Encender" dice que todavía no se puede, lee el motivo (falta un dato u '
            'otro módulo). Si un módulo sale "con error", su tarjeta dice qué falta.'
        ),
        "K-022": (
            "Guía de Compras y Catálogo\n"
            "\n"
            "Compras\n"
            '1. Escribe /compras. Verás tus compras ("Mis compras", o "Compras" si eres '
            'administrador), "Por pagar" y las formas de pedir: "Por producto", "Por categoría" y '
            '"Cotización anterior".\n'
            "2. Para pedir algo, escribe parte del nombre del producto (por ejemplo, palta Hass), "
            "elígelo, escribe las cantidades una por línea y elige el proveedor, el lugar de carga y "
            "la fecha de entrega (dd/mm). Revisa el borrador antes de enviarlo.\n"
            "\n"
            "Catálogo\n"
            '1. Escribe /catalogo. Verás "Proveedores", "Clientes", "Productos" y "Categorías".\n'
            '2. Para añadir uno toca "Nuevo proveedor", "Nuevo cliente" o "Nuevo producto" y responde'
            ' lo que te pregunte. Si ya hay uno parecido, puedes "Buscar parecido" antes de "Guardar '
            'igual".\n'
            '3. Para terminar, toca "Salir".\n'
            "\n"
            "Si falla: si el bot dice que no tienes acceso, pide el permiso al administrador. Si un "
            "proveedor no tiene correo de cotizaciones, el bot te lo pide: escríbelo y sigue."
        ),
        "K-023": (
            "Guía de Embarques\n"
            "\n"
            "1. Escribe /embarques. Verás los embarques abiertos; toca uno para abrirlo (por ejemplo,"
            " el de Frutas del Sur, booking ABC123).\n"
            '2. La tarjeta muestra un paso a la vez. Sigue el botón que te ofrece: "Datos de carga" '
            '(booking, fecha, hora, puerto), "Datos de unidad" (contenedor, placa, precinto; uno por '
            'línea), "Archivos" o "Subir" para adjuntar documentos. Los demás pasos están en "Más".\n'
            '3. Cuando el barco zarpa, toca "Zarpó" (aparece cuando ya llegó el peso).\n'
            "4. El administrador confirma el contenedor y anula embarques: si hace falta, pídeselo.\n"
            "\n"
            "Si falla: si el bot dice que falta un dato, envíalo de nuevo. Si tocas un botón viejo, "
            "escribe /embarques para empezar otra vez."
        ),
        "K-027": (
            "Guía de Recibos\n"
            "\n"
            "1. Envíame la foto o el PDF de tu comprobante a nombre de la empresa. Yo lo leo y te "
            "pregunto lo que falte.\n"
            '2. Responde "Sí, la pagué" o "No la pagué yo" y escribe en una línea para qué fue.\n'
            "3. Te aviso cuando lo aprueben, lo rechacen o te reembolsen.\n"
            "4. Para ver lo que sigue pendiente, escribe /reembolsos.\n"
            "\n"
            "Si falla: si lo rechazan y escribieron el motivo, el mensaje lo trae."
        ),
        "K-028": (
            "Guía de Gastos\n"
            "\n"
            '1. Escribe /gastos. Verás "Nuevo gasto", "Pendientes" y "Buscar gasto".\n'
            '2. Para registrar uno toca "Nuevo gasto" y envíame la constancia de pago (foto o PDF). '
            "Si aún no pagas, escribe el nombre del proveedor.\n"
            "3. Responde lo que te pregunte, como la cuenta de la que salió el pago y la categoría. "
            "El gasto queda guardado y su fila en el libro de bancos.\n"
            '4. Para completarlo, abre el gasto y toca "Adjuntar" (la factura, la guía) o "Registrar '
            'pago".\n'
            '5. Para terminar, toca "Salir".\n'
            "\n"
            "Si falla: si no pude leer un dato de la constancia, escríbelo. Si falta la factura, el "
            'gasto queda en "Pendientes" hasta que la adjuntes.'
        ),
        "K-029": (
            "Guía de Ventas\n"
            "\n"
            '1. Escribe /ventas. Verás "Nueva cotización", "Mis cotizaciones" (o "Cotizaciones" si eres '
            'administrador) y "Por cobrar".\n'
            '2. Para cotizar toca "Nueva cotización", escribe parte del nombre del cliente y elígelo. '
            "Luego escribe los productos y las cantidades, uno por línea (por ejemplo, 100 gaseosa "
            "500 ml).\n"
            '3. Escribe los precios cuando te los pida. Revisa el borrador y toca "Enviar": el cliente '
            "la recibe por correo.\n"
            '4. Cuando el cliente responda por correo, te llega un aviso: toca ahí "Aceptó y pagó" o '
            '"Aceptó, sin pago". Si llega un pago, abre la cotización y toca "Registrar pago".\n'
            "\n"
            "Si falla: si falta el precio de un producto, escríbelo antes de enviar. Si el cliente no "
            "tiene correo, agrégalo en Catálogo y vuelve a enviar."
        ),
        "K-024": "Guía del administrador",
        "K-025": "Guía de Compras y Catálogo",
        "K-026": "Guía de Embarques",
        "K-030": "Guía de Recibos",
        "K-031": "Guía de Gastos",
        "K-032": "Guía de Ventas",
        "K-033": "⚙️ No terminé un trabajo pendiente de {module}. Mira el registro del bot.",
        RECEIPTS_HELP: "Envíame la foto o el PDF de tu comprobante a nombre de la empresa.",
        RECEIPTS_OFF: "Los recibos todavía no están listos. Avísale a quien te invitó.",
        BUTTON_IDLE_HERE: "Sigo aquí",
        BUTTON_IDLE_MORE: "Necesito más tiempo",
        BUTTON_ATTACH_HERE: "Adjuntar aquí",
        BUTTON_IS_INVOICE: "Es una factura",
        BUTTON_ATTACH: "Adjuntar",
        BUTTON_DISCARD: "Descartar",
        NO_AREAS: "sin áreas",
        AND: "y",
        FILE_PHOTO: "la foto",
        FILE_OTHER: "el archivo",
        AYUDA_MENU_DESCRIPTION: "Ver qué puedes hacer",
        SUMMARY_TEXT: "Resumen · {weekday} {date}\n{lines}",
        SUMMARY_AREA_LINE: "{area}: {parts}",
        SUMMARY_INVOICES: "Facturas guardadas ayer: {n}.",
        PENDING_LIST: "Pendientes:",
        NOTHING_PENDING: "Ya no hay nada pendiente.",
        BUTTON_PENDING: "Ver pendientes",
        BUTTON_BACK: "Volver",
        **WEEKDAYS,
        **_NOTICE_LABELS,
        ROUTE_NOW: "Al momento",
        ROUTE_SUMMARY: "En el resumen",
        ROUTE_OFF: "Silencio",
        **_ROUTE_WORDS,
        SUMMARY_AT_LABEL: "Hora del resumen",
        REPLY_GAP_LABEL: "Minutos entre avisos",
        IDLE_MINUTES_LABEL: "Minutos de silencio antes de avisar (rige desde la próxima actividad)",
        IDLE_MORE_LABEL: "Minutos extra de «Necesito más tiempo» (rige desde la próxima actividad)",
        IDLE_REFUSED: (
            "Cada número va de 1 a 120 minutos, y tres veces el tiempo de silencio más el tiempo extra "
            "no puede pasar del tiempo en que se cierra toda conversación (en el servidor, 120 por defecto)."
        ),
        IGV_LABEL: "IGV",
        IGV_REFUSED: "El IGV va de 0 a 99 %.",
        DATE_FORMAT_LABEL: "Formato de fecha",
        DATE_FORMAT_REFUSED: "Elige uno de los formatos de la lista.",
        SEND_OFF: "Los envíos de correo están apagados: no salió nada. Quedó como borrador en Gmail.",
        SEND_NOT_LISTED: (
            "Los envíos de correo solo salen a las direcciones de la lista de prueba: no salió nada. "
            "Quedó como borrador en Gmail."
        ),
    },
    title="General",
    kinds={
        BUTTON_ATTACH_HERE: LABEL,
        BUTTON_IS_INVOICE: LABEL,
        BUTTON_ATTACH: LABEL,
        BUTTON_DISCARD: LABEL,
        BUTTON_IDLE_HERE: LABEL,
        BUTTON_IDLE_MORE: LABEL,
        NO_AREAS: VALUE_WORD,
        AND: VALUE_WORD,
        FILE_PHOTO: VALUE_WORD,
        FILE_OTHER: VALUE_WORD,
        AYUDA_MENU_DESCRIPTION: MENU_DESCRIPTION,
        **dict.fromkeys(("K-024", "K-025", "K-026", "K-030", "K-031", "K-032"), MENU_DESCRIPTION),
        **dict.fromkeys(("K-021", "K-022", "K-023", "K-027", "K-028", "K-029"), GUIDE),
        **dict.fromkeys(
            (
                *_NOTICE_LABELS,
                ROUTE_NOW,
                ROUTE_SUMMARY,
                ROUTE_OFF,
                SUMMARY_AT_LABEL,
                REPLY_GAP_LABEL,
                IDLE_MINUTES_LABEL,
                IDLE_MORE_LABEL,
                IGV_LABEL,
                DATE_FORMAT_LABEL,
            ),
            LABEL,
        ),
        BUTTON_PENDING: LABEL,
        BUTTON_BACK: LABEL,
        **dict.fromkeys((*_ROUTE_WORDS, *WEEKDAYS), VALUE_WORD),
    },
    samples={
        "tab": ("la pestaña", "2027"),
        "area": ("el área en la que estás", "Gastos"),
        "areas": ("las áreas de la persona", "Ventas y Compras"),
        "commands": ("los comandos que puede usar", "/gastos, /catalogo"),
        "file": ("el archivo recibido", "la foto"),
        "outcome": ("lo que pasó con el archivo", "Mandé la foto a revisión como una factura nueva."),
        "name": ("el nombre de la persona", "Ana"),
        "record": ("el registro abierto", "12_Taller"),
        "weekday": ("el día de la semana", "lunes"),
        "date": ("la fecha de hoy", "04/01"),
        "lines": ("las líneas del resumen", "Gastos: 2 gastos sin documento."),
        "parts": ("lo pendiente del área", "2 gastos sin documento."),
        "n": ("la cantidad", "3"),
        "module": ("el módulo del trabajo", "Gastos"),
        "wait": ("el tiempo que falta para cerrar la conversación", "4 minutos"),
        "command": ("la orden que reabre el trabajo", "compras"),
        "more": ("el tiempo extra que se espera", "2 minutos"),
        "place": ("dónde espera el bot", "la lista de compras"),
        "back": ("cómo volver a donde estaba", "escribe /compras"),
    },
)
