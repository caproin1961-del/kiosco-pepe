# -*- coding: utf-8 -*-
"""
app_kiosco.py - PEPE
Servicio de Render: recibe los mensajes de WhatsApp (webhook de Meta), arma los pedidos
llamando al panel de PythonAnywhere y avisa al cliente cuando cambia el estado del pedido.

Variables de entorno (Render > Environment):
  WA_TOKEN         token de WhatsApp Cloud API (el permanente)
  WA_PHONE_ID      ID del número de teléfono de WhatsApp
  WA_APP_SECRET    clave secreta de la app de Meta (para validar la firma)
  WA_VERIFY_TOKEN  texto cualquiera que vos elegís; el mismo va en Meta al configurar el webhook
  PEPE_URL         https://dantedaniel.pythonanywhere.com
  PEPE_BOT_CLAVE   la clave que está en bot_clave.txt de PythonAnywhere
Opcionales: NEGOCIO, MENSAJE_RETIRO, AVISOS_SEGUNDOS (60 por defecto; 0 apaga los avisos)
"""
import hashlib
import hmac
import os
import threading
import time
from collections import deque
from concurrent.futures import ThreadPoolExecutor

import requests
from flask import Flask, Response, jsonify, request

from bot_kiosco import Bot, PanelCliente, PanelError, mensaje_aviso

app = Flask(__name__)

WA_TOKEN = os.environ.get('WA_TOKEN', '')
WA_PHONE_ID = os.environ.get('WA_PHONE_ID', '')
WA_APP_SECRET = os.environ.get('WA_APP_SECRET', '')
WA_VERIFY_TOKEN = os.environ.get('WA_VERIFY_TOKEN', '')
AVISOS_SEGUNDOS = int(os.environ.get('AVISOS_SEGUNDOS', '60') or 0)
GRAPH = 'https://graph.facebook.com/v21.0'

panel = PanelCliente()
bot = Bot(panel)
pool = ThreadPoolExecutor(max_workers=4)
vistos = deque(maxlen=500)  # ids de mensajes ya atendidos (Meta reintenta si tarda)
vistos_lock = threading.Lock()


# ---------------------------------------------------------------------------
# Enviar mensajes por WhatsApp
# ---------------------------------------------------------------------------
def _enviar(to, texto):
    r = requests.post('%s/%s/messages' % (GRAPH, WA_PHONE_ID),
                      headers={'Authorization': 'Bearer ' + WA_TOKEN},
                      json={'messaging_product': 'whatsapp', 'to': to, 'type': 'text',
                            'text': {'body': texto[:4000], 'preview_url': False}}, timeout=20)
    if r.status_code == 200:
        return True, None
    try:
        cod = r.json().get('error', {}).get('code')
    except ValueError:
        cod = None
    app.logger.warning('WhatsApp rechazó el envío a %s: %s %s', to, r.status_code, r.text[:300])
    return False, cod


def enviar_texto(to, texto):
    """Devuelve (ok, código de error). Si el número argentino con 9 no está permitido, reintenta sin el 9."""
    if not (WA_TOKEN and WA_PHONE_ID):
        app.logger.error('Faltan WA_TOKEN o WA_PHONE_ID: no se puede enviar.')
        return False, None
    try:
        ok, cod = _enviar(to, texto)
        if not ok and cod == 131030 and to.startswith('549'):
            ok, cod = _enviar('54' + to[3:], texto)
        return ok, cod
    except requests.RequestException as exc:
        app.logger.warning('Error de red al enviar a %s: %s', to, exc)
        return False, None


# ---------------------------------------------------------------------------
# Webhook de Meta
# ---------------------------------------------------------------------------
@app.route('/')
def inicio():
    return 'PEPE bot de pedidos'


@app.route('/bot/ping')
def ping():
    return jsonify({'ok': True})


@app.route('/bot/webhook', methods=['GET'])
def webhook_verificar():
    ok = (request.args.get('hub.mode') == 'subscribe' and WA_VERIFY_TOKEN and
          hmac.compare_digest(request.args.get('hub.verify_token', ''), WA_VERIFY_TOKEN))
    if ok:
        return Response(request.args.get('hub.challenge', ''), mimetype='text/plain')
    return Response('verificación rechazada', status=403)


def _firma_valida(crudo):
    if not WA_APP_SECRET:
        return False
    esperada = 'sha256=' + hmac.new(WA_APP_SECRET.encode('utf-8'), crudo, hashlib.sha256).hexdigest()
    return hmac.compare_digest(esperada, request.headers.get('X-Hub-Signature-256', ''))


def _atender(tel, nombre, texto):
    try:
        respuesta = bot.responder(tel, nombre, texto)
    except Exception:
        app.logger.exception('Error al armar la respuesta')
        respuesta = 'Uy, tuve un problema. Probá de nuevo en un ratito 🙏'
    enviar_texto(tel, respuesta)


@app.route('/bot/webhook', methods=['POST'])
def webhook_recibir():
    crudo = request.get_data()
    if not _firma_valida(crudo):
        app.logger.warning('Webhook con firma inválida o sin WA_APP_SECRET configurado')
        return Response('firma inválida', status=403)
    datos = request.get_json(silent=True) or {}
    for entrada in datos.get('entry', []):
        for cambio in entrada.get('changes', []):
            v = cambio.get('value', {})
            nombres = {c.get('wa_id'): (c.get('profile') or {}).get('name', '') for c in v.get('contacts', [])}
            for m in v.get('messages', []):
                mid, tel = m.get('id'), m.get('from')
                if not tel:
                    continue
                with vistos_lock:
                    if mid in vistos:
                        continue
                    vistos.append(mid)
                if m.get('type') == 'text':
                    texto = (m.get('text') or {}).get('body', '')
                else:
                    texto = None
                if texto is None:
                    pool.submit(enviar_texto, tel, 'Por ahora solo entiendo mensajes de texto 🙂 Escribí lo que buscás.')
                else:
                    pool.submit(_atender, tel, nombres.get(tel, ''), texto)
    return jsonify({'ok': True})  # responder rápido: el trabajo sigue en segundo plano


# ---------------------------------------------------------------------------
# Avisos de cambio de estado (consulta al panel cada tanto)
# ---------------------------------------------------------------------------
def procesar_avisos():
    for p in panel.avisos():
        ok, cod = enviar_texto(p['telefono'], mensaje_aviso(p))
        # 131047 = pasaron más de 24 h desde el último mensaje del cliente: no se puede avisar, no reintentar
        if ok or cod in (131047, 131026):
            panel.avisado(p['id'], p['estado'])


def _ciclo_avisos():
    while True:
        time.sleep(AVISOS_SEGUNDOS)
        try:
            procesar_avisos()
        except PanelError as exc:
            app.logger.warning('Avisos: %s', exc)
        except Exception:
            app.logger.exception('Error en el ciclo de avisos')


_avisos_iniciados = False


def iniciar_avisos():
    global _avisos_iniciados
    if _avisos_iniciados or AVISOS_SEGUNDOS <= 0 or not panel.configurado:
        return
    _avisos_iniciados = True
    threading.Thread(target=_ciclo_avisos, daemon=True, name='avisos').start()


iniciar_avisos()

if __name__ == '__main__':
    app.run(host='0.0.0.0', port=int(os.environ.get('PORT', '5000')))
