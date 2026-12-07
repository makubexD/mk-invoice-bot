"""The kernel's Spanish text catalog (R-K5), its area-list words and its Menú description."""

from invoicebot.kernel.texts import Catalog

KERNEL = Catalog(
    "K-",
    {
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
    },
)

NO_AREAS = "sin áreas"
AND = " y "

#: Describes ``ayuda`` in the Menú of a database person with no module commands (R-K15).
AYUDA_MENU_DESCRIPTION = "Ver qué puedes hacer"

#: R-G26: what the file question calls the file, and its answer buttons.
FILE_PHOTO = "la foto"
FILE_OTHER = "el archivo"
BUTTON_ATTACH_HERE = "Adjuntar aquí"
BUTTON_IS_INVOICE = "Es una factura"
BUTTON_ATTACH = "Adjuntar"
BUTTON_DISCARD = "Descartar"
