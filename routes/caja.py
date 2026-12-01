from flask import Blueprint, render_template, request, jsonify, flash, redirect, url_for
from flask_login import login_required, current_user
from sqlalchemy.orm import joinedload
from models import Cliente, Factura, db, procesar_pago_facturas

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
    raw_ids = []
    for item in request.form.getlist('factura_ids'):
        for part in str(item).split(','):
            part = part.strip()
            if part:
                raw_ids.append(part)
    if not raw_ids:
        single_id = request.form.get('factura_id')
        if single_id:
            raw_ids = [single_id.strip()]

    if not raw_ids:
        return jsonify({'success': False, 'error': 'No se proporcionó ninguna factura.'})

    try:
        factura_ids = list(dict.fromkeys(int(x) for x in raw_ids))
    except ValueError:
        return jsonify({'success': False, 'error': 'IDs de factura inválidos.'})

    facturas = Factura.query.options(joinedload(Factura.paquetes)).filter(
        Factura.id.in_(factura_ids)
    ).all()

    if len(facturas) != len(factura_ids):
        return jsonify({'success': False, 'error': 'Una o más facturas no fueron encontradas.'})

    metodo_pago = request.form.get('metodo_pago', 'Efectivo')
    referencia = request.form.get('referencia', '')
    monto_recibido = request.form.get('monto_recibido')
    moneda_pago = request.form.get('moneda_pago', 'USD')

    resultado = procesar_pago_facturas(
        facturas=facturas,
        metodo_pago=metodo_pago,
        usuario_id=current_user.id,
        referencia=referencia,
        monto_recibido_raw=monto_recibido,
        moneda_pago=moneda_pago,
        ubicacion='Caja',
        accion_log='Cobro en Caja'
    )
    return jsonify(resultado)
