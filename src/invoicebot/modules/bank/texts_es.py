"""The bank module's Spanish texts: its ``BA-`` catalog and the pieces around it (R-K5, spec §4)."""

from invoicebot.kernel.text_check import LABEL
from invoicebot.kernel.texts import Catalog

#: Button and row titles; each fits a channel button (R-K16).
STATEMENTS = "Estados de cuenta"
SEND = "Enviar estados"
LATER = "Recordarme mañana"
FOLDER = "Ver carpeta"

#: The ``{action}`` of BA-002 and BA-011: whether a password was removed.
ACTION_UNLOCKED = "Quité la clave y lo guardé como"
ACTION_PLAIN = "Lo guardé como"

#: The bank lines of GA-023 (R-G34, E-D038): ``title`` is ``Banco A · PEN``; amounts are money texts.
BANK_LINE_SAME = "\n{title}: entradas {amount_in} y salidas {amount_out}, igual que el estado de cuenta."
BANK_LINE_DIFFERS = "\n✗ {title}: el libro difiere del estado de cuenta en {diffs}."
BANK_LINE_MISSING = "\n✗ {title}: falta el estado de cuenta."
BANK_LINE_UNREADABLE = "\n✗ {title}: no pude leer los totales."

#: The pieces of ``{diffs}``, joined by ``DIFF_JOINER`` when both sides differ (D12).
DIFF_IN = "entradas {amount}"
DIFF_OUT = "salidas {amount}"
DIFF_JOINER = " y "

BANK = Catalog(
    "BA-",
    {
        "BA-001": "Faltan {n}:\n{lines}\nEnvíamelos como PDF, en cualquier orden.",
        "BA-002": "{account} · {month} {year}. {action} {name}.\nFaltan {n}.",
        "BA-003": "Faltan {n} estados de cuenta anteriores además de {month}:\n{lines}",
        "BA-004": "Están todos los estados de cuenta hasta {month}.",
        "BA-005": "No pude abrirlo con las claves guardadas. Envíamelo sin clave.",
        "BA-006": "Este PDF no parece un estado de cuenta de tus cuentas.",
        "BA-007": "Es de {account}, pero su periodo ({period}) no es un mes completo. Envíame el del mes.",
        "BA-008": "Ya tenía {name}. No cambié nada.",
        "BA-009": "La moneda del PDF ({currency}) no es la de {account}.",
        "BA-010": "Carpeta de los estados de cuenta: {link}",
        "BA-011": (
            "{account} · {month} {year}. {action} {name}.\nYa están todos los estados de cuenta hasta {last}."
        ),
        "BA-012": "Carpeta de estados",
    },
    kinds={"BA-012": LABEL},
    title=STATEMENTS,
    samples={
        "account": ("la cuenta", "Cuenta soles"),
        "action": ("lo que se hizo con el archivo", "Guardado como"),
        "currency": ("la moneda del PDF", "USD"),
        "last": ("el último mes completo", "noviembre"),
        "lines": ("los estados que faltan", "· Cuenta soles: octubre"),
        "link": ("el enlace a la carpeta", "https://drive.google.com/ejemplo"),
        "month": ("el mes del estado", "noviembre"),
        "n": ("cuántos faltan", "2"),
        "name": ("el nombre del archivo", "2026-11_soles.pdf"),
        "period": ("el periodo que dice el PDF", "01/11 al 15/11"),
        "year": ("el año", "2026"),
    },
)
