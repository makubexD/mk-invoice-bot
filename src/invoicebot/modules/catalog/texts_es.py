"""The catalog module's Spanish texts: its ``CA-`` catalog (R-K5)."""

from invoicebot.kernel.registry import AREA_TITLES
from invoicebot.kernel.text_check import MENU_DESCRIPTION
from invoicebot.kernel.texts import Catalog

SUPPLIERS = "Proveedores"
CUSTOMERS = "Clientes"
PRODUCTS = "Productos"
CATEGORIES = "Categorías"
BACK = "Volver"
EXIT = "Salir"
MORE = "Más"
HIDDEN = "Ocultos"
NEW_SUPPLIER = "Nuevo proveedor"
NEW_CUSTOMER = "Nuevo cliente"
NEW_PRODUCT = "Nuevo producto"
CREATE_PRODUCT = "Crear producto"
SEARCH_SIMILAR = "Buscar parecido"

#: How a search result line is named, by the kind of record.
HIT_LINES = {
    "supplier": "Proveedor · {title}",
    "customer": "Cliente · {title}",
    "product": "Producto · {title}",
    "category": "Categoría · {title} ({detail})",
}


KEEP_ANYWAY = "Guardar igual"
DROP = "No guardar"
TYPE_ANOTHER = "Escribir otro"
DONE = "Listo"
ADD_CONTACT = "Agregar contacto"
EDIT_OR_REMOVE = "Editar o quitar"
REMOVE = "Quitar"
PRODUCT_NAMES = "Otros nombres"
SEPARATE = "Separar"
MAKE_PRODUCT = "Hacer producto"
SEE_CARD = "Ver ficha"
MARKED = "✓ {name}"
NO_ADDRESS = "dirección pendiente"
#: What a just-saved supplier can still lack (CA-011), in the order shown.
MISSING = {
    "verification": "verificación en SUNAT",
    "quote_email": "correo de cotizaciones",
    "contacts": "contactos",
}

#: The supplier card's rows, in the order shown (A3).
CARD_EDIT = "Editar"
CARD_CONTACTS = "Contactos"
CARD_BRANCHES = "Sedes"
CARD_CATEGORIES = CATEGORIES
CARD_PRODUCTS = "Productos y precios"
CARD_QUOTE_EMAIL = "Correo cotizaciones"
CARD_TERMS = "Moneda y términos"
CARD_BANK = "Cuenta bancaria"
CARD_HIDE = "Ocultar proveedor"
#: The pieces the card and the contact and branch lists are built from.
PIECES = {
    "category_in_group": "{name} ({group})",
    "other_name": "{name} ({source})",
    "name_hidden": " Está oculta: la puedes mostrar desde Ocultas.",
    # What the Menú says beside the command.
    "menu_title": "CA-501",
    "empty": "—",
    "no_bank": "— (opcional)",
    "flag_line": "⚠ {mark}\n",
    "named_ruc": "{legal_name} · RUC {ruc}",
    "bare_ruc": "RUC {ruc}",
    "sunat_unverified": "sin verificar",
    "sunat_checked": "{facts} (revisado {checked})",
    "bank_line": "{bank} ···{last}",
    "contact_with_role": "{name} ({role})",
    "branch_with_anexo": "{name} (anexo {anexo})",
    "branch_no_anexo": "{name} (sin anexo)",
    "last_price": "{count} · último precio {month}",
    "no_contacts": "Aún no hay contactos.",
    "no_branches": "Aún no hay sedes.",
    "detail_separator": " · ",
    "anexo_line": "{code} · {address}",
    "tax_clause": " · {label} {tax_id}",
    "new_customer_missing": "correos y representante",
    "no_emails": "Aún no hay correos.",
    "quoted": '"{text}"',
    "also_written": "También escrito como: {names}\n",
    "price_line": "{supplier} · {amount} ({month})",
    "more_prices": "y {count} más",
    "no_prices": "Sin precios aún.",
    "prices_heading": "{name} · precios",
    "history_price": "· {amount} · {month} · {source}",
    "corrected_price": "· {amount} · {month} · corregido por {name} el {day}",
    "more_rows": "…y {count} más.",
    "price_row": "{supplier} {amount}",
    "price_choice": "{supplier} · {amount} · {month}",
    "category_count": "{name} ({count})",
    "expenses_group": "{group} (solo Gastos)",
    "history_prices": "{count} precios",
    "no_history": "sin movimientos",
    "hidden_title": "{title} ocultos",
    "doubt_heading": "Duda {position} de {total}",
    "alias_source": "{label}, {month}",
}
#: The answer that clears the payment terms (CA-125).
NO_ANSWER = "no"

ADD_BRANCH = "Agregar sede"
OTHER = "Otro"
NO_BRANCH_ANEXO = "Sin anexo aún"
KEEP_ANEXO = "Mantener {code}"
#: The roles offered for a new contact (CA-132).
CONTACT_ROLES = ("Ventas", "Despacho")
#: What a branch can offer (CA-140), in the order shown.
BRANCH_SERVICES = ("Carga de contenedor", "Paletizado", "Almacenaje")

#: The customer card's rows, in the order shown (A4).
EMAILS = "Correos"
REPRESENTATIVE = "Representante"
HIDE_CUSTOMER = "Ocultar cliente"
ADD_EMAIL = "Agregar correo"
#: The countries offered before "Otro" (R-C10).
COUNTRIES = ("España", "Estados Unidos")
#: The currencies a customer is offered, in this order (CA-155).
CUSTOMER_CURRENCIES = ("USD", "EUR", "PEN")
#: The rows of "Editar": the field each one asks again, in the order a new customer is asked.
CUSTOMER_FIELDS = {
    "name": "Nombre",
    "country": "País",
    "tax": "Número fiscal",
    "address": "Dirección",
    "currency": "Moneda",
}
#: The country whose tax number is called NIF; the others' is a VAT number.
NIF_COUNTRY = COUNTRIES[0]
TAX_LABELS = {"nif": "NIF", "vat": "VAT"}


#: The units a product is bought in, as rows; each is stored lower-cased (R-C12).
PURCHASE_UNITS = ("Caja", "Paquete", "Unidad")
#: How CA-167 counts each of them.
HOW_MANY = {"caja": "Cuántas cajas", "paquete": "Cuántos paquetes", "unidad": "Cuántas unidades"}
#: How a product can be exported: like it is bought, in a master carton, or in another unit.
SAME_UNIT = "Igual"
MASTER_CARTON = "Caja master"
PACKED_UNIT = "{unit} x{factor}"


#: The product card's rows, in the order shown (A5).
PRODUCT_PRICES = "Precios"
PRODUCT_RENAME = "Cambiar nombre"
PRODUCT_UNITS = "Unidades"
PRODUCT_CATEGORY = "Categoría"
PRODUCT_MERGE = "Unir con otro"
PRODUCT_HIDE = "Ocultar"
MERGE = "Unir"
CANCEL = "Cancelar"


NEW_CATEGORY = "Nueva categoría"
RENAME_CATEGORY = "Cambiar nombre"
MOVE_CATEGORY = "Mover a otro grupo"
HIDE_CATEGORY = "Ocultar"
HIDDEN_CATEGORIES = "Ocultas"


#: Confirms hiding a record (CA-012), and what a hidden one's card offers instead.
HIDE = "Ocultar"
SHOW = "Mostrar"


#: The rows under a doubt (CA-020).
SAME_PRODUCT = "Sí, unir"
DISTINCT_PRODUCTS = "Son distintos"
SKIP = "Saltar"
LATER = "Más tarde"
#: The buttons under the load report (CA-030, R-C24).
LOAD_REVIEW = "Revisar dudas"
LOAD_SUMMARY = "Ver resumen"
#: Where a product's first name came from (CA-020), by alias source.
ALIAS_SOURCES = {
    "typed": "escrito",
    "first_load": "carga inicial",
    "invoice": "factura",
    "quotation": "cotización",
    "rename": "nombre anterior",
    "merge": "unido",
}


ADD_PRICE = "Agregar precio"
FIX_PRICE = "Corregir"
OTHER_SUPPLIER = "Otro proveedor"
#: What a price is quoted per when the product says no purchase unit.
UNKNOWN_UNIT = "unidad"
#: Where a price came from (R-C17), as its line says it.
PRICE_SOURCES = {
    "quotation": "respuesta a {ref}",
    "invoice": "factura {ref}",
    "typed": "escrito por {name}",
    "first_load": "carga inicial",
}


def review_doubts(count: int) -> str:
    """Return the home's row for the doubts still open."""
    return f"Revisar dudas ({count})"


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
        "CA-012": "Deja de salir en las listas. Su historial ({history}) se queda. ¿Oculto?",
        "CA-013": 'No tengo "{text}". ¿Lo creo?',
        "CA-014": "Creado en {category}. Compra: {purchase_unit} · Exporta: {export_unit}.",
        "CA-015": (
            'Queda "{kept}". El otro nombre pasa a alias y sus {prices} precios se suman al historial. ¿Unir?'
        ),
        "CA-016": "Guardado: {supplier} · {amount} · {month} · {source}.",
        "CA-020": '¿Son el mismo producto?\nA · "{a}" ({a_source})\nB · "{b}" ({b_source})',
        "CA-021": (
            'Unidos como "{kept}". Los dos nombres quedan como alias; la próxima vez lo reconozco solo.'
        ),
        "CA-022": (
            "Respondiste {done} de {total}. Las otras {left} siguen como productos aparte "
            "y están en Catálogo → Revisar dudas."
        ),
        "CA-030": (
            "Terminé de leer tu Drive ({period}):\n"
            "· {suppliers} proveedores, {verified} verificados en SUNAT\n"
            "· {descriptions} descripciones → {products} productos\n"
            "· {prices} precios con su origen\n"
            "· {doubts} dudas: ¿son el mismo producto?\n"
            "· {skipped} archivos que no pude leer\n"
            "· {scans} PDF o imágenes, que no leo"
        ),
        "CA-031": (
            "Carga inicial de tu Drive:\n"
            "· {suppliers} proveedores, {unverified} sin verificar en SUNAT\n"
            "· {products} productos con {names} nombres\n"
            "· {prices} precios de la carga\n"
            "· {doubts} dudas abiertas"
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
        "CA-213": "¿Quito a {name}? Desde el chat no se puede recuperar; habría que agregarlo de nuevo.",
        "CA-214": "Quité a {name}.",
        "CA-215": "¿Qué sede quieres editar o quitar?",
        "CA-216": (
            "¿Quito la sede {name}? Desde el chat no se puede recuperar; habría que agregarla de nuevo."
        ),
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
        "CA-241": (
            "No encuentro el RUC {ruc} en el padrón de SUNAT de esta semana; puede ser nuevo. "
            '¿Cómo se llama? Lo guardo como "sin verificar" y lo reviso cuando llegue el padrón nuevo.'
        ),
        "CA-501": "Catálogo de proveedores, clientes y productos",
    },
    title=AREA_TITLES["catalogo"],
    kinds={
        "CA-501": MENU_DESCRIPTION,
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
        "names": ("cuántos nombres", "2"),
        "note": ("una nota, si hay", "\nEstá oculta."),
        "other": ("el producto parecido", "Gaseosa Ej. 2L"),
        "period": ("los meses leídos", "enero – noviembre 2026"),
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
        "CA-136.name": ("el nombre del contacto", "Rosa Díaz"),
        "CA-143.name": ("el nombre de la sede", "Almacén Norte"),
        "CA-157.name": ("el nombre del cliente", "Importadora Ejemplo"),
        "CA-157.address": ("la dirección del cliente", "Calle Ejemplo 45, Santiago"),
        "CA-192.name": ("la categoría", "Bebidas"),
        "CA-193.name": ("la categoría", "Bebidas"),
    },
)
