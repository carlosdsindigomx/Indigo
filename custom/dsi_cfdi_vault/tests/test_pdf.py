"""El PDF de cada CFDI de la Bóveda (cfdi_pdf.py, cfdi_pdf_datos.py).

Lo que cuidan estas pruebas:

  * el PDF se arma con lo que dice el XML (emisor, receptor, conceptos,
    impuestos, totales, pagos, nómina, timbre y QR del SAT), no con Odoo;
  * un CFDI nuevo queda «por generar» y la tarea programada lo genera; uno de
    antes se genera al abrirlo, y las listas no generan nada;
  * el PDF original del emisor (Importar CFDI con su XML, o adjunto en el
    clip) es el PDF del CFDI: no se genera otro, y si ya había uno generado
    se borra; un PDF que no es del CFDI no reemplaza nada;
  * al cancelarse en el SAT, el generado se vuelve a generar con la marca de
    agua en cada página; el original no se toca;
  * al ligarlo con una factura o una póliza, el PDF va a su clip con el XML
    (sin duplicar el de la nómina) y sus copias siguen al PDF;
  * «Descargar PDF (ZIP)» con su tope y con los que no tienen PDF en un TXT.

En las pruebas Odoo no corre wkhtmltopdf: el reporte sale en HTML. Donde
importa que sea un PDF de verdad (la marca de agua, leer el texto), se
genera uno con reportlab.
"""
import io
import zipfile
from datetime import date
from unittest.mock import patch

from lxml import etree

from odoo import Command
from odoo.exceptions import UserError
from odoo.tests.common import HttpCase, TransactionCase, tagged

from odoo.addons.dsi_cfdi_vault.models import cfdi_pdf
from odoo.addons.dsi_cfdi_vault.models.cfdi_conceptos import _bytes_de_adjunto
from odoo.addons.dsi_cfdi_vault.models.cfdi_pdf_datos import _cifra, datos_para_pdf
from odoo.addons.dsi_license_client.tests.common import activar_licencia

RFC_EMISOR = 'PRO010101AA1'
RFC_RECEPTOR = 'EKU9003173C9'
SELLO = 'QWERTYuiop1234567890abcdefGHIJKL+/zx9Y=='


def factura_xml(uuid, total='1160.00', serie='A', folio='123', relacionados='', rfc_emisor=RFC_EMISOR):
    return f'''<?xml version="1.0" encoding="UTF-8"?>
<cfdi:Comprobante xmlns:cfdi="http://www.sat.gob.mx/cfd/4"
    xmlns:tfd="http://www.sat.gob.mx/TimbreFiscalDigital"
    Version="4.0" Serie="{serie}" Folio="{folio}" Fecha="2026-06-15T12:00:00"
    Sello="{SELLO}" NoCertificado="00001000000500000001" SubTotal="1100.00" Descuento="100.00"
    Total="{total}" Moneda="MXN" TipoCambio="1" TipoDeComprobante="I" FormaPago="03" MetodoPago="PUE"
    Exportacion="01" LugarExpedicion="64000" CondicionesDePago="Contado">
  {relacionados}
  <cfdi:Emisor Rfc="{rfc_emisor}" Nombre="Proveedor de Prueba" RegimenFiscal="601"/>
  <cfdi:Receptor Rfc="{RFC_RECEPTOR}" Nombre="Mi Empresa" DomicilioFiscalReceptor="26015"
      RegimenFiscalReceptor="601" UsoCFDI="G03"/>
  <cfdi:Conceptos>
    <cfdi:Concepto ClaveProdServ="81112500" NoIdentificacion="SRV-1" Cantidad="2.000000" ClaveUnidad="E48"
        Unidad="Servicio" Descripcion="Servicio profesional" ValorUnitario="550.000000" Importe="1100.000000"
        Descuento="100.00" ObjetoImp="02">
      <cfdi:Impuestos>
        <cfdi:Traslados>
          <cfdi:Traslado Base="1000.00" Impuesto="002" TipoFactor="Tasa" TasaOCuota="0.160000" Importe="160.00"/>
        </cfdi:Traslados>
      </cfdi:Impuestos>
    </cfdi:Concepto>
  </cfdi:Conceptos>
  <cfdi:Impuestos TotalImpuestosTrasladados="160.00">
    <cfdi:Traslados>
      <cfdi:Traslado Base="1000.00" Impuesto="002" TipoFactor="Tasa" TasaOCuota="0.160000" Importe="160.00"/>
    </cfdi:Traslados>
  </cfdi:Impuestos>
  <cfdi:Complemento>
    <!-- un comentario no estorba -->
    <tfd:TimbreFiscalDigital Version="1.1" UUID="{uuid}" FechaTimbrado="2026-06-15T12:01:00"
        RfcProvCertif="SPR190613I52" SelloCFD="{SELLO}" NoCertificadoSAT="00001000000700000002"
        SelloSAT="SATsello=="/>
  </cfdi:Complemento>
</cfdi:Comprobante>'''.encode()


def pago_xml(uuid):
    return f'''<?xml version="1.0" encoding="UTF-8"?>
<cfdi:Comprobante xmlns:cfdi="http://www.sat.gob.mx/cfd/4" xmlns:pago20="http://www.sat.gob.mx/Pagos20"
    xmlns:tfd="http://www.sat.gob.mx/TimbreFiscalDigital" Version="4.0" Fecha="2026-06-20T10:00:00"
    SubTotal="0" Total="0" Moneda="XXX" TipoDeComprobante="P" Exportacion="01" LugarExpedicion="64000"
    Sello="{SELLO}">
  <cfdi:Emisor Rfc="{RFC_EMISOR}" Nombre="Proveedor de Prueba" RegimenFiscal="601"/>
  <cfdi:Receptor Rfc="{RFC_RECEPTOR}" Nombre="Mi Empresa" UsoCFDI="CP01"/>
  <cfdi:Conceptos><cfdi:Concepto ClaveProdServ="84111506" Cantidad="1" ClaveUnidad="ACT" Descripcion="Pago"
      ValorUnitario="0" Importe="0" ObjetoImp="01"/></cfdi:Conceptos>
  <cfdi:Complemento>
    <pago20:Pagos Version="2.0">
      <pago20:Totales TotalTrasladosBaseIVA16="1000.00" TotalTrasladosImpuestoIVA16="160.00" MontoTotalPagos="1160.00"/>
      <pago20:Pago FechaPago="2026-06-19T12:00:00" FormaDePagoP="03" MonedaP="MXN" TipoCambioP="1"
          Monto="1160.00" NumOperacion="OP-77">
        <pago20:DoctoRelacionado IdDocumento="aaaaaaaa-1111-4000-8000-000000000001" Serie="A" Folio="123"
            MonedaDR="MXN" EquivalenciaDR="1" NumParcialidad="1" ImpSaldoAnt="1160.00" ImpPagado="1160.00"
            ImpSaldoInsoluto="0.00" ObjetoImpDR="02">
          <pago20:ImpuestosDR><pago20:TrasladosDR>
            <pago20:TrasladoDR BaseDR="1000.00" ImpuestoDR="002" TipoFactorDR="Tasa" TasaOCuotaDR="0.160000"
                ImporteDR="160.00"/>
          </pago20:TrasladosDR></pago20:ImpuestosDR>
        </pago20:DoctoRelacionado>
      </pago20:Pago>
    </pago20:Pagos>
    <tfd:TimbreFiscalDigital Version="1.1" UUID="{uuid}" FechaTimbrado="2026-06-20T10:01:00"
        RfcProvCertif="SPR190613I52" SelloCFD="{SELLO}" NoCertificadoSAT="00001000000700000002" SelloSAT="X"/>
  </cfdi:Complemento>
</cfdi:Comprobante>'''.encode()


def nomina_xml(uuid):
    return f'''<?xml version="1.0" encoding="UTF-8"?>
<cfdi:Comprobante xmlns:cfdi="http://www.sat.gob.mx/cfd/4" xmlns:nomina12="http://www.sat.gob.mx/nomina12"
    xmlns:tfd="http://www.sat.gob.mx/TimbreFiscalDigital" Version="4.0" Fecha="2026-06-18T08:00:00"
    SubTotal="10000.00" Descuento="1500.00" Total="8800.00" Moneda="MXN" TipoDeComprobante="N"
    MetodoPago="PUE" Exportacion="01" LugarExpedicion="64000" Sello="{SELLO}">
  <cfdi:Emisor Rfc="{RFC_RECEPTOR}" Nombre="Mi Empresa" RegimenFiscal="601"/>
  <cfdi:Receptor Rfc="PEGJ800101AB1" Nombre="Empleado de Prueba" UsoCFDI="CN01"/>
  <cfdi:Conceptos><cfdi:Concepto ClaveProdServ="84111505" Cantidad="1" ClaveUnidad="ACT"
      Descripcion="Pago de nómina" ValorUnitario="10000.00" Importe="10000.00" Descuento="1500.00"
      ObjetoImp="01"/></cfdi:Conceptos>
  <cfdi:Complemento>
    <nomina12:Nomina Version="1.2" TipoNomina="O" FechaPago="2026-06-15" FechaInicialPago="2026-06-01"
        FechaFinalPago="2026-06-15" NumDiasPagados="15.000" TotalPercepciones="10000.00"
        TotalDeducciones="1500.00" TotalOtrosPagos="300.00">
      <nomina12:Emisor RegistroPatronal="Y1234567890"/>
      <nomina12:Receptor Curp="PEGJ800101HNLRRN09" NumEmpleado="7" Puesto="Contador" TipoContrato="01"
          TipoRegimen="02" PeriodicidadPago="04" ClaveEntFed="NLE"/>
      <nomina12:Percepciones TotalSueldos="10000.00" TotalGravado="10000.00" TotalExento="0.00">
        <nomina12:Percepcion TipoPercepcion="001" Clave="P001" Concepto="Sueldo" ImporteGravado="10000.00"
            ImporteExento="0.00"/>
      </nomina12:Percepciones>
      <nomina12:Deducciones TotalImpuestosRetenidos="1500.00">
        <nomina12:Deduccion TipoDeduccion="002" Clave="D002" Concepto="ISR" Importe="1500.00"/>
      </nomina12:Deducciones>
      <nomina12:OtrosPagos>
        <nomina12:OtroPago TipoOtroPago="002" Clave="O002" Concepto="Subsidio" Importe="300.00">
          <nomina12:SubsidioAlEmpleo SubsidioCausado="300.00"/>
        </nomina12:OtroPago>
      </nomina12:OtrosPagos>
    </nomina12:Nomina>
    <tfd:TimbreFiscalDigital Version="1.1" UUID="{uuid}" FechaTimbrado="2026-06-18T08:01:00"
        RfcProvCertif="SPR190613I52" SelloCFD="{SELLO}" NoCertificadoSAT="00001000000700000002" SelloSAT="X"/>
  </cfdi:Complemento>
</cfdi:Comprobante>'''.encode()


def pdf_con_texto(*paginas):
    """Un PDF de verdad, una página por texto."""
    from reportlab.pdfgen import canvas  # noqa: PLC0415
    salida = io.BytesIO()
    lienzo = canvas.Canvas(salida)
    for texto in paginas:
        lienzo.drawString(72, 720, texto)
        lienzo.showPage()
    lienzo.save()
    return salida.getvalue()


@tagged('post_install', '-at_install')
class TestDatosDelPdf(TransactionCase):
    """Lo que el PDF lee del XML, sin generar nada."""

    def test_factura(self):
        uuid = 'aaaaaaaa-1111-4000-8000-000000000001'
        relacionados = ('<cfdi:CfdiRelacionados TipoRelacion="07">'
                        '<cfdi:CfdiRelacionado UUID="bbbbbbbb-2222-4000-8000-000000000002"/>'
                        '</cfdi:CfdiRelacionados>')
        datos = datos_para_pdf(etree.fromstring(factura_xml(
            uuid, relacionados=relacionados, rfc_emisor='P&amp;G851107GW5')))
        self.assertEqual(datos['titulo'], "Factura")
        self.assertEqual((datos['serie'], datos['folio']), ('A', '123'))
        self.assertEqual(datos['emisor']['regimen'], "601 - General de Ley Personas Morales")
        self.assertEqual(datos['receptor']['uso_cfdi'], "G03 - Gastos en general")
        self.assertEqual(datos['forma_pago'], "03 - Transferencia electrónica de fondos")
        self.assertEqual(datos['metodo_pago'], "PUE - Pago en una sola exhibición")
        self.assertEqual((datos['subtotal'], datos['descuento'], datos['total']), ('1,100.00', '100.00', '1,160.00'))
        self.assertEqual(datos['total_con_letra'], "MIL CIENTO SESENTA PESOS 00/100 M.N.")
        concepto, = datos['conceptos']
        self.assertEqual((concepto['cantidad'], concepto['valor_unitario'], concepto['importe']),
                         ('2.000000', '550.000000', '1,100.000000'))
        self.assertEqual(concepto['objeto_imp'], "02 - Sí objeto de impuesto")
        self.assertEqual(concepto['impuestos'], [{
            'tipo': "Traslado", 'impuesto': "IVA", 'factor': 'Tasa', 'tasa': '0.160000',
            'base': '1,000.00', 'importe': '160.00'}])
        self.assertEqual(datos['impuestos'][0]['importe'], '160.00')
        self.assertEqual(datos['relacionados'], [{
            'tipo_relacion': "07 - CFDI por aplicación de anticipo",
            'uuids': ['BBBBBBBB-2222-4000-8000-000000000002']}])
        # El folio fiscal tal como viene en el timbre, y la cadena original
        # del complemento de certificación como la arma el SAT.
        self.assertEqual(datos['timbre']['uuid'], uuid)
        self.assertEqual(datos['cadena_original_timbre'],
                         f"||1.1|{uuid}|2026-06-15T12:01:00|SPR190613I52|{SELLO}|00001000000700000002||")
        # El QR: la consulta pública del SAT, con el RFC codificado (lleva &)
        # y los últimos 8 caracteres del sello tal cual.
        self.assertEqual(
            datos['url_verificacion'],
            f"https://verificacfdi.facturaelectronica.sat.gob.mx/default.aspx?id={uuid}"
            f"&re=P%26G851107GW5&rr={RFC_RECEPTOR}&tt=1160.00&fe=+/zx9Y==")
        self.assertFalse(datos['pagos'])
        self.assertFalse(datos['nominas'])

    def test_pago(self):
        datos = datos_para_pdf(etree.fromstring(pago_xml('cccccccc-3333-4000-8000-000000000003')))
        self.assertEqual(datos['titulo'], "Recibo electrónico de pago")
        self.assertFalse(datos['total_con_letra'], "un pago no lleva importe con letra: su total es 0")
        pago, = datos['pagos']['pagos']
        self.assertEqual((pago['fecha'], pago['forma'], pago['monto'], pago['num_operacion']),
                         ('2026-06-19 12:00:00', "03 - Transferencia electrónica de fondos", '1,160.00', 'OP-77'))
        docto, = pago['doctos']
        self.assertEqual((docto['id_documento'], docto['serie_folio'], docto['parcialidad'], docto['pagado'],
                          docto['saldo_insoluto']),
                         ('AAAAAAAA-1111-4000-8000-000000000001', 'A 123', '1', '1,160.00', '0.00'))
        self.assertEqual(docto['impuestos'][0]['impuesto'], "IVA")
        self.assertEqual(datos['pagos']['totales'][-1], ("Monto total de los pagos", '1,160.00'))

    def test_nomina(self):
        datos = datos_para_pdf(etree.fromstring(nomina_xml('dddddddd-4444-4000-8000-000000000004')))
        self.assertEqual(datos['titulo'], "Recibo de nómina")
        nomina, = datos['nominas']
        self.assertEqual(nomina['tipo'], "O - Ordinaria")
        self.assertEqual((nomina['fecha_inicial'], nomina['fecha_final']), ('2026-06-01', '2026-06-15'))
        self.assertEqual(nomina['registro_patronal'], 'Y1234567890')
        self.assertIn(("Periodicidad de pago", "04 - Quincenal"), nomina['empleado'])
        self.assertEqual([p['concepto'] for p in nomina['percepciones']], ["Sueldo"])
        self.assertEqual([d['importe'] for d in nomina['deducciones']], ['1,500.00'])
        self.assertEqual(nomina['otros_pagos'][0]['subsidio_causado'], '300.00')
        self.assertEqual(datos['receptor']['rfc'], 'PEGJ800101AB1', "el receptor del CFDI, no el de la nómina")

    def test_cifras(self):
        self.assertEqual(_cifra('1742640.00'), '1,742,640.00')
        self.assertEqual(_cifra('0.160000'), '0.160000')
        self.assertEqual(_cifra('-1234.5'), '-1,234.5')
        self.assertEqual(_cifra('65'), '65')
        self.assertEqual(_cifra('N/A'), 'N/A')
        self.assertEqual(_cifra(''), '')

    def test_sin_timbre_no_hay_pdf(self):
        xml = factura_xml('x').replace(b'<tfd:TimbreFiscalDigital', b'<tfd:Otro')
        with self.assertRaises(ValueError):
            datos_para_pdf(etree.fromstring(xml))


@tagged('post_install', '-at_install')
class TestPdfDeLaBoveda(TransactionCase):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.company = cls.env.company
        cls.company.partner_id.vat = RFC_RECEPTOR
        activar_licencia(cls, cls.company)
        cls.Doc = cls.env['cfdi.document']
        cls.contador = 0

    # -- Ayudantes -------------------------------------------------------

    def _uuid(self):
        type(self).contador += 1
        return f"EEEEEEEE-5555-4000-8000-{self.contador:012d}"

    def _importar(self, *archivos):
        """Importar CFDI con estos (nombre, contenido)."""
        asistente = self.env['cfdi.import.wizard'].create({
            'company_id': self.company.id,
            'attachment_ids': [Command.create({'name': nombre, 'raw': contenido}) for nombre, contenido in archivos],
        })
        asistente.action_import()
        return asistente

    def _cfdi(self, xml=None, nombre=None, **valores):
        uuid = self._uuid()
        asistente = self._importar((nombre or f'{uuid.lower()}.xml', (xml or factura_xml)(uuid)))
        doc = asistente.result_ids.cfdi_document_id
        self.assertEqual(len(doc), 1, asistente.result_ids.mapped('message'))
        if valores:
            doc.sudo().write(valores)
        return doc

    def _generar(self):
        self.Doc._cron_generar_pdfs()

    def _pdfs_del_clip(self, registro):
        return self.env['ir.attachment'].search([
            ('res_model', '=', registro._name), ('res_id', '=', registro.id), ('mimetype', '=', 'application/pdf'),
        ])

    def _pdf_de_verdad(self):
        """Mientras dure, la Bóveda «genera» PDF de verdad (con reportlab)
        en vez del HTML que da Odoo en las pruebas."""
        return patch.object(type(self.Doc), '_pdfs_en_una_llamada',
                            lambda docs: {doc.id: pdf_con_texto(f"CFDI {doc.uuid}") for doc in docs})

    # -- Generación ------------------------------------------------------

    def test_nuevo_queda_por_generar_y_la_tarea_lo_genera(self):
        doc = self._cfdi()
        self.assertTrue(doc.pdf_pendiente)
        self.assertFalse(doc.pdf_attachment_id)
        self.env.cr.flush()  # corre el precommit, como al confirmar la transacción
        cron = self.env.ref('dsi_cfdi_vault.ir_cron_generar_pdfs')
        self.assertTrue(self.env['ir.cron.trigger'].search([('cron_id', '=', cron.id)]),
                        "la importación pide que la tarea corra ya")

        self._generar()

        pdf = doc.pdf_attachment_id
        self.assertTrue(pdf)
        self.assertEqual((doc.pdf_origin, doc.pdf_pendiente, doc.pdf_error), ('generated', False, False))
        self.assertEqual((pdf.res_model, pdf.res_id), ('cfdi.document', doc.id), "en el clip del CFDI")
        self.assertEqual(pdf.name, f"{doc.uuid.lower()}.pdf", "se llama como su XML")
        self.assertEqual(pdf.mimetype, 'application/pdf')
        contenido = _bytes_de_adjunto(pdf).decode()
        for texto in ("Proveedor de Prueba", doc.uuid, "Servicio profesional", "1,160.00",
                      "Cadena original del complemento de certificación digital del SAT"):
            self.assertIn(texto, contenido)

    def test_se_genera_al_abrir_y_no_en_las_listas(self):
        doc = self._cfdi()
        # Como uno que ya estaba antes del PDF: no está por generar.
        doc.with_context(dsi_pdf_de_la_boveda=True).write({'pdf_pendiente': False})

        # Como el navegador: lee con bin_size (de los binarios, solo el tamaño).
        navegador = doc.with_context(bin_size=True)
        navegador.web_read({'uuid': {}, 'sat_status': {}})
        self.assertFalse(doc.pdf_attachment_id, "una lista no pide pdf_archivo: no genera nada")

        valores, = navegador.web_read({'pdf_archivo': {}, 'pdf_attachment_id': {'fields': {'display_name': {}}}})
        self.assertFalse(doc.pdf_error, "con bin_size el XML llegaba como «4.86 Kb» y no se podía leer")
        self.assertTrue(doc.pdf_attachment_id)
        self.assertIn("Servicio profesional", _bytes_de_adjunto(doc.pdf_attachment_id).decode())
        self.assertEqual(valores['pdf_attachment_id']['id'], doc.pdf_attachment_id.id,
                         "el formulario ya lo recibe al abrir")
        self.assertIs(type(doc).web_read._readonly, False, "al abrir escribe: no puede ir a una réplica")

    def test_error_al_generar_no_impide_abrir(self):
        doc = self._cfdi()
        with patch.object(type(self.Doc), '_pdfs_en_una_llamada', side_effect=UserError("sin wkhtmltopdf")):
            doc.web_read({'pdf_archivo': {}})
        self.assertFalse(doc.pdf_attachment_id)
        self.assertEqual((doc.pdf_error, doc.pdf_pendiente), ("sin wkhtmltopdf", False))

        doc.web_read({'pdf_archivo': {}})
        self.assertTrue(doc.pdf_attachment_id, "al volver a abrirlo se intenta otra vez")
        self.assertFalse(doc.pdf_error)

    def test_un_cfdi_que_falla_no_detiene_a_los_demas(self):
        bueno, malo = self._cfdi(), self._cfdi()
        original = type(self.Doc)._pdfs_en_una_llamada

        def falla_con_el_malo(docs):
            if malo in docs:
                raise ValueError("XML raro")
            return original(docs)

        with patch.object(type(self.Doc), '_pdfs_en_una_llamada', falla_con_el_malo):
            self._generar()
        self.assertTrue(bueno.pdf_attachment_id)
        self.assertEqual((malo.pdf_attachment_id, malo.pdf_error, malo.pdf_pendiente), (
            self.env['ir.attachment'], "XML raro", False))

    def test_xml_con_error_no_se_genera(self):
        doc = self._cfdi()
        doc.write({'parse_state': 'error', 'pdf_pendiente': True})
        self._generar()
        self.assertFalse(doc.pdf_attachment_id)
        self.assertFalse(doc.pdf_pendiente)

    # -- PDF original del emisor ----------------------------------------

    def test_importar_xml_con_su_pdf(self):
        uuid = self._uuid()
        original = pdf_con_texto("Factura del proveedor")
        asistente = self._importar(('FACTURA_A123.xml', factura_xml(uuid)), ('FACTURA_A123.pdf', original))
        self.assertEqual((asistente.imported_count, asistente.pdf_count, asistente.error_count), (1, 1, 0))
        doc = asistente.result_ids.cfdi_document_id
        self.assertEqual(len(doc), 1)
        self.assertEqual((doc.pdf_origin, doc.pdf_pendiente), ('original', False))
        self.assertEqual(_bytes_de_adjunto(doc.pdf_attachment_id), original)

        self._generar()
        self.assertEqual(self._pdfs_del_clip(doc), doc.pdf_attachment_id, "no se genera otro")

    def test_pdf_sin_su_xml(self):
        asistente = self._importar(('suelto.pdf', pdf_con_texto("Algo que no es un CFDI")))
        self.assertEqual(asistente.error_count, 1)
        self.assertIn("No se encontró el CFDI", asistente.result_ids.message)

    def test_pdf_original_despues_reemplaza_al_generado(self):
        """El CFDI llegó solo con el XML (descarga del SAT) y ya tenía el PDF
        generado; después llega el original con el XML: queda el original y
        el generado se borra."""
        doc = self._cfdi()
        self._generar()
        generado = doc.pdf_attachment_id
        original = pdf_con_texto("Original")

        asistente = self._importar(('otro_nombre.xml', factura_xml(doc.uuid)),
                                   ('otro_nombre.pdf', original))
        self.assertEqual((asistente.duplicate_count, asistente.pdf_count), (1, 1))
        self.assertEqual(doc.pdf_origin, 'original')
        self.assertEqual(_bytes_de_adjunto(doc.pdf_attachment_id), original)
        self.assertFalse(generado.exists(), "no se duplica")
        self.assertEqual(self._pdfs_del_clip(doc), doc.pdf_attachment_id)

        # Y un segundo PDF para el mismo CFDI no lo reemplaza.
        asistente = self._importar(('otro_nombre.xml', factura_xml(doc.uuid)),
                                   ('otro_nombre.pdf', pdf_con_texto("Otro")))
        self.assertEqual((asistente.pdf_count, asistente.duplicate_count), (0, 2))
        self.assertEqual(_bytes_de_adjunto(doc.pdf_attachment_id), original)

    def test_pdf_adjunto_en_el_clip(self):
        doc = self._cfdi()
        self._generar()
        generado = doc.pdf_attachment_id

        # Un PDF cualquiera (una orden de compra) es solo otro adjunto.
        otro = self.env['ir.attachment'].create({
            'name': "orden de compra.pdf", 'raw': pdf_con_texto("Orden de compra 55"),
            'res_model': 'cfdi.document', 'res_id': doc.id,
        })
        self.assertEqual(doc.pdf_attachment_id, generado)

        # El original: no se llama como el XML, pero trae el folio fiscal.
        original = self.env['ir.attachment'].create({
            'name': "factura.pdf", 'raw': pdf_con_texto(f"Folio fiscal: {doc.uuid}"),
            'res_model': 'cfdi.document', 'res_id': doc.id,
        })
        self.assertEqual((doc.pdf_attachment_id, doc.pdf_origin), (original, 'original'))
        self.assertFalse(generado.exists())
        self.assertTrue(otro.exists())

    def test_pdf_original_ya_en_el_clip_antes_de_generar(self):
        """Un PDF que se subió con un mensaje (se liga al publicarlo) o antes
        de que la Bóveda hiciera PDF: se usa ese y no se genera otro."""
        doc = self._cfdi()
        adjunto = self.env['ir.attachment'].create({
            'name': f"{doc.uuid}.pdf", 'raw': pdf_con_texto("Original"),
            'res_model': 'mail.compose.message', 'res_id': 0,
        })
        adjunto.write({'res_model': 'cfdi.document', 'res_id': doc.id})
        self.assertEqual((doc.pdf_attachment_id, doc.pdf_origin), (adjunto, 'original'))

        doc.with_context(dsi_pdf_de_la_boveda=True).write({'pdf_attachment_id': False, 'pdf_pendiente': True})
        self._generar()
        self.assertEqual((doc.pdf_attachment_id, doc.pdf_origin), (adjunto, 'original'), "lo encuentra en el clip")

    def test_elegido_a_mano_es_el_original(self):
        doc = self._cfdi()
        adjunto = self.env['ir.attachment'].create({
            'name': "escaneo.pdf", 'raw': pdf_con_texto("sin folio"), 'res_model': 'cfdi.document', 'res_id': doc.id,
        })
        self.assertFalse(doc.pdf_attachment_id, "no se reconoce solo")
        doc.pdf_attachment_id = adjunto
        self.assertEqual((doc.pdf_origin, doc.pdf_pendiente), ('original', False))

    # -- Cancelado ante el SAT -------------------------------------------

    def test_marca_de_agua_en_cada_pagina(self):
        from odoo.tools.pdf import PdfFileReader  # noqa: PLC0415
        original = pdf_con_texto("Hoja uno", "Hoja dos " * 2000)
        con_marca = cfdi_pdf._con_marca_de_cancelado(original)
        self.assertLess(len(con_marca), len(original) + 4000,
                        "no se queda la copia sin comprimir de cada página al mezclar")
        paginas = cfdi_pdf._paginas_de(PdfFileReader(io.BytesIO(con_marca), strict=False))
        self.assertEqual(len(paginas), 2)
        for pagina in paginas:
            texto = pagina.extract_text()
            self.assertIn("CANCELADO ANTE EL SAT", texto)
        self.assertIn("Hoja dos", paginas[1].extract_text(), "la página sigue siendo la misma")
        self.assertEqual(cfdi_pdf._con_marca_de_cancelado(b'<html/>'), b'<html/>', "lo que no es PDF, igual")

    def test_cancelado_vuelve_a_generar_con_la_marca(self):
        doc = self._cfdi()
        with self._pdf_de_verdad():
            self._generar()
            adjunto = doc.pdf_attachment_id
            self.assertFalse(doc.pdf_marca_cancelado)
            self.assertNotIn("CANCELADOANTEELSAT", cfdi_pdf._texto_de_pdf(_bytes_de_adjunto(adjunto)))

            doc.sudo().write({'sat_status': 'canceled'})
            self.assertTrue(doc.pdf_pendiente)
            self._generar()

        self.assertEqual(doc.pdf_attachment_id, adjunto, "el mismo adjunto, con otro contenido")
        self.assertTrue(doc.pdf_marca_cancelado)
        self.assertIn("CANCELADOANTEELSAT", cfdi_pdf._texto_de_pdf(_bytes_de_adjunto(adjunto)))

    def test_al_abrir_un_cancelado_sin_marca(self):
        doc = self._cfdi()
        with self._pdf_de_verdad():
            self._generar()
            doc.sudo().write({'sat_status': 'canceled'})
            doc.with_context(bin_size=True).web_read({'pdf_archivo': {}})
        self.assertTrue(doc.pdf_marca_cancelado)
        self.assertFalse(doc.pdf_pendiente)

    def test_el_original_cancelado_no_se_toca(self):
        uuid = self._uuid()
        original = pdf_con_texto("Original")
        asistente = self._importar((f'{uuid}.xml', factura_xml(uuid)), (f'{uuid}.pdf', original))
        doc = asistente.result_ids.cfdi_document_id
        doc.sudo().write({'sat_status': 'canceled'})
        self.assertFalse(doc.pdf_pendiente)
        self._generar()
        self.assertEqual(_bytes_de_adjunto(doc.pdf_attachment_id), original)

    # -- Contabilidad ----------------------------------------------------

    def _factura(self):
        proveedor = self.env['res.partner'].create({'name': "Proveedor de Prueba", 'vat': RFC_EMISOR})
        return self.env['account.move'].create({
            'move_type': 'in_invoice', 'partner_id': proveedor.id, 'invoice_date': date(2026, 6, 15),
            'invoice_line_ids': [Command.create({'name': "Servicio", 'quantity': 1, 'price_unit': 1000})],
        })

    def test_al_ligar_con_una_factura_van_el_pdf_y_el_xml(self):
        doc = self._cfdi()
        self._generar()
        factura = self._factura()

        doc.write({'move_id': factura.id, 'match_state': 'manual', 'match_method': 'manual'})

        copia = self._pdfs_del_clip(factura)
        self.assertEqual(len(copia), 1)
        self.assertEqual(_bytes_de_adjunto(copia), _bytes_de_adjunto(doc.pdf_attachment_id))
        self.assertEqual(doc.dsi_pdf_copia_ids, copia)
        xml = self.env['ir.attachment'].search([
            ('res_model', '=', 'account.move'), ('res_id', '=', factura.id), ('name', '=ilike', '%.xml')])
        self.assertEqual(_bytes_de_adjunto(xml), _bytes_de_adjunto(doc.xml_attachment_id))

        # Volver a ligar no duplica nada.
        doc.write({'move_id': False})
        doc.write({'move_id': factura.id})
        self.assertEqual(len(self._pdfs_del_clip(factura)), 1)

    def test_ligado_antes_de_tener_pdf(self):
        """La conciliación liga al importar y el PDF se genera después: la
        copia se hace al generarlo."""
        doc = self._cfdi()
        factura = self._factura()
        doc.write({'move_id': factura.id, 'match_state': 'manual', 'match_method': 'manual'})
        self.assertFalse(self._pdfs_del_clip(factura))

        self._generar()
        self.assertEqual(doc.dsi_pdf_copia_ids, self._pdfs_del_clip(factura))

    def test_la_copia_sigue_al_pdf(self):
        doc = self._cfdi()
        factura = self._factura()
        with self._pdf_de_verdad():
            self._generar()
            doc.write({'move_id': factura.id, 'match_state': 'manual', 'match_method': 'manual'})
            copia = doc.dsi_pdf_copia_ids
            doc.sudo().write({'sat_status': 'canceled'})
            self._generar()
        self.assertEqual(doc.dsi_pdf_copia_ids, copia)
        self.assertIn("CANCELADOANTEELSAT", cfdi_pdf._texto_de_pdf(_bytes_de_adjunto(copia)),
                      "la copia de la factura también lleva la marca")

        # Llega el original: la copia queda con el original.
        original = pdf_con_texto(f"Original {doc.uuid}")
        self.env['ir.attachment'].create({
            'name': f"{doc.uuid}.pdf", 'raw': original, 'res_model': 'cfdi.document', 'res_id': doc.id,
        })
        self.assertEqual(_bytes_de_adjunto(doc.dsi_pdf_copia_ids), original)

    def test_bitacora_de_auditoria_agrega_en_vez_de_cambiar(self):
        """Con la bitácora restrictiva Odoo no deja cambiar el PDF de un
        asiento publicado: queda el anterior y se agrega el nuevo."""
        doc = self._cfdi()
        factura = self._factura()
        self._generar()
        doc.write({'move_id': factura.id, 'match_state': 'manual', 'match_method': 'manual'})
        anterior = doc.dsi_pdf_copia_ids

        escribir = type(self.env['ir.attachment']).write

        def no_se_deja(adjuntos, valores):
            if 'raw' in valores and any(adjunto.res_model == 'account.move' for adjunto in adjuntos):
                raise UserError("No se puede quitar parte de la bitácora de auditoría.")
            return escribir(adjuntos, valores)

        with patch.object(type(self.env['ir.attachment']), 'write', no_se_deja), self._pdf_de_verdad():
            doc.sudo().write({'sat_status': 'canceled'})
            self._generar()
        self.assertTrue(anterior.exists())
        self.assertNotIn(anterior, doc.dsi_pdf_copia_ids)
        self.assertEqual(self._pdfs_del_clip(factura), anterior | doc.dsi_pdf_copia_ids)

    def test_nomina_con_su_poliza(self):
        doc = self._cfdi(xml=nomina_xml)
        self.assertEqual(doc.move_type, 'N')
        cuentas = self.env['account.account'].search([
            ('company_ids', 'in', self.company.ids),
            ('account_type', 'not in', ('asset_receivable', 'liability_payable')),
        ], limit=2)
        diario = self.env['account.journal'].search(
            [('type', '=', 'general'), ('company_id', '=', self.company.id)], limit=1)
        poliza = self.env['account.move'].create({
            'move_type': 'entry', 'journal_id': diario.id, 'date': date(2026, 6, 15),
            'line_ids': [Command.create({'account_id': cuentas[0].id, 'debit': 8800}),
                         Command.create({'account_id': cuentas[1].id, 'credit': 8800})],
        })
        self._generar()
        doc.write({'move_id': poliza.id, 'match_state': 'manual', 'match_method': 'manual'})
        self.assertEqual(len(self._pdfs_del_clip(poliza)), 1)
        xmls = self.env['ir.attachment'].search([
            ('res_model', '=', 'account.move'), ('res_id', '=', poliza.id), ('name', '=ilike', '%.xml')])
        self.assertEqual(xmls, doc.dsi_poliza_attachment_id, "el XML de la nómina, una sola vez")

    def test_convertir_en_factura_lleva_el_pdf(self):
        """Convertir genera antes el PDF que falta y la factura lo recibe como
        adjunto principal (su vista previa)."""
        doc = self._cfdi()
        self.assertFalse(doc.pdf_attachment_id)
        doc.action_crear_factura_proveedor()
        factura = doc.move_id
        self.assertTrue(factura)
        self.assertTrue(doc.pdf_attachment_id)
        self.assertEqual(doc.dsi_pdf_copia_ids, self._pdfs_del_clip(factura))
        self.assertEqual(factura.message_main_attachment_id, doc.dsi_pdf_copia_ids)

    # -- Descargar PDF (ZIP) ---------------------------------------------

    def test_descargar_zip(self):
        docs = self._cfdi() | self._cfdi(nombre='mismo.xml')
        sin_xml = self._cfdi()
        sin_xml.write({'parse_state': 'error'})
        todos = docs | sin_xml

        accion = todos.action_descargar_pdf_zip()
        self.assertEqual(accion['type'], 'ir.actions.act_url')
        self.assertEqual(accion['url'], f"/dsi_cfdi_vault/pdf_zip/{','.join(map(str, todos.ids))}")
        self.assertTrue(all(docs.mapped('pdf_attachment_id')), "los que faltaban se generan antes")

        with zipfile.ZipFile(io.BytesIO(todos._zip_de_pdfs())) as archivo:
            nombres = archivo.namelist()
            self.assertEqual(len(nombres), 3)
            self.assertIn('mismo.pdf', nombres)
            self.assertIn(sin_xml.uuid, archivo.read("CFDI sin PDF.txt").decode())

    def _parametro(self, valor):
        """El tope del ZIP; Odoo 20 cambió set_param por accesores tipados."""
        cp = self.env['ir.config_parameter'].sudo()
        (cp.set_str if hasattr(cp, 'set_str') else cp.set_param)('dsi_cfdi_vault.pdf_zip_limite', valor)

    def test_tope_del_zip(self):
        docs = self._cfdi() | self._cfdi()
        self._parametro('1')
        with self.assertRaisesRegex(UserError, "como máximo 1"):
            docs.action_descargar_pdf_zip()
        self.assertFalse(docs.pdf_attachment_id, "no generó nada")

    def test_el_tope_por_omision_es_100(self):
        self.assertEqual(self.Doc._limite_del_zip(), 100)
        self.assertEqual(self.env.ref('dsi_cfdi_vault.parametro_pdf_zip_limite').value, '100',
                         "el parámetro se ve en Parámetros del sistema")
        self._parametro(False)
        self.assertEqual(self.Doc._limite_del_zip(), 100)
        self._parametro('no es número')
        self.assertEqual(self.Doc._limite_del_zip(), 100)


@tagged('post_install', '-at_install')
class TestDescargaDelPdf(HttpCase):
    """Las descargas de verdad, por HTTP: el campo «PDF» del formulario
    (/web/content) y «Descargar PDF (ZIP)». En 18 la descarga de un campo
    solo existe dentro de una petición, y en 20 cambian el campo del
    adjunto (raw) y dónde está content_disposition."""

    def test_campo_pdf_y_zip(self):
        empresa = self.env.company
        empresa.partner_id.vat = RFC_RECEPTOR
        uuid = 'FFFFFFFF-6666-4000-8000-000000000001'
        xml = self.env['ir.attachment'].create({'name': f'{uuid}.xml', 'raw': factura_xml(uuid)})
        doc = self.env['cfdi.document'].create({
            'company_id': empresa.id, 'direction': 'received', 'uuid': uuid, 'move_type': 'I',
            'currency_id': empresa.currency_id.id, 'xml_attachment_id': xml.id,
        })
        xml.write({'res_model': 'cfdi.document', 'res_id': doc.id})
        doc._asegurar_pdf()
        contenido = _bytes_de_adjunto(doc.pdf_attachment_id)
        self.assertTrue(contenido)

        self.authenticate('admin', 'admin')
        respuesta = self.url_open(
            f'/web/content?model=cfdi.document&id={doc.id}&field=pdf_archivo&filename_field=pdf_nombre&download=true')
        self.assertEqual(respuesta.status_code, 200)
        self.assertEqual(respuesta.content, contenido)
        self.assertIn(f'{uuid}.pdf', respuesta.headers['Content-Disposition'])

        respuesta = self.url_open(f'/dsi_cfdi_vault/pdf_zip/{doc.id}')
        self.assertEqual(respuesta.status_code, 200)
        self.assertEqual(respuesta.headers['Content-Type'], 'application/zip')
        with zipfile.ZipFile(io.BytesIO(respuesta.content)) as archivo:
            self.assertEqual(archivo.namelist(), [f'{uuid}.pdf'])
            self.assertEqual(archivo.read(f'{uuid}.pdf'), contenido)
