import logging
import re
import secrets
import string
import uuid
from datetime import datetime, timedelta
from urllib.parse import urlsplit

from odoo import _, api, fields, models
from odoo.exceptions import UserError, ValidationError

from .. import trial, vida
from .dsi_license_product import CFDI_VAULT_CODE, CORREO_CONTRATACION, client_code, normalize_version, split_csv

_logger = logging.getLogger(__name__)

TOKEN_VALIDITY_DAYS = 30
# Días que el cliente sigue funcionando tras vencer el token sin poder
# renovarlo (servidor caído, sin internet...). Va firmado en el token. Las
# pruebas no tienen: terminan el día que terminan.
GRACE_DAYS = 15
DEFAULT_ODOO_VERSIONS = '19.0'
# Días sin señales de vida tras los que un staging se libera solo en la
# revisión diaria. Se cambia sin actualizar con este parámetro (un entero).
STAGING_DIAS_SIN_RESPUESTA = 3
PARAMETRO_DIAS_SIN_RESPUESTA = 'dsi_license_server.staging_dias_sin_respuesta'
# Un staging que dio señales de vida hace menos de esto no se vuelve a
# consultar en la revisión diaria.
STAGING_CONSULTA_CADA = timedelta(hours=20)


class DsiLicense(models.Model):
    _name = 'dsi.license'
    _description = "Licencia DS Indigo"
    _inherit = ['mail.thread']
    _rec_name = 'key'

    key = fields.Char(
        required=True, copy=False, readonly=True, tracking=True,
        default=lambda self: self._generate_key())
    partner_id = fields.Many2one('res.partner', string="Cliente", required=True, tracking=True)
    product_id = fields.Many2one('dsi.license.product', string="Producto", required=True, tracking=True)
    edition = fields.Selection([
        ('basic', "Basic"),
        ('pro', "Pro"),
    ], default='pro', required=True, tracking=True)
    license_type = fields.Selection([
        ('subscription', "Suscripción"),
        ('perpetual', "Perpetua"),
        ('trial', "Prueba"),
    ], default='subscription', required=True, tracking=True,
        help="Las pruebas las crea sola la base del cliente al pedirla (ver Productos > "
             "Permitir prueba): quedan amarradas a la dirección de esa base y sin días de gracia.")
    rfc_authorized = fields.Char(string="RFC autorizado", required=True, tracking=True)
    date_start = fields.Date(default=fields.Date.context_today, required=True)
    date_end = fields.Date(string="Vigente hasta", tracking=True,
                            help="Vacío = licencia perpetua sin fecha de expiración.")
    max_instances = fields.Integer(default=2, required=True,
                                    help="Cupo de activaciones simultáneas (ej. producción + pruebas).")
    production_url = fields.Char(
        string="URL de producción", tracking=True,
        help="La dirección de la base de producción, que no cambia (ej. https://obi-dsindigo.odoo.com), "
             "la que usan sus usuarios. Con ella, la licencia solo se activa en producción y en sus "
             "staging; un staging que deja de contestar se libera solo, y una producción nueva (otra "
             "base en la misma dirección) reemplaza a la anterior si esta ya no contesta. Sin ella, la "
             "licencia funciona como antes.")
    staging_prefix = fields.Char(
        string="Prefijo de staging", tracking=True,
        help="El nombre del proyecto en Odoo.sh: los staging y las ramas de desarrollo son las "
             "direcciones que empiezan con él y un guion (obi-dsindigo-staging-42709495.dev.odoo.com), "
             "y su dirección .odoo.com (obi-dsindigo.odoo.com) cuenta como producción. Vacío: lo que "
             "va antes del primer punto de la URL de producción. Hace falta cuando la producción usa "
             "un dominio propio (erp.cliente.com).")
    odoo_versions = fields.Char(default=DEFAULT_ODOO_VERSIONS, required=True,
                                 help="Versiones de Odoo permitidas para esta licencia, separadas por coma.")
    state = fields.Selection([
        ('draft', "Borrador"),
        ('active', "Activa"),
        ('suspended', "Suspendida"),
        ('expired', "Expirada"),
        ('revoked', "Revocada"),
    ], default='draft', required=True, tracking=True)
    instance_ids = fields.One2many('dsi.license.instance', 'license_id', string="Instancias")
    instance_count = fields.Integer(compute='_compute_instance_count')
    active_instance_count = fields.Integer(compute='_compute_instance_count')
    log_ids = fields.One2many('dsi.license.log', 'license_id', string="Bitácora")
    token_features = fields.Char(
        string="Funciones del token", compute='_compute_token_features',
        help="Lo que abre el token de esta licencia en el cliente. Sale del producto y la edición.")
    sale_reference = fields.Char(string="Referencia comercial",
                                  help="Folio de la orden de venta o suscripción de origen (texto libre).")

    _key_uniq = models.Constraint('unique(key)', "Ya existe una licencia con esta clave.")
    _product_rfc_uniq = models.Constraint(
        'unique(product_id, rfc_authorized)',
        "Ya existe una licencia de este producto para este RFC.")

    @api.model
    def _normalizar_url_de_produccion(self, url):
        """https://host[:puerto], sin ruta: la producción es la dirección, no
        una página (https://obi-dsindigo.odoo.com/odoo queda como
        https://obi-dsindigo.odoo.com). Sin esquema se supone https."""
        url = (url or '').strip()
        if not url:
            return False
        if '://' not in url:
            url = f"https://{url}"
        parts = urlsplit(url)
        if parts.scheme not in ('http', 'https') or not parts.hostname:
            raise ValidationError(_("La URL de producción no es válida: %s", url))
        return f"{parts.scheme}://{trial.host_de(url)}"

    @api.model
    def _normalizar_prefijo(self, prefijo):
        """En minúsculas, sin el guion final: «Obi-Dsindigo-» es obi-dsindigo."""
        prefijo = (prefijo or '').strip().lower().rstrip('-')
        if not prefijo:
            return False
        if not re.fullmatch(r'[a-z0-9][a-z0-9-]*', prefijo):
            raise ValidationError(_(
                "El prefijo de staging solo lleva letras, números y guiones (el nombre del proyecto "
                "en Odoo.sh): %s", prefijo))
        return prefijo

    @api.model_create_multi
    def create(self, vals_list):
        for vals in vals_list:
            if 'production_url' in vals:
                vals['production_url'] = self._normalizar_url_de_produccion(vals['production_url'])
            if 'staging_prefix' in vals:
                vals['staging_prefix'] = self._normalizar_prefijo(vals['staging_prefix'])
        return super().create(vals_list)

    def _prefijo_de_staging(self):
        """El capturado o, si no hay, lo que va antes del primer punto de la
        URL de producción."""
        self.ensure_one()
        return self.staging_prefix or trial.host_de(self.production_url).split('.')[0]

    def _ambiente_de(self, base_url, is_production=True):
        """'production', 'staging' u 'other' para una base en `base_url`; False
        si la licencia no tiene URL de producción.

        Producción: la URL de producción o la dirección .odoo.com del proyecto
        (en Odoo.sh las dos llegan a la misma base), salvo que la base diga
        que está neutralizada (una copia que aún reporta esa dirección).
        Staging: la que empieza con el prefijo y un guion. Otra: lo demás."""
        self.ensure_one()
        produccion = trial.host_de(self.production_url)
        if not produccion:
            return False
        host = trial.host_de(base_url)
        prefijo = self._prefijo_de_staging()
        if host in (produccion, f"{prefijo}.odoo.com"):
            return 'production' if is_production else 'staging'
        if host.startswith(f"{prefijo}-"):
            return 'staging'
        return 'other'

    def _check_url(self, base_url, is_production=True):
        """Con URL de producción, la licencia solo se activa en la producción
        y en sus staging. Las bases que ya estaban activas en otra dirección
        siguen renovando; solo se rechaza activar."""
        self.ensure_one()
        if self._ambiente_de(base_url, is_production) == 'other':
            raise UserError(_(
                "Esta licencia es para %(produccion)s y sus staging (%(prefijo)s-…); la dirección "
                "%(url)s no es de ellas. Si cambió la dirección de producción, escríbenos a %(correo)s.",
                produccion=trial.host_de(self.production_url), prefijo=self._prefijo_de_staging(),
                url=trial.host_de(base_url) or base_url or '-', correo=CORREO_CONTRATACION))

    @api.model
    def _generate_key(self):
        while True:
            groups = ['DSI'] + [
                ''.join(secrets.choice(string.ascii_uppercase + string.digits) for _ in range(4))
                for _ in range(3)
            ]
            key = '-'.join(groups)
            if not self.search_count([('key', '=', key)]):
                return key

    @api.depends('product_id.code', 'product_id.features_basic', 'product_id.features_pro', 'edition')
    def _compute_token_features(self):
        for license in self:
            license.token_features = ', '.join(
                license.product_id._features_for(license.edition)) if license.product_id else False

    @api.onchange('product_id')
    def _onchange_product_id_versions(self):
        # El default '19.0' dejaría sin Odoo 20 (o 18) a una licencia vendida a
        # mano de un producto que sí lo soporta. Solo al crearla: en una que ya
        # existe, odoo_versions decide si sus bases renuevan (y en la Bóveda
        # supported_versions no es lo que se vende). Tampoco pisa lo que
        # escribió el operador: solo el default o lo que puso otro producto.
        # Las pruebas toman la versión de la base que la pide.
        if not self.product_id or self.license_type == 'trial' or self._origin.id:
            return
        actuales = (self.odoo_versions or '').strip()
        propuestas = {DEFAULT_ODOO_VERSIONS} | set(
            self.env['dsi.license.product'].with_context(active_test=False).search([])
            .mapped('supported_versions'))
        if not actuales or actuales in propuestas:
            self.odoo_versions = self.product_id.supported_versions

    @api.depends('instance_ids.state')
    def _compute_instance_count(self):
        for license in self:
            license.instance_count = len(license.instance_ids)
            license.active_instance_count = len(license.instance_ids.filtered(lambda i: i.state == 'active'))

    def action_activate(self):
        self.write({'state': 'active'})

    def action_suspend(self):
        self.write({'state': 'suspended'})

    def action_revoke(self):
        # Las instancias se quedan como están: el estado 'revoked' ya corta
        # /activate y /heartbeat (_check_usable). Si se liberaran, «Activar»
        # no devolvería el servicio, porque el heartbeat no renueva
        # instancias liberadas.
        self.write({'state': 'revoked'})

    def action_reset_to_draft(self):
        self.write({'state': 'draft'})

    def write(self, vals):
        if 'production_url' in vals:
            vals = dict(vals, production_url=self._normalizar_url_de_produccion(vals['production_url']))
        if 'staging_prefix' in vals:
            vals = dict(vals, staging_prefix=self._normalizar_prefijo(vals['staging_prefix']))
        res = super().write(vals)
        if 'date_end' in vals and 'state' not in vals:
            # Renovar extendiendo la fecha: una licencia que ya se marcó
            # 'expired' (primer heartbeat después de vencer) vuelve sola a
            # 'active'. Antes se quedaba vencida, y el cliente sin renovar,
            # hasta que alguien pulsara «Activar». Mismo «hoy» (UTC) que
            # _check_usable. Sin fecha = perpetua, también vigente.
            hoy = datetime.utcnow().date()
            vigentes = self.filtered(
                lambda l: l.state == 'expired' and (not l.date_end or l.date_end >= hoy))
            if vigentes:
                super(DsiLicense, vigentes).write({'state': 'active'})
                for license in vigentes:
                    license.message_post(body=_(
                        "Licencia reactivada al extender su vigencia (hasta %s).",
                        license.date_end or _("sin fecha de fin")))
        return res

    # -------------------------------------------------------------------
    # Lógica usada por los endpoints (controllers/main.py)
    # -------------------------------------------------------------------

    def _check_product(self, product_code):
        """Lanza UserError si la clave no es del producto que la pide. Sin
        product_code es la Bóveda: los clientes instalados antes de que hubiera
        más productos no lo mandan."""
        self.ensure_one()
        pedido = client_code(product_code) or CFDI_VAULT_CODE
        if self.product_id._client_code() != pedido:
            producto = self.env['dsi.license.product'].with_context(
                active_test=False)._search_client_code(pedido)
            raise UserError(_(
                "Esta clave es de «%(clave)s»; no sirve para «%(pedido)s».",
                clave=self.product_id.name, pedido=producto.name or pedido))

    def _check_usable(self, odoo_version):
        """Lanza UserError con un mensaje claro si la licencia no se puede usar ahora mismo."""
        self.ensure_one()
        if self.state != 'active':
            raise UserError(_("La licencia no está activa (estado: %s).", dict(self._fields['state'].selection).get(self.state)))
        # Comparación en UTC, no en la tz del usuario que dispara la llamada
        # (los endpoints corren con auth='none', sin usuario real detrás).
        if self.date_end and datetime.utcnow().date() > self.date_end:
            self.state = 'expired'
            raise UserError(_("La licencia expiró el %s.", self.date_end))
        # Normaliza sufijos de build como "19.0+e" (enterprise) o "19.0-20260101"
        # antes de comparar, de los dos lados.
        allowed_versions = [normalize_version(v) for v in split_csv(self.odoo_versions)]
        if allowed_versions and normalize_version(odoo_version) not in allowed_versions:
            raise UserError(_("Esta licencia no cubre la versión de Odoo %s.", odoo_version))

    def _check_cupo(self):
        """Lanza UserError si ya no cabe otra instancia activa."""
        self.ensure_one()
        active_count = len(self.instance_ids.filtered(lambda i: i.state == 'active'))
        if active_count >= self.max_instances:
            raise UserError(_(
                "Esta licencia ya tiene %(count)s instancias activas (cupo: %(max)s). "
                "Libera una instancia desde el portal antes de activar una nueva.",
                count=active_count, max=self.max_instances,
            ))

    def _find_or_create_instance(self, db_uuid, base_url, odoo_version, module_version, is_production):
        self.ensure_one()
        ahora = fields.Datetime.now()
        self._check_url(base_url, is_production)
        instance = self.instance_ids.filtered(lambda i: i.database_uuid == db_uuid)
        if self._ambiente_de(base_url, is_production) == 'production':
            self._reemplazar_produccion(db_uuid)
        if instance:
            if instance.state != 'active':
                # Reactivar una base liberada también ocupa cupo: antes se
                # podía activar A y B, liberar A, activar C y reactivar A.
                self._hacer_lugar(excepto=instance)
                self._check_cupo()
            instance.write({
                'base_url': base_url or instance.base_url,
                'odoo_version': odoo_version,
                'module_version': module_version,
                'is_production': is_production,
                'state': 'active',
                'released_by': False,
                'date_last_seen': ahora,
            })
            return instance
        self._hacer_lugar()
        self._check_cupo()
        return self.env['dsi.license.instance'].create({
            'license_id': self.id,
            'database_uuid': db_uuid,
            'base_url': base_url,
            'odoo_version': odoo_version,
            'module_version': module_version,
            'is_production': is_production,
            'state': 'active',
            'date_last_seen': ahora,
        })

    # -------------------------------------------------------------------
    # Staging que ya no existen: se liberan solos
    # -------------------------------------------------------------------

    def _reemplazar_produccion(self, db_uuid):
        """Una base se activa en producción: la producción anterior (otra
        base, otro UUID) que ya no contesta en su dirección se libera, y la
        nueva toma su lugar. Pasa al restaurar un respaldo o al cambiar de
        servidor: antes la base nueva ocupaba un segundo lugar o no cabía.

        La que sí contesta se queda: en una dirección hay una sola base, así
        que si contesta sigue siendo la producción. Por eso un staging que por
        error dice la dirección de producción (un cliente anterior a 19.0.0.2.1
        manda web.base.url) no la puede desplazar."""
        self.ensure_one()
        anteriores = self.instance_ids.filtered(
            lambda i: i.state == 'active' and i.environment == 'production' and i.database_uuid != db_uuid)
        if not anteriores:
            return
        ahora = fields.Datetime.now()
        modo_prueba = self._trial_test_mode()
        reemplazadas = self.env['dsi.license.instance']
        for instance in anteriores:
            vive = vida.contesta(instance.base_url, instance.database_uuid, modo_prueba=modo_prueba)
            instance.write({'date_last_ping': ahora, **({'date_last_seen': ahora} if vive else {})})
            if not vive:
                reemplazadas |= instance
        reemplazadas._release('auto', motivo=_("la reemplaza la base %s, que se activó en producción", db_uuid))

    def _hacer_lugar(self, excepto=None):
        """Antes de activar una base con el cupo lleno: los staging que no
        contestan ahora mismo se liberan, porque otra base llega a ocupar su
        lugar. En Odoo.sh, cada staging nuevo es una base nueva (otro UUID) y
        la build anterior deja de existir; sin esto, el staging nuevo no cabía
        hasta que alguien liberaba el viejo a mano."""
        self.ensure_one()
        activas = self.instance_ids.filtered(lambda i: i.state == 'active')
        if self.production_url and len(activas) >= self.max_instances:
            self._liberar_staging_sin_respuesta(inmediato=True, excepto=excepto)

    def _liberar_staging_sin_respuesta(self, inmediato=False, excepto=None):
        """Libera los staging de estas licencias que dejaron de contestar.
        La producción y las «Otra» nunca se tocan, ni las licencias sin URL
        de producción.

        - inmediato (al activar otra base con el cupo lleno): se pregunta a
          cada staging ahora y el que no contesta se libera.
        - si no (la revisión diaria): se pregunta a los que no han dado
          señales de vida en STAGING_CONSULTA_CADA, y se libera el que lleva
          más de PARAMETRO_DIAS_SIN_RESPUESTA días sin darlas.

        Devuelve las instancias liberadas."""
        Instance = self.env['dsi.license.instance']
        liberadas = Instance
        ahora = fields.Datetime.now()
        limite = ahora - timedelta(days=self._dias_sin_respuesta())
        modo_prueba = self._trial_test_mode()
        for license in self.filtered('production_url'):
            stagings = license.instance_ids.filtered(
                lambda i: i.state == 'active' and i.environment == 'staging' and i != excepto)
            for instance in stagings:
                if inmediato or instance._ultima_senal() < ahora - STAGING_CONSULTA_CADA:
                    vive = vida.contesta(instance.base_url, instance.database_uuid, modo_prueba=modo_prueba)
                    instance.write({'date_last_ping': ahora, **({'date_last_seen': ahora} if vive else {})})
                    if vive:
                        continue
                    if inmediato or instance._ultima_senal() < limite:
                        liberadas |= instance
        liberadas._release('auto')
        return liberadas

    @api.model
    def _dias_sin_respuesta(self):
        cp = self.env['ir.config_parameter'].sudo()
        valor = (cp.get_str(PARAMETRO_DIAS_SIN_RESPUESTA, '') if hasattr(cp, 'get_str')
                 else cp.get_param(PARAMETRO_DIAS_SIN_RESPUESTA))
        try:
            return max(1, int(valor)) if valor else STAGING_DIAS_SIN_RESPUESTA
        except ValueError:
            _logger.warning("El parámetro %s tiene «%s», que no es un número de días: se usan %s.",
                            PARAMETRO_DIAS_SIN_RESPUESTA, valor, STAGING_DIAS_SIN_RESPUESTA)
            return STAGING_DIAS_SIN_RESPUESTA

    @api.model
    def _cron_liberar_staging_sin_respuesta(self):
        """Revisión diaria. Una licencia que falla no detiene a las demás."""
        for license in self.search([('production_url', '!=', False)]):
            try:
                with self.env.cr.savepoint():
                    license._liberar_staging_sin_respuesta()
            except Exception:  # pylint: disable=broad-except
                _logger.exception("No se pudieron revisar los staging de la licencia %s", license.key)

    def _build_token_payload(self, instance=None):
        self.ensure_one()
        token_expires = datetime.utcnow().date() + timedelta(days=TOKEN_VALIDITY_DAYS)
        if self.date_end:
            # Nunca más allá de la licencia. Antes el token duraba 30 días
            # siempre, así que una licencia (o una prueba) de 7 días funcionaba
            # 30 más los de gracia.
            token_expires = min(token_expires, self.date_end)
        es_prueba = self.license_type == 'trial'
        payload = {
            'license_key': self.key,
            'rfc': self.rfc_authorized,
            'edition': self.edition,
            'license_type': self.license_type,
            # La Bóveda sigue con sus funciones fijas en código; los demás
            # productos, con las suyas (nunca 'vault' ni 'reconcile').
            'features': self.product_id._features_for(self.edition),
            # Como lo conoce el cliente: la Bóveda siempre es 'cfdi_vault',
            # aunque aquí esté dada de alta como 'I-BCDFI'.
            'product_code': self.product_id._client_code(),
            'license_end': self.date_end.isoformat() if self.date_end else None,
            'token_expires': token_expires.isoformat(),
            'grace_days': 0 if es_prueba else GRACE_DAYS,
            'nonce': uuid.uuid4().hex,
        }
        if instance:
            # Amarrado a la base; las pruebas, además, a su dirección. Las
            # pagadas no: en Odoo.sh cada build de staging cambia de URL.
            payload['db_uuid'] = instance.database_uuid
            if es_prueba:
                payload['base_url'] = instance.base_url
        return payload

    # -------------------------------------------------------------------
    # Prueba de autoservicio (/dsi/license/v1/trial)
    # -------------------------------------------------------------------

    @api.model
    def _trial_test_mode(self):
        """Solo para probar en local: acepta bases en http y en direcciones
        privadas. Nunca debe quedar activo en producción."""
        cp = self.env['ir.config_parameter'].sudo()
        valor = (cp.get_str('dsi_license_server.trial_test_mode', '')
                 if hasattr(cp, 'get_str') else cp.get_param('dsi_license_server.trial_test_mode'))
        if valor == '1':
            _logger.warning("dsi_license_server.trial_test_mode está activo: la prueba acepta bases "
                            "locales y sin https. Desactívalo fuera de pruebas.")
            return True
        return False

    @api.model
    def _start_trial(self, data):
        """Crea la licencia de prueba que pide una base. Devuelve (licencia,
        instancia). Lanza UserError si no procede: una prueba por RFC, por base
        y por dirección, y solo si la base contesta el reto desde su URL."""
        product = self.env['dsi.license.product']._search_client_code(
            data.get('product_code'), [('allow_trial', '=', True)])
        if not product:
            raise UserError(_("La prueba no está disponible para este producto."))
        odoo_version = str(data.get('odoo_version') or '')
        # La Bóveda no se valida: en producción tiene '19.0' y la piden
        # bases 18 y 20. Antes del reto, que es una llamada saliente.
        if not product.is_cfdi_vault and not product._supports_version(odoo_version):
            raise UserError(_(
                "La prueba de %(producto)s no está disponible para Odoo %(version)s.",
                producto=product.name, version=normalize_version(odoo_version) or odoo_version))
        rfc = str(data.get('rfc') or '').strip().upper()
        if not trial.RFC_RE.match(rfc):
            raise UserError(_("El RFC %s no es válido.", rfc))
        db_uuid = str(data.get('db_uuid') or '').strip()
        base_url = str(data.get('base_url') or '').strip()
        challenge_id = str(data.get('challenge_id') or '')
        challenge_secret = str(data.get('challenge_secret') or '')
        if not (db_uuid and challenge_id and challenge_secret):
            raise UserError(_("La solicitud de prueba está incompleta."))
        modo_prueba = self._trial_test_mode()
        host = trial.validar_direccion(base_url, modo_prueba=modo_prueba)

        if self.search_count([('product_id', '=', product.id), ('rfc_authorized', '=ilike', rfc)]):
            raise UserError(_(
                "El RFC %(rfc)s ya usó su prueba o ya tiene una licencia de este producto. "
                "Escríbenos a %(correo)s para contratarla.", rfc=rfc, correo=CORREO_CONTRATACION))
        if self.env['dsi.license.instance'].search_count([
                ('license_id.product_id', '=', product.id), ('database_uuid', '=', db_uuid)]):
            raise UserError(_("Esta base de datos ya usó su prueba o ya tiene una licencia."))
        pruebas = self.search([('product_id', '=', product.id), ('license_type', '=', 'trial')])
        if any(trial.host_de(i.base_url) == host for i in pruebas.instance_ids):
            raise UserError(_("La dirección %s ya usó su prueba.", host))

        trial.verificar_reto(base_url, challenge_id, challenge_secret, modo_prueba=modo_prueba)

        hoy = datetime.utcnow().date()
        license = self.create({
            'partner_id': self._trial_partner(rfc, data.get('company_name')).id,
            'product_id': product.id,
            'edition': product.trial_edition or 'pro',
            'license_type': 'trial',
            'rfc_authorized': rfc,
            'date_start': hoy,
            'date_end': hoy + timedelta(days=product.trial_days),
            'max_instances': 1,
            'odoo_versions': normalize_version(odoo_version),
            'state': 'active',
            'sale_reference': _("Prueba pedida desde %s", base_url),
        })
        instance = license._find_or_create_instance(
            db_uuid=db_uuid, base_url=base_url, odoo_version=odoo_version,
            module_version=data.get('module_version'), is_production=True)
        license.message_post(body=_(
            "Prueba de %(dias)s días pedida desde %(url)s; la dirección se comprobó con el reto.",
            dias=product.trial_days, url=base_url))
        return license, instance

    @api.model
    def _trial_partner(self, rfc, company_name):
        """El contacto de quien pide la prueba: el que ya tenga ese RFC o uno
        nuevo con el nombre de su empresa."""
        Partner = self.env['res.partner']
        partner = Partner.search([('vat', '=ilike', rfc)], limit=1)
        if partner:
            return partner
        valores = {
            'name': str(company_name or '').strip()[:128] or rfc,
            'is_company': True,
            'country_id': self.env.ref('base.mx').id,
        }
        try:
            with self.env.cr.savepoint():
                return Partner.create({**valores, 'vat': rfc})
        except ValidationError:
            # Si la validación de RFC de Odoo no lo acepta, se crea sin él: el
            # RFC queda de todos modos en la licencia.
            return Partner.create(valores)

    def _check_trial_activation(self, db_uuid, base_url):
        """Una prueba solo se reactiva en la misma base y la misma dirección
        que la pidió; no se puede llevar a otra con /activate."""
        self.ensure_one()
        if self.license_type != 'trial':
            return
        instancia = self.instance_ids.filtered(lambda i: i.database_uuid == db_uuid)
        if not instancia or trial.host_de(instancia.base_url) != trial.host_de(base_url):
            raise UserError(_("Esta licencia de prueba solo se puede usar en la base que la pidió."))

    def action_convert_to_subscription(self):
        """Al contratar: la misma licencia (misma clave) pasa a suscripción. El
        cliente recibe el token nuevo en su siguiente renovación diaria, o al
        momento si pulsa Activar; no tiene que capturar nada."""
        hoy = fields.Date.context_today(self)
        for license in self.filtered(lambda l: l.license_type == 'trial'):
            license.write({
                'license_type': 'subscription',
                'date_end': max(license.date_end or hoy, hoy) + timedelta(days=365),
                'max_instances': 2,
                'state': 'active',
            })
            license.message_post(body=_("Prueba convertida en suscripción."))
