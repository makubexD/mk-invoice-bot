"""The results module's Spanish texts: its ``RS-`` catalog (specs/erp/results, section 3)."""

from invoicebot.kernel.text_check import LABEL, MENU_DESCRIPTION, SUMMARY_LINE, VALUE_WORD
from invoicebot.kernel.texts import Catalog
from invoicebot.modules.results.amounts import Missing

#: Each constant below holds the id of its text, read from the effective texts (R-A3).
TITLE = "RS-501"
PROFORMA = "RS-502"
ORDER = "RS-503"
RATE = "RS-504"
WRITTEN_OFF = "RS-505"
COLLECTED = "RS-506"
IGV = "RS-507"
NO_INVOICE = "RS-508"
LACKS = "RS-509"
MISSING = {
    Missing.EXPORT_INVOICE: "RS-510",
    Missing.SUPPLIER_INVOICE: "RS-511",
    Missing.PURCHASE: "RS-512",
    Missing.GASTOS: "RS-513",
}
PROVISIONAL = "RS-514"
INVOICED = "RS-515"
ORDERED = "RS-516"
NOT_ORDERED = "RS-517"
GASTO_NO_INVOICE = "RS-518"
NOTHING = "RS-519"
CONTAINERS = "RS-520"
COLLECTED_SHARE = "RS-521"
CLOSED = "RS-522"
NO_RATE = "RS-523"
OTHER_CURRENCY = "RS-524"
AS_OF = "RS-525"
PROVISIONAL_ONES = "RS-526"
LEFT_OUT = "RS-527"
NOT_SUBTRACTED = "RS-528"
MORE_NUMBERS = "RS-529"

RESULTS = Catalog(
    "RS-",
    {
        "RS-001": (
            "Venta{detail}: {sale}{written_off}\n− Mercadería sin IGV{order}: {goods}\n"
            "− Gastos del embarque ({n}): {gastos}\n= Resultado: {result}{margin}{notes}"
        ),
        "RS-003": "La cotización no tiene tipo de cambio.\nEscríbelo (soles por 1 {currency}):",
        "RS-004": "Mercadería\n{goods}\nGastos\n{gastos}",
        "RS-005": "¿Qué gasto añado a este embarque?\n{lines}",
        "RS-008": "No puedo calcularlo: hay montos en {currency} y el tipo de cambio es de otra moneda.",
        "RS-009": "Solo el dueño ve los resultados.",
        "RS-010": "{lines}",
        "RS-011": "Todavía no hay cotizaciones aceptadas.",
        "RS-012": (
            "Escribe un número mayor que 0 y menor que 100, con punto decimal y hasta 4 decimales, "
            "por ejemplo 3.75 (soles por 1 {currency})."
        ),
        "RS-013": "¿Qué gasto quito de este embarque?\n{lines}",
        "RS-014": "No hay gastos sin embarque.",
        "RS-015": "Este embarque no tiene gastos.",
        "RS-018": "Ese gasto ya cambió. No hice nada.",
        "RS-020": (
            "Embarques cargados: {loaded}{numbers}\nVentas: {sales}\n"
            "Resultado de embarques: {result}{margin}\n− Gastos sin embarque: {gastos}\n"
            "= Queda en el mes: {left}\nIGV por recuperar de estos embarques: {igv}{notes}\n\n"
            "Hoy, de todos los meses:\nPor cobrar: {collect}\nPor pagar: {pay}\n"
            "Gastos sin factura: {without}"
        ),
        "RS-021": "Gastos sin embarque\n{lines}\nTotal: {total}",
        "RS-101": "Qué dejó cada embarque",
        "RS-102": "Ver costos",
        "RS-103": "Añadir gasto",
        "RS-104": "Quitar gasto",
        "RS-105": "Volver",
        "RS-106": "Más",
        "RS-107": "Otros embarques",
        "RS-108": "Mes",
        "RS-109": "Gastos sin embarque",
        "RS-110": "Embarques",
        "RS-111": "Mes anterior",
        "RS-501": "Resultados",
        "RS-502": "(proforma)",
        "RS-503": "(pedido)",
        "RS-504": "(T.C. {rate})",
        "RS-505": "− No se cobrará ({amount}): {soles}",
        "RS-506": "Cobrado: {received} de {sale} ({percent} %)",
        "RS-507": "IGV de la mercadería por recuperar: {amount}",
        "RS-508": "⚠ Gastos sin factura: {n}",
        "RS-509": "Falta: {missing}.",
        "RS-510": "factura de exportación",
        "RS-511": "factura del proveedor",
        "RS-512": "compra",
        "RS-513": "gastos",
        "RS-514": "provisional",
        "RS-515": "{supplier} · factura {doc} · {net} + IGV {igv}",
        "RS-516": "{supplier} · pedido · {net} + IGV {igv}",
        "RS-517": "{supplier} · sin pedido confirmado",
        "RS-518": "sin factura",
        "RS-519": "(nada)",
        "RS-520": "embarques",
        "RS-521": "cobrado {percent} %",
        "RS-522": "cerrado con nota",
        "RS-523": "falta el tipo de cambio",
        "RS-524": "montos en otra moneda",
        "RS-525": "(al {day})",
        "RS-526": "Provisionales: {numbers}",
        "RS-527": "Sin resultado, fuera de los totales: {numbers}",
        "RS-528": "En otra moneda, no restados: {gastos}",
        "RS-529": "y {n} más",
        "RS-530": "Resultados",
        "RS-531": "Resultados, esperando el tipo de cambio de la cotización",
        "RS-532": "Resultados, esperando el tipo de cambio de la cotización {number}",
        "RS-533": "Ver {number}",
    },
    title="Resultados",
    kinds={
        "RS-101": MENU_DESCRIPTION,
        "RS-102": LABEL,
        "RS-103": LABEL,
        "RS-104": LABEL,
        "RS-105": LABEL,
        "RS-106": LABEL,
        "RS-107": LABEL,
        "RS-108": LABEL,
        "RS-109": LABEL,
        "RS-110": LABEL,
        "RS-111": LABEL,
        "RS-501": VALUE_WORD,
        "RS-502": VALUE_WORD,
        "RS-503": VALUE_WORD,
        "RS-504": VALUE_WORD,
        "RS-505": SUMMARY_LINE,
        "RS-506": SUMMARY_LINE,
        "RS-507": SUMMARY_LINE,
        "RS-508": SUMMARY_LINE,
        "RS-509": SUMMARY_LINE,
        "RS-510": VALUE_WORD,
        "RS-511": VALUE_WORD,
        "RS-512": VALUE_WORD,
        "RS-513": VALUE_WORD,
        "RS-514": VALUE_WORD,
        "RS-515": SUMMARY_LINE,
        "RS-516": SUMMARY_LINE,
        "RS-517": SUMMARY_LINE,
        "RS-518": VALUE_WORD,
        "RS-519": VALUE_WORD,
        "RS-520": VALUE_WORD,
        "RS-521": VALUE_WORD,
        "RS-522": VALUE_WORD,
        "RS-523": VALUE_WORD,
        "RS-524": VALUE_WORD,
        "RS-525": VALUE_WORD,
        "RS-526": SUMMARY_LINE,
        "RS-527": SUMMARY_LINE,
        "RS-528": SUMMARY_LINE,
        "RS-529": SUMMARY_LINE,
        "RS-530": SUMMARY_LINE,
        "RS-531": SUMMARY_LINE,
        "RS-532": SUMMARY_LINE,
        "RS-533": LABEL,
    },
    samples={
        "loaded": ("cuántos embarques", "2"),
        "number": ("el número de la cotización", "COT-2027-007"),
        "numbers": ("los embarques", " (RK-2026-012, RK-2026-013)"),
        "RS-020.sales": ("las ventas", "S/ 101,660.00"),
        "RS-020.gastos": ("los gastos sin embarque", "S/ 2,190.00"),
        "RS-528.gastos": ("los gastos", "Servicios USD 20.00"),
        "left": ("lo que queda", "S/ 7,154.00"),
        "collect": ("por cobrar", "USD 16,620.00"),
        "pay": ("por pagar", "S/ 12,000.00"),
        "without": ("gastos sin factura", "3"),
        "total": ("el total", "S/ 2,190.00"),
        "day": ("el día", "15/12"),
        "RS-004.goods": ("la mercadería", "Bebidas Ejemplo · factura F001-120"),
        "RS-004.gastos": ("los gastos", "G-2026-12-04 · Transporte · S/ 1,180.00"),
        "lines": ("la lista", "1. G-2026-12-02 · Fumigación · S/ 236.00"),
        "supplier": ("el proveedor", "Bebidas Ejemplo"),
        "doc": ("el número de la factura", "F001-120"),
        "net": ("el monto sin IGV", "S/ 44,000.00"),
        "igv": ("el IGV", "S/ 7,920.00"),
        "detail": ("moneda y tipo de cambio de la venta", " USD 15,400.00 (T.C. 3.40)"),
        "RS-001.sale": ("la venta en soles", "S/ 52,360.00"),
        "RS-506.sale": ("la venta", "USD 15,400.00"),
        "written_off": ("lo que no se cobrará", "\n− No se cobrará (USD 40.00): S/ 136.00"),
        "order": ("si la mercadería sale del pedido", " (pedido)"),
        "goods": ("la mercadería sin IGV", "S/ 44,000.00"),
        "n": ("la cantidad", "3"),
        "gastos": ("los gastos del embarque", "S/ 2,960.00"),
        "result": ("el resultado", "S/ 5,400.00"),
        "margin": ("el margen", " · 10.3 %"),
        "notes": ("las notas de abajo", "\n\nFalta: factura de exportación."),
        "currency": ("la moneda", "USD"),
        "rate": ("el tipo de cambio", "3.40"),
        "amount": ("el monto", "USD 40.00"),
        "soles": ("el monto en soles", "S/ 136.00"),
        "received": ("lo cobrado", "USD 10,780.00"),
        "percent": ("el porcentaje", "70"),
        "missing": ("lo que falta", "factura de exportación"),
    },
)
