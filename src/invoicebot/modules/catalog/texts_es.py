"""The catalog module's Spanish texts: its ``CA-`` catalog (R-K5).

A constant that names a button, row, fragment or value word holds the id of its text,
which a screen reads from ``ctx.texts``.
"""

from invoicebot.kernel.registry import AREA_TITLES
from invoicebot.kernel.text_check import LABEL, MENU_DESCRIPTION, SUMMARY_LINE, VALUE_WORD
from invoicebot.kernel.texts import Catalog

SUPPLIERS = "CA-301"
CUSTOMERS = "CA-302"
PRODUCTS = "CA-303"
CATEGORIES = "CA-304"
BACK = "CA-305"
EXIT = "CA-306"
MORE = "CA-307"
HIDDEN = "CA-308"
NEW_SUPPLIER = "CA-309"
NEW_CUSTOMER = "CA-310"
NEW_PRODUCT = "CA-311"
CREATE_PRODUCT = "CA-312"
SEARCH_SIMILAR = "CA-313"

#: How a search result line is named, by the kind of record.
HIT_LINES = {
    "supplier": "CA-524",
    "customer": "CA-525",
    "product": "CA-526",
    "category": "CA-527",
}


KEEP_ANYWAY = "CA-314"
DROP = "CA-315"
TYPE_ANOTHER = "CA-316"
DONE = "CA-317"
ADD_CONTACT = "CA-318"
EDIT_OR_REMOVE = "CA-319"
REMOVE = "CA-320"
PRODUCT_NAMES = "CA-321"
SEPARATE = "CA-322"
MAKE_PRODUCT = "CA-323"
SEE_CARD = "CA-324"
MARKED = "✓ {name}"
NO_ADDRESS = "CA-543"
#: What a just-saved supplier can still lack (CA-011), in the order shown.
MISSING = {
    "verification": "CA-528",
    "quote_email": "CA-529",
    "contacts": "CA-530",
}

#: The supplier card's rows, in the order shown (A3).
CARD_EDIT = "CA-325"
CARD_CONTACTS = "CA-326"
CARD_BRANCHES = "CA-327"
CARD_CATEGORIES = CATEGORIES
CARD_PRODUCTS = "CA-328"
CARD_QUOTE_EMAIL = "CA-329"
HISTORY = "CA-553"
RESTORE = "CA-554"
RESTORE_YES = "CA-555"
#: What a change was, in a word, by kind (``screens_history``).
CHANGE_WORDS = {
    "created": "CA-563",
    "edited": "CA-564",
    "removed": "CA-565",
    "hidden": "CA-566",
    "shown": "CA-567",
    "merged": "CA-568",
    "unmerged": "CA-569",
    "restored": "CA-570",
    "baseline": "CA-571",
}
CARD_TERMS = "CA-330"
CARD_BANK = "CA-331"
CARD_HIDE = "CA-332"
#: The pieces the card and the contact and branch lists are built from.
PIECES = {
    "name_hidden": "CA-502",
    "menu_title": "CA-501",
    "no_bank": "CA-503",
    "sunat_unverified": "CA-504",
    "sunat_checked": "CA-505",
    "branch_with_anexo": "CA-506",
    "branch_no_anexo": "CA-507",
    "last_price": "CA-508",
    "no_contacts": "CA-509",
    "no_branches": "CA-510",
    "new_customer_missing": "CA-511",
    "no_emails": "CA-512",
    "also_written": "CA-513",
    "more_prices": "CA-514",
    "no_prices": "CA-515",
    "prices_heading": "CA-516",
    "corrected_price": "CA-517",
    "more_rows": "CA-518",
    "expenses_group": "CA-519",
    "history_prices": "CA-520",
    "history_one_price": "CA-552",
    "no_history": "CA-521",
    "hidden_title": "CA-522",
    "doubt_heading": "CA-523",
}
#: Formats with no Spanish word, so not texts (E-D210).
FORMATS = {
    "category_in_group": "{name} ({group})",
    "other_name": "{name} ({source})",
    "empty": "—",
    "flag_line": "⚠ {mark}\n",
    "named_ruc": "{legal_name} · RUC {ruc}",
    "bare_ruc": "RUC {ruc}",
    "bank_line": "{bank} ···{last}",
    "contact_with_role": "{name} ({role})",
    "detail_separator": " · ",
    "anexo_line": "{code} · {address}",
    "tax_clause": " · {label} {tax_id}",
    "quoted": '"{text}"',
    "price_line": "{supplier} · {amount} ({month})",
    "history_price": "· {amount} · {month} · {source}",
    "price_row": "{supplier} {amount}",
    "price_choice": "{supplier} · {amount} · {month}",
    "category_count": "{name} ({count})",
    "alias_source": "{label}, {month}",
}
#: The answer that clears the payment terms (CA-125).
NO_ANSWER = "no"

ADD_BRANCH = "CA-333"
OTHER = "CA-334"
NO_BRANCH_ANEXO = "CA-335"
KEEP_ANEXO = "CA-336"
#: The roles offered for a new contact (CA-132).
CONTACT_ROLES = ("Ventas", "Despacho")
#: What a branch can offer (CA-140), in the order shown.
#: The services of a branch that goods may be delivered to (mvp2b spec R-Q55).
DELIVERY_SERVICES = ("Carga de contenedor", "Almacenaje")
BRANCH_SERVICES = (DELIVERY_SERVICES[0], "Paletizado", DELIVERY_SERVICES[1])

#: The customer card's rows, in the order shown (A4).
EMAILS = "CA-337"
REPRESENTATIVE = "CA-338"
HIDE_CUSTOMER = "CA-339"
ADD_EMAIL = "CA-340"
MAKE_SUPPLIER = "CA-573"
NO_ROLE = "CA-574"
#: The countries offered before "Otro" (R-C10).
COUNTRIES = ("España", "Estados Unidos")
#: The currencies a customer is offered, in this order (CA-155).
CUSTOMER_CURRENCIES = ("USD", "EUR", "PEN")
#: The rows of "Editar": the field each one asks again, in the order a new customer is asked.
CUSTOMER_FIELDS = {
    "name": "CA-341",
    "country": "CA-342",
    "tax": "CA-343",
    "address": "CA-344",
    "currency": "CA-345",
}
#: The country whose tax number is called NIF; the others' is a VAT number.
NIF_COUNTRY = COUNTRIES[0]
TAX_LABELS = {"nif": "NIF", "vat": "VAT"}


#: The units a product is bought in, as rows; each is stored lower-cased (R-C12).
PURCHASE_UNITS = ("Caja", "Paquete", "Unidad")
#: How CA-167 counts each of them.
HOW_MANY = {
    "caja": "CA-531",
    "paquete": "CA-532",
    "unidad": "CA-533",
}
#: How a product can be exported: like it is bought, in a master carton, or in another unit.
SAME_UNIT = "CA-346"
MASTER_CARTON = "Caja master"
PACKED_UNIT = "{unit} x{factor}"


#: The product card's rows, in the order shown (A5).
PRODUCT_PRICES = "CA-347"
PRODUCT_RENAME = "CA-348"
PRODUCT_UNITS = "CA-349"
PRODUCT_CATEGORY = "CA-350"
PRODUCT_MERGE = "CA-351"
PRODUCT_HIDE = "CA-352"
MERGE = "CA-353"
CANCEL = "CA-354"


NEW_CATEGORY = "CA-355"
RENAME_CATEGORY = "CA-348"
MOVE_CATEGORY = "CA-356"
HIDE_CATEGORY = "CA-352"
HIDDEN_CATEGORIES = "CA-357"


#: Confirms hiding a record (CA-012), and what a hidden one's card offers instead.
HIDE = "CA-352"
SHOW = "CA-358"


#: The rows under a doubt (CA-020).
SAME_PRODUCT = "CA-359"
DISTINCT_PRODUCTS = "CA-360"
SKIP = "CA-361"
LATER = "CA-362"
#: The buttons under the load report (CA-030, R-C24).
LOAD_REVIEW = "CA-363"
#: The name of ``catalog.recheck_at`` in Ajustes (admin R-A25).
RECHECK_AT_LABEL = "CA-551"
#: The company's anexos in Ajustes, and what its model expects of them (admin R-A26).
ANEXOS_LABEL = "CA-369"
ANEXOS_REFUSAL = "CA-370"
LOAD_SUMMARY = "CA-364"
#: Where a product's first name came from (CA-020), by alias source.
ALIAS_SOURCES = {
    "typed": "CA-534",
    "first_load": "CA-535",
    "invoice": "CA-536",
    "quotation": "CA-537",
    "rename": "CA-538",
    "merge": "CA-539",
}


ADD_PRICE = "CA-365"
FIX_PRICE = "CA-366"
OTHER_SUPPLIER = "CA-367"
#: What a price is quoted per when the product says no purchase unit.
UNKNOWN_UNIT = "CA-544"
#: Where a price came from (R-C17), as its line says it.
PRICE_SOURCES = {
    "quotation": "CA-540",
    "invoice": "CA-541",
    "typed": "CA-542",
    "first_load": "CA-535",
}


#: The home's row for the doubts still open.
REVIEW_DOUBTS = "CA-368"

#: The currencies a price can be in, as named in a sentence.
CURRENCY_WORDS = {
    "PEN": "CA-545",
    "USD": "CA-546",
    "EUR": "CA-547",
}
#: Why a RUC is refused (CA-003), by ``ruc.RucProblem.kind``.
RUC_PROBLEMS = {
    "not_digits": "CA-548",
    "length": "CA-549",
    "check_digit": "CA-550",
}

CATALOG = Catalog(
    "CA-",
    {
        "CA-001": (
            "Proveedores: {suppliers} · Clientes: {customers} · Productos: {products} · "
            "Dudas por revisar: {doubts}"
        ),
        "CA-002": ("Envíame su RUC, o reenvíame un correo suyo (saco el RUC de la firma o de su factura)."),
        "CA-003": "Ese RUC no es válido ({reason}). Envíamelo de nuevo.",
        "CA-004": "No encontré un RUC en ese correo. Envíamelo escrito.",
        "CA-005": "SUNAT no tiene el RUC {ruc}. Revísalo y envíamelo de nuevo.",
        "CA-006": "Ese RUC ya es {short_name} (desde {since}). Te muestro su ficha.",
        "CA-007": (
            '⏳ SUNAT no responde ahora. ¿Cómo se llama? Lo guardo como "sin verificar" '
            "y reviso el RUC solo cuando SUNAT vuelva."
        ),
        "CA-008": (
            "⚠ {legal_name}\nSUNAT: {estado}, {condicion}. Sus facturas pueden no dar crédito fiscal."
        ),
        "CA-009": "✅ Verificado más tarde: {legal_name}, {estado}, {condicion}.",
        "CA-010": (
            "{legal_name}\nSUNAT: {estado}, {condicion} · {address}\n¿Con qué nombre corto lo llamamos?"
        ),
        "CA-011": "Guardado en {categories}. Falta: {missing}.",
        "CA-012": "Deja de salir en las listas. Su historial ({history}) se queda. ¿Lo oculto?",
        "CA-013": 'No tengo "{text}". ¿Lo creo?',
        "CA-014": "Creado en {category}. Compra: {purchase_unit} · Exporta: {export_unit}.",
        "CA-015": (
            'Queda "{kept}". El otro nombre pasa a alias '
            "y su historial (precios: {prices}) se suma al de este. ¿Unir?"
        ),
        "CA-016": "Guardado: {supplier} · {amount} · {month} · {source}.",
        "CA-020": '¿Son el mismo producto?\nA · "{a}" ({a_source})\nB · "{b}" ({b_source})',
        "CA-021": (
            'Unidos como "{kept}". Los dos nombres quedan como alias; la próxima vez lo reconozco solo.'
        ),
        "CA-022": (
            "Respondiste {done} de {total}. Siguen como productos aparte: {left}. "
            "Están en Catálogo → Revisar dudas."
        ),
        "CA-030": (
            "Terminé de leer tu Drive ({period}):\n"
            "· Proveedores: {suppliers} (verificados en SUNAT: {verified})\n"
            "· Descripciones: {descriptions} → productos: {products}\n"
            "· Precios con su origen: {prices}\n"
            "· Dudas (¿son el mismo producto?): {doubts}\n"
            "· Archivos que no pude leer: {skipped}\n"
            "· PDF o imágenes (no los leo): {scans}"
        ),
        "CA-578": (
            "La carga se cortó antes de terminar ({period}): se perdió el inicio de sesión de Google. "
            "Inicia sesión otra vez y vuelve a correrla. Esto es lo que quedó guardado:\n"
            "· Proveedores: {suppliers} (verificados en SUNAT: {verified})\n"
            "· Descripciones: {descriptions} → productos: {products}\n"
            "· Precios con su origen: {prices}\n"
            "· Dudas (¿son el mismo producto?): {doubts}\n"
            "· Archivos que no pude leer: {skipped}\n"
            "· PDF o imágenes (no los leo): {scans}"
        ),
        "CA-031": (
            "Carga inicial de tu Drive:\n"
            "· Proveedores: {suppliers} (sin verificar en SUNAT: {unverified})\n"
            "· Productos: {products} (nombres: {names})\n"
            "· Precios de la carga: {prices}\n"
            "· Dudas abiertas: {doubts}"
        ),
        # CA-1xx come from the mock-up or are derived from it (plan-erp-catalog-2).
        "CA-101": "Encontré:\n{lines}",
        "CA-102": 'Parecidos a "{text}":\n{lines}',
        "CA-103": "No encontré nada parecido.",
        "CA-104": "Escribe parte del nombre de un proveedor o producto.",
        "CA-105": "{title}: {count}. Escribe parte de un nombre para buscar.{lines}",
        "CA-110": "Encontré varios RUC. ¿Cuál es el del proveedor?",
        "CA-111": "No lo guardé.",
        "CA-112": "¿Con qué nombre corto lo llamamos?",
        "CA-113": "Categorías:",
        "CA-114": "Marca al menos una categoría.",
        "CA-115": "Aún no hay categorías. Créalas en Catálogo → Categorías.",
        "CA-116": "Guardado con la marca ⚠ {condicion}. Se verá al pedirle cotización.",
        "CA-120": (
            "{flag}{identity}\n"
            "SUNAT: {sunat}\n"
            "Categorías: {categories}\n"
            "Cotizaciones: {quote_email}\n"
            "Moneda: {currency_word} · Condiciones: {terms}\n"
            "Cuenta bancaria: {bank}\n"
            "Contactos: {contacts}\n"
            "Sedes: {branches}\n"
            "Productos: {products}"
        ),
        "CA-121": "Guardado.",
        "CA-122": "Correo de cotizaciones:",
        "CA-123": "Ese correo no parece válido. Envíamelo de nuevo.",
        "CA-124": "Moneda:",
        "CA-125": 'Condiciones (por ejemplo "50 % adelanto, saldo a la entrega"), o "no":',
        "CA-126": "Banco:",
        "CA-127": "Número de cuenta:",
        "CA-128": "Moneda de la cuenta:",
        "CA-129": "Productos con precio: {count}.{lines}",
        "CA-130": "Contactos:\n{lines}",
        "CA-131": "Nombre:",
        "CA-132": "Cargo:",
        "CA-133": "¿Qué cargo?",
        "CA-134": 'Correo y celular (uno por línea, o "no"):',
        "CA-135": 'No entendí esa línea. Envíame el correo y el celular, uno por línea, o "no".',
        "CA-136": "Contacto {name} ({role}) guardado.",
        "CA-137": "Sedes:\n{lines}",
        "CA-138": "Nombre de la sede:",
        "CA-139": 'Dirección, o "no":',
        "CA-140": "Servicios:",
        "CA-141": "¿Qué anexo de tu Ficha RUC es?\n{lines}",
        "CA-143": "Sede {name} guardada.",
        "CA-149": "Editar:",
        "CA-150": "Nombre de la empresa:",
        "CA-151": "País:",
        "CA-152": "¿Qué país?",
        "CA-153": 'Número fiscal (NIF/VAT), o "no":',
        "CA-154": "Dirección (sale en el packing list como consignatario):",
        "CA-155": "Moneda:",
        "CA-156": "Guardado. Falta: {missing}.",
        "CA-157": (
            "{name} · {country}{tax}\n"
            "{address}\n"
            "Moneda: {currency} · Incoterm en cotizaciones: EXW\n"
            "Correos: {emails}\n"
            "Representante: {reps}"
        ),
        "CA-158": "Correos:\n{lines}",
        "CA-159": "Correo:",
        "CA-160": "¿Quién lo representa?",
        "CA-161": "Nombre completo:",
        "CA-162": 'Ya lo tengo: "{name}".',
        "CA-163": "¿En qué categoría?",
        "CA-164": "¿Cómo lo compras?",
        "CA-165": "¿Cómo lo exportas?",
        "CA-166": "¿Cuál es la unidad de exportación?",
        "CA-167": "¿{how_many} por {export_unit}?",
        "CA-168": "Escribe un número entero, por ejemplo 30.",
        "CA-169": 'Se parece a "{other}"; quedó como duda en Catálogo → Revisar dudas.',
        "CA-170": (
            "Categoría: {category}\n"
            "Compra: {purchase} · Exporta: {export} · factor {factor}\n"
            "{aliases}{prices}"
        ),
        "CA-171": "Nuevo nombre:",
        "CA-172": 'Ahora se llama "{name}". El nombre anterior queda como alias.',
        "CA-173": "¿Con cuál? Escribe parte del nombre.",
        "CA-174": "Productos:\n{lines}",
        "CA-175": 'Ese nombre ya es de "{other}". Escribe otro nombre.',
        "CA-180": "{lines}",
        "CA-181": "Sin precios aún.",
        "CA-182": "¿Proveedor?{lines}",
        "CA-183": "Escribe parte del nombre del proveedor.",
        "CA-184": "Precio por {unit}, sin IGV, en {currency_word}:",
        "CA-185": "Escribe solo el precio, por ejemplo 119.90.",
        "CA-186": "¿Qué precio corriges?\n{lines}",
        "CA-187": "Precio correcto por {unit}, sin IGV, en {currency_word}:",
        "CA-188": "Corregido: {supplier} · {amount} · {month}. El anterior queda tachado.",
        "CA-190": "{lines}",
        "CA-191": "¿En qué grupo?",
        "CA-192": "{name} creada en {group}.",
        "CA-193": "Ya existe {name} en {group}.{note}",
        "CA-194": "¿Cuál?",
        "CA-195": "Oculto. Lo puedes mostrar de nuevo desde {list} → Ocultos.",
        "CA-196": "Visible de nuevo en {list}.",
        "CA-197": "No quedan dudas por revisar.",
        "CA-198": "Ocultos: {count}.{lines}",
        "CA-210": "Saliste del catálogo.",
        "CA-211": "¿Qué contacto quieres editar o quitar?",
        "CA-212": "{line}",
        "CA-213": "¿Quito a {name}? Se puede recuperar restaurando una versión en «Historial».",
        "CA-214": "Quité a {name}.",
        "CA-215": "¿Qué sede quieres editar o quitar?",
        "CA-216": ("¿Quito la sede {name}? Se puede recuperar restaurando una versión en «Historial»."),
        "CA-217": "Quité la sede {name}.",
        "CA-219": "No tienes permiso para eso.",
        "CA-220": (
            "¿Oculto {name} ({group})?\nProductos que la usan: {products}. Proveedores: {suppliers}. "
            "La conservan aunque la ocultes.\n"
            "El nombre sigue ocupado en {group} hasta que la muestres de nuevo."
        ),
        "CA-221": "Oculté {name}. La puedes mostrar desde Ocultas.",
        "CA-222": "Ocultas: {count}. Toca una para mostrarla.\n{lines}",
        "CA-223": "No hay categorías ocultas.",
        "CA-224": "{name} visible de nuevo en {group}.",
        "CA-225": "Ya no está en la lista; no guardé los cambios.",
        "CA-230": "No tiene otros nombres ni productos unidos.",
        "CA-231": "Toca uno para separarlo o cambiarlo.\n{lines}",
        "CA-232": (
            "¿Separo «{member}»?\nVuelve como producto aparte, con sus nombres y sus precios.\n"
            "Los precios agregados y las dudas movidas desde la unión se quedan en «{kept}»."
        ),
        "CA-233": "Separé «{member}»; vuelve a ser un producto aparte.",
        "CA-234": (
            "«{name}» ({source})\n"
            "Quitar: deja de ser nombre de este producto, pero un texto parecido puede volver a unirse.\n"
            "Hacer producto: queda aparte, marcado como distinto, y así no vuelve a unirse.\n"
            "Los precios ya registrados con ese nombre se quedan en este producto."
        ),
        "CA-235": "Quité el nombre «{name}».",
        "CA-236": "«{name}» ahora es un producto aparte.",
        "CA-242": "Ahora: {value}",
        "CA-243": "Elige el proveedor de gastos cuyo correo de facturas quieres anotar:",
        "CA-244": (
            "{short_name} · RUC {ruc}\n"
            "Correos de facturas: {email}\n"
            "Las facturas que lleguen desde esos correos se registran solas."
        ),
        "CA-245": "{short_name} no tiene RUC, así que no puedo registrar sus facturas por correo.",
        "CA-246": "Escribe el correo desde el que te llegan sus facturas:",
        "CA-247": "Guardado. Las facturas de {short_name} que lleguen desde {email} se registran solas.",
        "CA-248": "Quité {email} de {short_name}.",
        "CA-249": "Todavía no hay proveedores de gastos.",
        "CA-250": "Poner correo",
        "CA-251": "Agregar otro correo",
        "CA-254": "{short_name} ya tiene {limit} correos, el máximo. Quita uno para poner otro.",
        "CA-255": "{email} ya estaba en {short_name}; no cambié nada.",
        "CA-256": "¿Cuál correo de {short_name} quito?\n{email}",
        "CA-257": "{short_name} · sin RUC\nCorreos de los que tomo sus recibos del exterior: {email}",
        "CA-252": "Quitar correo",
        "CA-253": "Correos de facturas",
        "CA-241": (
            "No encuentro el RUC {ruc} en el padrón de SUNAT de esta semana; puede ser nuevo. "
            '¿Cómo se llama? Lo guardo como "sin verificar" y lo reviso cuando llegue el padrón nuevo.'
        ),
        "CA-501": "Catálogo de proveedores, clientes y productos",
        "CA-301": "Proveedores",
        "CA-302": "Clientes",
        "CA-303": "Productos",
        "CA-304": "Categorías",
        "CA-305": "Volver",
        "CA-306": "Salir",
        "CA-307": "Más",
        "CA-308": "Ocultos",
        "CA-309": "Nuevo proveedor",
        "CA-310": "Nuevo cliente",
        "CA-311": "Nuevo producto",
        "CA-312": "Crear producto",
        "CA-313": "Buscar parecido",
        "CA-314": "Guardar igual",
        "CA-315": "No guardar",
        "CA-316": "Escribir otro",
        "CA-317": "Listo",
        "CA-318": "Agregar contacto",
        "CA-319": "Editar o quitar",
        "CA-320": "Quitar",
        "CA-321": "Otros nombres",
        "CA-322": "Separar",
        "CA-323": "Hacer producto",
        "CA-324": "Ver ficha",
        "CA-325": "Editar",
        "CA-326": "Contactos",
        "CA-327": "Sedes",
        "CA-328": "Productos y precios",
        "CA-329": "Correo cotizaciones",
        "CA-330": "Moneda y términos",
        "CA-331": "Cuenta bancaria",
        "CA-332": "Ocultar proveedor",
        "CA-333": "Agregar sede",
        "CA-334": "Otro",
        "CA-335": "Sin anexo aún",
        "CA-336": "Mantener {code}",
        "CA-337": "Correos",
        "CA-338": "Representante",
        "CA-339": "Ocultar cliente",
        "CA-340": "Agregar correo",
        "CA-341": "Nombre",
        "CA-342": "País",
        "CA-343": "Número fiscal",
        "CA-344": "Dirección",
        "CA-345": "Moneda",
        "CA-346": "Igual",
        "CA-347": "Precios",
        "CA-348": "Cambiar nombre",
        "CA-349": "Unidades",
        "CA-350": "Categoría",
        "CA-351": "Unir con otro",
        "CA-352": "Ocultar",
        "CA-353": "Unir",
        "CA-354": "Cancelar",
        "CA-355": "Nueva categoría",
        "CA-356": "Mover a otro grupo",
        "CA-357": "Ocultas",
        "CA-358": "Mostrar",
        "CA-359": "Sí, unir",
        "CA-360": "Son distintos",
        "CA-361": "Saltar",
        "CA-362": "Más tarde",
        "CA-363": "Revisar dudas",
        "CA-364": "Ver resumen",
        "CA-365": "Agregar precio",
        "CA-366": "Corregir",
        "CA-367": "Otro proveedor",
        ANEXOS_LABEL: "Anexos",
        ANEXOS_REFUSAL: (
            "Un anexo lleva 4 números sin repetir y una dirección de hasta 120 caracteres; son hasta 8."
        ),
        "CA-368": "Revisar dudas ({n})",
        "CA-502": "Está oculta: la puedes mostrar desde Ocultas.",
        "CA-503": "— (opcional)",
        "CA-504": "sin verificar",
        "CA-505": "{facts} (revisado {checked})",
        "CA-506": "{name} (anexo {anexo})",
        "CA-507": "{name} (sin anexo)",
        "CA-508": "{count} · último precio {month}",
        "CA-509": "Aún no hay contactos.",
        "CA-510": "Aún no hay sedes.",
        "CA-511": "correos y representante",
        "CA-512": "Aún no hay correos.",
        "CA-513": "También escrito como: {names}",
        "CA-514": "y {count} más",
        "CA-515": "Sin precios aún.",
        "CA-516": "{name} · precios",
        "CA-517": "· {amount} · {month} · corregido por {name} el {day}",
        "CA-518": "…y {count} más.",
        "CA-519": "{group} (solo Gastos)",
        "CA-520": "{count} precios",
        "CA-521": "sin movimientos",
        "CA-522": "{title} ocultos",
        "CA-523": "Duda {position} de {total}",
        "CA-524": "Proveedor · {title}",
        "CA-525": "Cliente · {title}",
        "CA-526": "Producto · {title}",
        "CA-527": "Categoría · {title} (productos: {detail})",
        "CA-528": "verificación en SUNAT",
        "CA-529": "correo de cotizaciones",
        "CA-530": "contactos",
        "CA-531": "Cuántas cajas",
        "CA-532": "Cuántos paquetes",
        "CA-533": "Cuántas unidades",
        "CA-534": "escrito",
        "CA-535": "carga inicial",
        "CA-536": "factura",
        "CA-537": "cotización",
        "CA-538": "nombre anterior",
        "CA-539": "unido",
        "CA-540": "respuesta a {ref}",
        "CA-541": "factura {ref}",
        "CA-542": "escrito por {name}",
        "CA-543": "dirección pendiente",
        "CA-544": "unidad",
        "CA-545": "soles",
        "CA-546": "dólares",
        "CA-547": "euros",
        "CA-548": "solo debe tener números",
        "CA-549": "tiene {length} dígitos; debe tener {needed}",
        "CA-550": "el dígito verificador no cuadra",
        "CA-551": "Hora revisión SUNAT",
        "CA-552": "1 precio",
        "CA-553": "Historial",
        "CA-554": "Restaurar versión",
        "CA-555": "Sí, restaurar",
        "CA-556": "Historial de {name}. Toca un cambio para verlo; el de arriba es el último.",
        "CA-557": (
            "{name} · {when}, por {who}.\nQué pasó: {what}.\nCampos distintos del cambio anterior: {count}."
        ),
        "CA-558": (
            "¿Restauro «{name}» como estaba el {when}? "
            "Se guarda como un cambio nuevo en el historial; no se borra nada."
        ),
        "CA-559": "Restauré «{name}» como estaba el {when}.",
        "CA-560": "Todavía no hay cambios guardados.",
        "CA-561": "No pude restaurarlo: otro registro ya usa su RUC o su nombre. No cambié nada.",
        "CA-562": "Últimos cambios del catálogo. Toca uno para verlo.",
        "CA-563": "creado",
        "CA-564": "editado",
        "CA-565": "quitado",
        "CA-566": "oculto",
        "CA-567": "mostrado",
        "CA-568": "unido",
        "CA-569": "separado",
        "CA-570": "restaurado",
        "CA-571": "inicial",
        "CA-572": "Ese RUC ya es {short_name} (gastos).",
        "CA-573": "Hacer proveedor",
        "CA-574": "Sin cargo",
        "CA-575": "Contacto {name} guardado.",
        "CA-576": "¿Qué correo quito?",
        "CA-577": "Quité {email}.",
        "CA-579": "Catálogo",
        "CA-580": "Catálogo, editando un cliente",
        "CA-581": "Catálogo, esperando tu confirmación para borrar un cliente",
        "CA-582": "Catálogo, esperando tu confirmación para unir dos productos",
        "CA-583": "Catálogo, viendo los precios",
        "CA-584": "Catálogo, eligiendo el proveedor de un precio",
        "CA-585": "Catálogo, corrigiendo un precio",
        "CA-586": "{step} ({name})",
        "CA-587": "{name}",
    },
    title=AREA_TITLES["catalogo"],
    kinds={
        RECHECK_AT_LABEL: LABEL,
        ANEXOS_LABEL: LABEL,
        "CA-301": LABEL,
        "CA-302": LABEL,
        "CA-303": LABEL,
        "CA-304": LABEL,
        "CA-305": LABEL,
        "CA-306": LABEL,
        "CA-307": LABEL,
        "CA-308": LABEL,
        "CA-309": LABEL,
        "CA-310": LABEL,
        "CA-311": LABEL,
        "CA-312": LABEL,
        "CA-313": LABEL,
        "CA-314": LABEL,
        "CA-315": LABEL,
        "CA-316": LABEL,
        "CA-317": LABEL,
        "CA-318": LABEL,
        "CA-319": LABEL,
        "CA-320": LABEL,
        "CA-321": LABEL,
        "CA-322": LABEL,
        "CA-323": LABEL,
        "CA-324": LABEL,
        "CA-325": LABEL,
        "CA-326": LABEL,
        "CA-327": LABEL,
        "CA-328": LABEL,
        "CA-329": LABEL,
        "CA-330": LABEL,
        "CA-331": LABEL,
        "CA-332": LABEL,
        "CA-333": LABEL,
        "CA-334": LABEL,
        "CA-335": LABEL,
        "CA-336": LABEL,
        "CA-337": LABEL,
        "CA-338": LABEL,
        "CA-339": LABEL,
        "CA-340": LABEL,
        "CA-573": LABEL,
        "CA-574": LABEL,
        "CA-341": LABEL,
        "CA-342": LABEL,
        "CA-343": LABEL,
        "CA-344": LABEL,
        "CA-345": LABEL,
        "CA-346": LABEL,
        "CA-347": LABEL,
        "CA-348": LABEL,
        "CA-349": LABEL,
        "CA-350": LABEL,
        "CA-351": LABEL,
        "CA-352": LABEL,
        "CA-353": LABEL,
        "CA-354": LABEL,
        "CA-355": LABEL,
        "CA-356": LABEL,
        "CA-357": LABEL,
        "CA-358": LABEL,
        "CA-359": LABEL,
        "CA-360": LABEL,
        "CA-361": LABEL,
        "CA-362": LABEL,
        "CA-363": LABEL,
        "CA-364": LABEL,
        "CA-365": LABEL,
        "CA-366": LABEL,
        "CA-367": LABEL,
        "CA-368": LABEL,
        "CA-501": MENU_DESCRIPTION,
        "CA-503": VALUE_WORD,
        "CA-504": VALUE_WORD,
        "CA-506": SUMMARY_LINE,
        "CA-507": SUMMARY_LINE,
        "CA-511": VALUE_WORD,
        "CA-516": SUMMARY_LINE,
        "CA-520": VALUE_WORD,
        "CA-521": VALUE_WORD,
        "CA-552": VALUE_WORD,
        "CA-522": SUMMARY_LINE,
        "CA-523": SUMMARY_LINE,
        "CA-524": SUMMARY_LINE,
        "CA-525": SUMMARY_LINE,
        "CA-526": SUMMARY_LINE,
        "CA-527": SUMMARY_LINE,
        "CA-528": VALUE_WORD,
        "CA-529": VALUE_WORD,
        "CA-530": VALUE_WORD,
        "CA-534": VALUE_WORD,
        "CA-535": VALUE_WORD,
        "CA-536": VALUE_WORD,
        "CA-537": VALUE_WORD,
        "CA-538": VALUE_WORD,
        "CA-539": VALUE_WORD,
        "CA-540": SUMMARY_LINE,
        "CA-541": SUMMARY_LINE,
        "CA-542": SUMMARY_LINE,
        "CA-543": VALUE_WORD,
        "CA-544": VALUE_WORD,
        "CA-545": VALUE_WORD,
        "CA-546": VALUE_WORD,
        "CA-547": VALUE_WORD,
        "CA-553": LABEL,
        "CA-554": LABEL,
        "CA-555": LABEL,
        "CA-563": VALUE_WORD,
        "CA-564": VALUE_WORD,
        "CA-565": VALUE_WORD,
        "CA-566": VALUE_WORD,
        "CA-567": VALUE_WORD,
        "CA-568": VALUE_WORD,
        "CA-569": VALUE_WORD,
        "CA-570": VALUE_WORD,
        "CA-571": VALUE_WORD,
        "CA-250": LABEL,
        "CA-251": LABEL,
        "CA-252": LABEL,
        "CA-253": LABEL,
        "CA-579": SUMMARY_LINE,
        "CA-580": SUMMARY_LINE,
        "CA-581": SUMMARY_LINE,
        "CA-582": SUMMARY_LINE,
        "CA-583": SUMMARY_LINE,
        "CA-584": SUMMARY_LINE,
        "CA-585": SUMMARY_LINE,
        "CA-586": SUMMARY_LINE,
        "CA-587": LABEL,
    },
    samples={
        "a": ("el primer nombre", "Gaseosa Ejemplo 2 L"),
        "a_source": ("de dónde viene el primero", "Mayorista Ejemplo"),
        "address": ("la dirección", "Av. Ejemplo 123, Lima"),
        "aliases": ("sus otros nombres", "\nTambién: gaseosa 2L"),
        "amount": ("el precio", "S/ 25.00"),
        "b": ("el segundo nombre", "Gaseosa Ej. 2L"),
        "b_source": ("de dónde viene el segundo", "Bodega Ejemplo"),
        "bank": ("la cuenta del proveedor", "cuenta registrada"),
        "branches": ("las sedes", "1 sede"),
        "categories": ("las categorías", "Bebidas"),
        "category": ("la categoría", "Bebidas"),
        "code": ("el anexo que tiene", "0001"),
        "condicion": ("la condición en SUNAT", "habido"),
        "contacts": ("los contactos", "2 contactos"),
        "count": ("cuántos son", "12"),
        "country": ("el país", "Chile"),
        "currency": ("la moneda", "USD"),
        "currency_word": ("la moneda en palabras", "soles"),
        "customers": ("cuántos clientes", "4"),
        "descriptions": ("cuántas descripciones", "340"),
        "done": ("cuántas respondiste", "3"),
        "doubts": ("cuántas dudas", "5"),
        "emails": ("los correos", "compras@ejemplo.com"),
        "estado": ("el estado en SUNAT", "activo"),
        "export": ("la unidad de exportación", "caja"),
        "export_unit": ("la unidad de exportación", "caja"),
        "factor": ("cuántas unidades entran", "6"),
        "flag": ("el aviso del proveedor, si hay", "⚠ "),
        "email": ("el correo", "compras@example.com"),
        "group": ("el grupo", "Productos"),
        "history": ("lo que tiene guardado", "3 precios"),
        "how_many": ("lo que se pregunta contar", "Cuántas botellas"),
        "identity": ("el nombre y RUC", "Mayorista Ejemplo"),
        "kept": ("el nombre que queda", "Gaseosa Ejemplo 2 L"),
        "left": ("cuántas faltan", "2"),
        "legal_name": ("la razón social", "MAYORISTA EJEMPLO S.A.C."),
        "line": ("el dato", "Mayorista Ejemplo · S/ 25.00"),
        "lines": ("la lista", "\n· Gaseosa Ejemplo 2 L"),
        "list": ("la lista", "Proveedores"),
        "member": ("el nombre que se separa", "Gaseosa Ej. 2L"),
        "missing": ("lo que falta", "correo"),
        "month": ("el mes", "noviembre 2026"),
        "name": ("el nombre", "Gaseosa Ejemplo 2 L"),
        "step": ("dónde estaba la conversación", "Catálogo, viendo los precios"),
        "names": ("cuántos nombres", "2"),
        "note": ("una nota, si hay", "\nEstá oculta."),
        "other": ("el producto parecido", "Gaseosa Ej. 2L"),
        "period": ("los meses leídos", "enero – noviembre 2026"),
        "limit": ("cuántos correos como máximo", "9"),
        "prices": ("cuántos precios", "120"),
        "products": ("cuántos productos", "80"),
        "purchase": ("la unidad de compra", "caja"),
        "purchase_unit": ("la unidad de compra", "caja"),
        "quote_email": ("el correo para cotizar", "ventas@ejemplo.com"),
        "reason": ("por qué no vale", "le faltan dígitos"),
        "reps": ("los representantes", "Rosa Díaz"),
        "role": ("su cargo", "ventas"),
        "ruc": ("el RUC", "20000000001"),
        "scans": ("cuántos PDF o imágenes", "7"),
        "short_name": ("el nombre corto", "Mayorista Ejemplo"),
        "since": ("desde cuándo", "marzo 2026"),
        "skipped": ("cuántos archivos", "1"),
        "source": ("de dónde viene", "factura"),
        "sunat": ("lo que dice SUNAT", "activo, habido"),
        "supplier": ("el proveedor", "Mayorista Ejemplo"),
        "suppliers": ("cuántos proveedores", "15"),
        "tax": ("el número tributario, si hay", " · ID 123456"),
        "terms": ("las condiciones", "pago a 30 días"),
        "text": ("lo que escribiste", "gaseosa"),
        "title": ("la lista que ves", "Proveedores"),
        "total": ("cuántas eran", "5"),
        "unit": ("la unidad", "caja"),
        "unverified": ("cuántos sin verificar", "2"),
        "value": ("el valor actual", "S/ 25.00"),
        "verified": ("cuántos verificados", "13"),
        "n": ("cuántas dudas hay", "3"),
        "anexo": ("el código del anexo", "0001"),
        "checked": ("cuándo se revisó", "28/11"),
        "day": ("qué día", "28/11"),
        "when": ("cuándo", "28/11 14:05"),
        "who": ("quién", "denilson"),
        "what": ("qué pasó", "editado"),
        "detail": ("cuántos productos tiene", "2"),
        "facts": ("lo que dice SUNAT", "activo, habido"),
        "length": ("cuántos dígitos tiene", "10"),
        "needed": ("cuántos debe tener", "11"),
        "position": ("qué número de duda", "1"),
        "ref": ("el documento", "F001-12"),
        "CA-506.name": ("el nombre de la sede", "Almacén Norte"),
        "CA-507.name": ("el nombre de la sede", "Almacén Norte"),
        "CA-517.name": ("quién lo corrigió", "Rosa Díaz"),
        "CA-542.name": ("quién lo escribió", "Rosa Díaz"),
        "CA-513.names": ("los otros nombres", '"gaseosa 2L"'),
        "CA-524.title": ("el proveedor", "Mayorista Ejemplo"),
        "CA-525.title": ("el cliente", "Importadora Ejemplo"),
        "CA-526.title": ("el producto", "Gaseosa Ejemplo 2 L"),
        "CA-527.title": ("la categoría", "Bebidas"),
        "CA-136.name": ("el nombre del contacto", "Rosa Díaz"),
        "CA-143.name": ("el nombre de la sede", "Almacén Norte"),
        "CA-157.name": ("el nombre del cliente", "Importadora Ejemplo"),
        "CA-157.address": ("la dirección del cliente", "Calle Ejemplo 45, Santiago"),
        "CA-192.name": ("la categoría", "Bebidas"),
        "CA-193.name": ("la categoría", "Bebidas"),
        "CA-175.other": ("el producto que ya tiene ese nombre", "Gaseosa Ej. 2L"),
    },
)
