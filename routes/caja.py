from flask import Blueprint, render_template, request, jsonify, flash, redirect, url_for
from flask_login import login_required, current_user
from sqlalchemy.orm import joinedload
from models import Cliente, Factura, db, registrar_pagos_independientes
import json

caja_bp = Blueprint('caja', __name__, url_prefix='/caja')

@caja_bp.before_request
def check_admin():
    if current_user.is_authenticated and current_user.rol != 'admin':
        flash('Acceso denegado. Solo los administradores pueden acceder a la Caja.', 'error')
        return redirect(url_for('paquetes.index'))

@caja_bp.route('/')
@login_required
def index():
    # Obtener todos los clientes activos para el buscador
    clientes = Cliente.query.filter_by(activo=True).order_by(Cliente.nombre_completo).all()
    cliente_id = request.args.get('cliente_id', '')
    return render_template('caja/index.html', clientes=clientes, cliente_id=cliente_id)

@caja_bp.route('/facturas-pendientes')
@login_required
def facturas_pendientes():
    cliente_id = request.args.get('cliente_id')
    busqueda = request.args.get('busqueda')
    todas = request.args.get('todas')
    
    query = Factura.query.options(
        joinedload(Factura.paquetes),
        joinedload(Factura.cliente)
    ).filter(
        Factura.estado.in_(['borrador', 'finalizada'])
    )
    
    if cliente_id:
        try:
            cliente_id = int(cliente_id)
            query = query.filter(Factura.cliente_id == cliente_id)
        except ValueError:
            return jsonify([])
    elif busqueda:
        # Búsqueda por número de factura, nombre o cédula de cliente
        busqueda_format = f"%{busqueda}%"
        query = query.join(Cliente).filter(
            db.or_(
                Factura.numero.ilike(busqueda_format),
                Cliente.nombre_completo.ilike(busqueda_format),
                Cliente.cedula.ilike(busqueda_format)
            )
        )
    elif todas == '1':
        pass
    else:
        return jsonify([])
        
    facturas = query.order_by(Factura.fecha_emision.desc()).all()
    
    resultados = []
    for f in facturas:
        total_val = float(f.total) if f.total is not None else 0.0
        resultados.append({
            'id': f.id,
            'numero': f.numero,
            'cliente_nombre': f.cliente.nombre_completo if f.cliente else 'Desconocido',
            'fecha_emision': f.fecha_emision.strftime('%d/%m/%Y %H:%M') if f.fecha_emision else '',
            'estado': f.estado,
            'total': total_val,
            'cantidad_paquetes': len(f.paquetes),
            'warehouses': [p.warehouse for p in f.paquetes if p.warehouse]
        })
        
    return jsonify(resultados)

@caja_bp.route('/procesar-pago', methods=['POST'])
@login_required
def procesar_pago():
    pagos_specs = []
    pagos_json = request.form.get('pagos_json')

    if pagos_json:
        try:
            parsed = json.loads(pagos_json)
            if not isinstance(parsed, list) or not parsed:
                return jsonify({'success': False, 'error': 'No se proporcionó ninguna factura para cobrar.'})
            for item in parsed:
                pagos_specs.append({
                    'factura_id': int(item['factura_id']),
                    'metodo_pago': item.get('metodo_pago', 'Efectivo'),
                    'referencia': item.get('referencia', ''),
                    'monto_recibido': item.get('monto_recibido'),
                    'moneda_pago': item.get('moneda_pago', 'USD'),
                })
        except (ValueError, KeyError, TypeError):
            return jsonify({'success': False, 'error': 'Datos de pago inválidos.'})
    else:
        single_id = request.form.get('factura_id')
        if not single_id:
            return jsonify({'success': False, 'error': 'No se proporcionó ninguna factura.'})
        try:
            fid = int(single_id.strip())
        except ValueError:
            return jsonify({'success': False, 'error': 'ID de factura inválido.'})
        pagos_specs.append({
            'factura_id': fid,
            'metodo_pago': request.form.get('metodo_pago', 'Efectivo'),
            'referencia': request.form.get('referencia', ''),
            'monto_recibido': request.form.get('monto_recibido'),
            'moneda_pago': request.form.get('moneda_pago', 'USD'),
        })

    factura_ids = list(dict.fromkeys(spec['factura_id'] for spec in pagos_specs))
    facturas = Factura.query.options(
        joinedload(Factura.paquetes),
        joinedload(Factura.cliente)
    ).filter(Factura.id.in_(factura_ids)).all()
    facturas_por_id = {f.id: f for f in facturas}

    if len(facturas_por_id) != len(factura_ids):
        return jsonify({'success': False, 'error': 'Una o más facturas no fueron encontradas.'})

    resultado = registrar_pagos_independientes(
        pagos_specs=pagos_specs,
        facturas_por_id=facturas_por_id,
        usuario_id=current_user.id,
        ubicacion='Caja',
        accion_log='Cobro en Caja'
    )
    return jsonify(resultado)
