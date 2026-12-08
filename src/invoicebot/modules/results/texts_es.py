"""The results module's Spanish texts: its ``RS-`` catalog (specs/erp/results, section 3)."""

from invoicebot.kernel.text_check import MENU_DESCRIPTION, SUMMARY_LINE, VALUE_WORD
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

RESULTS = Catalog(
    "RS-",
    {
        "RS-001": (
            "Venta{detail}: {sale}{written_off}\n− Mercadería sin IGV{order}: {goods}\n"
            "− Gastos del embarque ({n}): {gastos}\n= Resultado: {result}{margin}{notes}"
        ),
        "RS-003": "La cotización no tiene tipo de cambio.\nEscríbelo (soles por 1 {currency}):",
        "RS-008": "No puedo calcularlo: hay montos en {currency} y el tipo de cambio es de otra moneda.",
        "RS-009": "Solo el dueño ve los resultados.",
        "RS-011": "Todavía no hay cotizaciones aceptadas.",
        "RS-012": (
            "Escribe un número mayor que 0 y menor que 100, con hasta 4 decimales (soles por 1 {currency})."
        ),
        "RS-101": "Qué dejó cada embarque",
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
    },
    title="Resultados",
    kinds={
        "RS-101": MENU_DESCRIPTION,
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
    },
    samples={
        "detail": ("moneda y tipo de cambio de la venta", " USD 15,400.00 (T.C. 3.40)"),
        "RS-001.sale": ("la venta en soles", "S/ 52,360.00"),
        "RS-506.sale": ("la venta", "USD 15,400.00"),
        "written_off": ("lo que no se cobrará", ""),
        "order": ("si la mercadería sale del pedido", ""),
        "goods": ("la mercadería sin IGV", "S/ 44,000.00"),
        "n": ("la cantidad", "3"),
        "gastos": ("los gastos del embarque", "S/ 2,960.00"),
        "result": ("el resultado", "S/ 5,400.00"),
        "margin": ("el margen", " · 10.3 %"),
        "notes": ("las notas de abajo", ""),
        "currency": ("la moneda", "USD"),
        "rate": ("el tipo de cambio", "3.40"),
        "amount": ("el monto", "USD 40.00"),
        "soles": ("el monto en soles", "S/ 136.00"),
        "received": ("lo cobrado", "USD 10,780.00"),
        "percent": ("el porcentaje", "70"),
        "missing": ("lo que falta", "factura de exportación"),
    },
)
