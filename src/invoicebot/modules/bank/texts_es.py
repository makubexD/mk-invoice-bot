"""The bank module's Spanish texts: its ``BA-`` catalog and the pieces around it (R-K5, spec §4)."""

from invoicebot.kernel.text_check import LABEL, SUMMARY_LINE, VALUE_WORD
from invoicebot.kernel.texts import Catalog
from invoicebot.modules.bank.lines import Figure

#: The area's name, on the button /admin opens it with (E-D201: not a text).
STATEMENTS = "Estados de cuenta"

#: Each constant below holds the id of its text, read from the effective texts (R-A3).
SEND = "BA-101"
LATER = "BA-102"
FOLDER = "BA-103"
#: The button that closes the bank's waiting step (R-K46).
EXIT = "BA-107"
#: The button that lists the bank lines still open (R-G45).
PENDING = "BA-026"
#: The piece of BA-003 for when the last closed month is missing too.
ALSO_LAST = "BA-017"
#: The question and note of a statement sent with no step open (R-G54).
OFFER_QUESTION = "BA-060"
OFFER_RELEASED = "BA-061"
#: The button that files a held statement as a statement (R-G54).
OFFER_YES = "BA-062"
#: ``{action}`` of BA-002 and BA-011: whether a password was removed.
ACTION_UNLOCKED = "BA-501"
ACTION_PLAIN = "BA-502"
#: The file was already in Drive, so nothing was saved.
ACTION_IN_DRIVE = "BA-512"
#: The bank lines of GA-023 (R-G34, E-D038): ``title`` is ``Banco A · PEN``.
BANK_LINE_SAME = "BA-503"
BANK_LINE_DIFFERS = "BA-504"
BANK_LINE_MISSING = "BA-505"
BANK_LINE_UNREADABLE = "BA-506"
#: The pieces of ``{diffs}`` (D12).
DIFF_IN = "BA-507"
DIFF_OUT = "BA-508"
#: Closes a list that was cut (spec §4).
MORE_LINES = "BA-509"
CURRENCY_WORDS = {"PEN": "BA-510", "USD": "BA-511"}
#: ``{figure}`` of BA-024: which of the statement's totals the lines miss (R-G42).
FIGURE_NAMES: dict[Figure, str] = {
    "in": "BA-513",
    "out": "BA-514",
    "closing": "BA-515",
    "movements": "BA-516",
}

BANK = Catalog(
    "BA-",
    {
        "BA-001": (
            "Faltan por enviar ({n}):\n{lines}\nEnvíamelos como PDF o juntos en un .zip, en cualquier orden."
        ),
        "BA-002": "{account} · {month} {year}. {action} {name}.\nPor enviar: {n}.",
        "BA-003": "Faltan estados de cuenta de meses anteriores ({n}){also}:\n{lines}",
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
        "BA-013": "Aviso estados: día",
        "BA-014": "Aviso estados: hora",
        "BA-015": "Cuenta {code}",
        "BA-016": "Ese código del libro ya lo usa otra cuenta o el efectivo, o el texto no es válido.",
        "BA-017": "además de {month}",
        "BA-018": (
            "Están todos los estados hasta {month}, pero falta registrar sus totales:\n{lines}\n"
            "Envía el PDF para registrarlos."
        ),
        "BA-019": "Segundo aviso: hora",
        "BA-020": "¿Cerrar sin estado de cuenta?",
        "BA-021": (
            "{account} · {months} queda sin estado.\n"
            'Sus ITF calculados quedan "sin verificar". Si envías el PDF después, los reviso.'
        ),
        "BA-022": "Listo: cerré sin estado de cuenta {account} · {months}.",
        "BA-023": "Ya tenía {name}. Ahora leí sus movimientos: {count}.",
        "BA-024": (
            "{account} · {period}. Guardé el PDF, pero no escribí nada en el libro: "
            "las líneas no suman los totales del estado.\n{figure}: líneas {lines}, estado {total}."
        ),
        "BA-025": (
            "{account} · {period}. Guardé el PDF, pero no escribí nada en el libro: "
            "no pude leer los totales del estado."
        ),
        "BA-026": "Pendientes ({n})",
        "BA-027": (
            "{account} · {period}. Volvieron a enviar el estado y sigo sin escribir nada en el libro: "
            "las líneas no suman los totales del estado.\n{figure}: líneas {lines}, estado {total}."
        ),
        "BA-028": (
            "{account} · {period}. Volvieron a enviar el estado y sigo sin escribir nada en el libro: "
            "no pude leer los totales del estado."
        ),
        "BA-029": (
            "{account} · {period}. No pude leer la copia de {name} en Drive y no escribí nada en el libro. "
            "Envíame el PDF otra vez."
        ),
        "BA-030": (
            "{account} · {period}. Leí la copia guardada y no escribí nada en el libro: "
            "las líneas no suman los totales del estado.\n{figure}: líneas {lines}, estado {total}."
        ),
        "BA-031": (
            "{account} · {period}. Leí la copia guardada y no escribí nada en el libro: "
            "no pude leer los totales del estado."
        ),
        "BA-032": "Llegó por correo: {account} · {month} {year}. {action} {name}.\nPor enviar: {n}.",
        "BA-033": (
            "Llegó por correo: {account} · {month} {year}. {action} {name}.\n"
            "Ya están todos los estados de cuenta hasta {last}."
        ),
        "BA-034": "Llegó por correo {account} · {month} {year}, que ya tenía ({name}). No cambié nada.",
        "BA-035": (
            "Llegó por correo un estado de cuenta y no pude abrirlo con las claves guardadas. "
            "Envíamelo sin clave."
        ),
        "BA-036": (
            "Llegó del banco un PDF por correo que no es un estado de cuenta de tus cuentas. "
            "Revísalo en el correo."
        ),
        "BA-037": (
            "Llegó por correo el estado de {account}, pero su periodo ({period}) no es un mes completo. "
            "Pídelo cuando cierre el mes."
        ),
        "BA-038": (
            "No pude archivar el estado de cuenta que llegó por correo. Descárgalo y envíamelo como PDF."
        ),
        "BA-039": "Correo de estados",
        "BA-040": "Nombre de estados",
        "BA-041": (
            "Ese nombre no sirve. Usa entre llaves año, mes, moneda y cuenta (banco es opcional), "
            "una vez cada uno, en 60 caracteres como máximo. Solo letras, números, espacios y _ - . ( )."
        ),
        "BA-042": "Escribe una sola dirección de correo, como estados@banco.example.",
        "BA-043": "Faltan por enviar ({n}):\n{lines}",
        "BA-044": (
            "Ya tenía {name} y este es distinto. Guardé este como {copy} y leí sus movimientos: {count}."
        ),
        "BA-050": "Sin cambios, no parecen estados de cuenta: {names}.",
        "BA-051": "No pude abrir con las claves guardadas: {names}. Envía sin clave lo que falte.",
        "BA-052": "No pude abrir el .zip. Si pesa mucho, envíalo en partes o manda los PDF sueltos.",
        "BA-053": "El .zip no tiene archivos.",
        "BA-054": "El .zip trae demasiados archivos o pesa demasiado. Envíalo en partes.",
        "BA-055": "No pude archivar: {names}. Envíalos de nuevo en un momento.",
        "BA-056": "Sin cambios, pesan demasiado: {names}.",
        "BA-060": "Parece el estado de cuenta {account} de {month} {year}. ¿Qué es?",
        "BA-061": (
            "No respondiste: traté el archivo como factura. Si era el estado de cuenta, envíalo otra vez "
            "desde Admin → Estados de cuenta."
        ),
        "BA-062": "Estado de cuenta",
        "BA-101": "Enviar estados",
        "BA-102": "Más tarde",
        "BA-103": "Ver carpeta",
        "BA-104": "Confirmar",
        "BA-105": "Sí, cerrar",
        "BA-106": "Volver",
        "BA-107": "Salir",
        "BA-501": "Quité la clave y lo guardé como",
        "BA-502": "Lo guardé como",
        "BA-512": "Ya estaba en Drive como",
        "BA-513": "Entradas",
        "BA-514": "Salidas",
        "BA-515": "Saldo final",
        "BA-516": "Movimientos",
        "BA-517": "pídelo en la app del banco",
        "BA-518": "descárgalo y envíamelo",
        "BA-519": "Los que pides en la app los tomo del correo. También puedes enviarme el PDF.",
        "BA-520": "Banco",
        "BA-521": "Banco, esperando los estados de cuenta",
        "BA-522": "Banco, esperando tu confirmación",
        "BA-503": ("{title}: entradas {amount_in} y salidas {amount_out}, igual que el estado de cuenta."),
        "BA-504": "✗ {title}: el libro difiere del estado de cuenta en {diffs}.",
        "BA-505": "✗ {title}: falta el estado de cuenta.",
        "BA-506": "✗ {title}: no pude leer los totales.",
        "BA-507": "entradas {amount}",
        "BA-508": "salidas {amount}",
        "BA-509": "y {n} más",
        "BA-510": "soles",
        "BA-511": "dólares",
    },
    kinds={
        "BA-012": LABEL,
        "BA-013": LABEL,
        "BA-014": LABEL,
        "BA-015": LABEL,
        "BA-019": LABEL,
        "BA-026": LABEL,
        "BA-039": LABEL,
        "BA-040": LABEL,
        "BA-517": VALUE_WORD,
        "BA-518": VALUE_WORD,
        "BA-101": LABEL,
        "BA-102": LABEL,
        "BA-103": LABEL,
        "BA-104": LABEL,
        "BA-105": LABEL,
        "BA-106": LABEL,
        "BA-107": LABEL,
        "BA-062": LABEL,
        "BA-503": SUMMARY_LINE,
        "BA-504": SUMMARY_LINE,
        "BA-505": SUMMARY_LINE,
        "BA-506": SUMMARY_LINE,
        "BA-510": VALUE_WORD,
        "BA-511": VALUE_WORD,
        "BA-513": VALUE_WORD,
        "BA-514": VALUE_WORD,
        "BA-515": VALUE_WORD,
        "BA-516": VALUE_WORD,
        "BA-520": SUMMARY_LINE,
        "BA-521": SUMMARY_LINE,
        "BA-522": SUMMARY_LINE,
    },
    title=STATEMENTS,
    samples={
        "amount": ("el monto", "S/ 25.00"),
        "code": ("el código de la cuenta", "BA-PEN"),
        "amount_in": ("lo que entró", "S/ 1,200.00"),
        "amount_out": ("lo que salió", "S/ 800.00"),
        "diffs": ("en qué difieren", "entradas S/ 25.00"),
        "title": ("el banco y su moneda", "Banco A · PEN"),
        "account": ("la cuenta", "Cuenta soles"),
        "action": ("lo que se hizo con el archivo", "Guardado como"),
        "copy": ("el nombre con el que guardé el nuevo", "2026-11_soles (2).pdf"),
        "currency": ("la moneda del PDF", "USD"),
        "last": ("el último mes completo", "noviembre"),
        "lines": ("los estados que faltan", "· Cuenta soles: octubre"),
        "link": ("el enlace a la carpeta", "https://drive.google.com/ejemplo"),
        "month": ("el mes del estado", "noviembre"),
        "months": ("los meses sin estado", "octubre y noviembre"),
        "also": ("lo que se añade si falta el último mes", " además de noviembre"),
        "n": ("cuántos faltan", "2"),
        "name": ("el nombre del archivo", "2026-11_soles.pdf"),
        "names": ("los archivos que no se tomaron", "nota.txt, factura.pdf"),
        "BA-509.n": ("cuántas líneas más hay", "2"),
        "period": ("el periodo que dice el PDF", "01/11 al 15/11"),
        "year": ("el año", "2026"),
        "count": ("cuántos movimientos leí", "12"),
        "figure": ("el total que no coincide", "Entradas"),
        "total": ("lo que dice el estado de cuenta", "S/ 1,200.00"),
        "BA-024.lines": ("lo que suman las líneas", "S/ 1,100.00"),
        "BA-027.lines": ("lo que suman las líneas", "S/ 1,100.00"),
        "BA-030.lines": ("lo que suman las líneas", "S/ 1,100.00"),
    },
)
