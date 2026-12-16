"""El periodo de la Bóveda: desde cuándo tiene los CFDI de una empresa (0.6.1).

«Facturas sin CFDI» (el submenú y su tipo en «Por revisar») cuenta solo las
facturas del periodo de la Bóveda. Una factura de antes no tiene su CFDI
porque la Bóveda nunca lo trajo, no porque falte: con años de facturas en Odoo
y la descarga del SAT desde hace dos meses, 0.5.0 y 0.6.0 llenaban «Por
revisar» con casi todo el histórico.

El inicio va por empresa y por lado (emitidas y recibidas) y sale de lo
primero que haya:

1. el parámetro opcional PARAMETRO_PERIODO (AAAA-MM-DD), para todas las
   empresas y los dos lados: para revisar desde antes, o en una empresa que
   importa sus CFDI a mano;
2. la descarga del SAT (_inicio_de_la_descarga, que llena
   dsi_cfdi_sat_sync): el «Traer desde» más antiguo de sus programaciones
   activas de ese lado;
3. el comprobante más antiguo de ese lado en la Bóveda.

Sin ninguno, la Bóveda no tiene nada de ese lado y ninguna factura de ese lado
cuenta. Lo demás de la Bóveda no lo usa: las otras listas parten de los CFDI
que ya tiene, así que ya respetan el periodo.

Se lee cada vez (no se guarda): al cambiar la descarga del SAT se programa la
revisión de discrepancias, y la revisión diaria recoge lo demás (el parámetro,
un CFDI más antiguo). Lo que entra al periodo se crea y lo que sale se
resuelve con ese motivo (listas_del_menu.py).
"""
import logging

from odoo import api, fields, models

from odoo.addons.dsi_license_client.models.dsi_license_client_state import _param

_logger = logging.getLogger(__name__)

# Opcional, AAAA-MM-DD: el inicio del periodo para todas las empresas y los
# dos lados, en lugar del de la descarga del SAT o del CFDI más antiguo.
PARAMETRO_PERIODO = 'dsi_cfdi_vault.facturas_sin_cfdi_desde'

# Los lados de una factura (account.move.dsi_cfdi_direction) y de un CFDI
# (cfdi.document.direction), que se llaman igual.
LADOS = ('issued', 'received')


class CfdiDocument(models.Model):
    _inherit = 'cfdi.document'

    @api.model
    def _periodo_de_la_boveda(self, empresas):
        """{(id de empresa, lado): fecha de inicio, o None si la Bóveda no
        tiene nada de ese lado} de las `empresas`. Lee con sudo: solo son
        fechas, y la factura la puede filtrar quien no ve la Bóveda."""
        claves = [(empresa.id, lado) for empresa in empresas for lado in LADOS]
        desde = self._inicio_por_parametro()
        if desde:
            return dict.fromkeys(claves, desde)
        periodo = dict.fromkeys(claves)
        for clave, fecha in self._inicio_de_la_descarga(empresas).items():
            if clave in periodo:
                periodo[clave] = fecha
        sin_descarga = {clave for clave, fecha in periodo.items() if not fecha}
        if sin_descarga:
            for clave, fecha in self._comprobante_mas_antiguo(empresas).items():
                if clave in sin_descarga:
                    periodo[clave] = fecha
        return periodo

    @api.model
    def _inicio_por_parametro(self):
        """La fecha de PARAMETRO_PERIODO, o None si no hay. Un valor que no es
        fecha se ignora con un aviso en el log: el periodo sale entonces de la
        descarga o de los CFDI, que es lo de siempre."""
        valor = (_param(self.env, PARAMETRO_PERIODO) or '').strip()
        if not valor:
            return None
        try:
            return fields.Date.to_date(valor)
        except ValueError:
            _logger.warning(
                "El parámetro %s tiene «%s», que no es una fecha (AAAA-MM-DD): se ignora y el periodo de la "
                "Bóveda sale de la descarga del SAT o de sus CFDI.", PARAMETRO_PERIODO, valor)
            return None

    @api.model
    def _inicio_de_la_descarga(self, empresas):
        """{(id de empresa, lado): fecha} desde la que la descarga del SAT
        trae los CFDI de ese lado. Aquí no hay descarga: la agrega
        dsi_cfdi_sat_sync."""
        return {}

    @api.model
    def _comprobante_mas_antiguo(self, empresas):
        """{(id de empresa, lado): fecha} del CFDI más antiguo de ese lado en
        la Bóveda. Los archivados no cuentan."""
        grupos = self.sudo().with_context(active_test=True)._read_group(
            [('company_id', 'in', empresas.ids), ('invoice_date', '!=', False)],
            ['company_id', 'direction'], ['invoice_date:min'])
        return {(empresa.id, lado): fecha for empresa, lado, fecha in grupos}


class AccountMove(models.Model):
    _inherit = 'account.move'

    dsi_en_periodo_boveda = fields.Boolean(
        string="En el periodo de la Bóveda", compute='_compute_dsi_en_periodo_boveda',
        search='_search_dsi_en_periodo_boveda',
        help="La fecha de la factura es del periodo en que la Bóveda tiene los CFDI de su empresa y de "
             "su lado (emitidas o recibidas): desde el «Traer desde» de la descarga del SAT o, sin "
             "descarga, desde el CFDI más antiguo de la Bóveda; o desde el parámetro "
             "dsi_cfdi_vault.facturas_sin_cfdi_desde, si se fijó. «Facturas sin CFDI» cuenta solo "
             "estas.")

    @api.depends('invoice_date', 'company_id', 'move_type')
    def _compute_dsi_en_periodo_boveda(self):
        periodo = self.env['cfdi.document']._periodo_de_la_boveda(self.company_id)
        for move in self:
            inicio = periodo.get((move.company_id.id, move.dsi_cfdi_direction))
            move.dsi_en_periodo_boveda = bool(inicio and move.invoice_date and move.invoice_date >= inicio)

    def _search_dsi_en_periodo_boveda(self, operator, value):
        """Una rama por empresa y lado con periodo: la fecha de la factura
        desde su inicio. Odoo 19 y 20 llaman con «in» y «not in»; Odoo 18,
        con «=» y «!=». Lo de fuera va por exclusión, no negando la fecha:
        negada, una factura sin fecha no saldría en ningún lado."""
        if operator in ('=', '!='):
            valores, negar = {bool(value)}, operator == '!='
        elif operator in ('in', 'not in'):
            valores, negar = {bool(v) for v in value}, operator == 'not in'
        else:
            raise NotImplementedError(f"Operador no soportado para dsi_en_periodo_boveda: {operator}")
        dentro, fuera = True in valores, False in valores
        if negar:
            dentro, fuera = not dentro, not fuera
        if dentro and fuera:
            return [('id', '!=', False)]
        if not (dentro or fuera):
            return [('id', '=', False)]

        empresas = self.env['res.company'].sudo().with_context(active_test=False).search([])
        ramas = [
            ['&', '&', ('company_id', '=', empresa_id), ('dsi_cfdi_direction', '=', lado),
             ('invoice_date', '>=', fecha)]
            for (empresa_id, lado), fecha in self.env['cfdi.document']._periodo_de_la_boveda(empresas).items()
            if fecha
        ]
        if not ramas:
            en_el_periodo = [('id', '=', False)]
        else:
            en_el_periodo = ['|'] * (len(ramas) - 1) + [hoja for rama in ramas for hoja in rama]
        if dentro:
            return en_el_periodo
        return [('id', 'not in', self.sudo()._search(en_el_periodo))]
