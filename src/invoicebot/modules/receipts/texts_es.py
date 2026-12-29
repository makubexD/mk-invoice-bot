"""The receipts module's texts: the sender's questions and the admin's approval (spec section 3)."""

from invoicebot.kernel.text_check import LABEL, MENU_DESCRIPTION, ROW_DESCRIPTION, SUMMARY_LINE
from invoicebot.kernel.texts import Catalog

ASK_PAID = "RC-003"
BUTTON_PAID = "RC-004"
BUTTON_NOT_PAID = "RC-005"
ASK_REASON = "RC-006"
SENT = "RC-007"
SETTLED = "RC-008"
CARD = "RC-009"
CARD_NOT_PAID = "RC-010"
WARN_SENT_BY = "RC-011"
WARN_REGISTERED = "RC-012"
BUTTON_APPROVE = "RC-013"
BUTTON_REJECT = "RC-014"
ASK_CATEGORY = "RC-015"
ALREADY_FILED = "RC-016"
APPROVED_TO_REPAY = "RC-017"
APPROVED = "RC-018"
YOURS_APPROVED_TO_REPAY = "RC-019"
YOURS_APPROVED = "RC-020"
ASK_REJECTION = "RC-021"
BUTTON_NO_REASON = "RC-022"
YOURS_REJECTED = "RC-023"
REJECTED = "RC-024"
REPAID = "RC-025"
NOTHING_OPEN = "RC-026"
YOUR_LIST = "RC-027"
ADMIN_LIST = "RC-028"
SUMMARY_TO_REPAY = "RC-029"
SUMMARY_TO_APPROVE = "RC-030"
NOT_SAVED = "RC-031"
TO_REPAY = "RC-032"
ROW_ASKING = "RC-033"
ROW_PENDING = "RC-034"
ROW_TO_REPAY = "RC-035"
COMMAND_LIST = "RC-036"
ROW_TO_APPROVE = "RC-037"
BUTTON_PAY = "RC-038"
BUTTON_MORE = "RC-039"
WARN_TYPED = "RC-040"
WARN_UNCONFIRMED = "RC-041"
NO_CATEGORIES = "RC-042"
BUTTON_BACK = "RC-043"
BUTTON_LATER = "RC-044"
LATER = "RC-045"

_CARD_BODY = "{documento} de {proveedor}\nTotal: {total}\nPara: {motivo}{aviso}"

RECEIPTS = Catalog(
    "RC-",
    {
        ASK_PAID: "{documento} de {proveedor} por {total}. ¿La pagaste tú?",
        BUTTON_PAID: "Sí, la pagué",
        BUTTON_NOT_PAID: "No la pagué yo",
        ASK_REASON: "¿Para qué fue? Escríbelo en una línea.",
        SENT: "Enviado para aprobación. Te aviso cuando lo revisen.",
        SETTLED: "Eso ya está resuelto.",
        CARD: "{persona} pide reembolso\n" + _CARD_BODY,
        CARD_NOT_PAID: "{persona} envía un comprobante que no pagó\n" + _CARD_BODY,
        WARN_SENT_BY: "Ojo: ya lo envió {persona}.",
        WARN_REGISTERED: "Ojo: este documento ya está registrado.",
        BUTTON_APPROVE: "Aprobar",
        BUTTON_REJECT: "Rechazar",
        ASK_CATEGORY: "¿En qué categoría va el gasto?",
        ALREADY_FILED: "No se puede aprobar: ese documento ya está registrado.",
        APPROVED_TO_REPAY: "Aprobado: {gasto}. Por reembolsar a {persona}.",
        APPROVED: "Aprobado: {gasto}.",
        YOURS_APPROVED_TO_REPAY: "Aprobaron {documento}. Queda pendiente tu reembolso de {total}.",
        YOURS_APPROVED: "Aprobaron {documento}.",
        ASK_REJECTION: "¿Por qué lo rechazas? Escríbelo en una línea.",
        BUTTON_NO_REASON: "Sin motivo",
        YOURS_REJECTED: "Rechazaron {documento}.{motivo}",
        REJECTED: "Rechazado.",
        REPAID: "Te reembolsaron {total} por {documento}.",
        NOTHING_OPEN: "No hay comprobantes pendientes.",
        YOUR_LIST: "Tus comprobantes pendientes:",
        ADMIN_LIST: "Comprobantes por aprobar y por reembolsar:",
        SUMMARY_TO_REPAY: "Por reembolsar: {n}",
        SUMMARY_TO_APPROVE: "Comprobantes por aprobar: {n}",
        NOT_SAVED: "No pude guardarlo en la carpeta. Inténtalo en un momento.",
        TO_REPAY: (
            "{persona}: {documento} de {proveedor}, {total}. Para: {motivo}\n"
            "Paga desde el gasto, con el comprobante de la transferencia."
        ),
        ROW_ASKING: "Falta tu respuesta",
        ROW_PENDING: "En revisión",
        ROW_TO_REPAY: "Por reembolsar",
        COMMAND_LIST: "Comprobantes por reembolsar",
        ROW_TO_APPROVE: "Por aprobar",
        BUTTON_PAY: "Registrar pago",
        BUTTON_MORE: "Más categorías",
        WARN_TYPED: "Ojo: quien lo envió escribió datos a mano. Compáralos con el archivo.",
        WARN_UNCONFIRMED: "Ojo: SUNAT no confirmó este documento.",
        NO_CATEGORIES: (
            "Aún no hay categorías. Crea una en Catálogo → Categorías y vuelve a tocar «Aprobar». "
            "El comprobante sigue por aprobar."
        ),
        BUTTON_BACK: "Volver",
        BUTTON_LATER: "Después",
        LATER: "Queda pendiente. Toca uno de los botones del mensaje cuando quieras.",
        "RC-046": "Reembolsos",
        "RC-047": "Reembolsos, esperando para qué fue el gasto",
        "RC-048": "Reembolsos, esperando el motivo del rechazo",
        "RC-050": "{step}, de {documento}",
        "RC-051": "Seguir con el recibo",
    },
    title="Recibos",
    kinds={
        **dict.fromkeys(
            (
                BUTTON_PAID,
                BUTTON_NOT_PAID,
                BUTTON_APPROVE,
                BUTTON_REJECT,
                BUTTON_NO_REASON,
                BUTTON_PAY,
                BUTTON_MORE,
                BUTTON_BACK,
                BUTTON_LATER,
            ),
            LABEL,
        ),
        **dict.fromkeys((ROW_ASKING, ROW_PENDING, ROW_TO_REPAY, ROW_TO_APPROVE), ROW_DESCRIPTION),
        **dict.fromkeys((SUMMARY_TO_REPAY, SUMMARY_TO_APPROVE), SUMMARY_LINE),
        COMMAND_LIST: MENU_DESCRIPTION,
        "RC-046": SUMMARY_LINE,
        "RC-047": SUMMARY_LINE,
        "RC-048": SUMMARY_LINE,
        "RC-050": SUMMARY_LINE,
        "RC-051": LABEL,
    },
    samples={
        "step": ("dónde estaba la conversación", "Reembolsos, esperando para qué fue el gasto"),
        "documento": ("el comprobante", "Factura F001-12"),
        "proveedor": ("quien lo emitió", "FERRETERIA DEMO SAC"),
        "total": ("el importe", "S/ 45.00"),
        "persona": ("quien lo envió", "Ana"),
        "motivo": ("para qué fue, o por qué se rechaza", "Cinta para el taller"),
        "aviso": ("las advertencias, si las hay", "\nOjo: este documento ya está registrado."),
        "gasto": ("el número del gasto", "G-2026-12-04"),
        "n": ("cuántos", "2"),
    },
)
