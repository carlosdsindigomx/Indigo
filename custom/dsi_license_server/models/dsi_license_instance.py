from odoo import _, api, fields, models



class DsiLicenseInstance(models.Model):
    _name = 'dsi.license.instance'
    _description = "Instancia activada de una licencia"
    _order = 'date_last_heartbeat desc'

    license_id = fields.Many2one('dsi.license', required=True, ondelete='cascade', index=True)
    database_uuid = fields.Char(string="UUID de la base", required=True)
    base_url = fields.Char()
    odoo_version = fields.Char()
    module_version = fields.Char()
    ip_address = fields.Char()
    date_first_activation = fields.Datetime(default=fields.Datetime.now, required=True)
    date_last_heartbeat = fields.Datetime()
    # Lo que dice la base. Hasta la versión del cliente que manda si la base
    # está neutralizada, siempre llegaba True.
    is_production = fields.Boolean(
        default=True,
        help="Lo que reporta la base: falso si Odoo la neutralizó (staging, copias de prueba). Los "
             "clientes anteriores siempre reportan verdadero.")
    environment = fields.Selection([
        ('production', "Producción"),
        ('staging', "Staging"),
        ('other', "Otra"),
    ], string="Ambiente", compute='_compute_environment', store=True,
        help="Sale de la URL de producción y el prefijo de staging de la licencia. Producción: esa "
             "dirección o la .odoo.com del proyecto (y la base no está neutralizada). Staging: una "
             "dirección que empieza con el prefijo y un guion, como "
             "obi-dsindigo-staging-42709495.dev.odoo.com; incluye las ramas de desarrollo. Otra: "
             "cualquier otra dirección; ya no se puede activar ahí y nunca se libera sola. Vacío si "
             "la licencia no tiene URL de producción.")
    date_last_seen = fields.Datetime(
        string="Última señal de vida", readonly=True,
        help="La última vez que la base se activó, mandó su heartbeat o contestó cuando el "
             "servidor le preguntó si seguía viva.")
    date_last_ping = fields.Datetime(
        string="Última comprobación", readonly=True,
        help="La última vez que el servidor le preguntó a la base si seguía viva.")
    state = fields.Selection([
        ('active', "Activa"),
        ('inactive', "Inactiva"),
    ], default='active', required=True)
    released_by = fields.Selection([
        ('client', "La propia base"),
        ('operator', "Operador"),
        ('auto', "Automático"),
    ], string="Liberada por", readonly=True,
        help="Operador: la base deja de renovar hasta que se reactive aquí o desde su ventana de "
             "licencia. La propia base (botón «Desactivar»): esa base ya no renueva; si otra "
             "empresa de la misma base sigue usando la licencia, vuelve a ocupar el lugar "
             "mientras quepa en el cupo. Automático: un staging que dejó de contestar; si vuelve "
             "a dar señales de vida, recupera su lugar mientras quepa en el cupo.")

    _license_uuid_uniq = models.Constraint(
        'unique(license_id, database_uuid)',
        "Esta base ya está registrada como instancia de esta licencia.")

    @api.depends('base_url', 'is_production', 'license_id.production_url', 'license_id.staging_prefix')
    def _compute_environment(self):
        for instance in self:
            instance.environment = instance.license_id._ambiente_de(instance.base_url, instance.is_production)

    def _ultima_senal(self):
        """La última señal de vida conocida. Las instancias de antes de que
        existiera date_last_seen cuentan su último heartbeat o su activación."""
        self.ensure_one()
        return max(filter(None, [self.date_last_seen, self.date_last_heartbeat, self.date_first_activation]))

    def action_release(self):
        """Botón «Liberar» del operador: la base deja de renovar y su lugar
        queda libre para otra."""
        self._release('operator')

    def _release(self, released_by, motivo=None):
        """`motivo` (solo para las automáticas): por qué, además de que no
        contesta; por omisión, que otra base necesita su lugar o que lleva
        días sin contestar."""
        # Solo las activas: una que ya estaba liberada conserva quién lo hizo
        # (si la base pulsa «Desactivar» después de que el operador la
        # liberó, sigue sin renovar).
        activas = self.filtered(lambda i: i.state == 'active')
        activas.write({'state': 'inactive', 'released_by': released_by})
        ambientes = dict(self._fields['environment'].selection)
        for instance in activas:
            if released_by == 'operator':
                instance.license_id.message_post(body=_(
                    "Base %(uuid)s (%(url)s) liberada: deja de renovar.",
                    uuid=instance.database_uuid, url=instance.base_url or '-'))
            elif released_by == 'auto':
                instance.license_id.message_post(body=_(
                    "%(ambiente)s %(url)s (base %(uuid)s) liberada automáticamente: no contesta "
                    "(%(motivo)s) y su última señal de vida fue el %(fecha)s. Si vuelve a contestar, "
                    "recupera su lugar mientras quepa en el cupo.",
                    ambiente=ambientes.get(instance.environment) or _("Base"),
                    url=instance.base_url or '-', uuid=instance.database_uuid,
                    motivo=motivo or _("otra base necesitaba su lugar o lleva días sin contestar"),
                    fecha=fields.Datetime.to_string(instance._ultima_senal())))

    def action_reactivate(self):
        """Deshace «Liberar» desde el servidor, si cabe en el cupo. La base
        vuelve a renovar en su siguiente heartbeat."""
        for instance in self.filtered(lambda i: i.state != 'active'):
            instance.license_id._check_cupo()
            instance.write({'state': 'active', 'released_by': False})
            instance.license_id.message_post(body=_(
                "Base %(uuid)s (%(url)s) reactivada desde el servidor.",
                uuid=instance.database_uuid, url=instance.base_url or '-'))
