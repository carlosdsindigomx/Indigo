"""Los staging que ya no existen se liberan solos (19.0.0.3.0).

En Odoo.sh cada staging es una base nueva (otro UUID) que se activa y ocupa
cupo; cuando la build se reemplaza, la vieja deja de existir pero seguía
ocupando su lugar, y el staging nuevo no cabía hasta que alguien la liberaba a
mano. Estas pruebas cuidan:

  * la URL de producción se guarda como https://host, sin ruta;
  * la clasificación: producción es esa dirección (o la .odoo.com del
    proyecto); staging, una que empieza con el prefijo y un guion (staging y
    ramas de desarrollo); lo demás es «Otra», y ahí ya no se puede activar;
  * el prefijo de staging, para una producción con dominio propio;
  * una producción nueva (otra base en la misma dirección) reemplaza a la
    anterior solo si esta ya no contesta;
  * que una base viva contesta su huella en la ruta del cliente, y que nada
    más cuenta como respuesta (otra base, un error, una dirección privada);
  * al activar con el cupo lleno se libera el staging que no contesta, nunca
    la producción ni una «Otra», y el que contesta se queda;
  * la revisión diaria libera el que lleva días sin señales de vida y no
    vuelve a preguntar al que contestó hace poco;
  * un staging liberado solo que vuelve a mandar heartbeat recupera su lugar.

El heartbeat no basta: Odoo.sh neutraliza los staging y eso apaga sus tareas
programadas, también la del heartbeat.
"""
import json
from datetime import timedelta
from unittest.mock import MagicMock, patch
from urllib.parse import urlsplit

from odoo import fields
from odoo.exceptions import UserError, ValidationError
from odoo.tests.common import HttpCase, TransactionCase, tagged

from odoo.addons.dsi_license_server import vida
from odoo.addons.dsi_license_server.tests.test_productos import RFC, _licencia, _usar_llave_de_prueba
from odoo.addons.dsi_license_server.tests.test_prueba_servidor import DNS, IP_PUBLICA, _producto

PING = 'odoo.addons.dsi_license_server.vida.requests.get'
PRODUCCION = 'https://obi-dsindigo.odoo.com'
STAGING_1 = 'https://obi-dsindigo-staging-42709495.dev.odoo.com'
STAGING_2 = 'https://obi-dsindigo-staging-42800001.dev.odoo.com'
RAMA = 'https://obi-dsindigo-mi-rama-42811111.dev.odoo.com'


def _red(vivas):
    """Simula la red: `vivas` es {host: UUID de la base que contesta ahí}.
    Las demás direcciones contestan 404, como una build que ya no existe."""
    def get(url, params=None, **_kw):
        respuesta = MagicMock()
        respuesta.__enter__.return_value = respuesta
        uuid = vivas.get(urlsplit(url).hostname)
        respuesta.status_code = 200 if uuid else 404
        respuesta.raw.read.return_value = vida.huella(params['n'], uuid).encode() if uuid else b'Not found'
        return respuesta
    return get


@tagged('post_install', '-at_install')
class TestStaging(TransactionCase):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.producto = _producto(cls.env)
        cls.licencia = _licencia(cls.env, cls.producto, production_url=PRODUCCION + '/odoo')

    def _instancia(self, db_uuid, base_url, is_production=True, licencia=None):
        with patch(DNS, return_value={IP_PUBLICA}), patch(PING, side_effect=_red({})):
            return (licencia or self.licencia)._find_or_create_instance(
                db_uuid=db_uuid, base_url=base_url, odoo_version='19.0+e', module_version='19.0.0.2.1',
                is_production=is_production)

    def _otra(self, db_uuid, base_url, licencia=None):
        """Una base activa en otra dirección, de antes de capturar la URL de
        producción: ya no se puede activar ahí, pero sigue renovando."""
        return self.env['dsi.license.instance'].create({
            'license_id': (licencia or self.licencia).id, 'database_uuid': db_uuid, 'base_url': base_url,
            'odoo_version': '19.0+e', 'state': 'active'})

    def _envejecer(self, instancia, dias):
        hace = fields.Datetime.now() - timedelta(days=dias)
        instancia.write({'date_first_activation': hace, 'date_last_seen': hace})

    # -- La URL de producción y la clasificación ---------------------------

    def test_la_url_de_produccion_se_guarda_sin_ruta(self):
        self.assertEqual(self.licencia.production_url, PRODUCCION)
        self.licencia.production_url = 'Obi-Dsindigo.odoo.com/web#action=1'
        self.assertEqual(self.licencia.production_url, PRODUCCION)
        self.licencia.production_url = False
        self.assertFalse(self.licencia.production_url)
        with self.assertRaises(ValidationError):
            self.licencia.production_url = 'ftp://obi-dsindigo.odoo.com'

    def test_produccion_staging_y_otra(self):
        produccion = self._instancia('uuid-prod', PRODUCCION + '/odoo')
        staging = self._instancia('uuid-staging', STAGING_1 + '/odoo')
        self.licencia.max_instances = 10
        rama = self._instancia('uuid-rama', RAMA)
        otra = self._otra('uuid-otra', 'https://pruebas.cliente.com.mx')
        copia = self._instancia('uuid-copia', PRODUCCION, is_production=False)
        self.assertEqual(
            [produccion.environment, staging.environment, rama.environment, otra.environment, copia.environment],
            ['production', 'staging', 'staging', 'other', 'staging'])
        # Sin URL de producción no se clasifica nada (ni se libera nada).
        self.licencia.production_url = False
        self.assertFalse(any((produccion | staging | rama | otra).mapped('environment')))

    def test_solo_se_activa_en_produccion_y_sus_staging(self):
        with self.assertRaisesRegex(UserError, "obi-dsindigo.odoo.com y sus staging"):
            self._instancia('uuid-ajena', 'https://otra-empresa.odoo.com')
        with self.assertRaises(UserError):
            self._instancia('uuid-local', 'http://localhost:8069')
        self.assertFalse(self.licencia.instance_ids)
        # Una que ya estaba activa en otra dirección sigue renovando.
        otra = self._otra('uuid-otra', 'https://pruebas.cliente.com.mx')
        self.assertEqual((otra.environment, otra.state), ('other', 'active'))
        # Sin URL de producción se activa en cualquier dirección, como antes.
        self.licencia.production_url = False
        self.assertTrue(self._instancia('uuid-ajena', 'https://otra-empresa.odoo.com'))

    def test_produccion_con_dominio_propio(self):
        """Con dominio propio, el prefijo es el nombre del proyecto en Odoo.sh:
        sus staging empiezan con él, y su dirección .odoo.com también es la
        producción (llega a la misma base)."""
        licencia = _licencia(self.env, self.producto, rfc='CCC010101CCC',
                             production_url='https://erp.cliente.com.mx', max_instances=5)
        with self.assertRaises(UserError):
            self._instancia('uuid-s', STAGING_1, licencia=licencia)
        licencia.staging_prefix = ' Obi-Dsindigo- '
        self.assertEqual(licencia.staging_prefix, 'obi-dsindigo')
        self.assertEqual(self._instancia('uuid-s', STAGING_1, licencia=licencia).environment, 'staging')
        self.assertEqual(self._instancia('uuid-p', 'https://erp.cliente.com.mx', licencia=licencia).environment,
                         'production')
        self.assertEqual(licencia._ambiente_de(PRODUCCION), 'production')
        with self.assertRaises(ValidationError):
            licencia.staging_prefix = 'obi dsindigo'

    # -- Una producción nueva ---------------------------------------------

    def test_una_produccion_nueva_reemplaza_a_la_que_ya_no_contesta(self):
        """Al restaurar un respaldo la producción es otra base (otro UUID) en
        la misma dirección. Si la anterior ya no contesta, la nueva toma su
        lugar aunque haya cupo: si no, ocuparía dos."""
        self.licencia.max_instances = 5
        anterior = self._instancia('uuid-prod-1', PRODUCCION)
        with patch(DNS, return_value={IP_PUBLICA}), patch(PING, side_effect=_red({})):
            nueva = self.licencia._find_or_create_instance(
                db_uuid='uuid-prod-2', base_url=PRODUCCION, odoo_version='19.0+e',
                module_version='19.0.0.2.1', is_production=True)
        self.assertEqual((anterior.state, anterior.released_by), ('inactive', 'auto'))
        self.assertEqual((nueva.state, nueva.environment), ('active', 'production'))
        self.assertIn("la reemplaza la base uuid-prod-2", self.licencia.message_ids[0].body)

    def test_la_produccion_que_contesta_no_la_desplaza_nadie(self):
        """Un staging con el cliente anterior manda web.base.url, que en una
        copia recién hecha todavía es la de producción, y dice ser producción.
        La producción real contesta: se queda."""
        self.licencia.max_instances = 5
        produccion = self._instancia('uuid-prod', PRODUCCION)
        with patch(DNS, return_value={IP_PUBLICA}), \
                patch(PING, side_effect=_red({'obi-dsindigo.odoo.com': 'uuid-prod'})):
            impostor = self.licencia._find_or_create_instance(
                db_uuid='uuid-copia', base_url=PRODUCCION, odoo_version='19.0+e',
                module_version='19.0.0.2.0', is_production=True)
        self.assertEqual(produccion.state, 'active')
        self.assertTrue(produccion.date_last_ping)
        self.assertEqual(impostor.state, 'active')

    # -- La pregunta a la base --------------------------------------------

    def test_solo_cuenta_la_huella_de_la_misma_base(self):
        with patch(DNS, return_value={IP_PUBLICA}):
            with patch(PING, side_effect=_red({'obi-dsindigo-staging-42709495.dev.odoo.com': 'uuid-1'})) as ping:
                self.assertTrue(vida.contesta(STAGING_1, 'uuid-1'))
                self.assertFalse(vida.contesta(STAGING_1, 'uuid-otra-base'), "otra base en la misma URL")
                self.assertFalse(vida.contesta(STAGING_2, 'uuid-1'), "una build que ya no existe")
            llamada = ping.call_args
            self.assertTrue(llamada.args[0].endswith(vida.PING_PATH))
            self.assertFalse(llamada.kwargs['allow_redirects'])
            with patch(PING, side_effect=vida.requests.ConnectionError("sin red")):
                self.assertFalse(vida.contesta(STAGING_1, 'uuid-1'))
        with patch(DNS, return_value={'10.0.0.5'}), patch(PING) as ping:
            self.assertFalse(vida.contesta(STAGING_1, 'uuid-1'), "nunca a la red interna")
            ping.assert_not_called()

    # -- Al activar con el cupo lleno -------------------------------------

    def test_un_staging_nuevo_toma_el_lugar_del_que_ya_no_contesta(self):
        produccion = self._instancia('uuid-prod', PRODUCCION)
        viejo = self._instancia('uuid-staging-1', STAGING_1)
        self.assertEqual(self.licencia.active_instance_count, 2)

        with patch(DNS, return_value={IP_PUBLICA}), \
                patch(PING, side_effect=_red({'obi-dsindigo.odoo.com': 'uuid-prod'})):
            nuevo = self.licencia._find_or_create_instance(
                db_uuid='uuid-staging-2', base_url=STAGING_2, odoo_version='19.0+e',
                module_version='19.0.0.2.1', is_production=False)
        self.assertEqual((viejo.state, viejo.released_by), ('inactive', 'auto'))
        self.assertEqual((nuevo.state, nuevo.environment), ('active', 'staging'))
        self.assertEqual(produccion.state, 'active')
        self.assertIn("liberada automáticamente", self.licencia.message_ids[0].body)

    def test_el_staging_que_contesta_se_queda_y_la_produccion_nunca_se_libera(self):
        produccion = self._instancia('uuid-prod', PRODUCCION)
        viejo = self._instancia('uuid-staging-1', STAGING_1)
        # El staging contesta: no se libera y el nuevo no cabe.
        with patch(DNS, return_value={IP_PUBLICA}), \
                patch(PING, side_effect=_red({'obi-dsindigo-staging-42709495.dev.odoo.com': 'uuid-staging-1'})), \
                self.assertRaises(UserError):
            self.licencia._find_or_create_instance(
                db_uuid='uuid-staging-2', base_url=STAGING_2, odoo_version='19.0+e',
                module_version='19.0.0.2.1', is_production=False)
        self.assertEqual(viejo.state, 'active')
        # La producción y una «Otra» no contestan: tampoco se liberan.
        viejo.action_release()
        otra = self._otra('uuid-otra', 'https://pruebas.cliente.com.mx')
        with patch(DNS, return_value={IP_PUBLICA}), patch(PING, side_effect=_red({})), \
                self.assertRaises(UserError):
            self.licencia._find_or_create_instance(
                db_uuid='uuid-staging-2', base_url=STAGING_2, odoo_version='19.0+e',
                module_version='19.0.0.2.1', is_production=False)
        self.assertEqual((produccion.state, otra.state), ('active', 'active'))

    def test_sin_url_de_produccion_no_se_libera_nada(self):
        licencia = _licencia(self.env, self.producto, rfc='BBB010101BBB')
        self._instancia('uuid-a', STAGING_1, licencia=licencia)
        self._instancia('uuid-b', PRODUCCION, licencia=licencia)
        with patch(DNS, return_value={IP_PUBLICA}), patch(PING, side_effect=_red({})) as ping, \
                self.assertRaises(UserError):
            licencia._find_or_create_instance(
                db_uuid='uuid-c', base_url=STAGING_2, odoo_version='19.0+e',
                module_version='19.0.0.2.1', is_production=False)
        ping.assert_not_called()

    # -- La revisión diaria -----------------------------------------------

    def test_la_revision_diaria_libera_el_que_lleva_dias_sin_contestar(self):
        self.licencia.max_instances = 5
        produccion = self._instancia('uuid-prod', PRODUCCION)
        muerto = self._instancia('uuid-muerto', STAGING_1)
        reciente = self._instancia('uuid-reciente', STAGING_2)
        vivo = self._instancia('uuid-vivo', RAMA)
        self._envejecer(produccion, 10)
        self._envejecer(muerto, 4)
        self._envejecer(reciente, 2)
        self._envejecer(vivo, 10)
        recien_visto = self._instancia('uuid-recien', 'https://obi-dsindigo-staging-42999999.dev.odoo.com')

        with patch(DNS, return_value={IP_PUBLICA}), \
                patch(PING, side_effect=_red({'obi-dsindigo-mi-rama-42811111.dev.odoo.com': 'uuid-vivo'})) as ping:
            self.env['dsi.license']._cron_liberar_staging_sin_respuesta()
        self.assertEqual((muerto.state, muerto.released_by), ('inactive', 'auto'))
        self.assertEqual(reciente.state, 'active', "dos días sin contestar todavía no son tres")
        self.assertTrue(reciente.date_last_ping)
        self.assertEqual(vivo.state, 'active')
        self.assertGreater(vivo.date_last_seen, fields.Datetime.now() - timedelta(minutes=5))
        self.assertEqual(produccion.state, 'active', "la producción nunca")
        preguntadas = {urlsplit(llamada.args[0]).hostname for llamada in ping.call_args_list}
        self.assertNotIn('obi-dsindigo-staging-42999999.dev.odoo.com', preguntadas,
                         "al que dio señales de vida hace poco no se le pregunta")
        self.assertNotIn('obi-dsindigo.odoo.com', preguntadas)
        self.assertEqual(recien_visto.state, 'active')

    def test_los_dias_se_cambian_con_un_parametro(self):
        self.env['ir.config_parameter'].sudo().set_param('dsi_license_server.staging_dias_sin_respuesta', '1')
        staging = self._instancia('uuid-s', STAGING_1)
        self._envejecer(staging, 2)
        with patch(DNS, return_value={IP_PUBLICA}), patch(PING, side_effect=_red({})):
            self.env['dsi.license']._cron_liberar_staging_sin_respuesta()
        self.assertEqual(staging.state, 'inactive')


@tagged('post_install', '-at_install')
class TestStagingHeartbeat(HttpCase):

    def setUp(self):
        super().setUp()
        _usar_llave_de_prueba(self.env)
        self.licencia = _licencia(self.env, _producto(self.env), production_url=PRODUCCION)

    def _post(self, ruta, datos):
        respuesta = self.url_open(ruta, data=json.dumps(datos), headers={'Content-Type': 'application/json'})
        self.env.invalidate_all()
        return respuesta

    def test_el_staging_liberado_solo_que_vuelve_recupera_su_lugar(self):
        respuesta = self._post('/dsi/license/v1/activate', {
            'license_key': self.licencia.key, 'rfc': RFC, 'db_uuid': 'uuid-staging', 'base_url': STAGING_1,
            'odoo_version': '19.0+e', 'module_version': '19.0.0.2.1', 'is_production': False})
        self.assertEqual(respuesta.status_code, 200)
        staging = self.licencia.instance_ids
        self.assertEqual((staging.environment, staging.is_production), ('staging', False))
        self.assertTrue(staging.date_last_seen)
        staging._release('auto')

        respuesta = self._post('/dsi/license/v1/heartbeat', {
            'license_key': self.licencia.key, 'db_uuid': 'uuid-staging', 'odoo_version': '19.0+e'})
        self.assertEqual(respuesta.status_code, 200)
        self.assertEqual((staging.state, staging.released_by), ('active', False))
        self.assertTrue(staging.date_last_heartbeat)
