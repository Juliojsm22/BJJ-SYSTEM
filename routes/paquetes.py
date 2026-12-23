from flask import Blueprint, render_template, redirect, url_for, flash, request, jsonify, make_response
from markupsafe import Markup
from flask_login import login_required, current_user
from sqlalchemy.orm import joinedload
from models import Paquete, Cliente, db, HistorialRastreo, Tarifa
import io
import openpyxl
import os
import re

paquetes_bp = Blueprint('paquetes', __name__, url_prefix='/paquetes')

@paquetes_bp.route('/')
@login_required
def index():
    from flask import session
    from sqlalchemy.orm import load_only

    if request.args.get('clear'):
        session.pop('paquetes_filters', None)
        return redirect(url_for('paquetes.index'))

    has_filter_args = any(k in request.args for k in ('q', 'tipo', 'estado', 'notificado'))
    if has_filter_args:
        q = request.args.get('q', '').strip()
        tipo = request.args.get('tipo', '')
        estado = request.args.get('estado', '')
        notificado = request.args.get('notificado', '')
        session['paquetes_filters'] = {
            'q': q,
            'tipo': tipo,
            'estado': estado,
            'notificado': notificado
        }
    else:
        filtros = session.get('paquetes_filters') or {}
        q = filtros.get('q', '')
        tipo = filtros.get('tipo', '')
        estado = filtros.get('estado', '')
        notificado = filtros.get('notificado', '')

    per_page_arg = request.args.get('per_page', type=int)
    if per_page_arg in (15, 25, 50, 100):
        per_page = per_page_arg
        session['paquetes_per_page'] = per_page
    else:
        per_page = session.get('paquetes_per_page', 25)
        if per_page not in (15, 25, 50, 100):
            per_page = 25

    page = max(1, request.args.get('page', 1, type=int))

    # Solo cargar columnas necesarias de Cliente y evitar JOIN innecesario a Factura
    query = Paquete.query.options(
        joinedload(Paquete.cliente).load_only(Cliente.id, Cliente.nombre_completo)
    ).join(Cliente).filter(Cliente.activo == True)

    if q:
        q_clean = re.sub(r'[^a-zA-Z0-9]', '', q).upper()
        base_wr = re.search(r'WR\d+', q_clean, flags=re.I)
        base_wr_str = base_wr.group(0).upper() if base_wr else ''

        conds = [
            Paquete.nombre.ilike(f'%{q}%'),
            Cliente.nombre_completo.ilike(f'%{q}%'),
            Paquete.warehouse.ilike(f'%{q}%'),
            Paquete.numero_seguimiento.ilike(f'%{q}%'),
            Paquete.tracking_number.ilike(f'%{q}%')
        ]
        if base_wr_str and base_wr_str.lower() != q.lower():
            conds.append(Paquete.warehouse.ilike(f'%{base_wr_str}%'))
        query = query.filter(db.or_(*conds))

    if tipo:
        query = query.filter(Paquete.tipo_envio == tipo)
    if estado == 'sin_facturar':
        query = query.filter(Paquete.factura_id == None)
    elif estado == 'facturado':
        query = query.filter(Paquete.factura_id != None)
    if notificado == 'si':
        query = query.filter(Paquete.notificado_whatsapp == True)
    elif notificado == 'no':
        query = query.filter(Paquete.notificado_whatsapp == False)

    pagination = query.order_by(
        Paquete.registrado_en.desc(),
        Paquete.id.desc()
    ).paginate(page=page, per_page=per_page, error_out=False)

    if pagination.pages > 0 and page > pagination.pages:
        pagination = query.order_by(
            Paquete.registrado_en.desc(),
            Paquete.id.desc()
        ).paginate(page=pagination.pages, per_page=per_page, error_out=False)

    return render_template(
        'paquetes/index.html',
        paquetes=pagination.items,
        pagination=pagination,
        per_page=per_page,
        q=q,
        tipo=tipo,
        estado=estado,
        notificado=notificado
    )

@paquetes_bp.route('/nuevo', methods=['GET', 'POST'])
@login_required
def nuevo():
    clientes = Cliente.query.filter_by(activo=True).order_by(Cliente.nombre_completo).all()
    cliente_id = request.args.get('cliente_id')

    if request.method == 'POST':
        cliente_id_form = int(request.form.get('cliente_id'))
        cliente = Cliente.query.get(cliente_id_form)
        
        nombres = request.form.getlist('nombre[]')
        descripciones = request.form.getlist('descripcion[]')
        pesos = request.form.getlist('peso[]')
        tipos_envio = request.form.getlist('tipo_envio[]')
        origenes = request.form.getlist('origen[]')
        numeros_seguimiento = request.form.getlist('numero_seguimiento[]')
        warehouses = request.form.getlist('warehouse[]')
        estados_rastreo = request.form.getlist('estado_rastreo[]')
        categorias = request.form.getlist('categoria[]')
        cantidades = request.form.getlist('cantidad[]')
        
        # Validar números de seguimiento duplicados antes de guardar
        numeros_vistos = set()
        for num in numeros_seguimiento:
            num_strip = num.strip()
            if num_strip:
                if num_strip in numeros_vistos:
                    flash(f'El número de seguimiento "{num_strip}" está duplicado en el formulario.', 'error')
                    return redirect(request.url)
                numeros_vistos.add(num_strip)
                
                existente = Paquete.query.filter_by(numero_seguimiento=num_strip).first()
                if existente:
                    flash(f'El número de seguimiento "{num_strip}" ya está registrado en el paquete {existente.tracking_number}.', 'error')
                    return redirect(request.url)
                    
        paquetes_creados = []
        costo_total = 0
        
        for i in range(len(nombres)):
            peso = int(pesos[i] if pesos[i] else 0)
            tipo_envio = tipos_envio[i]
            numero_seg = numeros_seguimiento[i].strip()
            
            origen = origenes[i] if i < len(origenes) else 'miami'
            categoria = categorias[i] if i < len(categorias) else 'general'
            cantidad = int(cantidades[i] if i < len(cantidades) and cantidades[i] else 1)
            
            paquete = Paquete(
                nombre=nombres[i].strip(),
                descripcion=descripciones[i].strip() if i < len(descripciones) else '',
                peso=peso,
                tipo_envio=tipo_envio,
                origen=origen,
                categoria=categoria,
                cantidad=cantidad,
                cliente_id=cliente_id_form,
                numero_seguimiento=numero_seg,
                warehouse=warehouses[i].strip() if i < len(warehouses) and warehouses[i].strip() else None,
                estado_rastreo=estados_rastreo[i] if i < len(estados_rastreo) else 'bodega_miami',
                registrado_por=current_user.id
            )
            paquete.save()
            costo_total += paquete.costo
            paquetes_creados.append(paquete)
            
            historial_inicial = HistorialRastreo(
                paquete_id=paquete.id,
                estado=paquete.estado_rastreo,
                ubicacion=origen.replace('_', ' ').title(),
                comentarios='Paquete registrado en el sistema',
                creado_por=current_user.id
            )
            db.session.add(historial_inicial)
            
        db.session.commit()
        
        if paquetes_creados:
            from models import registrar_actividad
            registrar_actividad(current_user.id, 'Registró Paquetes', f'Registró {len(paquetes_creados)} paquete(s) para {cliente.nombre_completo}')
            
            accion = request.form.get('accion')
            if accion == 'facturar':
                from models import Factura
                factura = Factura(
                    numero=Factura.generar_numero(),
                    cliente_id=cliente.id,
                    notas='',
                    creado_por=current_user.id,
                    estado='borrador'
                )
                db.session.add(factura)
                db.session.flush()

                for p in paquetes_creados:
                    p.factura_id = factura.id
                
                factura.actualizar_total()
                db.session.commit()
                
                registrar_actividad(current_user.id, 'Creó Factura', f'Factura {factura.numero} generada automáticamente')
                flash(f'Paquetes registrados y factura {factura.numero} creada con éxito.', 'success')
                return redirect(url_for('facturas.detalle', id=factura.id))
            
            flash(f'Se registraron {len(paquetes_creados)} paquete(s) con éxito. Costo total estimado: ${costo_total:.2f}', 'success')
            
        return redirect(url_for('paquetes.index'))

    return render_template('paquetes/nuevo.html', clientes=clientes, cliente_id=cliente_id)

@paquetes_bp.route('/editar/<int:id>', methods=['GET', 'POST'])
@login_required
def editar(id):
    paquete = Paquete.query.get_or_404(id)
    clientes = Cliente.query.filter_by(activo=True).order_by(Cliente.nombre_completo).all()

    if request.method == 'POST':
        peso = int(request.form.get('peso', 0))
        cantidad = int(request.form.get('cantidad', 1))
        tipo_envio = request.form.get('tipo_envio')
        origen = request.form.get('origen', 'miami')
        categoria = request.form.get('categoria', 'general')
        cliente_id = int(request.form.get('cliente_id'))
        
        cliente = Cliente.query.get(cliente_id)

        numero_seguimiento = request.form.get('numero_seguimiento', '').strip()
        if numero_seguimiento and numero_seguimiento != paquete.numero_seguimiento:
            existente = Paquete.query.filter_by(numero_seguimiento=numero_seguimiento).first()
            if existente:
                flash(f'El número de seguimiento "{numero_seguimiento}" ya está registrado en el paquete {existente.tracking_number}.', 'error')
                return redirect(request.url)

        paquete.nombre = request.form.get('nombre').strip()
        paquete.descripcion = request.form.get('descripcion', '').strip()
        paquete.peso = peso
        paquete.cantidad = cantidad
        paquete.tipo_envio = tipo_envio
        paquete.origen = origen
        paquete.categoria = categoria
        paquete.numero_seguimiento = numero_seguimiento
        paquete.estado_rastreo = request.form.get('estado_rastreo', paquete.estado_rastreo)
        paquete.costo = paquete.calcular_costo()
        paquete.cliente_id = int(request.form.get('cliente_id'))
        
        if current_user.rol == 'admin':
            registrado_en_str = request.form.get('registrado_en')
            if registrado_en_str:
                try:
                    from datetime import datetime
                    paquete.registrado_en = datetime.strptime(registrado_en_str, '%Y-%m-%dT%H:%M')
                except ValueError:
                    pass

        if paquete.factura:
            paquete.factura.actualizar_total()
            
        db.session.commit()
        
        from models import registrar_actividad
        registrar_actividad(current_user.id, 'Editó Paquete', f'Actualizó paquete {paquete.tracking_number}')
        
        flash('Paquete actualizado.', 'success')
        return redirect(url_for('paquetes.index'))

    return render_template('paquetes/form.html', clientes=clientes, paquete=paquete, cliente_id=paquete.cliente_id)

@paquetes_bp.route('/eliminar/<int:id>', methods=['POST'])
@login_required
def eliminar(id):
    if current_user.rol != 'admin':
        flash('Solo los administradores pueden eliminar paquetes.', 'error')
        return redirect(url_for('paquetes.index'))
        
    paquete = Paquete.query.get_or_404(id)
    if paquete.factura_id:
        flash('No se puede eliminar un paquete facturado.', 'error')
        return redirect(url_for('paquetes.index'))
    db.session.delete(paquete)
    db.session.commit()
    
    from models import registrar_actividad
    registrar_actividad(current_user.id, 'Eliminó Paquete', f'Eliminó paquete {paquete.tracking_number}')
    
    flash('Paquete eliminado.', 'success')
    return redirect(url_for('paquetes.index'))

@paquetes_bp.route('/calcular-costo')
@login_required
def calcular_costo():
    peso = int(float(request.args.get('peso', 0)))
    cantidad = int(request.args.get('cantidad', 1))
    tipo = request.args.get('tipo', 'aereo')
    origen = request.args.get('origen', 'miami')
    categoria = request.form.get('categoria') or request.args.get('categoria', 'general')
    cliente_id = request.args.get('cliente_id')
    
    # Creamos un paquete temporal (en memoria) para aprovechar la lógica de calcular_costo()
    p_temp = Paquete(peso=peso, cantidad=cantidad, tipo_envio=tipo, origen=origen, categoria=categoria)
    if cliente_id:
        p_temp.cliente_id = int(cliente_id)
        
    costo = p_temp.calcular_costo()
    tarifa_aplicada = costo / peso if peso > 0 else 0
    return jsonify({'costo': costo, 'tarifa': tarifa_aplicada})

@paquetes_bp.route('/tarifas-cliente')
@login_required
def tarifas_cliente():
    cliente_id = request.args.get('cliente_id')
    
    origenes = ['miami', 'espana', 'panama', 'los_angeles']
    tipos = ['aereo', 'maritimo']
    
    result = {}
    for origen in origenes:
        result[origen] = {}
        # Tipos regulares
        for tipo in tipos:
            p = Paquete(peso=1, tipo_envio=tipo, origen=origen, categoria='general')
            if cliente_id:
                p.cliente_id = int(cliente_id)
            result[origen][tipo] = p.calcular_costo()
        # Tipos de tecnologia
        for cat in ['celular', 'laptop']:
            p_tec = Paquete(peso=0, cantidad=1, tipo_envio='aereo', origen=origen, categoria=cat)
            if cliente_id:
                p_tec.cliente_id = int(cliente_id)
            result[origen][cat] = p_tec.calcular_costo()
            
    return jsonify(result)

@paquetes_bp.route('/<int:id>/historial', methods=['GET', 'POST'])
@login_required
def historial(id):
    paquete = Paquete.query.get_or_404(id)
    if request.method == 'POST':
        estado = request.form.get('estado').strip()
        ubicacion = request.form.get('ubicacion', '').strip()
        comentarios = request.form.get('comentarios', '').strip()

        if estado:
            nuevo_historial = HistorialRastreo(
                paquete_id=paquete.id,
                estado=estado,
                ubicacion=ubicacion,
                comentarios=comentarios,
                creado_por=current_user.id
            )
            paquete.estado_rastreo = estado
            db.session.add(nuevo_historial)
            db.session.commit()
            
            from models import registrar_actividad
            registrar_actividad(current_user.id, 'Actualizó Rastreo', f'Paquete {paquete.tracking_number} a estado "{estado}"')
            
            flash('Historial actualizado correctamente.', 'success')
            return redirect(url_for('paquetes.historial', id=paquete.id))

    return render_template('paquetes/historial.html', paquete=paquete)

@paquetes_bp.route('/exportar')
@login_required
def exportar():
    if current_user.rol != 'admin':
        flash('No tienes permisos para exportar datos.', 'error')
        return redirect(url_for('paquetes.index'))
        
    q = request.args.get('q', '')
    tipo = request.args.get('tipo', '')
    estado = request.args.get('estado', '')
    filtro_fecha = request.args.get('filtro_fecha', '')
    dia = request.args.get('dia', '')
    mes = request.args.get('mes', '')
    semana = request.args.get('semana', '')

    query = Paquete.query.options(joinedload(Paquete.cliente), joinedload(Paquete.factura)).join(Cliente).filter(Cliente.activo == True)
    if q:
        query = query.filter(
            (Paquete.nombre.ilike(f'%{q}%')) |
            (Cliente.nombre_completo.ilike(f'%{q}%')) |
            (Paquete.numero_seguimiento.ilike(f'%{q}%'))
        )
    if tipo:
        query = query.filter(Paquete.tipo_envio == tipo)
    if estado == 'sin_facturar':
        query = query.filter(Paquete.factura_id == None)
    elif estado == 'facturado':
        query = query.filter(Paquete.factura_id != None)

    if filtro_fecha == 'dia' and dia:
        from datetime import datetime, time
        target_date = datetime.strptime(dia, '%Y-%m-%d').date()
        start_date = datetime.combine(target_date, time.min)
        end_date = datetime.combine(target_date, time.max)
        query = query.filter(Paquete.registrado_en >= start_date, Paquete.registrado_en <= end_date)
    elif filtro_fecha == 'mes' and mes:
        year, month = map(int, mes.split('-'))
        import calendar
        from datetime import datetime
        _, last_day = calendar.monthrange(year, month)
        start_date = datetime(year, month, 1)
        end_date = datetime(year, month, last_day, 23, 59, 59)
        query = query.filter(Paquete.registrado_en >= start_date, Paquete.registrado_en <= end_date)
    elif filtro_fecha == 'semana' and semana:
        from datetime import datetime, timedelta
        year_str, week_str = semana.split('-W')
        start_date = datetime.strptime(semana + '-1', '%G-W%V-%u')
        end_date = start_date + timedelta(days=7)
        query = query.filter(Paquete.registrado_en >= start_date, Paquete.registrado_en < end_date)

    paquetes = query.order_by(Paquete.registrado_en.desc()).all()

    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Paquetes"

    headers = ['ID', 'Tracking (Sistema)', 'Guía Rastreo', 'Cliente', 'Contenido', 'Peso (lb)', 'Tipo', 'Precio Costo ($)', 'Precio Venta ($)', 'Precio Venta (C$)', 'Ganancia ($)', 'Estado Actual', 'Facturado', 'Fecha Registro']
    ws.append(headers)

    for col in range(1, len(headers) + 1):
        cell = ws.cell(row=1, column=col)
        cell.font = openpyxl.styles.Font(bold=True, color='FFFFFF')
        cell.fill = openpyxl.styles.PatternFill(start_color='3D5BA0', end_color='3D5BA0', fill_type='solid')

    import re
    def clean_text(val):
        if isinstance(val, str):
            return re.sub(r'[\x00-\x08\x0b\x0c\x0e-\x1f]', '', val)
        return val

    for p in paquetes:
        if p.categoria in ['celular', 'laptop']:
            origen_key = p.origen if p.origen else 'miami'
            from models import COSTOS_AGENCIA
            costo_unidad = COSTOS_AGENCIA.get(origen_key, COSTOS_AGENCIA['miami']).get(p.categoria, 0)
            precio_costo = round((p.cantidad or 1) * costo_unidad, 2)
        else:
            precio_costo = round((p.peso * 5.0) if p.tipo_envio == 'aereo' else (p.peso * 1.6), 2)
            
        precio_venta = round(p.costo or 0, 2)
        ganancia = round(precio_venta - precio_costo, 2)
        
        row = [
            p.id,
            p.tracking_number,
            p.numero_seguimiento or '',
            p.cliente.nombre_completo,
            p.nombre,
            p.peso,
            p.tipo_envio.upper() if p.tipo_envio else '',
            precio_costo,
            precio_venta,
            round(precio_venta * 37, 2),
            ganancia,
            p.estado_rastreo.replace('_', ' ').title() if p.estado_rastreo else '',
            'SÍ' if p.factura_id else 'NO',
            p.registrado_en.strftime('%Y-%m-%d %H:%M') if p.registrado_en else ''
        ]
        ws.append([clean_text(v) for v in row])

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
    filename = f"Paquetes_{get_local_now().strftime('%Y%m%d_%H%M%S')}.xlsx"
    
    response = make_response(buffer.getvalue())
    response.headers['Content-Type'] = 'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet'
    response.headers['Content-Disposition'] = f'attachment; filename="{filename}"'
    return response

import urllib.request
import urllib.parse
import urllib.error
import http.cookiejar
import time
import unicodedata
import json
import csv
import difflib

class AereomarClient:
    def __init__(self, username, password):
        self.username = username
        self.password = password
        self.cj = http.cookiejar.CookieJar()
        self.opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(self.cj))
        self.logged_in = False
        self.last_login_time = 0
        self.headers = {
            'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36'
        }

    def login(self):
        try:
            home_url = 'https://aereomarexpress.multitrack.trackingpremium.us/'
            login_url = 'https://aereomarexpress.multitrack.trackingpremium.us/login_check'
            
            # GET inicial
            req_home = urllib.request.Request(home_url, headers=self.headers)
            self.opener.open(req_home, timeout=10)
            
            # POST credenciales
            login_data = urllib.parse.urlencode({
                '_username': self.username,
                '_password': self.password
            }).encode('utf-8')
            
            headers_post = dict(self.headers)
            headers_post['Content-Type'] = 'application/x-www-form-urlencoded'
            headers_post['Referer'] = home_url
            
            req_login = urllib.request.Request(login_url, data=login_data, headers=headers_post)
            self.opener.open(req_login, timeout=15)
            self.logged_in = True
            self.last_login_time = time.time()
            return True
        except Exception as e:
            print("Error en login Aereomar:", e)
            self.logged_in = False
            return False

    def ensure_logged_in(self):
        if not self.logged_in or (time.time() - self.last_login_time > 1500):
            return self.login()
        return True

    def fetch_whrec_trackings(self, whrec_ruta):
        if not self.ensure_logged_in():
            return []
        
        try:
            url = f"https://aereomarexpress.multitrack.trackingpremium.us{whrec_ruta}"
            req = urllib.request.Request(url, headers=self.headers)
            html = self.opener.open(req, timeout=10).read().decode('utf-8', errors='ignore')
            
            if 'login_check' in html or len(html) < 15000:
                self.login()
                req = urllib.request.Request(url, headers=self.headers)
                html = self.opener.open(req, timeout=10).read().decode('utf-8', errors='ignore')
                
            rows = re.findall(r'<tr[^>]*>(.*?)</tr>', html, re.DOTALL)
            results = []
            for r in rows:
                clean_cells = re.findall(r'<td[^>]*>(.*?)</td>', r, re.DOTALL)
                cells = [re.sub(r'<[^>]+>', '', c).strip() for c in clean_cells]
                if len(cells) >= 8 and 'XP' in cells[0]:
                    pkg_code = cells[0]
                    desc = cells[5] if len(cells) > 5 else ""
                    carrier_tracking = cells[7] if len(cells) > 7 else ""
                    raw_weight = cells[11] if len(cells) > 11 else ""
                    
                    weight = 0
                    w_m = re.search(r'([\d\.]+)', raw_weight)
                    if w_m:
                        try:
                            weight = float(w_m.group(1))
                        except Exception:
                            weight = 0
                            
                    results.append({
                        "pkg_code": pkg_code,
                        "carrier_tracking": carrier_tracking,
                        "description": desc,
                        "weight": weight
                    })
            return results
        except Exception as e:
            print("Error extrayendo whrec trackings:", e)
            return []

aereomar_client = AereomarClient(
    os.environ.get('AEREOMAR_USER', 'enviosbjjexpress@gmail.com'),
    os.environ.get('AEREOMAR_PASS', 'Julio100!')
)

@paquetes_bp.route('/fetch_aereomar', methods=['POST'])
@login_required
def fetch_aereomar():
    data = request.get_json() or {}
    tracking_full = data.get('tracking_number', '').strip()
    search_type_hint = data.get('search_type', '').strip().lower() # 'warehouse', 'tracking', or ''
    
    if not tracking_full:
        return jsonify({"success": False, "error": "No se proporcionó número para buscar"})
    
    def normalize_str(s):
        if not s:
            return ""
        s = unicodedata.normalize('NFKD', s).encode('ASCII', 'ignore').decode('utf-8')
        return re.sub(r'[^a-zA-Z0-9\s]', ' ', s).lower().strip()
    
    base_tracking_match = re.match(r'^(WR\d+)', tracking_full, re.IGNORECASE)
    is_warehouse_query = (search_type_hint == 'warehouse') or bool(base_tracking_match) or tracking_full.upper().startswith('WR')
    
    def fetch_data(search_type, search_number):
        encoded_num = urllib.parse.quote(str(search_number))
        url = f'https://aereomarexpress.multitrack.trackingpremium.us/tracking/search?type={search_type}&number={encoded_num}&user=0&recibo=0&guia=0&consol=0'
        req = urllib.request.Request(url, headers={'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64)', 'X-Requested-With': 'XMLHttpRequest'})
        try:
            resp = urllib.request.urlopen(req, timeout=10).read().decode('utf-8')
            return json.loads(resp)
        except urllib.error.HTTPError as http_err:
            err_body = ""
            try:
                err_body = http_err.read().decode('utf-8', errors='ignore')
            except Exception:
                pass
            if 'recaptcha' in err_body.lower():
                raise RuntimeError("RECAPTCHA_REQUIRED")
            raise

    try:
        json_data = None
        recaptcha_blocked = False
        # Si es tipo warehouse (WR), intentamos type=2 primero
        if is_warehouse_query:
            wr_code = base_tracking_match.group(1).upper() if base_tracking_match else tracking_full.upper()
            try:
                json_data = fetch_data(2, wr_code)
            except RuntimeError as re_err:
                if str(re_err) == "RECAPTCHA_REQUIRED":
                    recaptcha_blocked = True
                json_data = None
            except Exception:
                json_data = None
            if not recaptcha_blocked and not (json_data and len(json_data) >= 6 and json_data[5]):
                try:
                    json_data = fetch_data(4, tracking_full) # fallback tracking
                except RuntimeError as re_err:
                    if str(re_err) == "RECAPTCHA_REQUIRED":
                        recaptcha_blocked = True
                except Exception:
                    pass
        else:
            # Si es tracking normal, intentamos type=4 primero
            try:
                json_data = fetch_data(4, tracking_full)
            except RuntimeError as re_err:
                if str(re_err) == "RECAPTCHA_REQUIRED":
                    recaptcha_blocked = True
                json_data = None
            except Exception:
                json_data = None
            if not recaptcha_blocked and not (json_data and len(json_data) >= 6 and json_data[5]):
                try:
                    json_data = fetch_data(2, tracking_full) # fallback warehouse
                except RuntimeError as re_err:
                    if str(re_err) == "RECAPTCHA_REQUIRED":
                        recaptcha_blocked = True
                except Exception:
                    pass
            if not recaptcha_blocked and not (json_data and len(json_data) >= 6 and json_data[5]):
                try:
                    json_data = fetch_data(3, tracking_full) # fallback recibo/paquete
                except RuntimeError as re_err:
                    if str(re_err) == "RECAPTCHA_REQUIRED":
                        recaptcha_blocked = True
                except Exception:
                    pass

        if recaptcha_blocked:
            return jsonify({
                "success": False,
                "recaptcha": True,
                "error": "Aereomar ahora exige reCAPTCHA en su web. Usa 'Importar Excel' en Paquetes o ingresa los datos manualmente."
            })

        if json_data and len(json_data) >= 6 and json_data[5]:
            basic_data = json_data[5]
            raw_desc = basic_data[0].strip() if len(basic_data) > 0 and basic_data[0] else ""
            weight = basic_data[1] if len(basic_data) > 1 else 0
            
            ship_type_str = str(basic_data[4]).lower() if len(basic_data) > 4 else ""
            ship_type = "aereo"
            if "mar" in ship_type_str or "maritimo" in ship_type_str:
                ship_type = "maritimo"
                
            # Extraer Warehouse
            warehouse = ""
            whrec_ruta = ""
            if len(json_data) > 1 and json_data[1] and isinstance(json_data[1], list):
                if len(json_data[1]) > 0 and 'number' in json_data[1][0]:
                    warehouse = str(json_data[1][0]['number']).strip()
                if len(json_data[1]) > 0 and 'ruta' in json_data[1][0]:
                    whrec_ruta = str(json_data[1][0]['ruta']).strip()
                    
            if not warehouse and is_warehouse_query:
                warehouse = base_tracking_match.group(1).upper() if base_tracking_match else tracking_full.upper()

            # Consultar tracking(s) original(es) de la tienda usando la sesión autenticada
            whrec_items = []
            if whrec_ruta:
                try:
                    whrec_items = aereomar_client.fetch_whrec_trackings(whrec_ruta)
                except Exception as e_wh:
                    print("Error consultando whrec autenticado:", e_wh)

            # Extraer lista de paquetes contenidos en este recibo / warehouse
            packages_list = []
            primary_tracking = ""

            if whrec_items:
                # Usar los datos autenticados con trackings reales de la tienda
                for item in whrec_items:
                    c_track = item.get('carrier_tracking') or item.get('pkg_code')
                    packages_list.append({
                        "numero_seguimiento": c_track,
                        "pkg_code": item.get('pkg_code'),
                        "descripcion": item.get('description') or raw_desc,
                        "peso": item.get('weight') or weight
                    })
                if packages_list:
                    primary_tracking = packages_list[0]['numero_seguimiento']
            else:
                # Fallback al json público
                if len(json_data) > 3 and json_data[3] and isinstance(json_data[3], list):
                    for p_item in json_data[3]:
                        if isinstance(p_item, dict):
                            p_num = str(p_item.get('number', '')).strip()
                            p_desc = str(p_item.get('description', '')).strip()
                            p_weight = p_item.get('weight', 0)
                            if p_num:
                                packages_list.append({
                                    "numero_seguimiento": p_num,
                                    "descripcion": p_desc,
                                    "peso": p_weight
                                })

                if packages_list:
                    primary_tracking = packages_list[0]['numero_seguimiento']
                elif not is_warehouse_query:
                    primary_tracking = tracking_full

            # Si el usuario buscó por tracking original, respetamos ese tracking exacto
            if not is_warehouse_query and tracking_full:
                primary_tracking = tracking_full

            # Parsear descripción: separar alias del cliente y producto
            nombre_limpio = raw_desc
            alias_cliente = ""
            if "//" in raw_desc:
                partes = raw_desc.split("//", 1)
                alias_cliente = partes[0].strip()
                nombre_limpio = partes[1].strip()
            elif " - " in raw_desc:
                partes = raw_desc.split(" - ", 1)
                alias_cliente = partes[0].strip()
                nombre_limpio = partes[1].strip()
            elif "/" in raw_desc:
                partes = raw_desc.split("/", 1)
                alias_cliente = partes[0].strip()
                nombre_limpio = partes[1].strip()
            else:
                alias_cliente = raw_desc

            # Smart Client Match en base de datos local
            matched_cliente = None
            if alias_cliente:
                norm_alias = normalize_str(alias_cliente)
                stop_words = {'amazon', 'shein', 'temu', 'ebay', 'walmart', 'bjj', 'express', 'box', 'casillero', 'paquete', 'usa', 'miami'}
                alias_words = [w for w in norm_alias.split() if len(w) > 2 and w not in stop_words]
                
                clientes_activos = Cliente.query.filter_by(activo=True).all()
                best_score = 0
                
                for c in clientes_activos:
                    c_norm = normalize_str(c.nombre_completo)
                    c_words = [w for w in c_norm.split() if len(w) > 2]
                    
                    if c_norm and (c_norm in norm_alias or norm_alias in c_norm):
                        score = 100
                    else:
                        shared = set(alias_words).intersection(set(c_words))
                        if len(shared) >= 2:
                            score = 80 + len(shared) * 5
                        elif len(shared) == 1 and len(c_words) <= 2:
                            score = 60
                        elif len(shared) == 1:
                            score = 40
                        else:
                            score = 0
                            
                    if score > best_score and score >= 40:
                        best_score = score
                        matched_cliente = c

            cliente_data = None
            if matched_cliente:
                tarifa_esp = getattr(matched_cliente, 'tarifa_especial', None)
                cliente_data = {
                    "id": matched_cliente.id,
                    "nombre": matched_cliente.nombre_completo,
                    "cedula": matched_cliente.cedula,
                    "tarifa_aereo": tarifa_esp.aereo if tarifa_esp and tarifa_esp.aereo else None,
                    "tarifa_maritimo": tarifa_esp.maritimo if tarifa_esp and tarifa_esp.maritimo else None
                }

            return jsonify({
                "success": True,
                "warehouse": warehouse,
                "numero_seguimiento": primary_tracking,
                "nombre": raw_desc or nombre_limpio,
                "descripcion": raw_desc or nombre_limpio,
                "descripcion_completa": raw_desc,
                "peso": weight,
                "tipo_envio": ship_type,
                "cliente": cliente_data,
                "paquetes": packages_list
            })
        else:
            return jsonify({"success": False, "error": "No se encontraron datos en AereoMar para este número"})
    except Exception as e:
        return jsonify({"success": False, "error": f"Error consultando AereoMar: {str(e)}"})


@paquetes_bp.route('/notificaciones')
@login_required
def notificaciones():
    from models import get_local_now
    import urllib.parse
    from datetime import datetime, date

    fecha_str = request.args.get('fecha', '')
    if fecha_str:
        try:
            fecha_filtro = datetime.strptime(fecha_str, '%Y-%m-%d').date()
        except ValueError:
            fecha_filtro = get_local_now().date()
    else:
        fecha_filtro = get_local_now().date()
    
    start_dt = datetime.combine(fecha_filtro, datetime.min.time())
    end_dt = datetime.combine(fecha_filtro, datetime.max.time())

    paquetes_dia = Paquete.query.options(
        joinedload(Paquete.cliente)
    ).join(Cliente).filter(
        Cliente.activo == True,
        Paquete.registrado_en >= start_dt,
        Paquete.registrado_en <= end_dt
    ).order_by(Paquete.registrado_en.asc()).all()

    clientes_dict = {}
    for p in paquetes_dia:
        cid = p.cliente_id
        if cid not in clientes_dict:
            clientes_dict[cid] = {
                'cliente': p.cliente,
                'paquetes': [],
                'todos_notificados': True,
                'alguno_notificado': False,
                'total_peso': 0.0,
                'total_costo': 0.0,
                'fecha_ultima_notificacion': None
            }
        
        clientes_dict[cid]['paquetes'].append(p)
        clientes_dict[cid]['total_peso'] += (p.peso or 0.0)
        clientes_dict[cid]['total_costo'] += (p.costo or 0.0)

        if not p.notificado_whatsapp:
            clientes_dict[cid]['todos_notificados'] = False
        else:
            clientes_dict[cid]['alguno_notificado'] = True
            if p.fecha_notificacion:
                if not clientes_dict[cid]['fecha_ultima_notificacion'] or p.fecha_notificacion > clientes_dict[cid]['fecha_ultima_notificacion']:
                    clientes_dict[cid]['fecha_ultima_notificacion'] = p.fecha_notificacion

    total_paquetes = len(paquetes_dia)
    clientes_notificados_count = 0
    clientes_pendientes_count = 0

    for cid, data in clientes_dict.items():
        cliente = data['cliente']
        pkgs = data['paquetes']

        pkgs_pendientes = [p for p in pkgs if not p.notificado_whatsapp]
        if not pkgs_pendientes:
            clientes_notificados_count += 1
            pkgs_to_send = pkgs
        else:
            clientes_pendientes_count += 1
            pkgs_to_send = pkgs_pendientes

        mensaje = f"👋 *Hola {cliente.nombre_completo}*,\n\nTe informamos sobre el registro de tu(s) paquete(s) en *BJJ SYSTEM*:\n\n📦 *Detalles de hoy ({fecha_filtro.strftime('%d/%m/%Y')}):*\n"
        for p in pkgs_to_send:
            if p.estado_rastreo == 'bodega_miami':
                estado_str = "🏢🇺🇸 Bodega Miami"
            elif p.estado_rastreo == 'en_transito':
                estado_str = "🚢/✈️ En tránsito"
            elif p.estado_rastreo == 'listo_para_retirar':
                estado_str = "✅ Listo para retirar"
            else:
                estado_str = p.estado_rastreo.replace('_', ' ').title()
            
            track_url = url_for('rastreo.index', codigo=p.tracking_number, _external=True)
            mensaje += f"🔸 *{p.nombre}* ({estado_str})\nTracking: {p.numero_seguimiento or p.tracking_number}\nPeso: {p.peso} lb\n🔗 Rastreo: {track_url}\n\n"
        mensaje += "¡Gracias por preferir *BJJ SYSTEM*! 🚀"

        tel_limpio = ''.join(filter(str.isdigit, str(cliente.telefono or '')))
        if tel_limpio:
            data['whatsapp_url'] = f"https://api.whatsapp.com/send?phone={tel_limpio}&text={urllib.parse.quote(mensaje)}"
        else:
            data['whatsapp_url'] = None

    clientes_list = list(clientes_dict.values())
    clientes_list.sort(key=lambda x: (1 if x['todos_notificados'] else 0, x['cliente'].nombre_completo))

    return render_template(
        'paquetes/notificaciones.html',
        clientes_notif=clientes_list,
        fecha_filtro=fecha_filtro.strftime('%Y-%m-%d'),
        fecha_formateada=fecha_filtro.strftime('%d/%m/%Y'),
        es_hoy=(fecha_filtro == get_local_now().date()),
        total_paquetes=total_paquetes,
        total_clientes=len(clientes_list),
        clientes_notificados_count=clientes_notificados_count,
        clientes_pendientes_count=clientes_pendientes_count
    )


@paquetes_bp.route('/marcar-notificado-cliente/<int:cliente_id>', methods=['POST'])
@login_required
def marcar_notificado_cliente(cliente_id):
    from models import get_local_now
    from datetime import datetime

    fecha_str = request.form.get('fecha')
    if not fecha_str and request.is_json:
        fecha_str = request.json.get('fecha')

    if fecha_str:
        try:
            fecha_filtro = datetime.strptime(fecha_str, '%Y-%m-%d').date()
        except ValueError:
            fecha_filtro = get_local_now().date()
    else:
        fecha_filtro = get_local_now().date()

    start_dt = datetime.combine(fecha_filtro, datetime.min.time())
    end_dt = datetime.combine(fecha_filtro, datetime.max.time())

    paquetes = Paquete.query.filter(
        Paquete.cliente_id == cliente_id,
        Paquete.registrado_en >= start_dt,
        Paquete.registrado_en <= end_dt
    ).all()

    now = get_local_now()
    for p in paquetes:
        p.notificado_whatsapp = True
        p.fecha_notificacion = now
    
    db.session.commit()

    if request.is_json or request.headers.get('X-Requested-With') == 'XMLHttpRequest':
        return jsonify({
            'success': True,
            'count': len(paquetes),
            'fecha_notificacion': now.strftime('%d/%m/%Y %H:%M')
        })
    
    flash(f'Se marcaron {len(paquetes)} paquete(s) como notificados.', 'success')
    return redirect(url_for('paquetes.notificaciones', fecha=fecha_filtro.strftime('%Y-%m-%d')))


@paquetes_bp.route('/marcar-notificado-paquete/<int:id>', methods=['POST'])
@login_required
def marcar_notificado_paquete(id):
    from models import get_local_now
    paquete = Paquete.query.get_or_404(id)
    
    accion = request.form.get('accion')
    if not accion and request.is_json:
        accion = request.json.get('accion')
    if not accion:
        accion = 'toggle'
    
    now = get_local_now()
    if accion == 'desmarcar':
        paquete.notificado_whatsapp = False
        paquete.fecha_notificacion = None
    elif accion == 'marcar':
        paquete.notificado_whatsapp = True
        paquete.fecha_notificacion = now
    else:  # toggle
        paquete.notificado_whatsapp = not paquete.notificado_whatsapp
        paquete.fecha_notificacion = now if paquete.notificado_whatsapp else None

    db.session.commit()

    if request.is_json or request.headers.get('X-Requested-With') == 'XMLHttpRequest':
        return jsonify({
            'success': True,
            'notificado': paquete.notificado_whatsapp,
            'fecha_notificacion': paquete.fecha_notificacion.strftime('%d/%m/%Y %H:%M') if paquete.fecha_notificacion else None
        })

    flash('Estado de notificación actualizado.', 'success')
    return redirect(request.referrer or url_for('paquetes.index'))


# ==============================================================================
# IMPORTADOR DE EXCEL DE AEREOMAR
# ==============================================================================

def _clean_excel_text(val):
    if val is None:
        return ""
    s = str(val)
    # Quitar caracteres invisibles Unicode (como \u200c que exporta Aereomar)
    s = ''.join(ch for ch in s if unicodedata.category(ch) != 'Cf')
    s = s.replace('\xa0', ' ')
    s = re.sub(r'\s+', ' ', s)
    return s.strip()


def _normalize_match_text(s):
    if not s:
        return ""
    s = _clean_excel_text(s)
    s = unicodedata.normalize('NFKD', s).encode('ASCII', 'ignore').decode('utf-8')
    return re.sub(r'[^a-zA-Z0-9\s]', ' ', s).lower().strip()


_STOP_WORDS_CLIENTE = {
    'amazon', 'shein', 'temu', 'ebay', 'walmart', 'aliexpress', 'target',
    'bjj', 'envios', 'express', 'box', 'casillero', 'paquete', 'usa', 'miami',
    'ropa', 'calzado', 'zapatos', 'cosmeticos', 'cosmetico', 'decorativos',
    'decorativo', 'accesorios', 'accesorio', 'accessrios', 'accesrios',
    'crema', 'libro', 'libros', 'reloj', 'maleta', 'repuesto', 'repuestos',
    'herramienta', 'herramientas', 'suplementos', 'suplemento', 'suplementosd',
    'componentes', 'para', 'telefono', 'stickers', 'clips', 'beauty', 'varios',
    'de', 'la', 'del', 'el', 'los', 'las', 'en', 'con', 'por', 'y'
}


def _match_cliente_aereomar(descripcion, clientes_info):
    """
    Busca el mejor cliente coincidente en cualquier parte de la descripción
    (antes o después de '/' o '//') con tolerancia a pequeños errores de escritura
    como BELLKYS vs BELKYS.
    clientes_info: lista de tuplas (cliente, norm_full, words_list)
    """
    desc_clean = _clean_excel_text(descripcion)
    if not desc_clean:
        return None, 0

    segmentos_raw = re.split(r'//|/|\s+-\s+|\+|\|', desc_clean)
    segmentos = [_normalize_match_text(seg) for seg in segmentos_raw if _normalize_match_text(seg)]
    norm_full = _normalize_match_text(desc_clean)
    if norm_full and norm_full not in segmentos:
        segmentos.append(norm_full)

    best_cliente = None
    best_score = 0

    for cliente, c_norm, c_words in clientes_info:
        if not c_norm or not c_words:
            continue

        score_cliente = 0
        for seg in segmentos:
            if not seg:
                continue

            # 1. Coincidencia exacta de nombre completo dentro del segmento
            if c_norm == seg:
                score_cliente = max(score_cliente, 100)
                continue
            if len(c_norm) >= 5 and c_norm in seg:
                score_cliente = max(score_cliente, 98)
                continue
            seg_words = [w for w in seg.split() if len(w) >= 2 and w not in _STOP_WORDS_CLIENTE]
            if not seg_words:
                continue
            if len(seg_words) >= 2 and seg in c_norm:
                score_cliente = max(score_cliente, 95)
                continue

            # 2. Coincidencia por palabras (exacta y aproximada para typos como BELLKYS/BELKYS)
            exact_matches = 0
            fuzzy_matches = 0
            used_seg_idx = set()

            for cw in c_words:
                matched_exact = False
                for idx, sw in enumerate(seg_words):
                    if idx in used_seg_idx:
                        continue
                    if cw == sw:
                        exact_matches += 1
                        used_seg_idx.add(idx)
                        matched_exact = True
                        break
                if matched_exact:
                    continue
                if len(cw) >= 4:
                    best_ratio = 0.0
                    best_idx = -1
                    for idx, sw in enumerate(seg_words):
                        if idx in used_seg_idx or len(sw) < 4:
                            continue
                        ratio = difflib.SequenceMatcher(None, cw, sw).ratio()
                        if ratio > best_ratio:
                            best_ratio = ratio
                            best_idx = idx
                    if best_ratio >= 0.84 and best_idx != -1:
                        fuzzy_matches += 1
                        used_seg_idx.add(best_idx)

            total_matches = exact_matches + fuzzy_matches
            if total_matches == 0:
                continue

            if total_matches >= 2:
                sc = 82 + exact_matches * 6 + fuzzy_matches * 4
                if total_matches == len(c_words):
                    sc += 5
                score_cliente = max(score_cliente, min(97, sc))
            elif exact_matches == 1:
                # 1 sola palabra: válida solo si el cliente tiene 1-2 palabras y es palabra distintiva (>= 4 letras)
                matched_word = next((cw for cw in c_words if cw in seg_words), '')
                if len(c_words) == 1 and len(matched_word) >= 4:
                    score_cliente = max(score_cliente, 80)
                elif len(c_words) == 2 and len(matched_word) >= 4:
                    score_cliente = max(score_cliente, 60)

        if score_cliente > best_score:
            best_score = score_cliente
            best_cliente = cliente

    if best_score >= 60:
        return best_cliente, best_score
    return None, 0


def _map_estatus_aereomar(estatus_str):
    s = _normalize_match_text(estatus_str)
    if any(k in s for k in ('managua', 'listo', 'retirar', 'entregado', 'delivered', 'finalizado')):
        return 'listo_para_retirar'
    if any(k in s for k in ('transito', 'aduana', 'vuelo', 'embarc', 'despach')):
        return 'en_transito'
    return 'bodega_miami'


def _extraer_fecha_dia(fecha_raw):
    s = _clean_excel_text(fecha_raw)
    if not s:
        return ""
    # Formato común de Aereomar: MM/DD/YYYY HH:MM:SS o YYYY-MM-DD HH:MM:SS
    m = re.match(r'^(\d{1,2}/\d{1,2}/\d{2,4})', s)
    if m:
        return m.group(1)
    m2 = re.match(r'^(\d{4}-\d{2}-\d{2})', s)
    if m2:
        return m2.group(1)
    return s.split(' ')[0]


_RE_ICON_SHIP = re.compile(r'fa-ship|fa-anchor|fa-boat|icon-ship|ship\.(?:png|svg|jpg)|barco|\bmar[ií]tim[oa]\b|🚢|⚓', re.I)
_RE_ICON_PLANE = re.compile(r'fa-plane|fa-fighter-jet|icon-plane|plane\.(?:png|svg|jpg)|avi[oó]n|\ba[eé]re[oa]\b|✈|🛫', re.I)


def _detectar_icono_html(raw_cell_html, raw_row_html=""):
    """Detecta el ícono de barco (Marítimo) o avión (Aéreo) en el HTML de Aereomar."""
    c_html = raw_cell_html or ""
    if _RE_ICON_SHIP.search(c_html):
        return 'maritimo', 'Ícono Barco 🚢'
    if _RE_ICON_PLANE.search(c_html):
        return 'aereo', 'Ícono Avión ✈️'
    r_html = raw_row_html or ""
    if _RE_ICON_SHIP.search(r_html):
        return 'maritimo', 'Ícono Barco 🚢'
    if _RE_ICON_PLANE.search(r_html):
        return 'aereo', 'Ícono Avión ✈️'
    return '', ''


def _extraer_wr_limpio(val):
    s = _clean_excel_text(val)
    if not s:
        return ""
    m = re.search(r'(WR\d+)', s, re.I)
    return m.group(1).upper() if m else s.upper()


def _warehouse_sort_key(warehouse):
    """
    Clave de ordenamiento natural para códigos de Warehouse (ej. WR99999 < WR100000).
    """
    s = _clean_excel_text(warehouse).upper()
    if not s:
        return (2, 0, ())
    m = re.match(r'^WR[\s\-]*(\d+)(.*)$', s)
    if m:
        num = int(m.group(1))
        resto = m.group(2).strip()
        resto_parts = tuple(
            (0, int(tok)) if tok.isdigit() else (1, tok)
            for tok in re.findall(r'\d+|\D+', resto)
        ) if resto else ()
        return (0, num, resto_parts)
    parts = tuple(
        (0, int(tok)) if tok.isdigit() else (1, tok)
        for tok in re.findall(r'\d+|\D+', s)
    )
    return (1, 0, parts)


def _ordenar_por_warehouse(items, key_fn, desc=False):
    """
    Ordena elementos por código de Warehouse de forma natural (numérica).
    Primero códigos WR####, luego otros códigos no vacíos y al final los registros sin Warehouse.
    """
    wr_items = []
    otros_items = []
    sin_wr = []
    for item in items:
        s = _clean_excel_text(key_fn(item)).upper()
        if not s:
            sin_wr.append(item)
        elif re.match(r'^WR[\s\-]*\d+', s):
            wr_items.append(item)
        else:
            otros_items.append(item)
    wr_items.sort(key=lambda item: _warehouse_sort_key(key_fn(item)), reverse=desc)
    otros_items.sort(key=lambda item: _warehouse_sort_key(key_fn(item)), reverse=desc)
    return wr_items + otros_items + sin_wr


def _norm_codigo_alnum(val):
    s = _clean_excel_text(val)
    return re.sub(r'[^a-zA-Z0-9]', '', s).upper()


def _claves_tracking_normalizadas(val):
    """Genera claves alfanuméricas normalizadas de un tracking (incluye versión sin prefijo USPS 420+ZIP)."""
    alnum = _norm_codigo_alnum(val)
    if not alnum:
        return []
    claves = [alnum]
    if alnum.startswith('420') and len(alnum) >= 24 and alnum[3:8].isdigit():
        claves.append(alnum[8:])
    return claves


def _clave_wr_base(val):
    alnum = _norm_codigo_alnum(val)
    if not alnum:
        return ""
    m = re.search(r'(WR\d+)', alnum)
    return m.group(1) if m else ""


def _construir_indice_duplicados_bd():
    """
    Construye un índice rápido de todos los paquetes ya registrados en BD por:
    - número de seguimiento normalizado (completo y sin prefijo USPS 420+ZIP)
    - tracking interno del sistema (BJJ-...)
    - warehouse exacto y base WR#### (incluso si el WR se guardó en numero_seguimiento)
    """
    existentes = db.session.query(
        Paquete.tracking_number,
        Paquete.numero_seguimiento,
        Paquete.warehouse
    ).all()

    seg_map = {}
    wr_map = {}

    for tr_sys, seg, wr in existentes:
        etiqueta = tr_sys or wr or seg or 'Registrado'

        if tr_sys:
            for k in _claves_tracking_normalizadas(tr_sys):
                seg_map.setdefault(k, etiqueta)

        if seg:
            for k in _claves_tracking_normalizadas(seg):
                seg_map.setdefault(k, etiqueta)
            wr_en_seg = _clave_wr_base(seg)
            if wr_en_seg:
                wr_map.setdefault(wr_en_seg, etiqueta)

        if wr:
            wr_alnum = _norm_codigo_alnum(wr)
            if wr_alnum:
                wr_map.setdefault(wr_alnum, etiqueta)
            wr_base = _clave_wr_base(wr)
            if wr_base:
                wr_map.setdefault(wr_base, etiqueta)

    return {'seg': seg_map, 'wr': wr_map}


def _verificar_duplicado_bd(wr, rastreo, indice_bd):
    """Retorna (es_duplicado: bool, motivo: str) verificando tracking y warehouse contra la BD."""
    seg_map = indice_bd['seg']
    wr_map = indice_bd['wr']

    if rastreo:
        for k in _claves_tracking_normalizadas(rastreo):
            if k in seg_map:
                return True, f"Ya registrado por tracking ({seg_map[k]})"
        wr_en_ras = _clave_wr_base(rastreo)
        if wr_en_ras and wr_en_ras in wr_map:
            return True, f"Ya registrado por WR {wr_en_ras} ({wr_map[wr_en_ras]})"

    if wr:
        wr_alnum = _norm_codigo_alnum(wr)
        wr_base = _clave_wr_base(wr)
        if wr_alnum and wr_alnum in wr_map:
            return True, f"Ya registrado por Warehouse {wr_base or wr} ({wr_map[wr_alnum]})"
        if wr_base and wr_base in wr_map:
            return True, f"Ya registrado por Warehouse {wr_base} ({wr_map[wr_base]})"
        if wr_base and wr_base in seg_map:
            return True, f"Ya registrado por Warehouse {wr_base} ({seg_map[wr_base]})"

    return False, ""


def _leer_html_aereomar(full_html):
    """
    Parsea HTML proveniente de Aereomar (página guardada .html o filas pegadas con Ctrl+C/Ctrl+V),
    conservando la detección de íconos fa-ship (Marítimo) y fa-plane (Aéreo).
    """
    import html as html_lib

    parsed_rows = []
    for tr_html in re.findall(r'<tr[^>]*>(.*?)</tr>', full_html or '', re.I | re.S):
        raw_cells = re.findall(r'<t[dh][^>]*>(.*?)</t[dh]>', tr_html, re.I | re.S)
        if not raw_cells:
            continue
        text_cells = [
            _clean_excel_text(html_lib.unescape(re.sub(r'<[^>]+>', ' ', c)))
            for c in raw_cells
        ]
        if not any(text_cells):
            continue
        tipo_icon, icon_motivo = _detectar_icono_html(raw_cells[0], tr_html)
        parsed_rows.append((text_cells, tipo_icon, icon_motivo))

    if not parsed_rows:
        return None, "No se encontraron filas de tabla en el HTML pegado o subido."

    header_aliases = {
        'warehouse': {'numero', 'warehouse', 'wr', 'recibo', 'wh', 'no'},
        'estatus': {'estatus', 'estado', 'status'},
        'rastreo': {'rastreo', 'tracking', 'numero de seguimiento', 'seguimiento', 'guia rastreo', 'tracking number'},
        'fecha': {'fecha', 'date', 'creado', 'fecha registro'},
        'descripcion': {'descripcion', 'contenido', 'nombre', 'description', 'producto'},
        'peso': {'peso', 'weight', 'libras', 'lb', 'lbs'},
        'tipo': {'tipo', 'tipo envio', 'tipo de envio', 'servicio', 'envio', 'via', 'modalidad', 'metodo'},
        'guia': {'guia', 'guide'},
        'destinatario': {'destinatario', 'cliente', 'consignee'},
        'shipper': {'shipper', 'remitente'},
        'transportista': {'transportista', 'carrier'},
    }

    header_row_idx = -1
    col_map = {}
    for idx, (row, _, _) in enumerate(parsed_rows[:15]):
        candidate_map = {}
        for col_i, cell in enumerate(row):
            norm = _normalize_match_text(cell)
            if not norm:
                continue
            for field, aliases in header_aliases.items():
                if norm in aliases and field not in candidate_map:
                    candidate_map[field] = col_i
        if len(candidate_map) >= 2 and any(k in candidate_map for k in ('warehouse', 'rastreo', 'descripcion')):
            header_row_idx = idx
            col_map = candidate_map
            break

    # Si el usuario copió filas sin seleccionar el encabezado, detectar el formato estándar de Aereomar (col 0 = WR...)
    start_idx = header_row_idx + 1
    if header_row_idx == -1:
        has_wr_rows = any(re.search(r'\bWR\d+', row[0] or '', re.I) for row, _, _ in parsed_rows[:5])
        if has_wr_rows:
            start_idx = 0
            col_map = {
                'warehouse': 0,
                'estatus': 1,
                'rastreo': 2,
                'fecha': 3,
                'descripcion': 4,
                'destinatario': 5,
                'shipper': 6,
                'transportista': 7,
                'peso': 8,
                'guia': 9,
            }
        else:
            return None, "No se encontraron encabezados ni filas WR de Aereomar en el contenido HTML."

    data_rows = []
    for row, tipo_icon, icon_motivo in parsed_rows[start_idx:]:
        def get_col(field):
            c_idx = col_map.get(field)
            if c_idx is None or c_idx >= len(row):
                return ""
            return row[c_idx]

        wr = _extraer_wr_limpio(get_col('warehouse'))
        rastreo = _clean_excel_text(get_col('rastreo'))
        desc = _clean_excel_text(get_col('descripcion'))
        if not wr and not rastreo and not desc:
            continue
        # Ignorar filas secundarias/encabezados repetidos si no tienen WR ni tracking
        if _normalize_match_text(wr) in ('numero', 'warehouse') and _normalize_match_text(rastreo) in ('rastreo', 'tracking'):
            continue

        data_rows.append({
            'warehouse': wr,
            'estatus': _clean_excel_text(get_col('estatus')),
            'rastreo': rastreo,
            'fecha': _clean_excel_text(get_col('fecha')),
            'descripcion': desc,
            'peso_raw': _clean_excel_text(get_col('peso')),
            'tipo_raw': _clean_excel_text(get_col('tipo')),
            'tipo_icon': tipo_icon,
            'icon_motivo': icon_motivo,
            'guia': _clean_excel_text(get_col('guia')),
            'destinatario': _clean_excel_text(get_col('destinatario')),
            'shipper': _clean_excel_text(get_col('shipper')),
            'transportista': _clean_excel_text(get_col('transportista')),
            'pre_header_text': '',
        })

    if not data_rows:
        return None, "No se encontraron filas de paquetes de Aereomar en el HTML."
    return data_rows, None


def _leer_tabla_aereomar(file_bytes, filename):
    """
    Lee filas desde .xlsx, .csv, .html/.htm o .xls (HTML table) y detecta automáticamente
    la fila de encabezados de Aereomar (saltando títulos combinados como 'Warehouses').
    """
    raw_rows = []
    fname_lower = (filename or '').lower()

    if fname_lower.endswith(('.html', '.htm')):
        return _leer_html_aereomar(file_bytes.decode('utf-8', errors='ignore'))

    if fname_lower.endswith('.csv'):
        text = None
        for enc in ('utf-8-sig', 'utf-8', 'latin-1'):
            try:
                text = file_bytes.decode(enc)
                break
            except Exception:
                continue
        if text is None:
            return None, "No se pudo leer el archivo CSV (codificación no soportada)."
        sample = text[:2048]
        try:
            dialect = csv.Sniffer().sniff(sample, delimiters=',;\t')
        except Exception:
            dialect = csv.excel
        reader = csv.reader(io.StringIO(text), dialect)
        raw_rows = [[_clean_excel_text(c) for c in r] for r in reader]
    else:
        # Intentar primero como .xlsx con openpyxl
        loaded_xlsx = False
        try:
            wb = openpyxl.load_workbook(io.BytesIO(file_bytes), data_only=True, read_only=True)
            ws = wb.active
            for row in ws.iter_rows(values_only=True):
                raw_rows.append([_clean_excel_text(c) for c in row])
            wb.close()
            loaded_xlsx = True
        except Exception:
            loaded_xlsx = False

        # Fallback: .xls o página guardada como tabla HTML
        if not loaded_xlsx:
            text_head = file_bytes[:4096].decode('utf-8', errors='ignore').lower()
            if '<table' in text_head or '<tr' in text_head or '<html' in text_head:
                return _leer_html_aereomar(file_bytes.decode('utf-8', errors='ignore'))
            return None, "Formato no válido. Sube un archivo .xlsx, .csv o .html exportado/guardado desde Aereomar."

    if not raw_rows:
        return None, "El archivo está vacío."

    # Mapeo flexible de encabezados conocidos de Aereomar
    header_aliases = {
        'warehouse': {'numero', 'warehouse', 'wr', 'recibo', 'wh', 'no'},
        'estatus': {'estatus', 'estado', 'status'},
        'rastreo': {'rastreo', 'tracking', 'numero de seguimiento', 'seguimiento', 'guia rastreo', 'tracking number'},
        'fecha': {'fecha', 'date', 'creado', 'fecha registro'},
        'descripcion': {'descripcion', 'contenido', 'nombre', 'description', 'producto'},
        'peso': {'peso', 'weight', 'libras', 'lb', 'lbs'},
        'tipo': {'tipo', 'tipo envio', 'tipo de envio', 'servicio', 'envio', 'via', 'modalidad', 'metodo', 'ship type', 'shipping type'},
        'guia': {'guia', 'guide'},
        'destinatario': {'destinatario', 'cliente', 'consignee'},
        'shipper': {'shipper', 'remitente'},
        'transportista': {'transportista', 'carrier'},
    }

    header_row_idx = -1
    col_map = {}

    for idx, row in enumerate(raw_rows[:12]):
        candidate_map = {}
        for col_i, cell in enumerate(row):
            norm = _normalize_match_text(cell)
            if not norm:
                continue
            for field, aliases in header_aliases.items():
                if norm in aliases and field not in candidate_map:
                    candidate_map[field] = col_i
        # Requerir al menos 2 columnas clave (ej. warehouse/rastreo + descripcion/peso)
        if len(candidate_map) >= 2 and any(k in candidate_map for k in ('warehouse', 'rastreo', 'descripcion')):
            header_row_idx = idx
            col_map = candidate_map
            break

    if header_row_idx == -1:
        return None, "No se encontraron encabezados reconocibles de Aereomar (Número, Rastreo, Descripción, Peso)."

    # Capturar posibles títulos previos a los encabezados (ej. "Warehouses Marítimo")
    pre_header_text = " ".join(
        cell for row in raw_rows[:header_row_idx] for cell in row if cell
    )

    data_rows = []
    for row in raw_rows[header_row_idx + 1:]:
        if not any(cell for cell in row):
            continue

        def get_col(field):
            c_idx = col_map.get(field)
            if c_idx is None or c_idx >= len(row):
                return ""
            return row[c_idx]

        wr = get_col('warehouse')
        rastreo = get_col('rastreo')
        desc = get_col('descripcion')
        if not wr and not rastreo and not desc:
            continue

        data_rows.append({
            'warehouse': wr,
            'estatus': get_col('estatus'),
            'rastreo': rastreo,
            'fecha': get_col('fecha'),
            'descripcion': desc,
            'peso_raw': get_col('peso'),
            'tipo_raw': get_col('tipo'),
            'guia': get_col('guia'),
            'destinatario': get_col('destinatario'),
            'shipper': get_col('shipper'),
            'transportista': get_col('transportista'),
            'pre_header_text': pre_header_text,
        })

    if not data_rows:
        return None, "El archivo no contiene filas de paquetes debajo de los encabezados."

    return data_rows, None


_RE_MARITIMO = re.compile(r'(?:^|[^a-z0-9])(maritimo|maritima|marit|barco|ocean|oceanico|sea|mar)(?:$|[^a-z0-9])')
_RE_AEREO = re.compile(r'(?:^|[^a-z0-9])(aereo|aerea|avion|air)(?:$|[^a-z0-9])')


def _detectar_tipo_envio_aereomar(row_dict, filename=""):
    """
    Detecta automáticamente si un paquete es Aéreo o Marítimo revisando:
    0. Ícono de barco (fa-ship) o avión (fa-plane) proveniente del portal web de Aereomar
    1. Columna explícita Tipo/Servicio/Vía
    2. Destinatario, Shipper, Guía, Estatus, Transportista y Descripción
    3. Título de la hoja o nombre del archivo Excel
    Usa límites de palabra para evitar falsos positivos (ej. 'Mariela' o 'Marcos').
    Retorna (tipo_envio, detectado_bool, motivo_str).
    """
    # 0. Ícono detectado directamente en el HTML/DOM de Aereomar (barco/avión)
    tipo_icon = str(row_dict.get('tipo_icon', '') or '').strip().lower()
    if tipo_icon in ('maritimo', 'aereo'):
        motivo = row_dict.get('icon_motivo') or ('Ícono Barco 🚢' if tipo_icon == 'maritimo' else 'Ícono Avión ✈️')
        return tipo_icon, True, motivo

    # 1. Columna explícita Tipo/Servicio
    t_col = _normalize_match_text(row_dict.get('tipo_raw', ''))
    if t_col:
        if _RE_MARITIMO.search(t_col):
            return 'maritimo', True, 'Columna Tipo/Servicio'
        if _RE_AEREO.search(t_col):
            return 'aereo', True, 'Columna Tipo/Servicio'

    # 2. Resto de columnas de la fila (priorizando Destinatario, Guía, Shipper, Estatus, Descripción)
    for campo, etiqueta in (
        ('destinatario', 'Destinatario'),
        ('guia', 'Guía'),
        ('shipper', 'Shipper'),
        ('estatus', 'Estatus'),
        ('transportista', 'Transportista'),
        ('descripcion', 'Descripción'),
    ):
        val_norm = _normalize_match_text(row_dict.get(campo, ''))
        if not val_norm:
            continue
        if _RE_MARITIMO.search(val_norm):
            return 'maritimo', True, etiqueta
        if _RE_AEREO.search(val_norm):
            return 'aereo', True, etiqueta

    # 3. Título del reporte o nombre del archivo (ej. "Warehouses_Maritimo.xlsx")
    archivo_norm = _normalize_match_text(f"{filename} {row_dict.get('pre_header_text', '')}")
    if archivo_norm:
        if _RE_MARITIMO.search(archivo_norm):
            return 'maritimo', True, 'Nombre de archivo/hoja'
        if _RE_AEREO.search(archivo_norm):
            return 'aereo', True, 'Nombre de archivo/hoja'

    return 'aereo', False, 'Por defecto'


@paquetes_bp.route('/importar-excel')
@login_required
def importar_excel():
    clientes = Cliente.query.filter_by(activo=True).order_by(Cliente.nombre_completo).all()
    clientes_json = [
        {"id": c.id, "nombre": c.nombre_completo, "cedula": c.cedula}
        for c in clientes
    ]
    return render_template('paquetes/importar_excel.html', clientes=clientes, clientes_json=clientes_json)


@paquetes_bp.route('/importar-excel/parsear', methods=['POST'])
@login_required
def importar_excel_parsear():
    filas_raw = None
    source_name = ""

    # Soporta: (1) JSON del marcador 1-clic, (2) HTML/texto pegado (Ctrl+C -> Ctrl+V), (3) Archivo .xlsx/.csv/.html
    if request.is_json:
        payload = request.get_json(silent=True) or {}
        if isinstance(payload.get('filas_json'), list) and payload['filas_json']:
            source_name = payload.get('source_name') or 'Portal Aereomar (1 clic)'
            filas_raw = []
            for item in payload['filas_json']:
                if not isinstance(item, dict):
                    continue
                wr = _extraer_wr_limpio(item.get('warehouse', ''))
                rastreo = _clean_excel_text(item.get('rastreo', ''))
                desc = _clean_excel_text(item.get('descripcion', ''))
                if not wr and not rastreo and not desc:
                    continue
                filas_raw.append({
                    'warehouse': wr,
                    'estatus': _clean_excel_text(item.get('estatus', '')),
                    'rastreo': rastreo,
                    'fecha': _clean_excel_text(item.get('fecha', '')),
                    'descripcion': desc,
                    'peso_raw': _clean_excel_text(item.get('peso', '')),
                    'tipo_raw': _clean_excel_text(item.get('tipo', '')),
                    'tipo_icon': str(item.get('tipo_icon', '') or '').strip().lower(),
                    'icon_motivo': _clean_excel_text(item.get('icon_motivo', '')),
                    'guia': _clean_excel_text(item.get('guia', '')),
                    'destinatario': _clean_excel_text(item.get('destinatario', '')),
                    'shipper': _clean_excel_text(item.get('shipper', '')),
                    'transportista': _clean_excel_text(item.get('transportista', '')),
                    'pre_header_text': '',
                })
            if not filas_raw:
                return jsonify({"success": False, "error": "No se recibieron filas válidas desde Aereomar."}), 400
        elif payload.get('pasted_html'):
            source_name = 'Tabla pegada de Aereomar'
            filas_raw, err = _leer_html_aereomar(payload['pasted_html'])
            if err:
                return jsonify({"success": False, "error": err}), 400
        elif payload.get('pasted_text'):
            source_name = 'Texto pegado de Aereomar'
            filas_raw, err = _leer_tabla_aereomar(payload['pasted_text'].encode('utf-8'), 'pegado.csv')
            if err:
                return jsonify({"success": False, "error": err}), 400
        else:
            return jsonify({"success": False, "error": "No se recibieron datos válidos para procesar."}), 400
    else:
        archivo = request.files.get('archivo')
        if not archivo or not archivo.filename:
            return jsonify({"success": False, "error": "Por favor selecciona un archivo Excel (.xlsx), CSV o HTML."}), 400

        file_bytes = archivo.read()
        if not file_bytes:
            return jsonify({"success": False, "error": "El archivo seleccionado está vacío."}), 400

        source_name = archivo.filename
        filas_raw, err = _leer_tabla_aereomar(file_bytes, archivo.filename)
        if err:
            return jsonify({"success": False, "error": err}), 400

    # Preparar clientes activos para autodetección inteligente
    clientes_activos = Cliente.query.filter_by(activo=True).order_by(Cliente.nombre_completo).all()
    clientes_info = []
    for c in clientes_activos:
        c_norm = _normalize_match_text(c.nombre_completo)
        c_words = [w for w in c_norm.split() if len(w) >= 2 and w not in _STOP_WORDS_CLIENTE]
        clientes_info.append((c, c_norm, c_words))

    # Consultar paquetes existentes en BD (tracking normalizado, USPS sin 420+ZIP, WR base y tracking interno)
    indice_bd = _construir_indice_duplicados_bd()

    filas_procesadas = []
    fechas_set = []
    vistos_seg_lote = set()
    vistos_wr_lote = set()
    total_duplicados = 0
    total_detectados = 0
    total_aereos = 0
    total_maritimos = 0

    # Ordenar las filas entrantes por código de Warehouse (orden natural ascendente; sin WR al final)
    filas_raw = _ordenar_por_warehouse(
        filas_raw,
        key_fn=lambda r: _extraer_wr_limpio(r.get('warehouse', '')) if r.get('warehouse') else '',
        desc=False
    )

    for idx, r in enumerate(filas_raw, 1):
        wr = _extraer_wr_limpio(r['warehouse']) if r['warehouse'] else ""
        rastreo = r['rastreo'] or wr
        desc = r['descripcion'] or (f"Paquete {wr}" if wr else "Paquete importado")
        estatus = r['estatus']
        fecha = r['fecha']
        fecha_dia = _extraer_fecha_dia(fecha)
        if fecha_dia and fecha_dia not in fechas_set:
            fechas_set.append(fecha_dia)

        # Parsear peso
        peso = 1
        peso_m = re.search(r'(\d+(?:\.\d+)?)', r['peso_raw'] or '')
        if peso_m:
            try:
                peso = max(1, int(round(float(peso_m.group(1)))))
            except Exception:
                peso = 1

        # Tipo de envío autodetectado (ícono barco/avión, columnas o nombre de archivo)
        tipo_envio, tipo_detectado, tipo_motivo = _detectar_tipo_envio_aereomar(r, filename=source_name)
        if tipo_envio == 'maritimo':
            total_maritimos += 1
        else:
            total_aereos += 1

        estado_rastreo = _map_estatus_aereomar(estatus)

        # Verificar duplicado en BD o repetido dentro del mismo archivo/lote
        duplicado_bd, duplicado_motivo = _verificar_duplicado_bd(wr, rastreo, indice_bd)
        duplicado_archivo = False

        claves_seg = _claves_tracking_normalizadas(rastreo)
        wr_base = _clave_wr_base(wr)

        if not duplicado_bd:
            if any(k in vistos_seg_lote for k in claves_seg):
                duplicado_archivo = True
                duplicado_motivo = "Tracking repetido en este archivo/lote"
            elif wr_base and wr_base in vistos_wr_lote:
                duplicado_archivo = True
                duplicado_motivo = f"Warehouse {wr_base} repetido en este archivo/lote"

        for k in claves_seg:
            vistos_seg_lote.add(k)
        if wr_base:
            vistos_wr_lote.add(wr_base)

        if duplicado_bd or duplicado_archivo:
            total_duplicados += 1

        matched_cliente, score = _match_cliente_aereomar(desc, clientes_info)
        if matched_cliente:
            total_detectados += 1

        filas_procesadas.append({
            "idx": idx,
            "warehouse": wr,
            "numero_seguimiento": rastreo,
            "nombre": desc,
            "peso": peso,
            "tipo_envio": tipo_envio,
            "tipo_detectado": tipo_detectado,
            "tipo_motivo": tipo_motivo,
            "origen": "miami",
            "categoria": "general",
            "cantidad": 1,
            "estado_rastreo": estado_rastreo,
            "estatus_original": estatus,
            "fecha": fecha,
            "fecha_dia": fecha_dia,
            "cliente_id": matched_cliente.id if matched_cliente else None,
            "cliente_nombre": matched_cliente.nombre_completo if matched_cliente else "",
            "match_score": score,
            "duplicado_bd": duplicado_bd,
            "duplicado_archivo": duplicado_archivo,
            "duplicado_motivo": duplicado_motivo,
        })

    return jsonify({
        "success": True,
        "filename": source_name,
        "filas": filas_procesadas,
        "fechas_disponibles": fechas_set,
        "resumen": {
            "total": len(filas_procesadas),
            "nuevos": len(filas_procesadas) - total_duplicados,
            "duplicados": total_duplicados,
            "clientes_detectados": total_detectados,
            "aereos": total_aereos,
            "maritimos": total_maritimos,
        }
    })


@paquetes_bp.route('/importar-excel/guardar', methods=['POST'])
@login_required
def importar_excel_guardar():
    from models import RegistroActividad

    data = request.get_json(silent=True) or {}
    items = data.get('paquetes')
    if not isinstance(items, list) or not items:
        return jsonify({"success": False, "error": "No se seleccionó ningún paquete para importar."}), 400

    orden_warehouse = str(data.get('orden_warehouse', 'asc')).strip().lower()
    if orden_warehouse not in ('asc', 'desc'):
        orden_warehouse = 'asc'

    # Validar existencia de clientes y duplicados estrictos (tracking + warehouse + USPS + lote) antes de guardar
    clientes_validos = {c.id: c for c in Cliente.query.filter_by(activo=True).all()}
    indice_bd = _construir_indice_duplicados_bd()

    errores = []
    duplicados_bloqueados = []
    vistos_seg_lote = set()
    vistos_wr_lote = set()
    items_validados = []

    for i, item in enumerate(items, 1):
        try:
            cliente_id = int(item.get('cliente_id'))
        except (TypeError, ValueError):
            errores.append(f"Fila #{i}: Debes seleccionar un cliente.")
            continue

        if cliente_id not in clientes_validos:
            errores.append(f"Fila #{i}: Cliente inválido.")
            continue

        nombre = _clean_excel_text(item.get('nombre', ''))
        numero_seg = _clean_excel_text(item.get('numero_seguimiento', ''))
        warehouse = _extraer_wr_limpio(item.get('warehouse', '')) or None
        descripcion = _clean_excel_text(item.get('descripcion', ''))
        categoria = str(item.get('categoria', 'general')).strip().lower()
        if categoria not in ('general', 'celular', 'laptop'):
            categoria = 'general'
        origen = str(item.get('origen', 'miami')).strip().lower()
        if origen not in ('miami', 'espana', 'panama', 'los_angeles'):
            origen = 'miami'
        tipo_envio = str(item.get('tipo_envio', 'aereo')).strip().lower()
        if tipo_envio not in ('aereo', 'maritimo'):
            tipo_envio = 'aereo'
        if categoria != 'general' or origen in ('espana', 'panama'):
            tipo_envio = 'aereo'

        estado_rastreo = str(item.get('estado_rastreo', 'bodega_miami')).strip().lower()
        if estado_rastreo not in ('bodega_miami', 'en_transito', 'listo_para_retirar'):
            estado_rastreo = 'bodega_miami'

        try:
            peso = int(round(float(item.get('peso', 0) or 0)))
        except (TypeError, ValueError):
            peso = 0
        try:
            cantidad = max(1, int(item.get('cantidad', 1) or 1))
        except (TypeError, ValueError):
            cantidad = 1

        if not nombre:
            errores.append(f"Fila #{i}: Falta el nombre/contenido del paquete.")
            continue
        if not numero_seg:
            errores.append(f"Fila #{i} ({nombre}): Falta el número de seguimiento (tracking).")
            continue
        if categoria == 'general' and peso <= 0:
            errores.append(f"Fila #{i} ({nombre}): El peso debe ser mayor a 0 lb.")
            continue

        es_dup_bd, motivo_dup = _verificar_duplicado_bd(warehouse, numero_seg, indice_bd)
        if es_dup_bd:
            errores.append(f"Bloqueado ({warehouse or numero_seg}): {motivo_dup}.")
            duplicados_bloqueados.append({
                "warehouse": warehouse or "",
                "numero_seguimiento": numero_seg,
                "motivo": motivo_dup
            })
            continue

        claves_seg = _claves_tracking_normalizadas(numero_seg)
        wr_base = _clave_wr_base(warehouse)
        if any(k in vistos_seg_lote for k in claves_seg):
            motivo_lote = f"Tracking '{numero_seg}' está duplicado dentro de tu selección."
            errores.append(motivo_lote)
            duplicados_bloqueados.append({
                "warehouse": warehouse or "",
                "numero_seguimiento": numero_seg,
                "motivo": "Tracking repetido en este lote"
            })
            continue
        if wr_base and wr_base in vistos_wr_lote:
            motivo_lote = f"Warehouse '{wr_base}' está duplicado dentro de tu selección."
            errores.append(motivo_lote)
            duplicados_bloqueados.append({
                "warehouse": warehouse or "",
                "numero_seguimiento": numero_seg,
                "motivo": f"Warehouse {wr_base} repetido en este lote"
            })
            continue

        for k in claves_seg:
            vistos_seg_lote.add(k)
        if wr_base:
            vistos_wr_lote.add(wr_base)

        items_validados.append({
            'cliente_id': cliente_id,
            'nombre': nombre[:255],
            'descripcion': descripcion,
            'peso': 0 if categoria != 'general' else peso,
            'tipo_envio': tipo_envio,
            'origen': origen,
            'categoria': categoria,
            'cantidad': cantidad,
            'numero_seguimiento': numero_seg[:100],
            'warehouse': warehouse[:100] if warehouse else None,
            'estado_rastreo': estado_rastreo,
        })

    if errores:
        return jsonify({
            "success": False,
            "error": errores[0] if len(errores) == 1 else f"Se bloquearon {len(errores)} registro(s): " + " | ".join(errores[:3]),
            "errores": errores,
            "duplicados_bloqueados": duplicados_bloqueados
        }), 400

    # Ordenar los paquetes validados por Warehouse antes de asignar tracking y guardar
    items_validados = _ordenar_por_warehouse(
        items_validados,
        key_fn=lambda x: x.get('warehouse') or '',
        desc=(orden_warehouse == 'desc')
    )

    try:
        from datetime import timedelta
        from models import get_local_now
        ultimo = Paquete.query.order_by(Paquete.id.desc()).first()
        next_num = (ultimo.id + 1) if ultimo else 1
        ahora = get_local_now()
        year = ahora.year
        total_items = len(items_validados)
        base_ts = ahora - timedelta(microseconds=max(0, total_items - 1))
        if base_ts.date() != ahora.date():
            base_ts = ahora

        creados = []
        costo_total = 0.0
        clientes_afectados = set()

        for pos, spec in enumerate(items_validados):
            prefijo = 'A' if spec['tipo_envio'] == 'aereo' else 'M'
            tracking = f'BJJ-{prefijo}-{year}-{next_num:05d}'
            while Paquete.query.filter_by(tracking_number=tracking).first():
                next_num += 1
                tracking = f'BJJ-{prefijo}-{year}-{next_num:05d}'
            next_num += 1

            fecha_reg = base_ts + timedelta(microseconds=pos)
            paquete = Paquete(
                nombre=spec['nombre'],
                descripcion=spec['descripcion'],
                peso=spec['peso'],
                tipo_envio=spec['tipo_envio'],
                origen=spec['origen'],
                categoria=spec['categoria'],
                cantidad=spec['cantidad'],
                cliente_id=spec['cliente_id'],
                numero_seguimiento=spec['numero_seguimiento'],
                warehouse=spec['warehouse'],
                estado_rastreo=spec['estado_rastreo'],
                tracking_number=tracking,
                registrado_en=fecha_reg,
                registrado_por=current_user.id
            )
            paquete.costo = paquete.calcular_costo()
            db.session.add(paquete)
            db.session.flush()

            historial = HistorialRastreo(
                paquete_id=paquete.id,
                estado=paquete.estado_rastreo,
                ubicacion=spec['origen'].replace('_', ' ').title(),
                comentarios='Paquete importado desde Excel de Aereomar',
                creado_en=fecha_reg,
                creado_por=current_user.id
            )
            db.session.add(historial)

            costo_total += float(paquete.costo or 0)
            clientes_afectados.add(spec['cliente_id'])
            creados.append({
                'id': paquete.id,
                'tracking_number': paquete.tracking_number,
                'warehouse': paquete.warehouse,
                'numero_seguimiento': paquete.numero_seguimiento,
                'cliente': clientes_validos[spec['cliente_id']].nombre_completo,
                'costo': float(paquete.costo or 0)
            })

        actividad = RegistroActividad(
            usuario_id=current_user.id,
            accion='Importó Paquetes (Excel Aereomar)',
            detalles=f'Importó {len(creados)} paquete(s) para {len(clientes_afectados)} cliente(s) por ${costo_total:,.2f}'
        )
        db.session.add(actividad)
        db.session.commit()

        return jsonify({
            "success": True,
            "creados": len(creados),
            "clientes_afectados": len(clientes_afectados),
            "costo_total": round(costo_total, 2),
            "paquetes": creados,
            "message": f"Se importaron {len(creados)} paquete(s) para {len(clientes_afectados)} cliente(s) correctamente."
        })
    except Exception as e:
        db.session.rollback()
        return jsonify({"success": False, "error": f"Error al guardar paquetes: {str(e)}"}), 500


