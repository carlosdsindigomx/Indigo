"""Las listas del menú Discrepancias, también en «Por revisar» (0.5.0).

«Por revisar» es la vista general: cada renglón de cada submenú de
Discrepancias es un registro, con el tipo de su submenú. Estas pruebas cuidan:

  * que cada submenú tenga su tipo, con el mismo dominio que su acción: si
    alguien agrega un submenú o cambia un dominio, falla aquí;
  * que, tras la revisión diaria, «Por revisar» tenga exactamente los
    renglones de cada lista, uno por renglón;
  * que se mantengan al día solos al confirmar la transacción: al convertir,
    vincular, desvincular, publicar, cancelar, borrar, archivar o pagar;
  * que la revisión diaria recoja lo que ningún gancho vio;
  * que un error al revisarlas no impida guardar;
  * que los grupos salgan en el orden del menú.

Usa la empresa mexicana de common_pagos.py: la conversión pasa por el import
de CFDI de Odoo.
"""
from datetime import date
from unittest.mock import patch

from odoo import Command
from odoo.tests.common import TransactionCase, tagged
from odoo.tools import SQL, mute_logger
from odoo.tools.safe_eval import safe_eval

from odoo.addons.dsi_cfdi_vault.models.listas_del_menu import LISTAS

from .common_pagos import compra, empresa_mx, guardar, pagar, rep, venta
from .test_factura_como_odoo import cfdi_xml
from .test_lista_69b import csv_sat
from .test_nomina_poliza import nomina_xml
from .test_rep_facturas import docto

# Los submenús que ya eran registros antes de 0.5.0: acción, su tipo y el
# campo del registro que apunta al renglón. «Compras PPD pagadas sin REP» es
# «Por revisar» filtrado, y «Revisar periodo contra lista 69-B», un asistente.
OTRAS_LISTAS = {
    'dsi_cfdi_vault.action_cfdi_document_efos_risk': ('riesgo_69b', 'cfdi_document_id'),
    'dsi_cfdi_vault.action_dsi_cfdi_payment_line_no_invoice': ('rep_sin_factura', 'payment_line_id'),
}
PRESUNTO = 'PRE010101AA1'


@tagged('post_install', '-at_install')
class TestListasPorRevisar(TransactionCase):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        empresa_mx(cls, 'boveda-listas')
        cls.Doc = cls.env['cfdi.document']
        cls.Inconsistencia = cls.env['dsi.cfdi.inconsistency']
        cls.diario_general = cls.env['account.journal'].search([
            ('type', '=', 'general'), ('company_id', '=', cls.company.id),
        ], order='sequence, id', limit=1)
        cuentas = cls.env['account.account'].search([('company_ids', 'in', cls.company.ids)])
        cls.gasto = cuentas.filtered(lambda c: c.account_type == 'expense')[:1]
        cls.pasivo = cuentas.filtered(lambda c: c.account_type == 'liability_current')[:1]
        cls.contador = 0

    # -- Ayudantes -------------------------------------------------------

    def _uuid(self):
        type(self).contador += 1
        return f"ACACACAC-5555-4000-8000-{self.contador:012d}"

    def _confirmar(self):
        """Lo que hace Odoo al confirmar la transacción: correr el precommit."""
        self.env.cr.flush()

    def _ingreso(self, uuid=None, sat_status='valid'):
        return guardar(self, cfdi_xml(uuid or self._uuid()).encode(), sat_status=sat_status)

    def _nomina(self):
        return guardar(self, nomina_xml(self._uuid()), direction='issued')

    def _borrador(self, move_type='in_invoice'):
        return self.env['account.move'].create({
            'move_type': move_type,
            'partner_id': self.proveedor.id,
            'invoice_date': date(2026, 6, 15),
            'invoice_line_ids': [Command.create({
                'name': "Servicio", 'quantity': 1, 'price_unit': 100.0, 'tax_ids': [Command.clear()],
            })],
        })

    def _poliza(self):
        poliza = self.env['account.move'].create({
            'move_type': 'entry',
            'journal_id': self.diario_general.id,
            'date': date(2026, 6, 18),
            'line_ids': [
                Command.create({'name': "Sueldos", 'account_id': self.gasto.id, 'debit': 100.0}),
                Command.create({'name': "Nómina por pagar", 'account_id': self.pasivo.id, 'credit': 100.0}),
            ],
        })
        poliza.action_post()
        return poliza

    def _de(self, kind, renglon=None, estados=('open', 'reviewed')):
        """Los registros de `kind` de la empresa (de ese renglón, si se da)."""
        dominio = [('kind', '=', kind), ('company_id', '=', self.company.id), ('state', 'in', list(estados))]
        if renglon is not None:
            dominio.append((LISTAS[kind].campo if kind in LISTAS else 'cfdi_document_id', '=', renglon.id))
        return self.Inconsistencia.search(dominio)

    def _en_la_lista(self, accion_xmlid, filtro=()):
        """Los renglones de la empresa que muestra ese submenú."""
        accion = self.env.ref(accion_xmlid)
        return self.env[accion.res_model].search(
            safe_eval(accion.domain) + list(filtro) + [('company_id', '=', self.company.id)])

    # -- Cada submenú, su tipo --------------------------------------------

    def test_cada_submenu_de_discrepancias_tiene_su_tipo(self):
        tipos = dict(self.Inconsistencia._fields['kind'].selection)
        for kind, lista in LISTAS.items():
            accion = self.env.ref(lista.accion)
            self.assertIn(kind, tipos)
            self.assertEqual(accion.res_model, lista.modelo, kind)
            self.assertEqual(safe_eval(accion.domain), lista.dominio, f"{kind}: el dominio de su submenú cambió")
        # «Facturas sin CFDI» cuenta las publicadas: es el filtro con que abre.
        self.assertIn('search_default_posted', self.env.ref(LISTAS['factura_sin_cfdi'].accion).context)

        con_tipo = {lista.accion for lista in LISTAS.values()} | set(OTRAS_LISTAS)
        discrepancias = self.env.ref('dsi_cfdi_vault.menu_cfdi_vault_discrepancies')
        submenus = self.env['ir.ui.menu'].search([('parent_id', '=', discrepancias.id)])
        self.assertGreaterEqual(len(submenus), 10)
        for submenu in submenus:
            accion = submenu.action
            if (accion._name != 'ir.actions.act_window' or accion.res_model == self.Inconsistencia._name
                    or self.env[accion.res_model]._transient):
                continue
            self.assertIn(accion.get_external_id()[accion.id], con_tipo,
                          f"«{submenu.name}» no tiene su tipo en «Por revisar»")

    def test_por_revisar_tiene_cada_renglon_de_cada_submenu(self):
        """Uno de cada lista, más lo que no debe contar (un borrador, un REP
        ligado a su pago). La revisión diaria arma todo desde cero."""
        self._ingreso()
        compra(self)
        self._borrador()
        cancelado = self._ingreso(sat_status='canceled')
        _folio, contabilizada = compra(self)
        cancelado.move_id = contabilizada
        folio, por_pagar = compra(self, 700.0)
        rep(self, (710.0, 'MXN', '1', [docto(folio, 700.0), docto(self._uuid(), 10.0)]))
        folio, pagada = compra(self, 300.0)
        pagar(self, pagada)
        rep(self, (300.0, 'MXN', '1', [docto(folio, 300.0)]))
        self._nomina()
        riesgo = self._ingreso()
        riesgo.partner_rfc_issuer = PRESUNTO
        self.env['dsi.cfdi.efos.entry']._import_csv_bytes(csv_sat([(PRESUNTO, 'Presunto')]))
        self._confirmar()

        listas = {kind: (lista.accion, lista.filtro, lista.campo) for kind, lista in LISTAS.items()}
        listas.update({kind: (accion, [], campo) for accion, (kind, campo) in OTRAS_LISTAS.items()})
        # Lo mismo con los ganchos que con la revisión diaria, que además
        # vuelve a crear lo que falte.
        for momento in ("con los ganchos", "con la revisión diaria"):
            if momento == "con la revisión diaria":
                self.Inconsistencia.search([
                    ('kind', 'in', list(LISTAS)), ('company_id', '=', self.company.id)]).unlink()
                self.Inconsistencia._cron_detectar_inconsistencias()
            for kind, (accion, filtro, campo) in listas.items():
                renglones = self._en_la_lista(accion, filtro)
                registros = self._de(kind)
                self.assertTrue(renglones, f"{kind}: la prueba debe tener renglones")
                self.assertEqual(registros.mapped(campo), renglones, f"{kind}, {momento}")
                self.assertEqual(len(registros), len(renglones), f"{kind}: uno por renglón, {momento}")

        self.assertEqual(self._de('cfdi_cancelado_contabilizado').move_id, contabilizada)
        self.assertEqual(set(self._de('factura_sin_cfdi').move_id.mapped('state')), {'posted'})
        self.assertEqual(self._de('rep_por_relacionar').payment_line_id.invoice_id, por_pagar)

    # -- Se mantienen al día solas ----------------------------------------

    def test_cfdi_sin_factura_se_resuelve_al_convertirlo(self):
        doc = self._ingreso()
        self._confirmar()
        registro = self._de('cfdi_sin_factura', doc)
        self.assertEqual(len(registro), 1)
        self.assertEqual(
            (registro.severity, registro.source, registro.uuid, registro.odoo_value),
            ('info', 'cambio', doc.uuid, "Sin factura"))
        self.assertEqual(registro.partner_id, self.proveedor)
        self.assertIn("Al convertirlo en factura o vincularlo", registro.observation)
        self.assertEqual(doc.dsi_inconsistency_count, 1)

        factura = doc._crear_factura_proveedor(journal=self.journal, partner=self.proveedor)
        self._confirmar()
        self.assertEqual(registro.state, 'resolved')
        self.assertFalse(self._de('factura_sin_cfdi', factura, estados=('open', 'reviewed', 'resolved')),
                         "la factura nace con su CFDI: ni un registro que se resuelva en la misma transacción")

    def test_factura_sin_cfdi_sigue_a_su_cfdi_y_a_su_estado(self):
        folio, factura = compra(self)
        self._confirmar()
        registro = self._de('factura_sin_cfdi', factura)
        self.assertEqual(len(registro), 1)
        self.assertEqual((registro.uuid, registro.partner_id, registro.severity), (folio, self.proveedor, 'info'))
        self.assertIn(folio, registro.observation)

        # Llega su CFDI y se vincula: se resuelve, y el CFDI no queda sin factura.
        doc = self._ingreso(folio)
        doc.move_id = factura
        self._confirmar()
        self.assertEqual(registro.state, 'resolved')
        self.assertFalse(self._de('cfdi_sin_factura', doc))
        # Se desvincula: el mismo registro se reabre, y el CFDI queda sin factura.
        doc.move_id = False
        self._confirmar()
        self.assertEqual(registro.state, 'open')
        self.assertEqual(len(self._de('cfdi_sin_factura', doc)), 1)
        # Se cancela la factura: ya no está en la lista.
        factura.button_draft()
        factura.button_cancel()
        self._confirmar()
        self.assertEqual(registro.state, 'resolved')
        # Un borrador no cuenta, hasta que se publica.
        borrador = self._borrador()
        self._confirmar()
        self.assertFalse(self._de('factura_sin_cfdi', borrador))
        borrador.action_post()
        self._confirmar()
        self.assertEqual(len(self._de('factura_sin_cfdi', borrador)), 1)

    def test_borrar_o_archivar(self):
        """Al borrar la factura su CFDI se queda sin factura (la base vacía
        move_id sin pasar por el ORM); un CFDI archivado sale de las listas."""
        borrador = self._borrador()
        doc = self._ingreso()
        doc.move_id = borrador
        self._confirmar()
        self.assertFalse(self._de('cfdi_sin_factura', doc))
        borrador.unlink()
        self._confirmar()
        registro = self._de('cfdi_sin_factura', doc)
        self.assertEqual(len(registro), 1)
        doc.active = False
        self._confirmar()
        self.assertEqual(registro.state, 'resolved')

    def test_cfdi_cancelado_que_sigue_contabilizado(self):
        """Además de su discrepancia de estatus, como en los submenús."""
        folio, factura = compra(self)
        doc = self._ingreso(folio, sat_status='canceled')
        doc.move_id = factura
        self._confirmar()
        registro = self._de('cfdi_cancelado_contabilizado', doc)
        self.assertEqual(len(registro), 1)
        self.assertEqual((registro.move_id, registro.severity), (factura, 'critical'))
        self.assertIn(factura.display_name, registro.odoo_value)
        self.assertEqual(len(self._de('sat_distinto') | self._de('cancelado_contabilizado')), 1)
        # Se desvincula: se resuelve, y el CFDI queda sin factura.
        doc.move_id = False
        self._confirmar()
        self.assertEqual(registro.state, 'resolved')
        self.assertEqual(len(self._de('cfdi_sin_factura', doc)), 1)

    def test_rep_por_relacionar_y_sin_asiento_se_resuelven_al_pagar(self):
        folio, factura = compra(self, 700.0)
        rep_doc = rep(self, (700.0, 'MXN', '1', [docto(folio, 700.0)]))
        self._confirmar()
        linea = rep_doc.dsi_payment_line_ids
        self.assertEqual(linea.payment_link_state, 'no_payment')
        por_relacionar = self._de('rep_por_relacionar', linea)
        sin_asiento = self._de('rep_sin_asiento', rep_doc)
        self.assertEqual((len(por_relacionar), len(sin_asiento)), (1, 1))
        self.assertEqual(
            (por_relacionar.fingerprint, por_relacionar.severity, por_relacionar.odoo_value, por_relacionar.uuid),
            ('no_payment', 'warning', "Sin pago en Odoo", folio))
        self.assertEqual(por_relacionar.cfdi_document_id, rep_doc)
        self.assertEqual(sin_asiento.odoo_value, "Sin asiento de pago")

        pagar(self, factura)
        self._confirmar()
        self.assertEqual(linea.payment_link_state, 'linked')
        self.assertEqual(por_relacionar.state, 'resolved')
        self.assertEqual(sin_asiento.state, 'resolved')
        self.assertFalse(self._de('cfdi_sin_factura', rep_doc), "vinculado por sus renglones")

    def test_nomina_sin_poliza_sigue_a_su_poliza(self):
        nomina = self._nomina()
        self._confirmar()
        registro = self._de('nomina_sin_poliza', nomina)
        self.assertEqual(len(registro), 1)
        self.assertEqual(registro.odoo_value, "Sin póliza")
        self.assertIn("Relacionar con póliza", registro.observation)
        self.assertEqual(len(self._de('cfdi_sin_factura', nomina)), 1, "también es un CFDI sin factura")

        poliza = self._poliza()
        nomina.move_id = poliza
        self._confirmar()
        self.assertEqual(registro.state, 'resolved')
        # Se cancela la póliza: el mismo registro vuelve, con lo de ahora.
        poliza.button_draft()
        poliza.button_cancel()
        self._confirmar()
        self.assertEqual(registro.state, 'open')
        self.assertIn("cancelada", registro.odoo_value)

    def test_facturas_sin_cfdi_sale_agrupada_en_emitidas_y_recibidas(self):
        """Como «CFDI sin factura» en clientes y proveedores. El tipo de la
        factura dice de qué lado está: las ventas, sus notas de crédito y los
        recibos de venta son emitidas; las compras, recibidas."""
        _folio, compra_ = compra(self)
        _folio, venta_ = venta(self)
        nota = self._borrador('in_refund')
        nota.action_post()
        accion = self.env.ref('dsi_cfdi_vault.action_move_no_cfdi_document')
        contexto = safe_eval(accion.context)
        self.assertEqual(
            {clave for clave in contexto if clave.startswith('search_default_')},
            {'search_default_posted', 'search_default_group_dsi_cfdi_direction'})
        busqueda = self.env['account.move'].get_view(accion.search_view_id.id, 'search')['arch']
        for filtro in ('posted', 'group_dsi_cfdi_direction', 'filter_dsi_emitidas', 'filter_dsi_recibidas'):
            self.assertIn(f'name="{filtro}"', busqueda, "sin el filtro, lo de entrada no hace nada")

        dominio = safe_eval(accion.domain) + [('state', '=', 'posted'), ('company_id', '=', self.company.id)]
        grupos = dict(self.env['account.move']._read_group(dominio, ['dsi_cfdi_direction'], ['__count']))
        self.assertEqual(grupos, {'issued': 1, 'received': 2})
        # Los filtros rápidos: clientes de un lado, proveedores del otro.
        Factura = self.env['account.move']
        self.assertEqual(Factura.search(dominio + [('dsi_cfdi_direction', '=', 'issued')]), venta_)
        self.assertEqual(Factura.search(dominio + [('dsi_cfdi_direction', '=', 'received')]), compra_ | nota)
        self.assertEqual(
            (venta_.dsi_cfdi_direction, compra_.dsi_cfdi_direction, nota.dsi_cfdi_direction),
            ('issued', 'received', 'received'))

    def test_emitida_o_recibida_por_sql_da_lo_mismo_que_el_calculo(self):
        """La columna la crea y la llena la actualización por SQL, sin
        calcular factura por factura; tiene que dar lo mismo que el cálculo,
        también vacío en las pólizas."""
        compra(self)
        venta(self)
        self._poliza()
        Factura = self.env['account.move']
        asientos = Factura.search([('company_id', '=', self.company.id)])
        self.assertLessEqual({'in_invoice', 'out_invoice', 'entry'}, set(asientos.mapped('move_type')))
        calculado = {asiento.id: asiento.dsi_cfdi_direction for asiento in asientos}
        self.env.flush_all()
        self.env.cr.execute(SQL("UPDATE account_move SET dsi_cfdi_direction = NULL WHERE id IN %s",
                                tuple(asientos.ids)))
        Factura._dsi_llenar_direccion_por_sql()
        self.env.invalidate_all()
        self.assertEqual({asiento.id: asiento.dsi_cfdi_direction for asiento in asientos}, calculado)

    # -- Lo que se escapa, y los errores ----------------------------------

    def test_la_revision_diaria_recoge_lo_que_ningun_gancho_vio(self):
        detectores = self.Inconsistencia._detectores()
        de_listas = [f'_detectar_lista:{kind}' for kind in LISTAS]
        self.assertEqual(detectores[detectores.index('_revisar_vinculo_de_reps') + 1:][:len(de_listas)], de_listas)
        self.assertEqual(detectores[-1], '_detectar_ppd_sin_rep')

        doc = self._ingreso()
        _folio, factura = compra(self)
        self._confirmar()
        registro = self._de('cfdi_sin_factura', doc)
        de_la_factura = self._de('factura_sin_cfdi', factura)
        self.assertEqual((len(registro), len(de_la_factura)), (1, 1))
        # Por SQL: ningún gancho lo ve.
        self.env.flush_all()
        self.env.cr.execute(SQL("UPDATE cfdi_document SET move_id = %s WHERE id = %s", factura.id, doc.id))
        self.env.invalidate_all()
        self._confirmar()
        self.assertEqual(registro.state, 'open')
        self.Inconsistencia._cron_detectar_inconsistencias()
        self.assertEqual(registro.state, 'resolved')
        self.assertEqual(de_la_factura.state, 'resolved')

    def test_la_deteccion_diferida_lo_deja_a_la_revision(self):
        doc = self._ingreso()
        self._confirmar()
        registro = self._de('cfdi_sin_factura', doc)
        doc.with_context(dsi_deteccion_diferida=True).active = False
        self._confirmar()
        self.assertEqual(registro.state, 'open')
        self.Inconsistencia._cron_detectar_inconsistencias()
        self.assertEqual(registro.state, 'resolved')

    def test_un_error_al_revisarlas_no_impide_guardar(self):
        cron = self.env.ref('dsi_cfdi_vault.ir_cron_detect_inconsistencies')
        self.env['ir.cron.trigger'].search([('cron_id', '=', cron.id)]).unlink()
        with patch.object(type(self.Inconsistencia), '_sincronizar_listas', side_effect=ValueError("falla")), \
                mute_logger('odoo.addons.dsi_cfdi_vault.models.listas_del_menu'):
            doc = self._ingreso()
            self._confirmar()
        self.assertTrue(doc.exists())
        self.assertFalse(self._de('cfdi_sin_factura', doc))
        self.assertTrue(self.env['ir.cron.trigger'].search([('cron_id', '=', cron.id)]),
                        "la revisión de discrepancias se programa para recogerlo")

    # -- Los grupos -------------------------------------------------------

    def test_los_grupos_salen_en_el_orden_del_menu(self):
        self.assertIn('search_default_group_kind', self.env.ref('dsi_cfdi_vault.action_dsi_cfdi_inconsistency').context)
        self.assertEqual(
            self.Inconsistencia._tipos_en_orden_del_menu(['riesgo_69b', 'aviso_conversion', 'cfdi_sin_factura'], []),
            ['cfdi_sin_factura', 'riesgo_69b', 'aviso_conversion'])
        self._nomina()
        compra(self)
        self._confirmar()
        # Como los pide la lista. En 19 y 20 web_read_group toma los agregados;
        # en 18, los campos, y expande los grupos siempre.
        Inconsistencia = self.Inconsistencia.with_context(read_group_expand=True)
        dominio = [('company_id', '=', self.company.id), ('state', '=', 'open')]
        if hasattr(Inconsistencia, 'formatted_read_group'):
            grupos = Inconsistencia.web_read_group(dominio, ['kind'], ['__count'])['groups']
        else:
            grupos = Inconsistencia.web_read_group(dominio, ['kind'], ['kind'])['groups']
        self.assertEqual([g['kind'] for g in grupos], ['cfdi_sin_factura', 'factura_sin_cfdi', 'nomina_sin_poliza'])
