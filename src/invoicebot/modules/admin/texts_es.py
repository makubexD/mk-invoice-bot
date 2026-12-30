"""The admin module's Spanish texts: its ``AD-`` catalog and its button labels (R-K5, R-K18)."""

from invoicebot.kernel.invites import INVITE_USED, TELEGRAM_LINKED, WHATSAPP_LINKED
from invoicebot.kernel.registry import AREA_TITLES
from invoicebot.kernel.text_check import LABEL, MENU_DESCRIPTION, SUMMARY_LINE, VALUE_WORD
from invoicebot.kernel.texts import Catalog

#: What the Menú says beside ``/admin``.
MENU_TITLE = "AD-504"
#: The buttons, rows and lines of ``/admin``; "Más" and "Cambiar" are the ones Mensajes uses.
PEOPLE = "AD-115"
PERMISSIONS = "AD-116"
EXIT = "AD-117"
INVITE = "AD-118"
GIVE = "AD-119"
TAKE = "AD-120"
CHOSEN = "AD-121"
DONE = "AD-122"
VIEW_PERMISSIONS = "AD-123"
LEAVE_IN_CHARGE = "AD-124"
CONFIRM = "AD-125"
END_COVER = "AD-126"
COVER_LINE = "AD-505"
MORE_PEOPLE = "AD-506"
MORE = "AD-109"
#: The "Ajustes" row and its group "Archivos" (R-A19).
SETTINGS = "AD-127"
FILES_GROUP = "AD-128"
SCHEDULES_GROUP = "AD-129"
SALES_GROUP = "AD-130"
PURCHASES_GROUP = "AD-131"
EXPENSES_GROUP = "AD-132"
EXPORTS_GROUP = "AD-155"
PACKING_DESIGN_GROUP = "AD-830"
RUN = "AD-833"
ACTION = "AD-834"
MESSAGING_GROUP = "AD-150"
PAID_TEMPLATES = "AD-151"
PAID_NO = "AD-152"
PAID_YES = "AD-153"
COMPANY_GROUP = "AD-160"
ACCOUNTS_GROUP = "AD-161"
MAIL_TEXTS = "AD-162"
SHEET_TEXTS = "AD-163"
ACCOUNT_NAME = "AD-164"
ACCOUNT_CODE = "AD-165"
TURN_ON = "AD-166"
TURN_OFF = "AD-167"
BY_MAIL_YES = "AD-840"
BY_MAIL_NO = "AD-841"
BY_MAIL_ON = "AD-842"
BY_MAIL_OFF = "AD-843"
#: The "Avisos" row (R-Q6).
NOTICES = "AD-101"
ADD = "AD-133"
REMOVE = "AD-134"
YES_REMOVE = "AD-135"
#: The WhatsApp code buttons (R-K26).
NO_NUMBER = "AD-136"
LINK_WHATSAPP = "AD-137"
UNLINK_WHATSAPP = "AD-138"
#: The Telegram buttons of a person's card (R-K36, R-K37).
LINK_TELEGRAM = "AD-750"
UNLINK_TELEGRAM = "AD-751"
#: The channel names of the "Canales:" line (R-K39).
BOTH_CHANNELS = "AD-760"
ONLY_WHATSAPP = "AD-761"
ONLY_TELEGRAM = "AD-762"
#: The buttons that confirm a number whose country code was assumed (E-D700).
NUMBER_YES = "AD-765"
NUMBER_OTHER = "AD-766"
#: The answers of a request to join (R-K30).
APPROVE = "AD-143"
REJECT = "AD-144"
NO_CONTACT = "AD-145"
#: Removing a person (R-K34).
REMOVE_PERSON = "AD-170"
YES_REMOVE_PERSON = "AD-172"
EMAIL = "AD-103"
CHANGE = "AD-110"
#: Admin → Módulos (R-A30): the row, each state and each module's name.
MODULES = "AD-174"
MODULE_ON = "AD-175"
MODULE_OFF = "AD-176"
MODULE_ERROR = "AD-177"
#: The switch on a module's card (R-A32).
SWITCH_ON = "AD-182"
SWITCH_OFF = "AD-183"
#: "Datos" on a card: what a module needs, by name (R-A33).
MODULE_DATA = "AD-184"
GOOGLE_ACCOUNT = "AD-185"
MAILBOX_ACCOUNT = "AD-186"
INVOICES_FOLDER = "AD-189"
EXPENSE_BOOK = "AD-190"
ACCOUNTANTS_COPY = "AD-191"
STATEMENTS_FOLDER = "AD-192"
OPERATIONS_FOLDER = "AD-193"
COMPANY_MAIL = "AD-194"
PROFORMA_TEMPLATE = "AD-195"
VALUE_MISSING = "AD-196"
VALUE_SET = "AD-197"
#: What "Datos" adds to a Google account's row from the daily token check (R-A38).
GRANT_OK = "AD-680"
GRANT_REFUSED = "AD-681"
#: The word for a "Datos" setting that is in, next to "falta" (R-A39, on AD-682's card list).
READY = "AD-683"
NEW_ACCOUNT = "AD-198"
CURRENCY_PEN = "AD-516"
CURRENCY_USD = "AD-517"
_DATA_LABELS = tuple(f"AD-{number}" for number in (184, 185, 186, *range(189, 196)))
CREDITS_LEFT = "AD-671"
CREDITS_NONE = "AD-672"
CREDITS_LOW = "AD-673"
CREDITS_UNCONFIRMED = "AD-674"
DOWNLOADS_ON = "AD-661"
DOWNLOADS_OFF = "AD-662"
LOOKUPS_ON = "AD-663"
LOOKUPS_OFF = "AD-664"
LOOKUPS_TEST = "AD-665"
CAPTURE = "AD-870"
DOCS_PDF = "AD-875"
DOCS_XML = "AD-876"
DOCS_BOTH = "AD-877"
DOCS_UNSET = "AD-874"
DOCS_SINK_WARNING = "AD-873"
DOCS_SERVER_ASKS = "AD-881"
#: The tax module's name and "Datos" folder label (R-A30, R-A33).
TAX_TITLE = "AD-200"
TAX_FOLDER = "AD-201"
MODULE_TITLES = {
    "receipts": "AD-178",
    "catalog": "AD-179",
    "bank": "AD-180",
    "expenses": EXPENSES_GROUP,
    "sales": SALES_GROUP,
    "results": "AD-181",
    "inbox": "AD-199",
    "exports": EXPORTS_GROUP,
    "purchases": PURCHASES_GROUP,
    "partner": "AD-889",
    "tax": TAX_TITLE,
}
#: Giving and taking ``colaborador`` from Permisos (R-PD1).
PARTNER_OWNER_REFUSED = "AD-884"
PARTNER_HAS_AREAS = "AD-885"
PARTNER_ONLY_AREA = "AD-886"
PARTNER_COMPANY = "AD-887"
PARTNER_NO_COMPANIES = "AD-888"
PARTNER_ADMIN_ONLY = "AD-890"
#: The "Empresas colaboradoras" row of Permisos opens the owner's partner screens (R-PD14).
PARTNER_COMPANIES = "AD-891"
TAP_CHANGE_FIRST = "AD-892"
#: Channel names and SUNAT's, which are not texts (E-D201).
SUNAT = "SUNAT"
TELEGRAM = "Telegram"
WHATSAPP = "WhatsApp"

#: Ajustes → Historial: its button, and the label of each kind of change (R-A40).
HISTORY = "AD-690"
HISTORY_ACTIONS = {
    "link_code_created": "AD-700",
    "whatsapp_unlinked": "AD-701",
    "telegram_link_created": "AD-768",
    "telegram_unlinked": "AD-769",
    "grant": "AD-702",
    "revoke": "AD-703",
    "cover_started": "AD-704",
    "cover_ended": "AD-705",
    "invite_created": "AD-706",
    "person_added": "AD-707",
    "person_email_saved": "AD-708",
    "person_email_removed": "AD-709",
    "module_setting_changed": "AD-710",
    "module_choice_removed": "AD-711",
    "sunat_switched": "AD-712",
    "sunat_choice_removed": "AD-713",
    "capture_docs_changed": "AD-879",
    "capture_docs_removed": "AD-880",
    "module_switched": "AD-714",
    "person_removed": "AD-715",
    "text_changed": "AD-716",
    "text_restored": "AD-717",
    "setting_changed": "AD-718",
    "setting_restored": "AD-719",
    "join_approved": "AD-720",
    "join_rejected": "AD-721",
    # Written by the kernel when a person uses an invite or a WhatsApp code (kernel.invites).
    INVITE_USED: "AD-722",
    WHATSAPP_LINKED: "AD-723",
    TELEGRAM_LINKED: "AD-770",
}

ADMIN_CATALOG = Catalog(
    "AD-",
    {
        "AD-001": "¿Qué quieres ver?",
        "AD-002": "Personas: {lines}",
        "AD-003": "¿De quién son los permisos?",
        "AD-004": "{name} tiene: {areas}.{covers}",
        "AD-005": "Listo: {name} ahora tiene {area}.",
        "AD-006": "Listo: {name} ya no tiene {area}.",
        "AD-007": "El administrador siempre tiene todas las áreas.",
        "AD-008": "¿Cómo se llama la persona?",
        "AD-009": '¿Qué áreas tendrá {name}? Toca cada una y luego "Listo".',
        "AD-010": "Elige al menos un área.",
        "AD-011": "¿Por dónde usará el bot {name}?",
        "AD-012": "Envía este enlace a {name}. Sirve una vez y vence en 24 h:\n{link}",
        "AD-013": (
            "¿Cuál es el WhatsApp de {name}? Comparte su contacto o escribe el número con código de país, "
            "por ejemplo 51987654321."
        ),
        "AD-014": "Ese número no sirve. Escribe solo dígitos, con código de país.",
        "AD-015": "Ese número ya está en el bot.",
        "AD-016": "Listo: {name} ya puede escribir al bot desde {number}.",
        "AD-017": "{name} ya está en el bot.",
        "AD-018": "¿Qué quieres hacer con los permisos?",
        "AD-019": "¿El trabajo de quién?",
        "AD-020": "¿Quién queda a cargo del trabajo de {name}?",
        "AD-021": "¿Hasta qué fecha? Escríbela así: 15/12.",
        "AD-022": "Esa fecha no sirve. Escribe una entre hoy y dentro de 6 meses, así: 15/12.",
        "AD-023": (
            "{holder} verá y llevará {areas} de {name} hasta el {date}. "
            "No podrá cambiar permisos ni verá Facturas."
        ),
        "AD-024": "{name} no tiene áreas que dejar a cargo.",
        "AD-025": "Listo: {holder} queda a cargo hasta el {date}.",
        "AD-026": "El administrador te dejó a cargo de {areas} de {name} hasta el {date}.",
        "AD-027": "{holder} queda a cargo de tu trabajo hasta el {date}.",
        "AD-028": "Listo: terminó el encargo de {holder}.",
        "AD-029": "Terminó tu encargo del trabajo de {name}.",
        "AD-039": "Escribe una palabra del mensaje o su código. Ejemplo: enlace, o AD-012.",
        "AD-040": "Encontré {count} con «{query}».",
        "AD-041": "Así se ve:\n{preview}",
        "AD-042": "No encontré nada con «{query}». Prueba otra palabra.",
        "AD-043": "No hay mensajes cambiados.",
        "AD-044": "Mensajes cambiados: {count}.",
        "AD-045": "¿De qué área?",
        "AD-046": "Mensajes de {area}: {count}.",
        "AD-047": "{code} · {area}\nTexto ({state}):\n{text}\n{notes}",
        "AD-048": "Escribe el texto nuevo. Deja {placeholders} tal cual.",
        "AD-049": "Escribe el texto nuevo.",
        "AD-050": "Así quedará:\n{preview}",
        "AD-051": "Listo: {code} cambiado. Se usa desde ahora.",
        "AD-052": "¿Vuelvo al texto original?\n{text}",
        "AD-053": "Listo: {code} vuelve al original.",
        "AD-054": "No conozco {unknown}. En este mensaje puedes usar {placeholders}. Escríbelo otra vez.",
        "AD-055": "No conozco {unknown}. Este mensaje no lleva partes entre llaves. Escríbelo otra vez.",
        "AD-056": "Falta {missing}. Escríbelo otra vez con {placeholders}.",
        "AD-057": "Revisa las llaves: cada parte va escrita como en el original. Escríbelo otra vez.",
        "AD-058": "Máximo {max} caracteres y el tuyo tiene {length}. Escríbelo otra vez.",
        "AD-059": "Este texto va en un botón: una sola línea. Escríbelo otra vez.",
        "AD-061": "No repitas {repeated}: va como en el original. Escríbelo otra vez.",
        "AD-062": "Ya hay otro botón que dice «{text}». Cambia ese primero o usa otras palabras.",
        "AD-063": "Este texto va en una sola línea. Escríbelo otra vez.",
        "AD-064": "¿Qué ajustes quieres ver?",
        "AD-065": "{group}. Toca uno para verlo o cambiarlo.",
        "AD-066": "{setting} ({state}):\n{value}",
        "AD-067": "Pega el enlace de la carpeta de Drive.",
        "AD-068": "Pega el enlace de la hoja de cálculo, o escribe - para seguir con la misma.",
        "AD-069": "Escribe el número.",
        "AD-070": "Eso no es un enlace de carpeta de Drive. Cópialo desde Drive y pégalo aquí.",
        "AD-071": "Eso no es un enlace de hoja de cálculo. Cópialo desde Drive y pégalo aquí.",
        "AD-072": "No puedo abrirlo. Revisa que la cuenta del bot tenga acceso y pega el enlace otra vez.",
        "AD-073": "Ahora no pude revisarlo. Intenta otra vez en un momento.",
        "AD-074": "¿Qué pestaña? Tócala o escribe su nombre.",
        "AD-075": "Esa hoja no tiene la pestaña «{tab}». Escribe otra.",
        "AD-076": "{setting} quedará así:\n{value}",
        "AD-077": "Listo: cambié {setting}. Se usa desde ahora.",
        "AD-078": "¿Vuelvo al original de {setting}?",
        "AD-079": "Listo: {setting} vuelve al original. Se usa desde ahora.",
        "AD-606": "Envía la imagen en PNG o JPG, de hasta 3 MB y 4000 píxeles por lado. "
        "Si tiene fondo transparente, envíala como archivo.",
        "AD-607": "Esa no sirve. Envía una imagen PNG o JPG de hasta 3 MB y 4000 píxeles por lado.",
        "AD-608": "sin imagen",
        "AD-609": "imagen guardada",
        "AD-892": "Para cambiar «{setting}», usa los botones de la ficha.",
        "AD-033": "{who} guardó tu correo para las copias: {email}.",
        "AD-034": "{who} quitó tu correo para las copias ({email}).",
        "AD-036": '¿Correo de {name}? Lo uso solo para ponerle en copia. Escribe "-" para quitarlo.',
        "AD-037": '"{text}" no parece un correo. Escríbelo de nuevo.',
        "AD-038": "Listo: guardé el correo de {name}.",
        "AD-030": "¿Qué aviso cambio?",
        "AD-031": "{type}: {route}. ¿Cómo lo quieres?",
        "AD-032": "Listo: {type}, {route}.",
        "AD-060": "Listo: quité el correo de {name}.",
        "AD-080": "Escribe el porcentaje. Ejemplo: 10 o 12.5.",
        "AD-081": "Escribe el texto en una sola línea, de hasta {max} caracteres.",
        "AD-082": "Escribe la hora, de 00:00 a 23:50. Ejemplo: 08:00.",
        "AD-083": "Toca una opción o escribe su nombre.",
        "AD-084": "Listo: cambié {setting}. Si hoy ya se cumplió, vale desde mañana.",
        "AD-085": "Listo: {setting} vuelve al original. Si hoy ya se cumplió, vale desde mañana.",
        "AD-086": "Busca {side}: escribe parte de su nombre o código.",
        "AD-087": "Toca {side}, o escribe otra palabra.",
        "AD-088": "No puedo agregarlo: ya está en la lista o no es válido.",
        "AD-089": "¿Cuál quito?",
        "AD-090": "¿Quito este?\n{row}",
        "AD-091": "Listo: agregué {row}. Se usa desde ahora.",
        "AD-092": "Listo: quité {row}. Se usa desde ahora.",
        "AD-093": "«{name}» no es de la cuenta Google del dueño. Usa una carpeta u hoja creada con esa "
        "cuenta y pega su enlace.",
        "AD-094": "No puedo escribir en «{name}». Quita su bloqueo en Drive y pega el enlace otra vez.",
        "AD-097": "Escribe el día del mes, del 1 al 28.",
        "AD-095": "Pide a {name} que envíe este texto al bot desde su WhatsApp. Sirve una vez y vence "
        "en 24 h:\n{invite}",
        "AD-096": "{name} ya puede escribir al bot desde su WhatsApp.",
        "AD-139": "Listo: {name} ya no puede escribir desde ese WhatsApp.",
        "AD-140": "{name} quiere usar el bot por {channel} ({contact}). Aprueba solo si sabes quién es.",
        "AD-141": "Listo: no se te preguntará de nuevo por esa persona.",
        "AD-142": "Esa solicitud ya fue respondida o venció.",
        "AD-168": "Solicitudes ({n})",
        "AD-169": "Solicitudes para entrar. Toca una para decidir:{more}",
        "AD-882": "Después",
        "AD-883": "Queda esperando en Solicitudes.",
        PARTNER_OWNER_REFUSED: "El dueño y los administradores no son colaboradores.",
        PARTNER_HAS_AREAS: "{name} ya tiene otras áreas: un colaborador no puede tener otra.",
        PARTNER_ONLY_AREA: "{name} es colaborador: no puede tener otra área.",
        PARTNER_COMPANY: "¿De qué empresa es colaborador {name}?",
        PARTNER_NO_COMPANIES: "Aún no hay empresas colaboradoras.",
        "AD-889": "Colaboradores",
        PARTNER_ADMIN_ONLY: "Solo el dueño y los administradores pueden dar o quitar colaborador.",
        PARTNER_COMPANIES: "Empresas colaboradoras",
        "AD-171": "¿Dar de baja a {name}? Pierde sus permisos y ya no podrá usar el bot. Lo que "
        "registró se conserva.",
        "AD-173": "Listo: {name} ya no tiene acceso.",
        "AD-104": "Volver",
        "AD-105": "Mensajes",
        "AD-106": "Cambiados",
        "AD-107": "Por área",
        "AD-109": "Más",
        "AD-110": "Cambiar",
        "AD-111": "Original",
        "AD-112": "Guardar",
        "AD-113": "Cancelar",
        "AD-114": "Sí, volver",
        "AD-501": "original",
        "AD-502": "cambiado el {date} por {name}",
        "AD-503": "El bot llena: {list}.",
        PEOPLE: "Personas",
        PERMISSIONS: "Permisos",
        EXIT: "Salir",
        INVITE: "Invitar",
        GIVE: "Dar {area}",
        TAKE: "Quitar {area}",
        CHOSEN: "✓ {area}",
        DONE: "Listo",
        VIEW_PERMISSIONS: "Ver permisos",
        LEAVE_IN_CHARGE: "Dejar a cargo",
        CONFIRM: "Confirmar",
        END_COVER: "Terminar encargo",
        COVER_LINE: "A cargo de {name} hasta el {date}.",
        MORE_PEOPLE: "…y {count} más.",
        MENU_TITLE: "Personas y permisos",
        SETTINGS: "Ajustes",
        FILES_GROUP: "Archivos",
        "AD-507": "Pestaña «{tab}»",
        "AD-508": "Carpeta …{end}",
        "AD-509": "ninguno",
        EMAIL: "Correo",
        SCHEDULES_GROUP: "Horarios",
        SALES_GROUP: "Ventas",
        PURCHASES_GROUP: "Compras",
        EXPENSES_GROUP: "Gastos",
        EXPORTS_GROUP: "Embarques",
        PACKING_DESIGN_GROUP: "Diseño del packing",
        MESSAGING_GROUP: "WhatsApp",
        PAID_TEMPLATES: "Pago de WhatsApp",
        PAID_NO: "No pagar",
        PAID_YES: "Pagar plantillas",
        "AD-154": "Solo el dueño puede activar «{setting}».",
        "AD-156": "Solo el dueño puede cambiar «{setting}».",
        NOTICES: "Avisos",
        ADD: "Agregar",
        REMOVE: "Quitar",
        YES_REMOVE: "Sí, quitar",
        NO_NUMBER: "No tengo el número",
        LINK_WHATSAPP: "Vincular WhatsApp",
        UNLINK_WHATSAPP: "Desvincular WhatsApp",
        LINK_TELEGRAM: "Vincular Telegram",
        UNLINK_TELEGRAM: "Desvincular Telegram",
        "AD-752": (
            "Pide a {name} que abra este enlace en su Telegram y toque Iniciar. Sirve una vez y vence "
            "en 24 h:\n{link}"
        ),
        "AD-753": "{name} ya puede escribir al bot desde su Telegram.",
        "AD-754": "Listo: {name} ya no puede escribir desde ese Telegram.",
        "AD-756": (
            "Vincularon un Telegram a tu usuario: desde ahora el bot te escribe ahí. "
            "Si no fuiste tú, avisa al dueño."
        ),
        "AD-755": "Ese Telegram ya está en el bot.",
        "AD-757": (
            "Esa tarjeta no trae un número con código de país. Escribe el número, por ejemplo 51987654321."
        ),
        "AD-758": "Esa tarjeta tiene varios números. ¿Cuál es el WhatsApp de {name}?",
        "AD-759": "Canales: {channels}.",
        BOTH_CHANNELS: "Telegram y WhatsApp",
        ONLY_WHATSAPP: "solo WhatsApp",
        ONLY_TELEGRAM: "solo Telegram",
        "AD-763": "Esa tarjeta no sirve. Comparte un solo contacto o escribe el número.",
        "AD-764": "¿El WhatsApp de {name} es {number}? Confírmalo antes de darle acceso.",
        NUMBER_YES: "Sí, es ese",
        NUMBER_OTHER: "Otro país",
        "AD-767": "Escribe el número de {name} con su código de país, por ejemplo +34612345678.",
        APPROVE: "Aprobar",
        REJECT: "Rechazar",
        NO_CONTACT: "sin número ni usuario",
        REMOVE_PERSON: "Dar de baja",
        YES_REMOVE_PERSON: "Sí, dar de baja",
        COMPANY_GROUP: "Empresa",
        ACCOUNTS_GROUP: "Cuentas",
        MAIL_TEXTS: "Correos",
        SHEET_TEXTS: "Hojas",
        ACCOUNT_NAME: "Nombre",
        ACCOUNT_CODE: "Código del libro",
        TURN_ON: "Activar",
        TURN_OFF: "Desactivar",
        BY_MAIL_YES: "¿Llega por correo? Sí",
        BY_MAIL_NO: "¿Llega por correo? No",
        BY_MAIL_ON: "Llega por correo",
        BY_MAIL_OFF: "No llega por correo",
        "AD-510": "activa",
        "AD-511": "inactiva",
        "AD-512": "las de inicio",
        "AD-601": (
            "Listo: cambié {setting}. Si la revisión de este mes ya se hizo, vale desde el mes que viene."
        ),
        "AD-602": (
            "Listo: {setting} vuelve al original. Si la revisión de este mes ya se hizo, "
            "vale desde el mes que viene."
        ),
        "AD-603": "Escribe el código del anexo: 4 números, como en la Ficha RUC.",
        "AD-604": "Escribe la dirección del anexo, en una sola línea de hasta {max} caracteres.",
        "AD-605": "Nombre: {name}\nCódigo del libro: {sheet_code}\nCuenta {state}",
        "AD-174": "Módulos",
        "AD-175": "encendido",
        "AD-176": "apagado",
        "AD-177": "con error",
        "AD-178": "Recibos",
        "AD-179": "Catálogo",
        "AD-180": "Estados de cuenta",
        "AD-181": "Resultados",
        "AD-199": "Correo sin atender",
        TAX_TITLE: "Impuestos",
        TAX_FOLDER: "Carpeta de impuestos",
        SWITCH_ON: "Encender",
        SWITCH_OFF: "Apagar",
        NEW_ACCOUNT: "Nueva cuenta",
        CURRENCY_PEN: "Soles",
        CURRENCY_USD: "Dólares",
        MODULE_DATA: "Datos",
        GOOGLE_ACCOUNT: "Cuenta Google",
        MAILBOX_ACCOUNT: "Correo de facturas",
        INVOICES_FOLDER: "Carpeta de facturas",
        EXPENSE_BOOK: "Libro de gastos",
        ACCOUNTANTS_COPY: "Copia contable",
        STATEMENTS_FOLDER: "Carpeta de estados",
        OPERATIONS_FOLDER: "Carpeta operaciones",
        COMPANY_MAIL: "Correo de la empresa",
        PROFORMA_TEMPLATE: "Plantilla proforma",
        VALUE_MISSING: "falta",
        VALUE_SET: "puesto",
        GRANT_OK: "Google bien el {date}",
        GRANT_REFUSED: "Google: reautorizar",
        "AD-690": "Historial",
        "AD-691": "Historial de cambios, del más nuevo al más viejo ({n}):\n{lines}",
        "AD-692": "Todavía no hay cambios guardados.",
        "AD-693": "Solo el dueño puede ver el historial.",
        "AD-700": "creó un código de WhatsApp",
        "AD-701": "desvinculó un WhatsApp",
        "AD-702": "dio un permiso",
        "AD-703": "quitó un permiso",
        "AD-704": "inició un encargo",
        "AD-705": "terminó un encargo",
        "AD-706": "creó una invitación",
        "AD-707": "agregó a una persona",
        "AD-708": "guardó un correo",
        "AD-709": "quitó un correo",
        "AD-710": "cambió un dato del módulo",
        "AD-711": "volvió un módulo al original",
        "AD-712": "cambió las búsquedas SUNAT",
        "AD-713": "volvió SUNAT al original",
        "AD-714": "encendió o apagó un módulo",
        "AD-715": "quitó a una persona",
        "AD-716": "cambió un mensaje",
        "AD-717": "restauró un mensaje",
        "AD-718": "cambió un ajuste",
        "AD-719": "restauró un ajuste",
        "AD-720": "aprobó una solicitud",
        "AD-721": "rechazó una solicitud",
        "AD-722": "usó una invitación",
        "AD-723": "vinculó su WhatsApp",
        "AD-768": "creó un enlace de Telegram",
        "AD-769": "desvinculó un Telegram",
        "AD-770": "vinculó su Telegram",
        "AD-682": "{module}: apagado. Antes de encenderlo:\n{lines}",
        READY: "listo",
        "AD-610": "¿Qué módulo quieres ver?",
        "AD-611": "{module}: encendido.",
        "AD-612": "{module}: apagado.",
        "AD-613": "{module}: con error. Faltan datos en la configuración del servidor: {keys}",
        "AD-614": "{module}: con error. La configuración tiene datos que el bot no conoce: {keys}",
        "AD-615": "{module}: con error. La configuración tiene un valor que no sirve en: {keys}",
        "AD-616": "{module}: con error. Antes tiene que funcionar: {needed}.",
        "AD-617": "{module}: con error. Falta algo en el servidor, como una clave o el permiso de "
        "Google. El detalle está en el registro del bot.",
        "AD-618": "Todavía no se puede encender {module}.",
        "AD-619": "No se puede apagar {module}: lo necesita {needed}. Apaga eso primero.",
        "AD-620": "¿Encender {module}? El bot se reinicia y no contesta por un momento.",
        "AD-621": "¿Apagar {module}? El bot se reinicia y no contesta por un momento.",
        "AD-622": "{module}: guardado. El bot se está reiniciando.",
        "AD-623": "{module}: ¿qué dato quieres poner?",
        "AD-624": "Pega el enlace de la carpeta de Drive para «{setting}».",
        "AD-625": "Pega el enlace de la hoja de cálculo para «{setting}».",
        "AD-626": "¿Qué cuenta Google para «{setting}»?",
        "AD-627": "Primero elige la cuenta Google de este módulo.",
        "AD-628": "Falta iniciar la sesión de esa cuenta en el servidor. Cuando esté, pega el enlace "
        "otra vez.",
        "AD-629": "Listo: guardé {setting}.",
        "AD-630": "Listo: guardé {setting}. El bot se está reiniciando.",
        "AD-646": "Listo: {setting} vuelve al original.",
        "AD-647": "Listo: {setting} vuelve al original. El bot se está reiniciando.",
        "AD-648": "No puedo volver al original de {setting}. Lo usan: {needed}.",
        "AD-649": "¿De qué cuenta quito lo que se guardó aquí?",
        "AD-650": "¿Quito la cuenta {account} que se agregó aquí? Los estados de cuenta ya "
        "guardados se quedan.",
        "AD-651": "{module}: así están sus datos. Solo el dueño los cambia.",
        "AD-652": "¿Quito lo elegido aquí para encender o apagar {module}? Queda igual que ahora.",
        "AD-653": "Listo: {module} queda como diga el servidor.",
        "AD-654": "Listo: {module} queda como diga el servidor. El bot se está reiniciando.",
        "AD-660": "Búsquedas en SUNAT: {lookups}.\nBuscar un RUC es gratis. Bajar una factura se paga "
        "y necesita una clave de Perunio puesta en el servidor. Encender y apagar nunca activan nada "
        "de pago.\nDescargas ahora: {downloads}.{perunio}",
        CREDITS_LEFT: "Créditos de Perunio: {credits}.",
        CREDITS_NONE: "Créditos de Perunio: aún no se leyó ninguno; se leen con cada descarga.",
        CREDITS_LOW: "⚠️ Quedan pocos créditos (el aviso salta con {threshold} o menos).",
        CREDITS_UNCONFIRMED: "Créditos de Perunio: {credits} (último intento sin confirmar, quizá cobrado).",
        DOWNLOADS_ON: "activas y se pagan",
        DOWNLOADS_OFF: "apagadas",
        LOOKUPS_ON: "encendidas",
        LOOKUPS_OFF: "apagadas",
        LOOKUPS_TEST: "de prueba, sin consultar a SUNAT",
        "AD-666": "¿Encender las búsquedas en SUNAT? Solo busca RUC, que es gratis, y no baja "
        "facturas. El bot se reinicia y no contesta por un momento.",
        "AD-667": "¿Apagar las búsquedas en SUNAT? El bot se reinicia y no contesta por un momento.",
        "AD-668": "¿Dejo SUNAT como diga el servidor? El bot se reinicia y no contesta por un momento.",
        "AD-669": "¿Dejo SUNAT como diga el servidor? Ahí bajar facturas se paga. El bot se reinicia "
        "y no contesta por un momento.",
        CAPTURE: "Captura",
        "AD-871": "Qué baja el bot de cada factura. Elige un flujo.",
        "AD-872": "{flow}\nQué bajo de cada factura: {docs} ({state}).{flow_notes}",
        DOCS_SINK_WARNING: "⚠️ Una entrega de este flujo espera {kinds} y con esta opción no se baja.",
        DOCS_UNSET: "sin elegir",
        DOCS_PDF: "Solo el PDF",
        DOCS_XML: "Solo el XML",
        DOCS_BOTH: "El PDF y el XML",
        "AD-878": "Listo: de {flow} el bot baja {docs}.",
        "AD-879": "cambió lo que se baja de las facturas",
        "AD-880": "volvió lo que se baja de las facturas al original",
        DOCS_SERVER_ASKS: "El servidor pide {kinds}; vale hasta que elijas una opción.",
        "AD-670": "No puedo volver a lo del servidor: ahí un flujo usa Perunio y falta su clave. "
        "SUNAT sigue como está.",
        "AD-518": "Cuenta nueva. ¿De qué banco es? Escribe su nombre, como BCP.",
        "AD-633": "¿En qué moneda es la cuenta?",
        "AD-634": "Escribe los 4 últimos dígitos de la cuenta.",
        "AD-638": "Escribe el primer mes que se archiva, como 2026-01.",
        "AD-641": "No lo puedo usar así. Escríbelo de otra forma o elige una opción.",
        "AD-643": "Cuenta {name}\nCarpeta: {folders}\nArchivo: {file}",
        "AD-644": "No guardé la cuenta: choca con otra. Dos cuentas activas de la misma moneda no "
        "comparten los 4 dígitos ni el código del libro, y el del efectivo tampoco se repite.",
        "AD-800": "Cuentas de Google\n{accounts}",
        "AD-801": "Abre este enlace con la cuenta {mailbox} y acepta los permisos. Vale 10 minutos y "
        "sirve una sola vez.",
        "AD-802": "Listo: {google} ({mailbox}) quedó conectada. Facturas que retomo: {count}.",
        "AD-803": "El enlace de {google} venció.",
        "AD-804": "No diste el permiso a {google}.",
        "AD-805": "Entraste con otra cuenta; {google} es {mailbox}.",
        "AD-806": "Google no entregó el permiso a {google}.",
        "AD-807": "No pude terminar la conexión de {google}. Intenta otra vez.",
        "AD-808": "Conectar {google}",
        "AD-809": "Abrir Google",
        "AD-810": "{google} ({mailbox}): conectada, permisos al día",
        "AD-811": "{google} ({mailbox}): falta permiso para {missing}",
        "AD-817": "Drive",
        "AD-818": "hojas de cálculo",
        "AD-819": "leer el correo",
        "AD-820": "redactar correos",
        "AD-812": "{google} ({mailbox}): sin conectar o vencida",
        "AD-813": "Google",
        "AD-814": "El ingreso a Google desde el chat no está configurado en el servidor.",
        "AD-815": "{google} ({mailbox}): no pude comprobarlo ahora",
        "AD-816": (
            "En tu configuración hay opciones que todavía no hacen nada: {options}. "
            "El bot las ignora y sigue funcionando."
        ),
        "AD-831": "Listo: {setting} queda en {value}. Vale para los PDF nuevos.",
        "AD-832": "Ver PDF",
        "AD-833": "Cargar ahora",
        "AD-834": "se hace al tocar",
        "AD-893": "Administración",
        "AD-894": "Administración, en los módulos",
        "AD-895": "Administración, en los ajustes",
        "AD-896": "Administración, en los textos de los mensajes",
        "AD-897": "Administración, en el ajuste de SUNAT",
        "AD-898": "Administración, esperando tu confirmación para quitar a una persona",
        "AD-899": "Administración, esperando el correo",
        "AD-900": "Administración, esperando tu confirmación para quitar a {name}",
        "AD-901": "Administración, esperando el correo de {name}",
        "AD-902": "Seguir con {name}",
        "AD-903": "{step}, en la cotización {number}",
        "AD-904": "Abrir {number}",
        "AD-905": "{step}, en {company}",
        "AD-906": "Abrir {company}",
    },
    title=AREA_TITLES["admin"],
    kinds={
        **dict.fromkeys(
            (
                "AD-104",
                HISTORY,
                "AD-105",
                "AD-106",
                "AD-107",
                "AD-109",
                "AD-110",
                "AD-111",
                "AD-112",
                "AD-113",
                "AD-114",
                "AD-832",
                "AD-833",
                "AD-882",
            ),
            LABEL,
        ),
        **dict.fromkeys(
            (
                PEOPLE,
                PERMISSIONS,
                EXIT,
                INVITE,
                GIVE,
                TAKE,
                CHOSEN,
                DONE,
                VIEW_PERMISSIONS,
                LEAVE_IN_CHARGE,
                CONFIRM,
                END_COVER,
                SETTINGS,
                FILES_GROUP,
                EMAIL,
                SCHEDULES_GROUP,
                SALES_GROUP,
                PURCHASES_GROUP,
                EXPENSES_GROUP,
                EXPORTS_GROUP,
                PACKING_DESIGN_GROUP,
                MESSAGING_GROUP,
                PAID_TEMPLATES,
                PAID_NO,
                PAID_YES,
                NOTICES,
                ADD,
                REMOVE,
                YES_REMOVE,
                NO_NUMBER,
                LINK_WHATSAPP,
                UNLINK_WHATSAPP,
                LINK_TELEGRAM,
                UNLINK_TELEGRAM,
                NUMBER_YES,
                NUMBER_OTHER,
                APPROVE,
                REJECT,
                COMPANY_GROUP,
                ACCOUNTS_GROUP,
                MAIL_TEXTS,
                SHEET_TEXTS,
                ACCOUNT_NAME,
                ACCOUNT_CODE,
                TURN_ON,
                TURN_OFF,
                BY_MAIL_ON,
                BY_MAIL_OFF,
                "AD-168",
                REMOVE_PERSON,
                YES_REMOVE_PERSON,
            ),
            LABEL,
        ),
        **dict.fromkeys(
            (
                MODULES,
                SWITCH_ON,
                SWITCH_OFF,
                "AD-178",
                "AD-179",
                "AD-180",
                "AD-181",
                "AD-199",
                "AD-889",
                TAX_TITLE,
                TAX_FOLDER,
                NEW_ACCOUNT,
                *_DATA_LABELS,
            ),
            LABEL,
        ),
        **dict.fromkeys(
            (MODULE_ON, MODULE_OFF, MODULE_ERROR, VALUE_MISSING, VALUE_SET, GRANT_OK, GRANT_REFUSED, READY),
            VALUE_WORD,
        ),
        **dict.fromkeys((CURRENCY_PEN, CURRENCY_USD), LABEL),
        PARTNER_COMPANIES: VALUE_WORD,
        ACTION: VALUE_WORD,
        NO_CONTACT: VALUE_WORD,
        **dict.fromkeys(("AD-817", "AD-818", "AD-819", "AD-820"), VALUE_WORD),
        DOWNLOADS_ON: VALUE_WORD,
        DOWNLOADS_OFF: VALUE_WORD,
        **dict.fromkeys((LOOKUPS_ON, LOOKUPS_OFF, LOOKUPS_TEST), VALUE_WORD),
        "AD-510": VALUE_WORD,
        "AD-511": VALUE_WORD,
        "AD-512": VALUE_WORD,
        BY_MAIL_YES: VALUE_WORD,
        BY_MAIL_NO: VALUE_WORD,
        **dict.fromkeys(("AD-808", "AD-809", "AD-813", CAPTURE, DOCS_PDF, DOCS_XML, DOCS_BOTH), LABEL),
        DOCS_UNSET: VALUE_WORD,
        MENU_TITLE: MENU_DESCRIPTION,
        "AD-893": SUMMARY_LINE,
        "AD-894": SUMMARY_LINE,
        "AD-895": SUMMARY_LINE,
        "AD-896": SUMMARY_LINE,
        "AD-897": SUMMARY_LINE,
        "AD-898": SUMMARY_LINE,
        "AD-899": SUMMARY_LINE,
        "AD-900": SUMMARY_LINE,
        "AD-901": SUMMARY_LINE,
        "AD-902": LABEL,
        "AD-903": SUMMARY_LINE,
        "AD-904": LABEL,
        "AD-905": SUMMARY_LINE,
        "AD-906": LABEL,
    },
    samples={
        "code": ("el código del mensaje", "AD-012"),
        "count": ("cuántos son", "3"),
        "length": ("los caracteres de tu texto", "650"),
        "list": ("lo que significa cada parte", "{name} el nombre de la persona"),
        "max": ("el máximo de caracteres", "600"),
        "missing": ("la parte que falta", "{link}"),
        "AD-811.missing": ("los permisos que faltan", "redactar correos, hojas de cálculo"),
        "notes": ("lo que el bot llena", "El bot llena: {name} el nombre."),
        "placeholders": ("las partes a conservar", "{name} y {link}"),
        "preview": ("el mensaje con ejemplos", "Listo: Ana ya está en el bot."),
        "query": ("lo que buscaste", "enlace"),
        "repeated": ("la parte repetida", "{name}"),
        "state": ("si es original o cambiado", "original"),
        "text": ("el texto del mensaje", "Cambiar"),
        "unknown": ("la parte que no existe", "{nombre}"),
        "area": ("el área que cambia", "Gastos"),
        "areas": ("las áreas", "Ventas y Compras"),
        "covers": ("los encargos que tiene, si hay", "\nA cargo de Luis hasta el 20/12."),
        "date": ("la fecha en que termina", "20/12"),
        "holder": ("quien queda a cargo", "Luis"),
        "lines": ("la lista de personas", "Ana, Luis"),
        "more": ("cuántas más hay, si hay", "\n…y 3 más."),
        "n": ("cuántas esperan", "2"),
        "channel": ("por dónde escribió", "WhatsApp"),
        "channels": ("por dónde escribe la persona", "solo WhatsApp"),
        "contact": ("su número o usuario", "+51987654321"),
        "module": ("el módulo", "Ventas"),
        "lookups": ("si las búsquedas están encendidas", "encendidas"),
        "downloads": ("si se bajan facturas", "apagadas"),
        "perunio": (
            "los créditos de Perunio, si los hay (empieza en una línea nueva)",
            "\nCréditos de Perunio: 150.",
        ),
        "credits": ("los créditos que quedan", "150"),
        "threshold": ("desde cuántos créditos avisa", "20"),
        "keys": ("los datos del servidor", "modules.sales.account"),
        "needed": ("los módulos que faltan", "Ventas"),
        "link": ("el enlace de invitación", "https://t.me/ejemplo_bot?start=inv-ABCD2345"),
        "invite": ("el texto que debe enviar", "inv-ABCD2345"),
        "name": ("el nombre de la persona", "Ana"),
        "step": ("dónde estaba la conversación", "Administración, en los módulos"),
        "company": ("el nombre de la empresa", "Hosteleria Ejemplo SL"),
        "AD-903.number": ("el número de la cotización", "COT-2027-001"),
        "AD-904.number": ("el número de la cotización", "COT-2027-001"),
        "who": ("quien lo cambió", "Luis"),
        "email": ("tu correo", "ana@ejemplo.com"),
        "number": ("su número de WhatsApp", "51987654321"),
        "end": ("el final del código de la carpeta", "a1B2c3"),
        "group": ("el grupo de ajustes", "Archivos"),
        "setting": ("el ajuste", "Carpeta Facturas"),
        "tab": ("la pestaña", "2027"),
        "value": ("lo que vale ahora", "Pestaña «2027»"),
        "type": ("el aviso", "Pago registrado"),
        "route": ("cómo llega el aviso", "en el resumen"),
        "side": ("lo que se busca", "el servicio"),
        "row": ("el par de la lista", "Armado de caja → Caja armada"),
        "AD-682.lines": (
            "cada dato, listo o falta, uno por línea",
            "• Cuenta Google: listo\n• Libro de gastos: falta",
        ),
        "AD-037.text": ("lo que escribiste", "ana@ejemplo"),
        "AD-081.max": ("el máximo de caracteres", "40"),
        "AD-604.max": ("el máximo de caracteres", "120"),
        "AD-605.name": ("el nombre de la cuenta", "Banco A"),
        "AD-605.state": ("si la cuenta se usa", "activa"),
        "sheet_code": ("el código de la cuenta en el libro", "BCA"),
        "AD-046.area": ("el área de los mensajes", "Gastos"),
        "AD-047.area": ("el área del mensaje", "Gastos"),
        "AD-052.text": ("el texto original", "Listo: {name} ya está en el bot."),
        "AD-062.text": ("lo que dice el botón", "Cambiar"),
        "AD-502.date": ("la fecha del cambio", "20/12"),
        "AD-502.name": ("quien lo cambió", "Ana"),
        "account": ("el código de la cuenta", "BCP-S"),
        "AD-643.name": ("el nombre de la cuenta", "Banco A"),
        "AD-816.options": ("las opciones sin efecto", "llm_fallback.flows.personal_google"),
        "folders": ("las carpetas de la cuenta", "Banco A/Soles"),
        "file": ("el archivo de ejemplo", "2026-01_BCP_SOL_1234.pdf"),
        "accounts": ("las cuentas y su estado", "owner (owner@example.com): falta permiso para Drive"),
        "flow": ("el flujo", "Mi empresa (Google)"),
        "docs": ("lo que se baja", "Solo el PDF"),
        "flow_notes": ("los avisos del flujo, si hay", "\n⚠️ Una entrega espera XML."),
        "kinds": ("los archivos", "XML"),
        "google": ("el nombre de la cuenta de Google", "owner"),
        "mailbox": ("el correo de la cuenta", "owner@example.com"),
    },
)
