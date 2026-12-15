from odoo import api, models


class IrAttachment(models.Model):
    """Un PDF que alguien adjunta en el clip de un CFDI de la Bóveda puede ser
    el original del emisor: si lo es, pasa a ser el PDF del CFDI y el que
    había generado la Bóveda se borra (cfdi.document._recibir_pdfs_del_clip).

    En la creación y al moverlo a un CFDI: el clip del chatter lo crea ya
    ligado, y un mensaje con adjuntos lo liga al publicarse. Los que crea la
    propia Bóveda llevan `dsi_pdf_de_la_boveda` y no pasan por aquí."""
    _inherit = 'ir.attachment'

    @api.model_create_multi
    def create(self, vals_list):
        adjuntos = super().create(vals_list)
        adjuntos._dsi_pdfs_para_la_boveda()
        return adjuntos

    def write(self, vals):
        resultado = super().write(vals)
        if {'res_model', 'res_id'} & vals.keys():
            self._dsi_pdfs_para_la_boveda()
        return resultado

    def _dsi_pdfs_para_la_boveda(self):
        if self.env.context.get('dsi_pdf_de_la_boveda'):
            return
        pdfs = self.filtered(lambda adjunto: adjunto.res_model == 'cfdi.document' and adjunto.res_id
                             and not adjunto.res_field and adjunto.mimetype == 'application/pdf')
        if pdfs:
            self.env['cfdi.document']._recibir_pdfs_del_clip(pdfs)
