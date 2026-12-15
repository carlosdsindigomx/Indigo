from odoo import http
from odoo.http import request

try:
    from odoo.http import content_disposition
except ImportError:  # Odoo 20 lo pasó a odoo.http.stream
    from odoo.http.stream import content_disposition


class CfdiPdfZip(http.Controller):

    @http.route('/dsi_cfdi_vault/pdf_zip/<models("cfdi.document"):docs>', type='http', auth='user')
    def descargar_pdf_zip(self, docs):
        """El ZIP de «Descargar PDF (ZIP)». Los PDF ya se generaron en la
        acción (cfdi.document.action_descargar_pdf_zip); aquí solo se leen,
        de los CFDI que el usuario puede ver."""
        docs.check_access('read')
        contenido = docs._zip_de_pdfs()
        return request.make_response(contenido, [
            ('Content-Type', 'application/zip'),
            ('Content-Length', len(contenido)),
            ('Content-Disposition', content_disposition('CFDI-PDF.zip')),
            ('X-Content-Type-Options', 'nosniff'),
        ])
