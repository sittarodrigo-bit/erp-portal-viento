"""Fórmula ÚNICA de totales de un pedido B2B.

La usan: main.py (recálculo al despachar/editar/descuentos, listado /historial-b2b),
y scripts/recalcular_totales_b2b.py (recálculo masivo). El comprobante interno
(pantallas/historial_b2b.html) aplica exactamente la misma fórmula en JavaScript.
"""

IVA_B2B = 0.21


def calcular_totales_b2b(lineas, pct_orden=0.0, lleva_iva=False):
    """lineas: iterable de (cantidad, precio_lista, descuento_porcentaje_de_linea)

      subtotal_bruto = sum(cant * precio_lista)
      desc_producto  = sum(cant * precio_lista * dto_linea / 100)
      subtotal_neto  = bruto - desc_producto
      desc_orden     = subtotal_neto * pct_orden / 100
      neto           = subtotal_neto - desc_orden
      iva            = neto * 21%        (solo si el pedido lleva IVA)
      total          = neto + iva

    Se redondea a 2 decimales recién al final, sobre sumas sin redondear.

    Esquema: pedidos_b2b.total guarda el NETO (sin IVA) e iva_aplicado el IVA por separado.
    El importe a cobrar es neto + iva (= 'total' de esta función)."""
    bruto = 0.0
    desc_prod = 0.0
    for cant, precio, dto in lineas:
        cant = float(cant or 0)
        precio = float(precio or 0)
        dto = float(dto or 0)
        b = cant * precio
        bruto += b
        desc_prod += b * dto / 100.0
    subtotal_neto = bruto - desc_prod
    pct = float(pct_orden or 0)
    desc_orden = subtotal_neto * pct / 100.0 if pct > 0 else 0.0
    neto_exacto = subtotal_neto - desc_orden
    neto = round(neto_exacto, 2)
    iva = round(neto_exacto * IVA_B2B, 2) if lleva_iva else 0.0
    return {
        "subtotal_bruto": round(bruto, 2),
        "descuento_productos": round(desc_prod, 2),
        "subtotal_neto": round(subtotal_neto, 2),
        "descuento_orden_pct": pct,
        "descuento_orden_monto": round(desc_orden, 2),
        "neto": neto,
        "iva": iva,
        "total": round(neto + iva, 2),
    }
