import hashlib
import re

from odoo import http
from odoo.http import request

from ..models.dsi_license_client_state import _param

# El número que manda el servidor: hexadecimal y corto (vida.py del servidor
# manda 32 caracteres).
NUMERO_RE = re.compile(r'^[0-9a-f]{16,64}$')


class DsiLicenseClientController(http.Controller):

    @http.route('/dsi/license/v1/challenge', type='http', auth='public', methods=['GET'], csrf=False)
    def challenge(self, id=None, **kw):
        """El servidor de licencias llama aquí al recibir una solicitud de
        prueba: si esta base contesta el secreto que viajó en la solicitud,
        queda probado que la pidió quien controla esta dirección, no alguien
        que la escribió a mano."""
        secret = request.env['dsi.license.client.state'].sudo()._trial_challenge_secret(id)
        if not secret:
            raise request.not_found()
        return request.make_response(secret, headers=[
            ('Content-Type', 'text/plain; charset=utf-8'),
            ('Cache-Control', 'no-store'),
        ])

    @http.route('/dsi/license/v1/ping', type='http', auth='public', methods=['GET'], csrf=False)
    def ping(self, n=None, **kw):
        """El servidor de licencias pregunta aquí si esta base sigue viva en
        esta dirección (un staging de Odoo.sh no manda heartbeat: la
        neutralización apaga sus tareas programadas). Contesta la huella del
        número que mandó con el UUID de la base, sin revelar el UUID: solo
        esta base, en esta dirección, contesta lo que el servidor espera. Debe
        coincidir con vida.huella del servidor."""
        if not n or not NUMERO_RE.match(n):
            raise request.not_found()
        db_uuid = _param(request.env, 'database.uuid')
        return request.make_response(hashlib.sha256(f"{n}:{db_uuid}".encode()).hexdigest(), headers=[
            ('Content-Type', 'text/plain; charset=utf-8'),
            ('Cache-Control', 'no-store'),
        ])
