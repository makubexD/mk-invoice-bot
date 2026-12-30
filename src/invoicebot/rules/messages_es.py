"""es-PE chat messages for the business rules (spec 06).

Every text is copied from ``specs/06-business-rules.md`` exactly as written
there: emoji, accents, punctuation and line breaks are preserved, and the spec
placeholders stay in ``{name}`` form. ``tests/unit/test_rules_parity.py``
compares each entry with the spec row it came from.

Keys are rule IDs for a rule's primary message. A row that carries a second
message for a different recipient adds a ``_<role>`` suffix
(``_admin``, ``_owner`` or ``_sender``); the primary is the sender's message.

``STATE_DESC`` holds the user-facing name of each invoice state, used for
BR-S02's ``{state_desc}``. The routed-invoice summary and the ``*_desc`` helpers build
the placeholders spec 06 §1 describes in prose.
"""

from collections.abc import Sequence
from datetime import date, datetime, timedelta

#: What the PDF cell of a row filed before its PDF says (R-5.9, D251).
PENDING_PDF_CELL = "PDF pendiente"
#: BR-F16's first line, sent on every ``ok`` fetch; ``{docs_desc}`` names the kinds found (D202).
FOUND_LINE = "📄 Encontré {docs_desc}. Lo archivo…"
#: BR-F16's second line, only when the XML cleared a field the summary's ⚠️ Revisa named (D202).
CONFIRMED_LINE = "✅ El XML confirma: {fields_desc}"
#: The hint that closes a summary carrying buttons (D206).
SUMMARY_TAP_HINT = "Toca un botón solo si algo está mal."
#: BR-F17: the one note when the fetch is slow; ``{id}`` is the invoice number (D206).
FETCH_PROGRESS = (
    "⏳ Sigo con tu comprobante #{id}: busco sus archivos en el portal del emisor. "
    "Te escribo en cuanto los tenga."
)
#: BR-D25: the kept documents are gone; the folder link follows when there is one (D206).
DOCS_GONE = "Los documentos de #{id} ya no están guardados en el bot. Ábrelos en la carpeta."
#: The first sentence BR-D26 and BR-D27 share: the mail of an invoice bounced (D207).
BOUNCED_LINE = "⚠️ El correo de #{id} {serie}-{numero} a {to} rebotó ({status})."
#: BR-D26: the bounce left a draft in Outlook to send by hand (D207).
BOUNCED_DRAFT = (
    f"{BOUNCED_LINE} Te dejé un borrador igual en Outlook: ábrelo, toca ✏️ y envíalo. "
    "Cuando lo envíes, toca [Ya lo envié]."
)
#: BR-D27: the bounce could not leave a draft (D207).
BOUNCED_NO_DRAFT = (
    f"{BOUNCED_LINE} No pude dejarte el borrador: reenvíalo desde Enviados en Outlook y toca [Ya lo envié]."
)
#: BR-D26's and BR-D27's ``{status}`` when the report has no enhanced status code (D207).
BOUNCE_STATUS_UNKNOWN = "sin código"

MESSAGES: dict[str, str] = {
    "BR-R01": "➡️ {flow.label}",
    "BR-R02": "➡️ {flow.label}",
    "BR-R03": ("Este comprobante está a nombre {buyer_desc}. ¿En qué flujo lo registro?"),
    "BR-R04": (
        "No pude leer bien el {doc_label} del cliente ({num_doc_adq}?). "
        "Lo registro en {flow.label}. ¿Correcto?"
    ),
    "BR-R04_buyer": "No pude leer bien el {doc_label} del cliente ({num_doc_adq}?). ¿Correcto?",
    "BR-R05": (
        "No tienes permiso para registrar comprobantes de {flow.label}. "
        "Pídele al administrador que te habilite."
    ),
    "BR-R07": (
        "Este comprobante está a nombre {buyer_desc}, que no corresponde a ninguno "
        "de tus flujos, así que no lo proceso."
    ),
    "BR-R08": "Este comprobante es {tipo_desc}, y {flow.label} solo acepta {accepted_desc}. No lo proceso.",
    "BR-R09": "¿De qué local es esta factura de {razon_social}?",
    "BR-R10": "➡️ {flow.label}",
    "BR-R11": (
        "Este comprobante está a nombre {buyer_desc}, que es otra empresa. "
        "Si leí mal el cliente, corrígelo; si no, cancélalo."
    ),
    "BR-R12": "¿Es {tipo_desc}?",
    "BR-E01": (
        "No pude leer este comprobante. Envíame una foto más cerca y con buena luz, "
        "o escríbeme los datos, uno por línea:\n"
        "ruc=…\n"
        "serie=F001\n"
        "numero=123\n"
        "fecha=dd/mm/aaaa\n"
        "total=…"
    ),
    "BR-E02": "El RUC {ruc} no es válido (dígito verificador). Corrígelo con ruc=…",
    "BR-E03": "La fecha {fecha} parece incorrecta. ¿La corrijo? fecha=dd/mm/aaaa",
    "BR-E04": "Este comprobante ya lo registré el {created_at:%d/%m} (#{id}): {issuer}, S/ {total}.",
    "BR-E04_fix": "Ya lo tenía (#{id}). Corregí {changes}.",
    "BR-E05": "Solo proceso facturas y boletas electrónicas. Esto parece {tipo_desc}.",
    "BR-E07": (
        "No puedo procesar este archivo ({reason_desc}). Envíame una foto (JPG o PNG, "
        "hasta {image_mb} MB) o el PDF del comprobante (hasta {pdf_mb} MB)."
    ),
    "BR-E09": (
        "✏️ Comprobante #{id}: leí {field_desc} {value}. Si está bien, toca ✅; "
        "si no, escríbeme el valor correcto."
    ),
    "BR-E09_ok": "✅ Listo, queda confirmado: {fields_desc}.",
    "BR-E10": (
        "Recibí un XML, pero primero necesito la foto (JPG o PNG, hasta {image_mb} MB) o el PDF "
        "(hasta {pdf_mb} MB) de su comprobante. "
        "Envíame eso; si luego me falta el XML, te lo pediré."
    ),
    "BR-E11": "No pude descargar tu archivo. Envíamelo otra vez.",
    "BR-E12": (
        "Este comprobante lo emitimos nosotros (RUC {ruc_emisor}): es una venta, no un gasto, "
        "así que no lo proceso."
    ),
    "BR-E08": (
        "No pude leer este comprobante. Envíame una foto más cerca y con buena luz, "
        "o escribe los datos así:\n"
        "ruc=… serie=F001 numero=123 fecha=dd/mm/aaaa total=…"
    ),
    "BR-E08_admin": ("🤖 Se alcanzó el tope mensual de lectura con IA ({cap}). Se reactiva el {date}."),
    "BR-V01": (
        "⏳ SUNAT aún no registra este comprobante; lo reviso de nuevo mañana "
        "y, cuando aparezca, sigo con sus archivos."
    ),
    "BR-V01_found": "✅ SUNAT ya registra el comprobante; busco sus archivos.",
    "BR-V07": (
        "⚠️ SUNAT no llegó a registrar este comprobante después de varias revisiones. "
        "[Reintentar] vuelve a preguntarle a SUNAT; [Anular] lo descarta."
    ),
    "BR-V01_admin": (
        "⚠️ SUNAT sigue sin registrar el comprobante #{id} ({serie}-{numero}). "
        "Sin prueba: {fields_desc}. Revísalo."
    ),
    "BR-V02": "⚠️ SUNAT dice que este comprobante está ANULADO. ¿Lo registro igual?",
    "BR-V02_admin": "⚠️ SUNAT ahora dice que el comprobante #{id} ({serie}-{numero}) está ANULADO.",
    "BR-V03": "⚠️ El emisor figura {estado}/{condicion} en SUNAT.",
    "BR-V04": "ℹ️ No pude validar con SUNAT ahora; lo intento luego.",
    "BR-V05": "ℹ️ SUNAT lo registra como AUTORIZADO (comprobante autorizado, no electrónico).",
    "BR-V06": "⚠️ SUNAT dice que este comprobante NO está AUTORIZADO. ¿Lo registro igual?",
    "BR-V06_admin": "⚠️ SUNAT ahora dice que el comprobante #{id} ({serie}-{numero}) NO está AUTORIZADO.",
    "BR-F01": "• SUNAT: no aplica (solo para facturas de tu empresa)",
    "BR-F02": (
        "No conozco el portal de descarga de {razon_social} (RUC {ruc_emisor}). "
        'Suele estar impreso en el ticket, debajo de "Consulte su comprobante en…". '
        "Si lo tienes, toca [✏️ Lo escribo]; si no, toca [No sé]."
    ),
    "BR-F02_dont_know": "Entendido. Sigo buscando el PDF en tu correo y te aviso cuando llegue.",
    "BR-F02_dont_know_manual": (
        "Entendido. Ya avisé al administrador para agregar este portal. Si consigues el PDF, envíamelo aquí."
    ),
    "BR-F02_dont_know_filed": "Entendido. Ya avisé al administrador para agregar este portal.",
    "BR-F03": "• Portal {portal}: con fallas, ya avisé para arreglarlo",
    "BR-F04": "• Portal {portal}: solo lo puede usar una persona",
    "BR-F05": "Se venció el tiempo del captcha; sigo con otras opciones.",
    "BR-F06": "• {fetcher}: el XML no coincide",
    "BR-F08": "• {fetcher}: enlace no permitido",
    "BR-F09": "• {fetcher}: el XML no es válido",
    "BR-F10": (
        "ℹ️ El XML no tiene una firma válida del emisor; lo guardo, pero no reemplaza los datos leídos."
    ),
    "BR-F16": f"{FOUND_LINE}\n{CONFIRMED_LINE}",
    "BR-F17": FETCH_PROGRESS,
    "BR-F18": (
        "🔐 El portal de {portal} pide un captcha. Escríbeme las letras de la imagen (tienes {minutes} min)."
    ),
    "BR-F19": "⌛ Ese captcha ya venció; sigo con otras opciones.",
    "BR-F20": "🔁 No pude con ese captcha. Escríbeme las letras de esta nueva imagen.",
    "BR-F20_shape": "✏️ Escríbeme solo las letras y números de la imagen.",
    "BR-F12": "🔄 Ya puedo continuar con tu comprobante #{id}; lo estoy procesando de nuevo.",
    "BR-F13": (
        "⏳ Comprobante #{id}: no pude descargar {docs_desc}.\n"
        "{searched_lines}\n"
        "Mientras tanto, reviso {mailbox_desc} hasta {last_desc} por si el comercio te lo envió; "
        "si llega, lo archivo solo y te aviso.\n"
        "¿Cómo seguimos?"
    ),
    "BR-F21": (
        "Copia estos datos: RUC {ruc_emisor} · RUC del cliente {num_doc_adq} · "
        "{tipo_label} {serie}-{numero} · {fecha} · S/ {total}"
    ),
    "BR-F22": "No pude consultar el portal de {razon_social} automáticamente. Ábrelo y búscalo:",
    "BR-F23": "🔁 No pude con el captcha tras varios intentos; sigo con otras opciones.",
    "BR-F13_upload": "Envíame el PDF aquí, como archivo, y lo completo.",
    "BR-F13_wait": "Listo. Sigo revisando tu correo y te aviso cuando llegue el PDF.",
    "BR-F14": "¿Es este el portal de {razon_social}?\n{url}",
    "BR-F14_checking": "Reviso la dirección impresa en el ticket y te la muestro en un momento.",
    "BR-F14_unverified": (
        "Leí esta dirección para {razon_social}, pero no me responde:\n"
        "{url}\n"
        "¿Es correcta? Si no, toca [✏️ Corregir]."
    ),
    "BR-F14_other_host": (
        "En el ticket leí {read_host}, pero responde otra dirección para {razon_social}:\n"
        "{url}\n"
        "¿Es correcta? Si no, toca [✏️ Corregir]."
    ),
    "BR-F14_busy": (
        "Leí esta dirección para {razon_social}, pero el sitio está caído ahora:\n"
        "{url}\n"
        "¿Es correcta? Si no, toca [✏️ Corregir]."
    ),
    "BR-F15": (
        "Escríbeme la dirección del portal de {razon_social} tal como aparece en el ticket, "
        "por ejemplo https://portal.ejemplo.pe/tienda"
    ),
    "BR-F15_retry": (
        "No reconozco eso como la dirección de un portal. Escríbela completa, "
        "por ejemplo https://portal.ejemplo.pe/tienda, o toca [No sé]."
    ),
    "BR-F15_gap": (
        "Escríbeme la dirección del portal de {razon_social} (RUC {ruc_emisor}), "
        "por ejemplo https://portal.ejemplo.pe/tienda. El dueño la aprueba y luego la pruebo."
    ),
    "BR-F15_gap_retry": (
        "No reconozco eso como la dirección de un portal. Escríbela completa, "
        "por ejemplo https://portal.ejemplo.pe/tienda."
    ),
    "BR-F15_unread": (
        "En el ticket leí «{strip}», pero no es una dirección completa. "
        "Escríbeme la dirección del portal de {razon_social} tal como aparece, o toca [No sé]."
    ),
    "BR-K01": "📥 Recibido. Busco {tipo_name} {serie}-{numero} de RUC {ruc} (#{id}).",
    "BR-K02": "Ese RUC no es válido ({reason}). Envíame la clave de nuevo.",
    "BR-K03": "❗ SUNAT no tiene {tipo_name} {serie}-{numero} de RUC {ruc}. ¿La clave está bien?",
    "BR-K04": (
        "⏳ Perunio no responde ahora. Lo intento de nuevo cada {minutes} min hasta {until} y te aviso. "
        "Puedes seguir enviando otros."
    ),
    "BR-K05": "❗ #{id} · No pude obtener {serie}-{numero} de RUC {ruc}. Intenté:\n{tried}",
    "BR-K06": "✏️ Envíame la clave corregida de #{id}: RUC, serie y número.",
    "BR-K07": "No puedo descargar un comprobante con su clave. Envíame la foto o el PDF.",
    "BR-F24": "⚠ Perunio: quedan {credits} créditos (aviso bajo {threshold}).",
    "BR-F25": (
        "❗ Perunio sin créditos. Paré las búsquedas por clave hasta que recargues; "
        'toca "Ya recargué" cuando lo hagas.'
    ),
    "BR-F26": (
        "❗ Perunio rechazó la clave de acceso. Paré las búsquedas. "
        'Revisa la clave en el servidor y toca "Probar".'
    ),
    "BR-F27": (
        "❗ La respuesta de {source} cambió de forma y ya no la entiendo. "
        'Paré esas consultas hasta que se actualice el bot. Toca "Probar" cuando esté corregido.'
    ),
    "BR-F28": "🔄 Vuelvo a usar Perunio. Lo pruebo con #{id}.",
    "BR-F28_none": "🔄 Vuelvo a usar Perunio; la próxima búsqueda lo prueba.",
    "BR-F29": "• Portal {portal}: pedía un captcha y no recibí la respuesta a tiempo",
    "BR-F30": (
        "⚠️ El XML está a nombre {buyer_desc}, no del cliente registrado. No archivo nada. ¿Lo registro igual?"
    ),
    "BR-F31": "🔗 No se pudo seguir el enlace del comprobante #{id}: {link}",
    "BR-F32": "🔎 Pido {docs} de #{id} a Perunio.",
    "BR-F33": "No puedo pedir Perunio para #{id}: ya lo probé o no corresponde.",
    "BR-F07": (
        "❗ No pude obtener {manual_docs_desc} de {serie}-{numero}. Intenté:\n"
        "{fetcher_lines}\n"
        "Puedes enviarme {manual_docs_desc} aquí y lo completo. {gap_line}"
    ),
    "BR-F07_photo": (
        "✅ SUNAT confirma {serie}-{numero} y lo registré con su foto. No pude obtener {manual_docs_desc}; "
        "intenté:\n"
        "{fetcher_lines}\n"
        "Si quieres, aún puedes enviarme {manual_docs_desc} aquí y lo completo. {gap_line}"
    ),
    "BR-F11": "• {comercio}: no tiene portal; pídele los archivos al comercio",
    "BR-D01": (
        "Tu comprobante quedó en cola; hay un problema de conexión con {provider}. Te aviso al terminar."
    ),
    "BR-D01_admin": (
        "🔑 Reautoriza {provider} ({account}): ejecuta scripts/auth_{provider}.py --account {account}"
    ),
    "BR-D28": (
        "🔑 {provider} ya no acepta la cuenta {account}: la autorización se revocó o venció. "
        "Reautorízala en el servidor, siguiendo docs/manual/accounts.md, sección 1."
    ),
    "BR-D29": (
        "No pude reenviar {serie}-{numero}: la plantilla de Excel está mal configurada. "
        "Vuelve a intentar cuando la corrijan."
    ),
    "BR-D30": (
        "⚠️ La fila con Clave {clave} en «{flow_label}» ya no corresponde a un comprobante vigente. "
        "Si está en la hoja, bórrala junto con sus archivos en Drive. "
        "Si el comprobante se volvió a enviar, no la borres."
    ),
    "BR-D31": (
        "⚠️ La fila con Clave {clave} en «{flow_label}» puede estar desactualizada: el comprobante #{id} "
        "cambió y SUNAT no lo ha confirmado. Revísala en la hoja."
    ),
    "BR-D32": "Ese archivo ya no está esperando. Envíalo de nuevo, respondiendo a la foto del comprobante.",
    "BR-D02": (
        "No pude llenar la plantilla de Excel (configuración incompleta). "
        "Ya avisé para corregirlo; reintento automáticamente."
    ),
    "BR-D03": "No pude preparar el correo de {serie}-{numero}. Reintenta con /reprocesar {id}.",
    "BR-D03_admin": (
        "📮 No se pudo enviar el correo del comprobante #{id} ({serie}-{numero}). "
        "Revisa la cuenta y ejecuta /reprocesar {id}."
    ),
    "BR-D04": "No hay comprobantes pendientes de envío.",
    "BR-D05": (
        "🔑 La GitHub App no puede abrir issues en {repo} ({reason_desc}). Revisa la instalación o la clave."
    ),
    "BR-D06": "Esta factura es de S/ {total} y el tope es S/ {cap}: se reembolsarán S/ {cap}. ¿Continúo?",
    "BR-D07": (
        "✅ Archivada en {folder}. El correo está listo ({modes_desc}); "
        "cuando lo envíes, avísame con el botón."
    ),
    "BR-D08": "👍 Marcada como enviada.",
    "BR-D09": "Recibí {received_desc}. Aún falta {missing_desc} para completar {serie}-{numero}.",
    "BR-D10": "✅ {serie}-{numero} archivada en {folder}. Outlook aceptó el correo para {to}.",
    "BR-D11": "⚠️ El correo de {serie}-{numero} no está confirmado. ¿Cómo lo envío?",
    "BR-D13": "✅ Archivada en {folder}. El correo salió por tu regla de Outlook.",
    "BR-D12": (
        "💻 Tu laptop no ha enviado el correo de {serie}-{numero} desde hace {hours} h. "
        "Saldrá cuando la enciendas."
    ),
    "BR-D14": (
        "Tienes varios comprobantes esperando archivos: {invoices}. "
        "Toca el comprobante al que pertenece este archivo, o vuelve a enviarlo respondiendo a su foto."
    ),
    "BR-D14_one": (
        "¿Este archivo es del comprobante {invoices}, que sigo buscando? "
        "Tócalo, o toca «Es otro comprobante»."
    ),
    "BR-D15": "El archivo que enviaste no es un PDF válido; no lo guardé.",
    "BR-D16": "✅ Guardado {serie}-{numero} de {razon_social}, S/ {total}.",
    "BR-D17": ("⚠️ Guardado {serie}-{numero} de {razon_social}, S/ {total}, pero sin PDF."),
    "BR-D18": "✅ Registrado {serie}-{numero} de {razon_social}, S/ {total}.",
    "BR-D19": (
        "📧 Revisa el correo de {serie}-{numero} antes de enviarlo.\n"
        "{review_line}Para: {to}\n"
        "{cc_line}Asunto: {subject}\n"
        "{body}\n"
        "Adjuntos: {files}"
    ),
    "BR-D20": "⏸️ No envié el correo de {serie}-{numero}. Toca [Enviar] cuando quieras.",
    "BR-D21": "📤 Enviando el correo de {serie}-{numero}…",
    "BR-D22": "No hay un correo por revisar para #{id}.",
    "BR-D25": DOCS_GONE,
    "BR-D26": BOUNCED_DRAFT,
    "BR-D27": BOUNCED_NO_DRAFT,
    "BR-P04": "✅ Pago registrado: {n} carpetas marcadas como pagadas.",
    "BR-P01": "Pago de S/ {monto} del {fecha}: {n} facturas ({lista}). ¿Lo registro?",
    "BR-P02": "Hay varias combinaciones que suman S/ {monto}. ¿Cuál es?\n{set_lines}",
    "BR-P03": (
        "Ninguna combinación de facturas enviadas suma S/ {monto}. Pendientes de pago:\n"
        "{invoice_lines}\n"
        "Indícalas así: /pagado {fecha} #12 #14"
    ),
    "BR-S01": ("Estoy procesando {n} comprobantes tuyos. Envíame este de nuevo cuando te avise que terminé."),
    "BR-S02": "Ese botón ya no aplica: el comprobante #{id} ya está {state_desc}.",
    "BR-S03": (
        "❌ No pude terminar el comprobante #{id} por un error técnico. Ya avisé al "
        "administrador; puedes reintentar con /reprocesar {id}."
    ),
    "BR-S03_admin": "⚙️ Falló el trabajo {step} del comprobante #{id}: {error_code}.",
    "BR-S04": (
        "📨 Hay demasiados avisos de WhatsApp esperando a que alguien le escriba al bot: "
        "los más antiguos ya no se enviarán."
    ),
    "BR-S05": "🔐 {client} pide {action_desc} del comprobante #{id}. ¿Lo apruebo?",
    "BR-S06": "Gracias. El administrador lo revisará y te aviso lo que decida.",
    "BR-S06_owner": (
        "🔗 {sender} propone este portal para {razon_social} (RUC {ruc_emisor}): {url}. ¿Lo uso?"
    ),
    "BR-S06_approved": "✅ Guardé el portal de RUC {ruc_emisor}.",
    "BR-S06_approved_probe": (
        "✅ Guardé el portal de RUC {ruc_emisor}. Lo abro ahora y te cuento qué encuentro."
    ),
    "BR-S06_probe_filed": "✅ Abrí el portal de RUC {ruc_emisor} y archivé el comprobante #{id}.",
    "BR-S06_probe_form": ("🔎 Abrí el portal de RUC {ruc_emisor}: {outcome_desc}. {draft_note}"),
    "BR-S06_probe_person_only": "{verdict} {next_step}",
    "BR-S06_probe_person_only_approved": (
        "Al próximo comprobante de este comercio le pediré el PDF directamente."
    ),
    "BR-S06_probe_person_only_pending": (
        "Con [Aprobar], al próximo comprobante de este comercio le pediré el PDF directamente."
    ),
    "BR-S06_probe_failed": "⚠️ No pude revisar el portal de RUC {ruc_emisor}: {outcome_desc}.",
    "BR-S06_limit": "Ya enviaste varios portales en la última hora. Espera un rato y vuelve a intentarlo.",
    "BR-S06_known": "Ya tengo un enlace aprobado para este comercio.",
    "BR-S06_rejected": "Descarté el portal propuesto para RUC {ruc_emisor}.",
    "BR-S06_sender_approved": (
        "✅ El administrador aprobó el portal que enviaste para RUC {ruc_emisor}. "
        "Si puedo consultarlo, retomo tus comprobantes y te aviso."
    ),
    "BR-S06_sender_rejected": (
        "El administrador no aprobó el portal que enviaste para RUC {ruc_emisor}. "
        "Si tienes el PDF, envíamelo aquí."
    ),
    "BR-S06_stale": (
        "Ese enlace de RUC {ruc_emisor} ya fue reemplazado por uno más nuevo; "
        "decide en el aviso más reciente."
    ),
    "BR-S06_decided": "Ese enlace de RUC {ruc_emisor} ya no espera una decisión; no cambié nada.",
    "BR-S12": (
        "🔗 Seguí por mi cuenta el enlace del QR de {razon_social} (RUC {ruc_emisor}) y con él "
        "encontré los archivos del comprobante #{id}. Guardé cómo consultar {host}: si me sirve "
        "con otro comprobante, lo apruebo solo."
    ),
    "BR-S12_first": (
        "✅ Seguí por mi cuenta el enlace del QR de {razon_social} (RUC {ruc_emisor}) y con él "
        "encontré los archivos del comprobante #{id}. Todos sus datos los escribo yo desde el "
        "comprobante, así que el enlace de {host} queda aprobado: lo usaré para sus comprobantes, "
        "tengan QR o no."
    ),
    "BR-S12_approved": (
        "✅ El enlace de {razon_social} (RUC {ruc_emisor}) en {host} también sirvió para el "
        "comprobante #{id}. Queda aprobado: lo usaré para sus comprobantes, tengan QR o no."
    ),
    "BR-S12_found": (
        "🔗 Seguí por mi cuenta el enlace del QR de {razon_social} (RUC {ruc_emisor}) y encontré "
        "los archivos del comprobante #{id} en {host}. No guardé ese enlace."
    ),
    "BR-S12_rejected": ("Listo: no vuelvo a seguir por mi cuenta los enlaces del QR de RUC {ruc_emisor}."),
    "BR-S12_decided": ("Los enlaces del QR de RUC {ruc_emisor} ya estaban rechazados; no cambié nada."),
    "BR-S07": "No encontré el comprobante #{id}.",
    "BR-S08": (
        "Dejé el comprobante #{id} en pendientes porque no tuve respuesta. "
        "Retómalo cuando quieras con /pendientes."
    ),
    "BR-S09": "📥 Recibido. Estoy leyendo tu comprobante #{id}.",
    "BR-S10": "¿Está todo bien?",
    "BR-S11": "Queda pendiente. Cuando quieras, sigue por donde lo dejaste.",
    "BR-O01": "📮 Hay {n} mensajes sin enviar (el más antiguo de hace {age}).",
    "BR-O02": "💾 El disco está al {pct}%.",
    "BR-O03": "🔑 El token de {channel} no funciona. Renuévalo.",
    "BR-O04": "🗄️ Falló la copia de seguridad de anoche ({reason_desc}).",
    "BR-O05": "⚙️ La nueva configuración no es válida; sigo con la anterior ({reason}).",
    "BR-O06": "⚙️ La tarea diaria «{task}» falló o se atascó. Mira el registro del bot.",
    "BR-O07": "⏳ Hay {n} trabajos atrasados que nadie toma (el más antiguo de hace {age}).",
    "BR-O08": "🔁 La tarea periódica «{task}» falló {n} veces seguidas. Mira el registro del bot.",
    "BR-O09": "🕒 La tarea diaria «{task}» no ha corrido en más de {hours} h. Mira el registro del bot.",
    "BR-O10": "📚 El padrón de RUC no se actualiza hace {days} días. Mira el registro del bot.",
    "BR-O11": "🔗 Vigilante del webhook: {reason_desc}. Mira el registro del equipo.",
    "BR-O12": "🧾 No puedo consultar a SUNAT: {reason_desc}. Los comprobantes siguen sin esa verificación.",
    "GAP_admin": "🧩 Falta configurar: {kind_desc} — {subject}.{issue_line}",
    "GAP_DIGEST_admin": "🧩 Pendientes de configuración:\n{gap_lines}",
}

#: BR-E01's text when the reading kept some required fields: the fields read, with
#: their values, any read below the review threshold (D212), and the lines to type for
#: the ones still missing (D188).
UNREADABLE_PARTIAL = (
    "Leí parte del comprobante #{id}.\n"
    "✅ Leído: {read_desc}\n"
    "{doubtful_line}"
    "❓ Falta: {missing_desc}\n"
    "Envíame otra foto más cerca y con buena luz, o escríbeme solo lo que falta, un dato por línea:\n"
    "{missing_lines}"
)
#: BR-E01's ``{doubtful_line}``: the printed fields read below the review threshold (D212).
UNREADABLE_DOUBTFUL_LINE = "⚠️ Dudoso (revísalo): {doubtful_desc}\n"

#: The request BR-F04's bullet (in BR-F13) and BR-F22 add when only a person can use the page (D270).
PERSON_ONLY_REQUEST = "Ábrelo, descarga el PDF y envíamelo aquí."
#: BR-F22's text for a page only a person can use; ``{motivo}`` comes from ``PERSON_ONLY_MOTIVO`` (D270).
PERSON_ONLY_SENDER = "👤 El portal de {razon_social} solo lo puede usar una persona ({motivo})."
#: ``{motivo}`` of ``PERSON_ONLY_SENDER``, by ``PersonOnly`` value (D270).
PERSON_ONLY_MOTIVO = {
    "captcha": "pide un captcha",
    "no_https": "su página no usa conexión segura",
}

#: BR-F07's ``{gap_line}`` when a PORTAL_MISSING gap is linked to the invoice (spec 06 §1).
GAP_LINE_PORTAL = "Ya avisé para agregar este portal; cuando esté listo lo reintento solo."

#: ``{razon_social}`` in BR-F02 and BR-S06 when the issuer's name is unknown.
UNKNOWN_ISSUER = "este emisor"

#: ``{to}`` in BR-D10 when the mail's To addresses are unknown (D195).
DONE_RECIPIENT_UNKNOWN = "el destinatario"

#: The line a completion message adds when the XML's amounts are not the ones read (R-2.7).
XML_AMOUNTS_LINE = "⚠️ Usé los montos del XML: {diffs}."
#: One amount of ``XML_AMOUNTS_LINE``.
XML_AMOUNT_DIFF = "{name} {xml} (leí {read})"
#: One amount that was read and the XML does not have.
XML_AMOUNT_MISSING = "sin {name} (leí {read})"

#: One ``GAP_DIGEST_admin`` line per gap: its missing capability and its subject.
GAP_DIGEST_LINE = "• {kind_desc} — {subject}"

#: BR-D05 ``reason_desc``: what each GitHub token-failure reason means, keyed by reason.
TOKEN_REASON_DESC: dict[str, str] = {
    "bad_key": "la clave privada no es válida",
    "uninstalled": "la App no está instalada en el repositorio",
    "no_permission": "le falta el permiso de Issues",
    "unreachable": "GitHub no responde",
}

#: BR-O04 ``reason_desc``: which backup stage failed, keyed by ``BackupError.reason`` (D119).
BACKUP_REASON_DESC: dict[str, str] = {
    "dump": "no pude exportar la base de datos",
    "too_large": "el respaldo supera el tamaño máximo",
    "encrypt": "no pude cifrar el respaldo",
    "upload": "no pude subirlo a OneDrive",
    "unfinished": "no llegó a terminar",
}

#: BR-O12 ``reason_desc``: why apiperu refuses every check (D244).
APIPERU_REASON_DESC: dict[str, str] = {
    "quota": "se acabaron las consultas de apiperu de este mes",
    "auth": "apiperu rechazó el token",
}

#: BR-O11 ``reason_desc``: what the host's webhook watch could not mend (D240).
WEBHOOK_WATCH_REASON_DESC: dict[str, str] = {
    "stuck": "Telegram sigue sin entregar los mensajes y no pude repararlo",
    "died": "falló antes de terminar",
    "whatsapp": "no pude actualizar la dirección de WhatsApp",
}

#: Spec 06 §3 ``kind_desc``: the capability each gap kind is missing, keyed by kind.
KIND_DESC: dict[str, str] = {
    "PORTAL_MISSING": "portal de descarga desconocido",
    "PORTAL_BROKEN": "portal con fallas",
    "TEMPLATE_INVALID": "plantilla inválida",
    "PARSER_MISS": "no puedo leer los comprobantes de un emisor",
    "UNROUTED_BUYER": "comprador sin flujo",
}

#: Spec 06 §3 subject format of each gap kind, keyed by kind.
KIND_SUBJECT: dict[str, str] = {
    "PORTAL_MISSING": "RUC {ruc_emisor}",
    "PORTAL_BROKEN": "{portal_key}",
    "TEMPLATE_INVALID": "{flow}/{sink}",
    "PARSER_MISS": "RUC {ruc_emisor}",
    "UNROUTED_BUYER": "{doc_label} {num_doc_adq}",
}

#: UNROUTED_BUYER's ``{doc_label}`` by the buyer's ``tipo_doc_adq`` (D232); any other type is a RUC.
BUYER_DOC_LABEL: dict[str, str] = {"1": "DNI"}
#: ``{doc_label}`` for a buyer whose type is not in :data:`BUYER_DOC_LABEL` (D232).
DEFAULT_BUYER_DOC_LABEL = "RUC"

#: ``{outcome_desc}`` in BR-S06's probe answers, by ``ProbeOutcome`` value (D193).
PROBE_OUTCOME_DESC: dict[str, str] = {
    "ok": "descargué archivos, pero no alcanzan para archivarlo",
    "captcha": "pide un captcha que no puedo resolver",
    "unmatched_field": "no sé llenar uno de sus campos",
    "no_submit": "no encontré su botón de búsqueda",
    "login_only": "pide usuario y contraseña",
    "no_form": "no encontré el formulario de consulta",
    "other_host": "lleva a otro sitio",
    "not_found": "no encontró el comprobante",
    "no_download": "no encontré qué descargar",
    "busy": "el sitio está caído",
    "guard_blocked": "lleva a una dirección que no puedo abrir",
    "technical": "ocurrió un error técnico",
}

#: ``{outcome_desc}`` of an ``unmatched_field`` probe that names the field it stopped at (D193).
PROBE_FIELD_DESC = "no sé llenar el campo «{field}»"
#: ``{draft_note}`` in ``BR-S06_probe_form``: the report went to the portal's issue, or waits for it (D193).
PROBE_DRAFT_POSTED = "El borrador va en el issue."
PROBE_DRAFT_KEPT = "Guardo el borrador para el issue del portal."
#: ``BR-S06_probe_form``'s text when the portal gave the files of a receipt already filed: only a look (D273).
PROBE_LOOKED = "🔎 Abrí el portal de RUC {ruc_emisor} con el comprobante #{id}, ya archivado: sirvió."
#: The second line of ``BR-S06_probe_filed`` when the probe saved how to query the portal (D219).
PROBE_LEARNED_WORKED = "Guardé cómo consultarlo; con [Aprobar] queda como el portal de la tienda."
#: The same line when the taught link is already approved (D219).
PROBE_LEARNED_APPROVED = "Guardé cómo consultarlo: ya es el portal de la tienda."

STATE_DESC: dict[str, str] = {
    "RECEIVED": "recibido",
    "EXTRACTING": "en lectura",
    "EXTRACT_FAILED": "esperando una mejor foto",
    "ROUTING": "en clasificación",
    "CONFIRMING": "esperando tu confirmación",
    "VALIDATING": "en validación",
    "CONFIRM_INVALID": "esperando tu decisión",
    "FETCHING_DOCS": "buscando sus archivos",
    "WAITING_CAPTCHA": "esperando un captcha",
    "MANUAL_REQUIRED": "esperando sus archivos",
    "PENDING_USER": "pendiente de tu respuesta",
    "PENDING_AUTH": "esperando una autorización",
    "DELIVERING": "en entrega",
    "BATCHED": "en el lote",
    "DONE": "terminado",
    "CANCELLED": "cancelado",
    "FAILED": "con error",
}

_UNKNOWN_STATE_DESC = "en otro estado"


#: BR-E07's ``{reason_desc}`` per media rejection reason (R-1.11).
REJECTION_DESC: dict[str, str] = {
    "too_large": "es demasiado grande",
    "too_many_pixels": "la imagen es demasiado grande",
    "unsupported_type": "el tipo de archivo no es compatible",
    "zip_entries": "el archivo comprimido no es válido",
    "zip_ratio": "el archivo comprimido no es válido",
    "too_many_pages": "tiene más de {max_pages} páginas",
}


def state_desc(state: str) -> str:
    """Return the es-PE description of an invoice state for BR-S02's ``{state_desc}``."""
    return STATE_DESC.get(state, _UNKNOWN_STATE_DESC)


#: How ``when_desc`` writes a look time later today (D190).
WHEN_TODAY = "hoy a las {time}"
#: How ``when_desc`` writes a look time tomorrow (D190).
WHEN_TOMORROW = "mañana a las {time}"
#: How ``when_desc`` writes a look time on any other day (D190).
WHEN_OTHER = "el {day} a las {time}"


def when_desc(at: datetime, today: date) -> str:
    """Return a look time for a message, in the owner's timezone (D190)."""
    clock = at.strftime("%H:%M")
    if at.date() == today:
        return WHEN_TODAY.format(time=clock)
    if at.date() == today + timedelta(days=1):
        return WHEN_TOMORROW.format(time=clock)
    return WHEN_OTHER.format(day=at.strftime("%d/%m"), time=clock)


#: The routed-invoice summary (spec 06 §1 "Summary message"). ``{issuer}`` is the padrón's
#: name and the RUC, or just the RUC; ``{sources_line}`` names where the fields came from;
#: ``{flow_line}`` is the matched routing rule's own message, e.g. BR-R01's ``➡️ {flow.label}``.
SUMMARY = (
    "🧾 {tipo_desc} {serie}-{numero} · {fecha}\n"
    "Emisor: {issuer}\n"
    "Total: S/ {total}\n"
    "{sources_line}\n"
    "{flow_line}"
)
#: Summary line naming where the required fields came from (D188).
SUMMARY_SOURCES = "🔎 Leído de: {sources_desc}"
#: ``{sources_desc}`` names, per origin of a field (D188).
SOURCE_DESC: dict[str, str] = {
    "qr": "QR",
    "xml": "XML",
    "ocr": "texto",
    "pdf": "PDF",
    "padron": "padrón",
    "llm": "IA",
    "user": "tú",
    "clave": "la clave",
    "sunat": "SUNAT",
}
#: Summary line naming the fields repaired from the QR payload (D79).
SUMMARY_INFERRED = "ℹ️ Deducido del comprobante: {fields_desc}"
#: Summary line naming the doubtful fields; the invoice still goes on in this phase (D80).
SUMMARY_REVIEW = "⚠️ Revisa: {fields_values_desc}"
#: The last line of a summary whose invoice goes on without waiting, so its buttons read
#: as corrections, not as a question (D188).
#: Sent before the fetchers run, so it does not claim filing (D190).
SUMMARY_MOVING = "⏳ Busco sus archivos para archivarlo. Toca un botón solo si algo está mal."
#: The last line of a summary that carries no buttons: nothing is being asked (D189).
SUMMARY_MOVING_QUIET = "⏳ Busco sus archivos para archivarlo."
#: How the summary writes ``{fecha}``.
SUMMARY_DATE_FORMAT = "%d/%m/%Y"
#: ``{issuer}`` when the padrón or the reading named the issuer, and when it did not (D188).
ISSUER_NAMED = "{name} (RUC {ruc})"
ISSUER_RUC = "RUC {ruc}"
#: What BR-E04_fix calls each amount it corrected, with its new value (D264).
RESEND_FIX_LABELS = {
    "base": "la base",
    "igv": "el IGV",
    "icbper": "el ICBPER",
    "service_charge": "el servicio",
    "discounts": "los descuentos",
}
#: One corrected amount in BR-E04_fix's ``{changes}``.
RESEND_FIX_ITEM = "{label}: S/ {value}"


#: How BR-E01 shows a total it read (D188).
AMOUNT_SHOWN = "S/ {total}"

#: ``{tipo_desc}`` in the summary, per SUNAT document type.
TIPO_DESC: dict[str, str] = {
    "01": "Factura",
    "03": "Boleta",
    "07": "Nota de crédito",
    "08": "Nota de débito",
}
#: ``{accepted_desc}`` words for BR-R08, per document type.
TIPO_PLURAL_DESC: dict[str, str] = {
    "01": "facturas",
    "03": "boletas",
    "07": "notas de crédito",
    "08": "notas de débito",
}
#: ``{tipo_desc}`` for a type outside :data:`TIPO_DESC` (BR-E05).
_OTHER_TIPO_DESC = "otro tipo de documento (código {tipo})"

#: ``{fields_desc}`` names, per field.
FIELD_DESC: dict[str, str] = {
    "ruc_emisor": "RUC del emisor",
    "tipo": "tipo de comprobante",
    "serie": "serie",
    "numero": "número",
    "fecha_emision": "fecha",
    "total": "total",
    "igv": "IGV",
    "base": "base imponible",
    "service_charge": "recargo al consumo",
    "icbper": "ICBPER",
    "discounts": "descuentos",
    "tipo_doc_adq": "tipo de documento del cliente",
    "num_doc_adq": "documento del cliente",
}

#: SUNAT's buyer document type for a RUC (catálogo 06).
RUC_DOC = "6"
#: ``{buyer_desc}`` per SUNAT buyer document type (catálogo 06: 6 = RUC, 1 = DNI).
BUYER_DESC: dict[str, str] = {
    RUC_DOC: "del RUC {num}",
    "1": "del DNI {num}",
}
_OTHER_BUYER_DESC = "del documento {num}"
_NO_BUYER_DESC = "de ningún cliente (boleta sin datos)"
#: A factura always names its buyer, so one without a buyer is a buyer OCR could not read (D213).
_FACTURA_TIPO = "01"
_UNREAD_BUYER_DESC = "de un cliente que no pude leer"


def tipo_phrase(tipo: str) -> str:
    """Return ``{tipo_desc}`` for a sentence, as in BR-R08 and BR-E05 ("una boleta").

    Every supported type is a feminine noun, so the article is always "una".
    """
    desc = TIPO_DESC.get(tipo)
    return _OTHER_TIPO_DESC.format(tipo=tipo) if desc is None else f"una {desc.lower()}"


def tipos_desc(tipos: Sequence[str]) -> str:
    """Return BR-R08's ``{accepted_desc}``: "facturas", "facturas y boletas"."""
    return _join_es([TIPO_PLURAL_DESC.get(tipo, tipo) for tipo in tipos])


def fields_desc(names: Sequence[str]) -> str:
    """Return ``{fields_desc}``: the fields' es-PE names, comma separated."""
    return ", ".join(FIELD_DESC.get(name, name) for name in names)


def fields_values_desc(pairs: Sequence[tuple[str, str | None]]) -> str:
    """Return ``{fields_values_desc}``: each field's name and shown value, ``?`` when missing (D215)."""
    return ", ".join(
        f"{FIELD_DESC.get(name, name)} {'?' if value is None else value}" for name, value in pairs
    )


def buyer_desc(tipo: str, tipo_doc: str, num_doc: str, name: str | None = None) -> str:
    """Return ``{buyer_desc}`` for BR-R03 and BR-R07; a factura with no buyer was misread (D213).

    ``name`` is the razón social the padrón gives the buyer's RUC; it follows a RUC only, and a blank
    one is left out (BR-R03, BR-R07).
    """
    if not num_doc:
        return _UNREAD_BUYER_DESC if tipo == _FACTURA_TIPO else _NO_BUYER_DESC
    template = BUYER_DESC.get(tipo_doc, _OTHER_BUYER_DESC)
    described = template.format(num=num_doc)
    if tipo_doc == RUC_DOC and name and name.strip():
        return f"{described} ({name.strip()})"
    return described


# --- Fetch texts (docs/archive/plan-mvp-fetch.md step 14) ------------------------------------------
# These are not spec 06 rows, so they stay outside MESSAGES and the parity test does not
# see them. The copy is pending the owner's review.

#: Status line while a portal has not published the invoice yet (D65).
FETCH_WAITING = "⏳ Comprobante #{id}: esperando al portal. Lo vuelvo a buscar más tarde."
#: One BR-F07 bullet for a fetcher whose last reason has no BR-F text of its own.
FETCH_NOT_FOUND_LINE = "• {fetcher}: no encontré el comprobante"
#: BR-F07 bullet: the store has no known portal to fetch from (S7.4).
FETCH_NO_PORTAL_LINE = "• Portal del comercio: no lo conozco"
#: BR-F07 and BR-F13 bullet: the issuer has an approved taught link no fetcher reads yet (D208). A link
#: whose probe says only a person can use it reads as BR-F04's bullet instead (D270).
FETCH_TAUGHT_PORTAL_LINE = "• Portal del comercio: me lo enseñaste, pero todavía no sé consultarlo"
#: BR-F07 bullet: the store's portal is configured but not implemented yet (S7.4).
FETCH_PORTAL_TODO_LINE = "• Portal {portal}: todavía no sé consultarlo"
#: BR-F07 bullet: the fetcher failed for a technical reason or a timeout (S7.4).
FETCH_TECHNICAL_LINE = "• {fetcher}: falló por un error técnico"
#: BR-F07 bullet: Perunio failed after the request left, so the download may have been charged.
FETCH_PERUNIO_UNCONFIRMED_LINE = "• Perunio: falló por un error técnico y puede que lo hayan cobrado"
#: BR-F07 bullet: the mailbox needs a new sign-in, which the owner was already told (S7.4).
FETCH_AUTH_LINE = "• Correo: el buzón necesita reconectarse; ya avisé al administrador"
#: BR-F13's heading over the fetcher bullets already tried (D189).
SEARCHED_HEADER = "Ya busqué:"
#: BR-F11's ``{comercio}`` when the store directory does not know the issuer (BR-F07).
STORE_FALLBACK = "el comercio"
#: BR-F07's ``{portal}`` when the store has no portal to name (BR-F07).
STORE_FALLBACK_OF = "del comercio"
#: BR-F07's ``{portal}`` for a known store: its comercio, never the portal's host (D208).
STORE_OF = "de {comercio}"
#: es-PE names of the fetchers, used in BR-F07's and BR-F13's bullets.
FETCHER_DESC: dict[str, str] = {
    "qr_url": "Enlace del QR",
    "qr_link": "Página del QR",
    "portal_registry": "Portal del comercio",
    "sunat_sol": "SUNAT",
    "email_inbox": "Correo",
    "perunio": "Perunio",
}
#: es-PE names of the required document kinds, used in BR-F07's ``{manual_docs_desc}``.
DOC_DESC: dict[str, str] = {"pdf": "el PDF", "xml": "el XML"}
#: BR-F13's ``{mailbox_desc}`` per inbox provider (BR-F13, D190).
MAILBOX_DESC: dict[str, str] = {"gmail": "tu Gmail", "graph": "tu Outlook"}
#: Reply to an uploaded XML that is unsafe or invalid (BR-F09, D101).
UPLOAD_XML_INVALID = "El XML que enviaste no es válido; no lo guardé."
#: Reply to an uploaded XML that is not the invoice it was sent for (BR-F06, D101).
UPLOAD_XML_MISMATCH = "El XML que enviaste no corresponde a {serie}-{numero}; no lo guardé."


#: es-PE names of the document types a key can name, for BR-K01 and BR-K03 (R-S9).
TIPO_NAME: dict[str, str] = {
    "01": "la factura",
    "03": "la boleta",
    "07": "la nota de crédito",
    "08": "la nota de débito",
}
#: BR-K02's ``{reason}`` for a RUC of the wrong length and for a wrong check digit (R-S8).
KEY_RUC_LENGTH = "tiene {n} dígitos; debe tener 11"
KEY_RUC_CHECK = "el dígito verificador no cuadra"
#: BR-K04's ``{until}``: the retry's last time today or tomorrow, as ``HH:MM``.
UNTIL_TODAY = "hoy a las {hhmm}"
UNTIL_TOMORROW = "mañana a las {hhmm}"
#: BR-K05's ``{tried}`` bullets (copy pending review, like BR-F07's).
KEY_NOT_DOWNLOADABLE_LINE = "• Perunio: SUNAT no deja descargar este comprobante"
KEY_DOWNLOADS_OFF_LINE = "• Perunio: la descarga por clave no está activada"
KEY_GAVE_UP_LINE = "• Perunio: no respondió hasta {until}"
KEY_MAY_HAVE_BILLED_LINE = "• Perunio: falló a medio camino; no lo reintento solo para no pagar dos veces"
KEY_BLOCKED_LINE = "• Perunio: parado; ya avisé al administrador"
KEY_BAD_PDF_LINE = "• Perunio: el PDF que devolvió no sirve"
#: BR-F07's bullet for a fetcher whose provider is blocked (R-S13).
FETCH_BLOCKED_LINE = "• {fetcher}: parado; ya avisé al administrador"
#: Summary name of the PDF Perunio returns (R-S14).
OFFICIAL_PDF_DESC = "PDF oficial (Perunio)"
#: The Perunio admin notices' buttons (BR-F25, BR-F26, BR-F27).
BUTTON_RECHARGED = "✅ Ya recargué"
BUTTON_PROBE = "🔁 Probar"


def fetcher_desc(name: str) -> str:
    """Return the es-PE name of a fetcher for BR-F07's bullets."""
    return FETCHER_DESC.get(name, name)


def _join_es(words: Sequence[str]) -> str:
    """Join words as "a", "a y b" or "a, b y c"."""
    if len(words) < 2:
        return "".join(words)
    return f"{', '.join(words[:-1])} y {words[-1]}"


def docs_desc(kinds: Sequence[str]) -> str:
    """Return BR-F07's ``{manual_docs_desc}``: "el PDF", "el PDF y el XML"."""
    return _join_es([DOC_DESC.get(kind, kind) for kind in kinds])


#: BR-D07's ``{modes_desc}`` per mail mode (R-7.7).
MAIL_MODE_DESC: dict[str, str] = {"dry_run": "borrador .eml"}
#: The [Ya lo envié] button's label (R-8.1).
#: The BR-D14 button that starts a new receipt from the PDF (D263).
BUTTON_OTHER_RECEIPT = "Es otro comprobante"
BUTTON_SENT = "Ya lo envié"
#: BR-D13's [No llegó] button (R-7.8).
BUTTON_NOT_ARRIVED = "No llegó"
#: BR-D11's three buttons (R-7.8, D109).
BUTTON_VIA_LAPTOP = "Por la laptop"
BUTTON_SELF_SEND = "Lo envío yo"
BUTTON_ARRIVED = "Ya llegó"
#: BR-D19's two buttons: send the reviewed mail, or hold it (D194).
BUTTON_SEND = "Enviar"
BUTTON_HOLD = "Cancelar"
#: BR-D19's ``{cc_line}`` when the mail has copies; empty otherwise (D194).
REVIEW_CC_LINE = "CC: {cc}\n"
#: The titles of a message's links: Telegram's URL buttons, the text line elsewhere (D194).
LINK_TITLE_FOLDER = "📂 Abrir carpeta"
LINK_TITLE_ROW = "📄 Abrir fila"
#: The link BR-F07 and BR-F13 offer to a portal the bot cannot query (D208).
LINK_OPEN_PORTAL = "🔗 Abrir el portal"
#: BR-D06's two reply buttons (R-7.13).
BUTTON_CONTINUE = "Continuar"
BUTTON_CANCEL = "Cancelar"
# Same words as the kernel's K-116; capture cannot import the kernel.
BUTTON_BACK = "Volver"
#: "Después" leaves a question open for later (R-K46).
BUTTON_LATER = "Después"
#: BR-S10 and BR-E03: the sender confirms the routed summary (D126).
BUTTON_CONFIRM = "Confirmar"
#: The [Editar] button of a question that waits: BR-E01 and the confirmation (R-3.4, D126).
BUTTON_EDIT = "Editar"
#: The summary's correction buttons while the invoice goes on: same actions as [Editar]
#: and [Cancelar], worded so nothing reads as pending (D188).
BUTTON_FIX = "✏️ Corregir"
BUTTON_FIX_BUYER = "Corregir cliente"
#: A summary or picker button that asks one field alone (BR-E09, D215); ``{field}`` is its FIELD_DESC.
#: Not a spec 06 row, so it stays outside MESSAGES; the copy is pending the owner's review.
BUTTON_ASK = "✏️ {field}"
#: ``{field}`` is one of these instead where its FIELD_DESC would be cut in a button.
BUTTON_ASK_NAME = {"tipo": "tipo", "num_doc_adq": "cliente"}
BUTTON_VOID = "✖️ Anular"
#: BR-F07's button that asks Perunio for the missing XML (BR-F32, D261).
BUTTON_PERUNIO = "🔎 Probar con Perunio"
#: BR-F07's line when Perunio's last try failed unconfirmed: one more press, said to cost again (R-S5).
PERUNIO_RETRY_LINE = (
    "Puedo pedirlo de nuevo a Perunio, pero el primer intento puede haberse cobrado y este usa otro crédito."
)
#: BR-F32's extra line when the press ended the receipt's mailbox looks BR-F13 promised (R-S5).
PERUNIO_MAIL_STOPPED_LINE = "Dejo de revisar tu correo por este recibo."
#: BR-F07's extra line when the sender may choose Perunio (D261).
PERUNIO_OFFER_LINE = "También puedo pedir el XML a Perunio (usa un crédito)."
#: The [Ver #{id}] button that answers like ``/estado {id}`` (D188).
BUTTON_STATUS = "Ver #{id}"
#: BR-D24's button on a final message: the kept documents, sent to the chat (D206).
BUTTON_DOCS = "📎 Ver documentos"
#: BR-D26's link button: the bounced mail's draft in Outlook (D207).
BUTTON_OPEN_DRAFT = "✉️ Abrir borrador"
#: BR-R04's [Sí] and [Cambiar] buttons (S4.4).
BUTTON_YES = "Sí"
#: The [No] button that closes a BR-P01 or BR-P02 payment proposal (R-7.12).
BUTTON_NO = "No"
BUTTON_CHANGE = "Cambiar"
#: BR-F13's two offered actions and BR-F14's [No sé] answer (D189).
BUTTON_SEND_PDF = "📎 Te envío el PDF"
BUTTON_TEACH_PORTAL = "🔗 Enseñar el portal"
BUTTON_DONT_KNOW = "No sé"
#: BR-F14's [Sí] on a guessed or echoed portal URL, and BR-F02's way to type one (D191).
BUTTON_THIS_ONE = "✅ Sí, es este"
BUTTON_WRITE_PORTAL = "✏️ Lo escribo"
#: BR-S06's two owner buttons (D118).
BUTTON_APPROVE = "Aprobar"
BUTTON_REJECT = "Rechazar"
#: Command buttons that carry a typed command as their id (D190).
BUTTON_RETRY = "🔄 Reintentar"
BUTTON_PENDING = "📋 Pendientes"
BUTTON_MY_INVOICES = "📋 Mis comprobantes"
#: The list message's button label when more than three choices need buttons (BR-R03, BR-R09).
LIST_BUTTON = "Elegir"
#: Reply after the sender cancels the BR-D06 invoice with [Cancelar] (R-7.13).
#: Not a spec 06 row, so it stays outside MESSAGES; the copy is pending the owner's review.
CANCELLED_BY_USER = "🚫 Cancelado: no registraré el comprobante #{id}."
#: One-line confirmation after a chat motivo= / descripcion= override (R-7.4, D70).
#: Not a spec 06 row, so it stays outside MESSAGES; the copy is pending the owner's review.
OVERRIDES_SAVED = "📝 Anotado en el comprobante #{id}."
#: The general reply when an edit line cannot be understood (R-3.5, D97).
#: Not a spec 06 row, so it stays outside MESSAGES; the copy is pending the owner's review.
EDIT_INVALID = (
    "No entendí «{line}». Escribe cada cambio así: campo=valor, por ejemplo total=45.50. "
    "Puedes cambiar ruc, serie, numero, fecha, total y cliente."
)
#: The reply when an edit arrives in a state that no longer accepts one (R-3.5, D97).
#: Not a spec 06 row, so it stays outside MESSAGES; the copy is pending the owner's review.
EDIT_LATE = "El comprobante #{id} ya está {state_desc}; ya no puedo cambiar sus datos."
#: What [✏️ Corregir] sends: a button per field the sender can fix, the doubtful ones first (D215).
#: Not a spec 06 row, so it stays outside MESSAGES; the copy is pending the owner's review.
FIELD_PICK = "✏️ Comprobante #{id}: ¿qué dato corrijo?"
#: The first line of the command list (R-10.1).
#: Not a spec 06 row, so it stays outside MESSAGES; the copy is pending the owner's review.
HELP_HEADER = "Envíame la foto de un comprobante y yo me encargo. También entiendo:"
#: ``/ayuda``'s own line in the command list (R-10.1).
#: Not a spec 06 row, so it stays outside MESSAGES; the copy is pending the owner's review.
HELP_AYUDA = "/ayuda: esta lista"
#: ``/estado``'s own line in the command list (S4.9).
#: Not a spec 06 row, so it stays outside MESSAGES; the copy is pending the owner's review.
HELP_ESTADO = "/estado 12: cómo va el comprobante #12"
#: ``/cancelar``'s own line in the command list (S4.9).
#: Not a spec 06 row, so it stays outside MESSAGES; the copy is pending the owner's review.
HELP_CANCELAR = "/cancelar 12: cancela el comprobante #12"
#: ``/reprocesar``'s own line in the command list (S4.9).
#: Not a spec 06 row, so it stays outside MESSAGES; the copy is pending the owner's review.
HELP_REPROCESAR = "/reprocesar 12: reintenta el comprobante #12 si falló"
#: ``/perunio``'s own line in the command list (BR-F32).
HELP_PERUNIO = "/perunio 12: pide a Perunio el XML del comprobante #12 que no encontré"
#: ``/revisar``'s own line in the command list (D194).
HELP_REVISAR = "/revisar 12: muestra el correo preparado del comprobante #12 para enviarlo"
#: ``/pendientes``'s own line in the command list (S4.9).
#: Not a spec 06 row, so it stays outside MESSAGES; the copy is pending the owner's review.
HELP_PENDIENTES = "/pendientes: lo que espera tu respuesta"
#: ``/pagado``'s own line in the command list (R-7.12).
#: Not a spec 06 row, so it stays outside MESSAGES; the copy is pending the owner's review.
HELP_PAGADO = "/pagado dd/mm monto, o /pagado dd/mm #12 #14: registra un reembolso recibido"
#: ``/portal``'s own line in the command list (R-11.4).
HELP_PORTAL = "/portal 20100000001 https://…: propone el portal de descarga de ese RUC"
#: ``/gaps``'s own line in the command list, shown to admins only (S8.9, D139).
HELP_GAPS = "/gaps: brechas de configuración abiertas"
#: ``/gap``'s own line in the command list, shown to admins only (S8.9, D139).
HELP_GAP = "/gap ignorar <id>: deja de avisar de esa brecha"
#: ``/reiniciar``'s own line in the command list, shown to admins only (D229, R-10.1).
HELP_RESET = "/reiniciar: borra todos los comprobantes y empieza de cero"
#: ``/salud``'s own line in the command list, shown to admins only (R-9.14).
HELP_SALUD = "/salud: tareas de fondo que se reinician o fallan seguido"
#: What ``/salud`` answers when no background task keeps restarting or failing.
SALUD_OK = "Ninguna tarea de fondo se reinicia ni falla seguido."
#: What ``/salud`` answers when some keep restarting; ``{tasks}`` is their names.
SALUD_LOOPING = "Se reinician sin parar: {tasks}. Revisa el diario del servidor."
#: What ``/salud`` answers when some keep failing; ``{tasks}`` is their names.
SALUD_FAILING = "Fallan varias veces seguidas: {tasks}. Revisa el diario del servidor."
#: ``/reiniciar`` when the bot has no reset wired (D229).
RESET_UNAVAILABLE = "No puedo reiniciar desde aquí."
#: ``/reiniciar`` with no argument: what would go and how to confirm; ``{count}`` is the invoice count (D229).
RESET_PREVIEW = (
    "Voy a borrar los {count} comprobantes, con sus carpetas y archivos de OneDrive. "
    "Las tiendas, los portales y los usuarios se quedan. No se puede deshacer.\n"
    "Si estás seguro, envía /reiniciar BORRAR"
)
#: ``/reiniciar BORRAR`` once the reset is running in the background (D229).
RESET_STARTED = "Listo, empiezo a borrar. Te aviso cuando termine."
#: The reset finished; ``{count}`` is the number of invoices deleted (D229).
RESET_DONE = "Reinicio terminado: borré {count} comprobantes."
#: A reset or a job is already running, so the reset is refused (D229).
RESET_BUSY = "Ahora no puedo reiniciar: hay trabajo en curso. Inténtalo de nuevo en un minuto."
#: The reset finished but some OneDrive folders stayed; ``{failed}`` lists them (D229).
RESET_PARTIAL = (
    "Reinicio terminado, pero no pude borrar estas carpetas de OneDrive; bórralas a mano: {failed}"
)
#: Appended to ``RESET_PARTIAL`` when more folders failed than it lists; ``{more}`` counts them (D229).
RESET_PARTIAL_MORE = " y {more} más"
#: ``/gaps`` with no open gap (S8.9, D139).
GAPS_EMPTY = "No hay brechas abiertas."
#: The first line of the ``/gaps`` answer (S8.9, D139).
GAPS_HEADER = "Brechas abiertas:"
#: The last line of ``/gaps`` when more gaps are open than it lists (S8.9, D139).
GAPS_TRUNCATED = "…"
#: One ``/gaps`` line per gap; ``{issue}`` is ``GAPS_ISSUE`` or empty (S8.9, D139).
GAPS_LINE = "{fingerprint} · {kind} · {subject} · {count}×{issue}"
#: The issue part of a ``GAPS_LINE`` (S8.9, D139).
GAPS_ISSUE = " · {issue_url}"
#: ``/gap ignorar`` on a gap it silenced (S8.9, D139).
GAP_IGNORED = "Listo, ignoro la brecha {fingerprint}."
#: ``/gap ignorar`` on an unknown or already ignored gap (S8.9, D139).
GAP_UNKNOWN = "No encuentro la brecha {fingerprint}."
#: One BR-P02 set line in the body, numbered from 1 (R-7.12, D107).
PAYMENT_SET_LINE = "Opción {n}: {fecha_min}…, {count} facturas: {ids}"
#: BR-P02's short button title for one matching set, numbered from 1 (R-7.12, D107).
BUTTON_OPTION = "Opción {n}"
#: One invoice line of BR-P03's pending list (R-7.12, BR-P03).
PAYMENT_LINE = "#{id} · {fecha} · S/ {monto}"
#: BR-P03 for the ``#id`` form when a named invoice is not pending: the list, no amount (R-7.12).
PAYMENT_IDS_NOT_PENDING = (
    "Alguna de esas facturas no está pendiente de pago. Pendientes de pago:\n"
    "{invoice_lines}\n"
    "Indícalas así: /pagado {fecha} #12 #14"
)
#: ``/pendientes``'s answer when nothing waits on the sender (S4.8, S4.9).
#: Not a spec 06 row, so it stays outside MESSAGES; the copy is pending the owner's review.
PENDING_NONE = "No tienes comprobantes pendientes."
#: The first line of ``/pendientes``'s list (S4.8).
#: Not a spec 06 row, so it stays outside MESSAGES; the copy is pending the owner's review.
PENDING_HEADER = "Esto espera algo de ti:"
#: Added under ``/pendientes`` when a receipt waits for its files: the two ways out (D263).
PENDING_FILES_HINT = (
    "Los que esperan sus archivos: envía el archivo respondiendo a la foto del comprobante, "
    "o cancélalo con /cancelar y su número."
)
#: One waiting invoice in ``/pendientes``'s list (S4.8, S4.9).
#: Not a spec 06 row, so it stays outside MESSAGES; the copy is pending the owner's review.
PENDING_LINE = "#{id} · {issuer} · {total} · {state_desc}"
#: ``{issuer}`` for an invoice whose razón social is not read yet (S4.8).
#: Not a spec 06 row, so it stays outside MESSAGES; the copy is pending the owner's review.
PENDING_NO_ISSUER = "emisor sin leer"
#: ``{issuer}`` for an EXTRACT_FAILED invoice: the required fields it lacks (D188).
#: Not a spec 06 row, so it stays outside MESSAGES; the copy is pending the owner's review.
PENDING_MISSING = "faltan: {fields_desc}"
#: One prepared batch in ``/pendientes``'s list (S11.4).
#: Not a spec 06 row, so it stays outside MESSAGES; the copy is pending the owner's review.
PENDING_BATCH_LINE = "#{id} · {issuer} · el correo está listo desde el {prepared_at:%d/%m}; falta enviarlo"
#: One invoice whose batch mail bounced, in ``/pendientes``'s list (D225).
#: Not a spec 06 row, so it stays outside MESSAGES; the copy is pending the owner's review.
PENDING_BOUNCED_LINE = "#{id} · {issuer} · el correo rebotó; reenvíalo y toca [Ya lo envié]"
#: The last line of ``/pendientes`` when more invoices matched than it lists (S11.4).
#: Not a spec 06 row, so it stays outside MESSAGES; the copy is pending the owner's review.
PENDING_MORE = "…y {count} más."
#: The line after the newest invoices when ``/estado`` has no id (D188, D189).
#: Not a spec 06 row, so it stays outside MESSAGES; the copy is pending the owner's review.
ESTADO_HINT = "Para ver uno: /estado {id}"
#: ``/estado`` with no id when the sender has no invoices (D188).
#: Not a spec 06 row, so it stays outside MESSAGES; the copy is pending the owner's review.
ESTADO_NONE = "Aún no tengo comprobantes tuyos."
#: The first line of ``/estado``'s answer (S4.9).
#: Not a spec 06 row, so it stays outside MESSAGES; the copy is pending the owner's review.
STATUS = "El comprobante #{id} está {state_desc}."
#: The second line of ``/estado``'s answer, with the last stored question text (S4.9, D189).
#: Not a spec 06 row, so it stays outside MESSAGES; the copy is pending the owner's review.
STATUS_RULE = "Último aviso: {text}"
#: The answer when a command that needs an invoice id is sent without one (R-10.1).
#: Not a spec 06 row, so it stays outside MESSAGES; the copy is pending the owner's review.
COMMAND_NEEDS_ID = "Falta el número del comprobante. Por ejemplo: /{command} 12"
#: The line above the buttons a bare ``/cancelar`` or ``/reprocesar`` answers (S4.9, D189).
#: Not a spec 06 row, so it stays outside MESSAGES; the copy is pending the owner's review.
COMMAND_PICK = "¿Cuál quieres {verb}?"
#: The answer when a bare ``/cancelar`` or ``/reprocesar`` has nothing to list (S4.9, D189).
#: Not a spec 06 row, so it stays outside MESSAGES; the copy is pending the owner's review.
COMMAND_PICK_NONE = "No tienes comprobantes que pueda {verb}."
#: A pick button's title when the invoice has its serie and numero (S4.9, D189).
#: Not a spec 06 row, so it stays outside MESSAGES; the copy is pending the owner's review.
COMMAND_PICK_TITLE = "#{id} · {serie}-{numero}"
#: A pick button's title when serie or numero is missing or the long title is too long (S4.9, D189).
#: Not a spec 06 row, so it stays outside MESSAGES; the copy is pending the owner's review.
COMMAND_PICK_TITLE_SHORT = "#{id}"
#: ``/cancelar``'s answer when the invoice is past CANCELLABLE (S4.9, D96).
#: Not a spec 06 row, so it stays outside MESSAGES; the copy is pending the owner's review.
CANCEL_LATE = "El comprobante #{id} ya está {state_desc}; ya no se puede cancelar."
#: ``/reprocesar``'s answer when it requeued the invoice's step (S4.9, D96).
#: Not a spec 06 row, so it stays outside MESSAGES; the copy is pending the owner's review.
REPROCESS_STARTED = "Vuelvo a intentar el comprobante #{id}."
#: ``/revisar``'s answer when it sent a prepared batch back to deliver for review (D194).
#: Not a spec 06 row, so it stays outside MESSAGES, like REPROCESS_STARTED.
REVIEW_STARTED = "🔎 Preparo el correo del comprobante #{id} para que lo revises."
#: ``/reprocesar``'s answer when the invoice's state has no step to restart (S4.9, D96).
#: Not a spec 06 row, so it stays outside MESSAGES; the copy is pending the owner's review.
REPROCESS_NOT_ALLOWED = (
    "El comprobante #{id} está {state_desc}. /reprocesar solo sirve para comprobantes "
    "que fallaron o que esperan sus archivos."
)
#: /reprocesar's answer when the last fetch round is too recent (S4.9, D171).
REPROCESS_TOO_SOON = (
    "Hace poco busqué los archivos del comprobante #{id}. Vuelve a usar /reprocesar {id} en unos minutos."
)


def modes_desc(modes: Sequence[str]) -> str:
    """Return BR-D07's ``{modes_desc}``: the es-PE name of each mail mode (R-7.7)."""
    return _join_es([MAIL_MODE_DESC.get(mode, mode) for mode in modes])
