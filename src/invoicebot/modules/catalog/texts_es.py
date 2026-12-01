"""The catalog module's Spanish texts: its ``CA-`` catalog (R-K5)."""

from invoicebot.kernel.texts import Catalog

#: The heading's record on the catalog's screens, and the title of the button that opens it.
TITLE = "Catálogo"

SUPPLIERS = "Proveedores"
CUSTOMERS = "Clientes"
PRODUCTS = "Productos"
CATEGORIES = "Categorías"
BACK = "Volver"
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
#: The pieces of the card's lines (CA-120).
EMPTY = "—"
NO_BANK = "— (opcional)"
FLAG_LINE = "⚠ {mark}\n"
NAMED_RUC = "{legal_name} · RUC {ruc}"
BARE_RUC = "RUC {ruc}"
SUNAT_UNVERIFIED = "sin verificar"
SUNAT_CHECKED = "{facts} (revisado {checked})"
BANK_LINE = "{bank} ···{last}"
CONTACT_WITH_ROLE = "{name} ({role})"
BRANCH_WITH_ANEXO = "{name} (anexo {anexo})"
BRANCH_NO_ANEXO = "{name} (sin anexo)"
LAST_PRICE = "{count} · último precio {month}"
#: The answer that clears the payment terms (CA-125).
NO_ANSWER = "no"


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
    },
)
