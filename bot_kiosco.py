# -*- coding: utf-8 -*-
"""
bot_kiosco.py - PEPE
Lógica del bot de WhatsApp para pedidos. No depende de Flask ni de Meta:
recibe (teléfono, nombre, texto) y devuelve el texto de respuesta.
Habla con el panel de PythonAnywhere por su API /api/bot/...
"""
import os
import re
import threading
import time
import unicodedata

import requests

NEGOCIO = os.environ.get('NEGOCIO', 'PEPE')
MENSAJE_RETIRO = os.environ.get('MENSAJE_RETIRO', 'Te avisamos por acá cuando esté listo.')
TTL_SESION = 2 * 3600  # el carrito se olvida a las 2 horas sin actividad
# --- 5. SUBIR COMPRA DESDE CELULAR ---
@app.route("/api/compras/subir", methods=["POST"])
def subir_compra():
    error = verificar_clave()
    if error: return error

    datos = request.json
    compra = datos.get("compra", {})
    
    con = get_db()
    try:
        with con:
            con.execute("""
                INSERT INTO compras (fecha, comercio, productos, cantidad, total)
                VALUES (?, ?, ?, ?, ?)
            """, (
                compra.get("fecha", datetime.now().isoformat()),
                compra.get("comercio", ""),
                json.dumps(compra.get("productos", [])),
                compra.get("cantidad", 0),
                compra.get("total", 0)
            ))
        return jsonify({"status": "ok", "mensaje": "Compra guardada"})
    except Exception as e:
        return jsonify({"error": str(e)}), 500
    finally:
        con.close()

# --- 6. BAJAR COMPRAS (Para el ERP) ---
@app.route("/api/compras", methods=["GET"])
def bajar_compras():
    error = verificar_clave()
    if error: return error

    desde = request.args.get("desde")
    hasta = request.args.get("hasta")

    con = get_db()
    try:
        query = "SELECT * FROM compras"
        params = []
        
        if desde and hasta:
            query += " WHERE fecha BETWEEN ? AND ?"
            params = [desde, hasta]
        
        query += " ORDER BY fecha DESC"
        
        filas = con.execute(query, params).fetchall()
        return jsonify({"compras": [dict(f) for f in filas]})
    finally:
        con.close()

def sin_acentos(s):
    s = unicodedata.normalize('NFD', str(s or ''))
    return ''.join(c for c in s if unicodedata.category(c) != 'Mn')


def plata(n):
    """5990 -> $5.990 ; 1234.5 -> $1.234,50"""
    s = '{:,.2f}'.format(float(n or 0)).replace(',', 'X').replace('.', ',').replace('X', '.')
    if s.endswith(',00'):
        s = s[:-3]
    return '$' + s


def num(x):
    x = float(x)
    return str(int(x)) if x == int(x) else ('%g' % x)


def fecha_corta(f):
    m = re.match(r'(\d{4})-(\d\d)-(\d\d)[ T](\d\d):(\d\d)', str(f or ''))
    return '%s/%s %s:%s' % (m.group(3), m.group(2), m.group(4), m.group(5)) if m else str(f or '')


# ---------------------------------------------------------------------------
# Cliente del panel
# ---------------------------------------------------------------------------
class PanelError(Exception):
    pass


class PanelCliente:
    def __init__(self, url=None, clave=None):
        self.url = (url or os.environ.get('PEPE_URL', '')).rstrip('/')
        self.clave = clave or os.environ.get('PEPE_BOT_CLAVE', '')

    @property
    def configurado(self):
        return bool(self.url and self.clave)

    def _pedir(self, metodo, ruta, **kw):
        if not self.configurado:
            raise PanelError('Faltan PEPE_URL o PEPE_BOT_CLAVE en Render.')
        try:
            r = requests.request(metodo, self.url + ruta, headers={'X-Bot-Clave': self.clave}, timeout=25, **kw)
        except requests.RequestException as exc:
            raise PanelError('No se pudo conectar con el panel: %s' % exc)
        try:
            j = r.json()
        except ValueError:
            j = None
        if r.status_code != 200 or not isinstance(j, dict):
            msg = (j or {}).get('error') if isinstance(j, dict) else None
            raise PanelError(msg or 'El panel respondió HTTP %s' % r.status_code)
        return j

    def buscar(self, q, limite=8):
        return self._pedir('GET', '/api/bot/productos', params={'q': q, 'limit': limite}).get('items', [])

    def crear_pedido(self, telefono, nombre, items, nota=''):
        return self._pedir('POST', '/api/bot/pedido', json={
            'telefono': telefono, 'nombre': nombre, 'nota': nota,
            'items': [{'id': i['id'], 'cant': i['cant']} for i in items]})

    def pedidos(self, telefono):
        return self._pedir('GET', '/api/bot/pedidos', params={'telefono': telefono}).get('items', [])

    def avisos(self):
        return self._pedir('GET', '/api/bot/avisos').get('items', [])

    def avisado(self, pid, estado):
        return self._pedir('POST', '/api/bot/avisos/%d' % int(pid), json={'estado': estado})


# ---------------------------------------------------------------------------
# Avisos por cambio de estado
# ---------------------------------------------------------------------------
def mensaje_aviso(p):
    n, est = p.get('id'), p.get('estado')
    if est == 'preparando':
        return '👨‍🍳 Tu pedido #%s está en preparación.' % n
    if est == 'listo':
        return '✅ ¡Tu pedido #%s está listo! Podés pasar a retirarlo. Total: %s' % (n, plata(p.get('total')))
    if est == 'cancelado':
        return '❌ Tu pedido #%s fue cancelado. Escribinos si querés hacer otro.' % n
    return 'Tu pedido #%s cambió de estado: %s' % (n, est)


# ---------------------------------------------------------------------------
# Conversación
# ---------------------------------------------------------------------------
SALUDOS = ('hola', 'holaa', 'buenas', 'buen dia', 'buenos dias', 'buenas tardes', 'buenas noches', 'hi', 'ola')
RX_ELEGIR = re.compile(r'^(\d{1,2})(?:\s*(?:x|×|\*)?\s*(\d{1,3}))?$')
RX_QUITAR = re.compile(r'^quitar\s+(\d{1,2})$')


class Bot:
    def __init__(self, panel):
        self.panel = panel
        self.sesiones = {}
        self.lock = threading.Lock()

    def _sesion(self, tel):
        ahora = time.time()
        with self.lock:
            for k in [k for k, v in self.sesiones.items() if ahora - v['t'] > TTL_SESION]:
                del self.sesiones[k]
            s = self.sesiones.get(tel)
            if s is None:
                s = {'carro': [], 'lista': [], 'nota': '', 't': ahora}
                self.sesiones[tel] = s
            s['t'] = ahora
            return s

    # ---- textos ----
    def ayuda(self, nombre=''):
        saludo = 'Hola%s! 👋 Soy el asistente de %s.' % ((' ' + nombre.split()[0]) if nombre else '', NEGOCIO)
        return (saludo + '\n\n'
                '🛒 *Para pedir:*\n'
                '1) Escribí lo que buscás, por ejemplo: _coca cola 2.25_\n'
                '2) Te muestro una lista numerada. Respondé con el número y la cantidad: _2 x3_ (o solo _2_).\n'
                '3) Escribí *confirmar* para mandar el pedido.\n\n'
                'Otros comandos: *carrito*, *quitar 1*, *vaciar*, *nota sin hielo*, *mis pedidos*.')

    def texto_carrito(self, s):
        if not s['carro']:
            return 'Tu carrito está vacío. Escribí lo que buscás, por ejemplo: _harina 000_'
        total = sum(i['precio'] * i['cant'] for i in s['carro'])
        lineas = ['%d) %s x %s = %s' % (k + 1, num(i['cant']), i['nombre'], plata(i['precio'] * i['cant']))
                  for k, i in enumerate(s['carro'])]
        extra = ('\n📝 Nota: ' + s['nota']) if s['nota'] else ''
        return ('🛒 *Tu carrito*\n' + '\n'.join(lineas) + extra + '\n\n*Total: %s*\n\n'
                'Escribí *confirmar* para enviar el pedido, o seguí buscando productos.' % plata(total))

    # ---- acciones ----
    def buscar(self, s, texto):
        if len(texto.strip()) < 2:
            return 'Escribí al menos 2 letras para buscar. Ejemplo: _fideos_'
        try:
            items = self.panel.buscar(texto.strip(), 8)
        except PanelError:
            return 'No pude consultar los productos en este momento. Probá de nuevo en un ratito 🙏'
        s['lista'] = items
        if not items:
            return 'No encontré "%s". Probá con otra palabra (ejemplo: _coca_, _jamon_, _malbec_).' % texto.strip()
        lineas = ['%d) %s — %s' % (k + 1, p['nombre'], plata(p['precio'])) for k, p in enumerate(items)]
        return ('Encontré esto:\n' + '\n'.join(lineas) +
                '\n\nRespondé con el *número* y la cantidad, ejemplo: _1 x2_ (o solo _1_).')

    def elegir(self, s, n, cant):
        if not 1 <= n <= len(s['lista']):
            return 'Ese número no está en la lista. Elegí uno entre 1 y %d.' % len(s['lista'])
        if not 0 < cant <= 99:
            return 'La cantidad tiene que ser entre 1 y 99.'
        p = s['lista'][n - 1]
        for i in s['carro']:
            if i['id'] == p['id']:
                i['cant'] += cant
                break
        else:
            s['carro'].append({'id': p['id'], 'nombre': p['nombre'], 'precio': float(p['precio']), 'cant': cant})
        return '➕ Agregado: %s x %s\n\n%s' % (num(cant), p['nombre'], self.texto_carrito(s))

    def confirmar(self, s, tel, nombre):
        if not s['carro']:
            return 'Tu carrito está vacío. Escribí lo que buscás para empezar.'
        try:
            r = self.panel.crear_pedido(tel, nombre or 'Cliente WhatsApp', s['carro'], s['nota'])
        except PanelError as exc:
            print('[bot] error al crear pedido: %s' % exc)
            return ('No pude registrar tu pedido en este momento 😕 (%s).\n'
                    'Tu carrito sigue guardado: probá *confirmar* de nuevo en un rato.' % exc)
        lineas = ['• %s x %s = %s' % (num(i['cant']), i['nombre'], plata(i['precio'] * i['cant']))
                  for i in s['carro']]
        s['carro'], s['lista'], s['nota'] = [], [], ''
        return ('✅ *¡Pedido #%s recibido!*\n\n%s\n\n*Total: %s*\n\n%s' %
                (r.get('id'), '\n'.join(lineas), plata(r.get('total')), MENSAJE_RETIRO))

    def mis_pedidos(self, tel):
        try:
            items = self.panel.pedidos(tel)
        except PanelError:
            return 'No pude consultar tus pedidos ahora. Probá de nuevo en un ratito 🙏'
        if not items:
            return 'Todavía no tenés pedidos con nosotros. Escribí lo que buscás para hacer el primero.'
        return '📋 *Tus últimos pedidos*\n' + '\n'.join(
            '#%s · %s · %s · %s' % (p['id'], fecha_corta(p.get('fecha')), p.get('estado'), plata(p.get('total')))
            for p in items)

    # ---- entrada principal ----
    def responder(self, tel, nombre, texto):
        s = self._sesion(tel)
        orig = str(texto or '').strip()
        t = sin_acentos(orig).lower().strip(' .!¡?¿')
        if not t:
            return self.ayuda(nombre)
        if t in SALUDOS or t in ('menu', 'ayuda', 'inicio', 'help') or (t.split()[0] in SALUDOS and len(t.split()) <= 3):
            return self.ayuda(nombre)
        if t in ('carrito', 'ver carrito', 'mi carrito', 'pedido'):
            return self.texto_carrito(s)
        if t in ('vaciar', 'cancelar', 'borrar'):
            s['carro'], s['lista'], s['nota'] = [], [], ''
            return '🗑️ Listo, vacié tu carrito. Escribí lo que buscás para empezar de nuevo.'
        m = RX_QUITAR.match(t)
        if m:
            k = int(m.group(1))
            if not 1 <= k <= len(s['carro']):
                return 'No hay un producto %d en tu carrito.\n\n%s' % (k, self.texto_carrito(s))
            q = s['carro'].pop(k - 1)
            return '➖ Quité %s.\n\n%s' % (q['nombre'], self.texto_carrito(s))
        if t in ('confirmar', 'confirmo', 'enviar', 'enviar pedido', 'finalizar', 'listo'):
            return self.confirmar(s, tel, nombre)
        if t in ('mis pedidos', 'estado', 'pedidos', 'mi pedido', 'seguimiento'):
            return self.mis_pedidos(tel)
        if t.startswith('nota '):
            s['nota'] = orig[5:].strip()[:200]
            return '📝 Anotado: "%s".\n\nEscribí *confirmar* para enviar el pedido.' % s['nota']
        m = RX_ELEGIR.match(t)
        if m and s['lista']:
            return self.elegir(s, int(m.group(1)), int(m.group(2) or 1))
        return self.buscar(s, orig)
