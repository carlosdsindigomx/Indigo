import io
import zipfile

from ..models.cfdi_conceptos import _bytes_de_adjunto
from ..models.cfdi_pdf import _UUID, _base_del_nombre, _texto_de_pdf
from odoo import _, api, fields, models


class CfdiImportWizard(models.TransientModel):
    _name = 'cfdi.import.wizard'
    _description = "Importar CFDI"

    company_id = fields.Many2one(
        'res.company', string="Empresa", required=True,
        default=lambda self: self.env.company)
    attachment_ids = fields.Many2many(
        'ir.attachment', string="Archivos (XML y PDF sueltos o un ZIP)")
    state = fields.Selection([
        ('draft', "Borrador"),
        ('done', "Terminado"),
    ], string="Estado", default='draft')
    result_ids = fields.One2many(
        'cfdi.import.wizard.line', 'wizard_id', string="Resultado")
    imported_count = fields.Integer(string="Importados", compute='_compute_counts')
    duplicate_count = fields.Integer(string="Duplicados", compute='_compute_counts')
    error_count = fields.Integer(string="Con error", compute='_compute_counts')
    pdf_count = fields.Integer(string="PDF adjuntados", compute='_compute_counts')

    @api.depends('result_ids.state')
    def _compute_counts(self):
        for wizard in self:
            wizard.imported_count = len(wizard.result_ids.filtered(lambda r: r.state == 'imported'))
            wizard.duplicate_count = len(wizard.result_ids.filtered(lambda r: r.state == 'duplicate'))
            wizard.error_count = len(wizard.result_ids.filtered(lambda r: r.state == 'error'))
            wizard.pdf_count = len(wizard.result_ids.filtered(lambda r: r.state == 'pdf'))

    def _collect_xml_files(self, extension='.xml'):
        """Return a list of (filename, bytes) from the uploaded attachments,
        expanding any .zip into its members with `extension` (.xml or .pdf).
        A damaged ZIP shows up once, with the XML files, as (name, None)."""
        files = []
        for attachment in self.attachment_ids:
            name = attachment.name or ''
            if name.lower().endswith('.zip'):
                try:
                    with zipfile.ZipFile(io.BytesIO(_bytes_de_adjunto(attachment))) as zf:
                        for member in zf.namelist():
                            if member.lower().endswith(extension):
                                files.append((member.rsplit('/', 1)[-1], zf.read(member)))
                except zipfile.BadZipFile:
                    if extension == '.xml':
                        files.append((name, None))
            elif name.lower().endswith(extension):
                files.append((name, _bytes_de_adjunto(attachment)))
        return files

    def action_import(self):
        self.ensure_one()
        self.env['dsi.license.client.state']._check_feature(
            'vault', _("importar CFDI"), self.company_id)
        self.result_ids.unlink()
        CfdiDocument = self.env['cfdi.document']
        company = self.company_id

        files = self._collect_xml_files()
        new_docs = CfdiDocument
        # El CFDI de cada XML (nuevo o el que ya estaba), por el nombre del
        # archivo sin extensión: así se encuentra el PDF que viene con él.
        por_nombre = {}
        for filename, xml_bytes in files:
            if xml_bytes is None:
                self._add_result(filename, 'error', _("El archivo ZIP está dañado o no se pudo leer."))
                continue

            vals = CfdiDocument._parse_cfdi_xml(xml_bytes)
            if vals.get('parse_state') == 'error':
                self._add_result(filename, 'error', vals.get('parse_error'))
                continue

            uuid = vals['uuid']
            existing = CfdiDocument.search([
                ('company_id', '=', company.id), ('uuid', '=', uuid),
            ], limit=1)
            if existing:
                por_nombre[_base_del_nombre(filename).lower()] = existing
                self._add_result(filename, 'duplicate', _("El UUID %s ya existe en la bóveda.", uuid),
                                  cfdi_document_id=existing.id)
                continue

            xml_attachment = self.env['ir.attachment'].create({
                'name': filename,
                'raw': xml_bytes,
                'mimetype': 'text/xml',
                'res_model': 'cfdi.document',
                'res_id': 0,
            })

            direction = CfdiDocument._direccion_para(company, vals.get('partner_rfc_issuer'))

            doc_vals = {
                'company_id': company.id,
                'direction': direction,
                'xml_attachment_id': xml_attachment.id,
                **{k: v for k, v in vals.items() if k != 'parse_state'},
            }
            if not doc_vals.get('currency_id'):
                doc_vals['currency_id'] = company.currency_id.id
            doc = CfdiDocument.create(doc_vals)
            xml_attachment.write({'res_id': doc.id})
            new_docs |= doc
            por_nombre[_base_del_nombre(filename).lower()] = doc
            self._add_result(filename, 'imported', _("Importado correctamente."), cfdi_document_id=doc.id)

        if new_docs:
            new_docs.action_match_automatically()
            # Después de guardar todo: un REP y la factura que paga pueden
            # venir en el mismo ZIP, en cualquier orden.
            new_docs._ligar_reps('rep')

        # Después de los XML: el PDF original de cada uno, si vino.
        for filename, pdf_bytes in self._collect_xml_files('.pdf'):
            self._importar_pdf(filename, pdf_bytes, por_nombre)

        self.state = 'done'
        return {
            'type': 'ir.actions.act_window',
            'res_model': self._name,
            'res_id': self.id,
            'view_mode': 'form',
            'target': 'new',
        }

    def _cfdi_del_pdf(self, filename, pdf_bytes, por_nombre):
        """El CFDI de un PDF del emisor: el del XML que se llama igual (en
        esta importación), o el único de la empresa cuyo folio fiscal trae el
        PDF en el nombre o, si no, en su texto. None si no se sabe."""
        doc = por_nombre.get(_base_del_nombre(filename).lower())
        if doc:
            return doc
        uuids = set(_UUID.findall(filename.upper())) or set(_UUID.findall(_texto_de_pdf(pdf_bytes)))
        if not uuids:
            return None
        docs = self.env['cfdi.document'].search([
            ('company_id', '=', self.company_id.id), ('uuid', 'in', list(uuids)),
        ])
        return docs if len(docs) == 1 else None

    def _importar_pdf(self, filename, pdf_bytes, por_nombre):
        """Un PDF que vino en la importación: el original del emisor de su
        CFDI. Si el CFDI tenía el que genera la Bóveda, este lo reemplaza; si
        ya tenía su original, no se duplica."""
        doc = self._cfdi_del_pdf(filename, pdf_bytes, por_nombre)
        if not doc:
            self._add_result(filename, 'error', _(
                "No se encontró el CFDI de este PDF: impórtalo junto con su XML, con el mismo nombre "
                "de archivo, o adjúntalo en el clip del CFDI."))
            return
        if doc.pdf_origin == 'original' and doc.pdf_attachment_id:
            self._add_result(filename, 'duplicate', _(
                "El CFDI %(uuid)s ya tiene su PDF original (%(nombre)s).",
                uuid=doc.uuid, nombre=doc.pdf_attachment_id.name), cfdi_document_id=doc.id)
            return
        adjunto = self.env['ir.attachment'].with_context(dsi_pdf_de_la_boveda=True).create({
            'name': filename,
            'raw': pdf_bytes,
            'mimetype': 'application/pdf',
            'res_model': 'cfdi.document',
            'res_id': doc.id,
        })
        doc._adoptar_pdf_original(adjunto)
        self._add_result(filename, 'pdf', _("PDF original adjuntado al CFDI %s.", doc.uuid),
                         cfdi_document_id=doc.id)

    def _add_result(self, name, state, message, cfdi_document_id=False):
        self.env['cfdi.import.wizard.line'].create({
            'wizard_id': self.id,
            'name': name,
            'state': state,
            'message': message,
            'cfdi_document_id': cfdi_document_id,
        })

    def action_view_imported(self):
        self.ensure_one()
        docs = self.result_ids.filtered(lambda r: r.cfdi_document_id).mapped('cfdi_document_id')
        return {
            'type': 'ir.actions.act_window',
            'name': "CFDI importados",
            'res_model': 'cfdi.document',
            'view_mode': 'list,form',
            'domain': [('id', 'in', docs.ids)],
        }


class CfdiImportWizardLine(models.TransientModel):
    _name = 'cfdi.import.wizard.line'
    _description = "Resultado de importación de CFDI"

    wizard_id = fields.Many2one('cfdi.import.wizard', required=True, ondelete='cascade')
    name = fields.Char(string="Archivo")
    state = fields.Selection([
        ('imported', "Importado"),
        ('pdf', "PDF adjuntado"),
        ('duplicate', "Duplicado"),
        ('error', "Error"),
    ], required=True)
    message = fields.Char(string="Detalle")
    cfdi_document_id = fields.Many2one('cfdi.document', string="CFDI")
