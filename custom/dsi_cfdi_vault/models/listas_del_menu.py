"""Las listas del menú Discrepancias, también en «Por revisar».

Hasta 0.4.x, «Por revisar» solo guardaba las discrepancias de estado (estatus
SAT, 69-B, avisos al convertir, REP de facturas fuera de Odoo y compras PPD
sin REP), y los demás submenús eran listas en vivo: lo que salía en «CFDI sin
factura» o en «Facturas sin CFDI» no quedaba en ningún registro, no se podía
marcar como revisado y no tenía historial.

Desde 0.5.0 cada renglón de cada submenú es un registro de «Por revisar», con
el tipo de su submenú: «Por revisar» es la vista general, agrupada por tipo en
el orden del menú, y cada submenú, una parte de ella. Las listas que ya eran
registros siguen igual («Proveedores en lista 69-B» es riesgo_69b, «Pagos (REP)
de facturas fuera de Odoo» es rep_sin_factura, ya sin fecha de corte, y
«Compras PPD pagadas sin REP» es ppd_sin_rep); aquí van las otras seis, cada
una con el mismo dominio que la acción de su submenú (LISTAS; una prueba los
compara). «Facturas sin CFDI» cuenta solo las publicadas y, desde 0.6.1, solo
las del periodo de la Bóveda (periodo_boveda.py): son los dos filtros con que
abre su submenú. Un borrador todavía no lleva CFDI, y una factura de antes de
que la Bóveda tuviera los CFDI de su lado no tiene por qué estar en ella.

Un mismo documento puede salir en más de un tipo, igual que en los submenús:
un CFDI de nómina sin póliza es también un CFDI sin factura, y un CFDI
cancelado con su factura publicada tiene además su discrepancia de estatus.

Se mantienen al día solos: al crear o cambiar un CFDI, una factura o un
renglón de pago (CAMPOS_*), se anotan sus ids y al confirmar la transacción
(precommit) se revisan una sola vez, como la liga de los REP con sus pagos
(rep_pagos.py). Lo que se escape lo recoge la revisión diaria, que revisa cada
lista completa. Lo que sale de una lista se resuelve solo; lo que vuelve, se
reabre.
"""
import logging
from collections import namedtuple

from odoo import api, models, tools
from odoo.tools import split_every

from .cfdi_document import ERRORES_DE_CONCURRENCIA
from .cfdi_inconsistency import _clave_del_hallazgo
from .rep_pagos import ESTADOS_PENDIENTES

_logger = logging.getLogger(__name__)

# modelo: el de la lista; campo: el del registro que lo apunta (y el alcance
# al sincronizar); dominio: el de la acción del submenú, tal cual; accion: esa
# acción (la prueba compara los dominios); filtro: lo que se agrega al dominio
# (el filtro con que abre el submenú); hallazgo: el método de la fotografía.
Lista = namedtuple('Lista', 'modelo campo dominio accion filtro hallazgo')

# El filtro de «Facturas sin CFDI» con el periodo de la Bóveda (0.6.1).
EN_EL_PERIODO = ('dsi_en_periodo_boveda', '=', True)

LISTAS = {
    'cfdi_sin_factura': Lista(
        'cfdi.document', 'cfdi_document_id',
        [('move_id', '=', False), ('match_method', '!=', 'rep_pagos')],
        'dsi_cfdi_vault.action_cfdi_document_no_move', [], '_hallazgo_cfdi_sin_factura'),
    'factura_sin_cfdi': Lista(
        'account.move', 'move_id',
        [('cfdi_document_ids', '=', False), ('move_type', '!=', 'entry'), ('state', '!=', 'cancel')],
        'dsi_cfdi_vault.action_move_no_cfdi_document', [('state', '=', 'posted'), EN_EL_PERIODO],
        '_hallazgo_factura_sin_cfdi'),
    'cfdi_cancelado_contabilizado': Lista(
        'cfdi.document', 'cfdi_document_id',
        [('is_discrepancy', '=', True)],
        'dsi_cfdi_vault.action_cfdi_document_discrepancy', [], '_hallazgo_cfdi_cancelado_contabilizado'),
    'rep_sin_asiento': Lista(
        'cfdi.document', 'cfdi_document_id',
        [('move_type', '=', 'P'), ('sat_status', '!=', 'canceled'), '|', ('move_id', '=', False),
         ('move_id.move_type', '!=', 'entry'),
         ('dsi_payment_line_ids', 'not any', [('payment_link_state', 'in', ('linked', 'manual'))])],
        'dsi_cfdi_vault.action_cfdi_document_payment_no_move', [], '_hallazgo_rep_sin_asiento'),
    'rep_por_relacionar': Lista(
        'dsi.cfdi.payment.line', 'payment_line_id',
        [('direction', '=', 'received'), ('payment_link_state', 'in', ESTADOS_PENDIENTES),
         ('payment_doc_id.sat_status', '!=', 'canceled'), ('payment_doc_id.active', '=', True)],
        'dsi_cfdi_vault.action_dsi_cfdi_payment_line_por_ligar', [], '_hallazgo_rep_por_relacionar'),
    'nomina_sin_poliza': Lista(
        'cfdi.document', 'cfdi_document_id',
        [('move_type', '=', 'N'), ('sat_status', '!=', 'canceled'), '|', '|', ('move_id', '=', False),
         ('move_id.state', '=', 'cancel'), ('move_id.move_type', '!=', 'entry')],
        'dsi_cfdi_vault.action_cfdi_document_payroll_no_move', [], '_hallazgo_nomina_sin_poliza'),
}

# Lo que, al escribirse, puede meter o sacar un documento de alguna lista.
CAMPOS_DEL_CFDI = {'move_id', 'match_method', 'sat_status', 'active', 'move_type', 'company_id', 'direction'}
CAMPOS_DE_LA_FACTURA = {'state', 'move_type'}
CAMPOS_DE_LA_LINEA = {'payment_link_state', 'invoice_id'}

# La cola del precommit: ids que cambiaron en la transacción, por modelo.
COLA_DE_LISTAS = 'dsi_cfdi_vault.listas_del_menu'

# Lo que se reescribe en un registro que sigue en su lista (_sincronizar,
# en_sitio): la fotografía de ahora, sin cambiar su estado ni su historial.
FOTOGRAFIA = ('vault_value', 'odoo_value', 'observation')


class CfdiInconsistency(models.Model):
    _inherit = 'dsi.cfdi.inconsistency'

    # -------------------------------------------------------------------
    # Sincronizar una lista
    # -------------------------------------------------------------------

    @api.model
    def _sincronizar_lista(self, kind, ids, source):
        """Deja los registros de `kind` como dice su lista: uno por renglón.
        Con `ids` (del modelo de la lista) revisa solo esos documentos; con
        None, la lista completa, y lo que ya no está en ella se resuelve."""
        lista = LISTAS[kind]
        # Los archivados no están en ninguna lista, como en los submenús.
        Modelo = self.env[lista.modelo].sudo().with_context(active_test=True)
        dominio = lista.dominio + lista.filtro
        if ids is None:
            renglones, alcance = Modelo.search(dominio), []
        else:
            ids = list(ids)
            renglones, alcance = Modelo.search([('id', 'in', ids)] + dominio), [(lista.campo, 'in', ids)]
        if EN_EL_PERIODO in lista.filtro:
            self._resolver_fuera_del_periodo(kind, alcance, source)
        hallazgos = self._hallazgos_de_lista(kind, renglones)
        return self._sincronizar(kind, alcance, hallazgos, source, en_sitio=FOTOGRAFIA)

    @api.model
    def _fuera_del_periodo(self, kind, registros):
        """Los `registros` de `kind` cuyo renglón sigue en la lista salvo por
        el periodo de la Bóveda: la factura sigue publicada y sin CFDI, pero
        su fecha ya no es del periodo."""
        lista = LISTAS[kind]
        sin_periodo = [hoja for hoja in lista.filtro if hoja != EN_EL_PERIODO]
        fuera = self.env[lista.modelo].sudo().search(
            [('id', 'in', registros[lista.campo].ids)] + lista.dominio + sin_periodo
            + [('dsi_en_periodo_boveda', '=', False)])
        ids = set(fuera.ids)
        return registros.filtered(lambda r: r[lista.campo].id in ids)

    @api.model
    def _resolver_fuera_del_periodo(self, kind, alcance, source):
        """Antes de sincronizar: lo pendiente o revisado del alcance que sale
        de la lista solo porque se movió el inicio del periodo se resuelve con
        ese motivo, y no con «Ya no aparece», que haría pensar que llegó su
        CFDI. Si el periodo vuelve a incluirlo, _sincronizar lo reabre."""
        registros = self.sudo().search(
            [('kind', '=', kind), ('state', 'in', ('open', 'reviewed'))] + list(alcance))
        if not registros:
            return
        etiqueta = dict(self._fields['source'].selection).get(source, source)
        self._fuera_del_periodo(kind, registros)._resolver_solas(source, motivo=self.env._(
            "Quedó fuera del periodo de la Bóveda (%s): la Bóveda no tiene los CFDI de esa fecha, así que "
            "no se espera el suyo.", etiqueta))

    @api.model
    def _borrar_fuera_del_periodo(self):
        """Para la actualización a 0.6.1 (migrations/0.6.1): borra los
        registros de las listas con periodo que quedaron fuera de él y que
        nadie tocó (pendientes y sin mensajes). Con 0.5.0 y 0.6.0 entraban
        todas las facturas sin CFDI del histórico, decenas de miles en una
        base con años de facturas, y resolverlos uno por uno, con su mensaje,
        no cabe en la revisión diaria. Los revisados o con mensajes se quedan:
        la siguiente revisión los resuelve con su motivo. Devuelve cuántos
        borró."""
        borrados = 0
        for kind, lista in LISTAS.items():
            if EN_EL_PERIODO not in lista.filtro:
                continue
            intactos = self.sudo().search([
                ('kind', '=', kind), ('state', '=', 'open'), ('message_ids', '=', False)])
            sobran = self._fuera_del_periodo(kind, intactos)
            for lote in split_every(1000, sobran.ids):
                self.sudo().browse(lote).unlink()
            borrados += len(sobran)
            _logger.info("Por revisar: %s registros «%s» fuera del periodo de la Bóveda borrados.",
                         len(sobran), kind)
        return borrados

    @api.model
    def _hallazgos_de_lista(self, kind, renglones):
        """La fotografía de cada renglón, en el idioma de su empresa: la
        revisión diaria y un gancho la escriben igual, y en_sitio no la
        reescribe por cambiar de usuario."""
        construir = getattr(self, LISTAS[kind].hallazgo)
        entornos, contrapartes = {}, {}
        hallazgos = []
        for renglon in renglones:
            empresa = renglon.company_id
            if empresa not in entornos:
                entornos[empresa] = self.with_context(
                    lang=tools.get_lang(self.env, empresa.partner_id.lang).code).env
            valores = construir(renglon, entornos[empresa], contrapartes)
            hallazgos.append(dict(valores, company_id=empresa.id))
        return hallazgos

    # -------------------------------------------------------------------
    # La fotografía de cada lista
    # -------------------------------------------------------------------

    @api.model
    def _datos_del_cfdi(self, doc, env):
        """Lo que todas las fotografías de un CFDI dicen de él."""
        tipos = dict(doc._fields['move_type']._description_selection(env))
        direcciones = dict(doc._fields['direction']._description_selection(env))
        importe = (tools.format_amount(env, doc.amount_total, doc.currency_id)
                   if doc.amount_total and doc.currency_id else False)
        return {
            'descripcion': " · ".join(filter(None, [
                tipos.get(doc.move_type), direcciones.get(doc.direction), importe])),
            'contraparte': doc.counterpart_name or env._("(sin nombre)"),
            'fecha': tools.format_date(env, doc.invoice_date) if doc.invoice_date else env._("(sin fecha)"),
        }

    @api.model
    def _descripcion_del_asiento(self, asiento, env):
        estados = dict(asiento._fields['state']._description_selection(env))
        return env._("%(asiento)s (%(estado)s)", asiento=asiento.display_name, estado=estados.get(asiento.state))

    @api.model
    def _hallazgo_de_cfdi(self, kind, doc, env, contrapartes):
        """Lo común de los registros de una lista de CFDI."""
        return {
            'dedupe_key': _clave_del_hallazgo(kind, cfdi=doc),
            'fingerprint': '-',
            'cfdi_document_id': doc.id,
            'partner_id': self._contraparte_del_rep(doc, contrapartes).id,
            'uuid': doc.uuid,
        }

    @api.model
    def _hallazgo_cfdi_sin_factura(self, doc, env, contrapartes):
        datos = self._datos_del_cfdi(doc, env)
        observacion = env._(
            "El CFDI de %(contraparte)s del %(fecha)s no está vinculado a ninguna factura ni asiento de "
            "Odoo. Al convertirlo en factura o vincularlo, esto se resuelve solo.", **datos)
        if doc.sat_status == 'canceled':
            observacion += " " + env._(
                "Está cancelado en el SAT: si no hay nada que registrar, márcalo como revisado.")
        return dict(
            self._hallazgo_de_cfdi('cfdi_sin_factura', doc, env, contrapartes),
            vault_value=datos['descripcion'],
            odoo_value=env._("Sin factura"),
            observation=observacion,
        )

    @api.model
    def _hallazgo_factura_sin_cfdi(self, factura, env, contrapartes):
        tipos = dict(factura._fields['move_type']._description_selection(env))
        valores = {
            'factura': factura.display_name,
            'contacto': factura.commercial_partner_id.display_name or env._("(sin contacto)"),
            'uuid': factura.l10n_mx_edi_cfdi_uuid,
        }
        if factura.l10n_mx_edi_cfdi_uuid:
            observacion = env._(
                "La factura %(factura)s de %(contacto)s lleva el folio fiscal %(uuid)s, pero ese CFDI no "
                "está en la Bóveda. Impórtalo o descárgalo del SAT; al vincularse, esto se resuelve solo.",
                **valores)
        else:
            observacion = env._(
                "La factura %(factura)s de %(contacto)s no tiene CFDI en la Bóveda ni folio fiscal en Odoo. "
                "Importa o descarga su CFDI y vincúlalo, y esto se resuelve solo; si no lleva CFDI (un "
                "proveedor extranjero, por ejemplo), márcala como revisada.", **valores)
        return {
            'dedupe_key': _clave_del_hallazgo('factura_sin_cfdi', factura=factura),
            'fingerprint': '-',
            'move_id': factura.id,
            'partner_id': factura.commercial_partner_id.id,
            'uuid': factura.l10n_mx_edi_cfdi_uuid or False,
            'vault_value': env._("Sin CFDI en la Bóveda"),
            'odoo_value': " · ".join(filter(None, [
                tipos.get(factura.move_type),
                tools.format_amount(env, factura.amount_total, factura.currency_id)])),
            'observation': observacion,
        }

    @api.model
    def _hallazgo_cfdi_cancelado_contabilizado(self, doc, env, contrapartes):
        """La clave lleva la factura: si el CFDI pasa a otra, es otro registro
        y el de la anterior se resuelve."""
        datos = self._datos_del_cfdi(doc, env)
        asiento = self._descripcion_del_asiento(doc.move_id, env)
        return dict(
            self._hallazgo_de_cfdi('cfdi_cancelado_contabilizado', doc, env, contrapartes),
            dedupe_key=_clave_del_hallazgo('cfdi_cancelado_contabilizado', cfdi=doc, factura=doc.move_id),
            move_id=doc.move_id.id,
            vault_value=env._("Cancelado en el SAT"),
            odoo_value=asiento,
            observation=env._(
                "El CFDI de %(contraparte)s del %(fecha)s está cancelado en el SAT y sigue vinculado a "
                "%(asiento)s. Si la operación se canceló, cancela o revierte el asiento y márcalo como "
                "revisado; si el CFDI no le corresponde, desvincúlalo y esto se resuelve solo.",
                asiento=asiento, **datos),
        )

    @api.model
    def _hallazgo_rep_sin_asiento(self, doc, env, contrapartes):
        datos = self._datos_del_cfdi(doc, env)
        if doc.move_id:
            en_odoo = env._("Vinculado a %(asiento)s, que no es un asiento de pago",
                            asiento=doc.move_id.display_name)
        else:
            en_odoo = env._("Sin asiento de pago")
        return dict(
            self._hallazgo_de_cfdi('rep_sin_asiento', doc, env, contrapartes),
            vault_value=datos['descripcion'],
            odoo_value=en_odoo,
            observation=env._(
                "El pago (REP) de %(contraparte)s del %(fecha)s no está vinculado al asiento de su pago "
                "ni tiene sus documentos relacionados ligados a un pago de Odoo. Al ligarlos con su pago "
                "(o vincular el asiento del pago), esto se resuelve solo.", **datos),
        )

    @api.model
    def _hallazgo_rep_por_relacionar(self, linea, env, contrapartes):
        """La huella es el estado de la liga: si pasa, por ejemplo, de «Por
        elegir» a «Importe distinto», es otro registro y queda el historial."""
        pago = linea.payment_doc_id
        estados = dict(linea._fields['payment_link_state']._description_selection(env))
        pagado = (tools.format_amount(env, linea.imp_pagado, linea.currency_id) if linea.currency_id
                  else f"{linea.imp_pagado:,.2f} {linea.moneda_dr or ''}".strip())
        observacion = env._(
            "El pago (REP) %(rep)s del %(fecha)s abona %(pagado)s a la factura con folio fiscal %(uuid)s y "
            "no está ligado a su pago de Odoo: %(estado)s.",
            rep=pago.uuid, fecha=tools.format_date(env, pago.invoice_date) if pago.invoice_date else "-",
            pagado=pagado, uuid=linea.id_documento, estado=estados.get(linea.payment_link_state))
        if linea.payment_link_note:
            observacion += " " + linea.payment_link_note
        observacion += " " + env._("Al ligarlo con su pago, esto se resuelve solo.")
        return {
            'dedupe_key': _clave_del_hallazgo('rep_por_relacionar', cfdi=pago, linea=linea.id),
            'fingerprint': linea.payment_link_state,
            'cfdi_document_id': pago.id,
            'payment_line_id': linea.id,
            'partner_id': self._contraparte_del_rep(pago, contrapartes).id,
            'uuid': linea.id_documento,
            'vault_value': pagado,
            'odoo_value': estados.get(linea.payment_link_state),
            'observation': observacion,
        }

    @api.model
    def _hallazgo_nomina_sin_poliza(self, doc, env, contrapartes):
        datos = self._datos_del_cfdi(doc, env)
        if not doc.move_id:
            en_odoo = env._("Sin póliza")
        elif doc.move_id.state == 'cancel':
            en_odoo = env._("Póliza %(asiento)s cancelada", asiento=doc.move_id.display_name)
        else:
            en_odoo = env._("Vinculado a %(asiento)s, que no es una póliza", asiento=doc.move_id.display_name)
        return dict(
            self._hallazgo_de_cfdi('nomina_sin_poliza', doc, env, contrapartes),
            vault_value=datos['descripcion'],
            odoo_value=en_odoo,
            observation=env._(
                "El CFDI de nómina de %(contraparte)s del %(fecha)s no está relacionado con una póliza "
                "vigente. Con «Relacionar con póliza» (Acciones, en la lista de CFDI) se relaciona y esto "
                "se resuelve solo.", **datos),
        )

    # -------------------------------------------------------------------
    # Mantenerlas al día: ganchos y revisión diaria
    # -------------------------------------------------------------------

    @api.model
    def _programar_listas(self, cfdis=None, facturas=None, lineas=None):
        """Anota los documentos que cambiaron para revisar sus listas una sola
        vez, al confirmar la transacción (_revisar_cola_de_listas). No
        consulta nada: lo llaman cada publicación y cada cambio de un CFDI.

        En precommit y no al momento: convertir un CFDI crea la factura, la
        publica y la vincula en pasos separados, y solo al final se sabe si
        sigue en alguna lista. Con `dsi_deteccion_diferida` (la verificación
        SAT automática, el llenado al actualizar) no se anota nada: lo recoge
        la revisión que esos flujos programan al terminar."""
        if self.env.context.get('dsi_deteccion_diferida') or not (cfdis or facturas or lineas):
            return
        precommit = self.env.cr.precommit
        cola = precommit.data.get(COLA_DE_LISTAS)
        if cola is None:
            cola = precommit.data[COLA_DE_LISTAS] = {'cfdis': set(), 'facturas': set(), 'lineas': set()}
            precommit.add(self.env['dsi.cfdi.inconsistency'].sudo()._revisar_cola_de_listas)
        for clave, registros in (('cfdis', cfdis), ('facturas', facturas), ('lineas', lineas)):
            if registros:
                cola[clave].update(registros.ids)

    def _revisar_cola_de_listas(self):
        """El precommit de _programar_listas. Saca la cola antes de nada:
        _sincronizar_desde_gancho hace un flush, que corre los demás precommit
        y al terminar limpia los datos de todos (como _religar_cola).

        Un choque con otra transacción lo convierte _sincronizar_desde_gancho
        en un aviso y una revisión reprogramada; cualquier otro error queda en
        el log y lo recoge la revisión diaria: lo que se estaba guardando se
        confirma igual."""
        cola = self.env.cr.precommit.data.pop(COLA_DE_LISTAS, None)
        if not cola:
            return
        try:
            self._sincronizar_desde_gancho('_sincronizar_listas', cola, 'cambio')
        except ERRORES_DE_CONCURRENCIA:
            raise
        except Exception:  # pylint: disable=broad-except
            _logger.exception("Discrepancias: no se pudieron revisar las listas del menú; lo recoge la "
                              "revisión diaria.")
            self._programar_revision()

    @api.model
    def _sincronizar_listas(self, cola, source):
        """Revisa en cada lista los documentos de la `cola` y los que dependen
        de ellos: los CFDI de una factura que cambió (su nómina o su REP
        dependen del estado y el tipo de la factura), el REP de un renglón de
        pago y los renglones de un REP."""
        Cfdi = self.env['cfdi.document'].sudo().with_context(active_test=False)
        Linea = self.env['dsi.cfdi.payment.line'].sudo()
        facturas = set(cola['facturas'])
        cfdis = set(cola['cfdis'])
        lineas = set(cola['lineas'])
        if facturas:
            cfdis |= set(Cfdi.search([('move_id', 'in', list(facturas))]).ids)
        if lineas:
            cfdis |= set(Linea.browse(list(lineas)).exists().payment_doc_id.ids)
        if cfdis:
            lineas |= set(Linea.search([('payment_doc_id', 'in', list(cfdis))]).ids)
        por_modelo = {'cfdi.document': cfdis, 'account.move': facturas, 'dsi.cfdi.payment.line': lineas}
        for kind, lista in LISTAS.items():
            if por_modelo[lista.modelo]:
                self._sincronizar_lista(kind, por_modelo[lista.modelo], source)

    @api.model
    def _detectores(self):
        """Una lista completa por detector, después de la liga de los REP con
        sus pagos y del vínculo de los REP (rep_pagos.py), de los que salen
        «Pago (REP) por relacionar con su pago» y «Pago (REP) sin asiento de
        pago». Las compras PPD sin REP van después (ppd_sin_rep.py)."""
        return list(super()._detectores()) + [f'_detectar_lista:{kind}' for kind in LISTAS]

    @api.model
    def _detectar_lista(self, kind):
        self._sincronizar_lista(kind, None, 'cron')


class CfdiDocument(models.Model):
    _inherit = 'cfdi.document'

    @api.model_create_multi
    def create(self, vals_list):
        docs = super().create(vals_list)
        self.env['dsi.cfdi.inconsistency']._programar_listas(cfdis=docs, facturas=docs.sudo().move_id)
        return docs

    def write(self, vals):
        """También la factura de antes: al desvincular un CFDI, su factura se
        queda sin CFDI."""
        revisar = CAMPOS_DEL_CFDI & set(vals)
        antes = self.sudo().move_id if revisar else None
        resultado = super().write(vals)
        if revisar:
            self.env['dsi.cfdi.inconsistency']._programar_listas(
                cfdis=self, facturas=antes | self.sudo().move_id)
        return resultado


class AccountMove(models.Model):
    _inherit = 'account.move'

    @api.model_create_multi
    def create(self, vals_list):
        facturas = super().create(vals_list)
        self.env['dsi.cfdi.inconsistency']._programar_listas(
            facturas=facturas.filtered(lambda f: f.state == 'posted'))
        return facturas

    def write(self, vals):
        resultado = super().write(vals)
        if CAMPOS_DE_LA_FACTURA & set(vals):
            self.env['dsi.cfdi.inconsistency']._programar_listas(facturas=self)
        return resultado

    def unlink(self):
        """Sus registros se borran con ella (ondelete cascade); sus CFDI se
        quedan sin factura (la base vacía move_id sin pasar por el ORM)."""
        cfdis = self.sudo().with_context(active_test=False).cfdi_document_ids
        resultado = super().unlink()
        self.env['dsi.cfdi.inconsistency']._programar_listas(cfdis=cfdis)
        return resultado


class CfdiPaymentLine(models.Model):
    _inherit = 'dsi.cfdi.payment.line'

    @api.model_create_multi
    def create(self, vals_list):
        lineas = super().create(vals_list)
        self.env['dsi.cfdi.inconsistency']._programar_listas(lineas=lineas)
        return lineas

    def write(self, vals):
        resultado = super().write(vals)
        if CAMPOS_DE_LA_LINEA & set(vals):
            self.env['dsi.cfdi.inconsistency']._programar_listas(lineas=self)
        return resultado
