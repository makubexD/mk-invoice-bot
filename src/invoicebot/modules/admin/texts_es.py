"""The admin module's Spanish texts: its ``AD-`` catalog and its button labels (R-K5, R-K18)."""

from invoicebot.kernel.registry import AREA_TITLES
from invoicebot.kernel.texts import Catalog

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
        "AD-013": "¿Cuál es el WhatsApp de {name}? Escríbelo con código de país, por ejemplo 51987654321.",
        "AD-014": "Ese número no sirve. Escribe solo dígitos, con código de país.",
        "AD-015": "Ese número ya está en el bot.",
        "AD-016": "Listo: {name} ya puede escribir al bot desde {number}.",
        "AD-017": "{name} ya está en el bot.",
        "AD-018": "¿Qué quieres hacer con los permisos?",
        "AD-019": "¿El trabajo de quién?",
        "AD-020": "¿Quién queda a cargo del trabajo de {name}?",
        "AD-021": "¿Hasta qué fecha? Escríbela así: 15/12.",
        "AD-022": "Esa fecha no sirve. Escribe una desde hoy y dentro de 6 meses, así: 15/12.",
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
    },
    title=AREA_TITLES["admin"],
    samples={
        "area": ("el área que cambia", "Gastos"),
        "areas": ("las áreas", "Ventas y Compras"),
        "covers": ("los encargos que tiene, si hay", "\nA cargo de Luis hasta el 20/12."),
        "date": ("la fecha en que termina", "20/12"),
        "holder": ("quien queda a cargo", "Luis"),
        "lines": ("la lista de personas", "Ana, Luis"),
        "link": ("el enlace de invitación", "https://t.me/ejemplo_bot?start=inv-ABCD2345"),
        "name": ("el nombre de la persona", "Ana"),
        "number": ("su número de WhatsApp", "51987654321"),
    },
)

MENU_TITLE = "Personas y permisos"
PEOPLE = "Personas"
PERMISSIONS = "Permisos"
EXIT = "Salir"
MORE = "Más"
GIVE = "Dar {area}"
TAKE = "Quitar {area}"
INVITE = "Invitar"
TELEGRAM = "Telegram"
WHATSAPP = "WhatsApp"
CHOSEN = "✓ {area}"
DONE = "Listo"
VIEW_PERMISSIONS = "Ver permisos"
LEAVE_IN_CHARGE = "Dejar a cargo"
CONFIRM = "Confirmar"
CHANGE = "Cambiar"
END_COVER = "Terminar encargo"
COVER_LINE = "\nA cargo de {name} hasta el {date}."
MORE_PEOPLE = "\n…y {count} más."
