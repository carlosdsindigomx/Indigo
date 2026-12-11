"""Si una base de staging sigue viva: el servidor se lo pregunta a su URL.

El heartbeat no sirve para eso. Odoo.sh neutraliza las bases de staging y la
neutralización apaga todas las tareas programadas (salvo la limpieza de
Odoo), también la del heartbeat del cliente: un staging vivo casi nunca lo
manda. Así que el servidor pide a la URL de la instancia la ruta
PING_PATH del cliente con un número de un solo uso, y la base contesta la
huella de ese número con su UUID. Solo la misma base, viva en esa dirección,
contesta lo esperado: una build de Odoo.sh que ya no existe, otra base en la
misma URL o un cliente sin la ruta (anterior a esta versión) no.

Es una petición saliente a una dirección que dio el cliente, con las mismas
precauciones que el reto de la prueba (trial.py): solo https al 443, solo
direcciones públicas, sin seguir redirecciones y leyendo unos cuantos bytes.
"""
import hashlib
import hmac
import secrets
from urllib.parse import urlsplit

import requests

from odoo.exceptions import UserError

from . import trial

PING_PATH = '/dsi/license/v1/ping'
PING_TIMEOUT = (5, 10)
MAX_RESPUESTA = 128


def huella(numero, db_uuid):
    """Lo que contesta la base: sha256 del número y su UUID, en hexadecimal.
    Debe coincidir con dsi_license_client (controllers/main.py)."""
    return hashlib.sha256(f"{numero}:{db_uuid}".encode()).hexdigest()


def contesta(base_url, db_uuid, modo_prueba=False):
    """True si la base con ese UUID contesta en esa dirección. Cualquier otra
    cosa (dirección no pública, sin DNS, error, otra respuesta) es False."""
    try:
        trial.validar_direccion(base_url, modo_prueba=modo_prueba)
    except UserError:
        return False
    parts = urlsplit((base_url or '').strip())
    origen = f"{parts.scheme}://{parts.netloc}"
    numero = secrets.token_hex(16)
    try:
        with requests.get(f"{origen}{PING_PATH}", params={'n': numero}, timeout=PING_TIMEOUT,
                          allow_redirects=False, stream=True) as respuesta:
            contenido = respuesta.raw.read(MAX_RESPUESTA + 1, decode_content=True) or b''
            estatus = respuesta.status_code
    except requests.RequestException:
        return False
    if estatus != 200 or len(contenido) > MAX_RESPUESTA:
        return False
    return hmac.compare_digest(contenido.decode('utf-8', 'replace').strip(), huella(numero, db_uuid))
