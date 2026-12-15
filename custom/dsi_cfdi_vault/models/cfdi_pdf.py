"""La representación impresa (PDF) de cada CFDI de la Bóveda.

Todo CFDI con su XML leído sin errores tiene su PDF en el clip de adjuntos y
en el campo «PDF», listo para descargarse, aunque haya llegado solo el XML
por la descarga masiva del SAT:

- Si el emisor mandó su PDF (en Importar CFDI, junto con el XML, o adjunto
  después en el clip), ese es el PDF del CFDI y la Bóveda no genera otro. Si
  ya había generado uno, lo borra.
- Si no, la Bóveda lo arma desde el XML (reporte dsi_cfdi_vault.
  report_cfdi_document): al llegar el CFDI se queda «por generar» y la tarea
  programada lo genera en segundo plano, en tandas; al abrir el CFDI, al
  descargarlo en ZIP o al convertirlo en factura se genera en el momento si
  aún no está. Los CFDI que ya estaban en la Bóveda antes de esto no se
  generan todos de golpe: cada uno al abrirlo o descargarlo.
- Si el SAT lo da por cancelado, el PDF generado se vuelve a generar con la
  marca de agua «CANCELADO ANTE EL SAT» en cada página. El original del
  emisor no se toca.
- Al ligar el CFDI con una factura, la póliza de su nómina o el asiento de
  su pago, el PDF se copia al clip de ese asiento, con el XML si el asiento
  no lo tiene. Si después el PDF cambia (la marca de cancelado, o llega el
  original), sus copias se actualizan.
"""
import base64
import io
import logging
import math
import re
import time
import zipfile
from datetime import timedelta

from odoo import Command, _, api, fields, models
from odoo.exceptions import UserError
from odoo.tools import split_every

from odoo.addons.dsi_license_client.models.dsi_license_client_state import _param

from .cfdi_conceptos import _bytes_de_adjunto
from .cfdi_document import ERRORES_DE_CONCURRENCIA
from .cfdi_pdf_datos import datos_para_pdf

_logger = logging.getLogger(__name__)

REPORTE_PDF = 'dsi_cfdi_vault.action_report_cfdi_pdf'
TAREA_DE_PDFS = 'dsi_cfdi_vault.ir_cron_generar_pdfs'

TEXTO_CANCELADO = "CANCELADO ANTE EL SAT"

# La tarea programada genera en tandas: Odoo.sh corta una tarea a los 120 s.
# Si al terminar una tanda quedan pendientes, la siguiente arranca a los
# MINUTOS_ENTRE_TANDAS_PDF (en 18 no sirve _trigger() a «ahora» desde la
# propia tarea). Cada llamada a wkhtmltopdf lleva hasta PDF_POR_LLAMADA CFDI:
# lo que tarda es arrancarlo, no cada página.
SEGUNDOS_POR_TANDA_PDF = 45
MINUTOS_ENTRE_TANDAS_PDF = 2
PDF_POR_LLAMADA = 20

# Tope de «Descargar PDF (ZIP)», cambiable con este parámetro del sistema.
PARAMETRO_LIMITE_ZIP = 'dsi_cfdi_vault.pdf_zip_limite'
LIMITE_ZIP_POR_OMISION = 100

# Una sola petición de la tarea por transacción, aunque se guarden miles de
# CFDI (la descarga del SAT los crea uno por uno).
LLAVE_DEL_PRECOMMIT = 'dsi_cfdi_vault.pdfs_por_generar'

_ESPACIOS = re.compile(r'\s+')
_UUID = re.compile(r'[0-9A-F]{8}-[0-9A-F]{4}-[0-9A-F]{4}-[0-9A-F]{4}-[0-9A-F]{12}')


# ---------------------------------------------------------------------------
# PDF: leer el texto y poner la marca de agua, igual en 18, 19 y 20
# ---------------------------------------------------------------------------
# Odoo trae pypdf (o PyPDF2) envuelto en odoo.tools.pdf. Los nombres nuevos
# (pages, mediabox, merge_page) y los viejos (getPage, mediaBox, mergePage)
# conviven según la versión instalada: se prueban los nuevos primero.

def _es_pdf(contenido):
    return bool(contenido) and contenido[:1024].lstrip().startswith(b'%PDF')


def _paginas_de(lector):
    if hasattr(lector, 'pages'):
        return list(lector.pages)
    return [lector.getPage(numero) for numero in range(lector.getNumPages())]


def _medidas_de(pagina):
    caja = getattr(pagina, 'mediabox', None) or pagina.mediaBox
    if hasattr(caja, 'width'):
        return float(abs(caja.width)), float(abs(caja.height))
    return float(abs(caja.getWidth())), float(abs(caja.getHeight()))


def _texto_de_pdf(contenido, paginas=2):
    """El texto de las primeras páginas, en mayúsculas y sin espacios (un
    folio fiscal puede salir partido en dos renglones). Vacío si no se puede
    leer: un PDF escaneado o protegido simplemente no dice nada."""
    if not _es_pdf(contenido):
        return ''
    try:
        from odoo.tools.pdf import PdfFileReader  # noqa: PLC0415
        lector = PdfFileReader(io.BytesIO(contenido), strict=False)
        textos = []
        for pagina in _paginas_de(lector)[:paginas]:
            extraer = getattr(pagina, 'extract_text', None) or pagina.extractText
            textos.append(extraer() or '')
    except Exception:  # pylint: disable=broad-except
        return ''
    return _ESPACIOS.sub('', ''.join(textos)).upper()


def _con_marca_de_cancelado(contenido):
    """El mismo PDF con «CANCELADO ANTE EL SAT» en diagonal, en rojo
    translúcido, sobre cada página. Se pone sobre el PDF ya hecho y no en el
    HTML del reporte: así sale en todas las páginas, sea cual sea el largo
    del comprobante. Lo que no es PDF (el HTML que da Odoo en las pruebas)
    se regresa igual."""
    if not _es_pdf(contenido):
        return contenido
    from reportlab.lib.colors import Color  # noqa: PLC0415
    from reportlab.pdfbase.pdfmetrics import stringWidth  # noqa: PLC0415
    from reportlab.pdfgen import canvas  # noqa: PLC0415

    from odoo.tools.pdf import PdfFileReader, PdfFileWriter  # noqa: PLC0415

    paginas = _paginas_de(PdfFileReader(io.BytesIO(contenido), strict=False))
    marcas = io.BytesIO()
    lienzo = canvas.Canvas(marcas)
    for pagina in paginas:
        ancho, alto = _medidas_de(pagina)
        lienzo.setPageSize((ancho, alto))
        tamano = 0.7 * math.hypot(ancho, alto) / stringWidth(TEXTO_CANCELADO, 'Helvetica-Bold', 1)
        lienzo.saveState()
        lienzo.translate(ancho / 2, alto / 2)
        lienzo.rotate(math.degrees(math.atan2(alto, ancho)))
        lienzo.setFillColor(Color(0.8, 0, 0, alpha=0.28))
        lienzo.setFont('Helvetica-Bold', tamano)
        lienzo.drawCentredString(0, -0.35 * tamano, TEXTO_CANCELADO)
        lienzo.restoreState()
        lienzo.showPage()
    lienzo.save()

    escritor = PdfFileWriter()
    agregar = getattr(escritor, 'add_page', None) or escritor.addPage
    for pagina, marca in zip(paginas, _paginas_de(PdfFileReader(marcas, strict=False))):
        agregar(pagina)
        nueva = escritor.pages[-1] if hasattr(escritor, 'pages') else escritor.getPage(escritor.getNumPages() - 1)
        # Como add_banner de Odoo: las anotaciones (ligas) a veces impiden mezclar.
        if '/Annots' in nueva:
            del nueva['/Annots']
        (getattr(nueva, 'merge_page', None) or nueva.mergePage)(marca)
        comprimir = getattr(nueva, 'compress_content_streams', None) or getattr(nueva, 'compressContentStreams', None)
        if comprimir:
            comprimir()
    salida = io.BytesIO()
    escritor.write(salida)
    # Mezclar deja en el escritor una copia sin comprimir de cada página que
    # ya nadie usa, y aun así se escribe: el PDF pesaba ocho veces más.
    # Copiar las páginas a un escritor nuevo solo lleva lo que usan.
    limpio = PdfFileWriter()
    agregar = getattr(limpio, 'add_page', None) or limpio.addPage
    for pagina in _paginas_de(PdfFileReader(io.BytesIO(salida.getvalue()), strict=False)):
        agregar(pagina)
    salida = io.BytesIO()
    limpio.write(salida)
    return salida.getvalue()


def _base_del_nombre(nombre):
    """El nombre de un archivo sin carpeta ni extensión."""
    nombre = (nombre or '').rsplit('/', 1)[-1]
    return nombre.rsplit('.', 1)[0] if '.' in nombre else nombre


class CfdiDocument(models.Model):
    _inherit = 'cfdi.document'

    pdf_origin = fields.Selection([
        ('original', "Original del emisor"),
        ('generated', "Generado desde el XML"),
    ], string="Origen del PDF", readonly=True, copy=False,
        help="Original del emisor: el PDF que llegó con el XML (Importar CFDI) o que alguien adjuntó "
             "en el clip. Generado desde el XML: la representación impresa que arma la Bóveda con lo que "
             "dice el XML, cuando no hay original.")
    # El campo «PDF» del formulario: descarga con un clic el adjunto del PDF.
    pdf_archivo = fields.Binary(string="PDF", related='pdf_attachment_id.datas', readonly=True)
    pdf_nombre = fields.Char(string="Nombre del PDF", related='pdf_attachment_id.name', readonly=True)
    pdf_marca_cancelado = fields.Boolean(
        string="PDF con marca de cancelado", readonly=True, copy=False,
        help="El PDF generado lleva la marca de agua «CANCELADO ANTE EL SAT».")
    pdf_pendiente = fields.Boolean(
        string="PDF por generar", readonly=True, copy=False, index=True,
        help="La tarea programada «Bóveda CFDI: generar PDF de los CFDI» lo genera en segundo plano.")
    pdf_error = fields.Text(string="Error al generar el PDF", readonly=True, copy=False)
    # Las copias del PDF que la Bóveda dejó en la contabilidad (factura,
    # póliza de nómina, asiento del pago), para actualizarlas si el PDF cambia.
    dsi_pdf_copia_ids = fields.Many2many(
        'ir.attachment', 'dsi_cfdi_document_pdf_copia_rel', 'cfdi_document_id', 'attachment_id',
        string="Copias del PDF en la contabilidad", readonly=True, copy=False)

    def _auto_init(self):
        """Al actualizar: el PDF que alguien ya había puesto a mano en un
        CFDI es el original."""
        from odoo.tools import sql  # noqa: PLC0415
        nueva = not sql.column_exists(self.env.cr, self._table, 'pdf_origin')
        resultado = super()._auto_init()
        if nueva:
            self.env.cr.execute("""
                UPDATE cfdi_document SET pdf_origin = 'original'
                 WHERE pdf_attachment_id IS NOT NULL
            """)
        return resultado

    # -------------------------------------------------------------------
    # Cuándo se genera
    # -------------------------------------------------------------------

    @api.model_create_multi
    def create(self, vals_list):
        """Un CFDI nuevo leído sin errores queda con su PDF por generar, salvo
        que llegue con el suyo. La tarea programada corre al confirmar la
        transacción."""
        por_generar = False
        for vals in vals_list:
            if vals.get('pdf_attachment_id'):
                vals.setdefault('pdf_origin', 'original')
            elif vals.get('parse_state', 'ok') == 'ok':
                vals.setdefault('pdf_pendiente', True)
                por_generar = True
        docs = super().create(vals_list)
        if por_generar:
            self._programar_pdfs()
        return docs

    def write(self, vals):
        """- Un PDF elegido a mano en el campo es el original.
        - Si cambia el estatus SAT, el PDF generado se vuelve a generar con o
          sin la marca de cancelado.
        - Al ligar el CFDI con un asiento, el PDF se copia a ese asiento."""
        if 'pdf_attachment_id' in vals and not self.env.context.get('dsi_pdf_de_la_boveda'):
            vals = dict(vals, pdf_origin='original' if vals['pdf_attachment_id'] else False,
                        pdf_marca_cancelado=False, pdf_pendiente=False, pdf_error=False)
        resultado = super().write(vals)
        if 'sat_status' in vals:
            self._pedir_pdf_con_su_marca()
        if vals.get('move_id'):
            self._copiar_pdf_a_contabilidad()
        return resultado

    def web_read(self, specification):
        """Al abrir el CFDI, su PDF si aún no lo tiene (o si le falta o le
        sobra la marca de cancelado). Solo en el formulario, que es el único
        que pide `pdf_archivo`: las listas no generan nada. Un error aquí no
        impide abrirlo: queda en «Error al generar el PDF»."""
        if len(self) == 1 and 'pdf_archivo' in specification and not self.env.context.get('dsi_sin_pdf_al_abrir'):
            try:
                with self.env.cr.savepoint():
                    self._asegurar_pdf()
            except ERRORES_DE_CONCURRENCIA as error:
                _logger.info("El PDF del CFDI id=%s se genera en otra transacción (%s).", self.id, type(error).__name__)
            except Exception:  # pylint: disable=broad-except
                _logger.exception("No se pudo generar el PDF al abrir el CFDI id=%s", self.id)
        return super().web_read(specification)

    # web_read es de solo lectura en Odoo (@api.readonly): con una réplica de
    # la base, el formulario se leería en ella y guardar el PDF fallaría. El
    # controlador busca `_readonly` recorriendo las clases del modelo y toma
    # el primero que encuentra (18, 19 y 20): este.
    web_read._readonly = False

    def _pedir_pdf_con_su_marca(self):
        """Los PDF generados cuyo estatus SAT ya no corresponde a su marca de
        cancelado, a la tarea programada. Los originales no se tocan."""
        por_regenerar = self.sudo().filtered(
            lambda d: d.pdf_origin == 'generated' and d.pdf_attachment_id and not d.pdf_pendiente
            and d.pdf_marca_cancelado != (d.sat_status == 'canceled'))
        if por_regenerar:
            por_regenerar.with_context(dsi_pdf_de_la_boveda=True).write({'pdf_pendiente': True})
            self._programar_pdfs()

    @api.model
    def _programar_pdfs(self, minutos=0):
        """Pide que la tarea de los PDF corra pronto: al confirmar la
        transacción (una vez, aunque se hayan guardado miles de CFDI) o
        dentro de `minutos`."""
        if minutos:
            cron = self.env.ref(TAREA_DE_PDFS, raise_if_not_found=False)
            if cron:
                cron.sudo()._trigger(fields.Datetime.now() + timedelta(minutes=minutos))
            return
        precommit = self.env.cr.precommit
        if not precommit.data.get(LLAVE_DEL_PRECOMMIT):
            precommit.data[LLAVE_DEL_PRECOMMIT] = True
            precommit.add(self.sudo()._lanzar_tarea_de_pdfs)

    @api.model
    def _lanzar_tarea_de_pdfs(self):
        self.env.cr.precommit.data.pop(LLAVE_DEL_PRECOMMIT, None)
        cron = self.env.ref(TAREA_DE_PDFS, raise_if_not_found=False)
        if cron:
            cron.sudo()._trigger()

    @api.model
    def _cron_generar_pdfs(self):
        """Genera los PDF por generar, los más recientes primero, en tandas
        de SEGUNDOS_POR_TANDA_PDF con commit entre llamadas. Un CFDI que falla
        no detiene a los demás: queda con su error y ya no se reintenta aquí
        (sí al abrirlo)."""
        Docs = self.sudo().with_context(active_test=False)
        fin_de_la_tanda = time.monotonic() + SEGUNDOS_POR_TANDA_PDF
        while True:
            llamada = Docs.search([('pdf_pendiente', '=', True)], limit=PDF_POR_LLAMADA, order='id desc')
            if not llamada:
                return
            try:
                with self.env.cr.savepoint():
                    llamada._generar_pdfs()
            except ERRORES_DE_CONCURRENCIA as error:
                _logger.info("PDF de los CFDI: choque con otra transacción (%s); sigue en la siguiente tanda.",
                             type(error).__name__)
                self._programar_pdfs(MINUTOS_ENTRE_TANDAS_PDF)
                return
            except Exception as error:  # pylint: disable=broad-except
                # Lo inesperado no deja la tarea atorada en los mismos CFDI.
                _logger.exception("PDF de los CFDI: falló la llamada de los CFDI %s", llamada.ids)
                llamada.with_context(dsi_pdf_de_la_boveda=True).write({'pdf_pendiente': False, 'pdf_error': str(error)})
            # Lo que no se pudo terminar no se vuelve a intentar en esta corrida.
            llamada.filtered('pdf_pendiente').with_context(dsi_pdf_de_la_boveda=True).write({'pdf_pendiente': False})
            faltan = Docs.search_count([('pdf_pendiente', '=', True)])
            self.env['dsi.cfdi.inconsistency']._avance_del_cron(len(llamada), faltan)
            if faltan and time.monotonic() > fin_de_la_tanda:
                self._programar_pdfs(MINUTOS_ENTRE_TANDAS_PDF)
                return

    # -------------------------------------------------------------------
    # Generar
    # -------------------------------------------------------------------

    def _necesita_pdf(self):
        """Sin PDF, o con el generado y una marca de cancelado que ya no
        corresponde a su estatus SAT. El original del emisor nunca."""
        self.ensure_one()
        if self.parse_state != 'ok' or not self.xml_attachment_id:
            return False
        if not self.pdf_attachment_id:
            return True
        return self.pdf_origin == 'generated' and self.pdf_marca_cancelado != (self.sat_status == 'canceled')

    def _asegurar_pdf(self):
        """El PDF de estos CFDI, ya: los que lo necesitan se generan en el
        momento (al abrir, al descargar el ZIP, al convertir en factura)."""
        por_generar = self.sudo().with_context(active_test=False).exists().filtered(lambda d: d._necesita_pdf())
        if por_generar:
            por_generar._generar_pdfs()

    def _generar_pdfs(self):
        """Genera (o vuelve a generar) el PDF de estos CFDI desde su XML y lo
        deja en su clip. Antes busca en el clip el original del emisor: si
        está, lo usa y no genera nada. No lanza por un CFDI que falla: queda
        con «Error al generar el PDF»."""
        docs = self.sudo().with_context(active_test=False).exists()
        sin_trabajo = docs.filtered(lambda d: not d._necesita_pdf())
        sin_trabajo.filtered('pdf_pendiente').with_context(dsi_pdf_de_la_boveda=True).write({'pdf_pendiente': False})
        docs -= sin_trabajo
        docs -= docs._adoptar_pdfs_del_clip()
        for ids in split_every(PDF_POR_LLAMADA, docs.ids):
            lote = docs.browse(ids)
            contenidos, errores = lote._renderizar_pdfs()
            for doc in lote:
                if doc.id in contenidos:
                    doc._guardar_pdf_generado(contenidos[doc.id])
                else:
                    doc._registrar_error_de_pdf(errores.get(doc.id) or _("No se pudo generar el PDF."))

    def _renderizar_pdfs(self):
        """({id: contenido}, {id: error}). Todos en una sola llamada a
        wkhtmltopdf; si esa falla, uno por uno, para que un XML raro no deje
        sin PDF a los demás."""
        try:
            with self.env.cr.savepoint():
                contenidos = self._pdfs_en_una_llamada()
        except Exception as error:  # pylint: disable=broad-except
            if len(self) == 1:
                _logger.warning("No se pudo generar el PDF del CFDI %s: %s", self.uuid, error)
                return {}, {self.id: str(error)}
            contenidos = {}
        errores = {}
        for doc in self.filtered(lambda d: d.id not in contenidos):
            try:
                with self.env.cr.savepoint():
                    contenidos.update(doc._pdfs_en_una_llamada())
            except Exception as error:  # pylint: disable=broad-except
                _logger.warning("No se pudo generar el PDF del CFDI %s: %s", doc.uuid, error)
                errores[doc.id] = str(error)
        return contenidos, errores

    def _pdfs_en_una_llamada(self):
        """{id: contenido} con el reporte de la Bóveda. Odoo separa el PDF de
        varios CFDI por su índice (un <h1> por CFDI); si no puede, lo regresa
        entero y aquí faltan ids, que se repiten uno por uno.

        Sin wkhtmltopdf (en las pruebas de Odoo) el reporte sale en HTML."""
        Reporte = self.env['ir.actions.report'].sudo()
        contenido, tipo = Reporte._pre_render_qweb_pdf(REPORTE_PDF, res_ids=self.ids)
        if tipo == 'pdf':
            return {
                res_id: datos['stream'].getvalue()
                for res_id, datos in contenido.items()
                if res_id in self.ids and datos.get('stream')
            }
        if len(self) == 1:
            return {self.id: contenido}
        return {doc.id: Reporte._render_qweb_html(REPORTE_PDF, doc.ids)[0] for doc in self}

    def _nombre_del_pdf(self):
        """El nombre del XML con .pdf, para que en el clip queden juntos."""
        self.ensure_one()
        return f"{_base_del_nombre(self.xml_attachment_id.name) or self.uuid}.pdf"

    def _guardar_pdf_generado(self, contenido):
        """Deja el PDF generado en el clip y en el campo, con la marca de
        cancelado si el SAT lo canceló. Si ya había uno generado, se reemplaza
        su contenido (el mismo adjunto); el original del emisor no se toca.
        Después, sus copias en la contabilidad."""
        self.ensure_one()
        cancelado = self.sat_status == 'canceled'
        if cancelado:
            try:
                contenido = _con_marca_de_cancelado(contenido)
            except Exception as error:  # pylint: disable=broad-except
                _logger.warning("No se pudo poner la marca de cancelado al PDF del CFDI %s: %s", self.uuid, error)
                self._registrar_error_de_pdf(_("No se pudo poner la marca de cancelado: %s", error))
                return
        valores = {'name': self._nombre_del_pdf(), 'raw': contenido, 'mimetype': 'application/pdf'}
        Adjunto = self.env['ir.attachment'].sudo().with_context(no_document=True, dsi_pdf_de_la_boveda=True)
        anterior = self.pdf_attachment_id if self.pdf_origin == 'generated' else Adjunto
        if anterior and anterior.res_model == self._name and anterior.res_id == self.id:
            anterior.with_context(dsi_pdf_de_la_boveda=True).write(valores)
            adjunto = anterior
        else:
            adjunto = Adjunto.create(dict(valores, res_model=self._name, res_id=self.id,
                                          company_id=self.company_id.id))
        self.with_context(dsi_pdf_de_la_boveda=True).write({
            'pdf_attachment_id': adjunto.id,
            'pdf_origin': 'generated',
            'pdf_marca_cancelado': cancelado,
            'pdf_pendiente': False,
            'pdf_error': False,
        })
        self._actualizar_copias_del_pdf()
        self._copiar_pdf_a_contabilidad()

    def _registrar_error_de_pdf(self, mensaje):
        self.with_context(dsi_pdf_de_la_boveda=True).write({'pdf_pendiente': False, 'pdf_error': mensaje})

    def _datos_del_pdf(self):
        """Lo que muestra el reporte: lo que dice el XML (cfdi_pdf_datos), el
        código QR y si el SAT lo canceló."""
        self.ensure_one()
        try:
            datos = datos_para_pdf(self._get_xml_root())
        except ValueError as error:
            raise UserError(_("No se puede armar el PDF del CFDI %(uuid)s: %(error)s",
                              uuid=self.uuid, error=error)) from error
        datos['qr'] = self._qr_como_imagen(datos['url_verificacion'])
        datos['cancelado'] = self.sat_status == 'canceled'
        return datos

    @api.model
    def _qr_como_imagen(self, contenido):
        """El código QR dentro del HTML (data URI), sin que wkhtmltopdf tenga
        que pedirlo a /report/barcode. En PNG, como los reportes de Odoo; si
        reportlab no tiene con qué dibujar PNG (le falta rlPyCairo, como en un
        entorno instalado con pip en macOS), en SVG, que no lo necesita."""
        try:
            png = self.env['ir.actions.report'].barcode(
                'QR', contenido, width=360, height=360, barBorder=0, barLevel='M')
            return 'data:image/png;base64,' + base64.b64encode(png).decode()
        except Exception:  # pylint: disable=broad-except
            from reportlab.graphics import renderSVG  # noqa: PLC0415
            from reportlab.graphics.barcode import createBarcodeDrawing  # noqa: PLC0415
            dibujo = createBarcodeDrawing('QR', value=contenido, width=360, height=360, barBorder=0, barLevel='M')
            return 'data:image/svg+xml;base64,' + base64.b64encode(renderSVG.drawToString(dibujo).encode()).decode()

    # -------------------------------------------------------------------
    # El PDF original del emisor
    # -------------------------------------------------------------------

    def _es_pdf_del_cfdi(self, adjunto, contenido=None):
        """Si un PDF del clip es la representación impresa de este CFDI: se
        llama como su XML, trae el folio fiscal en el nombre o lo dice en su
        texto. Cualquier otro PDF (una orden de compra, una evidencia) es solo
        un adjunto más y no reemplaza al generado."""
        self.ensure_one()
        uuid = (self.uuid or '').upper()
        nombre = (adjunto.name or '').upper()
        if uuid and uuid in nombre.replace(' ', ''):
            return True
        base_del_xml = _base_del_nombre(self.xml_attachment_id.name).upper()
        if base_del_xml and _base_del_nombre(nombre) == base_del_xml:
            return True
        if contenido is None:
            contenido = _bytes_de_adjunto(adjunto)
        return bool(uuid) and uuid in _texto_de_pdf(contenido)

    @api.model
    def _recibir_pdfs_del_clip(self, adjuntos):
        """Los PDF que alguien adjuntó en el clip de un CFDI (ir.attachment).
        Si es el original y el CFDI no tenía uno, pasa a ser su PDF."""
        for adjunto in adjuntos.sudo():
            doc = self.sudo().with_context(active_test=False).browse(adjunto.res_id).exists()
            if not doc or doc.pdf_attachment_id == adjunto:
                continue
            if doc.pdf_origin == 'original' and doc.pdf_attachment_id:
                continue
            if doc._es_pdf_del_cfdi(adjunto):
                doc._adoptar_pdf_original(adjunto)

    def _adoptar_pdfs_del_clip(self):
        """Antes de generar: el original que ya esté en el clip (adjuntado
        antes de que la Bóveda hiciera PDF, o que no se reconoció al subirlo).
        Devuelve los CFDI que quedaron con él."""
        sin_pdf = self.filtered(lambda d: not d.pdf_attachment_id)
        if not sin_pdf:
            return self.browse()
        adjuntos = self.env['ir.attachment'].sudo().search([
            ('res_model', '=', self._name), ('res_id', 'in', sin_pdf.ids),
            ('mimetype', '=', 'application/pdf'),
        ], order='id')
        adoptados = self.browse()
        for doc in sin_pdf:
            adjunto = next((a for a in adjuntos if a.res_id == doc.id and doc._es_pdf_del_cfdi(a)), None)
            if adjunto:
                doc._adoptar_pdf_original(adjunto)
                adoptados |= doc
        return adoptados

    def _adoptar_pdf_original(self, adjunto):
        """`adjunto` (ya en el clip de este CFDI) pasa a ser su PDF. El que
        había generado la Bóveda se borra: no se duplica."""
        self.ensure_one()
        doc = self.sudo()
        generado = doc.pdf_attachment_id if doc.pdf_origin == 'generated' else self.env['ir.attachment']
        doc.with_context(dsi_pdf_de_la_boveda=True).write({
            'pdf_attachment_id': adjunto.id,
            'pdf_origin': 'original',
            'pdf_marca_cancelado': False,
            'pdf_pendiente': False,
            'pdf_error': False,
        })
        if generado and generado != adjunto and generado.res_model == self._name and generado.res_id == self.id:
            generado.unlink()
        doc._actualizar_copias_del_pdf()
        doc._copiar_pdf_a_contabilidad()

    # -------------------------------------------------------------------
    # Copias en la contabilidad
    # -------------------------------------------------------------------

    def _copiar_pdf_a_contabilidad(self):
        """Una copia del PDF en el clip del asiento ligado (la factura, la
        póliza de la nómina o el asiento del pago), junto con el XML si ese
        asiento no lo tiene. Como las copias del XML: sin mensaje, con
        `no_document`, solo en un asiento de la misma empresa, y si el asiento
        ya tiene un adjunto con el mismo contenido se usa ese. Si el CFDI aún
        no tiene PDF, la copia se hace al generarlo."""
        Adjunto = self.env['ir.attachment'].sudo().with_context(no_document=True)
        for doc in self.sudo().with_context(active_test=False).filtered(
                lambda d: d.move_id and d.pdf_attachment_id and d.move_id.company_id == d.company_id):
            asiento = doc.move_id
            if doc.dsi_pdf_copia_ids.filtered(lambda a, m=asiento: a.res_model == 'account.move' and a.res_id == m.id):
                continue
            contenido = _bytes_de_adjunto(doc.pdf_attachment_id)
            if not contenido:
                continue
            copia = Adjunto.search([
                ('res_model', '=', 'account.move'), ('res_id', '=', asiento.id),
                ('checksum', '=', Adjunto._compute_checksum(contenido)),
            ], limit=1) or Adjunto.create({
                'name': doc.pdf_attachment_id.name or f"{doc.uuid}.pdf",
                'raw': contenido,
                'mimetype': 'application/pdf',
                'res_model': 'account.move',
                'res_id': asiento.id,
                'company_id': asiento.company_id.id,
            })
            doc.dsi_pdf_copia_ids = [Command.link(copia.id)]
            doc._copiar_xml_a_su_asiento(asiento)

    def _copiar_xml_a_su_asiento(self, asiento):
        """El XML junto al PDF, si el asiento no lo tiene ya: la factura que
        lleva su folio fiscal (importada o timbrada por Odoo, o convertida
        desde la Bóveda) ya tiene su CFDI, y la póliza de una nómina recibe su
        copia en _copiar_xml_de_nomina_a_su_poliza."""
        self.ensure_one()
        if self.move_type == 'N' or (asiento.l10n_mx_edi_cfdi_uuid or '').upper() == (self.uuid or '').upper():
            return
        contenido = _bytes_de_adjunto(self.xml_attachment_id)
        if not contenido:
            return
        Adjunto = self.env['ir.attachment'].sudo().with_context(no_document=True)
        if Adjunto.search_count([
                ('res_model', '=', 'account.move'), ('res_id', '=', asiento.id),
                ('checksum', '=', Adjunto._compute_checksum(contenido))], limit=1):
            return
        Adjunto.create({
            'name': self.xml_attachment_id.name or f"{self.uuid}.xml",
            'raw': contenido,
            'mimetype': 'application/xml',
            'res_model': 'account.move',
            'res_id': asiento.id,
            'company_id': asiento.company_id.id,
        })

    def _actualizar_copias_del_pdf(self):
        """Las copias en la contabilidad, con el PDF de ahora (la marca de
        cancelado, o el original que llegó después). Con la bitácora de
        auditoría restrictiva Odoo no deja cambiar el PDF de un asiento
        publicado: ahí la anterior se queda y se agrega la nueva."""
        self.ensure_one()
        doc = self.sudo()
        pdf = doc.pdf_attachment_id
        contenido = _bytes_de_adjunto(pdf) if pdf else b''
        if not contenido or not doc.dsi_pdf_copia_ids:
            return
        Adjunto = self.env['ir.attachment'].sudo().with_context(no_document=True)
        suma = Adjunto._compute_checksum(contenido)
        for copia in doc.dsi_pdf_copia_ids.filtered(lambda a: a.checksum != suma):
            try:
                with self.env.cr.savepoint():
                    copia.write({'raw': contenido, 'name': pdf.name})
            except UserError:
                nueva = Adjunto.create({
                    'name': pdf.name,
                    'raw': contenido,
                    'mimetype': 'application/pdf',
                    'res_model': copia.res_model,
                    'res_id': copia.res_id,
                    'company_id': copia.company_id.id,
                })
                doc.dsi_pdf_copia_ids = [Command.unlink(copia.id), Command.link(nueva.id)]

    # -------------------------------------------------------------------
    # Descargar PDF (ZIP)
    # -------------------------------------------------------------------

    @api.model
    def _limite_del_zip(self):
        valor = _param(self.env, PARAMETRO_LIMITE_ZIP)
        try:
            return max(1, int(valor)) if valor else LIMITE_ZIP_POR_OMISION
        except ValueError:
            return LIMITE_ZIP_POR_OMISION

    def action_descargar_pdf_zip(self):
        """«Descargar PDF (ZIP)» (Acciones en la lista): un ZIP con el PDF de
        cada CFDI seleccionado, hasta el tope del parámetro
        dsi_cfdi_vault.pdf_zip_limite. Los que aún no tienen PDF se generan
        antes; los que no se pudieron, se listan en un TXT dentro del ZIP."""
        if not self:
            raise UserError(_("Selecciona los CFDI cuyo PDF quieres descargar."))
        limite = self._limite_del_zip()
        if len(self) > limite:
            raise UserError(_(
                "Seleccionaste %(cuantos)s CFDI y el ZIP lleva como máximo %(limite)s. Descárgalos en "
                "partes (el tope se cambia con el parámetro del sistema %(parametro)s).",
                cuantos=len(self), limite=limite, parametro=PARAMETRO_LIMITE_ZIP))
        self._asegurar_pdf()
        return {
            'type': 'ir.actions.act_url',
            'url': f"/dsi_cfdi_vault/pdf_zip/{','.join(str(doc_id) for doc_id in self.ids)}",
            'target': 'download',
        }

    def _zip_de_pdfs(self):
        """El ZIP: el PDF de cada CFDI con el nombre de su adjunto (sin
        repetir nombres) y, si alguno no tiene, «CFDI sin PDF.txt» con su
        folio fiscal y el motivo."""
        buffer = io.BytesIO()
        usados, sin_pdf = set(), []
        with zipfile.ZipFile(buffer, 'w', compression=zipfile.ZIP_DEFLATED) as archivo:
            for doc in self.sudo():
                contenido = _bytes_de_adjunto(doc.pdf_attachment_id) if doc.pdf_attachment_id else b''
                if not contenido:
                    sin_pdf.append(f"{doc.uuid}: {doc.pdf_error or _('sin PDF')}")
                    continue
                nombre = doc.pdf_attachment_id.name or f"{doc.uuid}.pdf"
                base, numero = _base_del_nombre(nombre), 2
                while nombre.lower() in usados:
                    nombre, numero = f"{base}-{numero}.pdf", numero + 1
                usados.add(nombre.lower())
                archivo.writestr(nombre, contenido)
            if sin_pdf:
                archivo.writestr(_("CFDI sin PDF.txt"), "\n".join(sin_pdf) + "\n")
        return buffer.getvalue()


class ReporteCfdi(models.AbstractModel):
    """Los valores del reporte dsi_cfdi_vault.report_cfdi_document: lo que dice
    el XML de cada CFDI (cfdi.document._datos_del_pdf)."""
    _name = 'report.dsi_cfdi_vault.report_cfdi_document'
    _description = "Representación impresa del CFDI"

    @api.model
    def _get_report_values(self, docids, data=None):
        docs = self.env['cfdi.document'].browse(docids)
        return {
            'doc_ids': docids,
            'doc_model': 'cfdi.document',
            'docs': docs,
            'datos': {doc.id: doc._datos_del_pdf() for doc in docs},
        }
