from flask import Blueprint, render_template, redirect, url_for, flash, request, jsonify, make_response
from flask_login import login_required, current_user
from sqlalchemy.orm import joinedload
from models import Factura, Paquete, Cliente, db
from datetime import datetime
import io
import openpyxl

facturas_bp = Blueprint('facturas', __name__, url_prefix='/facturas')

@facturas_bp.route('/')
@login_required
def index():
    from flask import session
    if request.args.get('clear'):
        session.pop('facturas_filters', None)
        return redirect(url_for('facturas.index'))
        
    if request.args:
        session['facturas_filters'] = {'estado': request.args.get('estado', '')}
    elif 'facturas_filters' in session:
        filtros = session['facturas_filters']
        if any(filtros.values()):
            return redirect(url_for('facturas.index', **filtros))

    estado = request.args.get('estado', '')
    query = Factura.query.options(
        joinedload(Factura.cliente),
        joinedload(Factura.paquetes),
        joinedload(Factura.pagos)
    ).join(Cliente)
    if estado:
        query = query.filter(Factura.estado == estado)
    facturas = query.order_by(Factura.fecha_emision.desc()).all()
    return render_template('facturas/index.html', facturas=facturas, estado=estado)

@facturas_bp.route('/nueva', methods=['GET', 'POST'])
@login_required
def nueva():
    clientes = Cliente.query.filter_by(activo=True).order_by(Cliente.nombre_completo).all()
    cliente_id = request.args.get('cliente_id')

    if request.method == 'POST':
        cliente_id = int(request.form.get('cliente_id'))
        paquete_ids = request.form.getlist('paquete_ids')

        if not paquete_ids:
            flash('Debes seleccionar al menos un paquete.', 'error')
            return redirect(request.url)

        factura = Factura(
            numero=Factura.generar_numero(),
            cliente_id=cliente_id,
            notas=request.form.get('notas', ''),
            creado_por=current_user.id,
            estado='borrador'
        )
        db.session.add(factura)
        db.session.flush()

        # Asignar los paquetes seleccionados a esta factura
        if paquete_ids:
            paquetes_a_actualizar = Paquete.query.filter(
                Paquete.id.in_([int(p) for p in paquete_ids]),
                Paquete.factura_id == None
            ).all()
            factura.paquetes = paquetes_a_actualizar
            for paquete in paquetes_a_actualizar:
                paquete.estado_rastreo = 'listo_para_retirar'

        factura.total = factura.calcular_total()
        db.session.commit()
        
        from models import registrar_actividad
        registrar_actividad(current_user.id, 'Creó Factura', f'Factura {factura.numero} por ${factura.total:.2f}')
        
        flash(f'Factura {factura.numero} creada.', 'success')
        return redirect(url_for('facturas.detalle', id=factura.id))

    return render_template('facturas/nueva.html', clientes=clientes, cliente_id=cliente_id)

@facturas_bp.route('/detalle/<int:id>')
@login_required
def detalle(id):
    factura = Factura.query.get_or_404(id)
    # WhatsApp message
    import re
    tel_raw = factura.cliente.telefono or ''
    tel = re.sub(r'[\s\-\+\(\)]', '', tel_raw)
    if tel and len(tel) == 8:
        tel = '505' + tel
    msg = (f"Hola {factura.cliente.nombre_completo}, adjunto su factura {factura.numero} "
           f"por un total de ${factura.total:.2f}. Gracias por preferirnos.")
    import urllib.parse
    wa_url = f"https://wa.me/{tel}?text={urllib.parse.quote(msg)}" if tel else f"https://wa.me/?text={urllib.parse.quote(msg)}"
    return render_template('facturas/detalle.html', factura=factura, whatsapp_url=wa_url)

@facturas_bp.route('/editar/<int:id>', methods=['GET', 'POST'])
@login_required
def editar(id):
    if current_user.rol != 'admin':
        flash('No tienes permisos para editar facturas.', 'error')
        return redirect(url_for('facturas.index'))
        
    factura = Factura.query.get_or_404(id)

    if request.method == 'POST':
        factura.notas = request.form.get('notas', '')
        fecha_emision_str = request.form.get('fecha_emision')
        if fecha_emision_str:
            try:
                factura.fecha_emision = datetime.strptime(fecha_emision_str, '%Y-%m-%dT%H:%M')
            except ValueError:
                pass

        # Asignar paquetes seleccionados a esta factura
        paquete_ids = request.form.getlist('paquete_ids')
        paquetes_a_actualizar = []
        if paquete_ids:
            paquetes_a_actualizar = Paquete.query.filter(
                Paquete.id.in_([int(p) for p in paquete_ids]),
                Paquete.cliente_id == factura.cliente_id
            ).all()
            
        # Actualizar la relación directamente en memoria
        factura.paquetes = paquetes_a_actualizar
        
        for paquete in paquetes_a_actualizar:
            paquete.estado_rastreo = 'entregado' if factura.estado == 'pagada' else 'listo_para_retirar'
                
        factura.total = factura.calcular_total()
        db.session.commit()
        flash('Factura actualizada.', 'success')
        return redirect(url_for('facturas.detalle', id=id))

    cliente = factura.cliente
    paquetes_sin_facturar = Paquete.query.filter_by(
        cliente_id=cliente.id,
        factura_id=None
    ).all()
    return render_template('facturas/editar.html', factura=factura, paquetes_sin_facturar=paquetes_sin_facturar)

@facturas_bp.route('/finalizar/<int:id>', methods=['POST'])
@login_required
def finalizar(id):
    factura = Factura.query.get_or_404(id)
    factura.estado = 'finalizada'
    db.session.commit()
    
    from models import registrar_actividad
    registrar_actividad(current_user.id, 'Finalizó Factura', f'Factura {factura.numero} marcada como finalizada')
    
    flash('Factura finalizada.', 'success')
    return redirect(url_for('facturas.detalle', id=id))

@facturas_bp.route('/pagar/<int:id>', methods=['POST'])
@login_required
def pagar(id):
    from models import registrar_pago_individual
    factura = Factura.query.get_or_404(id)
    if factura.estado == 'finalizada':
        metodo_pago = request.form.get('metodo_pago', 'Efectivo')
        referencia = request.form.get('referencia', '')
        monto_recibido = request.form.get('monto_recibido')
        moneda_pago = request.form.get('moneda_pago', 'USD')

        resultado = registrar_pago_individual(
            factura=factura,
            metodo_pago=metodo_pago,
            usuario_id=current_user.id,
            referencia=referencia,
            monto_recibido_raw=monto_recibido,
            moneda_pago=moneda_pago,
            ubicacion='Agencia',
            accion_log='Registró Pago',
            commit=True
        )
        if resultado['success']:
            flash(resultado['message'], 'success')
        else:
            flash(resultado['error'], 'error')
    else:
        flash('Solo se pueden pagar facturas finalizadas.', 'warning')
    return redirect(url_for('facturas.detalle', id=id))

@facturas_bp.route('/pagar-multiples', methods=['POST'])
@login_required
def pagar_multiples():
    import json
    from models import registrar_pagos_independientes

    is_ajax = request.headers.get('X-Requested-With') == 'XMLHttpRequest'
    pagos_specs = []
    pagos_json = request.form.get('pagos_json')

    if pagos_json:
        try:
            parsed = json.loads(pagos_json)
            if not isinstance(parsed, list) or not parsed:
                raise ValueError('Lista vacía')
            for item in parsed:
                pagos_specs.append({
                    'factura_id': int(item['factura_id']),
                    'metodo_pago': item.get('metodo_pago', 'Efectivo'),
                    'referencia': item.get('referencia', ''),
                    'monto_recibido': item.get('monto_recibido'),
                    'moneda_pago': item.get('moneda_pago', 'USD'),
                })
        except (ValueError, KeyError, TypeError):
            if is_ajax:
                return jsonify({'success': False, 'error': 'Datos de pago inválidos.'})
            flash('Datos de pago inválidos.', 'error')
            return redirect(url_for('facturas.index'))
    else:
        raw_ids = []
        for item in request.form.getlist('factura_ids'):
            for part in str(item).split(','):
                part = part.strip()
                if part:
                    raw_ids.append(part)
        if not raw_ids:
            if is_ajax:
                return jsonify({'success': False, 'error': 'Debes seleccionar al menos una factura.'})
            flash('Debes seleccionar al menos una factura.', 'warning')
            return redirect(url_for('facturas.index'))
        try:
            for fid in list(dict.fromkeys(int(x) for x in raw_ids)):
                pagos_specs.append({
                    'factura_id': fid,
                    'metodo_pago': request.form.get(f'metodo_pago_{fid}') or request.form.get('metodo_pago', 'Efectivo'),
                    'referencia': request.form.get(f'referencia_{fid}') or request.form.get('referencia', ''),
                    'monto_recibido': request.form.get(f'monto_recibido_{fid}'),
                    'moneda_pago': request.form.get(f'moneda_pago_{fid}', 'USD'),
                })
        except ValueError:
            if is_ajax:
                return jsonify({'success': False, 'error': 'IDs de factura inválidos.'})
            flash('IDs de factura inválidos.', 'error')
            return redirect(url_for('facturas.index'))

    factura_ids = list(dict.fromkeys(spec['factura_id'] for spec in pagos_specs))
    facturas = Factura.query.options(
        joinedload(Factura.paquetes),
        joinedload(Factura.cliente)
    ).filter(Factura.id.in_(factura_ids)).all()
    facturas_por_id = {f.id: f for f in facturas}

    if len(facturas_por_id) != len(factura_ids):
        if is_ajax:
            return jsonify({'success': False, 'error': 'Una o más facturas no fueron encontradas.'})
        flash('Una o más facturas no fueron encontradas.', 'error')
        return redirect(url_for('facturas.index'))

    resultado = registrar_pagos_independientes(
        pagos_specs=pagos_specs,
        facturas_por_id=facturas_por_id,
        usuario_id=current_user.id,
        ubicacion='Agencia',
        accion_log='Registró Pago'
    )

    if is_ajax:
        return jsonify(resultado)

    if resultado['success']:
        for p in resultado.get('pagos', []):
            flash(p['message'], 'success')
    else:
        flash(resultado['error'], 'error')
    return redirect(url_for('facturas.index'))

@facturas_bp.route('/pdf/<int:id>')
@login_required
def generar_pdf(id):
    factura = Factura.query.get_or_404(id)
    pdf_bytes = generar_pdf_factura(factura)
    response = make_response(pdf_bytes)
    response.headers['Content-Type'] = 'application/pdf'
    response.headers['Content-Disposition'] = f'inline; filename=factura-{factura.numero}.pdf'
    return response

@facturas_bp.route('/paquetes-cliente/<int:cliente_id>')
@login_required
def paquetes_cliente(cliente_id):
    paquetes = Paquete.query.filter_by(
        cliente_id=cliente_id,
        factura_id=None
    ).all()
    return jsonify([{
        'id': p.id, 'nombre': p.nombre, 'peso': p.peso,
        'tipo_envio': p.tipo_envio, 'costo': p.costo,
        'numero_seguimiento': p.numero_seguimiento,
        'tracking_number': p.tracking_number,
        'estado_rastreo': p.estado_rastreo,
        'warehouse': p.warehouse
    } for p in paquetes])

@facturas_bp.route('/buscar-paquete')
@login_required
def buscar_paquete():
    raw_code = request.args.get('code', '').strip()
    if not raw_code:
        return jsonify({"success": False, "error": "No se proporcionó código"})
    
    import re
    code_clean = re.sub(r'[^a-zA-Z0-9]', '', raw_code).upper()
    
    # Extraer posibles variaciones (ej: WR495141XP1XU1 -> WR495141XP1, WR495141)
    variations = {raw_code.strip().upper(), code_clean}
    
    # Quitar sufijos comunes de piezas/unidades de Aereomar (XU1, XP1, etc.)
    no_xu = re.sub(r'XU\d+', '', code_clean, flags=re.I)
    if no_xu:
        variations.add(no_xu)
    no_xp_xu = re.sub(r'X[PU]\d+', '', code_clean, flags=re.I)
    if no_xp_xu:
        variations.add(no_xp_xu)
        
    wr_match = re.search(r'WR\d+', code_clean, flags=re.I)
    if wr_match:
        variations.add(wr_match.group(0).upper())
        
    xp_match = re.search(r'WR\d+XP\d+', code_clean, flags=re.I)
    if xp_match:
        variations.add(xp_match.group(0).upper())

    exclude_raw = request.args.get('exclude_ids', '').strip()
    exclude_ids = set()
    if exclude_raw:
        for part in exclude_raw.split(','):
            part = part.strip()
            if part.isdigit():
                exclude_ids.add(int(part))

    # Obtener todos los paquetes pendientes de facturar (sin factura asignada)
    paquetes_pendientes = Paquete.query.options(joinedload(Paquete.cliente)).filter_by(factura_id=None).all()
    
    def match_package(p):
        p_tr = (p.tracking_number or '').upper()
        p_tr_clean = re.sub(r'[^a-zA-Z0-9]', '', p_tr)
        p_seg = (p.numero_seguimiento or '').upper()
        p_seg_clean = re.sub(r'[^a-zA-Z0-9]', '', p_seg)
        p_wr = (p.warehouse or '').upper()
        p_wr_clean = re.sub(r'[^a-zA-Z0-9]', '', p_wr)
        
        p_values = [v for v in [p_tr, p_tr_clean, p_seg, p_seg_clean, p_wr, p_wr_clean] if v]
        
        # 1. Coincidencia directa o parcial con variaciones
        for var in variations:
            if not var:
                continue
            for val in p_values:
                if var == val or var in val or val in var:
                    return True
                    
        # 2. Coincidencia bidireccional si tiene al menos 4 caracteres (ej: WR495141 dentro de WR495141XP1XU1)
        for val in p_values:
            if len(val) >= 4 and (val in code_clean or code_clean in val):
                return True
                
        return False
        
    paquetes_encontrados = [p for p in paquetes_pendientes if match_package(p)]
    
    if not paquetes_encontrados:
        # Verificar si el paquete existe pero ya fue facturado anteriormente
        conds = [
            Paquete.tracking_number.ilike(f'%{raw_code}%'),
            Paquete.numero_seguimiento.ilike(f'%{raw_code}%'),
            Paquete.warehouse.ilike(f'%{raw_code}%'),
        ]
        if wr_match:
            conds.append(Paquete.warehouse.ilike(f'%{wr_match.group(0)}%'))
        candidatos_facturados = Paquete.query.options(joinedload(Paquete.factura)).filter(
            Paquete.factura_id != None,
            db.or_(*conds)
        ).limit(10).all()
        for cf in candidatos_facturados:
            if match_package(cf):
                num_fac = cf.factura.numero if cf.factura else f"#{cf.factura_id}"
                return jsonify({
                    "success": False,
                    "already_invoiced": True,
                    "error": f"El paquete '{cf.nombre}' ya fue facturado en {num_fac}."
                })
        return jsonify({"success": False, "error": f"No se encontró ningún paquete pendiente de facturar con el código '{raw_code}'"})

    disponibles = [p for p in paquetes_encontrados if p.id not in exclude_ids]
    if not disponibles:
        p0 = paquetes_encontrados[0]
        return jsonify({
            "success": False,
            "already_scanned": True,
            "error": f"El paquete '{p0.nombre}' ({raw_code}) ya está agregado en tu lista escaneada."
        })

    p = disponibles[0]
    return jsonify({
        "success": True,
        "paquete": {
            "id": p.id,
            "nombre": p.nombre,
            "peso": float(p.peso or 0),
            "tipo_envio": p.tipo_envio,
            "costo": float(p.costo or 0),
            "cliente_id": p.cliente_id,
            "cliente_nombre": p.cliente.nombre_completo if p.cliente else "Desconocido",
            "cliente_cedula": p.cliente.cedula if p.cliente else "",
            "cliente_telefono": p.cliente.telefono if p.cliente else "",
            "numero_seguimiento": p.numero_seguimiento,
            "tracking_number": p.tracking_number,
            "warehouse": p.warehouse
        }
    })


def _serializar_paquete_pendiente(p):
    return {
        "id": p.id,
        "nombre": p.nombre,
        "peso": float(p.peso or 0),
        "tipo_envio": p.tipo_envio,
        "costo": float(p.costo or 0),
        "cliente_id": p.cliente_id,
        "cliente_nombre": p.cliente.nombre_completo if p.cliente else "Desconocido",
        "cliente_cedula": p.cliente.cedula if p.cliente else "",
        "cliente_telefono": p.cliente.telefono if p.cliente else "",
        "numero_seguimiento": p.numero_seguimiento or "",
        "tracking_number": p.tracking_number or "",
        "warehouse": p.warehouse or "",
        "registrado_en": p.registrado_en.strftime('%d/%m/%Y') if p.registrado_en else ""
    }


@facturas_bp.route('/escaneo-masivo')
@login_required
def escaneo_masivo():
    paquetes = Paquete.query.options(joinedload(Paquete.cliente)).filter_by(
        factura_id=None
    ).order_by(Paquete.registrado_en.desc()).all()
    paquetes_json = [_serializar_paquete_pendiente(p) for p in paquetes]
    return render_template('facturas/escaneo_masivo.html', paquetes_pendientes=paquetes_json)


@facturas_bp.route('/escaneo-masivo/paquetes-pendientes')
@login_required
def escaneo_masivo_pendientes():
    paquetes = Paquete.query.options(joinedload(Paquete.cliente)).filter_by(
        factura_id=None
    ).order_by(Paquete.registrado_en.desc()).all()
    return jsonify({
        "success": True,
        "paquetes": [_serializar_paquete_pendiente(p) for p in paquetes]
    })


@facturas_bp.route('/escaneo-masivo/procesar-cliente', methods=['POST'])
@login_required
def escaneo_masivo_procesar_cliente():
    from models import TASA_CAMBIO, RegistroActividad, get_local_now
    import re
    import urllib.parse

    data = request.get_json(silent=True) or request.form
    try:
        cliente_id = int(data.get('cliente_id'))
    except (TypeError, ValueError):
        return jsonify({"success": False, "error": "Cliente inválido."}), 400

    raw_paq_ids = data.get('paquete_ids')
    if isinstance(raw_paq_ids, str):
        paquete_ids = [int(x.strip()) for x in raw_paq_ids.split(',') if x.strip().isdigit()]
    elif isinstance(raw_paq_ids, list):
        try:
            paquete_ids = [int(x) for x in raw_paq_ids]
        except (TypeError, ValueError):
            paquete_ids = []
    else:
        paquete_ids = [int(x) for x in request.form.getlist('paquete_ids') if str(x).isdigit()]

    paquete_ids = list(dict.fromkeys(paquete_ids))
    if not paquete_ids:
        return jsonify({"success": False, "error": "No se proporcionaron paquetes para este cliente."}), 400

    modo_test_raw = data.get('modo_test', True)
    if isinstance(modo_test_raw, bool):
        modo_test = modo_test_raw
    else:
        modo_test = str(modo_test_raw).strip().lower() in ('1', 'true', 'yes', 'si', 'on')

    estado_inicial = str(data.get('estado_inicial', 'borrador')).strip().lower()
    if estado_inicial not in ('borrador', 'finalizada'):
        estado_inicial = 'borrador'

    notas = str(data.get('notas', '') or '').strip()
    try:
        indice_lote = int(data.get('indice_lote', 1))
    except (TypeError, ValueError):
        indice_lote = 1

    cliente = Cliente.query.get(cliente_id)
    if not cliente:
        return jsonify({"success": False, "error": f"Cliente #{cliente_id} no encontrado."}), 404

    paquetes_db = Paquete.query.options(joinedload(Paquete.factura)).filter(
        Paquete.id.in_(paquete_ids)
    ).all()
    paquetes_por_id = {p.id: p for p in paquetes_db}

    faltantes = [pid for pid in paquete_ids if pid not in paquetes_por_id]
    if faltantes:
        return jsonify({"success": False, "error": f"Paquete(s) no encontrados en la base de datos: {faltantes}."}), 400

    otro_cliente = [p.nombre for p in paquetes_db if p.cliente_id != cliente_id]
    if otro_cliente:
        return jsonify({
            "success": False,
            "error": f"Los paquetes ({', '.join(otro_cliente)}) no pertenecen a {cliente.nombre_completo}."
        }), 400

    ya_facturados = [
        f"{p.nombre} ({p.factura.numero if p.factura else '#' + str(p.factura_id)})"
        for p in paquetes_db if p.factura_id is not None
    ]
    if ya_facturados:
        return jsonify({
            "success": False,
            "error": f"Ya fueron facturados previamente: {', '.join(ya_facturados)}."
        }), 409

    total_usd = round(sum(float(p.costo or 0.0) for p in paquetes_db), 2)
    total_nio = round(total_usd * TASA_CAMBIO, 2)

    # MODO TEST: Solo valida en BD y simula sin escribir ni modificar ningún registro
    if modo_test:
        numero_simulado = f"TEST-FAC-{get_local_now().year}-{indice_lote:05d}"
        return jsonify({
            "success": True,
            "modo_test": True,
            "cliente_id": cliente.id,
            "cliente_nombre": cliente.nombre_completo,
            "numero": numero_simulado,
            "estado": estado_inicial,
            "cantidad_paquetes": len(paquetes_db),
            "paquete_ids": [p.id for p in paquetes_db],
            "total_usd": total_usd,
            "total_nio": total_nio,
            "message": f"[TEST OK] Se crearía {numero_simulado} para {cliente.nombre_completo} ({len(paquetes_db)} paq.) por ${total_usd:,.2f}."
        })

    # MODO REAL: Crear factura independiente únicamente para este cliente
    try:
        factura = Factura(
            numero=Factura.generar_numero(),
            cliente_id=cliente.id,
            notas=notas,
            creado_por=current_user.id,
            estado=estado_inicial
        )
        db.session.add(factura)
        db.session.flush()

        factura.paquetes = paquetes_db
        for p in paquetes_db:
            p.estado_rastreo = 'listo_para_retirar'

        factura.total = factura.calcular_total()

        actividad = RegistroActividad(
            usuario_id=current_user.id,
            accion='Creó Factura (Escaneo Masivo)',
            detalles=f'Factura {factura.numero} ({estado_inicial}) para {cliente.nombre_completo} con {len(paquetes_db)} paquete(s) por ${factura.total:,.2f}'
        )
        db.session.add(actividad)
        db.session.commit()

        # Enlace directo a WhatsApp
        tel_raw = cliente.telefono or ''
        tel = re.sub(r'[\s\-\+\(\)]', '', tel_raw)
        if tel and len(tel) == 8:
            tel = '505' + tel
        msg = (f"Hola {cliente.nombre_completo}, adjunto su factura {factura.numero} "
               f"por un total de ${factura.total:.2f}. Gracias por preferirnos.")
        wa_url = f"https://wa.me/{tel}?text={urllib.parse.quote(msg)}" if tel else f"https://wa.me/?text={urllib.parse.quote(msg)}"

        return jsonify({
            "success": True,
            "modo_test": False,
            "factura_id": factura.id,
            "cliente_id": cliente.id,
            "cliente_nombre": cliente.nombre_completo,
            "numero": factura.numero,
            "estado": factura.estado,
            "cantidad_paquetes": len(paquetes_db),
            "paquete_ids": [p.id for p in paquetes_db],
            "total_usd": float(factura.total or 0),
            "total_nio": round(float(factura.total or 0) * TASA_CAMBIO, 2),
            "detalle_url": url_for('facturas.detalle', id=factura.id),
            "pdf_url": url_for('facturas.generar_pdf', id=factura.id),
            "whatsapp_url": wa_url,
            "message": f"Factura {factura.numero} creada para {cliente.nombre_completo} por ${factura.total:,.2f}."
        })
    except Exception as e:
        db.session.rollback()
        return jsonify({"success": False, "error": f"Error al crear factura de {cliente.nombre_completo}: {str(e)}"}), 500

@facturas_bp.route('/eliminar/<int:id>', methods=['POST'])
@login_required
def eliminar(id):
    if current_user.rol != 'admin':
        flash('No tienes permisos para eliminar facturas.', 'error')
        return redirect(url_for('facturas.index'))
        
    factura = Factura.query.get_or_404(id)
        
    for p in factura.paquetes:
        p.factura_id = None
        
    from models import Pago
    pagos = Pago.query.filter_by(factura_id=factura.id).all()
    for pago in pagos:
        db.session.delete(pago)
        
    numero = factura.numero
    db.session.delete(factura)
    db.session.commit()
    
    from models import registrar_actividad
    registrar_actividad(current_user.id, 'Eliminó Factura', f'Factura {numero} eliminada')
    
    flash('Factura eliminada correctamente.', 'success')
    return redirect(url_for('facturas.index'))

def generar_pdf_factura(factura):
    from reportlab.lib.pagesizes import letter
    from reportlab.lib.styles import getSampleStyleSheet, ParagraphStyle
    from reportlab.lib.units import inch
    from reportlab.lib import colors
    from reportlab.platypus import SimpleDocTemplate, Table, TableStyle, Paragraph, Spacer, Image
    from reportlab.lib.enums import TA_CENTER, TA_RIGHT, TA_LEFT
    import os

    buffer = io.BytesIO()
    doc = SimpleDocTemplate(buffer, pagesize=letter,
                            rightMargin=0.75*inch, leftMargin=0.75*inch,
                            topMargin=0.75*inch, bottomMargin=0.75*inch,
                            title=f"Factura {factura.numero}",
                            author="BJJ SYSTEM")

    styles = getSampleStyleSheet()
    COLOR_PRIMARIO = colors.HexColor('#3d5ba0')
    COLOR_ACENTO = colors.HexColor('#3d5ba0')

    story = []

    # Encabezado con Logo
    logo_path = os.path.join(os.path.dirname(os.path.dirname(__file__)), 'static', 'logoazul.PNG')
    
    if os.path.exists(logo_path):
        header_left = Image(logo_path, width=3.5*inch, height=1.2*inch, kind='proportional')
        header_left.hAlign = 'LEFT'
    else:
        header_left = Paragraph('<font size=22 color="#3d5ba0"><b>ENVÍOS BJJ</b></font>', styles['Normal'])

    company_info_text = (
        '<font size=9 color="#333333">'
        '<b>RUC:</b> 001-220905-1038A<br/>'
        '<b>Dirección:</b> Villa flor Norte, Iglesia Catolica, 3C N, 10vrs E. Casa 1031'
        '</font>'
    )

    header_data = [
        [header_left,
         Paragraph(f'<font size=10 color="#666666">FACTURA<br/><font size=16 color="#3d5ba0"><b>{factura.numero}</b></font></font>', styles['Normal'])]
    ]
    header_table = Table(header_data, colWidths=[4*inch, 3*inch])
    header_table.setStyle(TableStyle([
        ('ALIGN', (1, 0), (1, 0), 'RIGHT'),
        ('VALIGN', (0, 0), (-1, -1), 'MIDDLE'),
    ]))
    story.append(header_table)
    story.append(Spacer(1, 0.1*inch))
    story.append(Paragraph(company_info_text, styles['Normal']))
    story.append(Spacer(1, 0.2*inch))

    # Línea separadora
    line = Table([['']], colWidths=[7*inch], rowHeights=[3])
    line.setStyle(TableStyle([('BACKGROUND', (0,0), (-1,-1), COLOR_ACENTO)]))
    story.append(line)
    story.append(Spacer(1, 0.2*inch))

    # Info cliente y factura
    info_data = [
        [Paragraph('<b>FACTURAR A:</b>', styles['Normal']),
         Paragraph('<b>DETALLES:</b>', styles['Normal'])],
        [Paragraph(factura.cliente.nombre_completo, styles['Normal']),
         Paragraph(f'Fecha: {factura.fecha_emision.strftime("%d/%m/%Y")}', styles['Normal'])],
        [Paragraph(f'Cédula: {factura.cliente.cedula}', styles['Normal']),
         Paragraph(f'Estado: {factura.estado.upper()}', styles['Normal'])],
        [Paragraph(f'Tel: {factura.cliente.telefono or "-"}', styles['Normal']), Paragraph('', styles['Normal'])],
        [Paragraph(f'Email: {factura.cliente.email or "-"}', styles['Normal']), Paragraph('', styles['Normal'])],
    ]
    info_table = Table(info_data, colWidths=[3.5*inch, 3.5*inch])
    info_table.setStyle(TableStyle([
        ('VALIGN', (0,0), (-1,-1), 'TOP'),
        ('FONTSIZE', (0,0), (-1,-1), 10),
    ]))
    story.append(info_table)
    story.append(Spacer(1, 0.3*inch))

    # Tabla de paquetes
    table_data = [['#', 'Paquete', 'Guía de Rastreo', 'Tipo', 'Peso (lb)', 'Costo']]
    
    cell_style = ParagraphStyle('CellStyle', parent=styles['Normal'], fontSize=9, wordWrap='CJK')
    
    for i, p in enumerate(factura.paquetes, 1):
        tipo = 'Aéreo' if p.tipo_envio == 'aereo' else 'Marítimo'
        nombre_p = Paragraph(p.nombre, cell_style)
        rastreo_p = Paragraph(p.numero_seguimiento or '—', cell_style)
        table_data.append([
            str(i), nombre_p, rastreo_p, tipo,
            f'{p.peso:.2f}', f'${p.costo:.2f}'
        ])

    col_widths = [0.4*inch, 1.8*inch, 1.8*inch, 1*inch, 0.9*inch, 0.9*inch]
    paquetes_table = Table(table_data, colWidths=col_widths)
    paquetes_table.setStyle(TableStyle([
        ('BACKGROUND', (0,0), (-1,0), COLOR_PRIMARIO),
        ('TEXTCOLOR', (0,0), (-1,0), colors.white),
        ('FONTNAME', (0,0), (-1,0), 'Helvetica-Bold'),
        ('FONTSIZE', (0,0), (-1,-1), 9),
        ('ALIGN', (4,0), (5,-1), 'RIGHT'),
        ('ALIGN', (0,0), (0,-1), 'CENTER'),
        ('VALIGN', (0,0), (-1,-1), 'MIDDLE'),
        ('ROWBACKGROUNDS', (0,1), (-1,-1), [colors.white, colors.HexColor('#f5f5f5')]),
        ('GRID', (0,0), (-1,-1), 0.5, colors.HexColor('#dddddd')),
        ('TOPPADDING', (0,0), (-1,-1), 6),
        ('BOTTOMPADDING', (0,0), (-1,-1), 6),
    ]))
    story.append(paquetes_table)
    story.append(Spacer(1, 0.2*inch))

    # Total
    total_cordobas = factura.total * 37
    total_data = [
        ['', '', '', '', 'TOTAL $:', f'${factura.total:.2f}'],
        ['', '', '', '', 'TOTAL C$:', f'C${total_cordobas:.2f}']
    ]
    total_table = Table(total_data, colWidths=col_widths)
    total_table.setStyle(TableStyle([
        ('FONTNAME', (4,0), (5,1), 'Helvetica-Bold'),
        ('FONTSIZE', (4,0), (5,0), 11),
        ('FONTSIZE', (4,1), (5,1), 10),
        ('ALIGN', (4,0), (4,1), 'LEFT'),
        ('ALIGN', (5,0), (5,1), 'RIGHT'),
        ('BACKGROUND', (4,0), (5,1), COLOR_ACENTO),
        ('TEXTCOLOR', (4,0), (5,1), colors.white),
        ('TOPPADDING', (4,0), (5,1), 6),
        ('BOTTOMPADDING', (4,0), (5,1), 6),
        ('LINEBELOW', (4,0), (5,0), 0.5, colors.white),
    ]))
    story.append(total_table)

    # Detalle de pago si la factura está pagada
    if factura.estado == 'pagada' and factura.pagos:
        import html as html_lib
        pago = factura.pagos[0]
        story.append(Spacer(1, 0.2*inch))
        pago_lines = [f'<b>Método de Pago:</b> {html_lib.escape(str(pago.metodo_pago or ""))}']
        if pago.monto_recibido is not None:
            pago_lines.append(f'<b>Pagó con:</b> {html_lib.escape(pago.monto_recibido_texto)}')
            if pago.vuelto is not None:
                pago_lines.append(f'<b>Vuelto:</b> {html_lib.escape(pago.vuelto_texto)}')
        if pago.referencia:
            pago_lines.append(f'<b>Referencia:</b> {html_lib.escape(str(pago.referencia))}')
        if pago.fecha_pago:
            pago_lines.append(f'<b>Fecha de Pago:</b> {pago.fecha_pago.strftime("%d/%m/%Y %H:%M")}')

        pago_box = Table(
            [[Paragraph('<br/>'.join(pago_lines), styles['Normal'])]],
            colWidths=[7*inch]
        )
        pago_box.setStyle(TableStyle([
            ('BACKGROUND', (0,0), (-1,-1), colors.HexColor('#f0fdf4')),
            ('BOX', (0,0), (-1,-1), 0.75, colors.HexColor('#86efac')),
            ('LEFTPADDING', (0,0), (-1,-1), 10),
            ('RIGHTPADDING', (0,0), (-1,-1), 10),
            ('TOPPADDING', (0,0), (-1,-1), 8),
            ('BOTTOMPADDING', (0,0), (-1,-1), 8),
        ]))
        story.append(pago_box)

    if factura.notas:
        story.append(Spacer(1, 0.3*inch))
        story.append(Paragraph(f'<b>Notas:</b> {factura.notas}', styles['Normal']))

    story.append(Spacer(1, 0.5*inch))
    story.append(Paragraph('<font size=12 color="#000000"><b>Gracias por confiar su carga con nosotros.</b></font>', styles['Normal']))

    doc.build(story)
    return buffer.getvalue()

@facturas_bp.route('/exportar')
@login_required
def exportar():
    if current_user.rol != 'admin':
        flash('No tienes permisos para exportar datos.', 'error')
        return redirect(url_for('facturas.index'))
        
    estado = request.args.get('estado', '')
    filtro_fecha = request.args.get('filtro_fecha', '')
    dia = request.args.get('dia', '')
    mes = request.args.get('mes', '')
    semana = request.args.get('semana', '')

    query = Factura.query.options(joinedload(Factura.cliente), joinedload(Factura.paquetes)).join(Cliente)
    if estado:
        query = query.filter(Factura.estado == estado)

    if filtro_fecha == 'dia' and dia:
        from datetime import datetime, time
        target_date = datetime.strptime(dia, '%Y-%m-%d').date()
        start_date = datetime.combine(target_date, time.min)
        end_date = datetime.combine(target_date, time.max)
        query = query.filter(Factura.fecha_emision >= start_date, Factura.fecha_emision <= end_date)
    elif filtro_fecha == 'mes' and mes:
        year, month = map(int, mes.split('-'))
        import calendar
        from datetime import datetime
        _, last_day = calendar.monthrange(year, month)
        start_date = datetime(year, month, 1)
        end_date = datetime(year, month, last_day, 23, 59, 59)
        query = query.filter(Factura.fecha_emision >= start_date, Factura.fecha_emision <= end_date)
    elif filtro_fecha == 'semana' and semana:
        from datetime import datetime, timedelta
        year_str, week_str = semana.split('-W')
        start_date = datetime.strptime(semana + '-1', '%G-W%V-%u')
        end_date = start_date + timedelta(days=7)
        query = query.filter(Factura.fecha_emision >= start_date, Factura.fecha_emision < end_date)

    facturas = query.order_by(Factura.fecha_emision.desc()).all()

    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Facturas"

    headers = ['ID', 'Número Factura', 'Cliente', 'Cédula', 'Fecha Emisión', 'Tipo de Envío', 'Total Libras', 'Total Facturado ($)', 'Total Facturado (C$)', 'Costo Agencia ($)', 'Ganancia ($)', 'Cant. Paquetes', 'Warehouses', 'Notas']
    ws.append(headers)

    for col in range(1, len(headers) + 1):
        cell = ws.cell(row=1, column=col)
        cell.font = openpyxl.styles.Font(bold=True, color='FFFFFF')
        cell.fill = openpyxl.styles.PatternFill(start_color='3D5BA0', end_color='3D5BA0', fill_type='solid')

    from models import COSTOS_AGENCIA
    for f in facturas:
        costo_agencia_total = 0
        total_libras = 0
        for p in f.paquetes:
            total_libras += p.peso
            if getattr(p, 'categoria', 'general') in ['celular', 'laptop']:
                origen_key = p.origen if getattr(p, 'origen', None) else 'miami'
                costo_unidad = COSTOS_AGENCIA.get(origen_key, COSTOS_AGENCIA['miami']).get(p.categoria, 0)
                costo_agencia_total += (p.cantidad or 1) * costo_unidad
            else:
                origen = p.origen if getattr(p, 'origen', None) else 'miami'
                tarifas_origen = COSTOS_AGENCIA.get(origen, COSTOS_AGENCIA['miami'])
                tipo = 'aereo' if str(p.tipo_envio).strip().lower() in ['aereo', 'aéreo'] else 'maritimo'
                tarifa_aplicada = tarifas_origen.get(tipo, tarifas_origen['aereo'])
                costo_agencia_total += (p.peso * tarifa_aplicada)
            
        costo_agencia = round(costo_agencia_total, 2)
        total_facturado = round(f.total, 2)
        ganancia = round(total_facturado - costo_agencia, 2)
        warehouses_list = [p.warehouse for p in f.paquetes if p.warehouse]
        warehouses_str = ', '.join(warehouses_list) if warehouses_list else ''
        
        tipos_envio = list(set([p.tipo_envio.upper() for p in f.paquetes if p.tipo_envio]))
        tipo_envio_str = ', '.join(tipos_envio) if tipos_envio else ''
        
        ws.append([
            f.id,
            f.numero,
            f.cliente.nombre_completo,
            f.cliente.cedula,
            f.fecha_emision.strftime('%Y-%m-%d %H:%M') if f.fecha_emision else '',
            tipo_envio_str,
            total_libras,
            total_facturado,
            round(total_facturado * 37, 2),
            costo_agencia,
            ganancia,
            len(f.paquetes),
            warehouses_str,
            f.notas or ''
        ])

    for col in ws.columns:
        max_length = 0
        column = col[0].column_letter
        for cell in col:
            try:
                if len(str(cell.value)) > max_length:
                    max_length = len(str(cell.value))
            except:
                pass
        ws.column_dimensions[column].width = (max_length + 2)

    buffer = io.BytesIO()
    wb.save(buffer)
    buffer.seek(0)

    from models import get_local_now
    filename = f"Facturas_{get_local_now().strftime('%Y%m%d_%H%M%S')}.xlsx"
    
    response = make_response(buffer.getvalue())
    response.headers['Content-Type'] = 'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet'
    response.headers['Content-Disposition'] = f'attachment; filename="{filename}"'
    return response

@facturas_bp.route('/fix-entregados')
@login_required
def fix_entregados():
    if current_user.rol != 'admin':
        return "Acceso denegado."
    facturas_pagadas = Factura.query.filter_by(estado='pagada').all()
    count = 0
    from models import HistorialRastreo
    for f in facturas_pagadas:
        for p in f.paquetes:
            if p.estado_rastreo != 'entregado':
                p.estado_rastreo = 'entregado'
                h = HistorialRastreo(
                    paquete_id=p.id, estado='entregado', ubicacion='Agencia',
                    comentarios='Actualización automática retroactiva', creado_por=current_user.id
                )
                db.session.add(h)
                count += 1
    db.session.commit()
    return f"Se actualizaron {count} paquetes a 'entregado'. Ya puedes volver a la página principal."
