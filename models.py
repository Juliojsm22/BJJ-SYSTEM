from extensions import db, login_manager
from flask_login import UserMixin
from datetime import datetime, timezone, timedelta
from werkzeug.security import check_password_hash

# Costos base de la agencia naviera (Lo que le cuesta a la empresa traer la carga)
COSTOS_AGENCIA = {
    'miami': {'aereo': 5.0, 'maritimo': 1.6, 'celular': 30.0, 'laptop': 40.0},
    'espana': {'aereo': 8.0, 'maritimo': 0.0, 'celular': 30.0, 'laptop': 40.0},
    'panama': {'aereo': 5.5, 'maritimo': 0.0, 'celular': 30.0, 'laptop': 40.0},
    'los_angeles': {'aereo': 5.5, 'maritimo': 2.1, 'celular': 30.0, 'laptop': 40.0}
}

TASA_CAMBIO = 37.0

def get_local_now():
    return datetime.now(timezone.utc).replace(tzinfo=None) - timedelta(hours=6)

@login_manager.user_loader
def load_user(user_id):
    return Usuario.query.get(int(user_id))

class Usuario(UserMixin, db.Model):
    __tablename__ = 'usuarios'
    id = db.Column(db.Integer, primary_key=True)
    username = db.Column(db.String(80), unique=True, nullable=False)
    email = db.Column(db.String(120), unique=True, nullable=False)
    password = db.Column(db.String(255), nullable=False)
    nombre_completo = db.Column(db.String(150))
    telefono = db.Column(db.String(20))
    rol = db.Column(db.String(20), default='empleado')  # admin, empleado
    activo = db.Column(db.Boolean, default=True)
    creado_en = db.Column(db.DateTime, default=get_local_now)

    def check_password(self, password):
        return check_password_hash(self.password, password)

class Cliente(db.Model):
    __tablename__ = 'clientes'
    id = db.Column(db.Integer, primary_key=True)
    nombre_completo = db.Column(db.String(150), nullable=False)
    cedula = db.Column(db.String(30), unique=True, nullable=False)
    telefono = db.Column(db.String(20))
    email = db.Column(db.String(120))
    creado_en = db.Column(db.DateTime, default=get_local_now)
    activo = db.Column(db.Boolean, default=True, index=True)

    paquetes = db.relationship('Paquete', backref='cliente', lazy=True)
    facturas = db.relationship('Factura', backref='cliente', lazy=True)

    @property
    def total_libras(self):
        return sum(p.peso for p in self.paquetes)

    @property
    def paquetes_sin_facturar(self):
        return [p for p in self.paquetes if not p.factura_id]

    @property
    def paquetes_sin_notificar(self):
        return [p for p in self.paquetes if not p.notificado_whatsapp]

    def paquetes_del_dia(self, fecha=None):
        if fecha is None:
            fecha = get_local_now().date()
        return [p for p in self.paquetes if p.registrado_en and p.registrado_en.date() == fecha]

    def paquetes_del_dia_sin_notificar(self, fecha=None):
        if fecha is None:
            fecha = get_local_now().date()
        return [p for p in self.paquetes if p.registrado_en and p.registrado_en.date() == fecha and not p.notificado_whatsapp]

class Paquete(db.Model):
    __tablename__ = 'paquetes'
    id = db.Column(db.Integer, primary_key=True)
    nombre = db.Column(db.String(255), nullable=False)
    descripcion = db.Column(db.Text)
    peso = db.Column(db.Float, nullable=False)
    tipo_envio = db.Column(db.String(10), nullable=False, index=True)  # aereo, maritimo
    costo = db.Column(db.Float)
    tracking_number = db.Column(db.String(50), unique=True)
    numero_seguimiento = db.Column(db.String(100), index=True)
    warehouse = db.Column(db.String(100), index=True)
    estado_rastreo = db.Column(db.String(50), default='bodega_miami', index=True)
    origen = db.Column(db.String(50), default='miami', index=True) # miami, espana, panama, los_angeles
    categoria = db.Column(db.String(50), default='general', index=True) # general, celular, laptop
    cantidad = db.Column(db.Integer, default=1)
    cliente_id = db.Column(db.Integer, db.ForeignKey('clientes.id'), nullable=False, index=True)
    factura_id = db.Column(db.Integer, db.ForeignKey('facturas.id'), nullable=True, index=True)
    notificado_whatsapp = db.Column(db.Boolean, default=False, index=True)
    fecha_notificacion = db.Column(db.DateTime, nullable=True)
    registrado_en = db.Column(db.DateTime, default=get_local_now, index=True)
    registrado_por = db.Column(db.Integer, db.ForeignKey('usuarios.id'))

    historial = db.relationship('HistorialRastreo', backref='paquete', lazy=True, cascade='all, delete-orphan')

    TARIFA_AEREO = 6.50
    TARIFA_MARITIMO = 2.50
    
    TARIFAS_BASE = {
        'miami': {'aereo': 6.50, 'maritimo': 2.50, 'celular': 40.0, 'laptop': 50.0},
        'espana': {'aereo': 10.00, 'maritimo': 0.00, 'celular': 40.0, 'laptop': 50.0},
        'panama': {'aereo': 6.50, 'maritimo': 0.00, 'celular': 40.0, 'laptop': 50.0},
        'los_angeles': {'aereo': 6.50, 'maritimo': 3.50, 'celular': 40.0, 'laptop': 50.0}
    }

    def calcular_costo(self):
        cliente = self.cliente
        if not cliente and self.cliente_id:
            from models import Cliente
            cliente = Cliente.query.get(self.cliente_id)
            
        from models import TarifaTemporal, Tarifa
        from datetime import date
        
        if self.registrado_en:
            fecha_ref = self.registrado_en.date()
        else:
            fecha_ref = get_local_now().date()
            
        posibles_tarifas = []
        
        # 1. Verificar si hay una tarifa temporal global o específica para el cliente
        tarifa_temp_query = TarifaTemporal.query.filter(
            TarifaTemporal.fecha_inicio <= fecha_ref,
            TarifaTemporal.fecha_fin >= fecha_ref
        )
        
        tarifa_temporal = None
        if cliente:
            tarifa_temporal = tarifa_temp_query.filter_by(cliente_id=cliente.id).first()
        if not tarifa_temporal:
            tarifa_temporal = tarifa_temp_query.filter_by(cliente_id=None).first()
            
        origen_key = self.origen if self.origen else 'miami'
        es_tecnologia = hasattr(self, 'categoria') and self.categoria in ['celular', 'laptop']
        
        if es_tecnologia:
            attr_buscar = self.categoria
        else:
            attr_buscar = 'aereo' if origen_key == 'miami' else f'{origen_key}_aereo'
            if self.tipo_envio == 'maritimo':
                attr_buscar = 'maritimo' if origen_key == 'miami' else f'{origen_key}_maritimo'
            
        if tarifa_temporal:
            val = getattr(tarifa_temporal, attr_buscar, None)
            if val is not None:
                posibles_tarifas.append(val)
            
        # 2. Verificar la tarifa especial (base) del cliente
        if cliente and getattr(cliente, 'tarifa_especial', None):
            val = getattr(cliente.tarifa_especial, attr_buscar, None)
            if val is not None:
                posibles_tarifas.append(val)

        # 3. Verificar la tarifa general del sistema
        nombre_tarifa_db = self.categoria if es_tecnologia else self.tipo_envio
        tarifa_db = Tarifa.query.filter_by(nombre=nombre_tarifa_db, origen=origen_key).first()
            
        if tarifa_db:
            posibles_tarifas.append(tarifa_db.precio_por_libra)
        else:
            tarifas_origen = self.TARIFAS_BASE.get(origen_key, self.TARIFAS_BASE['miami'])
            tarifa_defecto = tarifas_origen.get(nombre_tarifa_db, tarifas_origen.get('aereo', 0))
            posibles_tarifas.append(tarifa_defecto)
            
        # Seleccionar la tarifa más baja de todas las aplicables
        tarifa_final = min(posibles_tarifas) if posibles_tarifas else self.TARIFAS_BASE['miami'].get(nombre_tarifa_db, 0)
                
        if es_tecnologia:
            cantidad = getattr(self, 'cantidad', 1) or 1
            return round(cantidad * tarifa_final, 2)
        else:
            return round(self.peso * tarifa_final, 2)

    def save(self):
        self.costo = self.calcular_costo()
        if not self.tracking_number:
            ultimo = Paquete.query.order_by(Paquete.id.desc()).first()
            num = (ultimo.id + 1) if ultimo else 1
            prefijo = 'A' if self.tipo_envio == 'aereo' else 'M'
            year = get_local_now().year
            tracking = f'BJJ-{prefijo}-{year}-{num:05d}'
            while Paquete.query.filter_by(tracking_number=tracking).first():
                num += 1
                tracking = f'BJJ-{prefijo}-{year}-{num:05d}'
            self.tracking_number = tracking
        db.session.add(self)
        db.session.commit()

class Factura(db.Model):
    __tablename__ = 'facturas'
    id = db.Column(db.Integer, primary_key=True)
    numero = db.Column(db.String(20), unique=True, nullable=False)
    cliente_id = db.Column(db.Integer, db.ForeignKey('clientes.id'), nullable=False, index=True)
    fecha_emision = db.Column(db.DateTime, default=get_local_now, index=True)
    estado = db.Column(db.String(20), default='borrador', index=True)  # borrador, finalizada, pagada
    total = db.Column(db.Float, default=0.0)
    notas = db.Column(db.Text)
    creado_por = db.Column(db.Integer, db.ForeignKey('usuarios.id'))

    paquetes = db.relationship('Paquete', backref='factura', lazy=True,
                               foreign_keys='Paquete.factura_id')
    pagos = db.relationship('Pago', backref='factura', lazy=True, cascade='all, delete-orphan')

    def calcular_total(self):
        return round(sum(p.costo or 0 for p in self.paquetes), 2)

    def actualizar_total(self):
        self.total = self.calcular_total()
        db.session.commit()

    @staticmethod
    def generar_numero():
        ultimo = Factura.query.order_by(Factura.id.desc()).first()
        num = (ultimo.id + 1) if ultimo else 1
        year = get_local_now().year
        numero = f'FAC-{year}-{num:05d}'
        while Factura.query.filter_by(numero=numero).first():
            num += 1
            numero = f'FAC-{year}-{num:05d}'
        return numero

class HistorialRastreo(db.Model):
    __tablename__ = 'historial_rastreo'
    id = db.Column(db.Integer, primary_key=True)
    paquete_id = db.Column(db.Integer, db.ForeignKey('paquetes.id'), nullable=False)
    estado = db.Column(db.String(50), nullable=False)
    ubicacion = db.Column(db.String(100))
    comentarios = db.Column(db.Text)
    creado_en = db.Column(db.DateTime, default=get_local_now)
    creado_por = db.Column(db.Integer, db.ForeignKey('usuarios.id'))

    usuario = db.relationship('Usuario', backref='actualizaciones_rastreo', lazy=True)

class Pago(db.Model):
    __tablename__ = 'pagos'
    id = db.Column(db.Integer, primary_key=True)
    factura_id = db.Column(db.Integer, db.ForeignKey('facturas.id'), nullable=False)
    monto = db.Column(db.Float, nullable=False)
    metodo_pago = db.Column(db.String(50), nullable=False) # Efectivo, Transferencia, Tarjeta, etc.
    referencia = db.Column(db.String(100))
    monto_recibido = db.Column(db.Float, nullable=True)     # Con cuánto pagó el cliente (en la moneda elegida)
    moneda_pago = db.Column(db.String(10), default='USD')   # 'USD' o 'NIO'
    vuelto = db.Column(db.Float, nullable=True)             # Vuelto en USD
    fecha_pago = db.Column(db.DateTime, default=get_local_now)
    registrado_por = db.Column(db.Integer, db.ForeignKey('usuarios.id'))

    usuario = db.relationship('Usuario', backref='pagos_registrados', lazy=True)

    @property
    def monto_recibido_texto(self):
        if self.monto_recibido is None:
            return None
        if (self.moneda_pago or 'USD') == 'NIO':
            return f"C${self.monto_recibido:,.2f}"
        return f"${self.monto_recibido:,.2f}"

    @property
    def vuelto_cordobas(self):
        if self.vuelto is None:
            return None
        if (self.moneda_pago or 'USD') == 'NIO' and self.monto_recibido is not None:
            return round(max(0.0, self.monto_recibido - (self.monto * TASA_CAMBIO)), 2)
        return round(self.vuelto * TASA_CAMBIO, 2)

    @property
    def vuelto_texto(self):
        if self.vuelto is None:
            return None
        v_nio = self.vuelto_cordobas
        if (self.moneda_pago or 'USD') == 'NIO':
            return f"C${v_nio:,.2f} (${self.vuelto:,.2f})"
        return f"${self.vuelto:,.2f} (C${v_nio:,.2f})"

class Tarifa(db.Model):
    __tablename__ = 'tarifas'
    id = db.Column(db.Integer, primary_key=True)
    nombre = db.Column(db.String(50), nullable=False) # aereo, maritimo
    origen = db.Column(db.String(50), default='miami', nullable=False) # miami, espana, panama, los_angeles
    precio_por_libra = db.Column(db.Float, nullable=False)
    actualizado_en = db.Column(db.DateTime, default=get_local_now, onupdate=get_local_now)


class TarifaEspecialCliente(db.Model):
    __tablename__ = 'tarifas_especiales_cliente'
    id = db.Column(db.Integer, primary_key=True)
    cliente_id = db.Column(db.Integer, db.ForeignKey('clientes.id'), nullable=False)
    aereo = db.Column(db.Float, nullable=True) # miami
    maritimo = db.Column(db.Float, nullable=True) # miami
    espana_aereo = db.Column(db.Float, nullable=True)
    espana_maritimo = db.Column(db.Float, nullable=True)
    panama_aereo = db.Column(db.Float, nullable=True)
    panama_maritimo = db.Column(db.Float, nullable=True)
    los_angeles_aereo = db.Column(db.Float, nullable=True)
    los_angeles_maritimo = db.Column(db.Float, nullable=True)
    celular = db.Column(db.Float, nullable=True)
    laptop = db.Column(db.Float, nullable=True)
    
    cliente = db.relationship('Cliente', backref=db.backref('tarifa_especial', uselist=False, cascade='all, delete-orphan'), overlaps="cliente,tarifa_especial")

class TarifaTemporal(db.Model):
    __tablename__ = 'tarifas_temporales'
    id = db.Column(db.Integer, primary_key=True)
    nombre = db.Column(db.String(100), nullable=False) # ej. "Promo Verano"
    cliente_id = db.Column(db.Integer, db.ForeignKey('clientes.id'), nullable=True) # Si es null, aplica a todos
    aereo = db.Column(db.Float, nullable=True) # miami
    maritimo = db.Column(db.Float, nullable=True) # miami
    espana_aereo = db.Column(db.Float, nullable=True)
    espana_maritimo = db.Column(db.Float, nullable=True)
    panama_aereo = db.Column(db.Float, nullable=True)
    panama_maritimo = db.Column(db.Float, nullable=True)
    los_angeles_aereo = db.Column(db.Float, nullable=True)
    los_angeles_maritimo = db.Column(db.Float, nullable=True)
    celular = db.Column(db.Float, nullable=True)
    laptop = db.Column(db.Float, nullable=True)
    fecha_inicio = db.Column(db.Date, nullable=False)
    fecha_fin = db.Column(db.Date, nullable=False)
    creado_en = db.Column(db.DateTime, default=get_local_now)
    creado_por = db.Column(db.Integer, db.ForeignKey('usuarios.id'))
    
    cliente = db.relationship('Cliente', backref=db.backref('tarifas_temporales', lazy=True, cascade='all, delete-orphan'))

class RegistroActividad(db.Model):
    __tablename__ = 'registro_actividades'
    id = db.Column(db.Integer, primary_key=True)
    usuario_id = db.Column(db.Integer, db.ForeignKey('usuarios.id'), nullable=False)
    accion = db.Column(db.String(100), nullable=False)
    detalles = db.Column(db.Text)
    fecha = db.Column(db.DateTime, default=get_local_now)

    usuario = db.relationship('Usuario', backref=db.backref('actividades', lazy=True, cascade='all, delete-orphan'))

def registrar_actividad(usuario_id, accion, detalles=""):
    actividad = RegistroActividad(usuario_id=usuario_id, accion=accion, detalles=detalles)
    db.session.add(actividad)
    db.session.commit()


def registrar_pago_individual(
    factura,
    metodo_pago,
    usuario_id,
    referencia="",
    monto_recibido_raw=None,
    moneda_pago="USD",
    ubicacion="Caja",
    accion_log="Cobro en Caja",
    commit=True,
):
    """
    Registra el pago independiente de una sola factura.
    Calcula y guarda el efectivo recibido y vuelto exclusivamente para esa factura.
    """
    if not factura:
        return {'success': False, 'error': 'Factura no encontrada.'}

    if factura.estado == 'pagada':
        return {'success': False, 'error': f'La factura {factura.numero} ya se encuentra pagada.'}

    metodo_pago = (metodo_pago or 'Efectivo').strip()
    referencia = (referencia or '').strip()
    total_usd = round(float(factura.total or 0.0), 2)
    total_nio = round(total_usd * TASA_CAMBIO, 2)

    monto_recibido = None
    moneda_norm = 'USD'
    vuelto_usd = None
    vuelto_nio = None

    if metodo_pago.lower() == 'efectivo':
        moneda_norm = 'NIO' if str(moneda_pago or 'USD').upper() in ('NIO', 'CORDOBAS', 'C$') else 'USD'
        if monto_recibido_raw is not None and str(monto_recibido_raw).strip() != '':
            try:
                monto_recibido = round(float(str(monto_recibido_raw).replace(',', '').strip()), 2)
            except ValueError:
                return {'success': False, 'error': f'Factura {factura.numero}: el monto en efectivo no es un número válido.'}

            if monto_recibido <= 0:
                return {'success': False, 'error': f'Factura {factura.numero}: el monto en efectivo debe ser mayor a 0.'}

            if moneda_norm == 'USD':
                if monto_recibido + 0.009 < total_usd:
                    faltante = round(total_usd - monto_recibido, 2)
                    return {
                        'success': False,
                        'error': f'Factura {factura.numero}: el efectivo recibido (${monto_recibido:,.2f}) es menor al total (${total_usd:,.2f}). Faltan ${faltante:,.2f}.'
                    }
                vuelto_usd = round(max(0.0, monto_recibido - total_usd), 2)
                vuelto_nio = round(vuelto_usd * TASA_CAMBIO, 2)
            else:
                if monto_recibido + 0.5 < total_nio:
                    faltante_nio = round(total_nio - monto_recibido, 2)
                    return {
                        'success': False,
                        'error': f'Factura {factura.numero}: el efectivo recibido (C${monto_recibido:,.2f}) es menor al total (C${total_nio:,.2f}). Faltan C${faltante_nio:,.2f}.'
                    }
                vuelto_nio = round(max(0.0, monto_recibido - total_nio), 2)
                vuelto_usd = round(vuelto_nio / TASA_CAMBIO, 2)

    try:
        pago = Pago(
            factura_id=factura.id,
            monto=total_usd,
            metodo_pago=metodo_pago,
            referencia=referencia,
            monto_recibido=monto_recibido,
            moneda_pago=moneda_norm,
            vuelto=vuelto_usd,
            registrado_por=usuario_id
        )
        db.session.add(pago)

        factura.estado = 'pagada'

        for paquete in factura.paquetes:
            paquete.estado_rastreo = 'entregado'
            nuevo_historial = HistorialRastreo(
                paquete_id=paquete.id,
                estado='entregado',
                ubicacion=ubicacion,
                comentarios=f'Entregado tras pago en {ubicacion.lower()} de factura {factura.numero}',
                creado_por=usuario_id
            )
            db.session.add(nuevo_historial)

        detalle_efectivo = ""
        monto_recibido_texto = None
        vuelto_texto = None
        if monto_recibido is not None:
            monto_recibido_texto = f"C${monto_recibido:,.2f}" if moneda_norm == 'NIO' else f"${monto_recibido:,.2f}"
            if moneda_norm == 'NIO':
                vuelto_texto = f"C${vuelto_nio:,.2f} (${vuelto_usd:,.2f})"
            else:
                vuelto_texto = f"${vuelto_usd:,.2f} (C${vuelto_nio:,.2f})"
            detalle_efectivo = f" | Pagó con: {monto_recibido_texto} | Vuelto: {vuelto_texto}"

        detalle_log = f"Pago de ${total_usd:,.2f} con {metodo_pago} en factura {factura.numero}{detalle_efectivo}"
        actividad = RegistroActividad(usuario_id=usuario_id, accion=accion_log, detalles=detalle_log)
        db.session.add(actividad)

        if commit:
            db.session.commit()

        return {
            'success': True,
            'message': f"Factura {factura.numero} pagada por ${total_usd:,.2f} con {metodo_pago}.{detalle_efectivo}",
            'factura_id': factura.id,
            'numero': factura.numero,
            'cliente_nombre': factura.cliente.nombre_completo if factura.cliente else '',
            'total_usd': total_usd,
            'total_nio': total_nio,
            'metodo_pago': metodo_pago,
            'referencia': referencia,
            'monto_recibido': monto_recibido,
            'monto_recibido_texto': monto_recibido_texto,
            'moneda_pago': moneda_norm,
            'vuelto_usd': vuelto_usd,
            'vuelto_nio': vuelto_nio,
            'vuelto_texto': vuelto_texto,
        }
    except Exception as e:
        if commit:
            db.session.rollback()
        return {'success': False, 'error': str(e)}


def registrar_pagos_independientes(
    pagos_specs,
    facturas_por_id,
    usuario_id,
    ubicacion="Caja",
    accion_log="Cobro en Caja",
):
    """
    Registra múltiples pagos independientes (uno por cada factura) sin combinar ni agrupar montos.
    Cada elemento de pagos_specs tiene:
      {factura_id, metodo_pago, referencia, monto_recibido, moneda_pago}
    """
    if not pagos_specs:
        return {'success': False, 'error': 'No se seleccionaron facturas para pagar.'}

    vistos = set()
    resultados = []

    try:
        for spec in pagos_specs:
            fid = int(spec['factura_id'])
            if fid in vistos:
                continue
            vistos.add(fid)

            factura = facturas_por_id.get(fid)
            res = registrar_pago_individual(
                factura=factura,
                metodo_pago=spec.get('metodo_pago', 'Efectivo'),
                usuario_id=usuario_id,
                referencia=spec.get('referencia', ''),
                monto_recibido_raw=spec.get('monto_recibido'),
                moneda_pago=spec.get('moneda_pago', 'USD'),
                ubicacion=ubicacion,
                accion_log=accion_log,
                commit=False,
            )
            if not res['success']:
                db.session.rollback()
                return res
            resultados.append(res)

        db.session.commit()

        if len(resultados) == 1:
            unico = resultados[0]
            return {
                'success': True,
                'message': unico['message'],
                'cantidad': 1,
                'factura_id': unico['factura_id'],
                'pagos': resultados,
            }

        numeros = ', '.join(r['numero'] for r in resultados)
        return {
            'success': True,
            'message': f"Se marcaron {len(resultados)} facturas como pagadas de forma independiente ({numeros}).",
            'cantidad': len(resultados),
            'factura_id': resultados[0]['factura_id'],
            'pagos': resultados,
        }
    except Exception as e:
        db.session.rollback()
        return {'success': False, 'error': str(e)}
