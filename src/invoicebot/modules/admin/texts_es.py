"""The admin module's Spanish texts: its ``AD-`` catalog and its button labels (R-K5, R-K18)."""

from invoicebot.kernel.texts import Catalog

ADMIN_CATALOG = Catalog(
    "AD-",
    {
        "AD-001": "¿Qué quieres ver?",
        "AD-002": "Personas: {lines}",
        "AD-003": "¿De quién son los permisos?",
        "AD-004": "{name} tiene: {areas}.",
        "AD-005": "Listo: {name} ahora tiene {area}.",
        "AD-006": "Listo: {name} ya no tiene {area}.",
        "AD-007": "El administrador siempre tiene todas las áreas.",
    },
)

MENU_TITLE = "Personas y permisos"
PEOPLE = "Personas"
PERMISSIONS = "Permisos"
EXIT = "Salir"
MORE = "Más"
GIVE = "Dar {area}"
TAKE = "Quitar {area}"
NO_AREAS = "sin áreas"
MORE_PEOPLE = "\n…y {count} más."
