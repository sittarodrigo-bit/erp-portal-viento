#!/usr/bin/env python3
"""Recalcula el total guardado de TODOS los pedidos B2B con la fórmula única (totales_b2b.py).

  subtotal_bruto = sum(cant * precio_lista)
  descuentos     = sum(descuento por línea)
  neto           = bruto - descuentos - descuento de orden
  iva            = neto * 21%   (solo si el pedido ya lleva IVA, iva_aplicado > 0)
  total a cobrar = neto + iva

Esquema: pedidos_b2b.total guarda el NETO; iva_aplicado el IVA. También se actualizan
total_sin_descuento y descuento_monto (mismos valores que usa _recalcular_total_pedido_b2b).

USO (desde la raíz del proyecto, con DATABASE_URL definida):
  python scripts/recalcular_totales_b2b.py                 # DRY-RUN: solo lista, no escribe nada
  python scripts/recalcular_totales_b2b.py --csv cambios.csv
  python scripts/recalcular_totales_b2b.py --id 613        # un solo pedido
  python scripts/recalcular_totales_b2b.py --apply         # aplica, en UNA transacción

Nunca toca cobros_distribuidores (pagos registrados) ni las facturas AFIP ya emitidas.
Pedidos sin renglones de detalle (p. ej. saldo inicial) se saltean: su total no sale de productos.
"""
import argparse, csv, os, sys
from collections import defaultdict

import psycopg2
from psycopg2.extras import RealDictCursor

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), '..'))
from totales_b2b import calcular_totales_b2b  # noqa: E402

DESPACHADOS = ('Despachado', 'Despachado parcial')


def money(n):
    return f"{n:,.2f}".replace(",", "X").replace(".", ",").replace("X", ".")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--apply', action='store_true', help='Aplicar los cambios (sin esto es dry-run).')
    ap.add_argument('--id', type=int, help='Limitar a un pedido.')
    ap.add_argument('--csv', help='Guardar el detalle de cambios en un CSV.')
    ap.add_argument('--tolerancia', type=float, default=0.005, help='Diferencia mínima para considerar un cambio (default 0,005).')
    args = ap.parse_args()

    url = os.environ.get('DATABASE_URL')
    if not url:
        sys.exit('Falta la variable de entorno DATABASE_URL.')
    conn = psycopg2.connect(url)
    conn.autocommit = False
    cur = conn.cursor(cursor_factory=RealDictCursor)

    where = "WHERE p.id = %s" if args.id else ""
    params = (args.id,) if args.id else ()
    cur.execute(f"""
        SELECT p.id, p.estado, p.id_distribuidor, COALESCE(d.razon_social,'(sin distribuidor)') AS distribuidor,
               COALESCE(p.total,0) AS total, COALESCE(p.iva_aplicado,0) AS iva_aplicado,
               COALESCE(p.descuento_porcentaje,0) AS pct_orden,
               p.total_sin_descuento, COALESCE(p.descuento_monto,0) AS descuento_monto,
               EXISTS (SELECT 1 FROM preparacion_items pi WHERE pi.id_pedido = p.id) AS hay_prep,
               EXISTS (SELECT 1 FROM afip_facturas f WHERE f.id_pedido_b2b = p.id) AS facturado
        FROM pedidos_b2b p LEFT JOIN distribuidores d ON d.id = p.id_distribuidor
        {where}
        ORDER BY p.id
    """, params)
    pedidos = cur.fetchall()

    cur.execute("SELECT id_pedido, cantidad, precio_unitario, COALESCE(descuento_porcentaje,0) AS dto FROM detalle_pedidos_b2b")
    detalle = defaultdict(list)
    for r in cur.fetchall():
        detalle[r['id_pedido']].append((r['cantidad'], r['precio_unitario'], r['dto']))

    cambios, saltados = [], 0
    for p in pedidos:
        lineas = detalle.get(p['id'])
        if not lineas:
            saltados += 1
            continue
        lleva_iva = float(p['iva_aplicado']) > 0
        t = calcular_totales_b2b(lineas, float(p['pct_orden']), lleva_iva)
        viejo_total = round(float(p['total']) + float(p['iva_aplicado']), 2)
        dif = round(t['total'] - viejo_total, 2)
        if abs(dif) < args.tolerancia and abs(t['neto'] - float(p['total'])) < args.tolerancia:
            continue
        cambios.append({
            'id': p['id'], 'distribuidor': p['distribuidor'], 'id_distribuidor': p['id_distribuidor'],
            'estado': p['estado'], 'neto_viejo': float(p['total']), 'iva_viejo': float(p['iva_aplicado']),
            'total_viejo': viejo_total, 'neto_nuevo': t['neto'], 'iva_nuevo': t['iva'],
            'total_nuevo': t['total'], 'diferencia': dif, 'hay_armado': p['hay_prep'],
            'facturado_afip': p['facturado'], 'calc': t,
            # el saldo del distribuidor usa lo ARMADO si hay armado; si no, el total guardado
            'afecta_saldo': (p['estado'] in DESPACHADOS) and not p['hay_prep'],
        })

    print(f"Pedidos revisados: {len(pedidos)} · sin detalle (salteados): {saltados} · a corregir: {len(cambios)}\n")
    if cambios:
        print(f"{'ID':>6}  {'Distribuidor':<28} {'Estado':<17} {'Total viejo':>16} {'Total nuevo':>16} {'Diferencia':>14}  Notas")
        for c in cambios:
            notas = []
            if c['facturado_afip']: notas.append('YA FACTURADO en AFIP (no se toca la factura)')
            if c['afecta_saldo']: notas.append('afecta saldo')
            print(f"{c['id']:>6}  {c['distribuidor'][:28]:<28} {c['estado']:<17} {money(c['total_viejo']):>16} "
                  f"{money(c['total_nuevo']):>16} {money(c['diferencia']):>14}  {'; '.join(notas)}")

        # ---- Distribuidores afectados (pagos NO se tocan) ----
        print("\nDISTRIBUIDORES AFECTADOS (cobros registrados: sin cambios)")
        por_dist = defaultdict(lambda: {'n': 0, 'dif_total': 0.0, 'dif_saldo': 0.0, 'nombre': ''})
        for c in cambios:
            d = por_dist[c['id_distribuidor']]
            d['nombre'] = c['distribuidor']; d['n'] += 1; d['dif_total'] += c['diferencia']
            if c['afecta_saldo']:
                d['dif_saldo'] += c['diferencia']
        cur.execute("SELECT id_distribuidor, COALESCE(SUM(monto),0) AS cobrado FROM cobros_distribuidores GROUP BY id_distribuidor")
        cobrado = {r['id_distribuidor']: float(r['cobrado']) for r in cur.fetchall()}
        print(f"{'Distribuidor':<30} {'Pedidos':>7} {'Dif. totales guardados':>24} {'Cambio real en saldo':>22} {'Cobrado (intacto)':>20}")
        for idd, d in sorted(por_dist.items(), key=lambda kv: -abs(kv[1]['dif_total'])):
            print(f"{d['nombre'][:30]:<30} {d['n']:>7} {money(d['dif_total']):>24} {money(d['dif_saldo']):>22} {money(cobrado.get(idd, 0)):>20}")
        print("\n'Cambio real en saldo' = solo pedidos despachados SIN armado registrado; el resto ya se cobra según lo armado.")
        print(f"TOTAL diferencia en totales guardados: {money(sum(c['diferencia'] for c in cambios))}")

    if args.csv and cambios:
        with open(args.csv, 'w', newline='', encoding='utf-8-sig') as fh:
            w = csv.writer(fh, delimiter=';')
            w.writerow(['id', 'distribuidor', 'estado', 'neto_viejo', 'iva_viejo', 'total_viejo', 'neto_nuevo', 'iva_nuevo',
                        'total_nuevo', 'diferencia', 'hay_armado', 'facturado_afip', 'afecta_saldo'])
            for c in cambios:
                w.writerow([c['id'], c['distribuidor'], c['estado'], c['neto_viejo'], c['iva_viejo'], c['total_viejo'],
                            c['neto_nuevo'], c['iva_nuevo'], c['total_nuevo'], c['diferencia'], c['hay_armado'],
                            c['facturado_afip'], c['afecta_saldo']])
        print(f"CSV guardado en {args.csv}")

    if not args.apply:
        print("\nDRY-RUN: no se escribió nada. Revisá el listado y corré con --apply para aplicar.")
        conn.rollback(); conn.close(); return

    if not cambios:
        print("Nada para aplicar."); conn.rollback(); conn.close(); return
    try:
        for c in cambios:
            t = c['calc']
            if c['iva_viejo'] > 0:
                cur.execute("""UPDATE pedidos_b2b SET total=%s, total_sin_descuento=%s, descuento_monto=%s, iva_aplicado=%s
                               WHERE id=%s""", (t['neto'], t['subtotal_neto'], t['descuento_orden_monto'], t['iva'], c['id']))
            else:
                cur.execute("""UPDATE pedidos_b2b SET total=%s, total_sin_descuento=%s, descuento_monto=%s
                               WHERE id=%s""", (t['neto'], t['subtotal_neto'], t['descuento_orden_monto'], c['id']))
        conn.commit()
        print(f"\nAPLICADO: {len(cambios)} pedidos actualizados en una transacción.")
    except Exception as e:
        conn.rollback()
        sys.exit(f"ERROR, se revirtió todo: {e}")
    finally:
        conn.close()


if __name__ == '__main__':
    main()
