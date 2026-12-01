"""The catalog module's Spanish texts: its ``CA-`` catalog (R-K5)."""

from invoicebot.kernel.texts import Catalog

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
    },
)
