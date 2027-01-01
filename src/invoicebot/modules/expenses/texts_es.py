"""The expenses module's Spanish texts: its ``GA-`` catalog and its titles and pieces (R-K5, spec §4)."""

from invoicebot.kernel.registry import AREA_TITLES
from invoicebot.kernel.text_check import LABEL, MENU_DESCRIPTION, SUMMARY_LINE, VALUE_WORD
from invoicebot.kernel.texts import Catalog

EXPENSES = Catalog(
    "GA-",
    {
        "GA-001": "¿Qué hacemos?",
        "GA-002": (
            "Envíame la constancia de pago (foto o PDF). Si aún no pagas, escribe el nombre del proveedor."
        ),
        "GA-003": "Transferencia de {amount} a {payee}. ¿En qué categoría?",
        "GA-004": "No pude leer {field} en la constancia. Escribe el dato.",
        "GA-005": "¿De qué cuenta salió el pago?",
        "GA-748": "¿A qué cuenta llegó la devolución?",
        "GA-749": (
            "¿Cuánto cobró el banco por la {kind} {doc} de {issuer}? Si fue {total}, toca el botón. "
            "Si cobró más, con propina, escribe el monto: hasta {most}. "
            "Si lo pagó otro día, escribe el día, solo o con el monto."
        ),
        "GA-750": ("Ese monto no sirve. Escribe un monto de {total} a {most} o toca el botón del total."),
        "GA-751": (
            "Ese día no sirve. Escribe un día del {issued} a hoy, {today}, o toca el botón del total."
        ),
        # R-G79: the proof the owner mailed back in the thread of the invoice.
        "GA-752": (
            "Encontré la constancia de pago del gasto {number} en tu respuesta por correo "
            "y la guardé en {path}."
        ),
        "GA-753": (
            "En tu respuesta por correo del {sent} hay un archivo («{file}») que podría ser la constancia de "
            "pago del gasto {number}. Leí: {read}. {reason} ¿Es la constancia?"
        ),
        "GA-754": "Sí, es la constancia",
        "GA-755": "No es",
        "GA-756": "Listo, no la guardé.",
        "GA-757": 'No pude volver a abrir ese archivo del correo. Toca "Enviar constancia" y envíamelo.',
        "GA-758": "El gasto {number} ya tiene su constancia de pago.",
        "GA-759": 'No encontré en ese correo un recibo que pueda leer. Envíamelo por "Nuevo gasto".',
        "GA-760": "Ese correo trae una factura aún sin pagar, no un recibo. No la registré.",
        "GA-761": "Ese correo ya no está en la lista o su remitente no es de confianza. No registré nada.",
        "GA-762": "Listo, no registré el correo. Sigue en la lista.",
        "GA-763": (
            "Registré el recibo {receipt} de {vendor}: {amount} del {date}, cuenta {account}, "
            "categoría {category}. Es el gasto {number}."
        ),
        "GA-764": (
            "Llegó por correo un recibo de {vendor} y no lo registré solo: {reason}. "
            "Toca el botón para revisarlo."
        ),
        "GA-765": "Revisar el recibo",
        "GA-766": (
            "¿Anulo el gasto {number}? Revierto su pago en el libro, quito {address} de la lista de "
            "{vendor} y el correo no se registrará solo otra vez."
        ),
        "GA-767": "Ese gasto ya no se puede anular ni corregir desde aquí.",
        "GA-768": (
            "Anulé el gasto {number} y quité {address} de la lista de {vendor}. El correo no se "
            "registrará solo otra vez."
        ),
        "GA-769": (
            "¿Corrijo el gasto {number}? Lo anulo, revierto su pago en el libro y te pregunto otra vez "
            "los datos del recibo."
        ),
        "GA-770": "el correo está en dos proveedores",
        "GA-771": "es una factura aún sin pagar",
        "GA-772": "no pude leer todo el recibo",
        "GA-773": "nombra a otro proveedor o a ninguno",
        "GA-774": "la fecha no cuadra con el correo",
        "GA-775": "cambió la moneda",
        "GA-776": "ya tengo ese número registrado",
        "GA-777": "ese número ya está en el libro",
        "GA-778": "no tengo un recibo anterior confirmado",
        "GA-779": "el monto cambió mucho",
        "GA-780": "la cuenta o la categoría ya no sirven",
        "GA-781": "el mes del banco ya está cerrado",
        "GA-784": (
            "El pago del gasto {number} ya está en un estado de cuenta o en un mes cerrado: no lo anulo "
            "solo. Corrígelo a mano en el libro."
        ),
        "GA-785": "ya hay uno igual sin factura",
        "GA-786": "ese recibo ya se anuló antes",
        "GA-791": "el correo no venía dirigido a la empresa",
        "GA-787": "Anulé el gasto {number}. El correo no se registrará solo otra vez.",
        "GA-790": (
            "¿Es un recibo del exterior?\n{vendor}, recibo {number}\n{amount}, {date}\n"
            "Si el banco muestra otro monto u otra fecha, escribe el dato correcto.\n"
            "Al tocar Sí, desde ahora los recibos que lleguen de {address} se registran solos, sin "
            "preguntarte. No lo hagas con la dirección de una plataforma que manda recibos de otros "
            "vendedores."
        ),
        "GA-789": (
            "Anulé el gasto {number} y el correo volvió a la lista. Toca el botón para darme los datos "
            "del recibo."
        ),
        "GA-788": "Registré el recibo {receipt} de {vendor} como el gasto {number}.",
        "GA-782": "Sí, anular",
        "GA-783": "Sí, corregir",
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
        "GA-018": "Gastos con documentos pendientes: {n}\n{lines}",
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
        "GA-029": (
            'Encontré estos con "{text}". ¿Cuál es? '
            'Si no es ninguno, toca "Ninguno" para registrarlo o escribe otro nombre.'
        ),
        "GA-030": "Libro antiguo y libro nuevo: {state}",
        "GA-033": "Escribe el número del gasto o el nombre del proveedor.",
        "GA-034": "¿Cuál gasto?",
        "GA-035": "No hay gastos pendientes.",
        "GA-036": "No hay una cuenta activa en {currency}. Revisa el monto o sal con /gastos.",
        "GA-037": "{lines}",
        "GA-038": "No pude guardar la factura {doc} ahora. Vuelve a tocarla en un rato.",
        "GA-039": "{n} gastos sin documento.",
        "GA-040": "1 gasto sin documento.",
        "GA-101": "Nuevo gasto",
        "GA-102": "Pendientes ({n})",
        "GA-103": "Buscar gasto",
        "GA-104": "Salir",
        "GA-105": "Otra categoría",
        "GA-106": "Sin RUC",
        "GA-107": "Registrar pago",
        "GA-108": "Adjuntar",
        "GA-109": "Cambiar categoría",
        "GA-110": "Marcar sin factura",
        "GA-111": "Anular",
        "GA-112": "Volver",
        "GA-113": "Factura",
        "GA-114": "Guía",
        "GA-115": "Cotización",
        "GA-116": "Constancia de pago",
        "GA-117": "Otro documento",
        "GA-118": "Más",
        "GA-119": "Fila {n}",
        "GA-120": "Ver pendientes",
        "GA-121": "Ninguno",
        "GA-122": "Ver los {n}",
        "GA-501": "Gastos y libro de bancos",
        "GA-502": "{number} · {vendor} · falta {documents}",
        "GA-503": "y {n} más",
        "GA-504": "1 gasto con su fila",
        "GA-505": "{n} gastos con su fila",
        "GA-506": "✗ 1 gasto sin pago registrado",
        "GA-507": "✗ {n} gastos sin pago registrado",
        "GA-508": "✗ 1 pago sin carpeta",
        "GA-509": "✗ {n} pagos sin carpeta",
        "GA-510": "✗ 1 factura pendiente ({vendors})",
        "GA-511": "✗ {n} facturas pendientes ({vendors})",
        "GA-512": "{nn}: dos nombres ({names})",
        "GA-513": "{folder}: dice PENDIENTE y tiene PDF",
        "GA-514": "{number}: pagado más que la factura",
        "GA-515": "cierre de {month}",
        "GA-516": "sin pago: {name}",
        "GA-517": "pago sin carpeta: {concept}",
        "GA-518": "factura pendiente: {number} · {vendor}",
        "GA-714": "factura pendiente, con su foto y sin PDF: {number} · {vendor}",
        "GA-519": "el monto",
        "GA-520": "la fecha",
        "GA-521": "a quién se pagó",
        "GA-522": "el gasto {number}",
        "GA-523": "ninguno",
        "GA-524": "{payments} ({state})",
        "GA-525": "falta",
        "GA-526": "sin factura",
        "GA-527": "Falta: {documents}",
        "GA-528": "Anulado",
        "GA-529": "factura",
        "GA-530": "guía",
        "GA-531": "cotización",
        "GA-536": "Libro de gastos",
        "GA-537": "Primera fila libro",
        "GA-538": "Copia contadores",
        "GA-539": "Carpeta Facturas",
        "GA-543": "Nombre del efectivo",
        "GA-544": "Ese nombre ya es de un banco. Escribe otro.",
        "GA-545": "Hora revisión gastos",
        "GA-546": "Día revisión mensual",
        "GA-547": "Buscar factura: días",
        "GA-548": "Escribe los días, de 0 a 90.",
        "GA-540": "La copia de los contadores no puede estar en el mismo archivo que el libro.",
        "GA-541": "La primera fila es un número desde 7.",
        "GA-532": "Del correo (revisa quién lo envió):",
        "GA-533": "{doc}: {sender} «{subject}»",
        "GA-534": "remitente desconocido",
        "GA-535": "sin asunto",
        "GA-549": "coinciden en todos los bancos y monedas",
        "GA-550": "difieren en {pairs}",
        "GA-551": "Categorías embarque",
        "GA-552": "pagado {amount}",
        "GA-553": "pago parcial",
        "GA-554": "pagado",
        "GA-555": "pagado de más",
        "GA-556": "solo debe tener números",
        "GA-557": "tiene {length} dígitos; debe tener {needed}",
        "GA-558": "el dígito verificador no cuadra",
        "GA-559": "ITF desde (día 1)",
        "GA-560": "Escribe una fecha del día 1, de este mes o de uno posterior, como 01/01/2027.",
        "GA-561": ("{account} · {currency} · {month} {year}. Movimientos: {lines}. Coinciden: {matched}."),
        "GA-562": "ITF confirmado: 1 día.",
        "GA-563": "ITF confirmado: {days} días.",
        "GA-564": "Comisiones agregadas: {count} ({total}).",
        "GA-565": "Por preguntar: {left}.",
        "GA-566": "{account} · {currency} · {date}",
        "GA-567": "ITF: el libro dice {book}, el banco {bank}.",
        "GA-568": "Libro: {concept}, {book}. Banco: {description}, {bank}.",
        "GA-569": "Corregido: el libro tiene {amount}.",
        "GA-570": "Listo: el libro queda con {amount}.",
        "GA-571": "Esa pregunta ya no está abierta.",
        "GA-572": "No pude cambiar la fila. Toca el botón en un momento, o corrígela en la hoja.",
        "GA-573": "En el libro y no en el estado:",
        "GA-574": "· {date} · {direction} {amount} · {concept}",
        "GA-575": "… y {n} más.",
        "GA-576": "Esa fila ya no está en el libro: no cambié nada.",
        "GA-577": "entrada",
        "GA-578": "salida",
        "GA-579": "{account} · {currency} · {date} · {direction} {amount}",
        "GA-580": '"{description}"\n¿Qué es?',
        "GA-581": '"{description}"\nLa vez pasada: {answer}.',
        "GA-582": "Cambio de moneda",
        "GA-583": "Préstamo de socio",
        "GA-584": "Es un gasto",
        "GA-585": "Cobro de cliente",
        "GA-586": "Otro",
        "GA-587": "Después",
        "GA-588": "Otra cosa",
        "GA-589": "¿Entre tus cuentas?",
        "GA-590": "Sí",
        "GA-591": "No, con un tercero",
        "GA-592": "¿De qué socio?",
        "GA-593": "Escribe un nombre corto.",
        "GA-594": "Anotado en el libro: {concept}.",
        "GA-595": "Regístralo en /gastos; después lo reconozco.",
        "GA-596": "Regístralo como cobro en la venta; después lo reconozco.",
        "GA-597": "Queda pendiente. Lo encuentras en «Estados de cuenta».",
        "GA-598": "Movimientos pendientes ({n}):",
        "GA-599": '· {account} · {date} · {direction} {amount} · "{description}"',
        "GA-600": "cambio de moneda entre tus cuentas",
        "GA-601": "Queda para después. Los botones de arriba siguen sirviendo.",
        "GA-602": "Elige el mes a responder:",
        "GA-603": "No hay más movimientos de ese mes.",
        "GA-604": "Saltar",
        "GA-605": "Encontré filas del libro con el mismo monto:",
        "GA-606": "Ninguna",
        "GA-607": 'Listo: unida a "{concept}" ({date}).',
        "GA-608": "Deshacer",
        "GA-609": "Queda pendiente. Lo encuentras en «Estados de cuenta».",
        "GA-610": "Quité la unión. La línea sigue pendiente.",
        # R-G57 to R-G61: a captured company receipt.
        "GA-612": (
            "Llegó la {kind} {doc} de {issuer}: {total}, del {date}. "
            "Pago en {account} el {paid}: {amount}. ¿La registro en Gastos?"
        ),
        "GA-613": (
            "Llegó la {kind} {doc} de {issuer}: {total}, del {date}. "
            "Pago en {account} el {paid}: {amount}, con {tip} de propina. ¿Es así?"
        ),
        "GA-614": '¿Con qué nombre corto guardo a {issuer}? Escríbelo, o toca el botón para usar "{name}".',
        "GA-615": (
            "Llegó la {kind} {doc} de {issuer}: {total}, del {date}. "
            "No encuentro en el banco un pago que coincida. Si aparece, la registro. "
            "Si se pagó con otro monto o en otro día, elige el pago. Si fue en efectivo, toca el botón."
        ),
        "GA-616": (
            "Llegó la {kind} {doc} de {issuer}: {total}. Si es del gasto {number}, adjúntala ahí. "
            "Mientras ese gasto espere su {kind}, no abro otro de ese proveedor por este monto."
        ),
        "GA-617": (
            "Registré la {kind} {doc} de {vendor} en {path}. Pago: {account} el {paid}: {amount}. "
            "Fila {row} del libro: {concept}."
        ),
        "GA-618": (
            "Registré el gasto de {vendor} en {path}. Pago: {account} el {paid}: {amount}. "
            "Fila {row} del libro: {concept}. La factura quedó sin adjuntar: adjúntala desde el gasto."
        ),
        "GA-619": (
            "SUNAT no reconoce el RUC de {issuer}. "
            "Regístralo con /gastos y, cuando te pida el RUC, toca «Sin RUC»."
        ),
        "GA-620": "Sí, con propina",
        "GA-621": "Usar ese nombre",
        "GA-622": "No es ese pago",
        "GA-623": (
            "Llegó la {kind} {doc} de {issuer}: {total}, del {date}. "
            "Si se pagó por el banco, la registro cuando llegue el estado de cuenta de esos días. "
            "Si la pagaste en efectivo, toca el botón."
        ),
        "GA-624": "Entendido: ese pago no es de la {kind} {doc}. Si aparece otro que coincida, te pregunto.",
        "GA-625": (
            "Ese pago ya no está libre: no registré la {kind} {doc}. "
            "Si aparece otro que coincida, te pregunto."
        ),
        "GA-626": "La {kind} {doc} ya está en Gastos: no la registré otra vez.",
        "GA-627": (
            "Llegó la {kind} {doc} de {issuer}: {total}, del {date}. "
            "El libro ya tiene una fila de {amount} del {paid} (fila {row}), así que no la registré. "
            "Si esa fila es de otro gasto y esta se pagó en efectivo, toca el botón."
        ),
        # R-G62: a receipt paid in cash. R-G63: the expense that already waits for its invoice.
        "GA-628": "Fue en efectivo",
        "GA-629": "Efectivo en soles",
        "GA-630": "Efectivo en dólares",
        "GA-631": (
            "Llegó la {kind} {doc} de {issuer}: {total}. "
            "El gasto {number} de ese proveedor espera su comprobante (pagado: {paid}). ¿Es de ese gasto?"
        ),
        "GA-632": "Sí, adjuntarla",
        "GA-633": "No, es otro gasto",
        "GA-634": "Entendido: la {kind} {doc} no es del gasto {number}. Busco su pago en el banco.",
        "GA-635": (
            "No adjunté la {kind} {doc} al gasto {number}. "
            "Si ese gasto todavía espera su comprobante, vuelve a tocar el botón en un rato."
        ),
        # R-G64: several payments that fit. R-G65: a payment picked by hand. R-G66: the tip afterwards.
        "GA-636": (
            "Llegó la {kind} {doc} de {issuer}: {total}, del {date}. "
            "En el banco hay {count} pagos que coinciden. Toca el que la pagó."
        ),
        "GA-637": (
            "Llegó la {kind} {doc} de {issuer}: {total}, del {date}. "
            "En el banco hay {count} pagos de ese día por un poco más. "
            "Toca el que la pagó: la diferencia queda como propina."
        ),
        "GA-638": "Ninguno de esos",
        "GA-639": "Elegir el pago",
        "GA-640": (
            "Pagos del banco sin registrar entre el {first} y el {last}. "
            "Toca el que pagó la {kind} {doc} ({total})."
        ),
        "GA-641": (
            "En los estados de cuenta que tengo no hay pagos sin registrar entre el {first} y el {last}."
        ),
        "GA-642": (
            "La {kind} {doc} es de {total}, del {date}. "
            "El pago que elegiste es de {amount}, del {paid}, en {account}. "
            "No coinciden. ¿La registro con ese pago?"
        ),
        "GA-643": (
            "El gasto {number} tiene pagado {paid} y su {kind} {doc} es de {total}. "
            "Si los {over} de más son propina, toca el botón."
        ),
        "GA-644": "Es propina",
        "GA-645": "Listo: el gasto {number} queda con {tip} de propina.",
        "GA-646": (
            "Entendido: ninguno de esos pagos es de la {kind} {doc}. "
            "Si aparece otro que coincida, te pregunto."
        ),
        "GA-647": (
            "Llegó la {kind} {doc} de {issuer}: {total}, del {date}. "
            "No encuentro en el banco un pago que coincida. Si aparece, la registro. "
            "Si fue en efectivo, toca el botón."
        ),
        "GA-648": "Pagos en otra moneda",
        "GA-649": (
            "Pagos del banco sin registrar en otra moneda, entre el {first} y el {last}. "
            "Toca el que pagó la {kind} {doc} ({total})."
        ),
        "GA-650": (
            "En los estados de cuenta que tengo no hay pagos sin registrar en otra moneda "
            "entre el {first} y el {last}."
        ),
        "GA-651": (
            "La {kind} {doc} es de {total}, del {date}. "
            "El pago que elegiste es de {amount}, del {paid}, en {account}: "
            "otra moneda, a un cambio de {rate} soles por dólar. ¿La registro con ese pago?"
        ),
        "GA-652": (
            "Registré la {kind} {doc} de {vendor}, de {total}, en {path}. "
            "Pago: {account} el {paid}: {amount}. Fila {row} del libro: {concept}."
        ),
        "GA-653": "No es un gasto",
        "GA-654": (
            "Entendido: la {kind} {doc} de {issuer} no es un gasto de la empresa. "
            "No la registro ni pregunto más por ella. Si lo es, regístrala con /gastos."
        ),
        "GA-655": (
            "Entendido: la {kind} {doc} de {issuer} no es un gasto de la empresa. "
            "No la registro ni pregunto más por ella. Si lo es, regístrala con /gastos. "
            "Si ningún comprobante de {issuer} es un gasto, toca el botón."
        ),
        "GA-656": "Ninguno es un gasto",
        "GA-657": (
            "Listo: no registro ni pregunto por los comprobantes de {issuer}, "
            "tampoco por los que esperaban. Si alguno es un gasto, regístralo con /gastos."
        ),
        "GA-658": (
            "Listo: vuelvo a preguntar por los comprobantes de {issuer} que lleguen. "
            "Los que dejé de lado siguen así: si alguno es un gasto, regístralo con /gastos."
        ),
        "GA-659": (
            'Voy a guardar a {issuer} como "{name}". Si está bien, toca "Sí, guardar". '
            "Si no, escribe otro nombre."
        ),
        "GA-660": "Sí, guardar",
        "GA-661": "¿En qué categoría registro la {kind} {doc} de {issuer}? Elige una.",
        "GA-662": "Abrir carpeta",
        "GA-663": "Abrir libro",
        # R-G69 (E-D863): the proof of a captured payment, never required.
        "GA-664": (
            "Si tienes la constancia de pago del gasto {number} (el voucher o la captura), "
            "toca el botón y envíamela. "
            "No es obligatoria: el gasto ya quedó registrado y puedes mandarla después."
        ),
        "GA-665": "Enviar constancia",
        "GA-666": "constancia de pago",
        # R-G70 to R-G73 (E-D866 to E-D868): documents for a hand-typed book row.
        "GA-667": "Filas pendientes del libro ({n}):",
        "GA-668": (
            "No sé a qué proveedor es esta fila. Escríbeme su nombre (o su RUC) y lo busco o lo registro. "
            "Aún no cambié nada."
        ),
        "GA-669": '{folder_note} Mándame la factura (PDF), o toca "Sin factura".',
        "GA-670": "Encontré estas facturas en la carpeta {folder}. ¿Cuál es?",
        "GA-671": "La factura {doc} suma {total} y la fila dice {amount}. No la archivé.",
        "GA-672": "Factura {doc} archivada. La fila ahora dice: {concept}",
        "GA-673": "No hay filas pendientes en el libro.",
        "GA-674": "Esa fila ya no está pendiente o cambió. Elige otra.",
        "GA-675": "La carpeta ya existía: {folder}. Conserva su nombre.",
        "GA-676": "No había carpeta: la crearé yo al guardar el primer archivo, {folder}.",
        "GA-677": "Ese número de carpeta ya es de otro gasto del mes. No cambié nada.",
        "GA-678": "Elige la segunda fila (la suma de las dos debe ser el total de la factura).",
        "GA-679": "Dos filas: {amount}. Mándame la factura (PDF).",
        "GA-680": "Fila pendiente",
        "GA-681": "Dos filas",
        "GA-682": "Facturas carpeta",
        "GA-683": "Otra fila",
        "GA-684": "Cancelar",
        "GA-685": "Escribe el nombre del proveedor o el número de la factura de la fila que buscas.",
        "GA-686": "No encontré filas con «{text}» que pueda usar. Prueba con otra palabra.",
        "GA-688": "No hay otra fila pendiente de este proveedor en la misma moneda.",
        # R-G74, R-G75 (E-D870): joining two expenses of one order, and the question at "Nuevo gasto".
        "GA-689": "Unir con otro gasto",
        "GA-690": "Elige el gasto de {vendor} que se une con {number}:",
        "GA-691": "No hay otro gasto abierto de este proveedor.",
        "GA-692": (
            "Se unirán {kept} y {closed}: los pagos, los documentos y las filas del libro de {closed} "
            "pasan a {kept}, y {closed} queda anulado. {note} Las filas del libro se renombran con la "
            "carpeta de {kept}. ¿Los uno?"
        ),
        "GA-693": "La factura de {kept} se queda donde está.",
        "GA-694": "Ninguno tiene factura todavía; la que llegue se guarda en {kept}.",
        "GA-695": "Unir",
        "GA-696": "Listo. {closed} se unió con {kept}.",
        "GA-697": "No los puedo unir: son de proveedores distintos.",
        "GA-698": "No los puedo unir: están pagados en monedas distintas.",
        "GA-699": "No los puedo unir: los dos ya tienen factura, y una factura va con un solo gasto.",
        "GA-700": "No los puedo unir: uno de los dos está anulado.",
        "GA-701": (
            "No los puedo unir: uno de los dos nació de una fila que escribiste a mano. Déjalos como están."
        ),
        "GA-702": "No los puedo unir: uno de los dos tiene una propina confirmada y esa no se puede pasar.",
        "GA-703": (
            "No los puedo unir: uno de los dos está ligado a un embarque, a un pedido de compra "
            "o a un recibo que aún no termina."
        ),
        "GA-704": "Unido con {kept}.",
        "GA-705": "¿Es otro pago de un gasto que ya existe?",
        "GA-706": "{vendor} · {category}\nPagos: {payments}{missing}",
        "GA-707": (
            "La fila es de «{code}» en {currency} y no encuentro una sola cuenta activa con ese código "
            "y esa moneda. Hay que revisar las cuentas."
        ),
        "GA-708": (
            "Las dos filas son de cuentas distintas y una factura se paga desde una sola cuenta. "
            "Elige dos filas de la misma cuenta."
        ),
        "GA-709": "soles",
        "GA-710": "dólares",
        "GA-711": "Completo: ya no falta nada.",
        "GA-712": "Más opciones",
        "GA-713": (
            "Registré la {kind} {doc} de {vendor} en {path} con su foto: aún no tengo el PDF. "
            "Pago: {account} el {paid}: {amount}. Fila {row} del libro: {concept}. "
            "Si te llega el PDF, envíalo por aquí."
        ),
        "GA-687": "Filas que dicen «{text}» ({n}):",
        "GA-128": "Está bien",
        "GA-129": "Corregir",
        "GA-041": "¿De qué embarque es?",
        "GA-042": "Listo: es del embarque {number}.",
        "GA-043": "Listo: queda sin embarque.",
        "GA-044": "¿Registro también la factura {doc} en Mi empresa?",
        "GA-045": "Listo: no la registro.",
        "GA-046": 'No pude leer el PDF en Drive. Toca "Registrar" de nuevo en un momento.',
        "GA-047": "No puedo registrarla con este archivo. Envíame el PDF o una foto.",
        "GA-050": "¿Qué documento de {number} falta?",
        "GA-051": "Anotado: falta {document}.",
        "GA-052": "¿Cómo se llama el documento? Hasta 20 letras.",
        "GA-053": "Ya está anotado que falta {document}.",
        "GA-054": "¿Cuál ya no falta?",
        "GA-055": "La factura {doc} ya está en otro gasto de este proveedor. No la guardé.",
        "GA-056": (
            "La fila {row} de la pestaña {tab} del libro de bancos no está como la escribí y no pude "
            "confirmarla. No la volveré a escribir.\n"
            "Yo puse: A {code} · B {date} · C {concept} · {column} {amount}\n"
            "Si la moviste o el cambio está bien, no hagas nada. "
            "Si la cambiaste por error, vuelve a poner eso en la fila {row}."
        ),
        # R-G13 (E-D864): a filed document that is not the invoice says where it was saved.
        "GA-057": "Archivo guardado: {path}{complete}",
        "GA-048": "Ese RUC no es válido ({reason}). Envíamelo de nuevo.",
        "GA-049": "SUNAT no tiene el RUC {ruc}. Revísalo y envíamelo de nuevo.",
        "GA-123": "De ninguno",
        "GA-124": "Registrar",
        "GA-125": "No",
        "GA-126": "Falta un documento",
        "GA-127": "Ya no falta",
        "GA-715": "Gastos",
        "GA-716": "Gastos, esperando el total de la factura",
        "GA-717": "{step}, en el gasto {number}",
        "GA-718": "Abrir {number}",
        "GA-719": '"{description}"\nEs {answer} ({amount}). ¿Lo anoto?',
        "GA-720": "No es eso",
        # R-G76: a receipt the bank already paid.
        "GA-721": "Pagada por el banco",
        "GA-722": "¿Con qué cuenta se pagó la {kind} {doc} de {issuer}?",
        "GA-723": (
            "El gasto {number} (la {kind} {doc} de {issuer}) está registrado como pagado por el banco, "
            "pero el estado de cuenta ya llegó y no muestra ese pago. "
            "Si fue en efectivo o por otro monto, cambia el pago desde el gasto."
        ),
        "GA-724": "Banco en soles",
        "GA-725": "Banco en dólares",
        # R-G69: a file sent right after GA-664, without its button.
        "GA-726": "¿Este archivo es la constancia de pago del gasto {number}?",
        "GA-727": "Es la constancia",
        "GA-728": "Es otro comprobante",
        "GA-729": (
            "No respondiste: traté el archivo como un comprobante nuevo. "
            'Si era la constancia de pago del gasto {number}, toca "Enviar constancia" y envíala otra vez.'
        ),
        "GA-730": "La constancia del gasto {number} ya no falta: traté el archivo como un comprobante nuevo.",
        # R-G4, E-D885: an amount read from a proof that shows several.
        "GA-731": (
            'La constancia muestra más de un monto. Leí {amount}. Si eso se pagó, toca "Sí". '
            "Si no, escribe el monto que se pagó."
        ),
        "GA-733": "Llegó devolución",
        "GA-734": (
            "Devolución del gasto {number}: se pagó {over} de más. ¿Cuánto llegó? "
            "Toca el monto o escribe otro."
        ),
        "GA-735": "Ese monto no puede pasar de lo pagado de más ({over}). Escribe otro.",
        "GA-736": "¿Qué día llegó la devolución? Escribe la fecha, por ejemplo 26/12.",
        "GA-737": (
            "Envíame la constancia de la devolución (foto o PDF). Si no la tienes, toca Sin constancia."
        ),
        "GA-738": "Sin constancia",
        "GA-739": (
            "Devolución de {amount} registrada en el gasto {number} ({account}, {date}). "
            "Fila agregada al libro de bancos."
        ),
        "GA-740": "El gasto {number} ya no está pagado de más.",
        # R-G77: a statement inflow proposed as the refund of the one expense paid above its invoice.
        "GA-741": '"{description}"\nEntraron {amount} el {date}. ¿Es la devolución de {vendor} por {number}?',
        "GA-742": "Sí, es la devolución",
        "GA-743": (
            "Devolución de {amount} registrada en el gasto {number} ({account}). "
            "La línea del banco quedó enlazada a su fila."
        ),
        # R-G78: a receipt from a seller abroad.
        "GA-744": (
            "¿Es un recibo del exterior?\n{vendor}, recibo {number}\n{amount}, {date}\n"
            "Si el banco muestra otro monto u otra fecha, escribe el dato correcto."
        ),
        "GA-745": "No es del exterior",
        "GA-746": "El recibo {number} de {vendor} ya está en otro gasto. No guardé nada.",
        "GA-747": (
            "Guardado en {path}. El recibo queda como documento del gasto; no falta factura. "
            "Fila agregada al libro de bancos:\n{concept}"
        ),
    },
    title=AREA_TITLES["gastos"],
    kinds={
        "GA-501": MENU_DESCRIPTION,
        "GA-101": LABEL,
        "GA-543": LABEL,
        "GA-123": LABEL,
        "GA-124": LABEL,
        "GA-125": LABEL,
        "GA-126": LABEL,
        "GA-127": LABEL,
        "GA-128": LABEL,
        "GA-129": LABEL,
        "GA-577": VALUE_WORD,
        "GA-578": VALUE_WORD,
        "GA-709": VALUE_WORD,
        "GA-710": VALUE_WORD,
        "GA-711": VALUE_WORD,
        "GA-712": LABEL,
        "GA-582": LABEL,
        "GA-583": LABEL,
        "GA-584": LABEL,
        "GA-585": LABEL,
        "GA-586": LABEL,
        "GA-587": LABEL,
        "GA-604": LABEL,
        "GA-606": LABEL,
        "GA-608": LABEL,
        **dict.fromkeys(("GA-620", "GA-621", "GA-622"), LABEL),
        **dict.fromkeys(("GA-628", "GA-629", "GA-630", "GA-632", "GA-633"), LABEL),
        **dict.fromkeys(("GA-638", "GA-639", "GA-644", "GA-648", "GA-653", "GA-656"), LABEL),
        **dict.fromkeys(("GA-660", "GA-662", "GA-663", "GA-665"), LABEL),
        "GA-666": VALUE_WORD,
        **dict.fromkeys(("GA-680", "GA-681", "GA-682", "GA-683", "GA-684"), LABEL),
        "GA-588": LABEL,
        "GA-590": LABEL,
        "GA-591": LABEL,
        "GA-600": VALUE_WORD,
        "GA-551": LABEL,
        "GA-102": LABEL,
        "GA-103": LABEL,
        "GA-104": LABEL,
        "GA-105": LABEL,
        "GA-106": LABEL,
        "GA-107": LABEL,
        "GA-733": LABEL,
        "GA-738": LABEL,
        "GA-742": LABEL,
        "GA-745": LABEL,
        "GA-108": LABEL,
        "GA-109": LABEL,
        "GA-110": LABEL,
        "GA-111": LABEL,
        "GA-112": LABEL,
        "GA-113": LABEL,
        "GA-114": LABEL,
        "GA-115": LABEL,
        "GA-116": LABEL,
        "GA-117": LABEL,
        "GA-118": LABEL,
        "GA-119": LABEL,
        "GA-120": LABEL,
        "GA-121": LABEL,
        "GA-122": LABEL,
        "GA-519": VALUE_WORD,
        "GA-520": VALUE_WORD,
        "GA-521": VALUE_WORD,
        "GA-523": VALUE_WORD,
        "GA-525": VALUE_WORD,
        "GA-526": VALUE_WORD,
        "GA-528": VALUE_WORD,
        "GA-529": VALUE_WORD,
        "GA-530": VALUE_WORD,
        "GA-531": VALUE_WORD,
        "GA-549": VALUE_WORD,
        **dict.fromkeys(("GA-552", "GA-553", "GA-554", "GA-555"), VALUE_WORD),
        **dict.fromkeys(
            ("GA-536", "GA-537", "GA-538", "GA-539", "GA-545", "GA-546", "GA-547", "GA-559"), LABEL
        ),
        "GA-532": VALUE_WORD,
        "GA-533": VALUE_WORD,
        "GA-534": VALUE_WORD,
        "GA-535": VALUE_WORD,
        **dict.fromkeys(("GA-689", "GA-695"), LABEL),
        "GA-715": SUMMARY_LINE,
        "GA-716": SUMMARY_LINE,
        "GA-717": SUMMARY_LINE,
        "GA-718": LABEL,
        "GA-720": LABEL,
        **dict.fromkeys(("GA-721", "GA-724", "GA-725", "GA-727", "GA-728", "GA-754", "GA-755"), LABEL),
        **dict.fromkeys(("GA-765", "GA-782", "GA-783"), LABEL),
        **dict.fromkeys(tuple(f"GA-{n}" for n in (*range(770, 782), 785, 786)), VALUE_WORD),
    },
    samples={
        "length": ("cuántos dígitos tiene", "10"),
        "kept": ("el gasto que se queda", "G-2026-12-05"),
        "closed": ("el gasto que se anula", "G-2026-12-06"),
        "note": ("lo que pasa con la factura", "La factura de G-2026-12-05 se queda donde está."),
        "needed": ("cuántos debe tener", "11"),
        "reason": ("por qué no vale", "el dígito verificador no cuadra"),
        "ruc": ("el RUC", "20000000001"),
        "account": ("la cuenta del pago", "Cuenta soles"),
        "documents": ("los documentos que faltan", "factura, guía"),
        "document": ("el documento que falta", "guía"),
        "folder": ("la carpeta del gasto", "14_Grifo PENDIENTE"),
        "folder_note": ("lo que se dijo de la carpeta", "La carpeta ya existía: 14_Grifo."),
        "GA-057.complete": ("la línea «Completo» si ya no falta nada", "\nCompleto: ya no falta nada."),
        "month": ("el mes", "noviembre"),
        "name": ("la carpeta del gasto", "12_Taller"),
        "names": ("los nombres que comparten número", "12_Taller, 12_Grifo"),
        "nn": ("el número que se repite", "12"),
        "state": ("cómo va el pago", "pagado"),
        "vendors": ("los proveedores", "Taller Ejemplo, Grifo Ejemplo"),
        "amount": ("el monto", "S/ 250.00"),
        "bank_lines": ("lo que falta en el banco", "\n✗ Cuenta soles: falta el estado de noviembre"),
        "category": ("la categoría del gasto", "Transporte"),
        "concept": ("lo que dice la fila del libro", "12 Taller Ejemplo F001-45"),
        "count_lines": ("los totales por revisar", "\n✗ 1 pago sin carpeta"),
        "currency": ("la moneda", "USD"),
        "date": ("la fecha", "05/12"),
        "issued": ("el día del comprobante", "18/12"),
        "today": ("el día de hoy", "31/12"),
        "row": ("el número de fila en la hoja", "24"),
        "column": ("la columna del monto", "E"),
        "code": ("el código de la cuenta en la hoja", "BCP S/"),
        "doc": ("el número de la factura", "F001-45"),
        "field": ("el dato que falta", "el monto"),
        "invoice": ("la factura, o que falta", "F001-45"),
        "lines": ("la lista de gastos", "· 12_Taller: falta factura"),
        "missing": ("los documentos que faltan", "\nFalta: constancia"),
        "n": ("cuántos son", "3"),
        "number": ("el número del gasto", "12"),
        "step": ("dónde estaba la conversación", "Gastos, esperando el total de la factura"),
        "ok": ("los gastos que cuadran", "8 gastos con su fila"),
        "other_lines": ("otras observaciones", "\n✗ Pendiente con PDF: 14_Grifo"),
        "paid": ("lo que se pagó", "S/ 250.00"),
        "sender": ("la dirección que envió el correo", "someone@example.com"),
        "subject": ("el asunto del correo", "Su factura"),
        "tab": ("la pestaña", "2027"),
        "mail": (
            "quién envió por correo cada factura, y su asunto",
            "\n\nDel correo (revisa quién lo envió):\nF001-5: someone@example.com «Su factura»",
        ),
        "file": ("el nombre del archivo", "image.png"),
        "sent": ("el día en que enviaste el correo", "05/12/2026"),
        "read": ("lo que se leyó en el archivo", "S/ 115.80 el 05/12/2026"),
        "GA-753.reason": ("por qué se pregunta", "No coincide con el pago (el monto)."),
        "path": ("la carpeta donde quedó", "Noviembre/12_Taller"),
        "pairs": ("las cuentas que difieren y por cuánto", "Banco A · PEN (S/ 12.50)"),
        "payee": ("a quién se pagó", "Taller Ejemplo"),
        "payments": ("los pagos registrados", "S/ 250.00 el 05/12 (pagado)"),
        "text": ("lo que escribiste", "taller"),
        "total": ("el total de la factura", "S/ 250.00"),
        "vendor": ("el proveedor", "Taller Ejemplo"),
        "receipt": ("el número del recibo", "EJEMPLO-0001"),
        "address": ("la dirección de correo", "facturas@ejemplo.test"),
        "year": ("el año del estado de cuenta", "2026"),
        "matched": ("cuántas líneas coincidieron con el libro", "39"),
        "days": ("cuántos días de ITF se confirmaron", "14"),
        "count": ("cuántas comisiones se agregaron", "2"),
        "left": ("cuántas líneas quedan por preguntar", "1"),
        "GA-707.currency": ("la moneda de la fila, en palabras", "soles"),
        "GA-561.lines": ("cuántos movimientos tiene el estado de cuenta", "42"),
        "GA-564.total": ("cuánto suman las comisiones", "S/ 18.00"),
        "book": ("lo que dice el libro", "S/ 0.75"),
        "bank": ("lo que dice el banco", "S/ 0.80"),
        "description": ("lo que dice la línea del banco", "TRANSF EJEMPLO"),
        "direction": ("si el dinero entra o sale", "salida"),
        "answer": ("lo que respondiste la vez pasada", "préstamo de socio"),
        "kind": ("si es factura o boleta", "factura"),
        "issuer": ("quién emitió el comprobante", "Restaurante Ejemplo S.A.C."),
        "tip": ("la propina", "S/ 3.00"),
        "GA-614.name": ("el nombre corto que propongo", "Restaurante Ejemplo"),
        "GA-659.name": ("el nombre corto que escribiste", "Restaurante Ejemplo"),
        **dict.fromkeys(("GA-744.number", "GA-746.number"), ("el número del recibo", "EJEMPLO-0001")),
        **dict.fromkeys(
            (
                "GA-612.paid",
                "GA-613.paid",
                "GA-617.paid",
                "GA-618.paid",
                "GA-627.paid",
                "GA-642.paid",
                "GA-651.paid",
                "GA-652.paid",
                "GA-713.paid",
            ),
            ("el día del pago", "29/10"),
        ),
        **dict.fromkeys(("GA-636.count", "GA-637.count"), ("cuántos pagos coinciden", "2")),
        "first": ("el primer día en que busqué", "28/09"),
        "last": ("el último día en que busqué", "29/11"),
        "over": ("lo pagado de más", "S/ 3.00"),
        "most": ("lo más que se acepta que cobró el banco, con propina", "S/ 129.72"),
        "rate": ("el cambio que resulta", "3.750"),
    },
)

#: Button and row titles by name: the ids of their words, at most 20 characters once filled in.
TITLES = {
    "new_expense": "GA-101",
    "pending": "GA-102",
    "search": "GA-103",
    "exit": "GA-104",
    "other_category": "GA-105",
    "no_ruc": "GA-106",
    "add_payment": "GA-107",
    "add_refund": "GA-733",
    "attach": "GA-108",
    "change_category": "GA-109",
    "no_invoice": "GA-110",
    "cancel": "GA-111",
    "back": "GA-112",
    "more_options": "GA-712",
    "invoice": "GA-113",
    "guia": "GA-114",
    "quote": "GA-115",
    "payment_proof": "GA-116",
    "other_document": "GA-117",
    "more": "GA-118",
    "sheet_row": "GA-119",
    "see_pending": "GA-120",
    "none_of_these": "GA-121",
    "see_all": "GA-122",
    "keep_book": "GA-128",
    "fix_book": "GA-129",
    "join": "GA-689",
    "join_ok": "GA-695",
    "review_mail": "GA-765",
    "void_mail_ok": "GA-782",
    "fix_mail_ok": "GA-783",
}

#: Why a listed mail's receipt was not registered by itself, as R-G81's GA-764 says it (E-D894).
MAIL_REASONS = {
    "two_vendors": "GA-770",
    "unpaid": "GA-771",
    "unreadable": "GA-772",
    "seller": "GA-773",
    "date_odd": "GA-774",
    "currency": "GA-775",
    "number_taken": "GA-776",
    "number_in_book": "GA-777",
    "no_last": "GA-778",
    "amount_limit": "GA-779",
    "stale_last": "GA-780",
    "bank_month": "GA-781",
    "open_same": "GA-785",
    "refused_number": "GA-786",
    "not_to_us": "GA-791",
}

#: The ids of the parts the texts above are filled with (R-K10).
PIECES = {
    "soles": "GA-709",
    "dollars": "GA-710",
    "complete": "GA-711",
    "mail_heading": "GA-532",
    "mail_line": "GA-533",
    "unknown_sender": "GA-534",
    "no_subject": "GA-535",
    **TITLES,
    "missing_line": "GA-502",
    "and_more": "GA-503",
    # GA-023's lines (spec §4); each pair is singular and plural.
    "ok_one": "GA-504",
    "ok_many": "GA-505",
    "unpaid_one": "GA-506",
    "unpaid_many": "GA-507",
    "no_folder_one": "GA-508",
    "no_folder_many": "GA-509",
    "invoices_one": "GA-510",
    "invoices_many": "GA-511",
    "shared_number": "GA-512",
    "pending_with_pdf": "GA-513",
    "overpaid": "GA-514",
    # R-G14's payment states, GA-524's {state}.
    "paid_sum": "GA-552",
    "paid_part": "GA-553",
    "paid_full": "GA-554",
    "paid_more": "GA-555",
    # The lines of "Ver los {n}" and its heading.
    "closing": "GA-515",
    "item_unpaid": "GA-516",
    "item_no_folder": "GA-517",
    "item_invoice": "GA-518",
    "item_invoice_photo": "GA-714",
    "field_amount": "GA-519",
    "field_date": "GA-520",
    "field_payee": "GA-521",
    # What the Menú says beside the command.
    "menu_title": "GA-501",
    "record": "GA-522",
    "no_payments": "GA-523",
    "payments_state": "GA-524",
    "invoice_missing": "GA-525",
    "invoice_not_applicable": "GA-526",
    "missing": "GA-527",
    "cancelled": "GA-528",
    "doc_invoice": "GA-529",
    "doc_guia": "GA-530",
    "doc_quote": "GA-531",
    "doc_payment_proof": "GA-666",
    # GA-030's {state}.
    "books_match": "GA-549",
    "books_differ": "GA-550",
    # Why a RUC was refused, GA-048's {reason}.
    "ruc_not_digits": "GA-556",
    "ruc_length": "GA-557",
    "ruc_check_digit": "GA-558",
    "no_container": "GA-123",
    "join_note_invoice": "GA-693",
    "join_note_none": "GA-694",
    "joined_line": "GA-704",
    "register": "GA-124",
    "register_no": "GA-125",
    "missing_document": "GA-126",
    "no_longer_missing": "GA-127",
    # R-G44: GA-574's {direction}.
    "money_in": "GA-577",
    "money_out": "GA-578",
    # R-G45: the answers to an unknown bank line.
    "exchange": "GA-582",
    "loan": "GA-583",
    "is_expense": "GA-584",
    "is_sale": "GA-585",
    "other_line": "GA-586",
    "later": "GA-587",
    "skip": "GA-604",
    "no_proof": "GA-738",
    "refund_yes": "GA-742",
    "not_abroad": "GA-745",
    "offer_none": "GA-606",
    "offer_undo": "GA-608",
    "something_else": "GA-588",
    "own_yes": "GA-590",
    "not_that": "GA-720",
    "own_no": "GA-591",
    "own_exchange_said": "GA-600",
    # R-G60: the answers to a captured receipt's questions.
    "capture_tip": "GA-620",
    "capture_name": "GA-621",
    "capture_not": "GA-622",
    # R-G62, R-G63: paid in cash, and the answers about the expense that waits.
    "capture_cash": "GA-628",
    "capture_cash_pen": "GA-629",
    "capture_cash_usd": "GA-630",
    # R-G76: paid by the bank, and the account question.
    "capture_bank": "GA-721",
    "capture_bank_pen": "GA-724",
    "capture_bank_usd": "GA-725",
    "capture_attach": "GA-632",
    "capture_other": "GA-633",
    # R-G64 to R-G66: none of the listed payments, a payment picked by hand, the tip afterwards.
    "capture_none": "GA-638",
    "capture_pick": "GA-639",
    "capture_is_tip": "GA-644",
    # R-G67: the payments of the accounts of another currency.
    "capture_currency": "GA-648",
    # R-G68: the receipt, or every receipt of its vendor, is not a company expense.
    "capture_drop": "GA-653",
    "capture_drop_vendor": "GA-656",
    # R-G60 (E-D861): a typed short name is saved, and the two links of the closing message.
    "capture_save": "GA-660",
    "open_folder": "GA-662",
    "open_book": "GA-663",
    "capture_send_proof": "GA-665",
    # R-G70 to R-G73: the screen of a hand-typed row.
    "pending_row": "GA-680",
    "two_rows": "GA-681",
    "folder_invoices": "GA-682",
    "other_row": "GA-683",
    "cancel_adoption": "GA-684",
}

#: Why a join was refused, by ``JoinRefused.reason`` (R-G74).
JOIN_REFUSALS = {
    "different_vendor": "GA-697",
    "different_currency": "GA-698",
    "both_invoiced": "GA-699",
    "cancelled": "GA-700",
    "adopted": "GA-701",
    "tip": "GA-702",
    "linked": "GA-703",
}
