"""The kernel's Spanish text catalog (R-K5)."""

from invoicebot.kernel.texts import Catalog

KERNEL = Catalog(
    "K-",
    {
        "K-001": "No pude completar eso. Ya quedó registrado el error; intenta de nuevo en un momento.",
        "K-002": "No tienes acceso a {area}.",
        "K-003": "Este enlace ya no sirve. Pide uno nuevo al administrador.",
        "K-004": "Saliste de {area}.",
    },
)
